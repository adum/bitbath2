"""A model that plays by hand through Codex, on an account's sign-in in
place of an API key.

An account's sign-in works through Codex and nothing else, so the model is
reached by running Codex: the version the track's image holds, in a
container with the sign-in and a network that reaches OpenAI alone. A `Room`
is that container, made for one game and removed after it. Inside, `seat.py`
runs Codex a turn at a time, and `Codex` here is the model as `player.py`
uses one.

Codex is a coding agent, and a player by hand writes no code. `settings`
and `plain` take Codex's own tools away and leave the game's, which the
model calls as it would over an API: there is no shell, no file, and no
JavaScript to call them from, which is how Codex has these models use tools
otherwise. The briefing takes the place of Codex's own instructions. The
room tries all of that on a stand-in for the model before a game begins, and
the game stops if the model is ever seen to use anything else.

What stays different from a model behind the API (`models.OpenAI`):

- A reply can't be capped as it is made. One that takes a turn past the
  tokens it had left counts as cut off there, as the API would cut it: none
  of its calls is carried out, and the turn ends.
- The model may answer without calling a tool, which ends its turn. Over the
  API every reply has to be a call.
- A reply that fails or never comes can't be asked for again, as a request to
  the API is sent again. A turn that has had no reply yet begins again
  instead, in a new session. One that has had a reply ends there, and the
  orders it has given stand.
- Nothing is paid by the token. What a game uses comes off the plan's
  limits, which the game's record keeps as Codex reported them.
"""

import json
import queue
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .harnesses import PERMANENT_ERRORS
from .models import Call, ModelError, Reply, Usage
from .seat import OWN

# Where things are in the container.
HOME = "/home/bench/.codex"
SEAT = "/home/bench/hand"
# The port of the check's stand-in for the model, which only the container sees.
STANDIN = 8399
# What a model's entry in Codex's catalog is given, so that the model calls
# tools itself and has none of Codex's own. As Codex ships them, these models
# call tools from JavaScript that they write, look tools up by searching,
# edit files with a patch tool, and get one call a reply.
PLAIN = {"tool_mode": None, "supports_search_tool": False, "apply_patch_tool_type": None,
         "experimental_supported_tools": [], "use_responses_lite": False}
# Codex's features that give the model a tool, or text about one. All off.
OFF = ("shell_tool", "unified_exec", "view_image", "goals", "apps", "plugins", "image_generation", "browser_use",
       "computer_use", "tool_suggest", "sleep_tool", "hooks", "memories")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Codex renews a sign-in that is more than about 8 days old before it goes
# on, and OpenAI says not to share one between jobs that run at once: a job
# that renews it first can leave the others' copies refused. Every room has
# a copy of this machine's sign-in. So a game isn't begun on one that was
# renewed this many days ago, which could come to that age while games are
# played. Younger than that, no room has a reason to renew it.
RENEWED = 7


def settings(model, effort, *, standin=False):
    """Codex's config.toml for a game. With `standin`, the same but for
    where the model is: the check's stand-in, inside the container."""
    for value in (model, effort):
        if value is not None and not NAME.fullmatch(value):
            raise ModelError(f"'{value}' isn't a model's name or an effort")
    lines = [f'model = "{model}"']
    if effort:
        lines.append(f'model_reasoning_effort = "{effort}"')
    if standin:
        lines.append('model_provider = "standin"')
    lines += [
        'model_reasoning_summary = "none"',
        f'model_catalog_json = "{SEAT}/catalog.json"',
        # The briefing, in place of Codex's instructions to a coding agent.
        f'model_instructions_file = "{SEAT}/briefing.md"',
        # Nothing about the machine, its files, or what Codex may do on it.
        "include_environment_context = false",
        "include_permissions_instructions = false",
        "include_apps_instructions = false",
        "include_collaboration_mode_instructions = false",
        'web_search = "disabled"',
        "", "[agents]", "enabled = false",
        "", "[skills]", "include_instructions = false",
        "", "[skills.bundled]", "enabled = false",
        "", "[features]", *(f"{feature} = false" for feature in OFF),
        "", "[mcp_servers.game]", 'command = "python3"', f'args = ["{SEAT}/seat.py", "mcp", "{SEAT}"]',
        "startup_timeout_sec = 30", "tool_timeout_sec = 1800",
    ]
    if standin:
        lines += ["", "[model_providers.standin]", 'name = "standin"',
                  f'base_url = "http://127.0.0.1:{STANDIN}/v1"', 'wire_api = "responses"']
    return "\n".join(lines) + "\n"


def plain(catalog, model):
    """A catalog of the one model, as Codex is offered it but without the
    ways Codex has it use tools, and the efforts it is offered at. `catalog`
    is what `codex debug models` prints."""
    try:
        models = json.loads(catalog[catalog.index("{"):])["models"]
    except (ValueError, KeyError, TypeError):
        raise ModelError("Codex didn't list the models the sign-in is offered: " + scrubbed(catalog[-300:])) from None
    entry = next((entry for entry in models if entry.get("slug") == model), None)
    if entry is None:
        offered = ", ".join(sorted(str(entry.get("slug")) for entry in models))
        raise ModelError(f"the sign-in isn't offered {model} through this Codex. It is offered: {offered}")
    efforts = [level.get("effort") for level in entry.get("supported_reasoning_levels") or [] if isinstance(level, dict)]
    return {"models": [{**entry, **PLAIN}]}, efforts


def scrubbed(text):
    """Text without an address in it: Codex's messages can name the account."""
    return re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[address]", str(text))


def usage(total):
    """Codex's count of a session's tokens, as a Usage."""
    total = total if isinstance(total, dict) else {}
    return Usage(input=total.get("input_tokens") or 0, cached=total.get("cached_input_tokens") or 0,
                 written=total.get("cache_write_input_tokens") or 0, output=total.get("output_tokens") or 0,
                 reasoning=total.get("reasoning_output_tokens") or 0)


def serving(container):
    """The command that starts the seat in a room."""
    return ["docker", "exec", "-i", container, "python3", f"{SEAT}/seat.py", "serve", SEAT]


def renewed(auth_file, now=None):
    """How many days ago a sign-in was last renewed, by what its file says,
    or None where the file doesn't say. Nothing else of the file is used."""
    try:
        stamp = json.loads(Path(auth_file).read_text(encoding="utf-8")).get("last_refresh")
        then = datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (OSError, ValueError, AttributeError):
        return None
    return ((now or datetime.now(timezone.utc)) - then).total_seconds() / 86400


class Silence(ModelError):
    """Nothing came in the time there was for it."""


class Codex:
    """The model, a turn at a time, as `models.OpenAI` is one. `command`
    starts `seat.py serve`, which does the running of Codex. A reply is waited
    for `timeout` seconds, and trouble with Codex is put up with until it has
    gone on for `patience` of them."""

    provider = "codex"

    def __init__(self, model, command, *, effort=None, timeout=300, patience=900, log=None, errors=None,
                 sleep=time.sleep):
        self.model, self.command, self.effort = model, command, effort
        self.timeout, self.patience = timeout, patience
        self.log = log or (lambda text: None)
        self.errors, self.sleep = errors, sleep
        self.process, self.heard = None, queue.Queue()
        self.prompt = ""
        self.running = False        # the seat has a session of this turn's, running or ended
        self.answered = False       # the turn has had a reply
        self.cut = False            # trouble with Codex ended the turn
        self.failing = None         # when the trouble that isn't over yet began
        self.total, self.others = Usage(), 0    # the session's, as last reported
        self.sessions, self.own, self.limits, self.warnings = 0, {}, {}, []

    def begin(self, briefing, tools):
        stderr = open(self.errors, "a", encoding="utf-8") if self.errors else subprocess.DEVNULL
        try:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=stderr, encoding="utf-8", errors="replace")
        except OSError as e:
            raise ModelError(f"the seat for Codex couldn't be started: {e}") from None
        finally:
            if self.errors:
                stderr.close()
        threading.Thread(target=self.listen, daemon=True).start()
        self.say({"do": "begin", "briefing": briefing, "tools": tools})
        ready = self.hear(120)
        if ready.get("is") != "ready":
            raise ModelError(f"the seat for Codex didn't get ready: {scrubbed(json.dumps(ready))[:500]}")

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
            raise ModelError("the seat for Codex has gone away") from None

    def hear(self, seconds):
        try:
            message = self.heard.get(timeout=seconds)
        except queue.Empty:
            raise Silence(f"the seat for Codex gave no answer in {round(seconds)} seconds") from None
        if message is None:
            self.heard.put(None)
            raise ModelError("the seat for Codex has gone away")
        return message

    def turn(self, report):
        self.rest()
        if not self.cut:
            self.failing = None     # the turn before went by to its end, whatever trouble it began with
        self.prompt, self.answered, self.cut = report, False, False

    def start(self):
        self.say({"do": "turn", "prompt": self.prompt})
        self.running, self.total, self.others = True, Usage(), 0
        self.sessions += 1

    def ask(self, max_tokens):
        """The model's next reply, or None if trouble with Codex has ended the
        turn: it had had a reply, so it couldn't begin again."""
        asked = started = time.monotonic()
        delay = 2.0
        while True:
            if not self.running:
                started = time.monotonic()
                self.start()
            try:
                message = self.hear(self.timeout)
            except Silence:
                message = {**self.rest(), "is": "quiet"}
            kind = message.get("is")
            if kind == "fault":
                raise ModelError(str(message.get("why")))
            if kind not in ("reply", "ended", "quiet"):
                continue
            used = Usage() if kind == "quiet" else self.take(message)
            if kind == "reply":
                calls = []
                for call in message.get("calls") or []:
                    try:
                        arguments = json.loads(call.get("arguments") or "{}")
                        arguments = arguments if isinstance(arguments, dict) else None
                    except ValueError:
                        arguments = None
                    calls.append(Call(call.get("id") or "", call.get("name") or "", arguments))
                self.answered = True
                text = str(message.get("text") or "")
                if used.output > max_tokens:
                    # Past what the turn had left: cut off, as the API would have cut it.
                    return Reply([], used, False, time.monotonic() - started, text, started - asked)
                return Reply(calls, used, True, time.monotonic() - started, text, started - asked)
            trouble = self.trouble(message)
            if trouble is None:
                # Its last word, with no call in it.
                self.answered = True
                text = str(message.get("text") or "")
                return Reply([], used, True, time.monotonic() - started, text, started - asked)
            if any(word in trouble.lower() for word in PERMANENT_ERRORS):
                raise ModelError(f"Codex can't play on this sign-in: {trouble}")
            now = time.monotonic()
            self.failing = now if self.failing is None else self.failing
            if now - self.failing > self.patience:
                raise ModelError(f"Codex failed for too long: {trouble}")
            self.rest()
            if self.answered:
                # The turn's orders so far have been carried out, so it can't begin again.
                self.log(f"Codex: {trouble}; the turn ends there")
                self.cut = True
                return None
            self.log(f"Codex: {trouble}; trying again in {round(delay)} s")
            self.sleep(delay)
            delay = min(60.0, delay * 2)

    def trouble(self, message):
        """What went wrong with a session that has ended, or that was stopped
        since it had gone quiet, or None if nothing did."""
        failures, trouble = message.get("failures") or [], None
        if message["is"] == "quiet":
            trouble = f"no reply came in {round(self.timeout)} seconds, the last event being {message.get('last')}"
            if failures:
                trouble += f", and Codex had said: {failures[-1]}"
        elif message.get("last") == "turn.completed":
            pass    # it came to its end, whatever Codex had to ask for again on the way
        elif failures:
            trouble = str(failures[-1])
        elif message.get("code"):
            trouble = f"Codex ended with code {message['code']}: {str(message.get('stderr') or '').strip()[-600:]}"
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
                       if name in ("primary", "secondary") and isinstance(window, dict)}
            self.limits.setdefault("first", windows)
            self.limits["last"] = windows
        for warning in message.get("warnings") or []:
            if warning not in self.warnings:
                self.warnings.append(scrubbed(warning))
        named = list(message.get("other") or [])
        fresh, self.others = named[self.others:], max(self.others, len(named))
        for name in fresh + list(message.get("items") or []):
            if name not in OWN:
                raise ModelError(f"the model used {name}, which isn't one of the game's tools")
        for name in fresh:
            self.own[name] = self.own.get(name, 0) + 1
        return used

    def tell(self, results, note=""):
        """Hands back the results of the last reply's calls. The note, which
        is about the turn and not about any one call, goes after the last."""
        results = [[call_id, text] for call_id, text in results]
        if note and results:
            results[-1][1] = f"{results[-1][1]}\n\n{note}"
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
        return {"sessions": self.sessions, "own_tools": self.own, "limits": self.limits, "warnings": self.warnings[:20]}

    def close(self):
        if self.process is None:
            return
        try:
            self.say({"do": "quit"})
            self.process.wait(timeout=20)
        except (ModelError, subprocess.TimeoutExpired):
            self.process.kill()


class Room:
    """The container a game's Codex runs in. It has the sign-in, no kit, and
    a network that reaches OpenAI alone. Opening it makes it ready and
    checks it; closing removes it."""

    def __init__(self, track, model, effort, auth_file=None):
        self.track, self.model, self.effort, self.auth_file = track, model, effort, auth_file
        self.docker = self.container = None
        self.about = {}
        self.limits = {}    # how much of each of the plan's limits was used as the room opened, if Codex said

    def open(self):
        from . import tracks
        from .harnesses import Harness
        from .run import credentials_for
        from .sandbox import ROOT, BenchmarkError, Docker, archive_of
        harness, (_, auth_file, secrets) = credentials_for(Harness("codex", self.model, self.effort),
                                                           self.auth_file, account=True)
        age = renewed(auth_file)
        if age is not None and age >= RENEWED:
            raise BenchmarkError(f"the sign-in in {auth_file} was last renewed {age:.0f} days ago. Codex renews one "
                                 "at about 8 days, and a renewal in a game's container can leave this machine's copy, "
                                 "and every other game's, with a sign-in that no longer works. Sign in again with "
                                 "`codex login`, then run this again")
        self.docker = Docker(tracks.image(self.track), cpus=2, memory="2g")
        try:
            image = self.docker.preflight(self.track)
            docker, container = self.docker, self.docker.agent(hosts=harness.hosts, environment={}, kit=False)
            harness.authenticate(docker, container, auth_file)
            version = docker.run(container, "codex", "--version").split()[-1]
            # Asked before the game's settings are there, which name a catalog of their own.
            listed = docker.run(container, "codex", "debug", "models", timeout=180)
            for secret in secrets:
                listed = listed.replace(secret, "[secret]")
            catalog, efforts = plain(listed, self.model)
            if self.effort and efforts and self.effort not in efforts:
                raise ModelError(f"{self.model} isn't offered at effort {self.effort} through this Codex. "
                                 f"It is offered at: {', '.join(efforts)}")
            docker.put(container, archive_of({
                "seat.py": (ROOT / "bench" / "seat.py").read_bytes(),
                "catalog.json": json.dumps(catalog).encode(),
                "check/config.toml": settings(self.model, self.effort, standin=True).encode(),
            }), SEAT)
            # This too before the game's settings are there: they name a briefing that comes with the game.
            said = docker.run(container, "python3", f"{SEAT}/seat.py", "limits", SEAT, timeout=180)
            try:
                self.limits = json.loads(said.splitlines()[-1])
            except (ValueError, IndexError):
                pass
            docker.run(container, "sh", "-c", f"umask 077; cat > {HOME}/config.toml",
                       input_bytes=settings(self.model, self.effort).encode())
            verdict = docker.run(container, "python3", f"{SEAT}/seat.py", "check", SEAT, timeout=240)
            try:
                verdict = json.loads(verdict.splitlines()[-1])
            except (ValueError, IndexError):
                raise ModelError(f"the check of Codex in the container gave no verdict: {verdict[-500:]}") from None
            if not verdict.get("ok"):
                raise ModelError("Codex in the container isn't set up to play by hand: "
                                 + "; ".join(str(problem) for problem in verdict.get("problems") or ["no reason given"]))
            self.container = container
            self.about = {"version": version, "image": image["id"], "sign_in": str(auth_file),
                          "offered": [name for _, name in verdict.get("offered") or []]}
        except ModelError as e:
            self.docker.close()
            raise BenchmarkError(scrubbed(e)) from None
        except BaseException:
            self.docker.close()
            raise
        return self

    def close(self):
        if self.docker is not None:
            self.docker.close()

    def __enter__(self):
        return self.open()

    def __exit__(self, *_):
        self.close()
