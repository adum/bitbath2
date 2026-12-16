"""The half of `login --claude` that is inside a container; `claude.py` is the
half outside. It runs Claude Code's own `claude setup-token`, which signs in to
a Claude account and shows a token that is good for a year, on a terminal that
nobody looks at. What the program asks for and what it gives goes by in lines
of JSON:

    out  {"is": "address", "address": ...}      the page to sign in on
    in   {"code": ...}                          what the page showed after that
    out  {"is": "token", "token": ...}
         {"is": "trouble", "said": ...}         no token came of it, and what the program said

The program draws only what has changed since it last drew, and passes over a
letter that is there already, be it one of the token's. So what it has written
is put together here as a terminal would show it (`screen`), and read off that.
The terminal is wide enough for an address or a token to be on one line.
"""

import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import time

COLUMNS, ROWS = 1000, 200
ADDRESS = re.compile(r"https://(?:claude\.com|claude\.ai|platform\.claude\.com)/\S*oauth/authorize\?\S+")
TOKEN = re.compile(r"sk-ant-oat\d\d-[\w-]{40,}")
FAILED = re.compile(r"OAuth error: (.+)")
# How long the program has to show the address, and to show a token once it
# has the code. It has drawn all of something when it is still for a moment.
OPENING, SIGNING, STILL = 60, 120, 1.0
# One thing a program writes to a terminal: a title or a link, which doesn't
# show; a command, with its numbers; a control character; or text.
PIECE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
                   r"|\x1b\[(?P<numbers>[0-9;:?<=>]*)[ -/]*(?P<command>[@-~])"
                   r"|\x1b[()][0-9A-Za-z]|\x1b(?P<short>[ -~])"
                   r"|(?P<control>[\x00-\x1a\x1c-\x1f\x7f])|(?P<text>[^\x00-\x1f\x7f]+)")


def screen(written):
    """The lines a terminal shows of what a program has written to it, as far
    as this program's commands go."""
    rows, row, column, kept = {}, 0, 0, (0, 0)

    def wipe(line, first, last):
        for at in [at for at in rows.get(line, ()) if first <= at <= last]:
            del rows[line][at]

    for piece in PIECE.finditer(written):
        command, control, short = piece["command"], piece["control"], piece["short"]
        numbers = [int(number) for number in re.findall(r"\d+", piece["numbers"] or "")]
        given = numbers[0] if numbers else 0
        count = given or 1
        if piece["text"]:
            for letter in piece["text"]:
                rows.setdefault(row, {})[column] = letter
                column += 1
        elif control == "\r":
            column = 0
        elif control == "\n":
            row += 1
        elif control == "\b":
            column = max(0, column - 1)
        elif short == "7":
            kept = row, column
        elif short == "8":
            row, column = kept
        elif command == "A":
            row = max(0, row - count)
        elif command == "B":
            row += count
        elif command == "C":
            column += count
        elif command == "D":
            column = max(0, column - count)
        elif command in ("E", "F"):
            row, column = max(0, row + (count if command == "E" else -count)), 0
        elif command == "G":
            column = count - 1
        elif command == "d":
            row = count - 1
        elif command in ("H", "f"):
            row, column = count - 1, (numbers[1] if len(numbers) > 1 else 1) - 1
        elif command == "K":
            wipe(row, 0 if given else column, column if given == 1 else COLUMNS)
        elif command == "J":
            for line in list(rows):
                if given >= 2 or (line > row if given == 0 else line < row):
                    del rows[line]
            if given < 2:
                wipe(row, 0 if given else column, column if given == 1 else COLUMNS)
    return ["".join(rows[line].get(at, " ") for at in range(max(rows[line]) + 1)).rstrip() if rows.get(line) else ""
            for line in range(max(rows, default=-1) + 1)]


def last_words(lines):
    """The end of what a screen says, without an address or a token."""
    words = " ".join(line.strip() for line in lines[-8:] if re.search(r"\w", line))
    return re.sub(r"https://\S+|sk-ant-[\w-]+", "...", words)[-600:]


def converse(read, write, hear, say):
    """Signs in: `read` gives what the program writes within a moment, b"" if
    nothing, and None once it has ended; `write` types to it. `hear` and `say`
    are the half outside."""
    written, over = b"", False

    def shown():
        return screen(written.decode("utf-8", "replace"))

    def wait(pattern, seconds):
        """The match of a pattern on the screen, once it is there and the
        program is still, or None."""
        nonlocal written, over
        limit, found = time.monotonic() + seconds, None
        while not (found or over) and time.monotonic() < limit:
            more = read()
            over = more is None
            written += more or b""
            if not more:
                found = pattern.search("\n".join(shown()))
        return found

    opened = wait(re.compile(f"{ADDRESS.pattern}|{FAILED.pattern}"), OPENING)
    if opened and not opened[1]:
        say({"is": "address", "address": opened[0]})
        code = hear().get("code")
        if not code:
            return
        write(re.sub(r"\s", "", code))
        time.sleep(0.5)     # with the code, it would be taken for a part of it
        write("\r")
        opened = wait(re.compile(f"{TOKEN.pattern}|{FAILED.pattern}"), SIGNING)
        if opened and not opened[1]:
            return say({"is": "token", "token": opened[0]})
    say({"is": "trouble", "said": opened[1] if opened else last_words(shown()) or "nothing at all"})


def main():
    import fcntl
    import pty
    import termios
    terminal, far = pty.openpty()
    fcntl.ioctl(far, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
    environment = {**os.environ, "TERM": "xterm-256color", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    process = subprocess.Popen(["claude", "setup-token"], stdin=far, stdout=far, stderr=far, env=environment,
                               start_new_session=True)
    os.close(far)

    def read():
        if not select.select([terminal], [], [], STILL)[0]:
            return b""
        try:
            return os.read(terminal, 65536) or None
        except OSError:
            return None     # it has ended

    def hear():
        line = sys.stdin.readline()
        return json.loads(line) if line.strip() else {}

    try:
        converse(read, lambda text: os.write(terminal, text.encode()), hear,
                 lambda message: print(json.dumps(message), flush=True))
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
