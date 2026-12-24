"""Autoplay tests use only temporary workspaces, a local referee and a stand-in site."""

import base64
import gzip
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bench import automatch, autoplay, matchmaker, minute, play, rated, sandbox
from bench.matchmaker import Match, Player
from bench.run import write_json
from bench.sandbox import BenchmarkError
from bench.test_play import entered, runner_built
from bench.test_rated import Room


def player(key, elo=1800, sd=100, kind="code"):
    return Player(key, key.capitalize(), kind, elo, sd)


class Selection(unittest.TestCase):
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
        second, = matchmaker.choices([a, b], online, matchmaker.fixtures(online, [prior]))
        self.assertEqual(second.seed, 8412)
        self.assertNotEqual(first.name, second.name)

    def test_only_runnable_registered_players(self):
        board = {k:dict(name=k, type=v, rating=1200) for k, v in [
            ("undertow", "code"), ("riptide", "code"), ("upload-v2", "code"), ("supply", "reference"),
            ("agent-private", "agent"), ("agent-lake", "agent"), ("alice", "human"), ("other", "reasoning-eval")]}
        models = {"agent-lake": {"agent": "lake"}}
        available = matchmaker.players(board, models, {"undertow"})
        self.assertEqual([p.id for p in available], ["undertow", "agent-lake"])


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
                               code_only=True, max_plan=80, max_games=2)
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
        self.assertEqual(len(self.site.sent), 2)
        self.assertIn("->", self.output.getvalue())
        autoplay.control(self.run, False)
        self.assertIn("Last replay:", self.output.getvalue())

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
        match = Match(tuple(agents), 8411, 0, 1)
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
