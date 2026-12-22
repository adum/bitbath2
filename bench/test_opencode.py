"""OpenCode and OpenRouter checks without an account, network or paid games."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench import hand, minute, models, opencode, opencode_seat as seat, play, rated
from bench.sandbox import BenchmarkError
from bench.test_play import arguments
from bench.through import SEAT

SLUG = "deepseek/deepseek-v4.1-flash"
MODEL = "openrouter/" + SLUG
CATALOG = [{"id": SLUG, "pricing": {"prompt": "0.000001", "completion": "0.000003", "input_cache_read": "0.0000001"},
            "supported_parameters": ["reasoning", "response_format", "structured_outputs"]}]


def events(*calls, session="sid", reason="stop"):
    text = json.dumps({"calls": list(calls), "text": ""})
    counts = {"input": 20, "output": 30, "reasoning": 40, "cache": {"read": 50, "write": 10}}
    return "\n".join(json.dumps(dict(type=kind, part=part, sessionID=session)) for kind, part in (
        ("step_start", {}), ("text", {"text": text[:15]}), ("text", {"text": text[15:]}),
        ("step_finish", {"reason": reason, "tokens": counts})))


class OpenRouter(unittest.TestCase):
    def test_routing_and_identity(self):
        args = arguments("--league", "minute", "--model", MODEL)
        self.assertEqual(play.provider_of(args), "opencode")
        model = models.make(dict(provider="opencode", model=MODEL, effort="high", container="box", directory="."))
        self.assertIsInstance(model, opencode.OpenCode)
        self.assertEqual(model.command, ["docker", "exec", "-i", "box", "python3", f"{SEAT}/opencode_seat.py",
                                         "serve", SEAT])
        names = {rated.player_name(name, effort, "opencode") for name in
                 (MODEL, MODEL + ":free", MODEL.replace("/deepseek/", "/vendor/")) for effort in ("high", "medium")}
        self.assertEqual(len(names), 6)
        for name in names:
            self.assertRegex(name, r"^[a-z0-9_-]{1,32}$")
        self.assertEqual(minute.display_name(dict(model=MODEL, provider="opencode", effort="high")), "DeepSeek V4.1 Flash")
        for invalid in ("openrouter/", "openrouter/../model", "openrouter/other/model:online", MODEL + ":batch",
                        "openrouter/openrouter/auto", MODEL + "/something"):
            with self.assertRaises(BenchmarkError):
                play.provider_of(arguments("--model", invalid))
        with self.assertRaisesRegex(BenchmarkError, "Omit --account"):
            play.provider_of(arguments("--model", MODEL, "--account"))
        with self.assertRaisesRegex(BenchmarkError, "--max-cost"):
            play.play(arguments("--model", MODEL, "--league", "minute", "--rated"))
        with self.assertRaisesRegex(BenchmarkError, "finite positive"):
            play.play(arguments("--model", MODEL, "--league", "minute", "--rated", "--max-cost", "nan"))

    def test_checks_key_saves_once_and_tracks_spend_across_canceled_turns(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(play, "KEYS_FILE", Path(root) / "keys.env"), \
                mock.patch.object(opencode.harnesses, "KEYS_FILE", play.KEYS_FILE), \
                mock.patch.dict(os.environ, OPENROUTER_API_KEY=""), \
                mock.patch.object(opencode.sys, "stdin", isatty=lambda: True), \
                mock.patch.object(opencode.sys, "stdout", isatty=lambda: True), \
                mock.patch.object(opencode.getpass, "getpass", side_effect=["bad", "good"]) as prompt, \
                mock.patch.object(opencode, "fetch", side_effect=[CATALOG, BenchmarkError("denied"), CATALOG,
                                                               {"usage": 19}, {"usage": 22}, CATALOG, {"usage": 22}]):
            play.KEYS_FILE.write_text("ANOTHER=keep\n")
            with self.assertRaisesRegex(BenchmarkError, "denied"):
                opencode.Router(MODEL, "high")
            self.assertEqual(play.KEYS_FILE.read_text(), "ANOTHER=keep\n")
            router = opencode.Router(MODEL, "high")
            self.assertEqual(router.cost(1), 1)
            self.assertEqual(router.cost(1, refresh=True), 3)
            self.assertEqual(router.cost(4), 4)
            self.assertEqual(opencode.Router(MODEL, "high").key, "good")
            self.assertEqual(prompt.call_count, 2)
            self.assertIn("ANOTHER=keep", play.KEYS_FILE.read_text())

    def test_current_catalog_and_options(self):
        with mock.patch.object(opencode, "fetch", return_value=CATALOG):
            prices, mode = opencode.profile(MODEL, "high")
            self.assertEqual((prices["input"], prices["output"], mode), (1, 3, "json_schema"))
            self.assertAlmostEqual(prices["cached"], 0.1)
            with self.assertRaisesRegex(BenchmarkError, "exact ID"):
                opencode.profile(MODEL + "-missing", "high")
        with mock.patch.object(opencode, "fetch", return_value=[dict(CATALOG[0], supported_parameters=[])]):
            with self.assertRaisesRegex(BenchmarkError, "-Effort default"):
                opencode.profile(MODEL, "high")
            self.assertIsNone(opencode.profile(MODEL, "default")[1])
        with mock.patch.object(opencode, "fetch", return_value=[dict(CATALOG[0], pricing={"prompt": "-1"})]):
            with self.assertRaisesRegex(BenchmarkError, "token prices"):
                opencode.profile(MODEL, "high")

    def test_credential_stays_out_of_preflight_and_both_players(self):
        docker, router = mock.Mock(), mock.Mock(key="private-key", mode="json_schema")
        docker.agent.return_value = "box"
        docker.run.side_effect = ["1.19.6", '{"ok":false}', "1.19.6", '{"ok":true}', ""]
        room = opencode.Room("islets", MODEL, "high", router)
        with mock.patch.dict(os.environ, OPENROUTER_API_KEY=router.key):
            with self.assertRaises(models.ModelError):
                room.furnish(docker, {"id": "image"})
            self.assertTrue(all("input_bytes" not in call.kwargs for call in docker.run.call_args_list))
            room.furnish(docker, {"id": "image"})
            self.assertNotIn(opencode.KEY, play.environment("OPENAI_API_KEY", None))
        self.assertEqual(docker.run.call_args.kwargs["input_bytes"], router.key.encode())
        options = docker.agent.call_args.kwargs
        self.assertFalse(options["kit"])
        self.assertEqual(options["hosts"], ["openrouter.ai"])
        self.assertNotIn(opencode.KEY, options["environment"])
        self.assertNotIn("OPENCODE_CONFIG_CONTENT", options["environment"])
        self.assertNotIn(router.key, str(room.about))


class OpenCode(unittest.TestCase):
    def test_openrouter_has_no_code_tools_and_the_requested_effort(self):
        conf = seat.configuration(dict(model=MODEL, effort="high", mode="json_schema"), "briefing", hand.tools(2000), 200)
        self.assertEqual(conf["permission"], {"*": "deny"})
        self.assertEqual(conf["mcp"], {})
        self.assertEqual(conf["enabled_providers"], ["openrouter"])
        provider = conf["provider"]["openrouter"]
        self.assertNotIn("baseURL", str(provider))
        spec = provider["models"][SLUG]
        self.assertEqual(spec["variants"]["high"]["reasoning"]["effort"], "high")
        self.assertEqual(spec["limit"]["output"], 200)
        schema = spec["options"]["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertIn("end_turn", str(schema))
        self.assertIn("orders", str(schema))

    def test_ordered_calls_and_reasoning_once(self):
        calls = [dict(name="look", arguments={"q": q, "r": 1, "radius": 1}) for q in (3, 1)]
        sid, first = seat.response(events(*calls), {"look"}, {}, None)
        self.assertEqual([json.loads(c["arguments"]) for c in first["calls"]], [c["arguments"] for c in calls])
        self.assertEqual(first["total"], {"input_tokens": 80, "cached_input_tokens": 50, "cache_write_input_tokens": 10,
                                          "output_tokens": 70, "reasoning_output_tokens": 40})
        _, last = seat.response(events(reason="length"), {"look"}, first["total"], sid)
        self.assertFalse(last["complete"])
        self.assertEqual((last["calls"], last["total"]["output_tokens"]), ([], 140))
        self.assertEqual(seat.response(events(), set(), {}, sid)[1]["is"], "ended")

    def test_code_tools_an_extra_step_or_another_session_abort(self):
        for text in (events(dict(name="bash", arguments={})), '{"type":"tool_use"}',
                     events() + "\n" + events(), events(session="other")):
            with self.assertRaises(ValueError):
                seat.response(text, {"look"}, {}, "sid")
        with self.assertRaisesRegex(ValueError, "HTTP 401") as error:
            seat.response('{"type":"error","error":{"data":{"statusCode":401,"message":"private-key"}}}', set(), {}, None)
        self.assertNotIn("private-key", str(error.exception))
