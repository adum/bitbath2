"""Host Islets opponents for games people start on the site's Play page.

`python benchmark.py host` runs on the machine that holds the arena, in a
window of its own, beside `python benchmark.py uploads` if that runs too:

1. Every minute it tells the site which bots it can play: the Fast season's
   own bots and guests, or the 1 Minute league's rated Code builds with
   `--league minute`. Each league has its own host. The Play page offers them
   while it keeps saying so (site/hosted.mjs), and stops when it stops.
2. Every few seconds it asks the site for the games people have started
   against them, and plays each bot's turn as it comes: in the track's image,
   with no network, as the arena runs bots. 1 Minute bots build before going
   online. Fast bots build on demand. Each game has a program of its own.
   Fast programs expire after ten minutes idle. Each 1 Minute bot keeps its
   fog-of-war memory across pauses as long as the program lives.
3. It plays the turn against its own copy of the site's engine
   (bench/referee.mjs), so the bot has each order's reply at once, then sends
   the orders, which the site plays again and keeps. The bot has the arena's
   clock. A bot that crashes, or doesn't end its turn, three turns in a row
   gives the game up.
4. The site's engine changes when the site is deployed, so this PC fetches
   it when it starts and again as each game starts. An engine can't always
   read a game that a later one started: a game's copy that can't read its
   game starts again from the site's engine as it is then.

It prints a line for each turn it plays. It uses the runner token that
`python benchmark.py uploads` keeps in ~/.bitbath/runner.json.
"""

import io
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from . import guests, tracks
from .arena import CAPABILITIES, reference_bots
from .run import ENTRIES
from .sandbox import ROOT, BenchmarkError, Docker
from .uploads import HOME, SEASONS, TRACK, Site, current_season, lock, say, settings

WORK = HOME / "host"
REFEREE = ROOT / "bench" / "referee.mjs"
INDEX = ROOT / "bots" / "index.json"
# Where the bots, and their games' working directories, go in the container.
BOTS = "/workspace/host/bots"
GAMES = "/workspace/host/games"
# Seconds between telling the site which bots this PC hosts, and between
# looks at the games: while some are going, and while none are.
BEAT = 60
BUSY_POLL = 2
IDLE_POLL = 5
# A game's program that has waited this long for its turn is stopped.
IDLE_CLOSE = 600
# Seconds before trying again a turn that went wrong on this PC's side.
RETRY = 30
# Seconds a turn may run past the bot's clock, for the trips through Docker;
# then seconds a bot that ran out of time has to end its turn; and seconds
# added to init_ms for a program starting in the container.
SLACK = 2.0
LATE = 5.0
INIT_SLACK = 20.0
# Turns in a row a bot may crash or hang, or tries to start it, before it gives the game up.
STRIKES = 3
# The bots' groups, numbered as the arena numbers its bots' users. Each
# game's program runs as a user of its own, in its bot's group.
FIRST_GROUP = 2001
FIRST_USER = 3001
# The most orders a turn may have, and the longest line, as the site takes them.
MAX_ORDERS = 2000
MAX_LINE = 1024
# A bot's directory belongs to it while it is built, and then to root, with
# the bot's group allowed to read it: as in the arena.
OWN = 'chown -R "$1:$1" "$2" && chmod -R go-rwx "$2"'
LOCK = 'chown -R "0:$1" "$2" && chmod -R u=rwX,g=rX,o= "$2"'
# Runs a bot.toml command. The arguments that name something in the bot's
# directory become absolute paths, as the runner makes them.
COMMAND = ('d=$1; shift; n=$#; for a do case $a in /*) ;; *) if [ -e "$d/$a" ]; then a=$d/$a; fi ;; esac; '
           'set -- "$@" "$a"; done; shift "$n"; exec "$@"')
HARNESSES = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity", "opencode": "OpenCode"}
MANIFEST_LINE = re.compile(r"""^(\w+)\s*=\s*(?:"((?:[^"\\]|\\["\\])*)"|'([^']*)')\s*(?:#.*)?$""")


class Failure(Exception):
    """A bot's program that didn't start, as the arena says it: init."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason, self.message = reason, message


def label(name):
    """A bot's name as the site shows it (web/bot-names.js): claude-opus-5-5 is Claude Opus 5.5."""
    text = re.sub(r"^gpt-", "GPT\u2011", name, flags=re.I)
    text = re.sub(r"(\d)-(\d)(?=-|$)", r"\1.\2", text)
    text = " ".join(word[:1].upper() + word[1:] for word in text.split("-"))
    return re.sub(r"^Deepseek\b", "DeepSeek", text)


def manifest(archive):
    """A bot directory's run and build commands, from the bot.toml in its archive."""
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        member = next((m for m in tar.getmembers() if m.isfile() and m.name.lstrip("./") == "bot.toml"), None)
        if member is None:
            raise BenchmarkError("it has no bot.toml")
        text = tar.extractfile(member).read().decode("utf-8")
    found = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = MANIFEST_LINE.match(line)
        if not match:
            raise BenchmarkError(f"its bot.toml has a line it can't read: {line}")
        double, single = match.group(2), match.group(3)
        found[match.group(1)] = re.sub(r'\\(["\\])', r"\1", double) if double is not None else single
    if not found.get("run"):
        raise BenchmarkError("its bot.toml has no run command")
    return found["run"], found.get("build")


def install(docker, container, bot):
    """Puts a bot's files into its directory in the container and builds it
    there, as the arena does. Afterward its group can read the directory,
    and no bot can write to it."""
    directory, group = bot["directory"], str(bot["group"])
    docker.put(container, bot["archive"], directory)
    docker.run(container, "sh", "-c", OWN, "sh", group, directory)
    if bot["build"]:
        docker.run(container, "sh", "-c", COMMAND, "sh", directory, *shlex.split(bot["build"]),
                   user=f"{group}:{group}", workdir=directory, timeout=900)
    docker.run(container, "sh", "-c", LOCK, "sh", group, directory)


def language(run, build):
    """The language a bot is written in, as the bot index spells it, if its commands say."""
    first = (shlex.split(run) or [""])[0].rsplit("/", 1)[-1]
    if re.fullmatch(r"python[0-9.]*", first):
        return "python"
    if first == "node":
        return "javascript"
    words = (build or "").lower()
    for word, name in (("cargo", "rust"), ("rustc", "rust"), ("g++", "c++"), ("clang++", "c++"), ("go build", "go")):
        if word in words:
            return name
    return ""


def ratings(path):
    """A ratings table's rows by bot, or none if there is no table."""
    try:
        return {row["bot"]: row for row in json.loads(path.read_text(encoding="utf-8"))["ratings"]}
    except (OSError, ValueError, KeyError):
        return {}


def hosted_bots(season, only):
    """The bots to host, by name: the season's own, then its guests."""
    directory = SEASONS / season
    state_path = directory / "arena.json"
    if not state_path.is_file():
        raise BenchmarkError(f"there's no season {season} in {SEASONS}: give --season")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    index = json.loads(INDEX.read_text(encoding="utf-8"))
    rated, rated_guests = ratings(directory / "ratings.json"), ratings(directory / "guests" / "ratings.json")
    references = reference_bots(state["settings"], state["kit_commit"])
    found = {}
    for name, bot in state["bots"].items():
        if bot["kind"] == "reference":
            archive = references.get(name, {}).get("archive")
            known = index.get(name, {})
            title, about = known.get("name") or label(name), known.get("about", "")
        else:
            path = ENTRIES / bot["source"] / "submission.tar"
            archive = path.read_bytes() if path.is_file() else None
            record = json.loads((ENTRIES / bot["source"] / "entry.json").read_text(encoding="utf-8")) if archive else {}
            model, harness = record.get("model", "").split("/")[-1], record.get("harness", "")
            title = label(name)
            about = f"An LLM entry, built by {model} in {HARNESSES.get(harness, harness)}." if model else "An LLM entry."
        if archive is None:
            print(f"  {name}: its files aren't here, so it isn't hosted", flush=True)
            continue
        found[name] = {"kind": bot["kind"], "label": title, "about": about, "archive": archive, "rating": rated.get(name)}
    guest_state_path = directory / "guests" / "guests.json"
    guest_state = json.loads(guest_state_path.read_text(encoding="utf-8")) if guest_state_path.is_file() else {"bots": {}}
    for name in guest_state["bots"]:
        try:
            archive = guests.bots([name], state.get("track", TRACK))[name]["archive"]
        except BenchmarkError as e:
            print(f"  {name}: {e}, so it isn't hosted", flush=True)
            continue
        found[name] = {"kind": "guest", "label": name, "about": "", "archive": archive, "rating": rated_guests.get(name)}
    if only:
        missing = set(only) - set(found)
        if missing:
            raise BenchmarkError(f"--bot: {', '.join(sorted(missing))} isn't a bot or guest of {season}. "
                                 f"They are: {', '.join(found)}")
        found = {name: bot for name, bot in found.items() if name in only}
    bots = {}
    for group, (name, bot) in enumerate(found.items(), start=FIRST_GROUP):
        try:
            run, build = manifest(bot["archive"])
            if not shlex.split(run) or (build and not shlex.split(build)):
                raise BenchmarkError("its bot.toml has an empty command")
        except (BenchmarkError, tarfile.TarError, UnicodeDecodeError, ValueError) as e:
            print(f"  {name}: {e}, so it isn't hosted", flush=True)
            continue
        bots[name] = {**bot, "name": name, "run": run, "build": build, "language": language(run, build),
                      "group": group, "directory": f"{BOTS}/{name}"}
    return bots, state


def minute_bots(only):
    """Use the exact sources and arguments of the rated player, never a guest
    with the same name or a newer experiment from the results checkout."""
    from .minute import BUILDS, CodeBot
    selected = set(only or BUILDS)
    if selected - BUILDS.keys():
        raise BenchmarkError("Choose a 1 Minute Code bot with --bot: " + ", ".join(BUILDS))
    bots = {}
    for group, name in enumerate(BUILDS, FIRST_GROUP):
        if name not in selected:
            continue
        try:
            player = CodeBot(name)
            run, build = manifest(player.archive)
            command = shlex.join([*shlex.split(run), *player.run_args])
        except (BenchmarkError, tarfile.TarError, UnicodeDecodeError, ValueError) as exc:
            say(f"{name} will stay offline: {exc}")
            continue
        bots[name] = {
            "name": name, "label": label(name), "archive": player.archive, "build": build,
            "run": command, "env": player.run_env,
            "group": group, "directory": f"{BOTS}/{name}", "revision": BUILDS[name], "threads": player.threads,
        }
    if not bots:
        raise BenchmarkError("No requested 1 Minute Code builds are available. Check the linked results checkout.")
    return bots


def engine_file(site, path=None):
    """The engine the site's server runs, which it serves for this, so that
    this PC's copy plays as the site does. It is fetched to `path`, which
    changes only if the site's engine has, and then in one step: a game's
    copy of the engine may be starting from that file."""
    try:
        data = site.call("/bitbath_server.wasm", raw=True)
    except BenchmarkError as e:
        data, problem = b"", e
    if not data.startswith(b"\0asm"):
        raise BenchmarkError(f"{site.url} doesn't serve its server's engine at /bitbath_server.wasm, which hosting "
                             "needs: deploy the site's latest version first" + (f" ({problem})" if not data else ""))
    path = path or WORK / "engine.wasm"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_bytes() != data:
        fetched = path.with_name(path.name + ".new")
        fetched.write_bytes(data)
        os.replace(fetched, path)
    return path


def rules_of(setup):
    """The rule constants in a game's setup lines, by name."""
    found = {}
    for line in setup:
        parts = line.split()
        if len(parts) == 3 and parts[0] == "RULE" and re.fullmatch(r"-?\d+", parts[2]):
            found[parts[1]] = int(parts[2])
    return found


class Clock:
    """A bot's clock in one game, as the arena keeps it (SPEC §7): a bank,
    and an increment each turn, of which some of what it doesn't use goes
    into the bank."""

    def __init__(self, rules, league="fast"):
        if league == "minute":
            self.increment = 60000
            self.bank = self.cap = self.keep = 0
            return
        self.bank = rules.get("time_bank_ms", 5000)
        self.increment = rules.get("time_increment_ms", 1000)
        self.keep = rules.get("time_keep_pct", 50)
        self.cap = rules.get("time_bank_cap_ms", 10000)

    def available(self):
        return self.bank + self.increment

    def spend(self, used):
        if used <= self.increment:
            self.bank = min(self.cap, self.bank + (self.increment - used) * self.keep // 100)
        else:
            self.bank = max(0, self.bank - (used - self.increment))


class Referee:
    """This PC's copy of the site's engine, for one game (bench/referee.mjs)."""

    def __init__(self, engine):
        node = shutil.which("node")
        if not node:
            raise BenchmarkError("hosting needs Node.js, for its copy of the engine: install it from nodejs.org")
        self.process = subprocess.Popen([node, str(REFEREE), str(engine)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def ask(self, command):
        try:
            self.process.stdin.write(json.dumps(command).encode() + b"\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
        except OSError:
            line = b""
        if not line:
            raise BenchmarkError("this PC's copy of the engine stopped")
        answer = json.loads(line)
        if "error" in answer:
            raise BenchmarkError(f"this PC's copy of the engine: {answer['error']}")
        return answer

    def load(self, setup, checkpoint):
        self.ask({"load": {"setup": setup, "checkpoint": checkpoint}})

    def init(self, player):
        return self.ask({"init": player})["lines"]

    def turn(self, time_ms, bank_ms):
        return self.ask({"turn": [time_ms, bank_ms]})["lines"]

    def order(self, line):
        return self.ask({"order": line})["lines"]

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()


class Program:
    """A bot's program for one game, running in the container."""

    def __init__(self, args):
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.lines = queue.Queue()
        self.errors = deque(maxlen=20)
        threading.Thread(target=self._output, daemon=True).start()
        threading.Thread(target=self._errors, daemon=True).start()

    def _output(self):
        for raw in self.process.stdout:
            self.lines.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        self.lines.put(None)

    def _errors(self):
        for raw in self.process.stderr:
            self.errors.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, lines):
        try:
            self.process.stdin.write(("\n".join(lines) + "\n").encode())
            self.process.stdin.flush()
        except OSError:
            pass  # It has stopped, which reading its output shows.

    def read(self, seconds):
        """Its next line, or None once it has stopped. Raises queue.Empty if it says nothing in time."""
        return self.lines.get(timeout=max(0.001, seconds))

    def stderr(self):
        """The end of what it wrote to stderr, for saying why it stopped."""
        return " | ".join(line for line in list(self.errors)[-3:] if line)[-300:]


class Game:
    """A game against a hosted bot, as this PC plays it."""

    def __init__(self, summary):
        self.id, self.short = summary["id"], summary["id"][:8]
        self.bot, self.seat, self.player = summary["bot"], summary["seat"], summary["player"]
        self.program = self.referee = self.clock = None
        self.pending = None
        # Which of the site's engines its referee started from, as the host counts them.
        self.engine = 0
        self.user = self.group = self.work = None
        self.strikes = 0
        self.used = time.monotonic()
        # What last went wrong with it, said once, and when to try its turn again.
        self.trouble = None
        self.retry = 0


class Host:
    def __init__(self, args, site, bots, docker, container, engine):
        self.args, self.site, self.bots = args, site, bots
        self.league = getattr(args, "league", "fast")
        self.path = "/api/runner/host" + ("/minute" if self.league == "minute" else "")
        self.docker, self.container, self.engine = docker, container, engine
        self.built = {}
        self.building = {name: threading.Lock() for name in bots}
        self.games = {}
        self.busy = set()
        self.lock = threading.Lock()
        self.next_user = FIRST_USER
        # How many times the site's engine has changed under this PC's copy of it.
        self.engines = 0
        self.fetching = threading.Lock()

    def offered(self):
        """The bots the site offers: those that haven't failed to build."""
        rows = []
        for name, bot in self.bots.items():
            if isinstance(self.built.get(name), str):
                continue
            if self.league == "minute":
                if self.built.get(name) is True:
                    rows.append({"id": name, "build": bot["revision"], "threads": bot["threads"]})
                continue
            rating = bot["rating"] or {}
            rows.append({"id": name, "label": bot["label"], "kind": bot["kind"], "about": bot["about"],
                         "language": bot["language"], "elo": rating.get("rating"), "interval": rating.get("interval"),
                         "games": rating.get("games")})
        return rows

    def beat(self):
        self.site.call(self.path, {"bots": self.offered()})

    def build(self, bot):
        """Builds a bot in the container, the first time a game needs it, as the arena builds it."""
        name = bot["name"]
        with self.building[name]:
            done = self.built.get(name)
            if done is True:
                return
            if isinstance(done, str):
                raise BenchmarkError(done)
            say(f"building {name}")
            started = time.monotonic()
            try:
                install(self.docker, self.container, bot)
            except BenchmarkError as e:
                self.built[name] = f"{name} didn't build: {e}"[-2000:]
                say(f"{self.built[name]}. The site stops offering it.")
                raise BenchmarkError(self.built[name]) from None
            self.built[name] = True
            say(f"built {name} in {time.monotonic() - started:.0f} s")

    def start_program(self, game, bot, rules):
        """Starts the bot's program for a game, and gives it the game's init message."""
        self.stop_program(game)
        with self.lock:
            game.user = self.next_user
            self.next_user += 1
        game.group = bot["group"]
        game.work = f"{GAMES}/{game.short}-{game.user}"
        self.docker.run(self.container, "sh", "-c", 'mkdir -p "$1" && chown "$2:$3" "$1" && chmod 700 "$1"', "sh",
                        game.work, str(game.user), str(bot["group"]))
        game.program = Program([
            "docker", "exec", "-i", "--user", f"{game.user}:{bot['group']}", "--workdir", game.work,
            "--env", "PYTHONUNBUFFERED=1", *[arg for var in bot.get("env", ()) for arg in ("--env", var)],
            self.container, "sh", "-c", COMMAND, "sh", bot["directory"],
            *shlex.split(bot["run"])])
        game.program.send(game.referee.init(game.seat))
        wait = rules.get("init_ms", 10000) / 1000 + INIT_SLACK
        deadline = time.monotonic() + wait
        while True:
            try:
                line = game.program.read(deadline - time.monotonic())
            except queue.Empty:
                raise Failure("init", f"it didn't say READY within {wait:.0f} s") from None
            if line is None:
                raise Failure("init", "it stopped before it was ready" + (f": {game.program.stderr()}" if game.program.stderr() else ""))
            if line.strip() == "READY":
                return

    def stop_program(self, game, gameover=None, clean=True):
        program, game.program = game.program, None
        if program is None:
            return
        if gameover:
            program.send([gameover])
        try:
            program.process.stdin.close()
        except OSError:
            pass
        try:
            program.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            program.process.kill()
        if not clean:
            return
        # What it started may outlive Docker's client: every process of the
        # game's user goes, and its working directory with them.
        for command, user in ((["sh", "-c", "kill -9 -1 2>/dev/null; true"], f"{game.user}:{game.group}"),
                              (["rm", "-rf", game.work], None)):
            try:
                self.docker.run(self.container, *command, user=user, timeout=60)
            except BenchmarkError:
                pass

    def fetch_engine(self):
        """Fetches the site's engine again, since it changes when the site is
        deployed, and says so if it has. While the site can't be reached,
        this PC's copy stays as it is."""
        with self.fetching:
            try:
                before = self.engine.read_bytes()
                engine_file(self.site, self.engine)
                if self.engine.read_bytes() == before:
                    return
            except (BenchmarkError, OSError):
                return
            self.engines += 1
        say("the site's engine has changed since this PC fetched it, so it has the new one now")

    def load(self, game, data):
        """Loads the game, as the site sent it, into the game's copy of the
        engine. A game starts on the site's engine as it is then. An engine
        can't always read a game that a later one started, so a copy that
        can't read its game starts again from the site's engine as it is
        now, if that's another."""
        fetched = game.referee is None
        if fetched:
            self.fetch_engine()
        for again in (True, False):
            if game.referee is None:
                game.referee, game.engine = Referee(self.engine), self.engines
            try:
                return game.referee.load(data["setup"], data["checkpoint"])
            except BenchmarkError:
                if again and not fetched and game.engine == self.engines:
                    self.fetch_engine()
                if not again or game.engine == self.engines:
                    raise
                game.referee.close()
                game.referee = None

    def turn(self, game, lines, available):
        """Plays the bot's turn on this PC's engine: its orders, the seconds it
        took, and what went wrong, if anything, as (reason, message)."""
        program, referee = game.program, game.referee
        program.send(lines)
        start = time.monotonic()
        deadline = start + available / 1000 + (0 if self.league == "minute" else SLACK)
        orders = []
        while time.monotonic() < deadline:
            try:
                line = program.read(deadline - time.monotonic())
            except queue.Empty:
                break
            if line is None:
                return orders, time.monotonic() - start, ("crash", program.stderr() or "it stopped")
            line = line.strip()
            if not line or line == "D" or line.startswith("D "):
                continue
            if line.split()[0] == "END":
                return orders, time.monotonic() - start, None
            if len(orders) >= MAX_ORDERS or len(line.encode()) > MAX_LINE:
                program.send([f"ERR limit a hosted bot's turn has up to {MAX_ORDERS} orders of up to {MAX_LINE} bytes"])
                continue
            reply = referee.order(line)
            orders.append(line)
            program.send(reply)
        # Out of time. What it sends now is late, and it has a few seconds to end the turn.
        used = time.monotonic() - start
        late = time.monotonic() + LATE
        while True:
            try:
                line = program.read(late - time.monotonic())
            except queue.Empty:
                return orders, used, ("hang", f"it didn't end its turn in its {available / 1000:.1f} s")
            if line is None:
                return orders, used, ("crash", program.stderr() or "it stopped")
            line = line.strip()
            if line.split()[:1] == ["END"]:
                return orders, used, None
            if line and line != "D" and not line.startswith("D "):
                program.send(["ERR late the turn is over"])

    def choose(self, game, bot, data):
        """Run one turn and keep the exact submission until the site accepts it."""
        rules = rules_of(data["setup"])
        game.clock = game.clock or Clock(rules, self.league)
        self.load(game, data)
        if game.program is not None and game.program.process.poll() is not None:
            say(f"{game.short}: {bot['label']}'s program had stopped since its last turn, so it starts again, "
                "with nothing kept from before")
            self.stop_program(game)
        if game.program is None:
            self.start_program(game, bot, rules)
        available, bank = game.clock.available(), game.clock.bank
        orders, used, problem = self.turn(game, game.referee.turn(available, bank), available)
        spent = min(round(used * 1000), available)
        game.clock.spend(spent)
        return {"revision": data["game"]["revision"], "orders": orders, "timeMs": available,
                "usedMs": spent, "bankMs": bank}, problem

    def play(self, summary):
        """Plays a game's turn for its bot, and sends it to the site."""
        game = self.games[summary["id"]]
        bot = self.bots[game.bot]
        try:
            try:
                self.build(bot)
            except BenchmarkError as e:
                return self.forfeit(game, "init", str(e))
            data = self.site.call(f"{self.path}/games/{game.id}")
            info = data["game"]
            if info.get("league", "fast") != self.league:
                raise BenchmarkError("the game's league differs from the host's")
            if not info["botTurn"]:
                return
            # A dropped connection must not give a second clock or feed the
            # same observation to the bot again. A new revision supersedes it.
            if game.pending is None or game.pending[0]["revision"] != info["revision"]:
                game.pending = self.choose(game, bot, data)
            request, problem = game.pending
            sent = self.site.call(f"{self.path}/games/{game.id}/turns", request)
            game.pending = None
            orders, used = request["orders"], request["usedMs"] / 1000
            game.used = time.monotonic()
            rejected = f", {sent['rejected']} rejected" if sent["rejected"] else ""
            line = (f"{game.short} round {info['round']}: {bot['label']} gave {len(orders)} "
                    f"order{'' if len(orders) == 1 else 's'} in {used:.1f} s{rejected}")
            if problem:
                game.strikes += 1
                self.stop_program(game)
                say(f"{line}. Its program {'crashed' if problem[0] == 'crash' else 'hung'} "
                    f"({game.strikes} of {STRIKES} turns in a row): {problem[1]}")
                if game.strikes >= STRIKES and not sent["game"]["outcome"]:
                    return self.forfeit(game, *problem)
            else:
                game.strikes = 0
                say(line)
            game.trouble = None
            if sent["game"]["outcome"]:
                self.finish(game, sent["game"])
        except Failure as failure:
            # Its program didn't start. The turn stays the bot's, and the next look tries again.
            game.strikes += 1
            self.stop_program(game)
            say(f"{game.short}: {bot['label']} didn't start ({game.strikes} of {STRIKES} tries): {failure.message}")
            if game.strikes >= STRIKES:
                self.forfeit(game, failure.reason, failure.message)
        except BenchmarkError as e:
            # Said once, until something changes, and tried again in a while.
            if str(e) != game.trouble:
                say(f"{game.short}: {e}. Trying its turn again every {RETRY} s.")
                game.trouble = str(e)
            game.retry = time.monotonic() + RETRY
        finally:
            with self.lock:
                self.busy.discard(game.id)

    def forfeit(self, game, reason, message):
        """The bot gives the game up."""
        try:
            sent = self.site.call(f"{self.path}/games/{game.id}/resign", {"reason": reason, "message": message})
        except BenchmarkError as e:
            say(f"{game.short}: couldn't give the game up: {e}")
            return
        say(f"{game.short}: {self.name(game)} gives the game up ({reason}): {message}")
        self.finish(game, sent["game"])

    def name(self, game):
        bot = self.bots.get(game.bot)
        return bot["label"] if bot else game.bot

    def finish(self, game, info):
        """A game that's over: says how it ended, and stops its program."""
        result = info.get("result") or {}
        winner, reason = result.get("winner"), result.get("reason", "")
        who = ("a draw" if winner == 0 else f"{self.name(game)} won" if winner == game.seat
               else f"{game.player} won" if winner else "it ended")
        say(f"{game.short} is over in round {result.get('round', info.get('round'))}: {who}" + (f" ({reason})" if reason else ""))
        self.stop_program(game, gameover=f"GAMEOVER {winner} {reason}" if winner is not None else None)
        if game.referee:
            game.referee.close()
        with self.lock:
            self.games.pop(game.id, None)

    def look(self, pool):
        """Looks at the games once: starts the bots' turns that are waiting,
        and lets go of the games that are over. Returns how many are going."""
        listed = self.site.call(f"{self.path}/games")["games"]
        now = time.monotonic()
        for summary in listed:
            with self.lock:
                game = self.games.get(summary["id"])
                if game is None:
                    game = self.games[summary["id"]] = Game(summary)
                    if game.bot in self.bots:
                        say(f"{game.short}: {game.player} plays {self.name(game)}, {'rated' if summary['rated'] else 'unrated'}. "
                            f"{self.name(game)} moves {'first' if game.seat == 1 else 'second'}.")
                    else:
                        say(f"{game.short}: {game.player}'s game against {game.bot} waits, since this run doesn't host it")
                # A game against a bot that another run hosted waits for one that hosts it again.
                waiting = (summary["botTurn"] and game.bot in self.bots and game.id not in self.busy
                           and now >= game.retry)
                if waiting:
                    self.busy.add(game.id)
            if waiting:
                pool.submit(self.play, summary)
            elif game.program and game.id not in self.busy and now - game.used > IDLE_CLOSE:
                if self.league == "minute":
                    # The referee can restore the site's latest checkpoint.
                    # The bot's observations and beliefs live only in its process.
                    if game.referee:
                        game.referee.close()
                        game.referee = None
                    continue
                self.stop_program(game)
                say(f"{game.short}: stopped {self.name(game)}'s program, which waited ten minutes for its turn. "
                    "It starts again when its turn comes.")
        going = {summary["id"] for summary in listed}
        for game in [g for g in list(self.games.values()) if g.id not in going and g.id not in self.busy]:
            try:
                self.finish(game, self.site.call(f"{self.path}/games/{game.id}")["game"])
            except BenchmarkError as e:
                say(f"{game.short}: {e}")
        return len(listed)

    def close(self):
        """Stops the games' programs. Removing the container cleans up after them."""
        for game in list(self.games.values()):
            self.stop_program(game, clean=False)
            if game.referee:
                game.referee.close()


def run(args):
    directory = WORK / args.league
    stop = directory / "stop"
    if args.stop:
        directory.mkdir(parents=True, exist_ok=True)
        stop.touch()
        say(f"asked the local {args.league} host to stop after any active turns")
        return
    with lock(directory):
        stop.unlink(missing_ok=True)
        serve(args, directory, stop)


def serve(args, directory, stop):
    # Names like GPT‑6 have a character a Windows console may not have:
    # it prints as ? there rather than stopping the run.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    if args.jobs < 1:
        raise BenchmarkError("--jobs: give at least 1")
    if not shutil.which("node"):
        raise BenchmarkError("hosting needs Node.js, for its copy of the engine: install it from nodejs.org")
    site = Site(*settings(args))
    if args.league == "minute":
        if args.season:
            raise BenchmarkError("--season is for Fast games")
        bots = minute_bots(args.bot)
    else:
        season = args.season or current_season()
        bots, state = hosted_bots(season, args.bot)
        if not bots:
            raise BenchmarkError(f"{season} has no bots to host")
    engine = engine_file(site, directory / "engine.wasm")
    docker = Docker(tracks.image(TRACK), cpus=args.cpus, memory=args.memory)
    image = docker.preflight(TRACK)
    if args.league == "fast":
        if image["kit_sha256"] != state.get("kit_sha256"):
            say(f"{season} was played with another kit than {tracks.image(TRACK)} holds, so its bots may play a little "
                "differently here")
        kinds = [sum(b["kind"] == kind for b in bots.values()) for kind in ("reference", "entry", "guest")]
        say(f"hosting {len(bots)} bots of {season} for {site.url}: {kinds[0]} reference bots, {kinds[1]} LLM entries "
            f"and {kinds[2]} guests. Each is built the first time a game needs it. Ctrl+C stops it, and the site stops "
            "offering them.")
    else:
        say(f"1 Minute on {site.url}, {args.jobs} jobs: " + ", ".join(bots))
    with docker:
        container = docker.offline("host", user="0:0", caps=CAPABILITIES, pids=4096)
        docker.run(container, "mkdir", "-p", BOTS, GAMES)
        host = Host(args, site, bots, docker, container, engine)
        if args.league == "minute":
            for name, bot in list(bots.items()):
                if stop.exists():
                    return
                try:
                    host.build(bot)
                except BenchmarkError:
                    # An existing game must wait for a working build, never forfeit.
                    del bots[name]
            if not bots:
                raise BenchmarkError("None of the requested 1 Minute bots built successfully")
        pool = ThreadPoolExecutor(args.jobs)
        last_beat, trouble = None, None
        try:
            while not stop.exists():
                try:
                    if last_beat is None or time.monotonic() - last_beat >= BEAT:
                        docker.run(container, "true", timeout=10)
                        host.beat()
                        if last_beat is None:
                            say(f"{args.league} host online at {site.url}")
                        last_beat = time.monotonic()
                    going = host.look(pool)
                    if trouble:
                        say("the site answers again")
                        trouble = None
                except BenchmarkError as e:
                    going = 0
                    # Said once, until something changes.
                    if str(e) != trouble:
                        say(f"{e}. Trying again.")
                        trouble = str(e)
                time.sleep(BUSY_POLL if going else IDLE_POLL)
        finally:
            try:
                site.call(host.path, {"bots": []})
                say(f"told the site the {args.league} host is offline")
            except BenchmarkError:
                pass
            # A turn being played is finished and sent, rather than cut off.
            if host.busy:
                say("finishing the turns being played")
            pool.shutdown(wait=True, cancel_futures=True)
            host.close()
