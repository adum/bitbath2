"""One automatic 1 Minute match. One referee, independent model journals and reviews."""

import json
import shutil
import subprocess
import time
from contextlib import ExitStack, closing
from types import SimpleNamespace

from . import minute, play, rated, reflection, tracks
from .run import write_json
from .sandbox import ROOT, BenchmarkError


class Unavailable(BenchmarkError):
    """A seat couldn't be prepared. No game has started."""

    def __init__(self, player, why):
        super().__init__(f"{player.label} unavailable: {why}")
        self.player = player


class Void(BenchmarkError):
    """No valid result to publish."""


def model_setup(player, limit):
    args = SimpleNamespace(**player.profile, track="islets", league=minute.LEAGUE, rated=True,
                           account=True, auth_file=None, max_plan=limit, at_max_plan="finish",
                           max_cost=None, prices=None, rounds=None, quick_finish=bool(player.profile["agent"]),
                           turn_clock=True, opponent_seconds=60)
    group = minute.GROUP if args.agent else minute.HAND_GROUP
    if play.provider_of(args) != args.provider or args.provider not in play.ACCOUNTS:
        raise BenchmarkError("expected a signed-in account")
    previous = rated.whose(group, player.id)
    if previous and previous != rated.rating_identity(group, args.model, args.effort, args.provider):
        raise BenchmarkError("local profile differs from the rated player")
    return args, play.ready(args, [], minute.LIMITS if args.agent else minute.HAND_LIMITS)


def progress(binary, path):
    try:
        raw = path.read_bytes()
        last = json.loads(raw[:raw.rfind(b"\n")].splitlines()[-1])
    except (OSError, ValueError, IndexError):
        return "Waiting for the first turn"
    sides, limit, _ = play.standing(binary, path, 1)
    line = f"Round {last.get('round', 1)}" + (f"/{limit}" if limit else "")
    if 1 in sides and 2 in sides:
        line += " | " + ", ".join(f"{k} {sides[1][k]} vs {sides[2][k]}" for k in ("cities", "units", "army"))
    return line


def referee(binary, directory, match, commands, report):
    path = directory / "replay.bbr"
    command = [str(binary), "play", "--config", "configs/islets.toml", "--map", f"seed:{match.seed}",
               "--quiet", "--replay", str(path)]
    for i, (key, cmd) in enumerate(zip(match.ids, commands), 1):
        command.extend([f"--p{i}", cmd, f"--name{i}", key, f"--time{i}", "60"])
    # Keep terminal Ctrl+C in the supervisor. It mustn't also kill the referee or either seat.
    options = (dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP")
               else dict(start_new_session=True))
    with (directory / "runner.log").open("w", encoding="utf-8") as log:
        with subprocess.Popen(command, cwd=ROOT, env=play.environment(None, None), stdin=subprocess.DEVNULL,
                              stdout=log, stderr=subprocess.STDOUT, **options) as child:
            while True:
                try:
                    return child.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    report(progress(binary, path))


def prepare(stack, match, limit, builds, report):
    """Open all containers before creating either seat's journal."""
    commands, hashes, models = [None, None], [None, None], {}
    track = tracks.load("islets")
    for i, p in enumerate(match.seats):
        try:
            if p.profile:
                args, setup = model_setup(p, limit)
                room = stack.enter_context(closing(play.room_for(args, setup)))
                used = rated.plan_at(room)
                if reason := rated.reached(used, limit):
                    raise BenchmarkError(reason)
                report(f"{p.label} | {used[1]} at {used[0]:g}% of plan, cap {limit:g}%")
                models[i] = args, setup, room
            elif p.kind == "code":
                bot = stack.enter_context(closing(builds[p.id].open()))
                commands[i], hashes[i] = bot.command, bot.bot["sha256"]
            else:
                commands[i], hashes[i] = play.opponent(track, p.id), rated.here(track, p.id)
        except (BenchmarkError, ValueError, OSError) as exc:
            raise Unavailable(p, exc) from exc
    return commands, hashes, models


def review(match, seats, report):
    for i, (args, setup, game) in seats.items():
        if setup.agent:
            label = match.seats[i].label
            report(f"Reviewing {label}")
            result = reflection.reflect(args, setup, game.record, last=play.last_told(game.record.get("through")))
            report(f"{label} review {result.get('status', 'skipped')}")


def run(match, directory, builds, limit, stopping, report, publish):
    """Keep both workspace locks through reflection. Never stop the referee on a plan check."""
    binary = play.runner()
    seats = {}
    with ExitStack() as locks:
        for p in sorted(match.seats, key=lambda seat: seat.id):
            if p.profile:
                try:
                    locks.enter_context(rated.hold(p.id))
                except BenchmarkError as e:
                    raise Unavailable(p, e) from e
        with ExitStack() as stack:
            commands, hashes, models = prepare(stack, match, limit, builds, report)
            if stopping():
                return None
            directory.mkdir(parents=True)
            for i, (args, setup, room) in models.items():
                p, other = match.seats[i], match.seats[1-i]
                metadata = dict(player=p.id, season=minute.GROUP if setup.agent else minute.HAND_GROUP,
                                league=minute.LEAGUE, opponent_rating=other.elo, stage=1,
                                opponent_sha256=hashes[1-i], autoplay=match.name, opponent_type=other.kind)
                game = play.begin(setup, other.id, match.seed, i + 1, name=p.id,
                                  play_id=directory.name + f"-p{i+1}", rated=metadata,
                                  room=room, other=commands[1-i] or other.id)
                if game.code:
                    stack.callback(game.code.close)
                commands[i] = play.player_command(game.directory / "settings.json")
                seats[i] = args, setup, game
            if stopping():
                for _, setup, game in seats.values():
                    play.finish(setup, game, "stopped before the first turn")
                return None
            start = time.monotonic()
            report(f"Playing {match.describe()}")
            code = referee(binary, directory, match, commands, report)
            elapsed = time.monotonic() - start
            replay = directory / "replay.bbr"
            header, end = play.replay_ends(replay)
            void = None
            if code or not end:
                void = f"no complete result from the referee (exit {code})"
            elif not minute.clocks(header) or end["reason"] not in play.ENDINGS:
                void = f"invalid clock or non-league ending ({end['reason']})"
            for i, (_, _, game) in seats.items():
                if replay.exists():
                    shutil.copyfile(replay, game.directory / "replay.bbr")
                summary = play.read_json(game.directory / "summary.json") or {}
                void = void or play.void(summary, end, i + 1, match.ids[1-i])
            if not void:
                public = minute.verified_game(replay, binary, match.name, match.seed, list(match.ids),
                                              [p.name for p in match.seats])
            for _, setup, game in seats.values():
                play.finish(setup, game, void)
            write_json(directory / "match.json", dict(id=match.name, seed=match.seed, seats=match.ids,
                       builds=hashes, journals=[game.directory.name for _, _, game in seats.values()],
                       seconds=round(elapsed, 1), void=void))
            if void:
                raise Void(f"Void game: {void}. See {directory}")
            # Only a verified public replay goes in the outbox. Keep it until the site confirms it.
            write_json(directory / "pending.json", public)
        try:
            return publish(directory)
        finally:
            review(match, seats, report)
