"""Offline agents. No provider, account or container is contacted."""

import argparse
import base64
import contextlib
import gzip
import io
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

from bench import agent, combo, finish, manual, minute, play, play_store, rated, reflection
from bench.hand import bb
from bench.models import Call, Reply, Usage
from bench.player import Player
from bench.sandbox import BenchmarkError, ROOT
from bench.test_play import INIT, TURN_1, TURN_7, Model, Referee, end, entered, give, runner_built, say
from bench.test_rated import (FakeSite, Room, Runner, SITES_RATING, as_rated, finished, kept, replay_of,
                              site_files, through)


class Workspace(unittest.TestCase):
    def setUp(self):
        self.root = Path(entered(self, tempfile.TemporaryDirectory()))
        self.game = self.root / "match"
        self.game.mkdir()
        self.saved = self.root / "agents" / "star"
        self.saved.mkdir(parents=True)
        entered(self, mock.patch.object(agent, "ROOT", self.root))
        agent.prepare(self.root, self.game, "star", "islets-9")
        self.settings = dict(directory=str(self.game), agent="star", opponent="naval", code_container="offline",
                             limits=agent.LIMITS)

    def hand(self, turn=TURN_1):
        referee = Referee(INIT, turn)
        hand = agent.AgentHand(referee.read, referee.write, self.settings)
        hand.start()
        hand.begin_turn(referee.read())
        return hand, referee

    def test_files_are_saved_though_another_program_has_the_workspace_open(self):
        # Windows doesn't replace a file that is open, if only for an instant and to a virus scanner.
        hand, _ = self.hand()
        promoted = self.saved / "workspace.json"
        for held, act in ((self.game / "workspace.json",
                           lambda: self.assertEqual(hand.tool("write_file", {"name": "plan.md", "content": "raid"}), "Saved.")),
                          (promoted, lambda: agent.save(self.root, self.game, "star"))):
            held.touch()
            reader = open(held, encoding="utf-8")
            timer = threading.Timer(0.3, reader.close)
            timer.start()
            act()
            timer.join()
            self.assertEqual(json.loads(held.read_text(encoding="utf-8")), {"plan.md": "raid"})
        self.assertEqual([path.name for path in self.root.rglob("*.tmp")], [])

    def test_turn_clock_keeps_orders_and_closes_the_turn_during_a_blocked_reply(self):
        ref = Referee(INIT, TURN_1.replace("1920000", "500")).answer("OK 9")
        ref.then(TURN_1.replace("TURN 1", "TURN 2")).then("GAMEOVER 1 army")
        ended = threading.Event()

        def write(line):
            ref.write(line)
            if line == "END 1":
                ended.set()

        class Slow(Model):
            def ask(self, max_tokens):
                if len(self.asked) == 1 and not ended.wait(3):
                    raise AssertionError("the referee is still waiting for END")
                return super().ask(max_tokens)

        model = Slow(say(give("build 0 I")), say(give("build 0 W"), end("too late")), say(end("safe")))
        settings = dict(self.settings, turn_clock=True, limits=dict(agent.LIMITS, seconds=60))
        player = Player(settings, ref.read, write, model)
        player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(ref.sent, ["READY", "B 0 I", "END 1", "END 2"])
        self.assertEqual(player.notes, "safe")
        self.assertEqual(player.totals["ended"], {"time": 1, "player": 1})
        self.assertIn("60 seconds per turn", model.begun[0])
        self.assertIn("seconds remaining", model.reports[0])
        self.assertIn("seconds remaining", model.told[0][1])
        self.assertIn("built infantry 9", model.reports[1])
        self.assertNotIn("too late", model.reports[1])

    def test_banked_prompt_and_countdown_use_the_referees_actual_grant(self):
        ref = Referee(INIT, TURN_1.replace("1920000 0", "74000 14000")).then("GAMEOVER 1 army")
        bank = dict(time_bank_ms=60000, time_increment_ms=60000, time_bank_cap_ms=120000, time_keep_pct=50)
        settings = dict(self.settings, turn_clock=True, bank=bank, limits=dict(agent.LIMITS, seconds=180))
        model = Model(say(end()))
        player = Player(settings, ref.read, ref.write, model)
        player.play()
        self.assertIsNone(player.stopped)
        self.assertIn("60 fresh seconds", model.begun[0])
        self.assertIn("50%", model.begun[0])
        self.assertNotIn("180 seconds per turn", model.begun[0])
        self.assertIn("14.0 seconds", model.reports[0])
        self.assertRegex(model.reports[0], r"\[73\.\d seconds remaining")
        turn = play.read_json(self.game / "turns.jsonl")
        self.assertEqual((turn["time_ms"], turn["bank_ms"]), (74000, 14000))

    def test_retries_tools_and_batches_share_one_deadline(self):
        ref = Referee(INIT, TURN_1).answer("OK 9").then("GAMEOVER 1 army")
        settings = dict(self.settings, turn_clock=True, limits=dict(agent.LIMITS, seconds=60))
        first = say(("run", dict(command="plan", play=False)))
        first.lost = 40
        model = Model(first, say(give("build 0 I", "move 1 to 2,1")))
        now = [0]

        def run(*args):
            self.assertLess(args[-1], 60)
            now[0] = 50
            return True, "ready"

        def write(line):
            ref.write(line)
            if line == "B 0 I":
                now[0] = 61

        with mock.patch("time.monotonic", lambda: now[0]), mock.patch.object(agent, "execute", run):
            player = Player(settings, ref.read, write, model)
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(ref.sent, ["READY", "B 0 I", "END 1"])
        self.assertEqual(player.hand.sent, 1)
        self.assertEqual(player.totals["ended"], {"time": 1})
        self.assertIn("9.5 seconds remaining", model.told[0][1])
        self.assertIn("call end_turn", model.told[0][1])

    def test_a_late_program_cannot_submit_its_orders(self):
        ref = Referee(INIT, TURN_1).then("GAMEOVER 1 army")
        model = Model(say(("run", dict(command="plan", play=True)), end("late")))
        settings = dict(self.settings, turn_clock=True, limits=dict(agent.LIMITS, seconds=60))
        now = [0]

        def run(*args):
            now[0] = 59.8
            return True, '["build 0 I"]'

        with mock.patch("time.monotonic", lambda: now[0]), mock.patch.object(agent, "execute", run):
            player = Player(settings, ref.read, ref.write, model)
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(ref.sent, ["READY", "END 1"])
        self.assertEqual(player.notes, "")
        self.assertEqual(player.totals["ended"], {"time": 1})

    def test_agent_writes_runs_and_plays_through_the_referee(self):
        ref = Referee(INIT, TURN_1).answer("OK 9").then("GAMEOVER 1 army")
        model = mock.Mock(spec=["begin", "turn", "ask", "tell"])
        model.ask.side_effect = [
            Reply([Call("a", "write_file", {"name": "strategy.md", "content": "Protect the port."}),
                   Call("b", "write_file", {"name": "plan.py", "content": "print('[\"build 0 I\"]')"})]),
            Reply([Call("c", "run", {"command": "python plan.py", "play": True})]),
            Reply([Call("d", "end_turn", {"notes": "Sail next turn."})]),
        ]
        player = Player(self.settings, ref.read, ref.write, model)
        with mock.patch.object(agent, "execute", return_value=(True, '["build 0 I"]')) as execute:
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(ref.sent, ["READY", "B 0 I", "END 1"])
        self.assertIn("built infantry 9", model.tell.call_args.args[0][0][1])
        briefing, tools = model.begin.call_args.args
        self.assertIn("Agent play", briefing)
        self.assertNotIn("You don't remember earlier turns", briefing)
        self.assertTrue({"orders", "run", "history", "replay", "write_file"} <= {t["name"] for t in tools})
        for t in tools:
            schema = t["parameters"]
            self.assertEqual(schema["required"], list(schema["properties"]))
            self.assertFalse(schema["additionalProperties"])
        container, command, files, state, seconds = execute.call_args.args
        self.assertEqual((container, command, seconds), ("offline", "python plan.py", 60))
        self.assertIn("plan.py", files)
        self.assertNotIn("checkpoint", json.dumps(state))
        self.assertEqual(state["cities"][1]["bread"], 0)
        self.assertIsNone(state["cities"][3]["bread"])
        self.assertIsNone(state["sites"][1]["wheat"])
        self.assertEqual([u["id"] for u in state["units"]], [1, 2, 3, 4])
        self.assertFalse((self.saved / "workspace.json").exists())
        signature = agent.save(self.root, self.game, "star")
        self.assertEqual(signature, agent.prepare(self.root, self.game, "star", "islets-9"))
        next_game, _ = self.hand()
        self.assertIn("Protect the port.", next_game.report())
        self.assertEqual(next_game.tool("read_file", {"name": "plan.py", "offset": 0}), files["plan.py"])

    def test_long_strategies_show_how_to_read_the_rest(self):
        hand, _ = self.hand()
        notes = "a" * agent.STRATEGY_CHARS
        hand.tool("write_file", {"name": "strategy.md", "content": notes})
        self.assertTrue(hand.report().endswith(notes))
        hand.tool("write_file", {"name": "strategy.md", "content": notes + "Next page"})
        report = hand.report()
        self.assertIn(f"read_file with offset {len(notes)}", report)
        self.assertNotIn("Next page", report)
        self.assertEqual(hand.tool("read_file", {"name": "strategy.md", "offset": len(notes)}), "Next page")

    def test_one_handoff_plays_the_rest_of_the_game_without_a_model(self):
        ref = Referee(INIT, TURN_1).then(TURN_1.replace("TURN 1", "TURN 2")).then(
            TURN_1.replace("TURN 1", "TURN 3")).then("GAMEOVER 1 army")
        ref.answer("OK 9").answer("OK 10")
        model = mock.Mock(spec=["begin", "turn", "ask", "tell", "rest"])
        model.ask.side_effect = [Reply([Call("end", "end_turn", {"notes": "Assault", "quick_finish": True})])]
        player = Player(dict(self.settings, quick_finish=True), ref.read, ref.write, model)
        batches = [(True, '["build 0 I"]'), (True, "[]")] * 2
        with mock.patch.object(agent, "execute", side_effect=batches) as execute:
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(ref.sent, ["READY", "END 1", "B 0 I", "END 2", "B 0 I", "END 3"])
        self.assertEqual([c.args[3]["round"] for c in execute.call_args_list], [2, 2, 3, 3])
        self.assertEqual(execute.call_args.args[:2], ("offline", "python3 finish.py"))
        self.assertIn("finish.py", execute.call_args.args[2])
        model.turn.assert_called_once()
        model.ask.assert_called_once()
        model.tell.assert_not_called()
        model.rest.assert_called_once()
        end = next(t for t in model.begin.call_args.args[1] if t["name"] == "end_turn")
        self.assertIn("quick_finish", end["parameters"]["required"])
        turns = list(map(json.loads, (self.game / "turns.jsonl").read_bytes().splitlines()))
        self.assertEqual([t["quick_finish"] for t in turns], [False, True, True])
        self.assertEqual([t["replies"] for t in turns], [1, 0, 0])
        for turn in turns[1:]:
            self.assertEqual(turn["ended"], "code")
            self.assertFalse(any(turn["usage"].values()))

    def test_unusable_script_gives_control_back_before_wasting_the_turn(self):
        for result in [(False, "timeout"), (True, "null"), (True, "[]"), (True, "invalid"), (True, '["bogus"]')]:
            with self.subTest(result=result):
                ref = Referee(INIT, TURN_1).then(TURN_1.replace("TURN 1", "TURN 2")).then("GAMEOVER 1 army")
                model = mock.Mock(spec=["begin", "turn", "ask"])
                model.ask.side_effect = [Reply([Call("e", "end_turn", dict(notes="Hold", quick_finish=q))])
                                         for q in (True, False)]
                player = Player(dict(self.settings, quick_finish=True), ref.read, ref.write, model)
                with mock.patch.object(agent, "execute", return_value=result):
                    player.play()
                self.assertIsNone(player.stopped)
                self.assertIn("Resuming after quick finish", model.turn.call_args.args[0])
                self.assertIn("Hold", model.turn.call_args.args[0])
                self.assertEqual(model.ask.call_count, 2)

    def test_quick_finish_stall_returns_control_and_keeps_completed_orders(self):
        ref = Referee(INIT, TURN_1).then(TURN_1.replace("TURN 1", "TURN 2")).then(
            TURN_1.replace("TURN 1", "TURN 3")).then("GAMEOVER 1 army")
        ref.answer("OK 9")
        model = mock.Mock(spec=["begin", "turn", "ask"])
        model.ask.side_effect = [Reply([Call("e", "end_turn", dict(notes="Hold", quick_finish=q))])
                                 for q in (True, False)]
        player = Player(dict(self.settings, quick_finish=True), ref.read, ref.write, model)
        with mock.patch.object(agent, "execute", side_effect=[(True, '["build 0 I"]'), (False, "timeout")]):
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(ref.sent, ["READY", "END 1", "B 0 I", "END 2", "END 3"])
        turns = list(map(json.loads, (self.game / "turns.jsonl").read_bytes().splitlines()))
        self.assertEqual([t["replies"] for t in turns], [1, 0, 1])
        self.assertIn("timed out", turns[-1]["resume"])
        self.assertIn("built infantry 9", model.turn.call_args.args[0])

    def test_starter_uses_the_kit_to_take_the_last_city(self):
        view = self.hand()[0].position()
        bot = finish.position(bb, view)
        self.assertIsNone(finish.orders(bot, bb.distance))  # No units on the far island.
        unit = bot.state.units[1]
        unit.q, unit.r = 6, 1
        self.assertEqual(finish.orders(bot, bb.distance), ["move 1 to 5,2"])
        unit.q, unit.r = 5, 2
        self.assertEqual(finish.orders(bot, bb.distance), ["capture 1"])

    def test_reviewed_finish_script_survives_and_reacts_to_new_sightings(self):
        (self.game / "workspace.json").write_text(json.dumps({"finish.py": "# improved"}))
        self.settings["quick_finish"] = True
        hand, ref = self.hand(TURN_7)
        self.assertEqual(hand.files["finish.py"], "# improved")
        hand.finish_next({"quick_finish": True})
        ref.answer("SEE 12 2 K 0 4 80 0 0 0 0 33", "PART -1 4 ambush")
        with mock.patch.object(agent, "execute", side_effect=[
                (True, '["move 3 to 1,4", "build 0 I"]'), (True, '[]')]) as run:
            hand.finish_turn()
        self.assertEqual(len(ref.sent), 1)
        self.assertIn(12, [u["id"] for u in run.call_args.args[3]["units"]])

    def test_quick_finish_is_optional_and_losing_a_city_cancels_it(self):
        hand, _ = self.hand()
        self.assertNotIn("quick_finish", json.dumps(hand.tools(2000)))
        self.settings["quick_finish"] = True
        hand, ref = self.hand()
        hand.finish_next({"quick_finish": True})
        ref.lines.extend(TURN_1.replace("CITY 0 1", "CITY 0 2").splitlines())
        hand.begin_turn(ref.read())
        self.assertFalse(hand.quick)

    def test_stalled_assault_has_a_bound(self):
        self.settings["quick_finish"] = True
        hand, ref = self.hand()
        hand.finish_next({"quick_finish": True})
        for n in range(2, 8):
            ref.lines.extend(TURN_1.replace("TURN 1", f"TURN {n}").splitlines())
            hand.begin_turn(ref.read())
            self.assertEqual(hand.quick, n < 7)
        self.assertIn("without capture progress", hand.resume)

    def test_program_pauses_when_the_board_changes(self):
        hand, ref = self.hand(TURN_7)
        ref.answer("SEE 12 2 K 0 4 80 0 0 0 0 33", "PART -1 4 ambush")
        with mock.patch.object(agent, "execute", return_value=(True, '["move 3 to 1,4", "build 0 I"]')):
            result = hand.tool("run", {"command": "try", "play": True})
        self.assertIn("Paused", result)
        self.assertIn("cavalry 12", result)
        self.assertEqual(len(ref.sent), 1)
        self.assertIn(12, [u["id"] for u in hand.position()["units"]])

    def test_program_cannot_name_a_host_file_or_play_unless_requested(self):
        hand, ref = self.hand()
        for name in ("../play.json", "/tmp/p", r"C:\p", "state.json", "", "."):
            self.assertNotEqual(hand.tool("write_file", {"name": name, "content": "x"}), "Saved.")
        self.assertEqual(hand.files, {})
        with mock.patch.object(agent, "execute", side_effect=[(True, '["build 0 I"]'), (True, "broken"),
                                                             (False, '["build 0 I"]')]):
            for play_it in (False, True, True):
                hand.tool("run", {"command": "calc", "play": play_it})
        self.assertEqual(ref.sent, [])
        hand.container = None
        with mock.patch.object(agent, "execute") as run:
            hand.tool("run", {"command": "anything", "play": True})
            run.assert_not_called()

    def test_history_only_uses_completed_matches_and_omits_private_fields(self):
        for index, extra in enumerate(({}, {"agent": "someone-else"}, {"finished": None}, {"void": "crash"})):
            path = self.root / f"old-{index}"
            path.mkdir()
            record = finished("agent-star", "naval", 1, **{"agent": "star", **extra})
            (path / "play.json").write_text(json.dumps(record))
            replay = [{"type": "header", "setup": ["MAP 8 6"], "command": "secret"},
                      {"type": "turn", "player": 1, "round": 1, "orders": ["B 0 I"], "stderr": "secret"},
                      {"type": "result", "winner": 1}]
            (path / "replay.bbr").write_text("\n".join(map(json.dumps, replay)))
        agent.prepare(self.root, self.game, "star", "islets-9")
        hand, _ = self.hand()
        only, = json.loads(hand.tool("history", {"bot": "naval", "offset": 0}))
        self.assertNotIn("path", only)
        self.assertIn("agent-star", hand.report())
        self.assertNotIn("old-0", hand.report())
        self.assertEqual(hand.replay(0, 0), '["MAP 8 6"]')
        self.assertEqual(json.loads(hand.replay(0, 1)), [{"player": 1, "round": 1, "orders": ["B 0 I"]}])
        self.assertEqual(hand.replay(-1, 1), "Unknown history game.")
        (self.root / "old-0" / "replay.bbr").write_text('{"type":"turn"}')
        self.assertEqual(hand.replay(0, 1), "No completed replay.")

    def test_arena_archive_only_lists_replays_inside_the_season(self):
        season = self.root / "arena/islets-9"
        replay = season / "games/game/replay.bbr"
        replay.parent.mkdir(parents=True)
        replay.write_text('{"setup":["MAP 8 6"]}\n{"type":"result"}\n')
        (season.parent / "outside.bbr").write_bytes(replay.read_bytes())
        paths = ("../outside.bbr", "missing.bbr", "games/game/replay.bbr")
        log = [json.dumps(dict(p1="naval", p2="trident", seed=1, winner=2, replay=path)) for path in paths]
        (season / "games.jsonl").write_text("\n".join(log) + '\n{"incomplete"')
        agent.prepare(self.root, self.game, "star", "islets-9")
        hand, _ = self.hand()
        game, = hand.history("trident", 0, 20)
        self.assertFalse(game["own"])
        self.assertEqual(hand.replay(game["game"], 0), '["MAP 8 6"]')

    def test_only_offline_container_receives_programs(self):
        def capture(command, **args):
            self.assertEqual(command[:8], ["docker", "exec", "-i", "analysis", "timeout", "-k", "1", "15"])
            self.assertEqual(json.loads(args["input_text"])["files"], {"calc.py": "print(7)"})
            self.assertEqual(args["max_output"], agent.MAX_OUTPUT)
            args["stdout"].write_text("7\n")
            args["stderr"].write_text("")
            return mock.Mock(stop=None, returncode=0)
        with mock.patch.object(agent, "run_process", capture):
            self.assertEqual(agent.execute("analysis", "python calc.py", {"calc.py": "print(7)"}, {}, 15),
                             (True, "7\n"))


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        self.root = site_files(self.tmp / "root")
        self.plays = self.tmp / "plays"
        for module in (combo, rated, agent):
            entered(self, mock.patch.object(module, "ROOT", self.root))
        entered(self, mock.patch.object(play, "PLAYS", self.plays))
        entered(self, mock.patch.object(rated, "here", as_rated))
        self.parser = argparse.ArgumentParser()
        combo.commands(self.parser)

    def command(self, *argv):
        args = self.parser.parse_args(argv)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            args.run(args)
        return out.getvalue()


class PrivateStorage(Commands):
    def test_link_is_relative_to_checkout_and_never_falls_back_when_broken(self):
        self.assertIsNone(play_store.linked_plays(self.root))
        link = self.root / ".bitbath-results"
        link.write_text("../private results\n", encoding="utf-8-sig")
        with self.assertRaisesRegex(ValueError, "results checkout"):
            play_store.linked_plays(self.root)
        archive = self.tmp / "private results/plays"
        archive.mkdir(parents=True)
        self.assertEqual(play_store.linked_plays(self.root), archive.resolve())
        (self.root / "plays").mkdir()
        link.write_text(".", encoding="utf-8")
        with self.assertRaises(ValueError):
            play_store.linked_plays(self.root)

    def test_viewer_serves_individual_replays_only_and_prefers_the_clean_copy(self):
        from scripts.serve import Handler

        entered(self, mock.patch.multiple(play_store, LINKED=self.plays, PLAYS=self.plays))
        live = play_store.live(self.plays) / "match"
        live.mkdir(parents=True)
        (live / "replay.bbr").write_bytes(b"live")
        (live / "settings.json").write_bytes(b"private")
        (self.root / ".bitbath-results").write_bytes(b"private")
        self.command("create", "star", "--model", "scripted")

        def request(url, method="GET"):
            sock = mock.Mock()
            sock.makefile.return_value = io.BytesIO(f"{method} {url} HTTP/1.0\r\n\r\n".encode())
            with contextlib.redirect_stderr(io.StringIO()):
                Handler(sock, ("127.0.0.1", 1234), mock.Mock(), directory=str(self.root))
            return b"".join(call.args[0] for call in sock.sendall.call_args_list)

        url = "/plays/match/replay.bbr"
        self.assertTrue(request(url).endswith(b"\r\n\r\nlive"))
        (self.plays / "match").mkdir()
        (self.plays / "match/replay.bbr").write_bytes(b"clean")
        self.assertTrue(request(url).endswith(b"\r\n\r\nclean"))
        for path in ("/.bitbath-results", "/plays/", "/plays/match/settings.json",
                     "/plays/agents/star/profile.json", "/plays/%2e%2e/replay.bbr"):
            for method in ("GET", "HEAD"):
                self.assertIn(b" 404 ", request(path, method).splitlines()[0])


class Manual(Commands):
    def setUp(self):
        super().setUp()
        web = self.tmp / "web"
        web.mkdir()
        (web / "bitbath_wasm.js").touch()
        entered(self, mock.patch.object(manual, "WEB", web))

    def test_bad_settings_fail_before_starting(self):
        self.command("create", "star", "--model", "scripted")
        for args in [("--increment", "0"), ("--bank", "121"), ("--bank", "-1"), ("--port", "65536"),
                     ("--max-plan", "80"), ("--seed", "-1")]:
            with self.assertRaises(BenchmarkError):
                self.command("human", "star", *args)

    def test_usage_cap_prevents_launch_and_releases_the_room(self):
        self.command("create", "star", "--account")
        room = mock.Mock(spent=None, limits={"weekly": {"window_minutes": 10080, "used_percent": 80}})
        with mock.patch.object(play, "runner"), mock.patch.object(play, "room_for", return_value=room), \
                mock.patch.object(play, "begin") as begin, self.assertRaisesRegex(BenchmarkError, "80% used"):
            self.command("human", "star", "--port", "0", "--max-plan", "80")
        begin.assert_not_called()
        room.close.assert_called_once()

    @unittest.skipUnless(runner_built(), "needs the release runner")
    def test_local_match_banks_time_and_only_releases_a_clean_replay_at_the_end(self):
        self.command("create", "star", "--model", "scripted")
        run = manual.run

        def exercise(server, setup, game):
            match = server.match
            api = "/api/matches/" + match.id
            replay = "/api/games/" + match.id + "/replay"
            self.assertNotIn("--time2", game.command)
            self.assertNotIn("--p1", game.command)
            self.assertNotIn("rated", game.record)
            game.command += ["--set", "round_limit=2"]

            def request(path, post=None, status=200, **headers):
                with contextlib.closing(HTTPConnection(*server.server_address, timeout=5)) as client:
                    if post is None:
                        client.request("GET", path, headers=headers)
                    else:
                        headers["Content-Type"] = "application/json"
                        client.request("POST", path, json.dumps(post), headers=headers)
                    response = client.getresponse()
                    data = response.read()
                    self.assertEqual(response.status, status, data[:100])
                    return data

            def wait_for(round_number):
                with match.changed:
                    self.assertTrue(match.changed.wait_for(lambda: match.result or (match.frame and
                        match.frame["board"]["player"] == 1 and match.frame["board"]["round"] == round_number), 10))

            with ThreadPoolExecutor(1) as pool:
                runner = pool.submit(run, server, setup, game)
                try:
                    wait_for(1)
                    state = json.loads(request(api))
                    self.assertTrue(state["game"]["yourTurn"])
                    self.assertEqual(state["game"]["clock"]["turnMs"], 120000)
                    self.assertEqual(set(state["board"]["vis"]), {"0", "1"})
                    self.assertEqual({u[1] for u in state["board"]["units"]}, {1})
                    self.assertEqual(state["board"]["bread"][1], 0)
                    self.assertEqual(state["board"]["cities"][1][4], 0)
                    self.assertNotIn(b"settings.json", request(api))
                    request(api + "?since=1", status=204)
                    request(api, status=403, Host="elsewhere.invalid")
                    request("/settings.json", status=404)
                    request(replay, status=404)
                    move = dict(revision=1, orders=["M 1 3"], endTurn=False, manual=True)
                    request(api + "/turns", move, 403, Origin="https://elsewhere.invalid")
                    request(api + "/turns", dict(move, orders=["M 3 0\nEND"]), 400)
                    reply = json.loads(request(api + "/turns", move))
                    self.assertEqual(reply["game"]["revision"], 2)
                    self.assertEqual(reply["board"], json.loads(request(api))["board"])
                    request(api + "/turns", move, 409)
                    request(api + "/undo", dict(revision=1, count=1), 409)
                    request(api + "/undo", dict(revision=2, count=2), 409)
                    back = json.loads(request(api + "/undo", dict(revision=2, count=1)))
                    self.assertEqual(back["board"], state["board"])
                    scout = json.loads(request(api + "/turns", dict(move, revision=3, orders=["M 3 4"])))
                    self.assertNotEqual(scout["board"]["vis"], state["board"]["vis"])
                    request(api + "/undo", dict(revision=4, count=1), 409)
                    request(api + "/turns", dict(revision=4, orders=[], endTurn=True))
                    wait_for(2)
                    state = json.loads(request(api))
                    self.assertTrue(state["game"]["yourTurn"])
                    self.assertEqual(state["game"]["revision"], 6)
                    report = state["report"]
                    self.assertEqual(report["before"], [u for u in scout["board"]["units"] if u[1] == 1])
                    self.assertEqual(report["after"], [u for u in state["board"]["units"] if u[1] == 1])
                    self.assertEqual(report["sight"], [[u[:5] for u in board["units"] if u[1] == 2]
                                                       for board in (scout["board"], state["board"])])
                    self.assertGreater(state["game"]["clock"]["bankMs"], 60000)
                    request(api + "/undo", dict(revision=6, count=1), 409)
                    request(api + "/turns", dict(revision=6, orders=[], endTurn=True))
                    record = runner.result(timeout=10)
                    self.assertIsNone(record["void"])
                    public = request(replay)
                    self.assertNotIn(b"settings.json", public)
                    turns = [t for t in map(json.loads, public.splitlines()) if t["type"] == "turn"]
                    self.assertEqual(turns[0]["orders"], ["M 3 4"])
                    self.assertEqual(turns[0]["time_ms"], 0)
                    self.assertEqual(turns[1]["time_ms"], 120000)
                    self.assertEqual(turns[3]["bank_ms"], 60000 + (60000 - turns[1]["used_ms"]) // 2)
                    self.assertEqual(state["game"]["clock"]["turnMs"], turns[3]["time_ms"])
                    path = self.tmp / "public.bbr"
                    path.write_bytes(public)
                    reflection.replay(setup.binary, path, "--text")
                    return record
                finally:
                    if not runner.done() and hasattr(match, "pipe"):
                        match.pipe.close()

        with mock.patch.object(manual, "run", exercise), mock.patch.object(manual, "REPLAY_SECONDS", 0):
            self.command("human", "star", "--port", "0", "--seed", "1019")


class Schedule(Commands):
    def test_minute_requires_rated_and_a_standard_pair_of_clocks(self):
        self.command("create", "star", "--model", "scripted")
        args = ("play", "star", "--league", "minute")
        with self.assertRaisesRegex(BenchmarkError, "needs --rated"):
            self.command(*args)
        for option in ("--turn-seconds", "--opponent-seconds", "--rounds"):
            with self.assertRaisesRegex(BenchmarkError, option):
                self.command(*args, "--rated", option, "30")
        for opponents in ("fathom,fathom", "unknown"):
            with self.assertRaisesRegex(BenchmarkError, "opponent"):
                self.command(*args, "--rated", "--against", opponents)
        self.assertEqual(minute.schedule(["trident", "fathom"], {("trident", 1, 8411)}, [8411]),
                         [("fathom", 1, 8411), ("trident", 2, 8411), ("fathom", 2, 8411)])

    @unittest.skipUnless(runner_built(), "needs the release runner")
    def test_minute_code_opponent_and_publish_hook(self):
        self.command("create", "star", "--model", "scripted")
        other = mock.Mock(bot={"sha256": "pinned"}, about={"kind": "code", "source": "pinned"},
                          command=play.opponent(play.tracks.load("islets"), "naval"))
        other.open.return_value = other
        site = FakeSite()
        with mock.patch.object(minute, "ratings", return_value={"fathom": 1776}), \
                mock.patch.object(minute, "CodeBot", return_value=other) as build, \
                mock.patch.object(rated, "site", return_value=site), \
                mock.patch.object(minute, "publish", wraps=minute.publish) as publish:
            self.command("play", "star", "--league", "minute", "--rated", "--against", "fathom",
                         "--max-games", "1", "--publish")
        build.assert_called_once_with("fathom")
        other.open.assert_called_once()
        other.close.assert_called_once()
        result, = rated.counted(minute.GROUP)
        self.assertEqual((result["rated"]["opponent_sha256"], result["rated"]["opponent_rating"]), ("pinned", 1776))
        self.assertEqual(publish.call_count, 2)  # backlog, then the finished game
        self.assertFalse(site.sent)  # test players never reach the public board

    @unittest.skipUnless(runner_built(), "needs the release runner")
    def test_minute_referee_both_seats_resume_and_clean_publication(self):
        self.command("create", "star", "--model", "scripted")
        args = ("play", "star", "--league", "minute", "--rated", "--against", "trident")
        with mock.patch.object(minute, "ratings", side_effect=[{"trident": 1735}, {"trident": 1740},
                                                               {"trident": 1800}]):
            self.command(*args, "--max-games", "1")
            self.command(*args)
            self.command(*args)
        records = rated.counted(minute.GROUP)
        self.assertEqual([(r["seed"], r["side"], r["rated"]["opponent_rating"]) for r in records],
                         [(8411, 1, 1735), (8411, 2, 1740)])
        self.assertFalse(rated.counted("islets-9-agent"))
        self.assertFalse(list(minute.publications(self.root, set())))
        scores = []
        for r in records:
            self.assertTrue(rated.uncounted(dict(r, turn_clock=False)))
            self.assertTrue(rated.uncounted(dict(r, opponent_turn_seconds=45)))
            self.assertTrue(rated.uncounted(dict(r, bank={"increment": 60})))
            scores.append((r["rated"]["opponent_rating"], rated.points(r)))
            # Exercise the publisher with a local fixture, without a provider.
            path = self.plays / r["id"] / "play.json"
            path.write_text(json.dumps(dict(r, provider="openai")), encoding="utf-8")
        site = FakeSite()
        with mock.patch.object(rated, "site", return_value=site):
            self.command("publish", "--league", "minute")
            self.command("publish", "--league", "minute")
        self.assertEqual(site.asked, ["/api/runner/games?league=minute"] * 2)
        (path, batch), = site.sent
        self.assertEqual((path, batch["league"]), ("/api/runner/games", "minute"))
        p, = batch["players"]
        self.assertEqual((p["name"], p["type"], p["rating"]), ("Star", "agent", rated.rating(scores, True)["rating"]))
        self.assertAlmostEqual(p["seconds"], sum(r["runner"]["think_ms"] for r in records) /
                               sum(r["runner"]["turns"] for r in records) / 1000)
        self.assertEqual([(g["p1"], g["p2"]) for g in batch["games"]],
                         [("agent-star", "trident"), ("trident", "agent-star")])
        for game in batch["games"]:
            rows = [json.loads(line) for line in gzip.decompress(base64.b64decode(game["replay"])).splitlines()]
            self.assertTrue(minute.clocks(rows[0]))
            self.assertTrue(all(not p["command"] for p in rows[0]["players"]))
            self.assertFalse(any(t.get("debug") or any(t.get("stderr", [])) or t.get("note") for t in rows))
        path = self.plays / records[0]["id"] / "replay.bbr"
        path.write_bytes(path.read_bytes().replace(b'"turn_ms":60000', b'"turn_ms":1000', 1))
        with self.assertRaisesRegex(BenchmarkError, "clocks"):
            minute.public_game(records[0], path, play.runner())

    def test_fixed_clocks_follow_the_seats_and_are_trial_only(self):
        self.command("create", "star", "--model", "scripted")
        for side in (1, 2):
            with mock.patch.object(play, "runner", return_value="runner"), \
                    mock.patch.object(play, "follow_game", return_value={}) as follow:
                self.command("play", "star", "--against", "trident", "--side", str(side),
                             "--turn-seconds", "60", "--opponent-seconds", "45")
            game = follow.call_args.args[2]
            self.assertTrue(play.read_json(game.directory / "settings.json")["turn_clock"])
            self.assertEqual(game.record["opponent_turn_seconds"], 45)
            self.assertEqual(game.record["limits"]["seconds"], 60)
            for seat, seconds in [(side, "60"), (3 - side, "45")]:
                self.assertEqual(game.command[game.command.index(f"--time{seat}") + 1], seconds)
        for flag in ("--turn-seconds", "--opponent-seconds"):
            with self.assertRaisesRegex(BenchmarkError, "trials only"):
                self.command("play", "star", "--rated", flag, "60")
            with self.assertRaisesRegex(BenchmarkError, "at least 1"):
                self.command("play", "star", "--against", "trident", flag, "0")

    def test_identification_budget_and_rated_rules(self):
        self.command("create", "star", "--account")
        with self.assertRaisesRegex(BenchmarkError, "already exists"):
            self.command("create", "star", "--model", "scripted")
        for name in ("..", "../other", "odd name", "space/child"):
            with self.assertRaises(BenchmarkError):
                self.command("create", name)
        with self.assertRaisesRegex(BenchmarkError, "max-plan"):
            self.command("play", "star", "--rated")
        with self.assertRaisesRegex(BenchmarkError, "requires --max-plan"):
            self.command("play", "star", "--rated", "--stop-at-max-plan")
        with self.assertRaisesRegex(BenchmarkError, "turn-seconds"):
            self.command("play", "star", "--rated", "--turn-seconds", "30", "--max-plan", "40")
        with self.assertRaisesRegex(BenchmarkError, "no rating"):
            self.command("play", "star", "--rated", "--max-plan", "30", "--against", "unknown")
        self.command("create", "other")
        with self.assertRaisesRegex(BenchmarkError, "max-cost"):
            self.command("play", "other", "--rated")
        for value in ("nan", "inf", "-1", "0"):
            with self.assertRaisesRegex(BenchmarkError, "hours"):
                self.command("play", "other", "--rated", "--hours", value)
        with self.assertRaisesRegex(BenchmarkError, "hours"):
            self.command("play", "other", "--hours", "1")

    def crossing_limit(self, *options):
        self.command("create", "star", "--account")
        runner = Runner({("trident", 1, 1001): 1}, used=43)

        def game_in_progress(game, stop):
            # Both initial checks report 39%. The game then goes past 40%
            # while the runner is still waiting for the player's next turn.
            (game.directory / "summary.json").write_text(json.dumps({"through": through(43, first=39)}))
            (game.directory / "workspace.json").write_text('{"strategy.md":"new plan"}')
            if stop.wait(0.4):
                return False
            return runner(game, stop)

        with mock.patch("bench.codex.Room", Room.fresh(used={1: 39, 2: 39})), \
                mock.patch("bench.sandbox.Docker") as docker, mock.patch.object(play, "runner", return_value="runner"), \
                mock.patch.object(rated, "LOOK", 0.01), mock.patch.object(rated, "run", game_in_progress):
            docker.return_value.preflight.return_value = {"id": "kit"}
            docker.return_value.offline.return_value = "offline"
            return self.command("play", "star", "--rated", "--against", "trident", "--max-plan", "40", *options)

    def test_usage_limit_by_default_finishes_counts_and_saves_the_current_game_only(self):
        output = self.crossing_limit()
        self.assertIn("43% used", output)
        game, = rated.records("islets-9-agent")
        self.assertEqual((game["side"], game["void"]), (1, None))
        row, = rated.standings(self.root, "islets", agents=True)["rows"]
        self.assertEqual(row["wins"], 1)
        self.assertEqual(play.read_json(self.plays / "agents/star/workspace.json"), {"strategy.md": "new plan"})
        review = play.read_json(self.plays / game["id"] / "reflection/summary.json")
        self.assertEqual((review["status"], review["replies"]), ("skipped", 0))
        self.assertEqual(Room.asked, 2)

    def test_interrupting_a_game_at_the_usage_limit_is_opt_in(self):
        with self.assertRaisesRegex(BenchmarkError, "games that were going don't count"):
            self.crossing_limit("--stop-at-max-plan")
        game, = rated.records("islets-9-agent")
        self.assertIn("43% used", game["void"])
        self.assertEqual(rated.counted("islets-9-agent"), [])
        self.assertFalse((self.plays / "agents/star/workspace.json").exists())

    def test_rated_pair_resumes_and_is_published_separately(self):
        self.command("create", "star")
        runner = Runner({("trident", 1, 1001): 1, ("trident", 2, 1001): 0.5})
        with mock.patch("bench.sandbox.Docker") as docker, mock.patch.object(play, "runner", return_value="runner"), \
                mock.patch.object(play, "provider_key", return_value="fake"), \
                mock.patch.object(play.OpenAI, "check", return_value=Usage()), \
                mock.patch.object(rated, "run", runner):
            docker.return_value.preflight.return_value = {"id": "kit"}
            docker.return_value.offline.return_value = "offline"
            args = ("play", "star", "--rated", "--against", "trident", "--max-cost", "20", "--no-reflect")
            self.command(*args, "--max-games", "1")
            self.command(*args)
            self.command(*args)
        self.assertEqual(runner.played, [("trident", 1, 1001), ("trident", 2, 1001)])
        self.assertEqual(docker.return_value.close.call_count, 2)
        for (bot, side, seed), cmd in runner.commands.items():
            self.assertIn(f"--time{side}", cmd)
            self.assertNotIn(f"--time{3-side}", cmd)
        table = rated.standings(self.root, "islets", agents=True)
        self.assertEqual(table["season"], "islets-9-agent")
        row, = table["rows"]
        self.assertEqual((row["player"], row["wins"], row["draws"]), ("agent-star", 1, 1))
        self.assertEqual(row["rating"], rated.rating([(1735, 1), (1735, 0.5)])["rating"])
        self.assertEqual(rated.standings(self.root, "islets")["rows"], [])
        self.assertNotIn("fake", (self.root / "web/islets-agent-standings.js").read_text())
        site = FakeSite()
        with mock.patch.object(rated, "site", return_value=site):
            self.command("publish")
        batch = site.sent[0][1]
        self.assertEqual((batch["season"], len(batch["games"])), ("islets-9-agent", 2))
        replay = gzip.decompress(base64.b64decode(batch["games"][0]["replay"]))
        self.assertNotIn(b"settings.json", replay)
        self.assertIn(b"agent-star", replay)

    def test_unfinished_wrong_mode_and_repeated_games_are_excluded(self):
        base = finished("agent-star", "naval", 1, agent="star", season="islets-9-agent", limits=agent.LIMITS)
        for changes in ({"void": "gave up"}, {"finished": None}, {"agent": None}, {"round_limit": 5},
                        {"limits": rated.LIMITS}, {"agent": "someone-else"}):
            kept({**base, **changes})
        kept(dict(base))
        kept(dict(base))
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)

    def test_direct_challenge_of_a_guest_outside_the_schedule(self):
        kept(finished("agent-star", "a-guest", 1, agent="star", season="islets-9-agent", limits=agent.LIMITS))
        row, = rated.standings(self.root, "islets", agents=True)["rows"]
        self.assertEqual(row["rating"], rated.rating([(1500, 1)])["rating"])
        self.assertNotIn("a-guest", rated.leaderboard(self.root, "islets")[1])

    def test_a_void_game_cannot_overwrite_an_agents_work(self):
        self.command("create", "star", "--model", "scripted")
        saved = self.plays / "agents/star/workspace.json"
        saved.write_text('{"strategy.md":"previous notes"}')

        def stopped(game, stop):
            path = game.directory / "workspace.json"
            self.assertEqual(path.read_bytes(), saved.read_bytes())
            path.write_text('{"strategy.md":"unfinished notes"}')
            return Runner({("naval", 1, 1001): "void"})(game, stop)

        with mock.patch.object(play, "runner", return_value="runner"), mock.patch.object(rated, "run", stopped):
            self.command("play", "star", "--rated", "--against", "naval", "--max-games", "1")
        self.assertEqual(json.loads(saved.read_text()), {"strategy.md": "previous notes"})
        self.assertEqual(rated.counted("islets-9-agent"), [])

    @unittest.skipUnless(shutil.which("node"), "needs Node for the site's rating model")
    def test_learning_agents_follow_the_sites_deviation_floor(self):
        games = [(1200, i % 2) for i in range(60)] + [(1300, 1)] * 8
        data = subprocess.check_output(["node", "--input-type=module", "-", str(ROOT / "site/rating-model.mjs"),
                                        json.dumps([games])], input=SITES_RATING, text=True)
        expected, = json.loads(data)
        actual = rated.rating(games, adaptive=True)
        self.assertEqual((actual["rating"], actual["interval"], actual["deviation"]),
                         (expected["elo"], expected["interval"], expected["deviation"]))
        self.assertGreater(actual["rating"], rated.rating(games)["rating"])

    @unittest.skipUnless(runner_built(), "needs the release runner")
    def test_scripted_real_match_is_replayable_but_never_exported(self):
        self.command("create", "smoke", "--model", "scripted")
        self.command("play", "smoke", "--rated", "--against", "trident", "--max-games", "1")
        record, = rated.counted("islets-9-agent")
        self.assertEqual(record["agent"], "smoke")
        raw, stripped = self.plays / record["id"] / "replay.bbr", self.tmp / "stripped.bbr"
        public = rated.public(raw.read_bytes(), ["agent-smoke", "trident"], agents=True)
        self.assertNotIn(b"settings.json", public)
        for line in public.splitlines():
            event = json.loads(line)
            self.assertFalse(any(event.get("stderr", [])))
            self.assertNotIn("debug", event)
        stripped.write_bytes(public)
        for replay in (raw, stripped):
            subprocess.run([str(play.runner()), "replay", str(replay)], check=True, capture_output=True)
        self.assertFalse((raw.parent / "reflection").exists())
        for side in (1, 2):
            messages = reflection.replay(play.runner(), raw, "--views", str(side))
            views, _ = reflection.positions(messages)
            self.assertEqual(list(views), [t["round"] for t in map(json.loads, public.splitlines())
                                          if t["type"] == "turn" and t["player"] == side])
            first = views[1]
            self.assertEqual(first["player"], side)
            self.assertEqual({unit["owner"] for unit in first["units"]}, {side})
            self.assertIsNone(next(c for c in first["cities"] if c["owner"] != side and c["owner"])["bread"])
        self.assertEqual(rated.standings(self.root, "islets", agents=True)["rows"], [])


class Reflection(Commands):
    def setUp(self):
        super().setUp()
        self.runner = Runner()
        entered(self, mock.patch.object(rated, "run", self.runner))
        entered(self, mock.patch.object(play, "runner", return_value="runner"))
        entered(self, mock.patch.object(play, "provider_key", return_value="fake"))
        entered(self, mock.patch.object(play.OpenAI, "check", return_value=Usage()))
        docker = entered(self, mock.patch("bench.sandbox.Docker")).return_value
        docker.__enter__.return_value = docker
        docker.preflight.return_value = {"id": "kit"}
        docker.offline.return_value = "offline"
        self.make = entered(self, mock.patch("bench.models.make"))
        self.model = self.make.return_value
        self.model.record.return_value = through(22)
        self.run = entered(self, mock.patch.object(agent, "execute", return_value=(True, "ok")))
        self.replay = entered(self, mock.patch.object(reflection, "replay", side_effect=self.read))
        self.saved = self.plays / "agents/star/workspace.json"
        self.args = ("play", "star", "--against", "trident", "--rated")
        self.api = (*self.args, "--max-games", "1", "--max-cost", "10")
        self.notes = Call("a", "write_file", {"name": "strategy.md", "content": "Keep scouts alive."})
        self.code = Call("b", "write_file", {"name": "ops.py", "content": "print(1)"})
        self.test = Call("c", "run", {"command": "python ops.py", "round": 1})
        self.finish = Call("d", "finish_review", {"summary": "Tested scouting on round 1."})

    @staticmethod
    def read(binary, path, option, *args):
        if option == "--views":
            return INIT + TURN_1
        return "Game\nRound 1\nP1 builds\nP2 scouts\n"

    def create(self):
        self.command("create", "star", "--model", "gpt-6-luna")

    def test_linked_profiles_and_history_survive_archive_and_fresh_checkout(self):
        entered(self, mock.patch.object(play_store, "LINKED", self.plays))
        self.create()
        self.assertTrue(self.saved.with_name("profile.json").is_file())
        self.command(*self.api, "--no-reflect")
        first, = rated.counted("islets-9-agent")
        live = self.tmp / ".local/plays"
        original = live / first["id"]
        archived = self.plays / first["id"]
        self.assertTrue((original / "settings.json").is_file())
        self.assertFalse(archived.exists())
        # Simulate pulling this game on a machine with only the clean archive.
        archived.mkdir()
        for name in ("play.json", "replay.bbr", "workspace.json"):
            shutil.copyfile(original / name, archived / name)
        self.assertEqual(len(play_store.records(self.plays)), 1)
        self.assertEqual(len(agent.archive(self.plays, "star", "islets-9")), 1)
        original.rename(self.tmp / "other-machine")
        self.assertEqual(play_store.game(self.plays, first["id"]), archived)
        self.model.ask.side_effect = [Reply([self.notes, self.finish])]
        self.assertIn("Reflection complete", self.command("reflect", "star", "--max-cost", "2"))
        self.assertEqual(play.read_json(self.saved), {"strategy.md": "Keep scouts alive."})
        self.assertFalse((archived / "reflection").exists())
        self.assertTrue((original / "reflection/summary.json").is_file())
        self.command(*self.api, "--no-reflect")
        self.assertEqual(self.runner.played, [("trident", 1, 1001), ("trident", 2, 1001)])
        first, second = rated.counted("islets-9-agent")
        self.assertEqual((live / second["id"] / "workspace.json").read_bytes(), self.saved.read_bytes())
        self.assertEqual(len(play.read_json(live / second["id"] / "history.json")), 1)
        self.assertFalse((self.root / "plays").exists())

    def test_timed_review_sees_expiries_without_quick_finish_and_keeps_review_budget(self):
        self.create()

        def trial(command, directory, *args):
            (directory / "replay.bbr").write_bytes(replay_of(("trident", "agent-star"), 2))
            (directory / "summary.json").write_text('{"round":300}')
            (directory / "turns.jsonl").write_text(json.dumps(dict(round=1, ended="time", replies=3, seconds=59.5)))

        self.model.ask.side_effect = [Reply([self.finish])]
        with mock.patch.object(play, "follow", trial):
            output = self.command("play", "star", "--against", "trident", "--side", "2", "--turn-seconds", "60")
        self.assertIn("Reflection complete", output)
        report = self.model.turn.call_args.args[0]
        self.assertIn("60 seconds per turn", report)
        self.assertIn("Turns ended by the clock: [1]", report)
        review, = self.plays.glob("*/reflection/summary.json")
        self.assertEqual(play.read_json(review)["limits"], reflection.LIMITS)

    def test_short_trial_reviews_own_notes_without_order_tools_or_private_commands(self):
        self.create()
        self.saved.write_text(json.dumps({"strategy.md": "a" * agent.STRATEGY_CHARS + "more"}))

        def trial(command, directory, *args):
            raw = replay_of(("trident", "agent-star"), 2, stderr=("private output", "trace"))
            (directory / "replay.bbr").write_bytes(raw)
            (directory / "summary.json").write_text('{"round":300}')
            (directory / "turns.jsonl").write_text(json.dumps(
                dict(round=1, notes="Watch the coast.", quick_finish=True, replies=2, seconds=9)))

        self.model.ask.side_effect = [
            Reply([Call("q", "replay", {"round": 1}), Call("o", "orders", {}), self.test]), Reply([self.finish])]
        with mock.patch.object(play, "follow", trial):
            output = self.command("play", "star", "--against", "trident", "--side", "2", "--rounds", "300")
        self.assertIn("Reflection complete", output)
        self.assertIn("Shortened trial", self.model.turn.call_args.args[0])
        self.assertIn("Quick finish rounds: [1]", self.model.turn.call_args.args[0])
        self.assertEqual(json.loads(self.run.call_args.args[2]["_pace.json"])["1"]["seconds"], 9)
        self.assertIn(f"read_file with offset {agent.STRATEGY_CHARS}", self.model.turn.call_args.args[0])
        self.assertEqual(self.replay.call_args_list[0].args[2:], ("--views", "2"))
        results = dict(self.model.tell.call_args.args[0])
        self.assertIn("Watch the coast.", results["q"])
        self.assertIn("unavailable", results["o"])
        self.assertNotIn("private output", self.replay.call_args.args[1].read_text())
        self.assertEqual(rated.counted("islets-9-agent"), [])

    def test_tested_changes_reach_the_next_game_and_stay_private(self):
        self.create()
        self.model.ask.side_effect = [
            Reply([Call("q", "replay", {"round": 1}), self.notes, self.code], Usage(output=300)),
            Reply([self.test]), Reply([self.finish]), Reply([self.finish])]
        output = self.command(*self.args, "--max-cost", "10")
        self.assertEqual(output.count("Reflection complete"), 2)
        first, second = rated.counted("islets-9-agent")
        game = self.plays / first["id"]
        review = play.read_json(game / "reflection/summary.json")
        self.assertEqual(review["workspace_before"], first["workspace_after"])
        self.assertEqual(review["workspace_after"], second["workspace_before"])
        self.assertNotEqual(review["workspace_before"], review["workspace_after"])
        self.assertEqual(review["changed"], ["ops.py", "strategy.md"])
        self.assertEqual(review["usage"]["output"], 300)
        self.assertEqual(review["cost"]["dollars"], 0.00015)
        self.assertEqual(play.read_json(game / "workspace.json"), {})
        self.assertEqual(play.read_json(self.plays / second["id"] / "workspace.json")["ops.py"], "print(1)")
        self.assertIn("Keep scouts alive.", self.model.turn.call_args.args[0])
        self.assertEqual(self.make.call_args.kwargs["key"], "fake")
        self.assertEqual(self.model.close.call_count, 2)
        self.assertEqual({t["name"] for t in self.model.begin.call_args.args[1]},
                         {"read_file", "write_file", "edit_file", "run", "replay", "finish_review"})
        self.assertIn("P2 scouts", self.model.tell.call_args_list[0].args[0][0][1])
        container, command, files, state, seconds = self.run.call_args.args
        self.assertEqual((container, seconds), ("offline", 60))
        self.assertIn("set -e\npython ops.py", command)
        self.assertIn("P1 builds", files["_replay.txt"])
        self.assertIsNone(state["sites"][1]["wheat"])
        self.assertNotIn("a command", (game / "reflection/replay.bbr").read_text())
        self.assertNotIn("scouts", (self.root / "web/islets-agent-standings.js").read_text())

    def test_deadline_during_play_still_finishes_rates_and_reviews_once(self):
        self.create()
        clock = mock.Mock(wraps=time)
        clock.monotonic.return_value = 10
        self.model.ask.side_effect = [Reply([self.notes, self.finish])]

        def cross_deadline(game, stop):
            self.assertTrue(play.read_json(game.directory / "settings.json")["quick_finish"])
            clock.monotonic.return_value += 3601
            return self.runner(game, stop)

        with mock.patch.object(combo, "time", clock), mock.patch.object(rated, "time", clock), \
                mock.patch.object(rated, "run", cross_deadline):
            output = self.command(*self.args, "--max-cost", "10", "--hours", "1", "--quick-finish")
        self.assertIn("--hours window has ended", output)
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)
        self.model.begin.assert_called_once()
        self.assertIn("Improve quick finish", self.model.begin.call_args.args[0])
        self.assertIn("strategy.md", play.read_json(self.saved))

    def test_model_failure_and_manual_retry_leave_game_immutable(self):
        self.create()
        self.model.ask.side_effect = [Reply([self.notes]), RuntimeError("unavailable")]
        self.assertIn("Reflection failed", self.command(*self.api))
        record, = rated.counted("islets-9-agent")
        self.assertEqual(play.read_json(self.saved), {})
        self.model.ask.side_effect = [Reply([self.notes, self.finish])]
        self.assertIn("Reflection complete", self.command("reflect", "star", "--max-cost", "2"))
        self.assertEqual(play.read_json(self.saved), {"strategy.md": "Keep scouts alive."})
        self.assertIn("already been reviewed", self.command("reflect", "star", "--max-cost", "2"))
        self.assertEqual(self.make.call_count, 2)
        self.assertEqual(rated.counted("islets-9-agent"), [record])
        self.assertEqual(len(self.runner.played), 1)

    def test_no_promotion_after_failed_test_or_unfinished_reply(self):
        self.create()
        self.run.return_value = False, "broken"
        self.model.ask.side_effect = [Reply([self.code, self.test, self.finish]), Reply([])]
        self.assertIn("Reflection incomplete", self.command(*self.api))
        self.assertIn("Test the changed code", self.model.tell.call_args.args[0][-1][1])
        self.assertEqual(play.read_json(self.saved), {})
        self.model.ask.side_effect = [Reply([self.notes, self.finish], complete=False)]
        with self.assertRaisesRegex(BenchmarkError, "incomplete"):
            self.command("reflect", "star", "--max-cost", "2")
        self.assertEqual(play.read_json(self.saved), {})

    def test_failed_replay_verification_preserves_the_result_without_a_model_call(self):
        self.create()
        self.replay.side_effect = BenchmarkError("mismatched replay")
        self.assertIn("mismatched replay", self.command(*self.api))
        self.make.assert_not_called()
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)

    def test_a_void_game_cannot_start_a_review(self):
        self.create()
        self.runner.results = {("trident", 1, 1001): "void"}
        self.command(*self.api)
        self.make.assert_not_called()
        self.replay.assert_not_called()
        self.assertFalse(self.saved.exists())

    def test_reply_limit_drops_draft_even_after_successful_test(self):
        self.create()
        self.model.ask.side_effect = [Reply([self.code, self.test]), Reply([self.finish])]
        with mock.patch.dict(reflection.LIMITS, replies=1):
            self.assertIn("reply limit", self.command(*self.api))
        self.model.ask.assert_called_once()
        self.assertEqual(play.read_json(self.saved), {})

    def test_code_changed_after_the_test_needs_another_run(self):
        self.create()
        update = Call("e", "write_file", {"name": "ops.py", "content": "print(2)"})
        self.model.ask.side_effect = [Reply([self.code, self.test, update, self.finish]), Reply([self.test, self.finish])]
        self.assertIn("Reflection complete", self.command(*self.api))
        self.assertIn("Test the changed code", self.model.tell.call_args.args[0][-1][1])
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(play.read_json(self.saved)["ops.py"], "print(2)")

    def test_review_can_patch_code_and_notes_without_rewriting_either(self):
        self.create()
        code = Call("patch", "edit_file", dict(name="ops.py", old="1", new="2"))
        notes = Call("tips", "edit_file", dict(name="strategy.md", old="scouts", new="archers"))
        self.model.ask.side_effect = [Reply([self.notes, self.code, self.test, code, self.finish]),
                                      Reply([self.test, notes, self.finish])]
        self.assertIn("Reflection complete", self.command(*self.api))
        self.assertIn("Test the changed code", self.model.tell.call_args.args[0][-1][1])
        self.assertEqual(self.run.call_args.args[2]["ops.py"], "print(2)")
        self.assertEqual(play.read_json(self.saved), {"ops.py": "print(2)", "strategy.md": "Keep archers alive."})

    def test_review_rejects_ambiguous_edits_and_accidental_deletion(self):
        self.create()
        bad = [Call(old, "edit_file", dict(name="strategy.md", old=old, new=""))
               for old in ("", "not found", "e", "Keep scouts alive.")]
        self.model.ask.side_effect = [Reply([self.notes, *bad]), Reply([self.finish])]
        self.assertIn("Reflection complete", self.command(*self.api))
        self.assertEqual(play.read_json(self.saved), {"strategy.md": "Keep scouts alive."})

    def test_review_reserves_time_to_test_and_save(self):
        summary = dict(replies=10, usage=dict(output=10000))
        now = time.monotonic()
        self.assertIn("Wrap up now", reflection.remaining(summary, now + 150))
        self.assertIn("No more edits", reflection.remaining(summary, now + 80))

    def test_session_expiring_while_waiting_for_a_reply_discards_edits(self):
        self.create()
        with mock.patch.object(reflection, "time") as clock:
            clock.monotonic.return_value = 0

            def ask(tokens):
                if self.model.ask.call_count == 1:
                    return Reply([self.notes])
                clock.monotonic.return_value = reflection.LIMITS["seconds"] + 1
                return Reply([self.finish])

            self.model.ask.side_effect = ask
            self.assertIn("time limit", self.command(*self.api))
        self.assertEqual(self.model.ask.call_count, 2)
        self.assertEqual(play.read_json(self.saved), {})

    def test_reflection_cost_counts_towards_the_run_even_if_discarded(self):
        self.create()
        self.model.ask.side_effect = [Reply([self.notes, self.finish], Usage(input=2_000_000))]
        with self.assertRaisesRegex(BenchmarkError, "after .1.30"):
            self.command(*self.args, "--max-cost", "1.2")
        self.assertEqual(play.read_json(self.saved), {})
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)

    def test_manual_review_rejects_changed_workspace_and_missing_budget(self):
        self.create()
        self.command(*self.api, "--no-reflect")
        self.saved.write_text('{"strategy.md":"newer"}')
        with self.assertRaisesRegex(BenchmarkError, "max-cost"):
            self.command("reflect", "star")
        with self.assertRaisesRegex(BenchmarkError, "no longer matches"):
            self.command("reflect", "star", "--max-cost", "2")
        self.make.assert_not_called()
        self.assertEqual(play.read_json(self.saved), {"strategy.md": "newer"})

    def test_a_review_crossing_the_plan_limit_finishes_before_the_next_game(self):
        self.command("create", "star", "--account")
        self.model.record.return_value = through(43)
        self.model.ask.side_effect = [Reply([self.notes]), Reply([self.finish])]
        with mock.patch("bench.codex.Room", Room.fresh()):
            output = self.command(*self.args, "--max-plan", "40")
        self.assertIn("43% used", output)
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)
        self.assertEqual(Room.opened, Room.closed)
        self.assertEqual(self.make.call_args.args[0]["container"], "room-3")
        self.assertIn("strategy.md", play.read_json(self.saved))

    def test_usage_rising_between_game_and_review_prevents_a_new_session(self):
        self.command("create", "star", "--account")
        with mock.patch("bench.codex.Room", Room.fresh(used={3: 42})):
            output = self.command(*self.args, "--max-plan", "40")
        self.assertIn("Reflection skipped", output)
        self.assertIn("42% used", output)
        self.make.assert_not_called()
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)
        self.assertEqual(Room.opened, Room.closed)

    def test_a_review_interrupted_by_request_cannot_void_the_game(self):
        self.command("create", "star", "--account")
        self.model.record.return_value = through(43)
        self.model.ask.side_effect = [Reply([self.notes, self.finish])]
        with mock.patch("bench.codex.Room", Room.fresh()):
            output = self.command(*self.args, "--max-plan", "40", "--stop-at-max-plan")
        self.assertIn("Reflection incomplete", output)
        self.assertEqual(len(rated.counted("islets-9-agent")), 1)
        self.assertEqual(play.read_json(self.saved), {})
