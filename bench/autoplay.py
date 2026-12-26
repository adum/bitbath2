"""Unattended, rated Islets games. Stop only between games and deliver each replay once."""

import base64
import gzip
import json
import shutil
import signal
import subprocess
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlencode

from . import automatch, autoruns, matchmaker, minute, play, play_store, rated, uploads, watch
from .run import duration, now, write_json
from .sandbox import BenchmarkError


def commands(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stop", action="store_true", help="finish the active game, publication and reviews, then exit")
    mode.add_argument("--status", action="store_true", help="show all active runs or the last run, without contacting the site")
    mode.add_argument("--dry-run", action="store_true", help="preview matchups without starting games or publishing")
    mode.add_argument("--sync", action="store_true", help="retry unclaimed local autoplay results and exit")
    mode.add_argument("--watch", action="store_true", help="serve the local spectator page without starting games")
    parser.add_argument("--run", dest="run_number", type=int, metavar="NUMBER",
                        help="choose a run for --status, --stop or --watch")
    parser.add_argument("--port", type=int, default=watch.PORT, help="local spectator port (default: 8791)")
    parser.add_argument("--no-viewer", action="store_true", help="play without serving the spectator page")
    parser.add_argument("--max-games", "--games", type=int, help="stop after N new games (default: keep going)")
    parser.add_argument("--prefer", metavar="PLAYER",
                        help="always include this player when available (name or ID, e.g. neon), "
                             "otherwise use normal matchmaking")
    parser.add_argument("--code-only", action="store_true", help="use pinned Code players and references only")
    parser.add_argument("--max-plan", type=float, default=80, help="skip models at this percent used (default: 80)")
    parser.set_defaults(run=command)


def estimate(seats, game, previous):
    """Use the very same Bayesian update as the site, for both seats together."""
    replay = gzip.decompress(base64.b64decode(game["replay"]))
    times = [min(60, s["think_ms"] / max(1, s["turns"]) / 1000)
             for s in json.loads(replay.splitlines()[-1])["stats"]]
    inputs = dict(seats=seats, winner=game["winner"], previous=previous, times=times)
    proc = subprocess.run(["node", Path(__file__).with_name("auto_rating.mjs")],
                          input=json.dumps(inputs).encode(), capture_output=True)
    if proc.returncode:
        raise BenchmarkError("Could not calculate the ratings: " + proc.stderr.decode(errors="replace")[:500])
    return json.loads(proc.stdout)


def publish(site, directory, cache_path):
    # Keep the board read, update, verification and cache merge in one transaction.
    with autoruns.coordinate():
        return publish_locked(site, directory, cache_path)


def publish_locked(site, directory, cache_path):
    """Recovery starts by checking the site. A lost response must never score a game twice."""
    path = directory / "pending.json"
    game = json.loads(path.read_bytes())
    name = game["name"]
    ids = (game["p1"], game["p2"])
    replay = f"/api/arena/replays/{minute.BOARD}/{name}"
    decision = directory / "decision.json"
    have = set(site.call(minute.RUNNER_GAMES)["names"])
    # An older supervisor still owns ratings.json until its final game exits.
    # Keep new ratings separate during the overlap and merge on the next write.
    legacy = autoruns.legacy_state(cache_path.parent)
    overlay_path = cache_path.with_name("ratings-concurrent.json")
    overlay = play.read_json(overlay_path) or {}
    cache = play.read_json(cache_path) or {}
    cache.update(overlay)
    for key in list(cache):
        profile = minute.profile_id(key)
        if profile != key:
            cache.setdefault(profile, cache.pop(key))
    if name not in have:
        if (*ids, game["seed"]) in matchmaker.history(site).values():
            raise BenchmarkError(f"Another match already occupies this fixture: {name}")
        board = matchmaker.standings(site)
        if any(k not in board or board[k]["type"] not in ("agent", "code", "reference", "reasoning-eval")
               for k in ids):
            raise BenchmarkError("A player has left the 1 Minute field")
        seats = [board[k] for k in ids]
        result = estimate(seats, game, {k: cache[k] for k in ids if k in cache})
        result["before"] = {p["id"]: p["rating"] for p in seats}
        result["names"] = {p["id"]: p["name"] for p in seats}
        write_json(decision, result)
        site.call("/api/runner/games", dict(league=minute.LEAGUE, players=result["players"], games=[game]))
    if site.call(replay, raw=True) != gzip.decompress(base64.b64decode(game["replay"])):
        raise BenchmarkError(f"Conflicting published replay for {name}. Check the two results before continuing")
    result = play.read_json(decision)
    if not result:
        raise BenchmarkError(f"{name} already exists on the site without a local rating decision")
    board = matchmaker.standings(site)
    for key, expected in result["cache"].items():
        row = board.get(key)
        if not row or row["games"] < expected["games"] or (row["games"] == expected["games"] and
                (row["rating"], row.get("deviation")) != (expected["rating"], expected["deviation"])):
            raise BenchmarkError(f"The site has not confirmed {key}'s rating for {name}")
    if legacy:
        overlay.update(result["cache"])
        write_json(overlay_path, overlay)
    else:
        cache.update(result["cache"])
        write_json(cache_path, cache)
        overlay_path.unlink(missing_ok=True)
    receipt = dict(id=name, site=site.url, at=now(), before=result["before"], names=result["names"],
                   types={key: board[key]["type"] for key in ids if key in board},
                   after={p["id"]: p["rating"] for p in result["players"]},
                   url=site.url + "/play.html?" + urlencode(dict(map="islets", league=minute.LEAGUE, replay=replay)))
    write_json(directory / "receipt.json", receipt)
    path.unlink()
    return game, receipt


def summary(state):
    count = state["games"]
    seconds = state["elapsed"]
    elapsed = duration(seconds) if seconds >= 60 else f"{seconds}s"
    pace = f" | {3600 * (count - state['recovered']) / seconds:.2f} games/hour" if seconds >= 60 else ""
    draws = state["draws"]
    lines = [f"{count} rated ({state['recovered']} recovered) | {state['void']} void | "
             f"{draws} draw{'s' if draws != 1 else ''} | {state['rounds']} rounds | {elapsed} elapsed{pace}"]
    if state["players"]:
        players = [(matchmaker.label(p["name"], p.get("type") or matchmaker.legacy_kind(key)), p)
                   for key, p in state["players"].items()]
        width = max(26, max(len(name) for name, _ in players))
        lines.append(f"{'Player':<{width}}   W   D   L    Elo   Change")
        for name, p in sorted(players, key=lambda row: -row[1]["elo"]):
            change = "locked" if p["locked"] else f"{p['elo']-p['start']:+}"
            lines.append(f"{name:<{width}} {p['wins']:3} {p['draws']:3} {p['losses']:3} "
                         f"{p['elo']:6} {change:>7}")
    return "\n".join(lines)


class Session:
    def __init__(self, root, site, slot=1):
        self.root, self.site = root, site
        self.status = autoruns.status_path(root, slot)
        self.start = time.monotonic()
        self.state = dict(run=uuid.uuid4().hex, slot=slot, started=now(), games=0, draws=0, rounds=0, players={},
                          match=None, last=None, elapsed=0, running=True, recovered=0, void=0)
        self.stop = root / ("stop-" + self.state["run"])

    def report(self, line):
        self.state.update(message=line, elapsed=round(time.monotonic() - self.start), updated=now())
        write_json(self.status, self.state)
        uploads.say(line)

    def request_stop(self, *_):
        self.stop.touch()
        print("Stop requested. No new game will start.", flush=True)

    def deliver(self, directory, recovered=False):
        for attempt in range(4):
            self.report(f"Confirming {directory.name} on {self.site.url}")
            try:
                game, receipt = publish(self.site, directory, self.root / "ratings.json")
                break
            except (BenchmarkError, OSError, ValueError) as exc:
                if attempt == 3:
                    raise BenchmarkError(f"{exc}. Result saved in {directory}. "
                                         "Run python benchmark.py autoplay --sync to retry") from exc
                delay = 5 * 2**attempt
                self.report(f"{exc}. Retrying delivery in {delay}s")
                time.sleep(delay)
        self.state["last"] = receipt["url"]
        self.state["recovered"] += int(recovered)
        winner = game["winner"]
        self.state["games"] += 1
        self.state["rounds"] += game["round"]
        self.state["draws"] += int(not winner)
        changes = []
        for i, key in enumerate((game["p1"], game["p2"]), 1):
            before = receipt["before"][key]
            entry = self.state["players"].setdefault(key, dict(name=receipt["names"][key], start=before,
                                                               type=receipt["types"].get(key),
                                                               wins=0, draws=0, losses=0,
                                                               locked=key not in receipt["after"]))
            entry["elo"] = receipt["after"].get(key, before)
            entry["draws" if not winner else "wins" if winner == i else "losses"] += 1
            change = "locked" if entry["locked"] else f"-> {entry['elo']} ({entry['elo'] - before:+})"
            changes.append(f"{matchmaker.label(entry['name'], entry['type'])} {before} {change}")
        outcome = f"{receipt['names'][game[f'p{winner}']]} won by {game['reason']}" if winner else "Draw"
        self.state["result"] = f"Rated | {outcome} in round {game['round']} | " + " | ".join(changes)
        self.report(self.state["result"])
        print("Replay:", receipt["url"], flush=True)
        print(summary(self.state), flush=True)
        return receipt

    def recover(self):
        for path in sorted(self.root.glob("*/pending.json")):
            with ExitStack() as seats:
                with autoruns.coordinate():
                    ids = pending_players(path)
                    if not ids:
                        continue
                    if ids & autoruns.legacy_players(self.root) or not autoruns.reserve(seats, ids):
                        self.report(f"Skipping {path.parent.name} while its players are reserved")
                        continue
                self.deliver(path.parent, recovered=True)

    def play(self, args, *, prefer=None):
        self.report("Checking the 1 Minute site and pending results")
        self.site.call(minute.RUNNER_GAMES)
        destination = self.root / "destination.json"
        with autoruns.coordinate():
            if not destination.exists():
                write_json(destination, dict(site=self.site.url))
            elif (play.read_json(destination) or {}).get("site") != self.site.url:
                raise BenchmarkError("Autoplay records here belong to another site. Restore BITBATH_SITE before syncing")
        self.recover()
        if args.sync or self.stop.exists():
            return
        pool, builds = available(args.code_only)
        # A failed plan check skips the preferred player for one game. Retry
        # only after a fallback completes, so a persistent failure can't spin.
        retry = {prefer: pool[prefer]} if prefer in pool else {}
        new = 0
        failed = set()
        while not self.stop.exists() and (args.max_games is None or new < args.max_games):
            # Both players stay reserved through delivery and postgame reviews.
            with ExitStack() as seats:
                with autoruns.coordinate():
                    matches = schedule(self.site, pool, self.root, prefer=prefer, announce=not new and not failed)
                    if self.stop.exists():
                        break
                    match = next((m for m in matches if frozenset(m.ids) not in failed
                                  and autoruns.reserve(seats, m.ids)), None)
                    if not match:
                        raise BenchmarkError("No free rated pair remains. Check --status, builds and account sign-ins")
                self.state["match"] = match.describe()
                folder = self.root / (now().replace(":", "").split("+")[0] + "-" + match.name)
                self.state["watch"] = dict(game=folder.name, seats=[dict(name=p.name, type=p.kind, elo=p.elo)
                                                                   for p in match.seats])
                self.report(f"Preparing game {new + 1} | " + match.describe())
                try:
                    receipt = automatch.run(match, folder, builds, args.max_plan, self.stop.exists,
                                            self.report, self.deliver)
                    if receipt is None:
                        break
                    new += 1
                    pool.update(retry)
                except automatch.Unavailable as exc:
                    self.report(str(exc))
                    pool.pop(exc.player.id)
                except automatch.Void as exc:
                    self.state["void"] += 1
                    self.report(str(exc))
                    failed.add(frozenset(match.ids))
                    if self.state["void"] >= 3:
                        raise BenchmarkError("Three void games. Check the referee logs before playing more") from exc
                self.state["match"] = None


def available(code_only):
    builds = {}
    if play_store.LINKED:
        for name in minute.BUILDS:
            try:
                builds[name] = minute.CodeBot(name)
            except BenchmarkError as e:
                uploads.say(str(e))
    models = {} if code_only else matchmaker.profiles(local_records())
    # Keep local capabilities even when a player is currently disabled. Each
    # scheduling pass applies the latest site settings to these profiles.
    bots = (key for key in minute.ORDER if key not in minute.BUILDS or key in builds)
    return {**dict.fromkeys(bots), **models}, builds


def local_records():
    return rated.counted(minute.GROUP) + rated.counted(minute.HAND_GROUP)


def pending_players(path):
    try:
        game = json.loads(path.read_bytes())
    except FileNotFoundError:
        return set()  # Another run already confirmed this report.
    return {game["p1"], game["p2"]}


def schedule(site, eligible, root, *, announce=False, prefer=None):
    unavailable = autoruns.legacy_players(root)
    for path in root.glob("*/pending.json"):
        unavailable.update(pending_players(path))
    unavailable.update(key for key in eligible if autoruns.busy(key))
    online = matchmaker.history(site)
    records = local_records()
    board = matchmaker.standings(site)
    players = matchmaker.players(board, {k: v for k, v in eligible.items() if v}, minute.BUILDS)
    pool = [p for p in players if p.id in eligible]
    free = [p for p in pool if p.id not in unavailable]
    if announce:
        print("Available players: " + ", ".join(p.label for p in free), flush=True)
    reserved = [p.label for p in pool if p.id in unavailable]
    if reserved:
        print("Reserved or awaiting publication: " + ", ".join(reserved), flush=True)
    matches = matchmaker.choices(free, online, matchmaker.fixtures(online, records), prefer=prefer)
    if prefer and announce:
        name = board.get(prefer, {}).get("name", prefer)
        if matches and prefer in matches[0].ids:
            print(f"Preferring {name} whenever available.", flush=True)
        else:
            print(f"{name} is unavailable. Using normal matchmaking.", flush=True)
    return matches


def control(root, stop, slot=None):
    states = autoruns.select(root, slot, multiple=not stop)
    if not states:
        print("No autoplay run here.")
        return
    for number, state in states.items():
        print(f"Run {number} | ", end="")
        show_status(root, state, stop)
    print("Pending reports (all runs):", len(list(root.glob("*/pending.json"))))


def show_status(root, state, stop):
    flag = root / ("stop-" + state["run"])
    running = state["running"]
    if running and stop:
        flag.touch()
    # A running older supervisor still prints "Name (Elo)" in its saved status.
    if state["match"] and state.get("watch"):
        for i, p in enumerate(watch.public_seats(state["watch"]), 1):
            if p.get("type"):
                old = f"P{i} {p['name']} ({p['elo']})"
                new = f"P{i} {matchmaker.label(p['name'], p['type'])} {p['elo']}"
                state["match"] = state["match"].replace(old, new)
                state["message"] = state["message"].replace(old, new)
    status = "Stopped" if not running else "Stopping after this game" if flag.exists() else "Running"
    print(f"{status} | {state['updated']} | {state['message']}")
    if running and state.get("viewer"):
        print("Watch autoplay at", state["viewer"])
    if state["match"] and running and state["match"] not in state["message"]:
        print(state["match"])
    print(summary(state))
    if state["last"]:
        if state["message"] != state["result"]:
            print(state["result"])
        print("Last replay:", state["last"])


def command(args):
    root = play_store.live(play.PLAYS) / ".autoplay"
    slot = getattr(args, "run_number", None)
    if slot is not None and not (args.status or args.stop or getattr(args, "watch", False)):
        raise BenchmarkError("Use --run NUMBER with --status, --stop or --watch")
    if args.status or args.stop:
        return control(root, args.stop, slot)
    port = getattr(args, "port", watch.PORT)
    if not 0 <= port <= 65535:
        raise BenchmarkError("Choose a port from 0 to 65535")
    if getattr(args, "watch", False):
        number = next(iter(autoruns.select(root, slot)), 1)
        return watch.serve(root, port, slot=number)
    if (args.max_games is not None and args.max_games < 1) or not 1 <= args.max_plan <= 100:
        raise BenchmarkError("Give a positive game count and a plan percentage from 1 to 100")
    site = rated.site()
    prefer = None
    if getattr(args, "prefer", None) is not None and not args.sync:
        prefer = matchmaker.preferred_id(matchmaker.standings(site), args.prefer)
    if args.dry_run:
        site.call(minute.RUNNER_GAMES)
        pool, _ = available(args.code_only)
        with autoruns.coordinate():
            matches = schedule(site, pool, root, announce=True, prefer=prefer)
        if not matches:
            raise BenchmarkError("No free eligible pairs. Check --status for active games")
        print(f"Preview only. {len(matches)} possible pairings in selection order:")
        for m in matches[:5]:
            print(" ", m.describe())
        return
    if not shutil.which("node"):
        raise BenchmarkError("Node.js is required for the site's rating model")
    root.mkdir(parents=True, exist_ok=True)
    if args.sync or getattr(args, "no_viewer", False):
        port = None
    with autoruns.slot_lock() as number, watch.background(root, port, slot=number) as viewer:
        session = Session(root, site, number)
        session.state["viewer"] = viewer
        old = signal.signal(signal.SIGINT, session.request_stop)
        message = "Finished"
        try:
            print(f"Run {number} | Islets 1 Minute | rated | stop with "
                  f"python benchmark.py autoplay --stop --run {number}", flush=True)
            session.play(args, prefer=prefer)
            if session.stop.exists():
                message = "Stopped on request"
        except (BenchmarkError, OSError, ValueError) as exc:
            message = str(exc)
            raise BenchmarkError(message) from exc
        finally:
            signal.signal(signal.SIGINT, old)
            session.state["running"] = False
            session.report(message)
            print(summary(session.state), flush=True)
            session.stop.unlink(missing_ok=True)
