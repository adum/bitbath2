"""Offline checks of Antigravity's account, isolation and turn protocol."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench import agy, agy_seat, hand, models, play, seat, signin
from bench.harnesses import AGY_ACCOUNT_HOSTS, AGY_TOKEN, RESTORE_SIGNIN
from bench.sandbox import BenchmarkError, archive_of
from bench.test_play import TURN_1, TURN_7, arguments, position
from bench.through import SEAT


def report(*buckets):
    return {"command": {"data": {"groups": [{"buckets": buckets}]}}}


def result(*calls):
    return {"status": "SUCCESS", "structured_output": {"calls": list(calls)},
            "usage": {"input_tokens": 90, "cache_read_tokens": 30, "thinking_tokens": 9, "output_tokens": 12}}


class Antigravity(unittest.TestCase):
    def test_command(self):
        args = arguments("--model", "gemini-4-neon", "--league", "minute", "--against", "naval")
        with self.assertRaisesRegex(BenchmarkError, "Add --account"):
            play.provider_of(args)
        args.account = True
        self.assertEqual(play.provider_of(args), "agy")
        args.agent = "astra"
        with self.assertRaisesRegex(BenchmarkError, "by hand only"):
            play.provider_of(args)
        model = models.make(dict(provider="agy", model=args.model, effort="high", container="box", directory="here"))
        self.assertIsInstance(model, agy.Antigravity)
        self.assertEqual(model.command, ["docker", "exec", "-i", "box", "python3", f"{SEAT}/agy_seat.py", "serve", SEAT])

    def test_carbon_uses_the_account_and_rejects_unsupported_effort_before_matchmaking(self):
        args = arguments("--model", "gemini-4-carbon", "--league", "minute", "--rated", "--max-plan", "50",
                         "--matchmake", "--max-games", "2", "--publish-each")
        with self.assertRaisesRegex(BenchmarkError, "Add --account"):
            play.provider_of(args)
        args.account = True
        for effort in ("low", "medium", "high"):
            args.effort = effort
            self.assertEqual(play.provider_of(args), "agy")
        args.effort = "xhigh"
        with mock.patch.object(play.minute, "eval_site") as site:
            with self.assertRaisesRegex(BenchmarkError, "gemini-4-carbon.*low, medium, high.*xhigh"):
                play.play(args)
            site.assert_not_called()
        args.model = "gemini-4-neon"
        self.assertEqual(play.provider_of(args), "agy")

    def test_missing_login_only_opens_an_interactive_terminal_for_the_default_path(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(signin, "DEFAULT", Path(root) / "login.tar"), \
                mock.patch.object(agy.sys, "stdin", isatty=lambda: True), \
                mock.patch.object(agy.sys, "stdout", isatty=lambda: True), mock.patch.object(signin, "save") as save:
            save.side_effect = lambda track, image, path, interactive: path.write_bytes(archive_of({AGY_TOKEN: b"test"}))
            with self.assertRaisesRegex(BenchmarkError, "benchmark.py login"):
                agy.Room("islets", "gemini-4-neon", "high", Path(root) / "other.tar").access()
            with self.assertRaisesRegex(models.ModelError, "xhigh"):
                agy.Room("islets", "gemini-4-neon", "max").access()
            save.assert_not_called()
            for _ in range(2):
                agy.Room("islets", "gemini-4-neon", "high").access()
            save.assert_called_once_with("islets", "bitbath-bench:islets", signin.DEFAULT, interactive=True)

    def test_the_sign_in_is_given_only_after_the_cli_passes_the_check(self):
        docker = mock.Mock()
        docker.agent.return_value = "box"
        limits = {"gemini-weekly": {"used_percent": 25, "window_minutes": 10080}}
        docker.run.side_effect = ["1.5.13", "", '{"ok":false,"problems":["unsafe"]}',
                                  "1.5.13", "", '{"ok":true}', "", json.dumps({"limits": limits})]
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, GEMINI_API_KEY="never"):
            path = Path(root) / "login.tar"
            data = archive_of({AGY_TOKEN: b"private"})
            path.write_bytes(data)
            room = agy.Room("islets", "gemini-4-neon", "high", path)
            room.access()
            with self.assertRaisesRegex(models.ModelError, "unsafe"):
                room.furnish(docker, {"id": "image"})
            self.assertFalse(any(call.kwargs.get("input_bytes") == data for call in docker.run.call_args_list))
            room.furnish(docker, {"id": "image"})
        docker.agent.assert_called_with(hosts=AGY_ACCOUNT_HOSTS, environment={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
                                        kit=False)
        docker.run.assert_any_call("box", "python3", "-c", RESTORE_SIGNIN, AGY_TOKEN, input_bytes=data)
        self.assertEqual(room.limits, limits)
        self.assertEqual(room.about["version"], "1.5.13")
        self.assertNotIn("private", str(room.about))

    def test_usage_uses_gemini_fractions_only(self):
        data = report({"id": "3p-5h", "remaining_fraction": 0},
                      {"id": "gemini-5h", "remaining_fraction": 0.83, "reset_time": "soon"},
                      {"id": "gemini-weekly", "remaining_fraction": 0.7})
        usage = agy_seat.windows(data)
        self.assertEqual(play.plan_used([usage]), (30, "weekly Gemini limit"))
        self.assertEqual(usage["gemini-5h"], {"used_percent": 17, "window_minutes": 300, "resets_at": "soon"})
        for bad in ({}, report({"id": "3p-weekly", "remaining_fraction": 1}),
                    report({"id": "gemini-5h", "remaining_fraction": -1}), report({"id": "gemini-weekly"})):
            with mock.patch.object(subprocess, "run", return_value=mock.Mock(stdout=json.dumps(bad))):
                self.assertEqual(agy_seat.quota(), {})

    def test_game_calls_and_token_totals(self):
        tools = hand.tools(2000)
        names = {t["name"] for t in tools}
        choices = seat.batch_schema(tools)["properties"]["calls"]["items"]["anyOf"]
        self.assertEqual({c["properties"]["name"]["enum"][0] for c in choices}, names)
        model = agy.Antigravity("gemini-4-neon", [])
        model.running = True
        calls = [{"name": "reach", "arguments": {"unit": unit}} for unit in (1, 2)]
        model.heard.put(agy_seat.reply(result(*calls), names))
        first = model.ask(100)
        self.assertEqual([c.arguments for c in first.calls], [{"unit": 1}, {"unit": 2}])
        self.assertEqual(first.usage, models.Usage(input=90, cached=30, output=12, reasoning=9))
        second = result({"name": "end_turn", "arguments": {"notes": "remember"}})
        second["usage"].update(output_tokens=22, thinking_tokens=13)
        model.heard.put(agy_seat.reply(second, names))
        last = model.ask(9)
        self.assertEqual((last.usage.output, last.usage.reasoning, last.complete, last.calls), (10, 4, False, []))
        self.assertEqual(agy_seat.reply(result(), names)["is"], "ended")
        with self.assertRaisesRegex(ValueError, "outside"):
            agy_seat.reply(result({"name": "run_command", "arguments": {}}), names)
        with self.assertRaisesRegex(ValueError, "quota") as raised:
            agy_seat.reply({"status": "ERROR", "error": "quota exceeded by private@example.org"}, names)
        self.assertNotIn("private", str(raised.exception))

    def test_first_reply_examples_play_whole_turns(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(Path, "home", return_value=Path(directory)):
            (Path(directory) / "game.json").write_text("{}")
            player = agy_seat.Seat(directory, None, port=1)
            agent = Path.home() / ".gemini/config/agents/bitbath.md"
            player.begin(seat.BRIEFING, [seat.PING])
            self.assertNotIn("end_turn", agent.read_text())
            player.begin("Game briefing", hand.tools(2000))
            instructions = agent.read_text()
        self.assertIn("FIRST reply", instructions)
        examples = [json.loads(block) for block in instructions.split("\n\n") if block.startswith("{")]
        self.assertEqual(len(examples), 2)
        loaded = TURN_1.replace("UNIT 4 1 W 3 0 100 0 0 0 0 60", "UNIT 4 1 W 3 0 100 0 0 180 0 60")
        for example, turn, answers, expected in [
            (examples[0], TURN_7, ["OK 3 0 0", "OK 22 58", "OK 200 250", "OK 180 0 0"],
             ["M 6 3", "A 2 9", "C 1", "L 4"]),
            (examples[1], loaded, ["OK 0 0 482", "OK 21"], ["U 4", "B 0 I"]),
        ]:
            game, referee = position(turn)
            for answer in answers:
                referee.answer(answer)
            calls = agy_seat.reply(result(*example["calls"]), player.names)["calls"]
            self.assertEqual([call["name"] for call in calls], ["orders", "end_turn"])
            self.assertIsInstance(json.loads(calls[1]["arguments"])["notes"], str)
            arguments = json.loads(calls[0]["arguments"])
            self.assertTrue(all(isinstance(order, str) for order in arguments["orders"]))
            game.tool("orders", arguments)
            self.assertEqual((game.refused, referee.sent), (0, expected))

    def test_stop_discards_only_the_current_conversation_even_without_a_reply(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(Path, "home", return_value=Path(directory)):
            (Path(directory) / "game.json").write_text("{}")
            player = agy_seat.Seat(directory, mock.Mock())
            root = Path.home() / ".gemini/antigravity-cli"
            conversations = root / "conversations"
            conversations.mkdir(parents=True)
            current = "2f5c9eae-bc18-4b01-936b-7d27f439ea56"
            other = "34771393-36c2-4bb4-baec-c73b521eeb6d"
            keep = [root / "antigravity-oauth-token", conversations / (other + ".db"), root / "brain" / other / "keep"]
            remove = [conversations / (current + suffix) for suffix in (".db", ".db-shm", ".db-wal")]
            remove.append(root / "brain" / current / "artifact")
            for file in keep + remove:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.touch()
            event = json.dumps({"event": "init", "conversation_id": current})
            player.process = mock.Mock(stdout=io.StringIO(event + "\n"), returncode=None)
            player.watch(player.process)
            self.assertTrue(all(file.exists() for file in remove))
            with mock.patch.object(seat, "kill", side_effect=lambda p: setattr(p, "returncode", -9)):
                player.stop()
            player.stop()
            self.assertFalse(any(file.exists() for file in remove))
            self.assertFalse((root / "brain" / current).exists())
            agy_seat.discard("../brain/" + other)
            agy_seat.discard(None)
            self.assertTrue(all(file.exists() for file in keep))

    def test_only_finish_is_permitted(self):
        for name in ("finish", "manage_task", "read_file", "run_command", "invoke_subagent", "search_web", None):
            payload = json.dumps({"toolCall": {"name": name}}) if name else "bad"
            with mock.patch("sys.stdin", io.StringIO(payload)), contextlib.redirect_stdout(io.StringIO()) as out:
                agy_seat.policy(None)
            self.assertEqual(json.loads(out.getvalue())["decision"], "allow" if name == "finish" else "deny")

    def test_unexpected_cli_tools_stop_play_before_the_next_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "game.json").write_text("{}")
            for step in ({"tool_name": "run_command"}, {"tool_info": {"name": "manage_task"}},
                         {"step_type": "tool"}, {"step_type": "subagent"}):
                sent = []
                seat = agy_seat.Seat(directory, sent.append)
                event = json.dumps({"event": "step_update", "step_update": step})
                seat.process = mock.Mock(stdout=io.StringIO(event + "\n"))
                seat.watch(seat.process)
                self.assertEqual(sent[0]["is"], "fault")
                self.assertIn("outside the game", sent[0]["why"])
