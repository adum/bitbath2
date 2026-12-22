"""Uploads: bots that players upload to the site, played here as Islets guests.

Use --league minute for the independent 1 Minute queue (minute_uploads.py).
The default Fast runner works as follows.

Players upload a bot on the site's My bots page, or with web/bitbath_upload.py
(site/uploads.mjs keeps each version). `python benchmark.py uploads` runs on the
machine that holds the arena, and every ten seconds (--every):

1. Fetches each new version and adds it as a guest, `<name>-v<version>`, as
   `guest add --as-is` does: built and played against itself in the track's
   image, with no network. A Python file that imports one of the repository's
   (kits/python/bitbath.py, a bot it builds on) and doesn't bring it gets it.
   A version that fails the check is marked failed, with the check's output.
2. Plays every uploaded version that hasn't played yet, with all the uploads
   rated before it, as `arena --guest` does: against the whole season's field
   and each other, on the season's first five seeds (--seeds), both ways
   round. The season's other guests are left as they are. While the games
   are played, it says every five minutes how many are done and how the new
   versions are doing, and the My bots page shows the count.
3. Posts the guests' table (arena/<season>/guests/ratings.json) back, which
   rates the uploads on the site, and says where each new version stands.
4. Publishes the games the site's bot pages show, with their replays: the
   season's own, and the uploads'. It sends only those the site doesn't have,
   when it starts and after each arena run.

It asks for the runner token once, the BITBATH_RUNNER_TOKEN secret the site is
deployed with, and keeps it in ~/.bitbath/runner.json.
"""

import ast
import base64
import getpass
import gzip
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

from .sandbox import ROOT, BenchmarkError

SITE = "https://bitbath-arena.adum.workers.dev"
HOME = Path.home() / ".bitbath"
SETTINGS = HOME / "runner.json"
WORK = HOME / "uploads"
TRACK = "islets"
SEASONS = ROOT / "arena"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Where a Python file's imports are looked for, in the repository.
LIBRARIES = [ROOT / "kits" / "python", ROOT / "bots"]


def say(text):
    print(f"[{datetime.now():%H:%M:%S}] {text}", flush=True)


def settings(args, *, verify=None):
    """The site's address and the runner token, from the command line, the
    environment, or ~/.bitbath/runner.json, where they are kept once asked for."""
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    site = (getattr(args, "site", None) or os.environ.get("BITBATH_SITE") or saved.get("site") or SITE).rstrip("/")
    token = os.environ.get("BITBATH_RUNNER_TOKEN") or (saved.get("token") if saved.get("site") == site else None)
    prompted = not token or getattr(args, "new_token", False)
    if prompted:
        print(f"The runner token is the BITBATH_RUNNER_TOKEN secret that {site} is deployed with: "
              "the same string in both places.")
        try:
            token = getpass.getpass("Runner token: ").strip()
        except EOFError:
            raise BenchmarkError("give the runner token interactively or set BITBATH_RUNNER_TOKEN") from None
        if not token:
            raise BenchmarkError("the runner needs the site's runner token")
    if verify:
        verify(Site(site, token))
    # A one-off environment override for an eval shouldn't replace a saved token.
    if (prompted or not verify) and saved != {"site": site, "token": token}:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps({"site": site, "token": token}, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(SETTINGS, 0o600)
        except OSError:
            pass
    return site, token


class Site:
    def __init__(self, url, token):
        self.url, self.token = url, token

    def call(self, path, data=None, raw=False):
        request = urllib.request.Request(self.url + path, data=None if data is None else json.dumps(data).encode(),
                                         method="GET" if data is None else "POST")
        request.add_header("Authorization", "Bearer " + self.token)
        request.add_header("User-Agent", "bitbath-runner/1")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            worker = self.url.split("//")[-1].split(".")[0]
            if error.code == 503 and "BITBATH_RUNNER_TOKEN" in detail:
                raise BenchmarkError(
                    f"{self.url} has no runner token yet. Give its Worker a secret named BITBATH_RUNNER_TOKEN, set to "
                    f"the token this runner keeps in {SETTINGS}: in the Cloudflare dashboard, Workers & Pages > "
                    f"{worker} > Settings > Variables and Secrets. This keeps trying, and starts once the site has it"
                ) from None
            if error.code == 401 and path.startswith("/api/runner/"):
                raise BenchmarkError(
                    f"{self.url}'s BITBATH_RUNNER_TOKEN isn't the token this runner has. Run it with --new-token "
                    "to give it the site's"
                ) from None
            raise BenchmarkError(f"{self.url}{path} answered {error.code}: {detail}") from None
        except urllib.error.URLError as error:
            raise BenchmarkError(f"couldn't reach {self.url}: {error.reason}") from None
        except (OSError, http.client.HTTPException) as error:
            raise BenchmarkError(f"connection to {self.url} interrupted: {error}") from None
        return body if raw else json.loads(body)

    def uploads(self, *statuses, league="fast"):
        rows = self.call("/api/runner/uploads?league=" + league + "&status=" + ",".join(statuses))["uploads"]
        # An earlier site may ignore the league parameter and return Fast jobs.
        return [u for u in rows if u.get("league", "fast") == league]

    def mark(self, upload, status, message=""):
        self.call(f"/api/runner/uploads/{upload['id']}",
                  {"league": upload.get("league", "fast"), "status": status, "message": message})


def current_season():
    """The Islets season the homepage shows, from web/islets-standings.js."""
    text = (ROOT / "web" / "islets-standings.js").read_text(encoding="utf-8")
    found = re.search(r'"season":\s*"([^"]+)"', text)
    if not found:
        raise BenchmarkError("web/islets-standings.js names no season: give --season")
    return found.group(1)


def benchmark(*args):
    """A benchmark.py command, as (its exit code, its output)."""
    command = [sys.executable, "-u", str(ROOT / "benchmark.py"), *args]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.returncode, ANSI.sub("", done.stdout + done.stderr)


def arena(args, log, follow):
    """Runs `benchmark.py arena` with these arguments. Its output goes to the
    log as it comes, and each line of it to `follow`. Returns its exit code
    and its last line."""
    command = [sys.executable, "-u", str(ROOT / "benchmark.py"), "arena", *args]
    last = ""
    with open(log, "w", encoding="utf-8") as out, subprocess.Popen(
            command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}) as process:
        try:
            for line in process.stdout:
                out.write(line)
                out.flush()
                line = ANSI.sub("", line).strip()
                if line:
                    last = line
                    try:
                        follow(line)
                    except Exception as error:  # what it says is only news, and the games go on without it
                        say(f"couldn't follow the arena's output any further: {error!r}")
                        follow = lambda line: None
        except BaseException:
            # Ctrl+C reaches the arena as well, which takes a moment to stop its container.
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
            raise
    return process.returncode, last


# How often, in seconds, the runner says how an arena run's games are going.
PROGRESS_EVERY = 300
# The lines of the arena's output that it follows: the heading of a
# tournament, and each game as it ends.
HEADING = re.compile(r"(\d+) bots, (\d+) maps: (\d+) games, (\d+) already played")
GAME = re.compile(r"\[\s*(\d+)/(\d+)\] \S+ seed \d+: (\S+) (beat|and) (\S+)")


def minutes(seconds):
    """A stretch of time as a person reads it: 1 min, 40 min, or 1 h 25 min."""
    whole = max(1, round(seconds / 60))
    return f"{whole} min" if whole < 60 else f"{whole // 60} h" + (f" {whole % 60} min" if whole % 60 else "")


class Progress:
    """Follows an arena run's output, and says how it's going: when it checks
    the bots, how many games the guests have to play, every few minutes how
    many are done, and when they all are. It counts the wins, losses and
    draws of `new`, the guests that are playing for the first time, and
    gives `tell` each count to put on the site."""

    def __init__(self, new, jobs, tell=lambda text: None):
        self.new = {name: [0, 0, 0] for name in new}
        self.jobs, self.tell = jobs, tell
        self.checking = self.guests = False
        self.total = None
        self.started = self.said = 0.0

    def __call__(self, line):
        if line.startswith("Checking "):
            if not self.checking:
                self.checking = True
                say("checking the bots in the arena's container")
        elif line.endswith("fails its check and sits this tournament out"):
            say(f"{line.split()[0]} fails its check in the arena, and sits this run out")
        elif line.startswith("Now the guests:"):
            self.guests = True
        elif self.guests and self.total is None and (found := HEADING.match(line)):
            _, _, games, played = map(int, found.groups())
            self.total = games - played
            self.started = self.said = time.monotonic()
            say(f"playing {self.total} games, {self.jobs} at a time" if self.total else "no games left to play")
        elif self.total and (found := GAME.match(line)):
            done, (first, verb, second) = int(found[1]), found.groups()[2:]
            for name, column in ((first, 0), (second, 1)) if verb == "beat" else ((first, 2), (second, 2)):
                if name in self.new:
                    self.new[name][column] += 1
            now = time.monotonic()
            if done >= self.total:
                say(f"played all {self.total} games in {minutes(now - self.started)}" + self.record())
            elif now - self.said >= PROGRESS_EVERY:
                self.said = now
                count = (f"{done} of {self.total} games played, "
                         f"about {minutes((now - self.started) / done * (self.total - done))} to go")
                say(count + self.record())
                self.tell(count)

    def record(self):
        return "".join(f". {name}: {won} won, {lost} lost" + (f", {drawn} drawn" if drawn else "")
                       for name, (won, lost, drawn) in self.new.items())


def standings(season, rows, uploads, new):
    """Where each new upload stands, as its page on the site ranks it: among
    the season's own bots and the uploads."""
    path = SEASONS / season / "ratings.json"
    field = json.loads(path.read_text(encoding="utf-8"))["ratings"] if path.is_file() else []
    guests = {u["guest"] for u in uploads}
    ratings = [r["rating"] for r in field] + [r["rating"] for r in rows if r["bot"] in guests]
    for upload in new:
        row = next(r for r in rows if r["bot"] == upload["guest"])
        rank = 1 + sum(round(rating) > round(row["rating"]) for rating in ratings)
        interval = (f" (95% interval {round(row['interval'][0])}..{round(row['interval'][1])})"
                    if row.get("interval") else "")
        drawn = f", {row['draws']} drawn" if row["draws"] else ""
        yield (f"{upload['guest']}: Elo {round(row['rating'])}{interval}, #{rank} of {len(ratings)} bots, "
               f"from {row['games']} games: {row['wins']} won, {row['losses']} lost{drawn}")


def docker_ready():
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def imports(path):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def complete(folder):
    """Copies into a bot's folder the repository's Python files that the
    files at its top import, directly or not, and it doesn't bring. Returns
    their names."""
    added, todo = [], sorted(folder.glob("*.py"))
    while todo:
        for module in sorted(imports(todo.pop())):
            name = module + ".py"
            if (folder / name).exists():
                continue
            found = next((place / name for place in LIBRARIES if (place / name).is_file()), None)
            if found:
                shutil.copyfile(found, folder / name)
                added.append(name)
                todo.append(folder / name)
    return added


def unpack(upload, data):
    """The upload's files in a folder of their own, and that folder. A zip
    that holds one folder, as zipping a folder makes, is taken from inside it."""
    from . import guests
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,23}-v[1-9][0-9]*", upload["guest"]):
        raise BenchmarkError("invalid upload name")
    if hashlib.sha256(data).hexdigest() != upload["sha256"]:
        raise BenchmarkError("the archive doesn't match the upload")
    folder = WORK / upload["guest"]
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    zipped = WORK / (upload["guest"] + ".zip")
    zipped.write_bytes(data)
    try:
        with zipfile.ZipFile(zipped) as archive:
            size = sum(item.file_size for item in archive.infolist())
            if size > guests.MAX_BYTES:
                raise guests.too_large(size)
            for item in archive.infolist():
                path = item.filename.replace("\\", "/")
                if path.startswith("/") or ":" in path or ".." in path.split("/"):
                    raise BenchmarkError("the zip contains an invalid path")
            archive.extractall(folder)
    except BenchmarkError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError):
        raise BenchmarkError("the zip could not be opened or extracted") from None
    inside = [p for p in folder.iterdir() if p.name != "__MACOSX"]
    if len(inside) == 1 and inside[0].is_dir() and not (folder / "bot.toml").exists():
        return inside[0]
    return folder


def add(site, upload):
    """Makes an upload a guest. Returns whether it is one."""
    guest = upload["guest"]
    if (ROOT / "guests" / guest / "guest.json").is_file():
        return True
    say(f"{guest}: building and checking {upload['owner']}'s upload")
    site.mark(upload, "building", "Being built and played against itself in the arena's image, with no network.")
    try:
        folder = unpack(upload, site.call(f"/api/runner/uploads/{upload['id']}/archive", raw=True))
        added = complete(folder)
    except BenchmarkError as error:
        site.mark(upload, "failed", str(error))
        return False
    args = ["guest", "add", guest, str(folder), "--track", TRACK, "--as-is", "--by", upload["owner"],
            "--how", f"Uploaded to the site's My bots page by {upload['owner']}, as {upload['name']} v{upload['version']}."]
    if upload.get("run"):
        args += ["--run", upload["run"]] + (["--build", upload["build"]] if upload.get("build") else [])
    code, output = benchmark(*args)
    if code:
        # --no-check is for whoever adds a guest by hand, not for the uploader.
        lines = [line for line in output.strip().splitlines() if line.strip() and "--no-check" not in line]
        say(f"{guest}: failed: {lines[-1] if lines else 'no output'}")
        site.mark(upload, "failed", "\n".join(lines[-40:]) or f"guest add stopped with exit code {code}")
        return False
    note = f", with {', '.join(added)} from the repository" if added else ""
    site.mark(upload, "playing", f"Built and checked{note}. Its games against the field are next.")
    say(f"{guest}: checked{note}")
    return True


def play(site, season, uploads, jobs, seeds):
    """Plays the uploads in the arena as guests, and posts the guests' table."""
    names = [u["guest"] for u in uploads]
    log = WORK / f"arena-{datetime.now():%Y%m%d-%H%M%S}.log"
    new = [u for u in uploads if u["status"] == "playing"]
    for upload in new:
        site.mark(upload, "playing", f"Playing its games in {season}, against the field and the other uploads.")
    say(f"starting an arena run in {season} for {', '.join(u['guest'] for u in new)}, with {len(names)} uploads in all, "
        f"on the first {seeds} seeds; its output goes to {log}")

    def tell(count):
        for upload in new:
            try:
                site.mark(upload, "playing", f"Playing its games in {season}: {count}.")
            except Exception:
                pass  # the count is only news, and the next one comes in a few minutes

    code, last = arena(["--track", TRACK, "--season", season, "--allow-other-kits", "--keep-seasons",
                        "--jobs", str(jobs), "--guest-seeds", str(seeds),
                        *[a for name in names for a in ("--guest", name)]],
                       log, Progress([u["guest"] for u in new], jobs, tell))
    table = SEASONS / season / "guests" / "ratings.json"
    if code or not table.is_file():
        say(f"the arena stopped with exit code {code}: {last or 'no output'}")
        for upload in new:
            site.mark(upload, "playing", "The arena run stopped before its games were done. The runner tries again.")
        return False
    rows = json.loads(table.read_text(encoding="utf-8"))["ratings"]
    # A version that passed its check as a guest and fails it in the arena sits the run out,
    # and would only sit out the next one too.
    rated = {r["bot"] for r in rows}
    record = table.parent / "guests.json"
    failed = json.loads(record.read_text(encoding="utf-8")).get("failed_checks", {}) if record.is_file() else {}
    for upload in [u for u in new if u["guest"] not in rated]:
        why = failed.get(upload["guest"], "")
        site.mark(upload, "failed", f"It failed its check in the arena, so it played no games.\n\n{why}".strip())
        say(f"{upload['guest']}: failed its check in the arena, and is marked failed")
    keep = ("bot", "rating", "interval", "games", "wins", "draws", "losses")
    updated = site.call("/api/runner/ratings", {"season": season, "rows": [{k: r[k] for k in keep} for r in rows]})
    say(f"posted the guests' table: {updated['updated']} uploads rated")
    for line in standings(season, rows, uploads, [u for u in new if u["guest"] in rated]):
        say(line)
    publish(site, season)
    return True


# What the site takes in one request: a few hundred KB keeps each one quick for the Worker.
PUBLISH_GAMES = 50
PUBLISH_BYTES = 400_000
MAX_REPLAY = 1_500_000


def publish(site, season):
    """Sends the site the season's games it doesn't have yet, for its bot pages:
    the field's own (arena/<season>/games.jsonl), and the uploads' among the
    guests' (arena/<season>/guests/games.jsonl), each replay gzipped."""
    root = SEASONS / season
    try:
        have = set(site.call("/api/runner/games?season=" + season)["names"])
        uploads = {u["guest"] for u in site.uploads("playing", "rated")}
    except BenchmarkError as error:
        warn(f"couldn't publish the games of {season}: {error}")
        return
    games = {}
    for folder, wanted in ((root, lambda g: True), (root / "guests", lambda g: g["p1"] in uploads or g["p2"] in uploads)):
        log = folder / "games.jsonl"
        if not log.is_file():
            continue
        for line in log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            game = json.loads(line)
            name = Path(game["replay"]).parent.name
            if name not in have and wanted(game):
                games[name] = (folder, game)
    if not games:
        return
    say(f"publishing {len(games)} games of {season} for the bot pages")
    batch, size, sent = [], 0, 0
    try:
        for name, (folder, game) in sorted(games.items()):
            path = folder / game["replay"]
            if not path.is_file():
                continue
            replay = base64.b64encode(gzip.compress(path.read_bytes(), 6)).decode()
            if len(replay) > MAX_REPLAY:
                say(f"{name}: its replay is too big to publish")
                continue
            if batch and (len(batch) >= PUBLISH_GAMES or size + len(replay) > PUBLISH_BYTES):
                site.call("/api/runner/games", {"season": season, "games": batch})
                sent += len(batch)
                batch, size = [], 0
            batch.append({"name": name, "p1": game["p1"], "p2": game["p2"], "seed": game["seed"],
                          "winner": game.get("winner") or 0, "round": game["round"], "reason": game["reason"],
                          "replay": replay})
            size += len(replay)
        if batch:
            site.call("/api/runner/games", {"season": season, "games": batch})
            sent += len(batch)
    except BenchmarkError as error:
        warn(f"published {sent} games of {season}, then: {error}. The rest go next time")
        return
    say(f"published {sent} games of {season}")


# The runner looks every few seconds, so a warning that holds is said once,
# until something else is said.
said = None
# After an arena run that stops early, it waits this long to try again.
ARENA_RETRY = 600
retry_at = 0.0


def warn(text):
    global said
    if text != said:
        say(text)
        said = text


def cycle(site, season, jobs, seeds):
    global retry_at, said
    # Most of the time there's nothing to do, and finding that out is one request.
    pending = site.uploads("waiting", "building", "playing")
    if not pending:
        said = None
        return
    if not docker_ready():
        warn("Docker isn't running, so uploads can't be built or played. Waiting for it.")
        return
    for upload in pending:
        if upload["status"] in ("waiting", "building"):
            add(site, upload)
    fresh = site.uploads("playing")
    if not fresh:
        return
    everyone = [u for u in site.uploads("playing", "rated") if (ROOT / "guests" / u["guest"] / "guest.json").is_file()]
    missing = {u["guest"] for u in fresh} - {u["guest"] for u in everyone}
    if missing:
        warn(f"{', '.join(sorted(missing))}: marked to play, but not a guest here, as if added on another machine")
    if not any(u["status"] == "playing" for u in everyone):
        return
    if time.time() < retry_at:
        warn(f"the last arena run stopped early: trying again at {datetime.fromtimestamp(retry_at):%H:%M}")
        return
    if not play(site, season, everyone, jobs, seeds):
        retry_at = time.time() + ARENA_RETRY


def lock(directory=None):
    """Allow one runner at a time in each working directory."""
    directory = directory or WORK
    directory.mkdir(parents=True, exist_ok=True)
    handle = open(directory / "runner.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise BenchmarkError(f"another runner is running: {directory / 'runner.lock'} is locked") from None
    return handle


def run(args):
    minute = args.league == "minute"
    if minute and args.season:
        raise BenchmarkError("--season applies only to Fast uploads")
    seeds = args.seeds if args.seeds is not None else (1 if minute else 5)
    if seeds < 1:
        raise BenchmarkError("--seeds: give at least 1")
    site = Site(*settings(args))
    if minute:
        from . import minute_uploads
    season = "islets-minute" if minute else args.season or current_season()
    held = lock(WORK / "minute" if minute else WORK)
    say(f"runner for {site.url}, playing uploads in season {season}" + ("" if args.once else f", every {args.every} s"))
    try:
        if not minute:
            publish(site, season)
        while True:
            try:
                if minute:
                    minute_uploads.cycle(site, seeds)
                else:
                    cycle(site, season, args.jobs, seeds)
            except BenchmarkError as error:
                warn(f"error: {error}")
                if args.once:
                    raise
            if args.once:
                return
            time.sleep(args.every)
    finally:
        held.close()
