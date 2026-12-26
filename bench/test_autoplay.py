"""Autoplay tests use only temporary workspaces, a local referee and a stand-in site."""

import base64
import gzip
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bench import automatch, autoplay, autoruns, cli, manual, matchmaker, minute, play, rated, sandbox, watch
from bench.matchmaker import Match, Player
from bench.run import write_json
from bench.sandbox import BenchmarkError
from bench.test_play import entered, runner_built
from bench.test_rated import Room


def player(key, elo=1800, sd=100, kind="code"):
    return Player(key, key.capitalize(), kind, elo, sd)


class Selection(unittest.TestCase):
    def test_run_numbers_and_bot_reservations_across_processes(self):
        root = Path(entered(self, tempfile.TemporaryDirectory()))
        entered(self, mock.patch.object(play, "PLAYS", root))
        child = """
import sys
from pathlib import Path
from contextlib import ExitStack
from bench import autoruns, play
play.PLAYS = Path(sys.argv[1])
with autoruns.slot_lock() as number, ExitStack() as seats:
    overlap = autoruns.reserve(seats, ["fathom", "undertow"])
    separate = autoruns.reserve(seats, ["fathom", "riptide"])
    print(number, overlap, separate, autoruns.busy("naval"))
"""
        with autoruns.slot_lock() as number, ExitStack() as seats:
            self.assertEqual(number, 1)
            self.assertTrue(autoruns.reserve(seats, ["undertow", "naval"]))
            result = subprocess.run([sys.executable, "-c", child, str(root)], cwd=sandbox.ROOT,
                                    check=True, text=True, capture_output=True, timeout=20)
            self.assertEqual(result.stdout.strip(), "2 False True True")
            self.assertFalse(autoruns.busy("fathom"))
        with autoruns.slot_lock() as number:
            self.assertEqual(number, 1)
            self.assertFalse(autoruns.busy("undertow"))

    def test_descriptions_label_types_without_renaming_the_bots(self):
        a = Player("agent-blue", "Blue", "agent", 1800, 100)
        b = Player("red-high-cc-hand", "Red", "reasoning-eval", 1775, 110)
        match = Match((a, b), 8411, 0, 1)
        self.assertIn("P1 Blue (Agent) 1800 vs P2 Red (Reasoning Eval) 1775 on 8411", match.describe())
        self.assertEqual(match.name, "auto-8411-agent-blue-vs-red-high-cc-hand")
        self.assertEqual([p.name for p in match.seats], ["Blue", "Red"])

    def test_avoids_mismatches_repeats_and_locked_pairs(self):
        a, b, c, d = (player(x) for x in "abcd")
        d.elo = 400
        refs = [player(x, 1790, 0, "reference") for x in ("naval", "trident")]
        recent = {"game1": ("a", "b", 8411)}
        options = matchmaker.choices([a, b, c, d, *refs], recent, set(recent.values()))
        self.assertEqual(len(options), 14)
        self.assertIn("c", options[0].ids)
        self.assertNotIn("d", options[0].ids)
        self.assertFalse(any(all(p.kind == "reference" for p in m.seats) for m in options))
        c.deviation = 175
        self.assertIn("c", matchmaker.choices([a, b, c], {}, set())[0].ids)

    def test_balances_directions_and_skips_local_or_remote_fixtures(self):
        a, b = player("agent-blue"), player("red")
        online = {"last": (b.id, a.id, 8411)}
        seen = matchmaker.fixtures(online, [])
        first, = matchmaker.choices([a, b], online, seen)
        self.assertEqual((first.ids, first.seed), ((a.id, b.id), 8411))
        prior = dict(rated=dict(season=minute.GROUP, player=a.id), opponent=b.id, side=1, seed=8411)
        with mock.patch.object(matchmaker.random, "randrange", side_effect=[8411, 908172635]):
            second, = matchmaker.choices([a, b], online, matchmaker.fixtures(online, [prior]))
        self.assertEqual(second.seed, 908172635)
        self.assertNotEqual(first.name, second.name)

    def test_prefer_prioritizes_every_eligible_opponent_without_changing_scores(self):
        pairings = [player("a"), player("b"), player("c", 1600), player("neon", 400)]
        online = {"last": ("neon", "a", 8411)}
        seen = set(online.values())
        normal = matchmaker.choices(pairings, online, seen)
        preferred = matchmaker.choices(pairings, online, seen, prefer="neon")
        self.assertNotIn("neon", normal[0].ids)
        self.assertEqual(["neon" in m.ids for m in preferred], [True] * 3 + [False] * 3)
        expected = sorted(normal, key=lambda m: "neon" not in m.ids)
        self.assertEqual([(set(m.ids), m.score) for m in preferred], [(set(m.ids), m.score) for m in expected])
        rematch, = (m for m in preferred if set(m.ids) == {"a", "neon"})
        self.assertEqual((rematch.ids, rematch.seed), (("a", "neon"), 8411))

    def test_preference_accepts_names_or_ids_and_rejects_typos_and_ambiguity(self):
        board = {"one": dict(name="Neon", disabled=True)}
        self.assertEqual(matchmaker.preferred_id(board, "neON"), "one")
        with self.assertRaisesRegex(BenchmarkError, "Unknown"):
            matchmaker.preferred_id(board, "neo")
        board["two"] = dict(name="Neon")
        with self.assertRaisesRegex(BenchmarkError, "Ambiguous"):
            matchmaker.preferred_id(board, "Neon")
        self.assertEqual(matchmaker.preferred_id(board, "two"), "two")

    def test_random_maps_avoid_history_and_collisions_between_pairings(self):
        a, b, c = (player(x) for x in "abc")
        seen = {("a", "other", 78426)}
        with mock.patch.object(matchmaker.random, "randrange", side_effect=[78426, 56789, 56789, 32100, 9911]):
            options = matchmaker.choices([a, b, c], {}, seen)
        self.assertEqual({m.seed for m in options}, {56789, 32100, 9911})
        self.assertTrue(all(m.ids[1] == a.id for m in options if a.id in m.ids))

    def test_finish_outstanding_maps_in_both_directions_before_drawing_again(self):
        a, b = player("a"), player("b")
        seen = {("a", "b", 8411), ("b", "a", 8411), ("b", "a", 8413), ("a", "b", 1912345678)}
        with mock.patch.object(matchmaker.random, "randrange", return_value=56789) as draw:
            for ids, seed in [(("a", "b"), 8413), (("b", "a"), 1912345678)]:
                match, = matchmaker.choices([a, b], {}, seen)
                self.assertEqual((match.ids, match.seed), (ids, seed))
                seen.add((*match.ids, match.seed))
            draw.assert_not_called()
            fresh, = matchmaker.choices([a, b], {}, seen)
            self.assertEqual(fresh.seed, 56789)
            draw.assert_called_once()

    def test_only_runnable_registered_players(self):
        board = {k:dict(name=k, type=v, rating=1200) for k, v in [
            ("undertow", "code"), ("riptide", "code"), ("upload-v2", "code"), ("supply", "reference"),
            ("agent-private", "agent"), ("agent-lake", "agent"), ("alice", "human"), ("other", "reasoning-eval")]}
        models = {"agent-lake": {"agent": "lake"}}
        available = matchmaker.players(board, models, {"undertow"})
        self.assertEqual([p.id for p in available], ["undertow", "agent-lake"])

    def test_site_overrides_previous_effort_and_rechecks_disabled_between_matches(self):
        neon, carbon = "gemini-4-neon-agy-hand", "gemini-4-carbon-agy-hand"
        site = Site(player(neon, kind="reasoning-eval"), player(carbon, kind="reasoning-eval"),
                    player("naval", kind="reference"))
        site.rows[neon].update(autoplayEffort="medium", disabled=False)
        site.rows[carbon].update(autoplayEffort="high", disabled=True)
        records = [dict(model="gemini-4-" + model, effort="high", provider="agy", opponent="naval",
                        side=1, seed=8411, rated=dict(season=minute.HAND_GROUP)) for model in ("neon", "carbon")]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)), \
                mock.patch.object(matchmaker.signin, "saved", return_value=Path(__file__)), \
                mock.patch.object(autoplay, "local_records", return_value=records), \
                mock.patch.object(autoruns, "busy", return_value=False), mock.patch.object(minute, "BUILDS", {}):
            pool, _ = autoplay.available(code_only=False)
            game, = autoplay.schedule(site, pool, Path(tmp))
            self.assertEqual(game.ids, ("naval", neon))
            self.assertIn("gemini-4-neon-medium-agy-hand", game.name)
            self.assertEqual(game.seats[1].profile["effort"], "medium")
            self.assertEqual(pool[neon]["effort"], "high")
            with mock.patch.object(rated, "whose", return_value=rated.record_identity(records[0])), \
                    mock.patch.object(play, "runner", return_value="runner"):
                _, setup = automatch.model_setup(game.seats[1], 80)
                self.assertEqual((setup.model, setup.effort), ("gemini-4-neon", "medium"))
            site.rows[neon]["disabled"] = True
            site.rows[carbon].update(disabled=False, autoplayEffort="low")
            game, = autoplay.schedule(site, pool, Path(tmp))
            self.assertEqual(game.ids, ("naval", carbon))
            self.assertEqual(game.seats[1].profile["effort"], "low")

    def test_disabled_eval_cannot_start_a_rated_run(self):
        carbon = "gemini-4-carbon-agy-hand"
        board = dict(map="islets", league="minute", players=[dict(id=carbon, disabled=True)])
        with mock.patch.object(minute.urllib.request, "urlopen", return_value=io.StringIO(json.dumps(board))), \
                self.assertRaisesRegex(BenchmarkError, "disabled"):
            minute.ratings(["naval"], player=carbon)


class Watching(unittest.TestCase):
    def setUp(self):
        self.root = Path(entered(self, tempfile.TemporaryDirectory())) / ".autoplay"
        self.root.mkdir()
        self.game = "2026-12-24T123456-auto-8411-agent-blue-vs-red"
        self.folder = self.root / self.game
        self.folder.mkdir()
        self.replay = self.folder / "replay.bbr"
        self.seats = [dict(name="Blue", elo=1710), dict(name="Red", elo=1750)]
        self.status = dict(running=True, games=0, watch=dict(game=self.game, seats=self.seats))
        self.header = dict(type="header", seed=8411, map="seed:8411", setup=["MAP 24 18"], started=1798115700,
                           players=[dict(name=n, command="private") for n in ("agent-blue", "red")])
        self.turn = dict(type="turn", round=1, player=1, orders=["M 1 0 1"], stderr="private",
                         note="private", debug=["private"], used_ms=1000)

    def write(self, *rows):
        self.replay.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in rows))

    def test_watch_types_are_public_but_do_not_change_replay_names(self):
        for seat, kind in zip(self.seats, ["agent", "reasoning-eval"]):
            seat.update(type=kind, profile="private")
        write_json(self.root / "status.json", self.status)
        self.write(self.header)
        data = watch.snapshot(self.root)
        self.assertEqual([s["type"] for s in data["seats"]], ["agent", "reasoning-eval"])
        self.assertEqual([p["name"] for p in json.loads(data["replay"])["players"]], ["Blue", "Red"])
        self.assertNotIn("private", json.dumps(data))

    def test_running_legacy_match_labels_both_seats_in_status_and_viewer(self):
        game = "2026-12-24T123456-auto-8411-agent-blue-vs-red-high-cc-hand"
        self.status["watch"]["game"] = game
        self.assertEqual([s["type"] for s in watch.public_seats(self.status["watch"])], ["agent", "reasoning-eval"])
        match = "P1 Blue (1710) vs P2 Red (1750) on 8411 | gap"
        state = dict(self.status, run="x", updated="now", match=match, message="Playing " + match, last=None,
                     elapsed=10, recovered=0, draws=0, void=0, rounds=0, players={})
        write_json(self.root / "status.json", state)
        with mock.patch.object(rated, "hold", side_effect=BenchmarkError("running")), redirect_stdout(io.StringIO()) as out:
            autoplay.control(self.root, False)
        self.assertIn("Playing P1 Blue (Agent) 1710 vs P2 Red (Reasoning Eval) 1750", out.getvalue())
        self.assertEqual(play.read_json(self.root / "status.json"), state)

    def test_thinking_time_follows_init_and_each_completed_turn(self):
        write_json(self.root / "status.json", self.status)
        self.write(self.header)
        self.assertIsNone(watch.snapshot(self.root)["turn"])
        rows = [self.header]
        for row, player in [
            (dict(type="init", notes=["", ""], stderr=["private"]), 1),
            (self.turn, 2),
            (dict(self.turn, player=2), 1),
        ]:
            rows.append(row)
            self.write(*rows)
            data = watch.snapshot(self.root)
            self.assertEqual(data["turn"], dict(player=player, startedAt=self.replay.stat().st_mtime_ns // 1_000_000))
            self.assertNotIn("private", json.dumps(data))
            self.assertNotIn("turn", watch.snapshot(self.root, data["version"]))
        write_json(self.root / "status.json", dict(self.status, message="Reviewing blue"))
        self.assertIsNone(watch.snapshot(self.root, data["version"])["turn"])

    def test_timeout_flags_come_from_the_referee_and_completed_bot_journals(self):
        write_json(self.root / "status.json", self.status)
        self.write(self.header, dict(self.turn, used_ms=59500), dict(self.turn, player=2, used_ms=59500),
                   dict(self.turn, round=2, timeout=True, late=["private"]),
                   dict(self.turn, round=2, player=2, skipped=True))
        journal = self.root.parent / (self.game + "-p2") / "turns.jsonl"
        journal.parent.mkdir()
        journal.write_bytes(b'{"round":1,"ended":"time","notes":"private"}')
        first = watch.snapshot(self.root)
        self.assertNotIn("bot_timeout", first["replay"])
        self.assertNotIn("private", json.dumps(first))

        # The clock can send END before the journal flushes. The referee's
        # replay and the next turn's starting time have not changed.
        with journal.open("ab") as stream:
            stream.write(b'\n{"round":2,"ended":"player","report":"private"}\n')
        updated = watch.snapshot(self.root, first["version"])
        self.assertEqual(updated["turn"], first["turn"])
        self.assertNotIn("private", json.dumps(updated))
        _, blue, red, late, missed = map(json.loads, updated["replay"].splitlines())
        self.assertNotIn("bot_timeout", blue)
        self.assertTrue(red["bot_timeout"])
        self.assertNotIn("timeout", red)
        self.assertTrue(late["timeout"])
        self.assertTrue(missed["skipped"])
        self.assertNotIn("bot_timeout", missed)
        self.assertNotIn("replay", watch.snapshot(self.root, updated["version"]))

    def test_incomplete_lines_never_disclose_diagnostics_or_disturb_the_board(self):
        write_json(self.root / "status.json", self.status)
        self.write(self.header, {"type": "init", "notes": ["private"]}, self.turn)
        with self.replay.open("ab") as f:
            f.write(b'{"type":"result",')
        data = watch.snapshot(self.root)
        self.assertNotIn("private", json.dumps(data))
        self.assertEqual(data["startedAt"], self.header["started"] * 1000)
        self.assertNotIn("finishedAt", data)
        self.assertIsNone(data["turn"])
        head, turn = map(json.loads, data["replay"].splitlines())
        self.assertEqual([p["name"] for p in head["players"]], ["Blue", "Red"])
        self.assertEqual(turn["orders"], self.turn["orders"])
        self.assertNotIn("replay", watch.snapshot(self.root, data["version"]))
        self.write(self.header, self.turn, dict(type="result", winner=1, reason="army", round=1,
                                               stderr="private", stats=[dict(turns=1, debug="private")]))
        finished = watch.snapshot(self.root, data["version"])
        self.assertNotIn("private", json.dumps(finished))
        self.assertEqual(finished["startedAt"], data["startedAt"])
        self.assertEqual(finished["finishedAt"], self.replay.stat().st_mtime_ns // 1_000_000)
        self.assertIsNone(finished["turn"])
        self.assertEqual(json.loads(finished["replay"].splitlines()[-1])["winner"], 1)
        write_json(self.root / "status.json", dict(self.status, games=1, message="Reviewing blue"))
        self.assertTrue(watch.snapshot(self.root, finished["version"])["reviewing"])

    def test_clock_stops_when_an_unfinished_game_is_interrupted(self):
        self.write(self.header, self.turn)
        write_json(self.root / "status.json", self.status)
        live = watch.snapshot(self.root)
        write_json(self.root / "status.json", dict(self.status, running=False))
        stopped = watch.snapshot(self.root, live["version"])
        self.assertNotIn("replay", stopped)
        self.assertIsNone(stopped["turn"])
        self.assertEqual(stopped["finishedAt"], self.replay.stat().st_mtime_ns // 1_000_000)

    def test_attaches_to_existing_run_and_switches_games(self):
        write_json(self.root / "status.json", dict(running=True, match="P1 Blue (1710) vs P2 Red (1750) on 8411 | gap"))
        self.write(self.header)
        first = watch.snapshot(self.root)
        self.assertEqual(first["seats"], self.seats)
        game = "2026-12-24T135700-auto-8411-red-vs-agent-blue"
        self.status.update(games=1, watch=dict(game=game, seats=self.seats[::-1]))
        write_json(self.root / "status.json", self.status)
        self.assertNotIn("replay", watch.snapshot(self.root, first["version"]))
        self.folder.rename(self.root / game)
        second = watch.snapshot(self.root, first["version"])
        self.assertEqual(second["game"], game)
        self.assertEqual(json.loads(second["replay"])["players"][0]["name"], "Red")
        self.status["watch"]["game"] = "../outside"
        write_json(self.root / "status.json", self.status)
        self.assertNotIn("replay", watch.snapshot(self.root))

    def test_server_is_local_and_read_only(self):
        web = self.root / "web"
        web.mkdir()
        (web / "bitbath_wasm.js").touch()
        (web / "play.html").write_text("viewer")
        write_json(self.root / "status.json", dict(self.status, running=False))
        self.write(self.header, self.turn)
        with mock.patch.object(manual, "WEB", web), watch.background(self.root, 0) as url:
            def call(path, method="GET", **headers):
                with closing(HTTPConnection(url.split("/")[2], timeout=3)) as client:
                    client.request(method, path, headers=headers)
                    response = client.getresponse()
                    if path == "/play.html":
                        self.assertEqual(response.getheader("Cache-Control"), "no-cache")
                    return response.status, response.read()

            self.assertEqual(call("/")[0], 302)
            self.assertEqual(call("/play.html"), (200, b"viewer"))
            self.assertEqual(call("/api/autoplay", Origin="https://elsewhere.test")[0], 403)
            self.assertEqual(call("/api/autoplay", Host="elsewhere.test")[0], 403)
            self.assertEqual(call("/status.json")[0], 404)
            self.assertEqual(call("/" + self.game + "/replay.bbr")[0], 404)
            self.assertGreaterEqual(call("/api/autoplay", method="POST")[0], 400)
            code, data = call("/api/autoplay")
            self.assertEqual(code, 200)
            self.assertNotIn(b"private", data)
            self.assertFalse(json.loads(data)["running"])
            # A running standalone viewer must keep its existing address.
            port = int(url.rstrip("/").rsplit(":", 1)[1])
            other = "2026-12-24T135700-auto-8411-naval-vs-fathom"
            (self.root / other).mkdir()
            shutil.copyfile(self.replay, self.root / other / "replay.bbr")
            self.assertNotIn("game", watch.snapshot(self.root, slot=2))
            write_json(autoruns.status_path(self.root, 2),
                       dict(self.status, running=False, slot=2, watch=dict(game=other, seats=self.seats[::-1])))
            with watch.background(self.root, port, slot=2) as second:
                self.assertNotEqual(url, second)
                with closing(HTTPConnection(second.split("/")[2], timeout=3)) as client:
                    client.request("GET", "/api/autoplay")
                    self.assertEqual(json.loads(client.getresponse().read())["game"], other)
                self.assertEqual(json.loads(call("/api/autoplay")[1])["game"], self.game)


class Site:
    url = "https://bitbath.test"

    def __init__(self, *players):
        self.rows = {p.id: dict(id=p.id, name=p.name, rating=p.elo, deviation=p.deviation, type=p.kind,
                                games=10, seconds=30) for p in players}
        self.games = {}
        self.sent = []
        self.drop = False

    def call(self, path, data=None, raw=False):
        if path == minute.RUNNER_GAMES:
            return {"names": list(self.games)}
        if path.startswith("/api/arena/standings"):
            return dict(map="islets", league="minute", players=list(self.rows.values()))
        if path.startswith("/api/arena/replays/"):
            return gzip.decompress(base64.b64decode(self.games[path.split("/")[-1]]["replay"]))
        if path.startswith("/api/arena/games?"):
            games = [dict(seats=[self.rows[g[k]] for k in ("p1", "p2")], seed=g["seed"],
                          replay="/api/arena/replays/islets-minute/" + g["name"]) for g in self.games.values()]
            return dict(games=games, total=len(games))
        assert path == "/api/runner/games" and data["league"] == "minute"
        self.sent.append(data)
        game, = data["games"]
        self.games[game["name"]] = game
        for p in data["players"]:
            self.rows[p["id"]].update(p)
        for key in ("p1", "p2"):
            self.rows[game[key]]["games"] += 1
        if self.drop:
            raise BenchmarkError("lost response")
        return {"added": 1}


def game_file(folder, match, winner=1):
    folder.mkdir(parents=True)
    stats = [{"think_ms": 23000, "turns": 4}] * 2
    raw = json.dumps(dict(stats=stats)).encode()
    write_json(folder / "pending.json", dict(name=match.name, winner=winner, reason="elimination",
               seed=match.seed, p1=match.ids[0], p2=match.ids[1], round=4,
               replay=base64.b64encode(gzip.compress(raw)).decode()))


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class Runner(unittest.TestCase):
    def setUp(self):
        self.root = Path(entered(self, tempfile.TemporaryDirectory()))
        self.run = self.root / ".autoplay"
        self.run.mkdir()
        entered(self, mock.patch.object(play, "PLAYS", self.root))
        self.output = entered(self, redirect_stdout(io.StringIO()))
        self.a = player("undertow")
        self.b = player("riptide")
        self.game = Match((self.a, self.b), 8411, 0, 1)
        self.site = Site(self.a, self.b)
        self.folder = self.run / "test"
        self.cache = self.run / "ratings.json"

    def test_concurrent_commands_keep_players_results_and_stops_separate(self):
        site = Site(self.a, self.b, player("fathom"), player("naval", kind="reference"))
        args = SimpleNamespace(status=False, stop=False, dry_run=False, sync=False,
                               code_only=True, max_plan=80, max_games=1, no_viewer=True)
        games = []

        def run(match, directory, builds, limit, stopping, report, deliver):
            games.append(match)
            self.assertTrue(all(autoruns.busy(key) for key in match.ids))
            game_file(directory, match)
            if len(games) == 1:
                # Start a second supervisor before the first publishes its result.
                autoplay.command(args)
                self.assertFalse(stopping())
                self.assertTrue((directory / "pending.json").is_file())
                self.assertEqual(len(site.sent), 1)
            else:
                self.assertTrue(set(games[0].ids).isdisjoint(match.ids))
                self.assertFalse(site.sent)
                autoplay.control(self.run, False)
                self.assertIn("Run 1 | Running", self.output.getvalue())
                self.assertIn("Run 2 | Running", self.output.getvalue())
                with self.assertRaisesRegex(BenchmarkError, "--run NUMBER"):
                    autoplay.control(self.run, True)
                self.assertFalse(list(self.run.glob("stop-*")))
                autoplay.control(self.run, True, 2)
                self.assertTrue(stopping())
            receipt = deliver(directory)
            # These reservations must still be held during postgame reflection.
            self.assertTrue(all(autoruns.busy(key) for key in match.ids))
            return receipt

        with mock.patch.object(rated, "site", return_value=site), \
                mock.patch.object(autoplay, "available", return_value=(dict.fromkeys(site.rows), {})), \
                mock.patch.object(automatch, "run", side_effect=run):
            autoplay.command(args)
        self.assertEqual(len(site.sent), 2)
        self.assertFalse(list(self.run.glob("stop-*")))
        states = autoruns.runs(self.run)
        for number, game in enumerate(games, 1):
            state = states[number]
            self.assertEqual((state["games"], state["recovered"], state["running"]), (1, 0, False))
            self.assertEqual(set(state["players"]), set(game.ids))
            self.assertFalse(any(autoruns.busy(key) for key in game.ids))
        self.assertEqual(states[1]["message"], "Finished")
        self.assertEqual(states[2]["message"], "Stopped on request")

    def test_no_free_pair_exits_and_releases_run_number(self):
        args = SimpleNamespace(status=False, stop=False, dry_run=False, sync=False,
                               code_only=True, max_plan=80, max_games=1, no_viewer=True)
        with rated.hold(self.a.id), mock.patch.object(rated, "site", return_value=self.site), \
                mock.patch.object(autoplay, "available", return_value=(dict.fromkeys(self.site.rows), {})), \
                mock.patch.object(automatch, "run") as run:
            with self.assertRaisesRegex(BenchmarkError, "No free rated pair"):
                autoplay.command(args)
            run.assert_not_called()
            self.assertFalse(autoruns.busy("autoplay"))
            self.assertFalse(autoruns.busy(self.b.id))
            self.assertFalse(self.site.sent)

    def test_simultaneous_publications_preserve_both_rating_updates(self):
        other = Match((player("fathom"), player("deepwater")), 8411, 0, 1)
        site = Site(self.a, self.b, *other.seats)
        ready = threading.Barrier(2, timeout=10)

        def finish(match):
            folder = self.run / match.name
            game_file(folder, match)
            ready.wait()
            autoplay.publish(site, folder, self.cache)

        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(finish, (self.game, other)))
        self.assertEqual(len(site.sent), 2)
        self.assertEqual(set(play.read_json(self.cache)), set(site.rows))
        self.assertFalse(list(self.run.glob("*/pending.json")))

    def test_original_runner_finishes_alongside_new_run(self):
        other = Match((player("fathom"), player("deepwater")), 8411, 0, 1)
        site = Site(self.a, self.b, *other.seats)
        state = dict(run="old", running=True, watch=dict(game="2026-12-24T123456-" + self.game.name))
        write_json(self.run / "status.json", state)
        with rated.hold("autoplay"):
            with self.assertRaisesRegex(BenchmarkError, "--stop --run 1"):
                autoplay.schedule(site, dict.fromkeys(site.rows), self.run)
            (self.run / "stop-old").touch()
            choice, = autoplay.schedule(site, dict.fromkeys(site.rows), self.run)
            self.assertEqual(set(choice.ids), set(other.ids))
            game_file(self.folder, choice)
            autoplay.publish(site, self.folder, self.cache)
            self.assertFalse(self.cache.exists())
            write_json(self.cache, {"another": {"games": 3}})
        # The old runner released its OS lock. Its stale status can't block the next match.
        folder = self.run / self.game.name
        game_file(folder, self.game)
        self.assertEqual(len(autoplay.schedule(site, dict.fromkeys(site.rows), self.run)), 1)
        autoplay.publish(site, folder, self.cache)
        self.assertEqual(set(play.read_json(self.cache)), set(site.rows) | {"another"})
        self.assertEqual(len(autoplay.schedule(site, dict.fromkeys(site.rows), self.run)), 6)

    def test_acknowledgement_lost_on_server_then_restart(self):
        game_file(self.folder, self.game)
        self.site.drop = True
        with self.assertRaisesRegex(BenchmarkError, "lost response"):
            autoplay.publish(self.site, self.folder, self.cache)
        self.assertTrue((self.folder / "pending.json").exists())
        session = autoplay.Session(self.run, self.site)
        session.play(SimpleNamespace(sync=True))
        self.assertFalse((self.folder / "pending.json").exists())
        self.assertEqual(len(self.site.sent), 1)
        self.assertEqual(session.state["games"], 1)
        self.assertEqual(session.state["recovered"], 1)
        self.assertGreater(self.site.rows[self.a.id]["rating"], 1800)
        self.assertLess(self.site.rows[self.b.id]["rating"], 1800)
        self.assertTrue((self.folder / "receipt.json").exists())

    def test_reference_unchanged_and_duplicate_conflict_rejected(self):
        self.b.kind = "reference"
        site = Site(self.a, self.b)
        game_file(self.folder, self.game)
        game, receipt = autoplay.publish(site, self.folder, self.cache)
        self.assertEqual(list(receipt["after"]), [self.a.id])
        self.assertEqual(receipt["types"], {self.a.id: "code", self.b.id: "reference"})
        write_json(self.folder / "pending.json", dict(game, replay=base64.b64encode(gzip.compress(b"other")).decode()))
        with self.assertRaisesRegex(BenchmarkError, "Conflicting"):
            autoplay.publish(site, self.folder, self.cache)
        self.assertEqual(len(site.sent), 1)

    def test_another_game_occupies_the_same_seats_and_map(self):
        game_file(self.folder, self.game)
        self.site.games["another-game"] = dict(play.read_json(self.folder / "pending.json"), name="another-game")
        with self.assertRaisesRegex(BenchmarkError, "already occupies"):
            autoplay.publish(self.site, self.folder, self.cache)
        self.assertEqual(self.site.sent, [])
        self.assertTrue((self.folder / "pending.json").exists())

    def test_preview_is_read_only_then_two_games_use_live_ratings_and_swapped_seats(self):
        args = SimpleNamespace(status=False, stop=False, dry_run=True, sync=False,
                               code_only=True, max_plan=80, max_games=2, port=0)
        played = []

        def run(match, directory, builds, limit, stopping, report, deliver):
            played.append(match)
            game_file(directory, match, winner=1 if len(played) == 1 else 0)
            return deliver(directory)

        with mock.patch.object(rated, "site", return_value=self.site), \
                mock.patch.object(autoplay, "available", return_value=(dict.fromkeys(self.site.rows), {})), \
                mock.patch.object(automatch, "run", side_effect=run):
            autoplay.command(args)
            self.assertFalse(played or self.site.sent or list(self.run.iterdir()))
            self.assertIn("Undertow (Code) 1800", self.output.getvalue())
            args.dry_run = False
            autoplay.command(args)
        first, second = played
        self.assertEqual(second.ids, first.ids[::-1])
        self.assertEqual(second.seed, first.seed)
        self.assertLess(second.seats[0].elo, second.seats[1].elo)
        self.assertEqual(second.meetings, 1)
        state = play.read_json(self.run / "status.json")
        self.assertFalse(state["running"])
        self.assertEqual((state["games"], state["draws"], state["rounds"]), (2, 1, 8))
        self.assertEqual(state["players"][first.ids[0]]["wins"], 1)
        self.assertEqual([s["type"] for s in state["watch"]["seats"]], ["code", "code"])
        self.assertIn("Undertow (Code)", autoplay.summary(state))
        self.assertIn("Riptide (Code)", state["result"])
        self.assertEqual(self.site.rows["undertow"]["name"], "Undertow")
        self.assertEqual(len(self.site.sent), 2)
        self.assertIn("->", self.output.getvalue())
        autoplay.control(self.run, False)
        self.assertIn("Last replay:", self.output.getvalue())

    def test_prefer_neon_respects_reservations_and_retries_after_a_fallback_game(self):
        neon = Player("gemini-4-neon-agy-hand", "Neon", "reasoning-eval", 700, 110)
        site = Site(self.a, self.b, neon)
        pool = dict.fromkeys(site.rows)
        pool[neon.id] = dict(agent=None, provider="agy", model="gemini-4-neon", effort="medium")
        attempts = []

        def run(match, directory, builds, limit, stopping, report, deliver):
            attempts.append(neon.id in match.ids)
            if len(attempts) == 1:
                raise automatch.Unavailable(neon, "at plan cap")
            game_file(directory, match)
            return deliver(directory)

        command = ["benchmark.py", "autoplay", "--prefer", "neon", "--no-viewer", "--games", "2"]
        with mock.patch.object(rated, "site", return_value=site), \
                mock.patch.object(autoplay, "available", return_value=(pool, {})), \
                mock.patch.object(automatch, "run", side_effect=run):
            with rated.hold(neon.id), mock.patch.object(sys, "argv", command + ["--dry-run"]):
                cli.main()
                self.assertIn("Neon is unavailable", self.output.getvalue())
                self.assertFalse(attempts or site.sent)
            with mock.patch.object(sys, "argv", command):
                cli.main()
        self.assertEqual(attempts, [True, False, True])
        self.assertEqual(len(site.sent), 2)

    def test_unavailable_player_does_not_consume_game_limit(self):
        c = player("fathom")
        site = Site(self.a, self.b, c)
        args = SimpleNamespace(sync=False, code_only=True, max_plan=80, max_games=1)
        skipped = []

        def run(match, directory, builds, limit, stopping, report, deliver):
            if not skipped:
                skipped.append(match.ids[0])
                raise automatch.Unavailable(match.seats[0], "busy")
            self.assertNotIn(skipped[0], match.ids)
            game_file(directory, match)
            return deliver(directory)

        with mock.patch.object(autoplay, "available", return_value=(dict.fromkeys(site.rows), {})), \
                mock.patch.object(automatch, "run", side_effect=run):
            autoplay.Session(self.run, site).play(args)
        self.assertEqual(len(site.sent), 1)

    def test_stop_waits_for_confirmation_and_does_not_affect_next_run(self):
        session = autoplay.Session(self.run, self.site)
        args = SimpleNamespace(sync=False, code_only=True, max_plan=80, max_games=None)
        def run(match, directory, builds, limit, stopping, report, deliver):
            self.assertFalse(stopping())
            autoplay.control(self.run, True)
            self.assertTrue(stopping())
            game_file(directory, match)
            return deliver(directory)
        with rated.hold("autoplay"), mock.patch.object(automatch, "run", side_effect=run) as match, \
                mock.patch.object(autoplay, "available", return_value=(dict.fromkeys(self.site.rows), {})):
            session.play(args)
            self.assertEqual(match.call_count, 1)
        self.assertEqual(len(self.site.sent), 1)
        self.assertFalse(autoplay.Session(self.run, self.site).stop.exists())
        self.assertIn("1 rated", autoplay.summary(session.state))

    def test_plan_cap_prevents_start(self):
        self.a.profile = dict(agent=None, model="gpt-6-luna", effort="high", provider="codex")
        room = Room.fresh(used={1: 80})("islets", "gpt-6-luna", "high").open()
        with mock.patch.object(automatch, "model_setup", return_value=(None, None)), \
                mock.patch.object(play, "room_for", return_value=room), mock.patch.object(play, "runner"), \
                self.assertRaisesRegex(automatch.Unavailable, "80%"):
            automatch.run(self.game, self.folder, {}, 80, lambda: False, print, None)
        self.assertFalse(self.folder.exists())
        self.assertIn(room.container, Room.closed)

    @unittest.skipUnless(runner_built(), "needs the release runner")
    def test_both_agent_journals_one_real_verified_replay_then_reviews(self):
        agents = []
        for name in ("east", "west"):
            directory = self.root / "agents" / name
            directory.mkdir(parents=True)
            write_json(directory / "workspace.json", {})
            agents.append(Player("agent-" + name, name, "agent", 1500, 100,
                                 dict(agent=name, model="gpt-6-luna", provider="codex", effort="high")))
        match = Match(tuple(agents), 2**31 - 1, 0, 1)
        site = Site(*agents)
        session = autoplay.Session(self.run, site)
        original = play.player_command
        def scripted(path):
            settings = play.read_json(path)
            settings.update(provider="scripted", model="scripted", effort=None)
            for key in ("container", "code_container"):
                settings.pop(key, None)
            write_json(path, settings)
            return original(path)
        def review(args, setup, record, last):
            self.assertTrue(site.games)
            return dict(status="complete")
        room = Room.fresh()
        with mock.patch.object(play, "player_command", scripted), mock.patch.object(sandbox, "Docker") as box, \
                mock.patch.object(play, "room_for", side_effect=lambda *_: room("islets", "x", "high").open()), \
                mock.patch.object(minute, "bot_timeouts", return_value={(1, 1)}), \
                mock.patch.object(automatch.reflection, "reflect", side_effect=review) as reviews:
            box.return_value.preflight.return_value = {"id": "test"}
            box.return_value.offline.return_value = "offline"
            automatch.run(match, self.folder, {}, 80, lambda: False, session.report, session.deliver)
        self.assertEqual(reviews.call_count, 2)
        self.assertEqual(len(rated.counted(minute.GROUP)), 2)
        self.assertEqual(len(site.games), 1)
        self.assertEqual(len(site.sent[0]["players"]), 2)
        self.assertFalse(list(minute.publications(self.root, set())))
        raw = site.call("/api/arena/replays/" + match.name, raw=True)
        self.assertNotIn(b"settings.json", raw)
        self.assertTrue(minute.clocks(json.loads(raw.splitlines()[0])))
        turns = [r for r in map(json.loads, raw.splitlines()) if r.get("bot_timeout")]
        self.assertEqual([(r["player"], r["round"]) for r in turns], [(1, 1)])
        self.assertNotIn("timeout", turns[0])
