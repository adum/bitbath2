"""Runs a command with its output bounded, timed, and scrubbed of secrets."""

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Result:
    returncode: int
    elapsed: float
    # Why the command was cut short: "timeout" or "output_limit". None if it wasn't.
    stop: str = None


def kill(process):
    """Kills the command and, where the platform allows, what it started."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, OSError):
        pass


REDACTED = b"[REDACTED]"
# A token that a pattern matches is taken to be no longer than this, and to
# show as one within this many bytes of where it starts.
MAX_TOKEN_BYTES = 65536
TOKEN_START_BYTES = 64


def scrub(pending, secrets, patterns, final):
    """Takes the secrets out of output that has arrived so far. Returns what
    can be written now, and what waits for more output because a secret
    could still be arriving in it. `secrets` are byte strings, and `patterns`
    are compiled expressions for secrets whose text isn't known, such as
    tokens that a harness renews as it runs."""
    for secret in secrets:
        pending = pending.replace(secret, REDACTED)
    if final:
        hold = len(pending)
    else:
        tail = max([len(s) - 1 for s in secrets] + [TOKEN_START_BYTES if patterns else 0])
        hold = max(0, len(pending) - tail)
        # A token that reaches past the part to be written waits whole, since
        # the rest of it would no longer look like one.
        for pattern in patterns:
            for match in pattern.finditer(pending):
                if match.end() > hold and len(pending) - match.start() < MAX_TOKEN_BYTES:
                    hold = min(hold, match.start())
    ready = pending[:hold]
    for pattern in patterns:
        ready = pattern.sub(REDACTED, ready)
    return ready, pending[hold:]


def run_process(command, *, stdout, stderr, input_text=None, timeout=600, max_output=256 * 1024 * 1024,
                env=None, secrets=(), patterns=(), progress=None, progress_interval=60, echo=False):
    """Runs `command`, writing its output to the files `stdout` and `stderr`.

    Each secret, and whatever a pattern matches, is replaced in the output
    before it is written. `progress`, if given, is called every
    `progress_interval` seconds with the seconds elapsed and the bytes of
    output so far. `echo` also copies stdout to this process's own.
    """
    stdout, stderr = Path(stdout), Path(stderr)
    stdout.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    overflow = threading.Event()
    size = [0]
    lock = threading.Lock()
    with stdout.open("wb") as out, stderr.open("wb") as err:
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            start_new_session=os.name == "posix",
        )

        def drain(source, target, show):
            # A tail is held back, so a secret split across two reads is still caught.
            pending = b""
            encoded = [s.encode() for s in secrets if s]
            while True:
                chunk = source.read1(8192)
                with lock:
                    size[0] += len(chunk)
                    if size[0] > max_output:
                        overflow.set()
                ready, pending = scrub(pending + chunk, encoded, patterns, final=not chunk)
                if not overflow.is_set():
                    target.write(ready)
                    target.flush()
                    if show:
                        print(ready.decode(errors="replace"), end="", flush=True)
                if not chunk:
                    break
            source.close()

        threads = [threading.Thread(target=drain, args=args, daemon=True)
                   for args in ((process.stdout, out, echo), (process.stderr, err, False))]
        for thread in threads:
            thread.start()

        def send_input():
            try:
                process.stdin.write(input_text.encode())
                process.stdin.flush()
            except OSError:
                pass
            finally:
                process.stdin.close()

        if input_text is not None:
            threading.Thread(target=send_input, daemon=True).start()
        stop = None
        next_progress = started + progress_interval
        try:
            while process.poll() is None:
                now = time.monotonic()
                if now - started >= timeout:
                    stop = "timeout"
                elif overflow.is_set():
                    stop = "output_limit"
                if stop:
                    break
                if progress is not None and now >= next_progress:
                    progress(now - started, size[0])
                    next_progress = now + progress_interval
                time.sleep(0.05)
        finally:
            # This only stops the docker client. The caller removes the
            # container, which is what stops the programs inside it.
            kill(process)
            process.wait()
            for thread in threads:
                thread.join(timeout=5)
        return Result(process.returncode, time.monotonic() - started, stop)
