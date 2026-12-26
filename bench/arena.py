"""The arena: a track's sealed entries and reference bots play a tournament in
one container with no network. Each bot's files belong to a user of its own
there, so no bot can read another's code, working files, or the replays.

Guests (bench/guests.py) can play the same field. Their games are kept apart
from the season's own, which they leave as they are."""

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import guests, tracks
from .leaderboard import refresh as refresh_leaderboard
from .rated import refresh_players
from .process import run_process
from .run import ENTRIES, bot_name, now, write_json
from .sandbox import ROOT, BenchmarkError, Docker, archive_of, extract_archive

# What a season keeps of its track's settings: what was played.
SETTINGS = ("references", "python_kit", "maps", "check_config", "anchor")
SEASONS = ROOT / "arena"
HOME = "/workspace/arena"
BITBATH = "/workspace/target/release/bitbath"
# Where the games that guests play go, in a season and in the container:
# beside the season's own results, and never among them.
GUEST_RESULTS = "guests"
GUEST_OUT = f"{HOME}/guests"
# What root needs in the arena container: to hand files to the bots' users,
# to start and stop their programs, and to read their directories.
CAPABILITIES = ("SETUID", "SETGID", "CHOWN", "KILL", "DAC_OVERRIDE", "FOWNER")
FIRST_UID = 2001
MAX_RESULTS_BYTES = 4 * 1024**3


def committed(commit, path):
    """A file as it is in a commit. The reference bots and the rule presets
    come from the image's kit commit, so they match its engine."""
    done = subprocess.run(["git", "show", f"{commit}:{path}"], cwd=ROOT, capture_output=True)
    if done.returncode:
        raise BenchmarkError(f"{path} isn't in commit {commit[:12]}, which the image's kit was built from")
    return done.stdout


def reference_files(spec, read, kit):
    """A reference bot's directory as {name: contents}: its files side by
    side, the Python kit beside them if any of them is Python, and a bot.toml
    with its commands. `read` gives a repository file's contents."""
    paths, run, build = tracks.reference(spec)
    files = {Path(path).name: read(path) for path in paths}
    if len(files) < len(paths):
        raise BenchmarkError(f"two of these files have one name: {', '.join(paths)}")
    if any(path.endswith(".py") for path in paths):
        files["bitbath.py"] = read(kit)
    manifest = f'run = "{run}"\n' + (f'build = "{build}"\n' if build else "")
    files["bot.toml"] = manifest.encode()
    return files


def reference_bots(settings, commit):
    """The reference bots, each as a bot directory."""
    bots = {}
    for name, spec in settings["references"].items():
        files = reference_files(spec, lambda path: committed(commit, path), settings["python_kit"])
        bots[name] = {"kind": "reference", "source": tracks.reference(spec)[0][0], "archive": archive_of(files)}
    return bots


def chosen_names(options, state):
    """The names that entries play under where it isn't their own, as {entry
    id: name}: the names a season already has their games under, and those
    its --name options give."""
    names = {bot["source"]: name for name, bot in state["bots"].items() if bot["kind"] == "entry"}
    for option in options:
        entry, _, name = option.partition("=")
        if not entry or bot_name(name) != name:
            raise BenchmarkError(f"--name {option}: write it as ID=NAME, with a name of up to 32 letters, digits, "
                                 "'-' and '_'")
        if names.get(entry, name) != name:
            raise BenchmarkError(f"the season has games for entry {entry} as '{names[entry]}', "
                                 f"so it can't play there as '{name}'")
        names[entry] = name
    return names


def sealed_entries(only, image, allow_other_kits, names=None):
    """The image's track's sealed entries, or those named in `only`, as bots
    by name. `names` gives the entries that play under another name than
    their own."""
    names = names or {}
    bots = {}
    for path in sorted(ENTRIES.glob("*/entry.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if only and record["id"] not in only:
            continue
        built_for = record.get("track", tracks.FIRST)
        if built_for != image["track"]:
            # A bot built for another game has no place in this tournament.
            if only:
                raise BenchmarkError(f"entry {record['id']} was built for the {built_for} track")
            continue
        if not record.get("sealed"):
            if only:
                raise BenchmarkError(f"entry {record['id']} isn't sealed: its check failed, or its run didn't finish")
            continue
        archive = (path.parent / "submission.tar").read_bytes()
        if hashlib.sha256(archive).hexdigest() != record["submission_sha256"]:
            raise BenchmarkError(f"entry {record['id']}: submission.tar isn't the file that was sealed")
        if record["image"]["kit_sha256"] != image["kit_sha256"] and not allow_other_kits:
            raise BenchmarkError(f"entry {record['id']} was built from another kit than this image's; "
                                 "pass --allow-other-kits to play it anyway")
        name = names.get(record["id"], record["name"])
        if name in bots:
            raise BenchmarkError(f"entries {bots[name]['source']} and {record['id']} are both named '{name}': "
                                 "choose which to play with --entry, or give one another name with --name ID=NAME")
        bots[name] = {"kind": "entry", "source": record["id"], "archive": archive}
    missing = set(only) - {bot["source"] for bot in bots.values()}
    if missing:
        raise BenchmarkError(f"no entry named {', '.join(sorted(missing))} in {ENTRIES}")
    return bots


def stream(container, command, log, *, timeout):
    """Runs a long command in the arena container, showing its output."""
    done = run_process(["docker", "exec", "--workdir", f"{HOME}/work", container, *command],
                       stdout=log, stderr=log.with_suffix(".stderr.txt"), timeout=timeout, echo=True)
    if done.stop or done.returncode:
        detail = log.with_suffix(".stderr.txt").read_text(errors="replace").strip()[-2000:]
        raise BenchmarkError(f"{' '.join(command[:2])} {'was cut off' if done.stop else 'failed'}: {detail}")


def download(container, source, destination):
    """Copies the results in one of the container's directories out: the
    games, the ratings, and every replay. The bots' working directories
    stay behind."""
    script = ("cd \"$1\" && find . -name games.jsonl -o -name ratings.json -o -name replay.bbr "
              "| tar -cf - -T -")
    with tempfile.TemporaryDirectory(prefix="bb-results-") as temporary:
        path = Path(temporary) / "results.tar"
        done = run_process(["docker", "exec", container, "sh", "-c", script, "sh", source],
                           stdout=path, stderr=Path(temporary) / "stderr", timeout=1800,
                           max_output=MAX_RESULTS_BYTES)
        if done.stop or done.returncode:
            raise BenchmarkError("couldn't copy the results out of the arena container")
        extract_archive(path.read_bytes(), destination, limit=MAX_RESULTS_BYTES)


def first_seeds(listed, count):
    """The first `count` seeds of a list such as 1001-1020 or 3,7,9, as a list
    the runner reads."""
    seeds = []
    for part in str(listed).split(","):
        low, _, high = part.strip().partition("-")
        seeds += [seed for seed in range(int(low), int(high or low) + 1) if seed not in seeds]
    return ",".join(str(seed) for seed in seeds[:count])


def tournament(container, results, out, playing, settings, jobs, hours, seeds=None):
    """Plays the games between the bots in `playing` that the container's
    `out` directory doesn't have yet, and rates every game there. The logs
    and the ratings' table go to `results`. With `seeds`, it plays only that
    many of each map size's seeds, the first ones."""
    entrants = [arg for name in playing for arg in ("--bot", f"{name}={HOME}/entries/{name}")]
    anchor = ["--anchor", settings["anchor"]] if settings["anchor"].split("=")[0] in playing else []
    for number, maps in enumerate(settings["maps"], start=1):
        listed = str(maps["seeds"]) if seeds is None else first_seeds(maps["seeds"], seeds)
        command = [BITBATH, "tournament", *entrants, "--config", f"{HOME}/configs/{Path(maps['config']).name}",
                   "--seeds", listed, "--out", out, "--jobs", str(jobs),
                   "--bootstrap", "0", *anchor]
        stream(container, command, results / f"tournament-{number}.log", timeout=hours * 3600)
    stream(container, [BITBATH, "rate", f"{out}/games.jsonl", *anchor, "--json", f"{out}/ratings.json"],
           results / "ratings.txt", timeout=600)


def admit(bots, visitors, state, guest_state):
    """Makes sure that no name means two bots in a season once guests play
    there. A guest can't take the name of one of the season's bots, none of
    those can take a name that a guest has games under, and a guest's name
    means the same files every time."""
    for name, bot in visitors.items():
        if name in bots or name in state["bots"]:
            raise BenchmarkError(f"guest '{name}' has the name of one of the season's bots: "
                                 "add it under another name")
        known = guest_state["bots"].get(name)
        if known and known["sha256"] != bot["sha256"]:
            raise BenchmarkError(f"'{name}' isn't the guest that the season has games for: "
                                 "add a new version of it under a name of its own")
    for name in bots:
        if name in guest_state["bots"]:
            raise BenchmarkError(f"the season has a guest's games under '{name}', so no other bot plays there "
                                 "under that name: give the entry another with --name ID=NAME, or start a new --season")


def games_with_guests(season, state):
    """The games file that the guests' tournament goes on from: the
    season's own games as they are now, and every game a guest has played
    there. A guest's game is one with a bot that isn't the season's own."""
    own, earlier = season / "games.jsonl", season / GUEST_RESULTS / "games.jsonl"
    lines = own.read_text(encoding="utf-8").splitlines() if own.is_file() else []
    if earlier.is_file():
        names = set(state["bots"])
        for line in earlier.read_text(encoding="utf-8").splitlines():
            if line.strip() and not {json.loads(line)[side] for side in ("p1", "p2")} <= names:
                lines.append(line)
    return "".join(line + "\n" for line in lines if line.strip()).encode()


def other_seasons(season):
    """The seasons under arena/ other than `season`: the directories there
    that hold an arena.json. A link to somewhere else isn't one, so deleting
    them never reaches outside arena/."""
    home = SEASONS.resolve()
    return [manifest.parent for manifest in sorted(SEASONS.glob("*/arena.json"))
            if manifest.parent.resolve() == home / manifest.parent.name
            and not (season.exists() and manifest.parent.samefile(season))]


def delete_season(directory):
    """Deletes a season, its arena.json last: if the deleting stops part of
    the way, what is left is still a season, and the next arena deletes it."""
    for path in sorted(directory.iterdir(), key=lambda item: item.name == "arena.json"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    directory.rmdir()


def clear_seasons(keep):
    """Deletes every season but `keep`, and returns the names of those that
    are gone. One that can't be deleted is named, and the rest still go."""
    gone = []
    for directory in other_seasons(keep):
        try:
            delete_season(directory)
        except OSError as e:
            print(f"Couldn't delete the season {directory.name}: {e}", flush=True)
        else:
            gone.append(directory.name)
    return gone


def arena(args):
    """Plays the tournament, or the games of it that the season doesn't have yet."""
    track = tracks.load(args.track)
    tracks.no_league(track)
    settings = {key: track[key] for key in SETTINGS}
    if args.guest_seeds is not None and args.guest_seeds < 1:
        raise BenchmarkError("--guest-seeds: give at least 1")
    jobs = args.jobs or max(1, int(args.cpus) // 2)
    docker = Docker(args.image or tracks.image(track["name"]), cpus=args.cpus, memory=args.memory)
    image = docker.preflight(track["name"])
    commit = image["kit_commit"]

    season = SEASONS / (args.season or track["name"])
    state_path = season / "arena.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {"bots": {}}
    guest_results = season / GUEST_RESULTS
    guest_state_path = guest_results / "guests.json"
    guest_state = (json.loads(guest_state_path.read_text(encoding="utf-8")) if guest_state_path.is_file()
                   else {"bots": {}})

    bots = {} if args.no_references else reference_bots(settings, commit)
    entries = sealed_entries(args.entry, image, args.allow_other_kits, chosen_names(args.name, state))
    absent = {option.partition("=")[0] for option in args.name} - {bot["source"] for bot in entries.values()}
    if absent:
        raise BenchmarkError(f"--name: {', '.join(sorted(absent))} isn't a sealed entry that plays here")
    for name, bot in entries.items():
        if name in bots:
            raise BenchmarkError(f"entry {bot['source']} has the name of the reference bot '{name}'")
        bots[name] = bot
    if len(bots) < 2:
        raise BenchmarkError("a tournament needs at least two bots")
    visitors = guests.bots(args.guest, track["name"])
    for bot in (*bots.values(), *visitors.values()):
        bot["sha256"] = hashlib.sha256(bot["archive"]).hexdigest()

    # A season's games are only comparable if each name always meant the
    # same bot, playing on the same engine.
    if state["bots"] and state.get("track", tracks.FIRST) != track["name"]:
        raise BenchmarkError(f"season '{season.name}' is of the {state.get('track', tracks.FIRST)} track: "
                             "start a new --season")
    # A season moves to the image's kit only when told to, with --new-kit:
    # for a change to the rules too small to start a season over. Its games
    # so far stay. Its reference bots come from the kit's commit, so they
    # are that kit's from then on.
    moving = state.get("kit_sha256", image["kit_sha256"]) != image["kit_sha256"]
    if moving and not args.new_kit:
        raise BenchmarkError(f"season '{season.name}' was played with another kit: start a new --season, or go on "
                             "with this one on the image's kit with --new-kit")
    for name, bot in bots.items():
        known = state["bots"].get(name)
        if known and known["sha256"] != bot["sha256"] and not (moving and bot["kind"] == "reference"):
            raise BenchmarkError(f"'{name}' isn't the bot that season '{season.name}' has games for: "
                                 "start a new --season, or give the entry another name with --name ID=NAME")
    admit(bots, visitors, state, guest_state)
    season.mkdir(parents=True, exist_ok=True)
    doomed = [] if args.keep_seasons else [directory.name for directory in other_seasons(season)]
    if doomed:
        print(f"When it finishes, this arena deletes the other seasons in {SEASONS}: {', '.join(doomed)}. "
              "--keep-seasons leaves them.", flush=True)

    failed = {}
    with docker:
        container = docker.offline("arena", user="0:0", caps=CAPABILITIES, pids=4096)
        docker.run(container, "mkdir", "-p", f"{HOME}/work", f"{HOME}/out")
        configs = {Path(m["config"]).name: committed(commit, m["config"]) for m in settings["maps"]}
        configs[Path(settings["check_config"]).name] = committed(commit, settings["check_config"])
        docker.put(container, archive_of(configs), f"{HOME}/configs")
        games = season / "games.jsonl"
        played = games.read_bytes() if games.is_file() else None
        if played is not None:
            docker.put(container, archive_of({"games.jsonl": played}), f"{HOME}/out")

        # A bot owns its directory while it is built. After that root does,
        # and the bot, which the runner then runs as the user numbered like
        # the directory's group, can read it but not write to it.
        own = 'chown -R "$1:$1" "$2" && chmod -R go-rwx "$2"'
        lock = 'chown -R "0:$1" "$2" && chmod -R u=rwX,g=rX,o= "$2"'
        for uid, (name, bot) in enumerate({**bots, **visitors}.items(), start=FIRST_UID):
            directory = f"{HOME}/entries/{name}"
            docker.put(container, bot["archive"], directory)
            docker.run(container, "sh", "-c", own, "sh", str(uid), directory)
            try:
                print(f"Checking {name}", flush=True)
                check = [BITBATH, "check", directory, "--config", f"{HOME}/configs/{Path(settings['check_config']).name}"]
                docker.run(container, *check, workdir=f"{HOME}/work", timeout=1800)
                docker.run(container, "sh", "-c", lock, "sh", str(uid), directory)
            except BenchmarkError as e:
                if bot["kind"] == "reference":
                    raise BenchmarkError(f"the reference bot '{name}' fails its check: {e}") from None
                print(f"  {name} fails its check and sits this tournament out", flush=True)
                failed[name] = str(e)
        playing = [name for name in bots if name not in failed]
        visiting = [name for name in visitors if name not in failed]
        if len(playing) < 2:
            raise BenchmarkError("fewer than two bots passed their checks")

        if moving:
            # The season's record keeps which kit its games so far were played with.
            before = {key: state.get(key) for key in ("kit_sha256", "kit_commit", "image")}
            state.setdefault("earlier_kits", []).append(
                {**before, "until": now(), "games": 0 if played is None else len(played.splitlines())})
            print(f"Season '{season.name}' goes on with the image's kit, of commit {commit[:12]}. Its "
                  f"{state['earlier_kits'][-1]['games']} games so far were played with the kit of commit "
                  f"{(before['kit_commit'] or 'unknown')[:12]}, and stay.", flush=True)
        # The season's own record names no guest, and the guests have one of their own.
        state.update(track=track["name"], kit_sha256=image["kit_sha256"], kit_commit=commit, image=image["id"],
                     settings=settings, failed_checks={name: why for name, why in failed.items() if name in bots})
        state["bots"].update({name: {k: bots[name][k] for k in ("kind", "source", "sha256")} for name in playing})
        if "updated" not in state:
            state["updated"] = now()
        write_json(state_path, state)
        if visitors:
            guest_results.mkdir(exist_ok=True)
            guest_state.update(updated=now(), image=image["id"],
                               failed_checks={name: why for name, why in failed.items() if name in visitors})
            guest_state["bots"].update({name: {k: visitors[name][k] for k in ("kind", "source", "sha256")}
                                        for name in visiting})
            write_json(guest_state_path, guest_state)

        try:
            tournament(container, season, f"{HOME}/out", playing, settings, jobs, args.hours)
        finally:
            # Whatever was played is kept, so the next run continues from it.
            download(container, f"{HOME}/out", season)
            # A season's date is that of its own last game, and the homepage
            # shows it with the standings. A run that only plays guests, or
            # finds nothing left to play, leaves it.
            if games.is_file() and games.read_bytes() != played:
                state["updated"] = now()
                write_json(state_path, state)
        if visiting:
            # The season's tournament is over, with only its own bots in it.
            # The guests' is a second one, in a directory of its own, that
            # starts from the season's games: it plays each guest against
            # the season's bots and the other guests, and rates all of it.
            print(f"\nNow the guests: {', '.join(visiting)}. Their games and the ratings with them go to "
                  f"{guest_results}. The season's own stay as they are.", flush=True)
            if args.guest_seeds is not None:
                print(f"They play on the first {args.guest_seeds} seeds of each map size.", flush=True)
            docker.put(container, archive_of({"games.jsonl": games_with_guests(season, state)}), GUEST_OUT)
            try:
                tournament(container, guest_results, GUEST_OUT, playing + visiting, settings, jobs, args.hours,
                           seeds=args.guest_seeds)
            finally:
                download(container, GUEST_OUT, guest_results)
    refresh_leaderboard(ROOT)
    # Both kinds of model player are rated against the bots whose ratings may just have moved.
    try:
        refresh_players(ROOT)
    except (BenchmarkError, OSError, ValueError, KeyError) as e:
        print(f"Couldn't refresh the model players' standings: {e}", flush=True)
    if not args.keep_seasons:
        gone = clear_seasons(season)
        if gone:
            print(f"Deleted the other seasons: {', '.join(gone)}", flush=True)
    print(f"Results: {season}")
    if visiting:
        print(f"With the guests: {guest_results / 'ratings.txt'}")
        for name, bot in guest_state["bots"].items():
            print(f"  guest {name}: {bot['source']}")
    return season
