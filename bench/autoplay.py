"""Unattended, rated Islets games. Stop only between games and deliver each replay once."""

import base64
import gzip
import json
import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from . import automatch, matchmaker, minute, play, play_store, rated, uploads, watch
from .run import duration, now, write_json
from .sandbox import BenchmarkError


def commands(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stop", action="store_true", help="finish the active game, publication and reviews, then exit")
    mode.add_argument("--status", action="store_true", help="show the current or last run, without contacting the site")
    mode.add_argument("--dry-run", action="store_true", help="preview matchups without starting games or publishing")
    mode.add_argument("--sync", action="store_true", help="retry only this runner's pending results and exit")
    mode.add_argument("--watch", action="store_true", help="serve the local spectator page without starting games")
    parser.add_argument("--port", type=int, default=watch.PORT, help="local spectator port (default: 8791)")
    parser.add_argument("--no-viewer", action="store_true", help="play without serving the spectator page")
    parser.add_argument("--max-games", "--games", type=int, help="stop after N new games (default: keep going)")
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
    """Recovery starts by checking the site. A lost response must never score a game twice."""
    path = directory / "pending.json"
    game = json.loads(path.read_bytes())
    name = game["name"]
    ids = (game["p1"], game["p2"])
    replay = f"/api/arena/replays/{minute.BOARD}/{name}"
    decision = directory / "decision.json"
    have = set(site.call(minute.RUNNER_GAMES)["names"])
    cache = play.read_json(cache_path) or {}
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
    cache.update(result["cache"])
    write_json(cache_path, cache)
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
    def __init__(self, root, site):
        self.root, self.site = root, site
        self.start = time.monotonic()
        self.state = dict(run=uuid.uuid4().hex, started=now(), games=0, draws=0, rounds=0, players={},
                          match=None, last=None, elapsed=0, running=True, recovered=0, void=0)
        self.stop = root / ("stop-" + self.state["run"])

    def report(self, line):
        self.state.update(message=line, elapsed=round(time.monotonic() - self.start), updated=now())
        write_json(self.root / "status.json", self.state)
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

    def play(self, args):
        self.report("Checking the 1 Minute site and pending results")
        self.site.call(minute.RUNNER_GAMES)
        destination = self.root / "destination.json"
        if destination.exists() and (play.read_json(destination) or {}).get("site") != self.site.url:
            raise BenchmarkError("Autoplay records here belong to another site. Restore BITBATH_SITE before syncing")
        write_json(destination, dict(site=self.site.url))
        for path in sorted(self.root.glob("*/pending.json")):
            self.deliver(path.parent, recovered=True)
        if args.sync or self.stop.exists():
            return
        pool, builds = available(self.site, args.code_only)
        new = 0
        failed = set()
        while not self.stop.exists() and (args.max_games is None or new < args.max_games):
            matches = [m for m in schedule(self.site, pool) if frozenset(m.ids) not in failed]
            if self.stop.exists():
                break
            if not matches:
                raise BenchmarkError("No playable rated pair remains. Check the linked builds and account sign-ins")
            match = matches[0]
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


def available(site, code_only):
    builds = {}
    if play_store.LINKED:
        for name in minute.BUILDS:
            try:
                builds[name] = minute.CodeBot(name)
            except BenchmarkError as e:
                uploads.say(str(e))
    models = {} if code_only else matchmaker.profiles(local_records())
    pool = list(matchmaker.players(matchmaker.standings(site), models, builds))
    print("Eligible players: " + ", ".join(p.label for p in pool), flush=True)
    return {p.id: p.profile for p in pool}, builds


def local_records():
    return rated.counted(minute.GROUP) + rated.counted(minute.HAND_GROUP)


def schedule(site, eligible):
    online = matchmaker.history(site)
    records = local_records()
    board = matchmaker.standings(site)
    players = matchmaker.players(board, {k: v for k, v in eligible.items() if v}, minute.BUILDS)
    return matchmaker.choices([p for p in players if p.id in eligible], online,
                              matchmaker.fixtures(online, records))


def control(root, stop):
    state = play.read_json(root / "status.json")
    if not state:
        print("No autoplay run here.")
        return
    flag = root / ("stop-" + state["run"])
    try:
        with rated.hold("autoplay"):
            running = False
    except BenchmarkError:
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
    print("Pending reports:", len(list(root.glob("*/pending.json"))))


def command(args):
    root = play_store.live(play.PLAYS) / ".autoplay"
    if args.status or args.stop:
        return control(root, args.stop)
    port = getattr(args, "port", watch.PORT)
    if not 0 <= port <= 65535:
        raise BenchmarkError("Choose a port from 0 to 65535")
    if getattr(args, "watch", False):
        return watch.serve(root, port)
    if (args.max_games is not None and args.max_games < 1) or not 1 <= args.max_plan <= 100:
        raise BenchmarkError("Give a positive game count and a plan percentage from 1 to 100")
    site = rated.site()
    if args.dry_run:
        site.call(minute.RUNNER_GAMES)
        pool, _ = available(site, args.code_only)
        matches = schedule(site, pool)
        if not matches:
            raise BenchmarkError("No eligible pairs")
        print(f"Preview only. {len(matches)} possible pairings, most interesting first:")
        for m in matches[:5]:
            print(" ", m.describe())
        return
    if not shutil.which("node"):
        raise BenchmarkError("Node.js is required for the site's rating model")
    root.mkdir(parents=True, exist_ok=True)
    if args.sync or getattr(args, "no_viewer", False):
        port = None
    with rated.hold("autoplay"), watch.background(root, port) as viewer:
        session = Session(root, site)
        session.state["viewer"] = viewer
        old = signal.signal(signal.SIGINT, session.request_stop)
        message = "Finished"
        try:
            print("Islets 1 Minute | rated | stop with python benchmark.py autoplay --stop", flush=True)
            session.play(args)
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
