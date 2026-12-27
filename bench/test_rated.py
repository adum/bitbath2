"""Tests for the rated games of models that play by hand, and for their
table (rated.py). Most of them play no game: a stand-in for the runner
leaves what a game would. The games at the end are played through the
runner, by the stand-in that plays by rule, and are skipped where the
runner isn't built.

    python -m unittest bench.test_rated
"""

import base64
import contextlib
import gzip
import hashlib
import io
import itertools
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bench import arena, cli, minute, play, rated, uploads
from bench.player import LIMITS
from bench.sandbox import ROOT, BenchmarkError, archive_of
from bench.test_play import (IDLER, Box, a_season, arguments, entered, held, no_containers, pauser, runner_built,
                             standings_line, unstamped)

# The reference bots' ratings as the bots' table has them, and as a rated game takes them.
RATINGS = {"supply": 138.2, "forager": 604.5, "naval": 1000.0, "brigantine": 1276.6, "armada": 1582.49,
           "breakwater": 1668.0, "trident": 1735.4}
# The bots of the last stage, each in a container for each of its games: an LLM entry, and a guest, which has its
# rating from the guests' own table.
TOP, GUEST = "gemini-4-neon-high-8h", "bitbath-mcts-v1"
ELO = {"supply": 138, "forager": 605, "naval": 1000, "brigantine": 1277, "armada": 1582, "breakwater": 1668,
       "trident": 1735, TOP: 1838, GUEST: 1844}
PRICES = {"input": 0.10, "cached": 0.01, "written": 0.125, "output": 0.50}
# What a whole game uses here, which costs $1.10 at those prices.
USAGE = {"input": 1_000_000, "cached": 0, "written": 0, "output": 2_000_000, "reasoning": 1_800_000}
TOTALS = {"turns": 300, "replies": 900, "orders": 600, "refused": 30, "ended": {"player": 297, "tokens": 2, "replies": 1},
          "seconds": 9000.0, "sent": 570, "usage": USAGE}
STAGES = [["supply", "forager", "naval"], ["brigantine", "armada"], ["breakwater", "trident"], [TOP, GUEST]]
GUARD = no_containers()


def setUpModule():
    GUARD.start()


def tearDownModule():
    GUARD.stop()


def as_rated(track, name, root=None):
    """What stands in for a reference bot's sha256, where no bot's files are read."""
    return "as-rated-" + name


def site_files(root, season="islets-9", without=(), sha256=as_rated):
    """A repository as far as the tables go: the bots' table of a season, three
    of its bots built by models, the guests' own table, and the arena's and
    the entries' records that say which model built each and what each
    reference bot was."""
    rows = [{"bot": bot, "rating": rating, "interval": [rating - 40, rating + 40], "wins": 3, "draws": 0, "losses": 3,
             "kind": "reference"} for bot, rating in RATINGS.items() if bot not in without]
    built = {"gpt-6-luna-1h": ("20261201-000000-gpt-6-luna", "gpt-6-luna", 902.4),
             "gpt-6-sol-gpu": ("20261205-074601-gpt-6-sol-gpu", "gpt-6-sol", 1631.0),
             TOP: ("20261203-000000-" + TOP, "gemini-4-neon-high", 1838.1)}
    rows += [{"bot": bot, "rating": rating, "interval": [rating - 40, rating + 40], "wins": 3, "draws": 0, "losses": 3,
              "kind": "entry"} for bot, (_, _, rating) in built.items()]
    table = {"season": season, "date": "2026-12-14", "games": 6840, "anchor": {"bot": "naval", "rating": 1000.0},
             "rows": rows}
    # The guests' table has the season's bots too, at other ratings than their own.
    guests = {**{row["bot"]: row["rating"] - 52.8 for row in rows}, GUEST: 1843.9, "a-guest": 1500.0}
    files = {root / "arena" / season / "guests" / "ratings.json": json.dumps({"ratings": [
                 {"bot": bot, "rating": rating} for bot, rating in guests.items() if bot not in without]}),
             root / "web" / "islets-standings.js":
             "// Generated from Islets arena results by bench/leaderboard.py.\nconst ISLETS_STANDINGS = "
             + json.dumps(table, indent=2) + ';\nif (typeof module !== "undefined") module.exports = ISLETS_STANDINGS;\n',
             root / "arena" / season / "arena.json": json.dumps({"kit_commit": "0123456789abcdef0123", "bots": {
                 **{bot: {"kind": "reference", "source": f"bots/{bot}_bot.py",
                          **({"sha256": sha256(None, bot)} if sha256 else {})} for bot in RATINGS},
                 "a-guest": {"kind": "guest", "source": "guests/a-guest", "sha256": "a-guest's"},
                 **{bot: {"kind": "entry", "source": entry} for bot, (entry, _, _) in built.items()}}})}
    for entry, model, _ in built.values():
        files[root / "entries" / entry / "entry.json"] = json.dumps({"id": entry, "model": model})
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return root


def finished(player, opponent, took, side=1, seed=1001, stage=1, season="islets-9-hand", **changes):
    """The record of a rated game that counts, in which the player took
    `took` points."""
    winner = side if took == 1 else 0 if took == 0.5 else 3 - side
    record = {"id": f"{player}-vs-{opponent}-p{side}-s{seed}", "track": "islets", "config": "configs/islets.toml",
              "seed": seed, "side": side, "round_limit": None, "model": "gpt-6-luna", "provider": "openai",
              "effort": "medium", "limits": dict(LIMITS), "opponent": opponent,
              "started": "2026-12-20T10:00:00+00:00", "finished": "2026-12-20T13:00:00+00:00",
              "rated": {"player": player, "season": season, "stage": stage},
              "result": {"winner": winner, "won": took == 1, "drawn": took == 0.5,
                         "reason": "draw" if took == 0.5 else "cities", "round": 300},
              "void": None, "totals": TOTALS, "cost": {"dollars": 1.1, "prices": PRICES}}
    record.update(changes)
    return record


def kept(record):
    """Keeps a game's record where the games played by hand are, after those there."""
    number = len(list(play.PLAYS.glob("*/play.json"))) if play.PLAYS.is_dir() else 0
    record["id"] = f"20261220-10{number:04d}-{record['id']}"
    directory = play.PLAYS / record["id"]
    directory.mkdir(parents=True)
    (directory / "play.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def replay_of(names, winner, commands=("a command", "another"), stderr=("", "")):
    """A replay as far as a game's record and its publishing read one."""
    header = {"type": "header", "bitbath": "0.1.0", "protocol": "1", "generator": "4", "map": "seed:1001",
              "players": [{"command": command, "name": name} for command, name in zip(commands, names)]}
    result = {"type": "result", "winner": winner, "reason": "draw" if winner == 0 else "cities", "round": 300,
              "cities": [2, 2], "units": [9, 9], "army": [900, 900], "stderr": list(stderr),
              "stats": [{"timeouts": 0, "missed_turns": 0}, {"timeouts": 0, "missed_turns": 0}]}
    turns = ['{"type":"init","player":1}', '{"type":"turn","round":1,"orders":["move 1 3,4"]}']
    lines = [json.dumps(header, sort_keys=True, separators=(",", ":")), *turns,
             json.dumps(result, sort_keys=True, separators=(",", ":"))]
    return ("\n".join(lines) + "\n").encode()


class Runner:
    """In place of the runner: each game comes out as a table says, and is
    lost where the table doesn't say. A game's entry is the points its
    player takes, "void" for a game the player gave up, "slow" for one that
    goes on until it is stopped, or a list of those, one for each time the
    game is played."""

    def __init__(self, results=None, takes=0.0, used=None):
        self.results, self.takes, self.lock = results or {}, takes, threading.Lock()
        self.played, self.commands, self.going, self.most = [], {}, 0, 0
        self.release = threading.Event()
        # For games on an account: the percent of the plan's weekly limit that a game is told is used.
        self.used = used

    def __call__(self, game, stop):
        record = game.record
        spec = (record["opponent"], record["side"], record["seed"])
        with self.lock:
            self.played.append(spec)
            self.commands[spec] = game.command
            self.going += 1
            self.most = max(self.most, self.going)
            entry = self.results.get(spec, 0)
            if isinstance(entry, list):
                entry = entry[min(self.played.count(spec), len(entry)) - 1]
        try:
            return self.game(game, spec[1], entry, stop)
        finally:
            with self.lock:
                self.going -= 1

    def game(self, game, side, entry, stop):
        record, directory = game.record, game.directory
        summary = {"round": 300, "stopped": None, "totals": TOTALS}
        if self.used is not None:
            summary["through"] = through(self.used)
        if entry == "slow":
            # A game that is at round 12 and has used half of what a whole one does.
            half = {kind: number // 2 for kind, number in USAGE.items()}
            summary.update(round=12 * side, totals={**TOTALS, "turns": 12, "usage": half})
            (directory / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            given_up = time.monotonic() + 30
            while not stop.wait(0.01):
                if self.release.is_set():
                    break
                if time.monotonic() > given_up:
                    raise AssertionError("nothing stopped a game that goes on until it is stopped")
            else:
                return False
            summary.update(round=300, totals=TOTALS)
            entry = 0
        if entry == "void":
            summary["stopped"], entry = "the model's API has been failing (a test)", 0
        winner = side if entry == 1 else 0 if entry == 0.5 else 3 - side
        names = [game.command[game.command.index(option) + 1] for option in ("--name1", "--name2")] \
            if "--name1" in game.command else [f"player {side}", record["opponent"]][::1 if side == 1 else -1]
        (directory / "replay.bbr").write_bytes(replay_of(names, winner))
        (directory / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        time.sleep(self.takes)
        return True


def through(used, first=20):
    """What a game through Codex keeps of it, for one that was told this
    much of the plan's weekly limit is used, after `first` at its start."""
    week = {"window_minutes": 10080, "resets_at": 1797000000}
    return {"sessions": 300, "own_tools": {}, "warnings": [],
            "limits": {"first": {"primary": {**week, "used_percent": first}},
                       "last": {"primary": {**week, "used_percent": used}}}}


def setup(model="gpt-6-luna", effort="medium", prices=PRICES, account=False):
    """What a run's games have in common, with nothing checked or built.
    With `account`, the model is reached through Codex or Claude Code, and
    nothing is priced."""
    track = {"name": "islets", "check_config": "configs/islets.toml", "python_kit": "kits/python/bitbath.py",
             "maps": [{"config": "configs/islets.toml", "seeds": "1001-1020"}],
             "references": {bot: f"bots/{bot}_bot.py" for bot in RATINGS}}
    by_rule, through = model == "scripted", "claude-code" if model.startswith("claude-") else "codex"
    return play.Setup(track, model, "scripted" if by_rule else through if account else "openai",
                      None if by_rule else effort, dict(LIMITS), None if by_rule or account else prices,
                      Path("bitbath"), {bot: f"python bots/{bot}_bot.py" for bot in RATINGS}, None)


class Room:
    """In place of a game's container, which nothing here makes: it says
    when it was opened and closed. `fails` names the rooms, by the order
    they are asked for, that can't be opened. `used` is the percent of the
    plan's weekly limit that Codex says is used in a room, by that order,
    where it isn't 20, and None for a room in which Codex doesn't say."""
    lock, asked, opened, closed, fails, used = threading.Lock(), 0, [], [], (), {}
    name, spent, version, sign_in = "Codex", None, "0.177.4", "/home/someone/.codex/auth.json"

    def __init__(self, track, model, effort, auth_file=None):
        self.given, self.container, self.about = (track, model, effort, auth_file), None, {}
        self.limits = {}

    def open(self):
        with Room.lock:
            Room.asked += 1
            if Room.asked in Room.fails:
                raise BenchmarkError("Docker isn't running: start Docker Desktop or the Docker service")
            self.container = f"room-{Room.asked}"
            Room.opened.append(self.container)
            percent = Room.used.get(Room.asked, 20)
            if percent is not None:
                self.limits = through(percent)["limits"]["last"]
        self.about = {"version": self.version, "image": "sha256:an-image", "sign_in": self.sign_in,
                      "offered": ["end_turn", "move"]}
        return self

    def close(self):
        with Room.lock:
            Room.closed.append(self.container)

    @classmethod
    def fresh(cls, fails=(), used=None):
        cls.asked, cls.opened, cls.closed, cls.fails, cls.used = 0, [], [], fails, used or {}
        return cls


class ClaudeRoom(Room):
    """The same for a game through Claude Code."""
    name, version, sign_in = "Claude Code", "2.1.325", "CLAUDE_CODE_OAUTH_TOKEN"


class Other:
    """In place of a bot of the last stage (entrant.py), whose container
    nothing here makes: it says when it was made and removed. `fails` names
    the containers, by the order they are asked for, in which the bot doesn't
    build."""
    lock, asked, made, gone, fails = threading.Lock(), 0, [], [], ()

    def __init__(self, track, name):
        self.name, self.container = name, None
        self.bot = {"kind": "guest" if name == GUEST else "entry", "sha256": as_rated(track, name)}

    def open(self):
        with Other.lock:
            Other.asked += 1
            if Other.asked in Other.fails:
                raise BenchmarkError("docker exec failed: error: it doesn't compile")
            self.container = f"bot-{Other.asked}"
            Other.made.append(self.container)
        self.command = f"docker exec -i {self.container} sh bot.sh"
        self.about = {"season": "islets-9", **self.bot, "source": "its files", "image": "sha256:an-image"}
        return self

    def close(self):
        with Other.lock:
            Other.gone.append(self.container)

    @classmethod
    def fresh(cls, fails=()):
        cls.asked, cls.made, cls.gone, cls.fails = 0, [], [], fails
        return cls


class Heard(io.StringIO):
    """What a run prints, with something done once it has said a certain thing."""

    def __init__(self, text, then):
        super().__init__()
        self.text, self.then = text, then

    def write(self, said):
        if self.text in said:
            self.then()
        return super().write(said)


class Players(unittest.TestCase):
    def test_a_player_is_a_model_at_an_effort(self):
        self.assertEqual(rated.player_name("gpt-6-luna", "medium"), "gpt-6-luna-medium-hand")
        self.assertEqual(rated.player_name("gpt-6.3-astra", "xhigh"), "gpt-6-3-astra-xhigh-hand")
        self.assertEqual(rated.player_name("openai/gpt-6-sol", "high"), "gpt-6-sol-high-hand")
        self.assertEqual(rated.player_name("scripted", None), "scripted-hand")
        # A name is at most 32 characters, and the effort is never what is cut.
        name = rated.player_name("a-model-with-a-very-long-name-indeed", "medium")
        self.assertEqual((name, len(name)), ("a-model-with-a-very-medium-hand", 31))

    def test_a_model_on_an_account_is_a_player_of_its_own(self):
        self.assertEqual(rated.player_name("gpt-6-luna", "high", "codex"), "gpt-6-luna-high-codex-hand")
        self.assertEqual(rated.player_name("gpt-6.3-astra", "xhigh", "codex"), "gpt-6-3-astra-xhigh-codex-hand")
        # Behind an API it is the player it was, whoever's API that is.
        self.assertEqual(rated.player_name("gpt-6-luna", "high", "openai"), "gpt-6-luna-high-hand")
        self.assertEqual(rated.player_name("scripted", None, "scripted"), "scripted-hand")
        name = rated.player_name("a-model-with-a-very-long-name-indeed", "medium", "codex")
        self.assertEqual((name, len(name)), ("a-model-with-a-medium-codex-hand", 32))
        self.assertEqual(rated.said("gpt-6-luna", "high", "codex"), "gpt-6-luna at high effort through Codex on an account")
        self.assertEqual(rated.said("gpt-6-luna", "high", "openai"), "gpt-6-luna at high effort")
        self.assertEqual(rated.said("scripted", None, "scripted"), "scripted")


class TheSchedule(unittest.TestCase):
    def test_windows_git_install_works_in_a_terminal_with_an_old_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = Path(tmp) / "Git" / "cmd" / "git.exe"
            git.parent.mkdir(parents=True)
            git.touch()
            data = archive_of({"bot.toml": b"pinned"})
            with mock.patch.object(sys, "platform", "win32"), mock.patch.object(shutil, "which", return_value=None), \
                    mock.patch.dict(os.environ, ProgramFiles=tmp), \
                    mock.patch.object(minute.play_store, "LINKED", Path(tmp) / "plays"), \
                    mock.patch.object(subprocess, "check_output", return_value=data) as archive, \
                    mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "revision")) as run:
                self.assertEqual(play.commit(), "revision")
                self.assertEqual(run.call_args.args[0][0], str(git))
                self.assertEqual(minute.CodeBot("fathom").archive, data)
                self.assertEqual(archive.call_args.args[0][:6], [str(git), "-C", tmp, "archive", "--format=tar",
                                                              minute.BUILDS["fathom"] + ":bots/fathom"])

    def test_code_builds_are_crates_of_their_own_and_search_with_two_threads(self):
        # Undertow's committed manifest has no [workspace] table. The kit's own would claim it.
        plain, own = b"[package]\nname = 'undertow'\n", b"[package]\nname = 'riptide'\n\n[workspace]\n"
        with mock.patch.object(minute.play_store, "LINKED", Path("private/plays")), \
                mock.patch.object(subprocess, "check_output") as archive:
            for name, cargo in (("undertow", plain), ("riptide", own),
                                ("ripple", own.replace(b"riptide", b"ripple"))):
                archive.return_value = archive_of({"Cargo.toml": cargo, "bot.toml": b"pinned"})
                bot = minute.CodeBot(name)
                self.assertIn(minute.BUILDS[name] + ":bots/" + name, archive.call_args.args[0])
                self.assertEqual("vendor/fathom" in archive.call_args.args[0], name in ("riptide", "ripple"))
                with tarfile.open(fileobj=io.BytesIO(bot.archive)) as tar:
                    self.assertEqual(tar.extractfile("Cargo.toml").read().count(b"[workspace]"), 1)
                self.assertEqual((bot.run_args, name in minute.ORDER), (("--threads", "2"), True))
            self.assertEqual(bot.archive, archive.return_value)     # one that has its own table stays as pinned

    def test_matchmaking_removes_an_unreadable_build_and_keeps_the_git_error(self):
        failed = subprocess.CalledProcessError(128, "git", stderr=b"fatal: not a valid object name")
        pool = {"fathom": 1776, "trident": 1735}
        with mock.patch.object(minute.play_store, "LINKED", Path("private/plays")), \
                mock.patch.object(subprocess, "check_output", side_effect=failed) as archive, \
                mock.patch.object(rated, "counted", return_value=[]), \
                mock.patch.object(minute, "match", side_effect=lambda elo, *_: (next(iter(elo)), 2, 8411)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            for _ in range(2):
                self.assertEqual(rated.matchup("model", pool), (1000, ("trident", 2, 8411), None))
            archive.assert_called_once()
            self.assertIn("Skipping fathom", out.getvalue())
            self.assertIn("not a valid object name", out.getvalue())
            with self.assertRaisesRegex(BenchmarkError, "bots/fathom.*not a valid object name"):
                rated.matchup("model", {"fathom": 1776})
            archive.side_effect = FileNotFoundError()
            with self.assertRaisesRegex(BenchmarkError, "Git is required to load fathom"):
                rated.matchup("model", {"fathom": 1776})

    def test_minute_draw_uses_nearby_opponents_and_new_balanced_fixtures(self):
        with mock.patch.object(minute.play_store, "LINKED", None):
            bots = minute.opponents(None, matchmake=True)
            self.assertEqual(set(bots), set(RATINGS) - {"supply"})
        elo = {bot: ELO[bot] for bot in bots}
        with mock.patch.object(minute.random, "choices", return_value=["naval"]) as draw:
            spec = minute.match(elo, 1000, {("naval", 1, 8411), ("naval", 2, 8411), ("forager", 1, 8411)})
        self.assertEqual(spec, ("naval", 2, 8412))
        weights = dict(zip(draw.call_args.args[0], draw.call_args.kwargs["weights"]))
        self.assertEqual(set(weights), {"naval", "forager", "brigantine"})
        self.assertGreater(weights["naval"], weights["brigantine"])
        self.assertGreater(weights["brigantine"], weights["forager"])
        self.assertEqual(minute.match(elo, 189, set())[0], "forager")
        self.assertEqual(minute.match(elo, 2500, set())[0], "trident")

    def stage(self, bots, *took, seed=1001):
        return dict(zip(((bot, side, seed) for bot in bots for side in (1, 2)), took))

    def test_a_stage_is_each_of_its_bots_from_both_sides(self):
        self.assertEqual(rated.schedule("islets", {}, [1001]),
                         (1, [("supply", 1, 1001), ("supply", 2, 1001), ("forager", 1, 1001), ("forager", 2, 1001),
                              ("naval", 1, 1001), ("naval", 2, 1001)], None))
        # A game that counts isn't played again.
        done = {("supply", 1, 1001): 1, ("naval", 2, 1001): 0}
        self.assertEqual(rated.schedule("islets", done, [1001])[1],
                         [("supply", 2, 1001), ("forager", 1, 1001), ("forager", 2, 1001), ("naval", 1, 1001)])
        self.assertEqual([list(stage) for stage in rated.STAGES["islets"]], STAGES)

    def test_half_of_a_stages_points_go_on_to_the_next(self):
        first = self.stage(STAGES[0], 1, 1, 0.5, 0, 0, 0)
        self.assertEqual(rated.schedule("islets", first, [1001]),
                         (1, [], "it took 2.5 of 6 points in stage 1, under the half that goes on to stage 2"))
        first = self.stage(STAGES[0], 1, 1, 0.5, 0.5, 0, 0)
        second = [("brigantine", 1, 1001), ("brigantine", 2, 1001), ("armada", 1, 1001), ("armada", 2, 1001)]
        self.assertEqual(rated.schedule("islets", first, [1001]), (2, second, None))
        # A stage half played is played out before its points are counted.
        self.assertEqual(rated.schedule("islets", {**first, second[0]: 0, second[1]: 0}, [1001]), (2, second[2:], None))
        done = {**first, **self.stage(STAGES[1], 0, 0, 0.5, 1)}
        self.assertEqual(rated.schedule("islets", done, [1001]),
                         (2, [], "it took 1.5 of 4 points in stage 2, under the half that goes on to stage 3"))
        done = {**first, **self.stage(STAGES[1], 1, 0, 1, 0)}
        self.assertEqual(rated.schedule("islets", done, [1001])[:2],
                         (3, [("breakwater", 1, 1001), ("breakwater", 2, 1001), ("trident", 1, 1001),
                              ("trident", 2, 1001)]))
        self.assertEqual(rated.schedule("islets", {**done, **self.stage(STAGES[2], 1, 0, 0, 0.5)}, [1001]),
                         (3, [], "it took 1.5 of 4 points in stage 3, under the half that goes on to stage 4"))
        done.update(self.stage(STAGES[2], 1, 0, 0, 1))
        self.assertEqual(rated.schedule("islets", done, [1001]),
                         (4, [(TOP, 1, 1001), (TOP, 2, 1001), (GUEST, 1, 1001), (GUEST, 2, 1001)], None))
        # The last stage goes on to nothing, however it went.
        done.update(self.stage(STAGES[3], 0, 0, 0, 0))
        self.assertEqual(rated.schedule("islets", done, [1001]), (4, [], "it has played every stage"))

    def test_more_maps_are_more_games_of_each_stage(self):
        done = self.stage(STAGES[0], 1, 1, 1, 1, 1, 1)
        number, due, through = rated.schedule("islets", done, [1001, 1002])
        self.assertEqual((number, through), (1, None))
        self.assertEqual(due, [(bot, side, 1002) for bot in STAGES[0] for side in (1, 2)])
        # The points of a stage are those on all of its maps.
        done.update(self.stage(STAGES[0], 0, 0, 0, 0, 0, 0.5, seed=1002))
        self.assertEqual(rated.schedule("islets", done, [1001, 1002])[0], 2)
        track = {"name": "islets", "maps": [{"config": "configs/islets.toml", "seeds": "1001-1020"}]}
        self.assertEqual((rated.maps(track, 1), rated.maps(track, 3)), ([1001], [1001, 1002, 1003]))
        for count in (0, 21):
            with self.assertRaisesRegex(BenchmarkError, "--maps: the islets tournament has 20 maps, so give 1 to 20"):
                rated.maps(track, count)

    def test_a_game_counts_if_it_was_played_as_every_players_are(self):
        game = finished("a-player", "naval", 1)
        self.assertIsNone(rated.uncounted(game))
        for changes, why in (({"finished": None}, "it isn't over"),
                             ({"void": "the player gave the game up: it cost too much"},
                              "the player gave the game up: it cost too much"),
                             ({"result": None}, "it has no result"),
                             ({"round_limit": 40}, "it was cut short"),
                             ({"limits": {**LIMITS, "tokens": LIMITS["tokens"] * 2}},
                              "it was played with another budget for a turn than the standing one")):
            self.assertEqual(rated.uncounted({**game, **changes}), why)
        self.assertEqual([rated.points(finished("a-player", "naval", took)) for took in (1, 0.5, 0)], [1, 0.5, 0])


# The site's rating of a person from results against bots, as the cases below ask for it.
SITES_RATING = """\
import { pathToFileURL } from "node:url";
const model = await import(pathToFileURL(process.argv[2]).href);
console.log(JSON.stringify(JSON.parse(process.argv[3]).map(results => {
  let weights = model.prior, narrowest = Infinity;
  for (const [elo, score] of results) {
    weights = model.againstBot(weights, elo, score);
    narrowest = Math.min(narrowest, model.estimate(weights).deviation);
  }
  return { ...model.estimate(weights), narrowest };
})));
"""


class TheRating(unittest.TestCase):
    def games(self, **took):
        return [(ELO[bot], points) for bot, each in took.items() for points in each]

    def test_it_is_the_sites_rating_of_a_person(self):
        """These are what site/rating-model.mjs makes of the same results."""
        for results, rating, deviation, interval in (
                ({}, 1000, 350, [425, 1575]),
                ({"supply": [0], "naval": [0]}, 414, 262, [-10, 850]),
                ({"supply": [0, 0], "forager": [0, 0], "naval": [0, 0]}, 139, 193, [-190, 445]),
                ({"supply": [1, 1], "forager": [1, 0], "naval": [0, 0]}, 689, 173, [405, 975]),
                ({"supply": [0.5], "forager": [0.5], "naval": [1], "trident": [0.5]}, 1040, 231, [670, 1430]),
                ({"supply": [1, 1], "forager": [1, 1], "naval": [1, 1], "brigantine": [1, 1], "armada": [0, 0],
                  "breakwater": [0, 0], "trident": [0, 0]}, 1310, 135, [1085, 1530])):
            self.assertEqual(rated.rating(self.games(**results)),
                             {"rating": rating, "deviation": deviation, "interval": interval,
                              "provisional": deviation > 150})

    def test_the_order_of_the_games_doesnt_matter(self):
        games = self.games(supply=[1, 1], forager=[1, 0.5], naval=[0, 1], brigantine=[0, 0], armada=[0.5, 0])
        first = rated.rating(games)
        for seed in range(5):
            shuffled = list(games)
            random.Random(seed).shuffle(shuffled)
            self.assertEqual(rated.rating(shuffled), first)

    @unittest.skipUnless(shutil.which("node"), "node isn't installed")
    def test_it_agrees_with_the_sites_own_code(self):
        chance = random.Random(7)
        cases = [[(chance.choice(list(ELO.values())), chance.choice((0, 0, 0.5, 1, 1)))
                  for _ in range(chance.randrange(15))] for _ in range(40)]
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp, "rating.mjs")
            script.write_text(SITES_RATING, encoding="utf-8")
            done = subprocess.run(["node", str(script), str(ROOT / "site" / "rating-model.mjs"), json.dumps(cases)],
                                  capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        theirs = json.loads(done.stdout)
        # The site keeps a person's rating at least 80 wide, which a model's isn't held to: no case gets there.
        self.assertTrue(all(case["narrowest"] is None or case["narrowest"] > 85 for case in theirs))
        for results, case in zip(cases, theirs):
            mine = rated.rating(results)
            self.assertEqual((mine["rating"], mine["deviation"], mine["interval"]),
                             (case["elo"], case["deviation"], case["interval"]), results)


class TheSameBots(unittest.TestCase):
    """A rated game is against the bot that the season of bots rated."""

    def setUp(self):
        self.root = Path(entered(self, tempfile.TemporaryDirectory()))
        self.files = {"bots/one_bot.py": b"import helper\n", "bots/helper.py": b"# helps\n", "bots/two_bot.rs": b"fn main() {}\n",
                      "kits/python/bitbath.py": b"# the kit\n"}
        for path, content in self.files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_bytes(content)
        self.track = {"name": "islets", "python_kit": "kits/python/bitbath.py", "references": {
            "one": {"files": ["bots/one_bot.py", "bots/helper.py"], "run": "python one_bot.py"},
            "two": {"files": ["bots/two_bot.rs"], "run": "./two_bot", "build": "rustc -O two_bot.rs"}}}

    def sha256(self, files):
        return hashlib.sha256(archive_of(files)).hexdigest()

    def test_a_bot_is_its_files_the_kit_and_its_commands(self):
        # As the arena makes a reference bot's directory: its files side by side, the kit beside Python, a bot.toml.
        one = {"one_bot.py": b"import helper\n", "helper.py": b"# helps\n", "bitbath.py": b"# the kit\n",
               "bot.toml": b'run = "python one_bot.py"\n'}
        two = {"two_bot.rs": b"fn main() {}\n", "bot.toml": b'run = "./two_bot"\nbuild = "rustc -O two_bot.rs"\n'}
        self.assertEqual(rated.here(self.track, "one", self.root), self.sha256(one))
        self.assertEqual(rated.here(self.track, "two", self.root), self.sha256(two))
        # A change to any of them is another bot.
        for path, name in (("bots/one_bot.py", "one_bot.py"), ("bots/helper.py", "helper.py"),
                           ("kits/python/bitbath.py", "bitbath.py")):
            (self.root / path).write_bytes(self.files[path] + b"# changed\n")
            self.assertEqual(rated.here(self.track, "one", self.root), self.sha256({**one, name: one[name] + b"# changed\n"}))
            (self.root / path).write_bytes(self.files[path])
        self.assertEqual(rated.here(self.track, "one", self.root), self.sha256(one))

    def test_it_is_what_the_arena_has_of_the_repositorys_bots(self):
        # The arena's own way with the bots of the real track, from the files as they are here.
        track = play.tracks.load("islets")
        for name, spec in track["references"].items():
            files = arena.reference_files(spec, lambda path: (ROOT / path).read_bytes(), track["python_kit"])
            self.assertEqual(rated.here(track, name), self.sha256(files), name)

    def test_a_changed_bot_isnt_the_one_that_was_rated(self):
        site_files(self.root, sha256=lambda track, name: rated.here(self.track, "one", self.root))
        with mock.patch.object(rated, "ROOT", self.root), mock.patch.object(play, "ROOT", self.root):
            self.assertEqual(rated.as_rated(self.root, "islets-9")["naval"],
                             (rated.here(self.track, "one", self.root), "0123456789abcdef0123"))
            self.assertNotIn("a-guest", rated.as_rated(self.root, "islets-9"))
            track = {**self.track, "references": {"naval": self.track["references"]["one"]}}
            self.assertEqual(rated.same_bot(track, "islets-9", "naval"), rated.here(self.track, "one", self.root))
            (self.root / "bots/helper.py").write_bytes(b"# helps otherwise\n")
            with self.assertRaisesRegex(BenchmarkError, r"^naval isn't the bot that islets-9 rated: bots/one_bot\.py, or a "
                                                        r"file it runs with, isn't as it is in commit 0123456789ab the "
                                                        r"season's bots are from\. A rated game against it wouldn't be "
                                                        r"against the bot its rating is of: put those files back, or have "
                                                        r"the arena carry the season on with the bots as they are now$"):
                rated.same_bot(track, "islets-9", "naval")
            # Without the arena's record of the season there is nothing to hold a bot to.
            self.assertEqual((rated.as_rated(self.root, "islets-8"), rated.same_bot(track, "islets-8", "naval")), ({}, None))

    def test_an_entry_or_a_guest_is_the_file_the_arena_played(self):
        tmp = a_season(self)
        for name, files in (("model-x-4h", "entries/2026-model-x"), ("otter-2", "guests/otter-2")):
            path = tmp / files / "submission.tar"
            self.assertEqual(rated.same_bot(self.track, "nines", name), hashlib.sha256(path.read_bytes()).hexdigest())
            path.write_bytes(path.read_bytes() + b"more")
            with self.assertRaisesRegex(BenchmarkError, f"submission.tar isn't the file that nines played as {name}"):
                rated.same_bot(self.track, "nines", name)
            # Its files are only where the arena is.
            with mock.patch.object(uploads, "SEASONS", tmp / "elsewhere"), \
                    self.assertRaisesRegex(BenchmarkError, f"^there's no bot named '{name}' to play. .* This machine "
                                                           "hasn't the arena's records of nines"):
                rated.same_bot(self.track, "nines", name)
        self.assertEqual(Box.made, [])


class TheTable(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        entered(self, mock.patch.object(play, "PLAYS", self.tmp / "plays"))
        self.root = site_files(self.tmp / "root")

    def test_minute_reasoning_keeps_updating_after_losing_the_question_mark(self):
        # Unlike learning agents, a reasoning evaluation can go below 80.
        expected = {12: (1000, 100, True), 21: (1000, 76, True), 22: (1010, 75, False), 23: (1025, 73, False)}
        for count in range(1, 24):
            bot, elo = ("brigantine", 1277) if count == 22 else ("naval", 1000)
            game = finished("gpt-6-luna-medium-hand", bot, 1 if count == 23 else 0.5,
                            seed=8410 + count, season=minute.HAND_GROUP,
                            limits=minute.HAND_LIMITS, turn_clock=True, opponent_turn_seconds=60,
                            runner={"turns": 10, "think_ms": 20000})
            game["rated"].update(league="minute", opponent_rating=elo)
            kept(game)
            if count in expected:
                row, = rated.standings(self.root, "islets", timed=True)["rows"]
                self.assertEqual((row["rating"], row["deviation"], row["provisional"]), expected[count])

    def a_season(self):
        medium, high = "gpt-6-luna-medium-hand", "gpt-6-luna-high-hand"
        for bot, side, took in (("supply", 1, 1), ("supply", 2, 1), ("forager", 1, 1), ("forager", 2, 0), ("naval", 1, 0)):
            kept(finished(medium, bot, took, side))
        kept(finished(medium, "naval", 0, 2, finished="2026-12-21T02:00:00+00:00", cost=None))
        for bot in STAGES[0]:
            for side in (1, 2):
                kept(finished(high, bot, 0, side, effort="high", cost={"dollars": 2.5, "prices": PRICES},
                              totals={**TOTALS, "turns": 150, "ended": {"player": 150}, "seconds": 9000.0}))
        # Games that don't count, and games that aren't this season's players'.
        kept(finished(medium, "naval", 1, void="the player's seat ran out of time on 2 of its turns"))
        kept(finished(medium, "naval", 1, round_limit=40))
        kept(finished(medium, "naval", 1, season="islets-8-hand"))
        kept(finished(medium, "a-guest", 1))
        kept(finished("scripted-hand", "naval", 1, model="scripted", provider="scripted", effort=None, cost=None))
        (play.PLAYS / "20261211-051556-gpt-6-luna-vs-naval").mkdir()
        (play.PLAYS / "20261211-051556-gpt-6-luna-vs-naval" / "play.json").write_text(
            json.dumps({k: v for k, v in finished("x", "naval", 1).items() if k != "rated"}), encoding="utf-8")

    def test_each_player_is_rated_from_its_games_that_count(self):
        self.a_season()
        table = rated.standings(self.root, "islets")
        self.assertEqual({k: v for k, v in table.items() if k != "rows"},
                         {"season": "islets-9-hand", "against": "islets-9", "date": "2026-12-21", "limits": LIMITS,
                          "stages": STAGES})
        self.assertEqual(table["rows"], [
            {"player": "gpt-6-luna-medium-hand", "model": "gpt-6-luna", "effort": "medium", "provider": "openai",
             "rating": 689,
             "deviation": 173, "interval": [405, 975], "provisional": True, "wins": 3, "draws": 0, "losses": 3,
             "stage": 1, "bots": ["gpt-6-luna-1h"], "turns": 1800, "short": 18, "tokens": 6667, "seconds": 30.0,
             "dollars": None},
            {"player": "gpt-6-luna-high-hand", "model": "gpt-6-luna", "effort": "high", "provider": "openai",
             "rating": 139,
             "deviation": 193, "interval": [-190, 445], "provisional": True, "wins": 0, "draws": 0, "losses": 6,
             "stage": 1, "bots": ["gpt-6-luna-1h"], "turns": 900, "short": 0, "tokens": 13333, "seconds": 60.0,
             "dollars": 2.5}])
        # The stand-in that plays by rule is a player only where it is asked for.
        self.assertEqual([row["player"] for row in rated.standings(self.root, "islets", scripted=True)["rows"]],
                         ["scripted-hand", "gpt-6-luna-medium-hand", "gpt-6-luna-high-hand"])
        # What a player has played is its games that count, each once: the first of a game played twice.
        self.assertEqual(rated.played("islets-9-hand", "gpt-6-luna-medium-hand"),
                         {("supply", 1, 1001): 1, ("supply", 2, 1001): 1, ("forager", 1, 1001): 1,
                          ("forager", 2, 1001): 0, ("naval", 1, 1001): 0, ("naval", 2, 1001): 0,
                          ("a-guest", 1, 1001): 1})
        kept(finished("gpt-6-luna-medium-hand", "naval", 1, 2))
        self.assertEqual(rated.played("islets-9-hand", "gpt-6-luna-medium-hand")[("naval", 2, 1001)], 0)
        self.assertEqual(rated.standings(self.root, "islets")["rows"], table["rows"])

    def test_a_guest_has_the_rating_of_the_guests_own_table(self):
        # The season's bots have theirs from the bots' table, and a guest that no stage has isn't there.
        built = {"gpt-6-luna-1h": 902, "gpt-6-sol-gpu": 1631}
        self.assertEqual(rated.leaderboard(self.root, "islets"), ("islets-9", {**ELO, **built}))
        player = "gpt-6-luna-medium-hand"
        for side in (1, 2):
            kept(finished(player, GUEST, 1, side, stage=4))
        row, = rated.standings(self.root, "islets")["rows"]
        self.assertEqual((row["wins"], row["rating"]), (2, rated.rating([(1844, 1)] * 2)["rating"]))
        # Where the arena's results aren't, the games stand for nothing, and `--standings` says why.
        (self.root / "arena" / "islets-9" / "guests" / "ratings.json").unlink()
        self.assertNotIn(GUEST, rated.leaderboard(self.root, "islets")[1])
        out = io.StringIO()
        with mock.patch.object(rated, "ROOT", self.root), contextlib.redirect_stdout(out):
            play.play(arguments("--standings"))
        self.assertEqual(out.getvalue().splitlines(), ["No rated game counts yet in islets-9-hand."] + [
            f"  doesn't count: 20261220-10000{side - 1}-{player}-vs-{GUEST}-p{side}-s1001: {GUEST} has no rating in "
            "islets-9 on this machine" for side in (1, 2)])

    def test_a_player_is_set_beside_the_bots_its_model_built(self):
        self.assertEqual(dict(rated.built_by(self.root, "islets-9")),
                         {"gpt-6-luna": ["gpt-6-luna-1h"], "gpt-6-sol": ["gpt-6-sol-gpu"], "gemini-4-neon-high": [TOP]})
        self.assertEqual(dict(rated.built_by(self.root, "islets-8")), {})
        kept(finished("gpt-6-sol-low-hand", "naval", 1, model="gpt-6-sol", effort="low", stage=3))
        kept(finished("gpt-unlisted-low-hand", "naval", 0, model="gpt-unlisted", effort="low"))
        rows = {row["player"]: row for row in rated.standings(self.root, "islets")["rows"]}
        self.assertEqual([(row["bots"], row["stage"]) for row in rows.values()], [(["gpt-6-sol-gpu"], 3), ([], 1)])

    def test_a_model_on_an_account_has_a_row_of_its_own(self):
        key, account = "gpt-6-luna-high-hand", "gpt-6-luna-high-codex-hand"
        for side, version in ((1, "0.180.0"), (2, "0.177.4")):
            kept(finished(key, "naval", 0, side, effort="high"))
            kept(finished(account, "naval", 1, side, effort="high", provider="codex", cost=None, through=through(23),
                          codex={"version": version, "image": "sha256:an-image", "offered": []}))
        table = rated.standings(self.root, "islets")
        rows = {row["player"]: row for row in table["rows"]}
        # The row says how the model is reached, and through which Codex where it is through one.
        self.assertEqual([(name, row["model"], row["effort"], row["provider"], row.get("codex"), row["wins"],
                           row["losses"], row["dollars"]) for name, row in rows.items()],
                         [(account, "gpt-6-luna", "high", "codex", ["0.177.4", "0.180.0"], 2, 0, None),
                          (key, "gpt-6-luna", "high", "openai", None, 0, 2, 1.1)])
        self.assertEqual([row["bots"] for row in rows.values()], [["gpt-6-luna-1h"]] * 2)
        # Nothing is paid by the token on an account, so its games have no cost to print.
        printed = [line.split() for line in rated.shown(table).splitlines()[2:]]
        self.assertEqual([(line[1], line[-1]) for line in printed], [(account, "-"), (key, "$1.10")])
        # What a name stands for is what the games that have it say.
        self.assertEqual(rated.whose("islets-9-hand", account), ("gpt-6-luna", "high", "codex"))
        self.assertEqual(rated.whose("islets-9-hand", key), ("gpt-6-luna", "high", "openai"))
        self.assertIsNone(rated.whose("islets-9-hand", "gpt-6-luna-low-hand"))
        self.assertIsNone(rated.whose("islets-8-hand", key))

    def test_the_file_the_site_reads(self):
        dest = self.root / "web" / "islets-hand-standings.js"
        # With no game played, the table is written without rows, as it is checked in.
        self.assertEqual(rated.refresh(self.root)["rows"], [])
        empty = dest.read_bytes()
        lines = empty.decode().split("\n")
        self.assertEqual((lines[0], lines[1], lines[-2], lines[-1]),
                         ("// Generated from the games that models played by hand by bench/rated.py.",
                          "const ISLETS_HAND_STANDINGS = {",
                          'if (typeof module !== "undefined") module.exports = ISLETS_HAND_STANDINGS;', ""))
        self.assertNotIn(b"\r", empty)
        self.assertEqual(json.loads("{" + "\n".join(lines[2:-2])[:-1]),
                         {"season": "islets-9-hand", "against": "islets-9", "date": None, "limits": LIMITS,
                          "stages": STAGES, "rows": []})
        self.a_season()
        table = rated.refresh(self.root)
        full = dest.read_bytes()
        self.assertEqual(json.loads(full.decode().split(" = ", 1)[1].rsplit(";\nif ", 1)[0]), table)
        self.assertEqual([row["player"] for row in table["rows"]], ["gpt-6-luna-medium-hand", "gpt-6-luna-high-hand"])
        self.assertEqual(sorted(p.name for p in dest.parent.iterdir()), ["islets-hand-standings.js", "islets-standings.js"])
        # It is the same file however often it is written, and a clone without the games keeps it as it came.
        rated.refresh(self.root)
        self.assertEqual(dest.read_bytes(), full)
        with mock.patch.object(play, "PLAYS", self.tmp / "nothing-played"):
            self.assertEqual(rated.refresh(self.root)["rows"], [])
        self.assertEqual(dest.read_bytes(), full)

    @unittest.skipUnless(shutil.which("node"), "node isn't installed")
    def test_the_file_is_one_a_page_and_a_script_can_load(self):
        self.a_season()
        rated.refresh(self.root)
        dest = self.root / "web" / "islets-hand-standings.js"
        done = subprocess.run(["node", "-e", "const t = require(process.argv[1]); console.log(t.season, t.rows.length)",
                               str(dest)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "islets-9-hand 2"), done.stderr)

    def test_what_is_printed(self):
        self.assertEqual(rated.shown(rated.standings(self.root, "islets")), "No rated game counts yet in islets-9-hand.")
        self.a_season()
        lines = rated.shown(rated.standings(self.root, "islets")).splitlines()
        self.assertEqual(lines[0], "Played by hand against the bots of islets-9; a rating with a ? is provisional:")
        self.assertEqual([line.split() for line in lines[1:]], [
            ["#", "player", "rating", "90%", "range", "W", "D", "L", "tokens", "a", "turn", "ran", "out", "a", "game"],
            ["1", "gpt-6-luna-medium-hand", "689?", "405..975", "3", "0", "3", "6,667", "18", "of", "1,800", "-"],
            ["2", "gpt-6-luna-high-hand", "139?", "-190..445", "0", "0", "6", "13,333", "0", "of", "900", "$2.50"]])
        # The columns line up.
        self.assertEqual((lines[1].index("rating"), lines[1].index("a game")),
                         (lines[2].index("689?"), lines[3].index("$2.50")))
        self.assertEqual(lines[2].index("689?"), lines[3].index("139?"))

    def test_the_command_rates_and_says_what_doesnt_count(self):
        self.a_season()
        out = io.StringIO()
        with mock.patch.object(rated, "ROOT", self.root), contextlib.redirect_stdout(out):
            play.play(arguments("--standings"))
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "Played by hand against the bots of islets-9; a rating with a ? is provisional:")
        self.assertEqual(lines[4:], [
            "  doesn't count: 20261220-100012-gpt-6-luna-medium-hand-vs-naval-p1-s1001: the player's seat ran out of "
            "time on 2 of its turns",
            "  doesn't count: 20261220-100013-gpt-6-luna-medium-hand-vs-naval-p1-s1001: it was cut short",
            "  doesn't count: 20261220-100015-gpt-6-luna-medium-hand-vs-a-guest-p1-s1001: a-guest has no rating in "
            "islets-9 on this machine"])
        self.assertTrue((self.root / "web" / "islets-hand-standings.js").is_file())


class GamesAtOnce(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        self.begun, self.said = [], []
        entered(self, mock.patch.object(rated, "LOOK", 0.02))

    def begin(self, spec):
        bot, side, seed = spec
        self.begun.append(spec)
        directory = self.tmp / f"{bot}-{side}-{seed}"
        directory.mkdir()
        return play.Game(directory, {"opponent": bot, "side": side, "seed": seed}, [], {})

    def together(self, runner, specs, at_once, **how):
        with mock.patch.object(rated, "run", runner):
            return rated.together(setup(), specs, self.begin, at_once, say=self.said.append, **how)

    def test_so_many_games_are_played_at_a_time(self):
        specs = [(bot, side, 1001) for bot in ("supply", "forager", "naval", "armada") for side in (1, 2)][:7]
        runner = Runner({specs[0]: 1, specs[1]: 0.5}, takes=0.05)
        done, stopped = self.together(runner, specs, 3)
        self.assertEqual((runner.most, stopped, sorted(done), sorted(self.begun)), (3, None, sorted(specs), sorted(specs)))
        self.assertEqual([(done[spec]["result"]["won"], done[spec]["result"]["drawn"], done[spec]["void"],
                           done[spec]["cost"]["dollars"]) for spec in specs[:3]],
                         [(True, False, None, 1.1), (False, True, None, 1.1), (False, False, None, 1.1)])
        self.assertEqual(sorted(unstamped(line) for line in self.said)[:3], [
            "  [..] armada, moving first, map 1001: lost by cities in round 300; $1.10",
            "  [..] forager, moving first, map 1001: lost by cities in round 300; $1.10",
            "  [..] forager, moving second, map 1001: lost by cities in round 300; $1.10"])
        self.assertIn("  [..] supply, moving first, map 1001: won by cities in round 300; $1.10", map(unstamped, self.said))
        self.assertIn("  [..] supply, moving second, map 1001: a draw in round 300; $1.10", map(unstamped, self.said))

    def test_a_run_is_stopped_at_what_it_may_cost(self):
        # Two of four games are begun, and what they have used so far is over what the run may cost.
        specs = [(bot, side, 1001) for bot in ("supply", "naval") for side in (1, 2)]
        runner = Runner({spec: "slow" for spec in specs})
        done, stopped = self.together(runner, specs, 2, most=1.0)
        self.assertEqual(stopped, "the run reached the $1 it was allowed to cost")
        self.assertEqual((len(done), sorted(done), len(runner.played)), (2, sorted(self.begun), 2))
        for record in done.values():
            self.assertEqual((record["void"], record.get("result"), record["cost"]["dollars"], record["totals"]["turns"]),
                             ("the run reached the $1 it was allowed to cost", None, 0.55, 12))
        self.assertEqual(sorted(unstamped(line).split(": ", 1)[1] for line in self.said),
                         ["doesn't count: the run reached the $1 it was allowed to cost; $0.55"] * 2)
        # What the run cost before these games counts too, and a run under its cost goes on.
        self.begun.clear()
        for directory in list(self.tmp.iterdir()):
            shutil.rmtree(directory)
        done, stopped = self.together(Runner({specs[0]: "slow"}), specs[:1], 1, most=1.0, before=0.5)
        self.assertEqual((stopped, done[specs[0]]["void"]), ("the run reached the $1 it was allowed to cost",) * 2)
        for directory in list(self.tmp.iterdir()):
            shutil.rmtree(directory)
        done, stopped = self.together(Runner({specs[0]: 1}), specs[:1], 1, most=1.2)
        self.assertEqual((stopped, done[specs[0]]["void"]), (None, None))

    def test_a_long_run_says_where_its_games_are(self):
        specs = [("supply", 2, 1001), ("naval", 1, 1001)]
        runner = Runner({spec: "slow" for spec in specs})

        def say(text):
            self.said.append(text)
            if "round" in text:
                runner.release.set()

        with mock.patch.object(play, "BEAT", 0.05), mock.patch.object(rated, "run", runner):
            done, stopped = rated.together(setup(), specs, self.begin, 2, say=say)
        self.assertIsNone(stopped)
        # Each game has a line, then the run has one. Here the games have no replay to tell the armies by. What the
        # lines mean is said once, by the first game in them.
        self.assertEqual([unstamped(text) for text in self.said[:2]], [
            "  How each game stands, once a minute, with the model's numbers before the bot's. naval/1 is the game "
            "against naval in which the model moves first.",
            "  [..] naval/1 round 13; 500k tokens in, 1.0M out\n"
            "          supply/2 round 25; 500k tokens in, 1.0M out\n"
            "          $1.10 so far"])
        self.assertEqual(sum("once a minute" in text for text in self.said), 1)
        self.assertEqual([done[spec]["void"] for spec in specs], [None, None])

    def test_on_several_maps_a_game_is_called_by_its_map_too(self):
        specs = [("supply", 2, 1001), ("supply", 2, 1002)]
        runner = Runner({spec: "slow" for spec in specs})

        def say(text):
            self.said.append(unstamped(text))
            if "round" in text:
                runner.release.set()

        with mock.patch.object(play, "BEAT", 0.05), mock.patch.object(rated, "run", runner):
            rated.together(setup(), specs, self.begin, 2, say=say)
        self.assertTrue(self.said[0].endswith(" supply/2 on map 1001 is the game against supply in which the model "
                                              "moves second."), self.said[0])
        self.assertEqual([line.split(";")[0].strip() for line in self.said[1].splitlines()[:2]],
                         ["[..] supply/2 on map 1001 round 25", "supply/2 on map 1002 round 25"])

    def test_a_game_that_ends_while_the_games_are_looked_at_isnt_said_to_go_on(self):
        specs = [("naval", 1, 1001), ("supply", 1, 1001)]
        inner, over, looks = Runner({specs[0]: "slow"}), threading.Event(), []

        def runner(game, stop):
            if game.record["opponent"] == "supply":
                over.wait(20)
            return inner(game, stop)

        def progress(setup, game):
            looks.append(game.record["opponent"])
            if game.record["opponent"] == "supply":
                over.set()
                while not any("supply, moving first" in line for line in self.said):
                    time.sleep(0.01)
            return "round 5 of 300", 3600

        def say(text):
            self.said.append(unstamped(text))
            if "round 5" in text:
                inner.release.set()

        with mock.patch.object(play, "BEAT", 0.3), mock.patch.object(rated, "run", runner), \
                mock.patch.object(play, "progress", progress):
            done, _ = rated.together(setup(), specs, self.begin, 2, say=say)
        self.assertEqual((sorted(done), looks[:2]), (specs, ["naval", "supply"]))
        self.assertIn("  [..] supply, moving first, map 1001: lost by cities in round 300; $1.10", self.said[0])
        self.assertEqual(self.said[2], "  [..] naval/1 round 5 of 300\n          up to 1 h more at this pace; $1.65 so far")

    def test_a_game_that_cant_be_begun_ends_the_run_once_the_others_are_over(self):
        specs = [(bot, 1, 1001) for bot in ("supply", "forager", "naval")]
        runner = Runner(takes=0.05)

        def begin(spec):
            if spec[0] == "forager":
                raise BenchmarkError("forager couldn't be built")
            return self.begin(spec)

        with mock.patch.object(rated, "run", runner), self.assertRaisesRegex(BenchmarkError, "forager couldn't be built"):
            rated.together(setup(), specs, begin, 3, say=self.said.append)
        self.assertEqual((sorted(runner.played), len(self.said)), ([specs[2], specs[0]], 2))

    def test_where_no_more_games_are_to_begin_the_ones_going_are_played_out(self):
        # Two at a time: one of the first two ends, the next isn't to begin, and the other plays on.
        specs = [(bot, side, 1001) for bot in ("supply", "forager", "naval") for side in (1, 2)]
        order, runner = itertools.count(1), Runner(used=45)
        said = "the plan's weekly limit is at 45% used, and --max-plan is 40"

        def begin(spec):
            number = next(order)
            if number > 2:
                raise rated.Enough(said)
            if number == 2:
                runner.results[spec] = "slow"
            return self.begin(spec)

        def say(text):
            self.said.append(unstamped(text))
            if "no new game begins" in text:
                # The game that is going goes on from here, and nothing has stopped it.
                runner.release.set()

        with mock.patch.object(rated, "run", runner):
            done, stopped = rated.together(setup(account=True), specs, begin, 2, say=say)
        self.assertEqual((sorted(done), stopped), (sorted(self.begun), said))
        self.assertEqual([(record["void"], record["result"]["round"]) for record in done.values()], [(None, 300)] * 2)
        # It was said once, between the two games, and no game after it was so much as asked for.
        self.assertEqual((len(self.said), self.said[1], next(order)), (3, "  [..] no new game begins: " + said, 4))

    def test_a_game_that_is_interrupted_says_so_and_not_why_no_more_began(self):
        specs = [("supply", 1, 1001), ("naval", 1, 1001)]
        order, runner, sleep = itertools.count(1), Runner({spec: "slow" for spec in specs}), time.sleep

        def begin(spec):
            if next(order) > 1:
                raise rated.Enough("the plan is used up")
            return self.begin(spec)

        def interrupted(seconds):
            if any("no new game begins" in line for line in self.said):
                raise KeyboardInterrupt
            sleep(seconds)

        with mock.patch.object(rated, "run", runner), mock.patch.object(rated.time, "sleep", interrupted), \
                self.assertRaises(KeyboardInterrupt):
            rated.together(setup(account=True), specs, begin, 2, say=self.said.append)
        record, = (json.loads(path.read_text(encoding="utf-8")) for path in self.tmp.glob("*/play.json"))
        self.assertEqual(record["void"], "the run was interrupted")

    def test_the_games_of_a_run_on_an_account_can_be_stopped_at_what_may_be_used_of_the_plan(self):
        # Two of four games are begun, and each is told that 45% of the plan's weekly limit is used.
        specs = [(bot, side, 1001) for bot in ("supply", "naval") for side in (1, 2)]
        said = "the plan's weekly limit is at 45% used, and --max-plan is 40"
        with mock.patch.object(rated, "run", Runner({spec: "slow" for spec in specs}, used=45)) as runner:
            done, stopped = rated.together(setup(account=True), specs, self.begin, 2, say=self.said.append, plan=40)
        self.assertEqual(stopped, said)
        self.assertEqual((len(done), sorted(done), len(runner.played)), (2, sorted(self.begun), 2))
        for record in done.values():
            self.assertEqual((record["void"], record.get("result"), record.get("cost"), record["through"]),
                             (said, None, None, through(45)))
        self.assertEqual(sorted(unstamped(line).split(": ", 1)[1] for line in self.said), ["doesn't count: " + said] * 2)
        # A run whose games are told of less goes on, and so does one that is told nothing: the game is looked at
        # for a while before it ends, and isn't stopped.
        for used, plan in ((44.9, 45), (None, 40)):
            for directory in list(self.tmp.iterdir()):
                shutil.rmtree(directory)
            runner = Runner({specs[0]: "slow"}, used=used)
            threading.Timer(0.5, runner.release.set).start()
            with mock.patch.object(rated, "run", runner):
                done, stopped = rated.together(setup(account=True), specs[:1], self.begin, 1, say=self.said.append,
                                               plan=plan)
            self.assertEqual((stopped, done[specs[0]]["void"], done[specs[0]]["result"]["round"]), (None, None, 300))

    def test_how_much_of_the_plan_is_used(self):
        # The most-used of the plan's limits is the one that counts, by the last word of each game.
        five = {"used_percent": 61.5, "window_minutes": 300}
        words = [play.last_told(one) for one in (through(45), through(50, first=99), None, {}, {"limits": {}})]
        self.assertEqual(words[2:], [None] * 3)
        self.assertEqual(play.plan_used(words), (50, "weekly limit"))
        self.assertEqual(play.plan_used([*words, {"primary": five, "secondary": None}]), (61.5, "5-hour limit"))
        self.assertIsNone(play.plan_used([None, {}, {"primary": {}}, {"primary": None}]))
        # A run is at its end at the percent it was given, and not only past it.
        said = "the plan's weekly limit is at 50% used, and --max-plan is 50"
        self.assertEqual([rated.reached((percent, "weekly limit"), 50) for percent in (49.9, 50)], [None, said])
        self.assertIsNone(rated.reached(None, 50))
        self.assertEqual(rated.reached((100, "weekly limit"), 100),
                         "the plan's weekly limit is at 100% used, and --max-plan is 100")

    def test_what_a_run_last_heard_of_the_plan_is_from_the_game_that_ended_last(self):
        def game(finished, last):
            return {"finished": f"2026-12-20T{finished}:00:00+00:00", "through": through(last, first=1)}

        heard = dict(through(20, first=20)["limits"])
        rated.hear(heard, [game(14, 30), game(15, 33), {"finished": "z"}, game(13, 28),
                           {"finished": "z", "through": {"limits": {}}}])
        self.assertEqual(heard, through(33, first=20)["limits"])
        rated.hear(heard, [])
        self.assertEqual(heard, through(33, first=20)["limits"])
        self.assertEqual(play.plan_use(heard), ": the plan's weekly limit went from 20% used to 33%")

    def test_a_long_run_on_an_account_says_how_much_of_the_plan_is_used(self):
        specs = [("supply", 2, 1001), ("naval", 1, 1001)]
        runner = Runner({spec: "slow" for spec in specs}, used=31.5)

        def say(text):
            self.said.append(text)
            if "round" in text:
                runner.release.set()

        with mock.patch.object(play, "BEAT", 0.05), mock.patch.object(rated, "run", runner):
            done, stopped = rated.together(setup(account=True), specs, self.begin, 2, say=say, plan=90)
        self.assertIsNone(stopped)
        self.assertEqual(unstamped(self.said[1]),
                         "  [..] naval/1 round 13; 500k tokens in, 1.0M out\n"
                         "          supply/2 round 25; 500k tokens in, 1.0M out\n"
                         "          the plan's weekly limit at 31.5% used")
        self.assertEqual([done[spec]["void"] for spec in specs], [None, None])

    def test_a_games_room_is_closed_when_the_game_is_over(self):
        # One game ends, one is stopped with the run, and one can't be played at all.
        specs = [(bot, 1, 1001) for bot in ("supply", "forager", "naval")]
        rooms, inner = Room.fresh(), Runner({specs[0]: 1, specs[2]: "slow"}, used=45)

        def begin(spec):
            game = self.begin(spec)
            game.room = rooms("islets", "gpt-6-luna", "high").open()
            return game

        def runner(game, stop):
            # The room is there for as long as its game is played.
            self.assertNotIn(game.room.container, rooms.closed)
            if game.record["opponent"] == "forager":
                raise OSError("the runner couldn't be started")
            return inner(game, stop)

        with mock.patch.object(rated, "run", runner), self.assertRaisesRegex(OSError, "the runner couldn't be started"):
            rated.together(setup(account=True), specs, begin, 3, say=self.said.append, plan=40)
        self.assertEqual((sorted(rooms.opened), sorted(rooms.closed)), (["room-1", "room-2", "room-3"],) * 2)

    def test_a_game_isnt_started_once_the_run_is_stopped(self):
        stop = threading.Event()
        stop.set()
        self.assertIs(rated.run(play.Game(self.tmp, {}, ["a-program-that-isnt-there"], {}), stop), False)
        self.assertEqual(list(self.tmp.iterdir()), [])


class Rating:
    """What the tests of the command have in common: games that come out as
    a table says, in a repository and a place for games of their own."""

    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        self.root = site_files(self.tmp / "root")
        self.runner = Runner()
        self.ready = entered(self, mock.patch.object(
            play, "ready", side_effect=lambda args, opponents, limits=None: setup(
                args.model, args.effort, play.prices_for(args), account=args.account)))
        self.here = dict.fromkeys(RATINGS)      # a bot's sha256 where it isn't the one the season has
        self.others = Other.fresh()
        for module, name, value in ((play, "PLAYS", self.tmp / "plays"), (rated, "ROOT", self.root),
                                    (rated, "run", self.runner), (rated, "LOOK", 0.02), (rated, "Entrant", self.others),
                                    (rated, "here", lambda track, name: self.here[name] or as_rated(track, name))):
            entered(self, mock.patch.object(module, name, value))

    def rate(self, *given, out=None):
        out = out or io.StringIO()
        with contextlib.redirect_stdout(out):
            play.play(arguments("--rated", *given))
        return unstamped(out.getvalue()).splitlines()

    def records(self):
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(play.PLAYS.glob("*/play.json"))]

    def table(self):
        text = (self.root / "web" / "islets-hand-standings.js").read_text(encoding="utf-8")
        return json.loads(text.split(" = ", 1)[1].rsplit(";\nif ", 1)[0])


class TheRun(Rating, unittest.TestCase):
    """The command, for a model behind an API."""

    def test_minute_defaults_to_the_weakest_stage_and_uses_league_code_opponents(self):
        self.assertEqual({bot for stage in rated.MINUTE_STAGES for bot in stage}, set(minute.ORDER))
        first = [(bot, side, 8411) for bot in ("supply", "forager", "naval") for side in (1, 2)]
        self.assertEqual(rated.schedule("islets", {}, [8411], timed=True), (1, first, None))
        self.assertEqual(rated.schedule("islets", dict.fromkeys(first, 0), [8411], timed=True)[1], [])
        wins = {(bot, side, 8411): 1 for bot in RATINGS for side in (1, 2)}
        self.assertEqual(rated.schedule("islets", wins, [8411], timed=True),
                         (4, [(bot, side, 8411) for bot in minute.BUILDS for side in (1, 2)], None))

    def test_minute_refuses_shortened_ratings_and_nonleague_opponents(self):
        with mock.patch.object(minute, "ratings") as request:
            for option, value in (("--rounds", "5"), ("--notes", "4000"), ("--turn-replies", "12"),
                                  ("--turn-tokens", "96000"), ("--side", "2"), ("--seed", "8411"),
                                  ("--against", "unknown"), ("--against", "supply,supply")):
                with self.subTest(option=option), self.assertRaises(BenchmarkError):
                    self.rate("--model", "scripted", "--league", "minute", option, value)
            request.assert_not_called()

    def test_matchmaking_requires_a_bounded_rated_minute_run(self):
        with mock.patch.object(minute, "ratings") as request:
            for options in (("--matchmake", "--max-games", "4"), ("--league", "minute", "--matchmake"),
                            ("--league", "minute", "--matchmake", "--max-games", "2", "--maps", "2"),
                            ("--league", "minute", "--publish-each"), ("--new-token",)):
                with self.subTest(options=options), self.assertRaises(BenchmarkError):
                    self.rate("--model", "scripted", *options)
            request.assert_not_called()

    def test_a_players_rated_games(self):
        player = "gpt-6-luna-medium-hand"
        self.runner.results = {("supply", 1, 1001): 1, ("supply", 2, 1001): 1, ("forager", 1, 1001): 1}
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "20")
        self.assertEqual(lines[:2], [f"{player}: gpt-6-luna at medium effort, by hand, in islets-9-hand. A turn: "
                                     "8 replies, 32,000 tokens, 600 seconds.", "Stage 1 of 4: 6 games, 6 at a time."])
        self.assertEqual(sorted(lines[2:8]), [
            "  [..] forager, moving first, map 1001: won by cities in round 300; $1.10",
            "  [..] forager, moving second, map 1001: lost by cities in round 300; $1.10",
            "  [..] naval, moving first, map 1001: lost by cities in round 300; $1.10",
            "  [..] naval, moving second, map 1001: lost by cities in round 300; $1.10",
            "  [..] supply, moving first, map 1001: won by cities in round 300; $1.10",
            "  [..] supply, moving second, map 1001: won by cities in round 300; $1.10"])
        self.assertEqual(lines[8], "Stage 2 of 4: 4 games, 4 at a time.")
        self.assertEqual(sorted(lines[9:13]), [
            "  [..] armada, moving first, map 1001: lost by cities in round 300; $1.10",
            "  [..] armada, moving second, map 1001: lost by cities in round 300; $1.10",
            "  [..] brigantine, moving first, map 1001: lost by cities in round 300; $1.10",
            "  [..] brigantine, moving second, map 1001: lost by cities in round 300; $1.10"])
        self.assertEqual(lines[13:16], [
            f"{player} has no more games to play: it took 0 of 4 points in stage 2, under the half that goes on to "
            "stage 3.",
            "This run cost $11.00.",
            "Played by hand against the bots of islets-9; a rating with a ? is provisional:"])
        self.assertEqual(lines[17].split()[:7], ["1", player, "671?", "395..940", "3", "0", "7"])
        self.assertEqual(lines[18:], ["The table is in web/islets-hand-standings.js. `play --publish` sends the games to "
                                      "the site; the table gets there when that file is committed and pushed."])
        # It was readied for every reference bot of the stages, with the standing budget for a turn. The last stage's
        # bots, which it never met, had no container.
        args, bots, limits = self.ready.call_args.args
        self.assertEqual((bots, limits, args.model), ([bot for stage in STAGES[:3] for bot in stage], LIMITS, "gpt-6-luna"))
        self.assertEqual(self.others.made, [])
        # Each game's record says what it is, and the runner was told the player's name and nothing about its length.
        records = self.records()
        self.assertEqual(len(records), 10)
        for record in records:
            self.assertRegex(record["id"], rf"^\d{{8}}-\d{{6}}-{player}-vs-{record['opponent']}-p{record['side']}-s1001$")
            self.assertEqual((record["rated"], record["limits"], record["round_limit"], record["seed"], record["void"]),
                             ({"player": player, "season": "islets-9-hand",
                               "stage": 1 if record["opponent"] in STAGES[0] else 2,
                               "opponent_sha256": "as-rated-" + record["opponent"]}, LIMITS, None, 1001, None))
            command = self.runner.commands[(record["opponent"], record["side"], 1001)]
            names = [player, record["opponent"]][::1 if record["side"] == 1 else -1]
            self.assertEqual([command[command.index(option) + 1] for option in ("--name1", "--name2", "--map")],
                             [*names, "seed:1001"])
            self.assertIn(f"--time{record['side']}", command)
            self.assertNotIn("--set", command)
            settings = json.loads((play.PLAYS / record["id"] / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual((settings["limits"], settings["max_cost"], settings["effort"]), (LIMITS, 20.0, "medium"))
        row, = self.table()["rows"]
        results = [(ELO[r["opponent"]], rated.points(r)) for r in records]
        self.assertEqual({k: row[k] for k in ("player", "wins", "draws", "losses", "stage", "dollars", "turns")},
                         {"player": player, "wins": 3, "draws": 0, "losses": 7, "stage": 2, "dollars": 1.1,
                          "turns": 3000})
        self.assertEqual({k: row[k] for k in ("rating", "deviation", "interval", "provisional")}, rated.rating(results))
        self.assertEqual((row["rating"], row["interval"]), (671, [395, 940]))

        # Run again, it has nothing left to play, and plays nothing.
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "20")
        self.assertEqual(lines[1:3], [f"{player} has no more games to play: it took 0 of 4 points in stage 2, under the "
                                      "half that goes on to stage 3.", "This run cost $0.00."])
        self.assertEqual((len(self.records()), len(self.runner.played)), (10, 10))
        # On a second map it plays its first stage's bots again, and its points there are those on both maps.
        self.runner.most, self.runner.takes = 0, 0.05
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "20", "--maps", "2", "--at-once", "4")
        self.assertEqual((lines[1], lines[8]), (
            "Stage 1 of 4: 6 games, 4 at a time.",
            f"{player} has no more games to play: it took 3 of 12 points in stage 1, under the half that goes on to "
            "stage 2."))
        self.assertEqual(sorted(self.runner.played[10:]), [(bot, side, 1002) for bot in sorted(STAGES[0]) for side in (1, 2)])
        self.assertEqual(self.runner.most, 4)
        row, = self.table()["rows"]
        self.assertEqual((row["wins"], row["losses"]), (3, 13))
        # Another effort is another player, with its own games.
        self.runner.results = {}
        lines = self.rate("--model", "gpt-6-luna", "--effort", "high", "--max-cost", "20")
        self.assertEqual(lines[0], "gpt-6-luna-high-hand: gpt-6-luna at high effort, by hand, in islets-9-hand. A turn: "
                                   "8 replies, 32,000 tokens, 600 seconds.")
        self.assertEqual(lines[8], "gpt-6-luna-high-hand has no more games to play: it took 0 of 6 points in stage 1, "
                                   "under the half that goes on to stage 2.")
        self.assertEqual([(r["player"], r["rating"]) for r in self.table()["rows"]],
                         [(player, rated.rating(results + [(ELO[bot], 0) for bot in STAGES[0] for _ in (1, 2)])["rating"]),
                          ("gpt-6-luna-high-hand", 139)])

    def wins(self, *lost):
        """Has the player win every game of the stages but these."""
        self.runner.results = {(bot, side, 1001): int((bot, side) not in lost)
                               for stage in STAGES for bot in stage for side in (1, 2)}

    def test_the_last_stage_is_against_an_entry_and_a_guest(self):
        player, there = "gpt-6-luna-medium-hand", []
        self.wins()

        def runner(game, stop):
            # A game's opponent has its container for as long as the game is played.
            if game.record["opponent"] in (TOP, GUEST):
                there.append((game.other.container, game.other.container in self.others.gone))
            return self.runner(game, stop)

        with mock.patch.object(rated, "run", runner):
            lines = self.rate("--model", "gpt-6-luna", "--max-cost", "90")
        at = lines.index("Stage 4 of 4: 4 games, 4 at a time.")
        self.assertEqual((sorted(lines[at + 1:at + 5]), lines[at + 5]), (
            [f"  [..] {bot}, moving {order}, map 1001: won by cities in round 300; $1.10"
             for bot in (GUEST, TOP) for order in ("first", "second")],
            f"{player} has no more games to play: it has played every stage."))
        # Each of the four had a container of its own, which is gone.
        boxes = ["bot-1", "bot-2", "bot-3", "bot-4"]
        self.assertEqual(sorted(there), [(box, False) for box in boxes])
        self.assertEqual((sorted(self.others.made), sorted(self.others.gone)), (boxes,) * 2)
        last = [record for record in self.records() if "entrant" in record]
        self.assertEqual(sorted((record["opponent"], record["side"]) for record in last),
                         [(GUEST, 1), (GUEST, 2), (TOP, 1), (TOP, 2)])
        self.assertEqual(sorted(record["opponent_command"] for record in last),
                         [f"docker exec -i {box} sh bot.sh" for box in boxes])
        for record in last:
            bot = record["opponent"]
            command = self.runner.commands[bot, record["side"], 1001]
            self.assertEqual(command[command.index(f"--p{3 - record['side']}") + 1], record["opponent_command"])
            self.assertEqual((record["rated"], record["entrant"]["kind"], record["entrant"]["sha256"]),
                             ({"player": player, "season": "islets-9-hand", "stage": 4,
                               "opponent_sha256": "as-rated-" + bot}, "guest" if bot == GUEST else "entry",
                              "as-rated-" + bot))
        row, = self.table()["rows"]
        self.assertEqual({k: row[k] for k in ("wins", "losses", "stage", "rating", "interval", "provisional")},
                         {"wins": 18, "losses": 0, "stage": 4, "rating": 2091, "interval": [1860, 2360],
                          "provisional": True})

    def test_a_last_stage_that_cant_be_played_leaves_the_games_before_it(self):
        # One of its four games has a bot that doesn't build. The others are played to their ends.
        self.others.fresh(fails=(1,))
        self.wins()
        with self.assertRaisesRegex(BenchmarkError, "^docker exec failed: error: it doesn't compile$"):
            self.rate("--model", "gpt-6-luna", "--max-cost", "90")
        self.assertEqual((sorted(self.others.made), sorted(self.others.gone)), (["bot-2", "bot-3", "bot-4"],) * 2)
        self.assertEqual((len(self.records()), self.table()["rows"][0]["wins"]), (17, 17))
        # The next run plays that game alone.
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "90")
        self.assertEqual(lines[1], "Stage 4 of 4: 1 game, 1 at a time.")
        self.assertEqual(self.table()["rows"][0]["wins"], 18)

    def test_the_last_stage_is_played_only_where_the_arena_is(self):
        # Another machine hasn't the guest's rating either, which doesn't keep it from the stages before.
        site_files(self.root, sha256=None, without=(GUEST,))
        self.wins()
        with mock.patch.object(rated, "Entrant", play.Entrant), mock.patch.object(uploads, "SEASONS", self.tmp / "none"), \
                mock.patch.object(uploads, "current_season", return_value="islets-9"), \
                self.assertRaisesRegex(BenchmarkError, f"^there's no bot named '{GUEST}' to play. .* This machine hasn't "
                                                       "the arena's records of islets-9, which say what other bots it has.$"):
            self.rate("--model", "gpt-6-luna", "--max-cost", "90")
        # Every game before it was played, and counts.
        self.assertEqual((len(self.records()), self.table()["rows"][0]["wins"]), (14, 14))

    def test_a_game_that_doesnt_count_is_played_again(self):
        self.runner.results = {("supply", 1, 1001): ["void", 1]}
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "20")
        self.assertIn("  [..] supply, moving first, map 1001: doesn't count: the player gave the game up: the model's "
                      "API has been failing (a test); $1.10", lines[2:8])
        self.assertEqual(lines[8:12], [
            "Stage 1 of 4: 1 game, 1 at a time.",
            "  [..] supply, moving first, map 1001: won by cities in round 300; $1.10",
            "gpt-6-luna-medium-hand has no more games to play: it took 1 of 6 points in stage 1, under the half that "
            "goes on to stage 2.",
            "This run cost $7.70."])
        self.assertEqual((len(self.records()), self.table()["rows"][0]["wins"]), (7, 1))

        # A game that keeps not counting ends the run, which leaves the table with the games that do.
        self.runner.results, before = {("forager", 2, 1001): "void"}, len(self.runner.played)
        with self.assertRaisesRegex(BenchmarkError, "1 of gpt-6-luna-high-hand's games didn't count 2 times running, "
                                                    "the first against forager, moving second, map 1001: see why in "
                                                    "plays/, and run this again to go on"):
            self.rate("--model", "gpt-6-luna", "--effort", "high", "--max-cost", "20")
        self.assertEqual((self.runner.played[before:].count(("forager", 2, 1001)), len(self.runner.played) - before),
                         (2, 7))
        self.assertEqual([(r["player"], r["losses"]) for r in self.table()["rows"]],
                         [("gpt-6-luna-medium-hand", 5), ("gpt-6-luna-high-hand", 5)])
        # The next run tries it again, and goes on once it counts.
        self.runner.results = {("forager", 2, 1001): 1}
        lines = self.rate("--model", "gpt-6-luna", "--effort", "high", "--max-cost", "20")
        self.assertEqual(lines[1:3], ["Stage 1 of 4: 1 game, 1 at a time.",
                                      "  [..] forager, moving second, map 1001: won by cities in round 300; $1.10"])

    def test_a_run_ends_at_what_it_may_cost(self):
        # Between stages: the games played count, and the next stage waits for another run.
        self.runner.results = {("supply", 1, 1001): 1, ("supply", 2, 1001): 1, ("forager", 1, 1001): 1}
        with self.assertRaisesRegex(BenchmarkError, r"the run reached the \$5 it was allowed to cost, after \$6\.60, "
                                                    "with 4 games of stage 2 still to play: run this again to play them"):
            self.rate("--model", "gpt-6-luna", "--max-cost", "5")
        self.assertEqual((len(self.records()), self.table()["rows"][0]["wins"]), (6, 3))
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "5")
        self.assertEqual((lines[1], lines[7]), ("Stage 2 of 4: 4 games, 4 at a time.", "This run cost $4.40."))

        # In the middle of a stage: the games still going are stopped, and don't count.
        self.runner.results = {("naval", 1, 1001): "slow", ("naval", 2, 1001): "slow"}
        with self.assertRaisesRegex(BenchmarkError, r"the run reached the \$5 it was allowed to cost, after \$5\.50\. "
                                                    "The games that were going don't count: run this again with a "
                                                    "higher --max-cost to play them"):
            self.rate("--model", "gpt-6-luna", "--effort", "low", "--max-cost", "5")
        mine = [r for r in self.records() if r["rated"]["player"] == "gpt-6-luna-low-hand"]
        self.assertEqual(sorted((r["opponent"], r["void"]) for r in mine),
                         [("forager", None)] * 2 + [("naval", "the run reached the $5 it was allowed to cost")] * 2
                         + [("supply", None)] * 2)
        self.assertEqual([(r["player"], r["losses"]) for r in self.table()["rows"]][1], ("gpt-6-luna-low-hand", 4))

    def test_a_run_plays_no_more_games_than_it_may(self):
        player, luna = "gpt-6-luna-medium-hand", ("--model", "gpt-6-luna", "--max-cost", "20", "--max-games")
        self.runner.results = {("supply", 1, 1001): 1, ("supply", 2, 1001): 1, ("forager", 1, 1001): ["void", 1]}
        # The weakest bot's first, from both sides. A game that doesn't count is one of them, so it waits for the next
        # run to be played again.
        lines = self.rate(*luna, "3")
        self.assertEqual(lines[1], "Stage 1 of 4: 3 of the 6 games still to play, 3 at a time.")
        self.assertEqual(sorted(self.runner.played), [("forager", 1, 1001), ("supply", 1, 1001), ("supply", 2, 1001)])
        self.assertEqual(lines[5:7], [
            "The run ends with 4 games of stage 1 still to play: it has played the 3 games that --max-games allows. Run "
            "this again to go on.", "This run cost $3.30."])
        self.assertEqual([(r["player"], r["wins"], r["losses"]) for r in self.table()["rows"]], [(player, 2, 0)])

        # The next run goes on from there. The games of both stages are counted.
        lines = self.rate(*luna, "5")
        self.assertEqual((lines[1], lines[6:9]), ("Stage 1 of 4: 4 games, 4 at a time.", [
            "Stage 2 of 4: 1 of the 4 games still to play, 1 at a time.",
            "  [..] brigantine, moving first, map 1001: lost by cities in round 300; $1.10",
            "The run ends with 3 games of stage 2 still to play: it has played the 5 games that --max-games allows. Run "
            "this again to go on."]))

        # One that has played as many as it may, and the last that there were, says that no more are left.
        lines = self.rate(*luna, "3")
        self.assertEqual((lines[1], lines[5]), (
            "Stage 2 of 4: 3 games, 3 at a time.",
            f"{player} has no more games to play: it took 0 of 4 points in stage 2, under the half that goes on to "
            "stage 3."))
        self.assertEqual((len(self.records()), len(self.runner.played)), (11, 11))

        # Every game is counted, where one is played again in the same run and where they are one at a time.
        self.runner.results = {("supply", 1, 1001): ["void", "void", "void", 1]}
        self.runner.played.clear()
        lines = self.rate(*luna, "7", "--effort", "high")
        self.assertEqual((lines[8], len(self.runner.played)), ("Stage 1 of 4: 1 game, 1 at a time.", 7))
        lines = self.rate(*luna, "1", "--effort", "low", "--at-once", "1")
        self.assertEqual((lines[1], lines[3], len(self.runner.played)), (
            "Stage 1 of 4: 1 of the 6 games still to play, 1 at a time.",
            "The run ends with 6 games of stage 1 still to play: it has played the 1 game that --max-games allows. Run "
            "this again to go on.", 8))

    def test_the_stand_in_that_plays_by_rule_isnt_in_the_table(self):
        self.runner.results = {("supply", 1, 1001): 1, ("supply", 2, 1001): 0.5}
        lines = self.rate("--model", "scripted")
        self.assertEqual(lines[0], "scripted-hand: scripted, by hand, in islets-9-hand. A turn: 8 replies, 32,000 tokens, "
                                   "600 seconds.")
        self.assertIn("  [..] supply, moving second, map 1001: a draw in round 300", lines[2:8])
        self.assertEqual(lines[8:], [
            "scripted-hand has no more games to play: it took 1.5 of 6 points in stage 1, under the half that goes on "
            "to stage 2.",
            "No rated game counts yet in islets-9-hand.",
            "scripted-hand plays by rule, so it isn't in the table. It would stand at 428, 135..715, with 1 won of 6."])
        self.assertEqual(self.table()["rows"], [])
        self.assertEqual([r["provider"] for r in self.records()], ["scripted"] * 6)

    def test_what_it_refuses(self):
        for given, said in (
                ((), "play --rated needs --model"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--against", "naval"),
                 "every player's rated games are played the same way, so --rated doesn't take --against"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--seed", "2", "--side", "2", "--rounds", "40",
                  "--turn-replies", "9", "--turn-tokens", "64000", "--turn-seconds", "60", "--notes", "100"),
                 "--rated doesn't take --seed, --side, --rounds, --turn-replies, --turn-tokens, --turn-seconds, --notes"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--at-once", "0"), "--at-once: give at least 1"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--max-games", "0"), "--max-games: give at least 1"),
                (("--model", "gpt-6-luna"), "play --rated needs --max-cost: the most the whole run may cost, in dollars"),
                (("--model", "gpt-unlisted", "--max-cost", "9"),
                 "rated games need prices, and there are none on file for gpt-unlisted: give --prices"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--maps", "0"), "--maps: the islets tournament has 20 maps"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--standings"),
                 "--rated plays games: give --standings or --publish on their own, afterward"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--publish"),
                 "--rated plays games: give --standings or --publish on their own, afterward")):
            with self.assertRaisesRegex(BenchmarkError, said):
                self.rate(*given)
        # Only a run of rated games has a number of games.
        for given in (("--model", "gpt-6-luna", "--against", "naval"), ("--standings",), ("--publish",)):
            with self.assertRaisesRegex(BenchmarkError, "--max-games is for --rated: the most games that one run plays"):
                play.play(arguments(*given, "--max-games", "2"))
        # A model that isn't on the list of prices is rated with the prices it is given.
        self.assertEqual(self.rate("--model", "gpt-unlisted", "--prices", "1,2", "--max-cost", "90")[9], "This run cost $30.00.")
        # Every bot a player meets has to have a rating that its games are rated by.
        for without, said in ((("trident", "armada"), "armada, trident"), ((GUEST,), GUEST)):
            site_files(self.root, without=without)
            with self.assertRaisesRegex(BenchmarkError, f"^islets-9 has no rating for {said}. A player's rated games are "
                                                        "rated by the bots' ratings in web/islets-standings.js, and a "
                                                        "guest's in arena/islets-9/guests/ratings.json$"):
                self.rate("--model", "gpt-6-luna", "--max-cost", "9")
        self.assertEqual((len(self.records()), len(self.runner.played)), (6, 6))

    def test_a_bot_that_has_changed_isnt_played(self):
        self.here["naval"] = "another"
        with self.assertRaisesRegex(BenchmarkError, "^naval isn't the bot that islets-9 rated: bots/naval_bot.py, or a "
                                                    "file it runs with, isn't as it is in commit 0123456789ab"):
            self.rate("--model", "gpt-6-luna", "--max-cost", "20")
        # No game of the stage was begun, against that bot or another.
        self.assertEqual((self.records(), self.runner.played), ([], []))
        # A bot that changes while a stage is played: the games not yet begun against it aren't begun.
        self.here["naval"] = None
        begun = self.runner.begun = []

        def changes(game, stop, run=self.runner):
            begun.append(game.record["opponent"])
            if len(begun) == 2:
                self.here["naval"] = "another"
            return run(game, stop)

        with mock.patch.object(rated, "run", changes), self.assertRaisesRegex(BenchmarkError, "^naval isn't the bot"):
            self.rate("--model", "gpt-6-luna", "--max-cost", "20", "--at-once", "1")
        records = self.records()
        self.assertEqual(sorted(r["opponent"] for r in records), sorted(begun))
        self.assertLess(begun.count("naval"), 2)
        self.assertEqual({r["rated"]["opponent_sha256"] for r in records}, {"as-rated-" + r["opponent"] for r in records})
        # With the bot as it was, the run goes on with the games that weren't played.
        self.here["naval"] = None
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "20")
        self.assertEqual(lines[1], f"Stage 1 of 4: {6 - len(records)} games, {6 - len(records)} at a time.")
        self.assertEqual(len(self.records()), 6)
        # Where it has changed, a run that isn't to get as far as that bot is played.
        self.here["naval"] = "another"
        self.runner.played.clear()
        self.rate("--model", "gpt-6-luna", "--effort", "low", "--max-cost", "20", "--max-games", "2")
        self.assertEqual(sorted(self.runner.played), [("supply", 1, 1001), ("supply", 2, 1001)])

    def test_without_the_arenas_record_the_bots_cant_be_checked(self):
        site_files(self.root, sha256=None)
        self.here["naval"] = "another"
        lines = self.rate("--model", "gpt-6-luna", "--max-cost", "20")
        self.assertEqual(lines[1:3], ["This machine hasn't the arena's record of islets-9, so the bots can't be checked "
                                      "against the ones it rated, and the last stage, against bots that aren't in the "
                                      "repository, can't be played here.", "Stage 1 of 4: 6 games, 6 at a time."])
        self.assertEqual({r["rated"]["opponent_sha256"] for r in self.records()}, {None})

    def test_two_runs_dont_play_one_players_games(self):
        held = rated.hold("gpt-6-luna-medium-hand")
        try:
            with self.assertRaisesRegex(BenchmarkError, "another run is playing gpt-6-luna-medium-hand's rated games"):
                self.rate("--model", "gpt-6-luna", "--max-cost", "9")
            self.assertEqual(self.runner.played, [])
            # Another player's games aren't held up.
            self.assertEqual(self.rate("--model", "gpt-6-luna", "--effort", "low", "--max-cost", "9")[1],
                             "Stage 1 of 4: 6 games, 6 at a time.")
        finally:
            held.close()
        self.assertEqual(self.rate("--model", "gpt-6-luna", "--max-cost", "9")[1], "Stage 1 of 4: 6 games, 6 at a time.")
        self.assertEqual(sorted(p.name for p in play.PLAYS.iterdir() if not p.name[0].isdigit()), [".locks"])

    def test_it_is_one_of_the_benchmarks_commands(self):
        out, self.runner.takes = io.StringIO(), 0.05
        with mock.patch.object(sys, "argv", ["benchmark.py", "play", "--rated", "--model", "scripted", "--at-once", "2"]), \
                contextlib.redirect_stdout(out):
            cli.main()
        self.assertEqual((out.getvalue().splitlines()[1], self.runner.most), ("Stage 1 of 4: 6 games, 2 at a time.", 2))


class OnAnAccount(Rating, unittest.TestCase):
    """The command, for a model on an account: each game has a room, which
    here is a stand-in for its container, and is told how much of the
    account's plan is used."""

    def setUp(self):
        super().setUp()
        self.runner.used, self.rooms = 23, Room.fresh()
        entered(self, mock.patch("bench.codex.Room", self.rooms))
        entered(self, mock.patch("bench.claude.Room", ClaudeRoom))

    def test_a_models_rated_games(self):
        player = "gpt-6-luna-high-codex-hand"
        self.runner.results = {("supply", 1, 1001): 1, ("supply", 2, 1001): 1, ("forager", 1, 1001): 1}
        lines = self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "60")
        self.assertEqual(lines[:5], [
            f"{player}: gpt-6-luna at high effort, by hand through Codex on the account, in islets-9-hand. A turn: "
            "8 replies, 32,000 tokens, 600 seconds.",
            "Setting up Codex in a container of its own, with the account's sign-in.",
            "Codex 0.177.4 plays gpt-6-luna on the sign-in in /home/someone/.codex/auth.json, not on an API key. Tried "
            "on a stand-in for the model, it offers the game's tools and none to run code with.",
            "The plan's weekly limit is at 20% used. At 60%, no new game begins, and the games in progress play to "
            "their ends.",
            "Stage 1 of 4: 6 games, 6 at a time."])
        # Nothing is paid by the token, so a game has no price.
        self.assertEqual(sorted(lines[5:11]), [
            "  [..] forager, moving first, map 1001: won by cities in round 300",
            "  [..] forager, moving second, map 1001: lost by cities in round 300",
            "  [..] naval, moving first, map 1001: lost by cities in round 300",
            "  [..] naval, moving second, map 1001: lost by cities in round 300",
            "  [..] supply, moving first, map 1001: won by cities in round 300",
            "  [..] supply, moving second, map 1001: won by cities in round 300"])
        self.assertEqual(lines[11], "Stage 2 of 4: 4 games, 4 at a time.")
        self.assertEqual(lines[16:19], [
            f"{player} has no more games to play: it took 0 of 4 points in stage 2, under the half that goes on to "
            "stage 3.",
            "Over this run, the plan's weekly limit went from 20% used to 23%.",
            "Played by hand against the bots of islets-9; a rating with a ? is provisional:"])
        self.assertEqual(lines[20].split()[:7] + lines[20].split()[-1:], ["1", player, "671?", "395..940", "3", "0", "7", "-"])
        # A room was tried before any game, and closed; then each game had its own, closed when the game was over.
        self.assertEqual((sorted(self.rooms.opened), sorted(self.rooms.closed), self.rooms.closed[0]),
                         (sorted(f"room-{n}" for n in range(1, 12)),) * 2 + ("room-1",))
        self.assertEqual({room for room in self.rooms.opened}, set(self.rooms.closed))
        records = self.records()
        self.assertEqual(len(records), 10)
        containers = set()
        for record in records:
            self.assertRegex(record["id"], rf"^\d{{8}}-\d{{6}}-{player}-vs-{record['opponent']}-p{record['side']}-s1001$")
            self.assertEqual((record["model"], record["effort"], record["provider"], record["rated"]["player"],
                              record["codex"], record["through"], record.get("cost"), record["void"]),
                             ("gpt-6-luna", "high", "codex", player,
                              {"version": "0.177.4", "image": "sha256:an-image", "offered": ["end_turn", "move"]},
                              through(23), None, None))
            command = self.runner.commands[(record["opponent"], record["side"], 1001)]
            self.assertIn(player, [command[command.index(option) + 1] for option in ("--name1", "--name2")])
            settings = json.loads((play.PLAYS / record["id"] / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual((settings["provider"], settings["limits"], settings["max_cost"]), ("codex", LIMITS, None))
            containers.add(settings["container"])
        self.assertEqual(containers, {f"room-{n}" for n in range(2, 12)})
        row, = self.table()["rows"]
        self.assertEqual({k: row.get(k) for k in ("player", "model", "effort", "provider", "codex", "wins", "losses",
                                                   "stage", "dollars", "rating")},
                         {"player": player, "model": "gpt-6-luna", "effort": "high", "provider": "codex",
                          "codex": ["0.177.4"], "wins": 3, "losses": 7, "stage": 2, "dollars": None, "rating": 671})

        # Run again, it has nothing left to play: no game, no room, and nothing heard of the plan.
        lines = self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "60")
        self.assertEqual(lines[1:3], [f"{player} has no more games to play: it took 0 of 4 points in stage 2, under the "
                                      "half that goes on to stage 3.",
                                      "Played by hand against the bots of islets-9; a rating with a ? is provisional:"])
        self.assertEqual((len(self.records()), len(self.runner.played), len(self.rooms.opened)), (10, 10, 11))
        # The same model at the same effort behind the API is another player, with its own games and no room.
        lines = self.rate("--model", "gpt-6-luna", "--effort", "high", "--max-cost", "20")
        self.assertEqual((lines[0], lines[1]), (
            "gpt-6-luna-high-hand: gpt-6-luna at high effort, by hand, in islets-9-hand. A turn: 8 replies, 32,000 "
            "tokens, 600 seconds.", "Stage 1 of 4: 6 games, 6 at a time."))
        self.assertEqual((len(self.records()), len(self.rooms.opened)), (20, 11))
        self.assertEqual([(r["player"], r["provider"], r["rating"], r["dollars"]) for r in self.table()["rows"]],
                         [(player, "codex", 671, None), ("gpt-6-luna-high-hand", "openai", 671, 1.1)])

    def test_a_game_of_the_last_stage_has_two_containers(self):
        self.runner.results = {(bot, side, 1001): 1 for stage in STAGES for bot in stage for side in (1, 2)}
        given = ("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "60")
        # The plan is looked at before the opponent is built: here something else has used it by then.
        self.rooms.fresh(used=dict.fromkeys(range(16, 20), 70))
        lines = self.rate(*given)
        self.assertIn("The run ends with 4 games of stage 4 still to play: the plan's weekly limit is at 70% used, and "
                      "--max-plan is 60. Run this again with a higher --max-plan, or once the limit has reset, to go on.",
                      lines)
        self.assertEqual((len(self.records()), self.others.made), (14, []))
        self.rooms.fresh()
        lines = self.rate(*given)
        self.assertEqual(lines[4], "Stage 4 of 4: 4 games, 4 at a time.")
        # One room is for the look at the program before any game.
        self.assertEqual((sorted(self.rooms.opened), sorted(self.rooms.closed)),
                         (["room-1", "room-2", "room-3", "room-4", "room-5"],) * 2)
        self.assertEqual((sorted(self.others.made), sorted(self.others.gone)), (["bot-1", "bot-2", "bot-3", "bot-4"],) * 2)
        self.assertEqual((len(self.records()), self.table()["rows"][0]["wins"]), (18, 18))

    def test_a_claude_models_rated_games(self):
        player = "claude-opus-5-5-high-cc-hand"
        given = ("--model", "claude-opus-5-5", "--effort", "high", "--account", "--max-plan", "60")
        lines = self.rate(*given, "--max-games", "2")
        self.assertEqual(lines[:5], [
            f"{player}: claude-opus-5-5 at high effort, by hand through Claude Code on the account, in islets-9-hand. "
            "A turn: 8 replies, 32,000 tokens, 600 seconds.",
            "Setting up Claude Code in a container of its own, with the account's sign-in.",
            "Claude Code 2.1.325 plays claude-opus-5-5 on the sign-in in CLAUDE_CODE_OAUTH_TOKEN, not on an API key. "
            "Tried on a stand-in for the model, it offers the game's tools and none to run code with.",
            "The plan's weekly limit is at 20% used. At 60%, no new game begins, and the games in progress play to "
            "their ends.",
            "Stage 1 of 4: 2 of the 6 games still to play, 2 at a time."])
        self.assertEqual([(r["provider"], r["claude-code"]["version"], "codex" in r, r["rated"]["player"])
                          for r in self.records()], [("claude-code", "2.1.325", False, player)] * 2)
        row, = self.table()["rows"]
        self.assertEqual((row["player"], row["provider"], row["claude-code"], "codex" in row, row["dollars"]),
                         (player, "claude-code", ["2.1.325"], False, None))
        # On a plan with nothing left, the room says so, and the run ends before any game.
        with mock.patch.object(ClaudeRoom, "spent", "rate_limit: You've hit your weekly limit"):
            self.rooms.fresh(used={1: 100})
            lines = self.rate(*given)
            self.assertEqual(lines[3:5], [
                "The plan's weekly limit is at 100% used.",
                "The run ends with 4 games of stage 1 still to play: the plan's weekly limit is at 100% used, and "
                "--max-plan is 60. Run this again with a higher --max-plan, or once the limit has reset, to go on."])
            # It may not say which of the plan's limits that is, or how much of it is used.
            for used in (None, 45):
                self.rooms.fresh(used={1: used})
                with self.assertRaisesRegex(BenchmarkError, "^the plan has nothing left for a game: rate_limit: You've"):
                    self.rate(*given)
        self.rooms.fresh(used={1: None})
        with self.assertRaisesRegex(BenchmarkError, "^Claude Code didn't say how much of the plan is used, which is "
                                                    "what --max-plan goes by: run this again to go on$"):
            self.rate(*given)
        self.assertEqual((len(self.records()), sorted(self.rooms.opened)), (2, sorted(self.rooms.closed)))

    ONE = ("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "40")
    SAID = "the plan's weekly limit is at 45% used, and --max-plan is 40"

    def test_once_the_plan_is_used_that_far_no_new_game_begins_and_the_rest_are_played_out(self):
        # Two at a time. The first two rooms are opened at 20%, and one of their games ends. The room for the next
        # is opened at 45%, over the 40% that was given: its game isn't begun, and the other one is played out.
        self.runner.used, inner, order = 47, self.runner, itertools.count(1)
        self.rooms.fresh(used={number: 45 for number in range(4, 20)})

        def run(game, stop):
            if next(order) == 2:
                inner.results[(game.record["opponent"], game.record["side"], 1001)] = "slow"
            return inner(game, stop)

        with mock.patch.object(rated, "run", run):
            lines = self.rate(*self.ONE, "--at-once", "2", out=Heard("no new game begins: ", inner.release.set))
        self.assertEqual(lines[3:5], ["The plan's weekly limit is at 20% used. At 40%, no new game begins, and the games "
                                      "in progress play to their ends.", "Stage 1 of 4: 6 games, 2 at a time."])
        self.assertEqual(lines[6], "  [..] no new game begins: " + self.SAID)
        self.assertEqual(lines[8:10], [
            f"The run ends with 4 games of stage 1 still to play: {self.SAID}. Run this again with a higher --max-plan, "
            "or once the limit has reset, to go on.",
            "Over this run, the plan's weekly limit went from 20% used to 47%."])
        # Both games count and are in the table, which is shown as after any run.
        self.assertEqual([(r["void"], r["result"]["round"]) for r in self.records()], [(None, 300)] * 2)
        self.assertEqual([(r["player"], r["losses"]) for r in self.table()["rows"]], [("gpt-6-luna-high-codex-hand", 2)])
        self.assertEqual(lines[10], "Played by hand against the bots of islets-9; a rating with a ? is provisional:")
        # One room found the plan used that far. None was opened for the three games after it.
        self.assertEqual((len(self.rooms.opened), sorted(self.rooms.opened)), (4, sorted(self.rooms.closed)))

        # Given more of the plan, the run goes on with the games that are missing.
        self.rooms.fresh(used={number: 45 for number in range(1, 20)})
        lines = self.rate(*self.ONE[:-1], "48")
        self.assertEqual(lines[4], "Stage 1 of 4: 4 games, 4 at a time.")
        self.assertEqual((len(self.records()), {r["void"] for r in self.records()}), (6, {None}))

    def test_a_run_that_begins_with_the_plan_used_that_far_plays_nothing(self):
        for used, plan in ((45, "40"), (40, "40"), (100, "100")):
            self.rooms.fresh(used={1: used})
            lines = self.rate(*self.ONE[:-1], plan)
            self.assertEqual(lines[3:6], [
                f"The plan's weekly limit is at {used}% used.",
                f"The run ends with 6 games of stage 1 still to play: the plan's weekly limit is at {used}% used, and "
                f"--max-plan is {plan}. Run this again with a higher --max-plan, or once the limit has reset, to go on.",
                "No rated game counts yet in islets-9-hand."])
            self.assertEqual((self.records(), self.runner.played, self.rooms.opened, self.rooms.closed),
                             ([], [], ["room-1"], ["room-1"]))

    def test_a_plan_that_is_used_that_far_as_the_games_begin(self):
        # By something else on the account: it was at 20% before the run's first stage, and each game's room has 45%.
        self.rooms.fresh(used={number: 45 for number in range(2, 20)})
        lines = self.rate(*self.ONE)
        self.assertEqual(lines[4:8], [
            "Stage 1 of 4: 6 games, 6 at a time.", "  [..] no new game begins: " + self.SAID,
            f"The run ends with 6 games of stage 1 still to play: {self.SAID}. Run this again with a higher --max-plan, "
            "or once the limit has reset, to go on.",
            "Over this run, the plan's weekly limit went from 20% used to 45%."])
        self.assertEqual((self.records(), self.runner.played), ([], []))
        self.assertEqual(sorted(self.rooms.opened), sorted(self.rooms.closed))

    def test_games_are_stopped_there_if_asked_though_a_new_one_found_it_first(self):
        # Two at a time. One game ends, the next finds the plan at 45% and isn't begun, and only then is the game
        # that is going told of as much: it is stopped, and the run says that it doesn't count.
        inner, order, slow = self.runner, itertools.count(1), []
        self.rooms.fresh(used={number: 45 for number in range(4, 20)})

        def run(game, stop):
            if next(order) == 1:
                while not (slow and play.read_json(slow[0])):
                    time.sleep(0.01)        # it ends once the other one is under way
            else:
                inner.results[(game.record["opponent"], game.record["side"], 1001)] = "slow"
                slow.append(game.directory / "summary.json")
            return inner(game, stop)

        def told():
            slow[0].write_text(json.dumps({**play.read_json(slow[0]), "through": through(47)}), encoding="utf-8")

        self.runner.used = None
        said = "the plan's weekly limit is at 47% used, and --max-plan is 40"
        with mock.patch.object(rated, "run", run), \
                self.assertRaisesRegex(BenchmarkError, f"^{re.escape(said)}\\. The games that were going don't count"):
            self.rate(*self.ONE, "--at-once", "2", "--at-max-plan", "stop", out=Heard("no new game begins: ", told))
        self.assertEqual(sorted((r["void"] for r in self.records()), key=str), [None, said])

    def test_between_stages_the_last_games_word_is_enough(self):
        self.runner.used = 45
        self.runner.results = {("supply", 1, 1001): 1, ("supply", 2, 1001): 1, ("forager", 1, 1001): 1}
        for effort, extra in (("high", ()), ("medium", ("--at-max-plan", "finish")), ("low", ("--at-max-plan", "stop"))):
            self.rooms.fresh()
            lines = self.rate("--model", "gpt-6-luna", "--effort", effort, *self.ONE[4:], *extra)
            self.assertEqual(lines[11:13], [
                f"The run ends with 4 games of stage 2 still to play: {self.SAID}. Run this again with a higher "
                "--max-plan, or once the limit has reset, to go on.",
                "Over this run, the plan's weekly limit went from 20% used to 45%."])
            mine = [r for r in self.records() if r["effort"] == effort]
            self.assertEqual((len(mine), {r["void"] for r in mine}, len(self.rooms.opened)), (6, {None}, 7))

    def test_a_run_of_so_many_games_at_most(self):
        lines = self.rate(*self.ONE, "--max-games", "2")
        self.assertEqual((lines[4], lines[7:9]), ("Stage 1 of 4: 2 of the 6 games still to play, 2 at a time.", [
            "The run ends with 4 games of stage 1 still to play: it has played the 2 games that --max-games allows. Run "
            "this again to go on.", "Over this run, the plan's weekly limit went from 20% used to 23%."]))
        self.assertEqual((sorted(self.runner.played), len(self.rooms.opened)),
                         ([("supply", 1, 1001), ("supply", 2, 1001)], 3))
        # The plan ends a run that has games left to play by its number: the second of these two isn't begun.
        self.rooms.fresh(used={3: 45})
        lines = self.rate(*self.ONE, "--max-games", "2", "--at-once", "1")
        self.assertEqual((lines[4], lines[6:8]), ("Stage 1 of 4: 2 of the 4 games still to play, 1 at a time.", [
            "  [..] no new game begins: " + self.SAID,
            f"The run ends with 3 games of stage 1 still to play: {self.SAID}. Run this again with a higher --max-plan, "
            "or once the limit has reset, to go on."]))
        self.assertEqual((len(self.records()), sorted(self.rooms.opened)), (3, sorted(self.rooms.closed)))

    def test_codex_has_to_say_how_much_of_the_plan_is_used(self):
        said = "^Codex didn't say how much of the plan is used, which is what --max-plan goes by: run this again to go on$"
        # Before any game, none begins.
        self.rooms.fresh(used={1: None})
        with self.assertRaisesRegex(BenchmarkError, said):
            self.rate(*self.ONE)
        self.assertEqual((self.records(), self.rooms.opened, self.rooms.closed), ([], ["room-1"], ["room-1"]))
        # As one game begins: that one doesn't, the others are played, and the run ends with why.
        self.rooms.fresh(used={3: None})
        with self.assertRaisesRegex(BenchmarkError, said):
            self.rate(*self.ONE)
        self.assertEqual(([r["void"] for r in self.records()], len(self.rooms.opened)), ([None] * 5, 7))
        self.assertEqual(sorted(self.rooms.opened), sorted(self.rooms.closed))

    def test_a_run_can_be_told_to_stop_its_games_there(self):
        # In the middle of a stage: the games still going are stopped, and don't count.
        said = self.SAID
        self.runner.used = 45
        self.runner.results = {("naval", 1, 1001): "slow", ("naval", 2, 1001): "slow"}
        with self.assertRaisesRegex(BenchmarkError, f"^{re.escape(said)}\\. The games that were going don't count: run "
                                                    "this again with a higher --max-plan, or once the limit has "
                                                    "reset, to play them$"):
            self.rate(*self.ONE, "--at-max-plan", "stop")
        self.assertEqual(sorted((r["opponent"], r["void"]) for r in self.records()),
                         [("forager", None)] * 2 + [("naval", said)] * 2 + [("supply", None)] * 2)
        self.assertEqual((len(self.rooms.opened), sorted(self.rooms.opened)), (7, sorted(self.rooms.closed)))
        # The table has the games that were played to their ends.
        self.assertEqual([(r["player"], r["losses"]) for r in self.table()["rows"]], [("gpt-6-luna-high-codex-hand", 4)])
        # Run again, it says what it does there, and plays the two that didn't count. The plan isn't used that far now.
        self.runner.used, self.runner.results = 30, {}
        lines = self.rate(*self.ONE, "--at-max-plan", "stop")
        self.assertEqual(lines[3:5], ["The plan's weekly limit is at 20% used. At 40%, no new game begins, and the games "
                                      "in progress are stopped and don't count.", "Stage 1 of 4: 2 games, 2 at a time."])
        self.assertEqual([(r["player"], r["losses"]) for r in self.table()["rows"]], [("gpt-6-luna-high-codex-hand", 6)])

    def test_what_it_refuses(self):
        for given, said in (
                (("--model", "gpt-6-luna", "--account"),
                 "play --rated --account needs --max-plan: how much of the plan may be used, in percent, before the run "
                 "begins no more games"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--max-plan", "40"),
                 "--max-plan is for --rated with --account: how much of the plan may be used, in percent, before a run "
                 "of rated games begins no more"),
                (("--model", "gpt-6-luna", "--max-cost", "9", "--at-max-plan", "finish"),
                 "--at-max-plan says what becomes of the games in progress at --max-plan: give that too"),
                (("--model", "gpt-6-luna", "--account", "--max-plan", "0"), "--max-plan: give a percent from 1 to 100"),
                (("--model", "gpt-6-luna", "--account", "--max-plan", "101"), "--max-plan: give a percent from 1 to 100")):
            with self.assertRaisesRegex(BenchmarkError, said):
                self.rate(*given)
        # One game on the account has no run to bound.
        with self.assertRaisesRegex(BenchmarkError, "--max-plan is for --rated with --account"):
            play.play(arguments("--model", "gpt-6-luna", "--against", "naval", "--account", "--max-plan", "40"))
        self.assertEqual((self.records(), self.rooms.opened, self.runner.played), ([], [], []))

    def test_a_name_is_one_players(self):
        # A game behind the API under the name that the model on the account would have: no name is made that way.
        kept(finished("gpt-6-luna-high-codex-hand", "naval", 1, effort="high"))
        with self.assertRaisesRegex(BenchmarkError, "^gpt-6-luna-high-codex-hand is the name of gpt-6-luna at high "
                                                    "effort in islets-9-hand, and it would be the name of gpt-6-luna "
                                                    "at high effort through Codex on an account too: the two would "
                                                    "be rated as one player$"):
            self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "40")
        self.assertEqual((len(self.records()), self.rooms.opened, self.runner.played), (1, [], []))

    def test_a_room_that_cant_be_made_ends_the_run(self):
        # The room that is tried before any game: no game is begun.
        self.rooms.fresh(fails=(1,))
        with self.assertRaisesRegex(BenchmarkError, "^Docker isn't running"):
            self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "40")
        self.assertEqual((self.records(), self.runner.played, self.rooms.opened), ([], [], []))
        # A game's own: that game isn't begun, the others are played, and the run ends with why.
        self.rooms.fresh(fails=(3,))
        with self.assertRaisesRegex(BenchmarkError, "^Docker isn't running"):
            self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "40")
        self.assertEqual((len(self.records()), len(self.runner.played), len(self.rooms.opened)), (5, 5, 6))
        self.assertEqual(sorted(self.rooms.opened), sorted(self.rooms.closed))
        # Run again, the game that wasn't begun is played.
        self.rooms.fresh()
        self.assertEqual(self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "40")[4],
                         "Stage 1 of 4: 1 game, 1 at a time.")
        self.assertEqual(len(self.records()), 6)

    def test_a_game_that_cant_be_begun_leaves_no_room(self):
        begin = play.begin

        def fails(setup, against, *more, **how):
            if against == "forager":
                raise BenchmarkError("forager's record couldn't be begun")
            return begin(setup, against, *more, **how)

        with mock.patch.object(play, "begin", fails), self.assertRaisesRegex(BenchmarkError, "couldn't be begun"):
            self.rate("--model", "gpt-6-luna", "--effort", "high", "--account", "--max-plan", "40")
        # Its room was made before the game was begun, and is closed like the others.
        self.assertEqual((len(self.records()), len(self.rooms.opened)), (4, 7))
        self.assertEqual(sorted(self.rooms.opened), sorted(self.rooms.closed))


class FakeSite:
    url = "https://example.test"

    def __init__(self, names=()):
        self.names, self.asked, self.sent = list(names), [], []
        self.players = {}

    def call(self, path, data=None):
        if data is None:
            self.asked.append(path)
            if path == "/api/arena/standings?league=minute":
                return {"players": list(self.players.values())}
            return {"names": self.names}
        self.sent.append((path, data))
        self.names += [game["name"] for game in data["games"]]
        for player in data.get("players", []):
            games = self.players.get(player["id"], {}).get("games", 0) + len(data["games"])
            threshold = rated.EVAL_THRESHOLD if player["type"] in ("coding-eval", "reasoning-eval") else rated.PROVISIONAL
            self.players[player["id"]] = dict(player, games=games, provisional=player["deviation"] > threshold)
        return {"stored": len(data["games"])}


class Publishing(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        entered(self, mock.patch.object(play, "PLAYS", self.tmp / "plays"))
        self.root = site_files(self.tmp / "root")

    def test_eval_validates_before_saving_a_token_or_contacting_claude(self):
        saved = self.tmp / "settings" / "runner.json"
        args = arguments("--rated", "--league", "minute", "--account", "--model", "claude-opus-5-6",
                         "--max-plan", "50", "--max-games", "4", "--matchmake", "--publish-each")
        with mock.patch.object(uploads, "SETTINGS", saved), mock.patch.dict(os.environ, BITBATH_SITE=FakeSite.url), \
                mock.patch.object(uploads.getpass, "getpass", side_effect=["bad", "token", "bad"]) as prompt, \
                mock.patch.object(uploads.Site, "call", side_effect=BenchmarkError("denied")) as check, \
                mock.patch.object(play, "ready") as ready, contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop("BITBATH_RUNNER_TOKEN", None)
            with self.assertRaisesRegex(BenchmarkError, "denied"):
                play.play(args)
            ready.assert_not_called()
            self.assertFalse(saved.exists())
            check.assert_called_once_with(minute.RUNNER_GAMES)
            check.side_effect = None
            check.return_value = {"names": []}
            for _ in range(2):
                self.assertEqual(minute.eval_site(args).token, "token")
            self.assertEqual(prompt.call_count, 2)
            os.environ["BITBATH_RUNNER_TOKEN"] = "temporary"
            self.assertEqual(minute.eval_site(args).token, "temporary")
            args.new_token = True
            check.side_effect = BenchmarkError("denied")
            with self.assertRaisesRegex(BenchmarkError, "denied"):
                minute.eval_site(args)
            self.assertEqual(json.loads(saved.read_text()), {"site": FakeSite.url, "token": "token"})

    def test_a_replay_is_published_without_this_machines_paths(self):
        commands = ('"C:\\Users\\someone\\python.exe" "C:\\Users\\someone\\bitbath\\bench\\player.py" '
                    '"C:\\Users\\someone\\bitbath\\plays\\a-game\\settings.json"',
                    '"C:\\Users\\someone\\python.exe" bots/naval_bot.py')
        replay = replay_of(["a-player", "naval"], 2, commands,
                           ('Traceback: File "C:\\Users\\someone\\bitbath\\bench\\player.py"', "a warning"))
        self.assertIn(b"someone", replay)
        public = rated.public(replay, ["a-player", "naval"])
        self.assertNotIn(b"someone", public)
        before, after = replay.split(b"\n"), public.split(b"\n")
        self.assertEqual((len(after), after[1:3], after[-1]), (len(before), before[1:3], b""))
        header, result = json.loads(after[0]), json.loads(after[3])
        self.assertEqual(header["players"], [{"command": "", "name": "a-player"}, {"command": "", "name": "naval"}])
        self.assertEqual({**json.loads(before[0]), "players": header["players"]}, header)
        self.assertEqual((result["stderr"], {**json.loads(before[3]), "stderr": ["", ""]}), (["", ""], result))
        # The lines are written as the runner writes them: compact, with their keys in order.
        self.assertEqual(after[0], json.dumps(header, sort_keys=True, separators=(",", ":")).encode())
        # Its players have the names that the site knows them by, whatever the game was played under.
        self.assertEqual(rated.public(replay_of(["a-model-by-hand", "naval"], 2, commands), ["a-player", "naval"]), public)

    def games(self):
        player = "gpt-6-luna-medium-hand"
        records = [kept(finished(player, "supply", 1, 1)), kept(finished(player, "supply", 0.5, 2)),
                   kept(finished(player, "naval", 0, 2)),
                   kept(finished(player, "naval", 1, 1, void="the player gave the game up: it cost too much")),
                   kept(finished("scripted-hand", "naval", 1, model="scripted", provider="scripted", effort=None))]
        for record in records:
            names = [record["rated"]["player"], record["opponent"]][::1 if record["side"] == 1 else -1]
            (play.PLAYS / record["id"] / "replay.bbr").write_bytes(
                replay_of(names, record["result"]["winner"], (f"C:\\Users\\someone\\{record['id']}", "python")))
        return records

    def test_the_site_is_sent_the_games_it_doesnt_have(self):
        first, second, third, _, _ = self.games()
        site, out = FakeSite([first["id"]]), io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(rated.publish(self.root, "islets", site), 2)
        self.assertEqual(out.getvalue(), "Sent 2 games of islets-9-hand to https://example.test.\n")
        self.assertEqual(site.asked, ["/api/runner/games?season=islets-9-hand"])
        (path, sent), = site.sent
        self.assertEqual((path, sent["season"], len(sent["games"])), ("/api/runner/games", "islets-9-hand", 2))
        replays = [gzip.decompress(base64.b64decode(game.pop("replay"))) for game in sent["games"]]
        self.assertEqual(sent["games"], [
            {"name": second["id"], "p1": "supply", "p2": "gpt-6-luna-medium-hand", "seed": 1001, "winner": 0,
             "round": 300, "reason": "draw"},
            {"name": third["id"], "p1": "naval", "p2": "gpt-6-luna-medium-hand", "seed": 1001, "winner": 1,
             "round": 300, "reason": "cities"}])
        for record, replay in zip((second, third), replays):
            names = [record["opponent"], record["rated"]["player"]]     # both moved second
            self.assertEqual(replay, rated.public((play.PLAYS / record["id"] / "replay.bbr").read_bytes(), names))
            self.assertEqual([p["name"] for p in json.loads(replay.split(b"\n")[0])["players"]], names)
            self.assertNotIn(b"someone", replay)
        # Sent again, nothing goes: the site has them.
        with contextlib.redirect_stdout(out):
            self.assertEqual(rated.publish(self.root, "islets", site), 0)
        self.assertEqual(out.getvalue().splitlines()[1], "https://example.test has every game of islets-9-hand that counts.")
        self.assertEqual(len(site.sent), 1)

    def test_they_go_a_few_at_a_time(self):
        self.games()
        site = FakeSite()
        with mock.patch.object(uploads, "PUBLISH_GAMES", 2), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rated.publish(self.root, "islets", site), 3)
        self.assertEqual([len(data["games"]) for _, data in site.sent], [2, 1])
        site = FakeSite()
        with mock.patch.object(uploads, "PUBLISH_BYTES", 10), contextlib.redirect_stdout(io.StringIO()):
            rated.publish(self.root, "islets", site)
        self.assertEqual([len(data["games"]) for _, data in site.sent], [1, 1, 1])
        # A replay too big for the site is left out, and said.
        site, out = FakeSite(), io.StringIO()
        with mock.patch.object(uploads, "MAX_REPLAY", 10), contextlib.redirect_stdout(out):
            self.assertEqual(rated.publish(self.root, "islets", site), 0)
        self.assertEqual((site.sent, out.getvalue().count("its replay is too big to publish")), ([], 3))

    def test_the_command_sends_them_with_the_runners_token(self):
        self.games()
        saved = self.tmp / "runner.json"
        saved.write_text(json.dumps({"site": "https://example.test", "token": "a-token"}), encoding="utf-8")
        before = saved.read_bytes()
        with mock.patch.object(uploads, "SETTINGS", saved), mock.patch.dict(os.environ):
            for name in ("BITBATH_SITE", "BITBATH_RUNNER_TOKEN"):
                os.environ.pop(name, None)
            found = rated.site()
            self.assertEqual((found.url, found.token), ("https://example.test", "a-token"))
            # It asks for nothing and keeps the file as it is; without a token it says where one comes from.
            self.assertEqual(saved.read_bytes(), before)
            os.environ["BITBATH_SITE"] = "https://another.test"
            with self.assertRaisesRegex(BenchmarkError, "publishing needs the runner's token for https://another.test"):
                rated.site()
            self.assertEqual(saved.read_bytes(), before)
        site = FakeSite()
        with mock.patch.object(rated, "site", return_value=site), mock.patch.object(rated, "ROOT", self.root), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            play.play(arguments("--publish"))
        self.assertEqual((len(site.sent[0][1]["games"]), out.getvalue()),
                         (3, "Sent 3 games of islets-9-hand to https://example.test.\n"))


# An opponent that never moves, and adds to a file for as long as it runs. It
# runs on for a while after the runner is gone, as a player does that is
# waiting for its model's reply.
HEARTBEAT = """\
import sys, threading, time


def beat():
    while True:
        with open(sys.argv[1], "a") as f:
            f.write(".")
        time.sleep(0.05)


threading.Thread(target=beat, daemon=True).start()
for line in sys.stdin:
    pass
time.sleep(3)
"""


@unittest.skipUnless(runner_built(), "the runner isn't built from the source as it stands")
class ThroughTheRunner(unittest.TestCase):
    """Rated games through the runner, with no model: the stand-in that
    plays by rule, in games that the rules end after 8 rounds."""

    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        self.root = site_files(self.tmp / "root")
        short = self.tmp / "short.toml"
        rules = (ROOT / "configs" / "islets.toml").read_text(encoding="utf-8")
        self.assertIn("round_limit = 300", rules)
        short.write_text(rules.replace("round_limit = 300", "round_limit = 8"), encoding="utf-8")
        load = play.tracks.load
        site_files(self.root, sha256=lambda track, name: rated.here(load("islets"), name))
        for module, name, value in ((play, "PLAYS", self.tmp / "plays"), (rated, "ROOT", self.root),
                                    (rated, "STAGES", {"islets": (("supply",), ("naval",))}),
                                    (play.tracks, "load", lambda name: {**load(name), "check_config": str(short)})):
            entered(self, mock.patch.object(module, name, value))

    def test_minute_reasoning_eval_resumes_with_separate_clocks_and_standings(self):
        args = ("--league", "minute", "--rated", "--against", "supply", "--model", "scripted")
        with mock.patch.object(minute, "ratings", side_effect=[{"supply": 138}, {"supply": 140}, {"supply": 150}]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            play.play(arguments(*args, "--max-games", "1"))
            play.play(arguments(*args))
            play.play(arguments(*args))
        games = rated.counted(minute.HAND_GROUP)
        self.assertEqual([(g["seed"], g["side"], g["rated"]["opponent_rating"]) for g in games],
                         [(8411, 1, 138), (8411, 2, 140)])
        self.assertFalse(rated.counted(minute.GROUP))
        self.assertFalse(rated.counted("islets-9-hand"))
        for game in games:
            average = game["runner"]["think_ms"] / game["runner"]["turns"] / 1000
            self.assertIn(f"in round 8, avg think time {average:.1f} s/turn", out.getvalue())
            self.assertEqual(game["limits"], dict(LIMITS, seconds=60))
            self.assertNotIn("agent", game)
            directory = play.PLAYS / game["id"]
            self.assertTrue(minute.clocks(play.replay_ends(directory / "replay.bbr")[0]))
            for bad in (dict(turn_clock=False), dict(bank={"start": 1}), dict(opponent_turn_seconds=30),
                        dict(limits=minute.LIMITS), dict(limits=LIMITS), dict(runner={}), dict(round_limit=5)):
                self.assertTrue(rated.uncounted(dict(game, **bad)))
        self.assertFalse(rated.standings(self.root, "islets", timed=True)["rows"])
        table = rated.standings(self.root, "islets", scripted=True, timed=True)
        self.assertEqual((table["season"], table["limits"]), (minute.HAND_GROUP, minute.HAND_LIMITS))
        row, = table["rows"]
        scores = [(138, rated.points(games[0])), (140, rated.points(games[1]))]
        self.assertEqual(row["rating"], rated.rating(scores)["rating"])
        self.assertAlmostEqual(row["seconds"], sum(g["runner"]["think_ms"] for g in games) /
                               sum(g["runner"]["turns"] for g in games) / 1000)
        with mock.patch.object(rated, "refresh") as refresh, contextlib.redirect_stdout(io.StringIO()) as out:
            play.play(arguments("--league", "minute", "--standings"))
            self.assertIn(minute.HAND_GROUP, out.getvalue())
            refresh.assert_not_called()

    def test_minute_matchmakes_each_new_game_and_publishes_only_verified_results(self):
        script = self.tmp / "idler.py"
        script.write_text(IDLER, encoding="utf-8", newline="\n")

        def standin(settings):
            return " ".join(play.quoted(p) for p in (sys.executable, script, settings, ROOT))

        site = FakeSite()
        rooms = ClaudeRoom.fresh()
        run = ("--model", "claude-opus-5-6", "--effort", "high", "--league", "minute", "--rated", "--account",
               "--max-plan", "50", "--matchmake", "--against", "naval")
        with mock.patch("bench.claude.Room", rooms), mock.patch.object(play, "player_command", standin), \
                mock.patch.object(minute, "ratings", return_value={"naval": 1000}), \
                mock.patch.object(minute, "eval_site", return_value=site) as publisher, \
                mock.patch.object(minute, "match", wraps=minute.match) as draw, \
                contextlib.redirect_stdout(io.StringIO()):
            play.play(arguments(*run, "--max-games", "4", "--publish-each"))
            self.assertEqual(len(site.sent), 4)
            player, = site.players
            self.assertEqual(player, rated.player_name("claude-opus-5-6", "high", "claude-code"))
            self.assertEqual(site.players[player]["name"], "Opus 5.6")
            records = {r["id"]: r for r in rated.counted(minute.HAND_GROUP)}
            self.assertEqual(len(records), 4)
            self.assertEqual({(r["side"], r["seed"]) for r in records.values()},
                             {(1, 8411), (2, 8411), (1, 8412), (2, 8412)})
            results = []
            for call, (_, payload) in zip(draw.call_args_list, site.sent, strict=True):
                self.assertEqual(call.args[1], rated.rating(results)["rating"])
                game, = payload["games"]
                results.append((1000, rated.points(records[game["name"]])))
                self.assertEqual(payload["players"][0]["rating"], rated.rating(results)["rating"])
                self.assertNotIn(b"idler.py", gzip.decompress(base64.b64decode(game["replay"])))
            # Even an established estimate gets updated on both catch-up and the next game.
            site.players[player].update(rating=825, deviation=75, interval=[700, 950], provisional=False)
            play.play(arguments(*run, "--max-games", "1"))
            publisher.assert_called_once()
            self.assertEqual(len(site.sent), 4)
            play.play(arguments(*run, "--max-games", "1", "--publish-each"))
            self.assertEqual(len(site.sent), 6)
            self.assertEqual(len(set(site.names)), 6)
            self.assertEqual(site.players[player]["games"], 6)
            records = {r["id"]: r for r in rated.counted(minute.HAND_GROUP)}
            for _, payload in site.sent[4:]:
                game, = payload["games"]
                results.append((1000, rated.points(records[game["name"]])))
                published, = payload["players"]
                estimate = rated.rating(results)
                for key in ("rating", "deviation", "interval"):
                    self.assertEqual(published[key], estimate[key])
            site.players[player]["games"] += 1
            before = Room.asked
            with self.assertRaisesRegex(BenchmarkError, "6 of 7"):
                play.play(arguments(*run, "--max-games", "1", "--publish-each"))
            self.assertEqual(Room.asked, before)

    def test_openrouter_publishes_one_game_then_stops_at_the_key_usage_limit(self):
        from bench import opencode
        from bench.test_opencode import CATALOG, MODEL, SLUG
        script = self.tmp / "idler.py"
        script.write_text(IDLER, encoding="utf-8", newline="\n")

        def standin(settings):
            return " ".join(play.quoted(p) for p in (sys.executable, script, settings, ROOT))

        site = FakeSite()
        args = ("--provider", "openrouter", "--model", SLUG, "--league", "minute", "--rated", "--max-cost", "5",
                "--matchmake", "--against", "naval", "--max-games", "2", "--publish-each")
        with mock.patch.object(opencode, "Room", Room.fresh()), mock.patch.object(play, "player_command", standin), \
                mock.patch.dict(os.environ, OPENROUTER_API_KEY="private-key"), \
                mock.patch.object(opencode, "fetch", side_effect=[CATALOG, {"usage": 5}, {"usage": 10}]), \
                mock.patch.object(minute, "ratings", return_value={"naval": 1000}), \
                mock.patch.object(minute, "eval_site", return_value=site), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(BenchmarkError, "reached the .*5"):
                play.play(arguments(*args))
        game, = rated.counted(minute.HAND_GROUP)
        self.assertEqual((game["model"], game["provider"], game["effort"]), (MODEL, "opencode", "high"))
        self.assertIn("opencode", game)
        self.assertIn("cost", game)
        player, = site.players.values()
        self.assertEqual((player["id"], player["name"], player["games"]),
                         (rated.player_name(MODEL, "high", "opencode"), "DeepSeek V4.1 Flash", 1))
        for path in play.PLAYS.glob("*/*"):
            if path.is_file():
                self.assertNotIn(b"private-key", path.read_bytes())

    def test_neon_is_rated_and_published_as_a_hand_player_through_agy(self):
        self.check_agy_player("gemini-4-neon", "Neon")

    def test_carbon_is_rated_and_published_as_a_hand_player_through_agy(self):
        self.check_agy_player("gemini-4-carbon", "Carbon")

    def check_agy_player(self, model, name):
        script = self.tmp / "idler.py"
        script.write_text(IDLER, encoding="utf-8", newline="\n")

        def standin(settings):
            return " ".join(play.quoted(p) for p in (sys.executable, script, settings, ROOT))

        site = FakeSite()
        args = ("--model", model, "--league", "minute", "--rated", "--account", "--max-plan", "50",
                "--matchmake", "--against", "naval", "--max-games", "2", "--publish-each")
        # The account reaches the limit just before the second game.
        with mock.patch("bench.agy.Room", Room.fresh(used={3: 50})), mock.patch.object(play, "player_command", standin), \
                mock.patch.object(minute, "ratings", return_value={"naval": 1000}), \
                mock.patch.object(minute, "eval_site", return_value=site), contextlib.redirect_stdout(io.StringIO()):
            play.play(arguments(*args))
        game, = rated.counted(minute.HAND_GROUP)
        effort = "medium" if name == "Neon" else "high"
        self.assertEqual((game["model"], game["provider"], game["effort"]), (model, "agy", effort))
        self.assertIn(f"{model}-{effort}-agy-hand", game["id"])
        self.assertIn("agy", game)
        self.assertNotIn("codex", game)
        player, = site.players.values()
        self.assertEqual((player["id"], player["name"], player["type"], player["games"]),
                         (f"{model}-agy-hand", name, "reasoning-eval", 1))
        self.assertTrue(player["provisional"])

    def test_minute_luna_shares_schedule_and_rating_across_codex_efforts_only(self):
        script = self.tmp / "idler.py"
        script.write_text(IDLER, encoding="utf-8", newline="\n")

        def standin(settings):
            return " ".join(play.quoted(p) for p in (sys.executable, script, settings, ROOT))

        site = FakeSite()
        player = ("--model", "gpt-6-luna", "--league", "minute", "--account")
        with mock.patch("bench.codex.Room", Room.fresh()), mock.patch.object(play, "player_command", standin), \
                mock.patch.object(minute, "ratings", return_value={"supply": 138}), \
                mock.patch.object(rated, "site", return_value=site), contextlib.redirect_stdout(io.StringIO()) as out:
            run = (*player, "--rated", "--against", "supply", "--max-games", "1", "--max-plan", "40")
            play.play(arguments(*run, "--effort", "medium"))
            play.play(arguments(*run, "--effort", "xhigh"))
            play.play(arguments(*run))  # Default high has no remaining seat.
            games = rated.counted(minute.HAND_GROUP)
            self.assertEqual([(g["effort"], g["side"]) for g in games], [("medium", 1), ("xhigh", 2)])
            luna = "gpt-6-luna-codex-hand"
            self.assertEqual(rated.whose(minute.HAND_GROUP, luna), ("gpt-6-luna", None, "codex"))
            self.assertEqual(len(rated.played(minute.HAND_GROUP, luna)), 2)
            for season, model, provider in ((minute.HAND_GROUP, "gpt-6-luna", "openai"),
                                            (minute.HAND_GROUP, "gpt-6-sol", "codex"),
                                            ("islets-9-hand", "gpt-6-luna", "codex")):
                self.assertEqual(rated.rating_identity(season, model, "high", provider), (model, "high", provider))
            row, = rated.standings(self.root, "islets", timed=True)["rows"]
            self.assertEqual((row["player"], row["effort"]), (luna, "mixed"))
            expected = rated.rating([(138, rated.points(g)) for g in games])
            self.assertEqual({k: row[k] for k in expected}, expected)
            self.assertIn("s per turn", out.getvalue())
            self.assertFalse(site.asked)
            with self.assertRaisesRegex(BenchmarkError, "Select one player"):
                play.play(arguments("--publish", "--league", "minute"))
            play.play(arguments(*player, "--publish"))
            play.play(arguments(*player, "--effort", "medium", "--publish"))
        self.assertEqual(site.asked, [minute.RUNNER_GAMES, "/api/arena/standings?league=minute"] * 2)
        (path, batch), = site.sent
        self.assertEqual((path, batch["league"]), ("/api/runner/games", "minute"))
        published, = batch["players"]
        self.assertEqual((published["id"], published["type"], published["name"]),
                         (luna, "reasoning-eval", "Luna"))
        self.assertEqual(published["rating"], expected["rating"])
        self.assertEqual([(g["p1"], g["p2"]) for g in batch["games"]], [(luna, "supply"), ("supply", luna)])
        for original, game in zip(games, batch["games"]):
            data = gzip.decompress(base64.b64decode(game["replay"]))
            self.assertNotIn(b"settings.json", data)
            self.assertNotIn(b"idler.py", data)
            rows = list(map(json.loads, data.splitlines()))
            self.assertTrue(minute.clocks(rows[0]))
            self.assertEqual(rows[0]["players"][original["side"] - 1]["name"],
                             "GPT‑6 Luna · " + original["effort"] + " · Codex")
            self.assertFalse(any(t.get("debug") or any(t.get("stderr", [])) or t.get("note") for t in rows))

    def test_a_players_games(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            play.play(arguments("--rated", "--model", "scripted", "--at-once", "2"))
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[:2], ["scripted-hand: scripted, by hand, in islets-9-hand. A turn: 8 replies, 32,000 "
                                     "tokens, 600 seconds.", "Stage 1 of 2: 2 games, 2 at a time."])
        self.assertRegex(lines[-1], r"^scripted-hand plays by rule, so it isn't in the table\. It would stand at -?\d+, ")
        records = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(play.PLAYS.glob("*/play.json"))]
        # Each game ended as the rules end one, with the player keeping up, so each counts.
        self.assertIn(len(records), (2, 4))
        for record in records:
            directory = play.PLAYS / record["id"]
            self.assertEqual((rated.uncounted(record), record["result"]["round"], record["round_limit"],
                              record["totals"]["turns"], record["rated"]["player"]), (None, 8, None, 8, "scripted-hand"))
            # It was against the bot the season rated, which the record names.
            self.assertEqual(record["rated"]["opponent_sha256"], rated.here(play.tracks.load("islets"), record["opponent"]))
            self.assertIn(record["result"]["reason"], ("cities", "army", "draw"))
            self.assertRegex(record["id"], rf"^\d{{8}}-\d{{6}}-scripted-hand-vs-{record['opponent']}-p{record['side']}-s1001$")
            self.assertEqual(sorted(p.name for p in directory.iterdir()),
                             ["briefing.txt", "calls.jsonl", "play.json", "replay.bbr", "runner.log", "settings.json",
                              "summary.json", "turns.jsonl"])
            # The replay has the player by its name, off the clock, on the side it played.
            replay = (directory / "replay.bbr").read_bytes()
            players = json.loads(replay.split(b"\n")[0])["players"]
            mine, theirs = players[::1 if record["side"] == 1 else -1]
            self.assertEqual((mine["name"], theirs["name"], "turn_ms" in mine, "turn_ms" in theirs),
                             ("scripted-hand", record["opponent"], True, False))
            self.assertIn("settings.json", mine["command"])
            # What is published of it has no path of this machine, and is the same game.
            public = rated.public(replay, [p["name"] for p in players])
            self.assertNotIn(b"settings.json", public)
            self.assertNotIn(str(self.tmp).encode(), public)
            self.assertEqual(public.split(b"\n")[1:-2], replay.split(b"\n")[1:-2])
            self.assertEqual(play.replay_ends(directory / "replay.bbr")[1]["winner"], json.loads(public.split(b"\n")[-2])["winner"])
        played = rated.played("islets-9-hand", "scripted-hand")
        self.assertEqual(sorted(played), sorted((record["opponent"], record["side"], 1001) for record in records))
        # It went on to the second stage if it took half of the first one's points, and has no game left.
        first = sum(points for (bot, _, _), points in played.items() if bot == "supply")
        self.assertEqual(len(records), 4 if first >= 1 else 2)
        self.assertEqual(rated.schedule("islets", played, [1001])[1], [])
        # It plays by rule, so the table has no row for it and the site is sent nothing of it.
        table = (self.root / "web" / "islets-hand-standings.js").read_text(encoding="utf-8")
        self.assertIn('"rows": []', table)
        site = FakeSite()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rated.publish(self.root, "islets", site), 0)
        self.assertEqual(site.sent, [])

    def test_a_run_says_how_its_games_stand(self):
        said, specs = [], [("supply", 1, 1001), ("supply", 2, 1001)]
        with mock.patch.object(play, "player_command", pauser(self.tmp)), mock.patch.object(play, "BEAT", 0.2):
            ready = play.ready(arguments("--model", "scripted", "--against", "supply"), ["supply"])
            done, stopped = rated.together(
                ready, specs, lambda spec: play.begin(ready, spec[0], spec[2], spec[1], name="scripted-hand",
                                                      play_id=f"a-game-p{spec[1]}"), 2, say=said.append)
        self.assertEqual((sorted(done), stopped, [done[spec]["void"] for spec in specs]), (specs, None, [None, None]))
        self.assertEqual(said[0], "  How each game stands, once a minute, with the model's numbers before the bot's. "
                                  "supply/1 is the game against supply in which the model moves first.")
        told = [line.split("] ")[-1].strip() for text in said for line in text.splitlines()]
        for bot, side, _ in specs:
            had = held(play.PLAYS / done[bot, side, 1001]["id"] / "replay.bbr")
            self.assertIn(f"{bot}/{side} round 3 of 8: {standings_line(had, side, 3)}", told)
        self.assertIn("up to 1 min more at this pace", told)

    def test_a_run_that_is_stopped_leaves_nothing_running(self):
        beats, script = self.tmp / "beats.txt", self.tmp / "heartbeat.py"
        script.write_text(HEARTBEAT, encoding="utf-8")
        ready = play.ready(arguments("--model", "scripted", "--against", "supply"), ["supply"])
        ready.opponents["supply"] = " ".join(play.quoted(part) for part in (sys.executable, script, beats))
        specs = [("supply", 1, 1001), ("supply", 2, 1001)]

        def begin(spec):
            return play.begin(ready, spec[0], spec[2], spec[1], name="scripted-hand", play_id=f"a-game-p{spec[1]}",
                              rated={"player": "scripted-hand", "season": "islets-9-hand", "stage": 1})

        def spent(setup, directory):
            # Nothing, until both games' opponents are running.
            return 1.0 if beats.is_file() and beats.stat().st_size > 8 else 0.0

        started = time.monotonic()
        with mock.patch.object(rated, "spent", spent), mock.patch.object(rated, "LOOK", 0.2):
            done, stopped = rated.together(ready, specs, begin, 2, most=1.5, say=lambda text: None)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(stopped, "the run reached the $1.5 it was allowed to cost")
        self.assertEqual([(done[spec]["void"], done[spec].get("result")) for spec in specs], [(stopped, None)] * 2)
        # On Windows the programs a game started are stopped with it. Elsewhere they end once the runner is gone.
        if os.name != "nt":
            time.sleep(4)
        size = beats.stat().st_size
        time.sleep(0.6)
        self.assertEqual((beats.stat().st_size, size > 8), (size, True))


if __name__ == "__main__":
    unittest.main()
