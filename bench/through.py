"""A model that plays by hand through a program of its provider's, on an
account's sign-in in place of an API key. The programs are Codex (codex.py)
and Claude Code (claude.py), and this is what playing through them has in
common.

An account's sign-in works through the provider's own program and nothing
else, so the model is reached by running that program: the version the
track's image holds, in a container with the sign-in and a network that
reaches the provider alone. A `Room` is that container, made for one game
and removed after it. Inside, a seat (seat.py) runs the program a turn at a
time, and `Through` here is the model as `player.py` uses one.

The program is a coding agent, and a player by hand writes no code. So the
program's own tools are taken away and the game's are left, which the model
calls as it would over an API: there is no shell, no file, and no code to
call them from. The briefing takes the place of the program's own
instructions. The room tries all of that on a stand-in for the model before
a game begins, and the game stops if the model is ever seen to use anything
else.

What stays different from a model behind the API (`models.OpenAI`):

- A reply can't be held to the tokens its turn has left, only to those the
  turn began with, if that. One that takes the turn past them counts as cut
  off there, as the API would cut it: none of its calls is carried out, and
  the turn ends.
- The model may answer without calling a tool, which ends its turn. Over the
  API every reply has to be a call.
- A reply that fails or never comes can't be asked for again, as a request to
  the API is sent again, unless the program does that by itself. A turn that
  has had no reply yet begins again instead, in a new session. One that has
  had a reply ends there, and the orders it has given stand.
- Nothing is paid by the token. What a game uses comes off the plan's
  limits, which the game's record keeps as the program reported them.
"""

import json
import queue
import re
import subprocess
import threading
import time

from .models import Call, ModelError, Reply, Usage
from .turn_clock import TurnExpired

# The programs there are: what a game's settings call each, and its name.
PROGRAMS = {"codex": "Codex", "claude-code": "Claude Code"}
# Where the seat is in the container.
SEAT = "/home/bench/hand"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def named(model, effort):
    """Raises unless these can be a model's name and an effort. They go into
    the program's settings or its command, where other text could be more."""
    for value in (model, effort):
        if value is not None and not NAME.fullmatch(value):
            raise ModelError(f"'{value}' isn't a model's name or an effort")


def scrubbed(text):
    """Text without an address or a key in it: a program's messages can name
    the account, or quote part of what it signs in with."""
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[address]", str(text))
    return re.sub(r"\bsk-[A-Za-z0-9_*.-]{6,}", "[key]", text)


def usage(total):
    """A seat's count of a session's tokens, as a Usage."""
    total = total if isinstance(total, dict) else {}
    return Usage(input=total.get("input_tokens") or 0, cached=total.get("cached_input_tokens") or 0,
                 written=total.get("cache_write_input_tokens") or 0, output=total.get("output_tokens") or 0,
                 reasoning=total.get("reasoning_output_tokens") or 0)


def serving(container, script="seat.py"):
    """The command that starts the seat in a room."""
    return ["docker", "exec", "-i", container, "python3", f"{SEAT}/{script}", "serve", SEAT]


class Silence(ModelError):
    """Nothing came in the time there was for it."""


class Through:
    """The model, a turn at a time, as `models.OpenAI` is one. `command`
    starts the seat, which does the running of the program. A reply is waited
    for `timeout` seconds, from the last sign of one, and trouble with the
    program is put up with until it has gone on for `patience` of them."""

    provider = name = None      # the program, as in PROGRAMS
    own = frozenset()           # tools of the program's own that the model may have, since they reach nothing
    windows = None              # the plan's limits, by the program's names for them, where the seat tells more
    permanent = ()              # words for the trouble that only the account's owner can end

    def __init__(self, model, command, *, effort=None, timeout=300, patience=900, log=None, errors=None,
                 sleep=time.sleep):
        self.model, self.command, self.effort = model, command, effort
        self.timeout, self.patience = timeout, patience
        self.clock = None
        self.log = log or (lambda text: None)
        self.errors, self.sleep = errors, sleep
        self.process, self.heard = None, queue.Queue()
        self.prompt = ""
        self.running = False        # the seat has a session of this turn's, running or ended
        self.answered = False       # the turn has had a reply
        self.cut = False            # trouble with the program ended the turn
        self.failing = None         # when the trouble that isn't over yet began
        self.total, self.others = Usage(), 0    # the session's, as last reported
        self.elsewhere = set()      # the last reply's calls that the program answers by itself
        self.sessions, self.used, self.limits, self.warnings = 0, {}, {}, []

    def begin(self, briefing, tools):
        stderr = open(self.errors, "a", encoding="utf-8") if self.errors else subprocess.DEVNULL
        try:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=stderr, encoding="utf-8", errors="replace")
        except OSError as e:
            raise ModelError(f"the seat for {self.name} couldn't be started: {e}") from None
        finally:
            if self.errors:
                stderr.close()
        threading.Thread(target=self.listen, daemon=True).start()
        self.say({"do": "begin", "briefing": briefing, "tools": tools})
        ready = self.hear(120)
        if ready.get("is") != "ready":
            raise ModelError(f"the seat for {self.name} didn't get ready: {scrubbed(json.dumps(ready))[:500]}")

    def listen(self):
        for line in self.process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                self.heard.put(message)
        self.heard.put(None)

    def say(self, message):
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise ModelError(f"the seat for {self.name} has gone away") from None

    def hear(self, seconds):
        try:
            message = self.heard.get(timeout=seconds)
        except queue.Empty:
            raise Silence(f"the seat for {self.name} gave no answer in {round(seconds)} seconds") from None
        if message is None:
            self.heard.put(None)
            raise ModelError(f"the seat for {self.name} has gone away")
        return message

    def turn(self, report):
        self.rest()
        if not self.cut:
            self.failing = None     # the turn before went by to its end, whatever trouble it began with
        self.prompt, self.answered, self.cut = report, False, False

    def start(self, tokens):
        self.say({"do": "turn", "prompt": self.prompt, "tokens": tokens})
        self.running, self.total, self.others = True, Usage(), 0
        self.sessions += 1

    def ask(self, max_tokens):
        """The model's next reply, or None if trouble with the program has
        ended the turn: it had had a reply, so it couldn't begin again."""
        asked = started = time.monotonic()
        delay = 2.0
        while True:
            if self.clock and not self.clock.left():
                raise TurnExpired
            if not self.running:
                started = time.monotonic()
                self.start(max_tokens)
            # Progress notifications and retries must share the same deadline.
            wait = self.clock.bound(self.timeout) if self.clock else self.timeout
            try:
                message = self.hear(wait)
            except Silence:
                if self.clock and (wait < self.timeout or not self.clock.left()):
                    # Player sends END and then rest() stops the outstanding
                    # session and drains any late replies before the next turn.
                    raise TurnExpired from None
                message = {**self.rest(), "is": "quiet"}
            kind = message.get("is")
            if kind == "fault":
                raise ModelError(str(message.get("why")))
            if kind not in ("reply", "ended", "quiet"):
                continue        # the seat says that a reply is on its way, so there is as long again for it
            used = Usage() if kind == "quiet" else self.take(message)
            if kind == "reply":
                calls = []
                self.elsewhere = {call.get("id") for call in message.get("calls") or [] if call.get("elsewhere")}
                for call in message.get("calls") or []:
                    try:
                        arguments = json.loads(call.get("arguments") or "{}")
                        arguments = arguments if isinstance(arguments, dict) else None
                    except ValueError:
                        arguments = None
                    if call.get("id") in self.elsewhere:
                        arguments = None    # the model has been told that nothing was done
                    calls.append(Call(call.get("id") or "", call.get("name") or "", arguments))
                self.answered = True
                text = str(message.get("text") or "")
                if used.output > max_tokens:
                    # Past what the turn had left: cut off, as the API would have cut it.
                    return Reply([], used, False, time.monotonic() - started, text, started - asked)
                return Reply(calls, used, message.get("complete") is not False, time.monotonic() - started, text,
                             started - asked)
            trouble = self.trouble(message)
            if trouble is None:
                # Its last word, with no call in it.
                self.answered = True
                text = str(message.get("text") or "")
                return Reply([], used, True, time.monotonic() - started, text, started - asked)
            if any(word in trouble.lower() for word in self.permanent):
                raise ModelError(f"{self.name} can't play on this sign-in: {trouble}")
            now = time.monotonic()
            self.failing = now if self.failing is None else self.failing
            if now - self.failing > self.patience:
                raise ModelError(f"{self.name} failed for too long: {trouble}")
            self.rest()
            if self.answered:
                # The turn's orders so far have been carried out, so it can't begin again.
                self.log(f"{self.name}: {trouble}; the turn ends there")
                self.cut = True
                return None
            self.log(f"{self.name}: {trouble}; trying again in {round(delay)} s")
            self.sleep(self.clock.bound(delay) if self.clock else delay)
            delay = min(60.0, delay * 2)

    def trouble(self, message):
        """What went wrong with a session that has ended, or that was stopped
        since it had gone quiet, or None if nothing did."""
        failures, trouble = message.get("failures") or [], None
        if message["is"] == "quiet":
            trouble = f"no reply came in {round(self.timeout)} seconds, the last event being {message.get('last')}"
            if failures:
                trouble += f", and {self.name} had said: {failures[-1]}"
        elif message.get("finished"):
            pass    # it came to its end, whatever the program had to ask for again on the way
        elif failures:
            trouble = str(failures[-1])
        elif message.get("code"):
            said = str(message.get("stderr") or "").strip()[-600:]
            trouble = f"{self.name} ended with code {message['code']}: {said}"
        return scrubbed(trouble) if trouble else None

    def take(self, message):
        """Reads what a message says of the session so far, and returns the
        tokens used since the last one."""
        total = usage(message.get("total"))
        used = Usage(*(max(0, now - before) for now, before in
                       zip(vars(total).values(), vars(self.total).values()))) if message.get("total") else Usage()
        if message.get("total"):
            self.total = total
        if isinstance(message.get("limits"), dict):
            # How much of each of the plan's windows is used, and nothing else of the account's.
            windows = {name: {key: window.get(key) for key in ("used_percent", "window_minutes", "resets_at")}
                       for name, window in message["limits"].items()
                       if (self.windows is None or name in self.windows) and isinstance(window, dict)}
            self.limits.setdefault("first", windows)
            self.limits["last"] = windows
        for warning in message.get("warnings") or []:
            if warning not in self.warnings:
                self.warnings.append(scrubbed(warning))
        named = list(message.get("other") or [])
        fresh, self.others = named[self.others:], max(self.others, len(named))
        for name in fresh + list(message.get("items") or []):
            if name not in self.own:
                raise ModelError(f"the model used {name}, which isn't one of the game's tools")
        for name in fresh:
            self.used[name] = self.used.get(name, 0) + 1
        return used

    def tell(self, results, note=""):
        """Hands back the results of the last reply's calls. The note, which
        is about the turn and not about any one call, goes after the last that
        the model gets from here."""
        results = [[call_id, text] for call_id, text in results]
        here = [result for result in results if result[0] not in self.elsewhere]
        if note and here:
            here[-1][1] = f"{here[-1][1]}\n\n{note}"
        self.say({"do": "results", "results": results})

    def rest(self):
        """Ends the turn's session, if there is one, and returns what the
        seat says it came to."""
        if not self.running:
            return {}
        self.running = False
        self.say({"do": "stop"})
        while True:
            message = self.hear(60)
            if message.get("is") == "stopped":
                self.take(message)
                return message

    def record(self):
        """What the game's record keeps of the model's side of it."""
        return {"sessions": self.sessions, "own_tools": self.used, "limits": self.limits,
                "warnings": self.warnings[:20]}

    def close(self):
        if self.process is None:
            return
        try:
            self.say({"do": "quit"})
            self.process.wait(timeout=20)
        except (ModelError, subprocess.TimeoutExpired):
            self.process.kill()


class Room:
    """The container a game's program runs in. It has the sign-in, no kit, and
    a network that reaches the provider alone. Opening it makes it ready and
    checks it; closing removes it."""

    name = None         # the program, in words
    spent = None        # what the program said of a plan that is used up, on which no game can be played

    def __init__(self, track, model, effort):
        self.track, self.model, self.effort = track, model, effort
        self.docker = self.container = None
        self.about = {}
        self.limits = {}    # how much of each of the plan's limits was used as the room opened, if the program said

    def access(self):
        """Checks what there is to sign in with, before there is a container."""

    def furnish(self, docker, image):
        """Makes the container ready, checks it, and fills in what the room has."""
        raise NotImplementedError

    def open(self):
        from . import tracks
        from .sandbox import BenchmarkError, Docker
        try:
            self.access()
            self.docker = Docker(tracks.image(self.track), cpus=2, memory="2g")
            self.furnish(self.docker, self.docker.preflight(self.track))
        except ModelError as e:
            self.close()
            raise BenchmarkError(scrubbed(e)) from None
        except BaseException:
            self.close()
            raise
        return self

    def said(self, what, text):
        """What one of the seat's commands printed, which is a line of JSON."""
        try:
            found = json.loads(text.splitlines()[-1])
        except (ValueError, IndexError):
            found = None
        if not isinstance(found, dict):
            raise ModelError(f"{what} of {self.name} in the container gave no verdict: {text[-500:]}")
        return found

    def checked(self, text):
        """The tools that the seat's check saw the model offered. Raises with
        what was wrong, if anything was."""
        verdict = self.said("the check", text)
        if not verdict.get("ok"):
            raise ModelError(f"{self.name} in the container isn't set up to play by hand: "
                             + "; ".join(str(problem) for problem in verdict.get("problems") or ["no reason given"]))
        return [name for _, name in verdict.get("offered") or []]

    def close(self):
        if self.docker is not None:
            self.docker.close()

    def __enter__(self):
        return self.open()

    def __exit__(self, *_):
        self.close()
