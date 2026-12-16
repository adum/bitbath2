"""Tests for a model playing by hand through Claude Code on a Claude account's
sign-in: the model's turns and the room they are played in (claude.py), the
seat that runs Claude Code in the container (claude_seat.py), and signing in
(claude.py, setup_token.py). No Claude Code is needed and no container: a
script here stands in for Claude Code, and the seat runs as it does in a game.

    python -m unittest bench.test_claude
"""

import contextlib
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bench import claude, claude_seat, cli, harnesses, play, rated, seat, setup_token, tracks
from bench.claude import Claude
from bench.models import ModelError, Usage, make
from bench.player import LIMITS
from bench.sandbox import ROOT, BenchmarkError
from bench.test_codex import TOOLS, alive
from bench.test_play import arguments, no_containers

GUARD = no_containers()


def setUpModule():
    GUARD.start()


def tearDownModule():
    GUARD.stop()


# Stands in for Claude Code. It does what Claude Code does with a turn, as far
# as the seat can tell: starts the game's MCP server, says what tools the model
# has, reports each reply as the Messages API streams it, and passes a call on
# the moment it is written, before the reply is whole. What the model "says" is
# a plan, one for each session in turn.
FAKE = r'''
import json, os, subprocess, sys, time
from pathlib import Path

given = dict(zip(sys.argv[1:], sys.argv[2:] + [""]))
prompt = sys.stdin.read()
plans = Path(os.environ["FAKE_PLANS"])
count = plans.with_suffix(".count")
number = int(count.read_text()) if count.exists() else 0
count.write_text(str(number + 1))
every = json.loads(plans.read_text())
plan = every[min(number, len(every) - 1)]
plans.with_suffix(f".prompt{number}").write_text(prompt)
plans.with_suffix(f".environment{number}").write_text(json.dumps(dict(os.environ)))
plans.with_suffix(f".command{number}").write_text(json.dumps(sys.argv[1:]))
(Path(os.environ["CLAUDE_CONFIG_DIR"]) / "left").write_text("something of the session's")
plans.with_suffix(f".pid{number}").write_text(str(os.getpid()))

def say(event):
    print(json.dumps(event), flush=True)

def stream(event):
    say({"type": "stream_event", "event": event})

def over(text="", error=False):
    say({"type": "result", "subtype": "success", "is_error": error, "result": text})
    sys.exit(1 if error else 0)

def synthetic(text, error=None, stop=None):
    say({"type": "assistant", "error": error, "message": {
        "model": "<synthetic>", "stop_reason": stop, "content": [{"type": "text", "text": text}]}})

server = json.loads(Path(given["--mcp-config"]).read_text())["mcpServers"]["game"]
server = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
sent = 0

def ask(method, params=None):
    global sent
    sent += 1
    server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": sent, "method": method, "params": params or {}}) + "\n")
    server.stdin.flush()

def answer():
    return json.loads(server.stdout.readline())

ask("initialize", {"protocolVersion": "2025-11-25"})
answer()
ask("tools/list")
tools = answer()["result"]["tools"]
plans.with_suffix(".tools").write_text(json.dumps(tools))
tools = ["mcp__game__" + tool["name"] for tool in tools]
say({"type": "system", "subtype": "init", "tools": plan.get("tools", tools), "model": given["--model"]})
limits = plan.get("limits")
for index, reply in enumerate(plan["replies"]):
    for error in reply.get("retries") or []:
        say({"type": "system", "subtype": "api_retry", "error": error, "error_status": 529})
    if reply.get("fail"):
        error, text = reply["fail"]
        if reply.get("limits"):
            say({"type": "rate_limit_event", "rate_limit_info": reply["limits"]})
        synthetic(text, error)
        over(text, True)
    if reply.get("quiet"):
        time.sleep(600)
    usage = reply.get("usage") or {}
    begun = {name: count for name, count in usage.items() if not name.startswith("output")}
    stream({"type": "message_start", "message": {"model": reply.get("model") or given["--model"], "content": [],
                                                 "usage": {**begun, "output_tokens": 1}}})
    blocks = [{"type": "thinking", "thinking": reply.get("thinking") or ""}]
    blocks += [{"type": "text", "text": reply["text"]}] if reply.get("text") else []
    blocks += [{"type": "tool_use", "id": f"toolu_{index}_{i}", "name": name if name in ("Bash", "fly") else "mcp__game__" + name,
                "input": {"__unparsedToolInput": {"raw": call, "len": len(call)}} if isinstance(call, str) else call}
               for i, (name, call) in enumerate(reply.get("calls") or [])]
    blocks += [{"type": reply["other"], "id": "other"}] if reply.get("other") else []
    here, results = [], []
    for at, block in enumerate(blocks):
        stream({"type": "content_block_start", "index": at, "content_block": {**block, "input": {}}})
        for _ in range(reply.get("deltas") or 0):
            stream({"type": "content_block_delta", "index": at, "delta": {"type": "thinking_delta", "thinking": ""}})
            time.sleep(0.2)
        say({"type": "assistant", "message": {"model": given["--model"], "stop_reason": None, "content": [block]}})
        stream({"type": "content_block_stop", "index": at})
        if block["type"] != "tool_use":
            continue
        if block["name"] in tools and "__unparsedToolInput" not in block["input"]:
            ask("tools/call", {"name": block["name"].removeprefix("mcp__game__"), "arguments": block["input"],
                               "_meta": {"claudecode/toolUseId": block["id"]}})
            here.append(block["id"])
        else:
            say({"type": "user", "message": {"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": block["id"], "is_error": not reply.get("allowed"),
                "content": f"<tool_use_error>No such tool available: {block['name']}</tool_use_error>"}]}})
    time.sleep(reply.get("pause") or 0.3)
    if reply.get("broken"):
        stream({"type": "message_stop"})
        if not here:
            continue        # it asks again by itself
        synthetic("API Error: Connection lost mid-response.", "server_error", "tool_use")
    else:
        stream({"type": "message_delta", "delta": {"stop_reason": reply.get("stop") or ("tool_use" if here else "end_turn")},
                "usage": {name: count for name, count in usage.items() if name.startswith("output")}})
        stream({"type": "message_stop"})
    if reply.get("stop") == "refusal":
        if index + 1 < len(plan["replies"]):
            say({"type": "system", "subtype": "informational", "content": "safeguards stopped the response above"})
            continue
        say({"type": "system", "subtype": "model_refusal_no_fallback"})
        synthetic("API Error: safeguards flagged this session", "invalid_request", "refusal")
        over("API Error: safeguards flagged this session", True)
    if limits:
        say({"type": "rate_limit_event", "rate_limit_info": limits})
        limits = None
    for call_id in here:
        said = answer()["result"]
        results.append(said["content"][0]["text"])
        say({"type": "user", "message": {"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": call_id, "content": said["content"]}]}})
    if results:
        with open(plans.with_suffix(f".results{number}"), "a") as f:
            f.write(json.dumps(results) + "\n")
    elif not any(block["type"] == "tool_use" for block in blocks):
        over(reply.get("text") or "")
over("the plan ran out")
'''

USED = {"input_tokens": 10, "cache_creation_input_tokens": 890, "cache_read_input_tokens": 100, "output_tokens": 50,
        "output_tokens_details": {"thinking_tokens": 30}}
MORE = {"input_tokens": 20, "cache_creation_input_tokens": 80, "cache_read_input_tokens": 1000, "output_tokens": 40,
        "output_tokens_details": {"thinking_tokens": 10}}
# A plan's limits, as Claude Code reports them after a reply.
PLAN = {"status": "allowed", "rateLimitType": "five_hour", "resetsAt": 7, "isUsingOverage": False, "unifiedWindows": {
    "five_hour": {"utilization": 0.23, "resetsAt": 7, "status": "allowed"},
    "seven_day": {"utilization": 0.415, "resetsAt": 8, "status": "allowed"}}}
WINDOWS = {"five_hour": {"used_percent": 23.0, "window_minutes": 300, "resets_at": 7},
           "seven_day": {"used_percent": 41.5, "window_minutes": 10080, "resets_at": 8}}
SIGN_IN = "sk-ant-oat01-" + "a" * 95


def looks(**more):
    return {"calls": [["look", {}]], "usage": USED, **more}


class ThroughTheSeat(unittest.TestCase):
    """The model as the player uses it, with the seat running for real and a
    script in Claude Code's place."""

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(self.clear)
        (self.directory / "fake.py").write_text(FAKE, encoding="utf-8")
        self.plans, self.seat = self.directory / "plans.json", self.directory / "seat"
        self.seat.mkdir()
        (self.seat / "game.json").write_text(json.dumps({"model": "claude-test-1", "effort": "high"}), encoding="utf-8")
        environment = mock.patch.dict(os.environ, {
            "BITBATH_CLAUDE": json.dumps([sys.executable, str(self.directory / "fake.py")]),
            "BITBATH_CLAUDE_CWD": str(self.directory), "FAKE_PLANS": str(self.plans), claude.TOKEN: SIGN_IN,
            "ANTHROPIC_API_KEY": "a-key-that-costs-money", "ANTHROPIC_BASE_URL": "http://elsewhere"})
        environment.start()
        self.addCleanup(environment.stop)
        self.command = [sys.executable, str(ROOT / "bench" / "claude_seat.py"), "serve", str(self.seat)]
        self.logged = []

    def clear(self):
        # A stopped session's last program can hold a file a moment longer.
        for _ in range(50):
            shutil.rmtree(self.directory, ignore_errors=True)
            if not self.directory.exists():
                break
            time.sleep(0.1)

    def plan(self, *plans):
        self.plans.write_text(json.dumps(plans), encoding="utf-8")
        for left in self.directory.glob("plans.[!j]*"):
            left.unlink()

    def model(self, *plans):
        self.plan(*plans)
        # With little time to wait, so that a model that never answers fails its test soon.
        model = Claude("claude-test-1", self.command, effort="high", log=self.logged.append, sleep=lambda seconds: None,
                       errors=self.directory / "seat.log", timeout=20, patience=20)
        self.addCleanup(model.close)
        model.begin("The briefing.", TOOLS)
        model.turn("Round 1.")
        return model

    def left(self, what, session=0):
        return self.plans.with_suffix(f".{what}{session}")

    def told(self, session=0):
        """What the model was told its calls came to, a reply a line."""
        path = self.left("results", session)
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def seated(self):
        """A seat here in this process, and what it says."""
        heard = queue.Queue()
        one = claude_seat.Seat(self.seat, heard.put)
        self.addCleanup(one.server.close)
        self.addCleanup(one.stop)
        one.begin("The briefing.", TOOLS)
        return one, heard

    def test_a_reply_is_all_of_its_calls_with_what_it_used(self):
        model = self.model({"replies": [
            {"calls": [["look", {"at": "1,2"}], ["orders", {"orders": ["move 1 to 2,2"]}]], "usage": USED,
             "thinking": "Looking first.", "text": "Off we go."},
            {"calls": [["end_turn", {"notes": "hold the city"}]], "usage": MORE},
            {"text": "never said", "usage": USED}]})
        first = model.ask(32000)
        self.assertEqual([(call.name, call.arguments) for call in first.calls],
                         [("look", {"at": "1,2"}), ("orders", {"orders": ["move 1 to 2,2"]})])
        # All of its input counts as input, as it does for a model behind OpenAI's API.
        self.assertEqual((first.usage, first.complete, first.text),
                         (Usage(1000, 100, 890, 50, 30), True, "Looking first.\nOff we go."))
        # Neither call was answered before the player had the whole reply.
        self.assertEqual(self.told(), [])
        model.tell([(first.calls[0].id, "a wagon"), (first.calls[1].id, "moved")], "[2 replies left.]")
        second = model.ask(31950)
        self.assertEqual([(call.name, call.arguments) for call in second.calls], [("end_turn", {"notes": "hold the city"})])
        # What the second reply used, not the session's running count.
        self.assertEqual(second.usage, Usage(1100, 1000, 80, 40, 10))
        self.assertEqual(self.told(), [["a wagon", "moved\n\n[2 replies left.]"]])
        model.rest()
        # The model had the briefing in place of Claude Code's instructions, the report as its prompt, and the game's tools.
        command = json.loads(self.left("command").read_text())
        given = dict(zip(command, command[1:] + [""]))
        self.assertEqual(Path(given["--system-prompt-file"]).read_text(encoding="utf-8"), "The briefing.")
        self.assertEqual(self.left("prompt").read_text(), "Round 1.")
        self.assertEqual((given["--model"], given["--effort"], given["--tools"], given["--allowedTools"]),
                         ("claude-test-1", "high", "", "mcp__game"))
        for option in ("--print", "--restricted", "--strict-mcp-config", "--disable-slash-commands",
                       "--no-session-persistence"):
            self.assertIn(option, command)
        offered = json.loads(self.plans.with_suffix(".tools").read_text())
        self.assertEqual([(tool["name"], tool["inputSchema"]) for tool in offered],
                         [(tool["name"], tool["parameters"]) for tool in TOOLS])
        # The turn over, its last call goes unanswered, and Claude Code with it.
        self.assertEqual((len(self.told()), model.record()["sessions"]), (1, 1))

    def test_what_claude_code_runs_with(self):
        model = self.model({"replies": [looks()]})
        model.ask(31234)
        environment = json.loads(self.left("environment").read_text())
        # It signs in with the account and no other way, and looks for the model nowhere else.
        self.assertEqual(environment[claude.TOKEN], SIGN_IN)
        self.assertEqual([name for name in claude_seat.OTHERWISE if name in environment], [])
        self.assertEqual({name: environment.get(name) for name in claude_seat.ENVIRONMENT}, claude_seat.ENVIRONMENT)
        # A reply is held to the tokens the turn has. Each session's home is its own, and goes with it.
        self.assertEqual(environment["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], "31234")
        home = Path(environment["CLAUDE_CONFIG_DIR"])
        self.assertTrue((home / "left").exists())
        model.rest()
        self.assertFalse(home.exists())
        # The game's own server isn't given the sign-in: its settings name none, and Claude Code passes none on.
        server = json.loads((self.seat / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["game"]
        self.assertEqual((server["args"][1:], server["env"]), (["mcp", str(self.seat)], {}))
        self.assertEqual(claude_seat.ENVIRONMENT["CLAUDE_CODE_MCP_ALLOWLIST_ENV"], "1")
        self.assertNotIn(SIGN_IN, "".join(path.read_text(encoding="utf-8") for path in self.seat.iterdir()))

    def test_the_turns_end_stops_claude_code(self):
        model = self.model({"replies": [{"calls": [["end_turn", {"notes": ""}]], "usage": USED},
                                        {"text": "after", "usage": USED}]})
        model.ask(32000)
        pid = int(self.left("pid").read_text())
        self.assertTrue(alive(pid))
        started = time.monotonic()
        model.rest()
        while alive(pid) and time.monotonic() - started < 10:
            time.sleep(0.1)
        self.assertFalse(alive(pid))
        self.assertEqual(self.told(), [])       # and its call was never taken for answered
        # The next turn is a new session, with nothing of the last one's.
        model.turn("Round 2.")
        self.assertEqual(model.ask(32000).usage, Usage(1000, 100, 890, 50, 30))
        self.assertEqual((self.left("prompt", 1).read_text(), model.record()["sessions"]), ("Round 2.", 2))

    def test_a_reply_that_ran_out_of_room_is_cut_off_there(self):
        # What it had finished of its calls counts, as it does over an API, and nothing comes after it.
        model = self.model({"replies": [looks(stop="max_tokens"), {"text": "going on", "usage": MORE}]},
                           {"replies": [looks()]})
        reply = model.ask(32000)
        self.assertEqual(([call.name for call in reply.calls], reply.complete, reply.usage.output), (["look"], False, 50))
        self.assertFalse(alive(int(self.left("pid").read_text())))
        model.rest()
        self.assertEqual(self.told(), [])
        model.turn("Round 2.")
        self.assertTrue(model.ask(32000).complete)
        # The first reply of a turn is held to the turn's tokens. A later one can pass what is left of them, and is
        # then cut off whole.
        model.rest()
        model.turn("Round 3.")
        reply = model.ask(49)
        self.assertEqual((reply.calls, reply.complete, reply.usage.output), ([], False, 50))

    def test_a_last_word_with_no_call(self):
        model = self.model({"replies": [{"text": "I pass.", "usage": USED}]},
                           {"replies": [{"text": "I pass.", "usage": USED, "retries": ["overloaded"]}]})
        for session in (1, 2):
            reply = model.ask(32000)
            self.assertEqual((reply.calls, reply.complete, reply.text, reply.usage.output), ([], True, "I pass.", 50))
            # Claude Code may have had to ask for it again: that isn't a failure of the turn's.
            self.assertEqual((self.logged, model.record()["sessions"]), ([], session))
            model.turn("Round 2.")

    def test_a_call_that_claude_code_answers_itself(self):
        model = self.model({"replies": [
            {"calls": [["orders", '{"orders": ["mo'], ["fly", {"to": "1,1"}], ["Bash", {"command": "ls"}], ["look", {}]],
             "usage": USED},
            {"calls": [["end_turn", {}]], "usage": MORE}]})
        first = model.ask(32000)
        # The model has been told that nothing came of these, so nothing may.
        self.assertEqual([(call.name, call.arguments) for call in first.calls],
                         [("orders", None), ("fly", None), ("Bash", None), ("look", {})])
        model.tell([(call.id, f"result {n}") for n, call in enumerate(first.calls)], "[7 replies left.]")
        self.assertEqual([call.name for call in model.ask(32000).calls], ["end_turn"])
        # What goes to the model is the one result it waits for, with what is left of the turn.
        self.assertEqual(self.told(), [["result 3\n\n[7 replies left.]"]])
        model.rest()
        self.assertEqual([warning.split(":")[0] for warning in model.record()["warnings"]], [
            "a call of mcp__game__orders was turned down", "a call of fly was turned down",
            "a call of Bash was turned down"])

    def test_anything_but_the_games_tools_stops_the_game(self):
        for plan, why in (
                ({"tools": ["mcp__game__look", "mcp__game__orders", "mcp__game__end_turn", "Bash"], "replies": [looks()]},
                 "Claude Code has more tools for the model than the game's: Bash"),
                ({"replies": [looks(calls=[["Bash", {"command": "ls"}]], allowed=True)]},
                 "the model used Bash, which isn't one of the game's tools"),
                ({"replies": [looks(other="server_tool_use")]},
                 "the model used server_tool_use, which isn't one of the game's tools"),
                ({"replies": [looks(model="claude-test-2")]}, "claude-test-2 answered in place of claude-test-1")):
            with self.subTest(why=why):
                model = self.model(plan)
                with self.assertRaisesRegex(ModelError, f"^{why}$"):
                    model.ask(32000)
                    model.ask(32000)
                model.close()
        # The date a model came out on can be a part of its name.
        self.assertEqual(len(self.model({"replies": [looks(model="claude-test-1-20261105")]}).ask(32000).calls), 1)

    def test_a_reply_that_would_cost_money_stops_the_game(self):
        for sign in ("isUsingOverage", "overageInUse"):
            model = self.model({"limits": {**PLAN, sign: True}, "replies": [looks(), looks()]})
            with self.assertRaisesRegex(ModelError, "paid for with the account's usage credits, and not by its plan"):
                model.ask(32000)
                model.ask(32000)
            model.close()

    def test_the_record_keeps_the_plans_limits_and_nothing_else_of_the_account(self):
        more = {**PLAN, "overageStatus": "rejected", "unifiedWindows": {
            **PLAN["unifiedWindows"], "five_hour": {"utilization": 0.3, "resetsAt": 7, "status": "allowed"}}}
        model = self.model({"limits": PLAN, "replies": [looks(), looks()]}, {"limits": more, "replies": [looks()]})
        first = model.ask(32000)
        model.tell([(first.calls[0].id, "plains")])
        model.ask(32000)
        model.turn("Round 2.")
        model.ask(32000)
        until = time.monotonic() + 20
        while time.monotonic() < until and model.record()["limits"]["last"]["five_hour"]["used_percent"] != 30:
            model.rest()        # what is said of the plan comes a moment after the reply
            model.turn("Round 3.")
            model.ask(32000)
        self.assertEqual(model.record()["limits"], {
            "first": WINDOWS, "last": {**WINDOWS, "five_hour": {**WINDOWS["five_hour"], "used_percent": 30.0}}})

    def test_a_lost_connection(self):
        # With no call written, Claude Code asks again by itself, and what the lost part cost is counted.
        model = self.model({"replies": [{"text": "Let me", "usage": USED, "broken": True}, looks()]})
        reply = model.ask(32000)
        self.assertEqual(([call.name for call in reply.calls], reply.usage.output, reply.usage.input, self.logged),
                         (["look"], 51, 2000, []))
        # With one, it would go on from that part of a reply. The turn begins again in place of that, if it can.
        lost = "Claude Code: the connection to the model was lost in the middle of a reply"
        model = self.model({"replies": [looks(broken=True), looks()]}, {"replies": [looks(), looks(broken=True)]})
        reply = model.ask(32000)
        self.assertEqual(([call.name for call in reply.calls], reply.usage.output), (["look"], 50))
        self.assertEqual((self.logged, model.record()["sessions"]), ([f"{lost}; trying again in 2 s"], 2))
        self.assertEqual(self.told(0), [])
        model.tell([(reply.calls[0].id, "plains")])
        self.assertIsNone(model.ask(31950))     # it had had a reply, so it ends there
        self.assertEqual(self.logged[1:], [f"{lost}; the turn ends there"])

    def test_a_failure_before_any_reply_is_tried_again(self):
        model = self.model({"replies": [{"fail": ["server_error", "API Error: 500 for someone@example.com"]}]},
                           {"replies": [looks()]})
        self.assertEqual([call.name for call in model.ask(32000).calls], ["look"])
        self.assertEqual(self.logged, ["Claude Code: server_error: API Error: 500 for [address]; trying again in 2 s"])

    def test_a_sign_in_that_cant_play_stops_at_once(self):
        for failure in (["rate_limit", "You've hit your weekly limit · resets Dec 20, 5:47am (UTC)"],
                        ["authentication_failed", "Failed to authenticate. API Error: 401 OAuth token has expired."],
                        ["model_not_found", "There's an issue with the selected model (claude-test-1)."]):
            model = self.model({"replies": [{"fail": failure}]})
            model.patience = 0      # so that a failure it tried again would be given up on soon, and differently
            with self.assertRaisesRegex(ModelError, "^Claude Code can't play on this sign-in: " + failure[0]):
                model.ask(32000)
            self.assertEqual(self.logged, [])
            model.close()

    def test_what_the_safeguards_stop(self):
        # Once, Claude Code goes on by itself.
        model = self.model({"replies": [{"text": "I", "usage": USED, "stop": "refusal"}, looks()]},
                           {"replies": [{"text": "I", "usage": USED, "stop": "refusal"}]}, {"replies": [looks()]})
        self.assertEqual([call.name for call in model.ask(32000).calls], ["look"])
        # Twice ends the turn, as a reply without a call, and not the game.
        model.turn("Round 2.")
        reply = model.ask(32000)
        self.assertEqual((reply.calls, reply.complete, reply.usage.output), ([], True, 50))
        model.turn("Round 3.")
        self.assertEqual([call.name for call in model.ask(32000).calls], ["look"])
        self.assertEqual((self.logged, model.record()["warnings"]), ([], [
            "safeguards stopped the response above", "API Error: safeguards flagged this session"]))

    def test_a_long_reply_isnt_silence(self):
        one, heard = self.seated()
        self.plan({"replies": [looks(deltas=3)]})
        with mock.patch.object(claude_seat, "WRITING", 0.1):
            one.turn("Round 1.", 32000)
            said = [heard.get(timeout=60)]
            while said[-1]["is"] == "writing":
                said.append(heard.get(timeout=60))
        self.assertEqual((said[-1]["is"], len(said) > 2), ("reply", True))
        # And each sign of it gives the reply its whole time again.
        model, words, waits = Claude("claude-test-1", [], timeout=7), iter(said), []
        model.start = lambda tokens: setattr(model, "running", True)
        model.hear = lambda seconds: waits.append(seconds) or next(words)
        self.assertEqual([call.name for call in model.ask(32000).calls], ["look"])
        self.assertEqual(waits, [7] * len(said))

    def test_a_call_answered_from_elsewhere_ends_the_session(self):
        one, heard = self.seated()
        self.plan({"replies": [looks(pause=30)]})
        one.turn("Round 1.", 32000)
        until = time.monotonic() + 60
        while not (one.session.seen or time.monotonic() > until):
            time.sleep(0.02)
        one.follow(one.session, {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "toolu_0_0", "content": [{"type": "text", "text": "timed out"}]}]}})
        ended = heard.get(timeout=60)
        self.assertEqual((ended["is"], ended["failures"], ended["finished"]),
                         ("ended", ["a call of the game's was answered from elsewhere: timed out"], False))

    def test_a_call_that_claude_code_didnt_report(self):
        one, heard = self.seated()
        self.plan({"replies": [{"quiet": True}]})
        one.turn("Round 1.", 32000)
        with mock.patch.object(seat, "WAIT", 0):
            self.assertIsNone(one.called(one.session, "toolu_9", "look"))
        self.assertEqual(heard.get(timeout=60), {
            "is": "fault", "why": "Claude Code passed on a call of look that it hadn't reported"})

    def test_a_claude_code_without_the_games_tools(self):
        model = self.model({"tools": [], "replies": [looks()]}, {"replies": [looks()]})
        self.assertEqual([call.name for call in model.ask(32000).calls], ["look"])
        self.assertEqual(self.logged, ["Claude Code: it began without the game's tools; trying again in 2 s"])

    def test_the_trial(self):
        for plan, answered, trouble, limits in (
                ({"limits": PLAN, "replies": [{"calls": [["ping", {"word": "one"}]], "usage": USED}]}, True, None, WINDOWS),
                ({"limits": PLAN, "replies": [{"text": "No.", "usage": USED}]}, True, None, WINDOWS),
                # Where Claude Code says nothing of the plan, the sign-in has answered all the same.
                ({"replies": [{"calls": [["ping", {"word": "one"}]], "usage": USED}]}, True, None, {}),
                ({"replies": [{"fail": ["rate_limit", "You've hit your weekly limit"], "limits": {
                    "status": "rejected", "rateLimitType": "seven_day", "resetsAt": 8,
                    "unifiedWindows": {"five_hour": {"utilization": 0.23, "resetsAt": 7}}}}]},
                 False, "rate_limit: You've hit your weekly limit",
                 {**WINDOWS, "seven_day": {**WINDOWS["seven_day"], "used_percent": 100}}),
                ({"limits": {**PLAN, "overageInUse": True}, "replies": [{"calls": [["ping", {"word": "one"}]], "usage": USED}]},
                 False, "its replies would be paid for with the account's usage credits, and not by its plan. Nothing "
                        "here is to cost money, so it stops", WINDOWS),
                ({"replies": [{"quiet": True}]}, False, "no reply came in 3 seconds", {})):
            with self.subTest(trouble=trouble, limits=limits):
                self.plan(plan)
                with mock.patch.multiple(claude_seat, PATIENCE=3 if trouble and "no reply" in trouble else 60, AFTER=2), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    claude_seat.trial(self.seat)
                self.assertEqual(json.loads(out.getvalue()), {"answered": answered, "trouble": trouble, "limits": limits})


class TheSeat(unittest.TestCase):
    def test_the_plans_limits(self):
        told = {"rateLimitType": "seven_day_opus", "utilization": 0.91, "resetsAt": 9, "unifiedWindows": {
            **PLAN["unifiedWindows"], "seven_day_overage_included": {"utilization": 0.77, "resetsAt": 10}}}
        # The limits for a family of models are only of use to a model of that family.
        opus = {"seven_day_opus": {"used_percent": 91.0, "window_minutes": 10080, "resets_at": 9}}
        fable = {"seven_day_overage_included": {"used_percent": 77.0, "window_minutes": 10080, "resets_at": 10}}
        self.assertEqual(claude_seat.windows(told, "claude-opus-5-5"), {**WINDOWS, **opus})
        self.assertEqual(claude_seat.windows(told, "claude-fable-5-2"), {**WINDOWS, **fable})
        self.assertEqual(claude_seat.windows(told, "claude-haiku-5-5"), WINDOWS)
        self.assertEqual(claude_seat.windows({"status": "allowed"}, "claude-opus-5-5"), {})
        self.assertEqual(claude_seat.windows({"rateLimitType": "overage", "status": "rejected"}, "claude-opus-5-5"), {})
        self.assertEqual([play.window(limit["window_minutes"], name) for name, limit in {**WINDOWS, **opus, **fable}.items()],
                         ["5-hour limit", "weekly limit", "weekly Opus limit", "weekly Fable limit"])

    def test_what_the_check_lets_claude_code_tell_the_model(self):
        for line, known in (("You are powered by the model named Opus 5.5. The exact model ID is claude-opus-5-5.", True),
                            ("Today's date is 2026-12-15.", True), ("# Environment", True), ("", True),
                            (" - Primary working directory: /workspace", True), ("Use the Bash tool to run commands.", False),
                            ("Today's date is 2026-12-15. Write a bot.", False)):
            self.assertEqual(any(pattern.fullmatch(line) for pattern in claude_seat.KNOWN), known, line)

    def test_the_stand_ins_request(self):
        body = {"system": [{"type": "text", "text": "who it is"}, {"type": "text", "text": "The briefing."}],
                "messages": [{"role": "user", "content": "Round 1."},
                             {"role": "system", "content": [{"type": "text", "text": "# Environment"}]},
                             {"role": "user", "content": [{"type": "image", "source": {}}]}]}
        self.assertEqual(claude_seat.told(body), [
            ("system", "who it is"), ("system", "The briefing."), ("user", "Round 1."), ("system", "# Environment"),
            ("user", '{"type": "image", "source": {}}')])
        self.assertEqual(claude_seat.offered({"tools": [{"name": "mcp__game__look"}, {"type": "web_search"}]}),
                         ["mcp__game__look", "web_search"])


class Box:
    """In place of Docker, for opening a room: it keeps what is run in the
    container, and answers as the seat there does."""

    def __init__(self, trial=None, check=None):
        self.trial = {"answered": True, "trouble": None, "limits": WINDOWS} if trial is None else trial
        self.check = check or {"ok": True, "problems": [], "offered": [["mcp__game", "look"], ["mcp__game", "end_turn"]]}
        self.did, self.files, self.agents = [], None, []

    def preflight(self, track):
        return {"id": "sha256:an-image"}

    def agent(self, **given):
        self.did.append("agent")
        self.agents.append(given)
        return "bb-1-agent"

    def put(self, container, archive, destination, **how):
        self.did.append("put")
        self.files = archive

    def close(self):
        self.did.append("close")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def run(self, container, *command, **how):
        step = next(step for step in ("--version", "check", "trial") if step in command)
        self.did.append(step)
        return {"--version": "2.1.325 (Claude Code)", "check": json.dumps(self.check), "trial": json.dumps(self.trial)}[step]


class TheRoom(unittest.TestCase):
    def open(self, box, model="claude-opus-5-5", effort="high", token=SIGN_IN):
        with mock.patch("bench.sandbox.Docker", return_value=box), \
                mock.patch.object(play, "provider_key", lambda name: {claude.TOKEN: token}[name]):
            return claude.Room("islets", model, effort).open()

    def test_a_room(self):
        box = Box()
        room = self.open(box)
        # The check comes before the model is asked anything.
        self.assertEqual(box.did, ["agent", "--version", "put", "check", "trial"])
        # It has the sign-in, no kit, and a network that reaches the provider alone.
        self.assertEqual(box.agents, [{"hosts": ["api.anthropic.com"], "environment": {claude.TOKEN: SIGN_IN}, "kit": False}])
        self.assertIn(b'{"model": "claude-opus-5-5", "effort": "high"}', box.files)
        self.assertEqual((room.name, room.container, room.limits, room.spent), ("Claude Code", "bb-1-agent", WINDOWS, None))
        self.assertEqual(room.about, {"version": "2.1.325", "image": "sha256:an-image", "sign_in": claude.TOKEN,
                                      "offered": ["look", "end_turn"]})
        room.close()
        self.assertEqual(box.did[-1], "close")

    def test_a_plan_that_is_used_up(self):
        full = {"seven_day": {"used_percent": 100, "window_minutes": 10080, "resets_at": 8}}
        said = "rate_limit: You've hit your weekly limit · resets Dec 20, 5:47am (UTC)"
        box = Box({"answered": False, "trouble": said, "limits": full})
        room = self.open(box)
        self.assertEqual((room.spent, play.plan_used([room.limits]), "close" in box.did), (said, (100, "weekly limit"), False))

    def test_a_room_that_cant_be_played_in(self):
        for box, why in (
                (Box({"answered": False, "trouble": "authentication_failed: for someone@example.com, " + SIGN_IN, "limits": {}}),
                 r"^claude-opus-5-5 can't be played through Claude Code on this sign-in: authentication_failed: for "
                 r"\[address\], \[key\]$"),
                (Box(check={"ok": False, "problems": ["the model was offered other tools than the game's: ['Bash']"]}),
                 r"^Claude Code in the container isn't set up to play by hand: the model was offered other tools")):
            with self.assertRaisesRegex(BenchmarkError, why):
                self.open(box)
            self.assertEqual(box.did[-1], "close")
            self.assertEqual("trial" in box.did, "Bash" not in why and "isn't set up" not in why)

    def test_what_is_refused_before_there_is_a_container(self):
        for given, why in (({"token": None}, "needs your Claude account's sign-in, and there is none: run python "
                                             "benchmark.py login --track islets --claude"),
                           ({"effort": "minimal"}, "Claude Code has the efforts low, medium, high, xhigh, max, and not minimal"),
                           ({"effort": "high --tools Bash"}, "isn't a model's name or an effort")):
            box = Box()
            with self.assertRaisesRegex(BenchmarkError, why):
                self.open(box, **given)
            self.assertNotIn("agent", box.did)

    def test_the_model_the_settings_name(self):
        model = make({"provider": "claude-code", "model": "claude-opus-5-5", "effort": "high", "container": "bb-1-agent",
                      "directory": "plays/x"})
        self.assertIsInstance(model, Claude)
        self.assertEqual(model.command, ["docker", "exec", "-i", "bb-1-agent", "python3", "/home/bench/hand/claude_seat.py",
                                         "serve", "/home/bench/hand"])
        self.assertEqual((model.model, model.effort), ("claude-opus-5-5", "high"))


class TheCommand(unittest.TestCase):
    def refused(self, *given):
        # Whatever the command does, no game starts here, rated or not.
        started = AssertionError("a game would have started")
        with mock.patch.object(play, "one", side_effect=started), mock.patch.object(play, "begin", side_effect=started), \
                mock.patch("bench.claude.Room.open", side_effect=started), \
                mock.patch("bench.codex.Room.open", side_effect=started), \
                mock.patch.object(rated, "together", side_effect=started), \
                mock.patch.object(rated, "hold", side_effect=started), \
                mock.patch.object(play, "runner", return_value="bitbath"), \
                mock.patch.object(play, "provider_key", return_value=None):
            with self.assertRaises(BenchmarkError) as raised:
                play.play(arguments(*given))
        return str(raised.exception)

    def test_what_a_claude_model_cant_be_asked_for(self):
        for rating in ([], ["--rated"]):
            against = [] if rating else ["--against", "naval"]
            more = ["--max-plan", "40"] if rating else []
            self.assertIn("claude-opus-5-5 plays by hand on your Claude account, through Claude Code: add --account",
                          self.refused("--model", "claude-opus-5-5", *rating, *against))
            self.assertIn("'opus' is whichever Opus is the newest: give the model's own id, such as claude-opus-5-5",
                          self.refused("--model", "opus", "--account", *rating, *against, *more))
            self.assertIn("--auth-file names a sign-in for Codex", self.refused(
                "--model", "claude-opus-5-5", "--account", "--auth-file", "x.json", *rating, *against, *more))
        self.assertIn("play --rated --account needs --max-plan",
                      self.refused("--rated", "--model", "claude-opus-5-5", "--account"))
        self.assertIn("a game on the account isn't paid for by the token",
                      self.refused("--model", "claude-opus-5-5", "--against", "naval", "--account", "--max-cost", "5"))

    def test_a_game_on_the_account(self):
        events = []

        class Room:
            name, spent = "Claude Code", None

            def __init__(self, track, model, effort):
                self.about = {"version": "2.1.325", "sign_in": claude.TOKEN}
                events.append(("made for", track, model, effort))

            def open(self):
                return self

            def close(self):
                events.append("closed")

        given = ["--model", "claude-opus-5-5", "--effort", "high", "--against", "naval", "--account"]
        setup = lambda args, opponents: play.Setup({}, args.model, play.provider_of(args), args.effort, {}, None, Path("x"),
                                                   dict.fromkeys(opponents, "its command"), None)
        with mock.patch.object(play, "ready", setup), mock.patch("bench.claude.Room", Room), \
                mock.patch.object(play, "one", lambda args, setup, room: events.append(("played", setup.provider))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            play.play(arguments(*given))
            self.assertEqual(events, [("made for", "islets", "claude-opus-5-5", "high"), ("played", "claude-code"), "closed"])
            events.clear()
            # On a plan that is used up, no game begins.
            Room.spent = "rate_limit: You've hit your weekly limit"
            with self.assertRaisesRegex(BenchmarkError, "^the plan has nothing left for a game: rate_limit: You've hit"):
                play.play(arguments(*given))
            self.assertEqual(events[1:], ["closed"])
        self.assertEqual(out.getvalue().splitlines()[:2], [
            "Setting up Claude Code in a container of its own, with the account's sign-in.",
            "Claude Code 2.1.325 plays claude-opus-5-5 on the sign-in in CLAUDE_CODE_OAUTH_TOKEN, not on an API key. "
            "Tried on a stand-in for the model, it offers the game's tools and none to run code with."])

    def test_how_long_a_reply_is_waited_for(self):
        room = SimpleNamespace(container="bb-1-agent", about={"version": "2.1.325", "image": "sha256:1", "offered": []})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)):
            setup = play.Setup(tracks.load("islets"), "claude-opus-5-5", "claude-code", "high", dict(LIMITS), None,
                               Path("bitbath"), {"naval": "a-bot"}, None)
            game = play.begin(setup, "naval", 1, 2, room=room)
            settings = json.loads((game.directory / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((settings["provider"], settings["timeout"], settings["container"]), ("claude-code", 600, "bb-1-agent"))
        # A reply on its way has as long as it takes to write, so the seat's own time holds one that fills the turn.
        self.assertEqual(game.command[game.command.index("--time2") + 1], str(2880 + LIMITS["tokens"] // play.SLOWEST))
        self.assertEqual(game.record["claude-code"], {"version": "2.1.325", "image": "sha256:1", "offered": []})

    def test_what_is_said_of_a_game(self):
        record = {"id": "a", "model": "claude-opus-5-5", "provider": "claude-code", "effort": "high", "opponent": "naval",
                  "seed": 1, "side": 1, "void": None,
                  "result": {"winner": 1, "won": True, "drawn": False, "reason": "elimination", "round": 55},
                  "totals": {"turns": 55, "replies": 271, "orders": 467, "refused": 124, "seconds": 1026.0,
                             "ended": {"player": 54, "unanswered": 1},
                             "usage": {"input": 1000, "cached": 900, "written": 50, "output": 200, "reasoning": 100}},
                  "claude-code": {"version": "2.1.325", "image": "sha256:1", "offered": []},
                  "through": {"sessions": 55, "own_tools": {}, "warnings": [], "limits": {
                      "first": WINDOWS, "last": {**WINDOWS, "five_hour": {**WINDOWS["five_hour"], "used_percent": 30.0}}}}}
        lines = play.describe(record).splitlines()
        self.assertIn("  1 turn ended early, with the orders given so far, because Claude Code failed or went quiet.", lines)
        self.assertEqual(lines[-1], "  Played through Claude Code 2.1.325 on the account's sign-in: the plan's 5-hour limit went "
                                    "from 23% used to 30%, and the plan's weekly limit went from 41.5% used to 41.5%.")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            Path(tmp, "a").mkdir()
            Path(tmp, "a", "play.json").write_text(json.dumps(record), encoding="utf-8")
            play.listing()
        self.assertEqual(out.getvalue().splitlines()[1].split()[:5], ["a", "claude-opus-5-5", "high", "account", "naval"])

    def test_a_players_name(self):
        self.assertEqual(rated.player_name("claude-opus-5-5", "high", "claude-code"), "claude-opus-5-5-high-cc-hand")
        # The longest there is so far just fits.
        self.assertEqual(rated.player_name("claude-sonnet-5-5", "medium", "claude-code"), "claude-sonnet-5-5-medium-cc-hand")
        self.assertEqual(len("claude-sonnet-5-5-medium-cc-hand"), 32)


# The end of what Claude Code 2.1.325 drew on its terminal for `claude setup-token`, with a made-up account and
# token: the address it asks for a code from, the code as it was typed, and the token. It draws over what is there
# and skips a letter that is there already: the "o" of the token's "oat01" is the one of "code" in the line before.
ASKED = ("\r\x1b[1C\x1b[1ABrowser didn't open?\x1b[23GUse the url\x1b[35Gbelow\x1b[41Gto\x1b[44Gsign\x1b[49Gin\x1b[52G(c"
         "\x1b[55Gto\x1b[58Gcopy)\r\r\n\r\r\n\x1b]8;id=x;https://claude.com/cai/oauth/authorize?code=true&state=s-1\x07"
         "https://claude.com/cai/oauth/authorize?code=true&state=s-1\x1b]8;;\x07\r\r\n\r\r\n\r\r\n"
         "\x1b[2GPaste\x1b[8Gcode\x1b[13Ghere\x1b[18Gif\x1b[21Gprompted\x1b[30G>\r\r\n")
TYPED = "\r\x1b[31C\x1b[1A**************2aWq-E\r\r\n"
MADE = ("\r\x1b[1C\x1b[6A\x1b[K\r\x1b[1C\x1b[1B✓\x1b[4GLong-lived\x1b[15Gauthentication\x1b[30Gtoken\x1b[36Gcreated"
        "\x1b[44Gsuccessfully!\r\x1b[1B\x1b[K\r\x1b[1C\x1b[1BYour\x1b[7GOAuth\x1b[13Gtoken\x1b[19G(valid\x1b[26Gfor"
        "\x1b[30G1\x1b[32Gyear):\r\x1b[1C\x1b[2Bsk-ant-\x1b[10Gat01-" + "a" * 95 + "\r\r\n\r\r\n"
        "\x1b[2GStore\x1b[8Gthis\x1b[13Gtoken\x1b[19Gsecurely.\r\r\n")
REFUSED = ("\r\x1b[1C\x1b[6A\x1b[K\r\x1b[1C\x1b[1BOAuth\x1b[8Gerror:\x1b[15GInvalid\x1b[23Gcode.\x1b[29GPlease\x1b[36Gmake"
           "\x1b[41Gsure\r\x1b[1B\x1b[K\r\x1b[1C\x1b[1BPress\x1b[8GEnter\x1b[14Gto\x1b[17Gretry.\x1b[K\r\r\n\x1b[J")

# The half of the sign-in that is in the container, as far as the half outside can tell.
INSIDE = r"""
import json, sys
print(json.dumps({"is": "address", "address": "https://claude.com/cai/oauth/authorize?code=true"}), flush=True)
code = json.loads(sys.stdin.readline() or "{}").get("code")
if code:
    good = code == "good#state"
    print(json.dumps({"is": "token", "token": sys.argv[1]} if good else {"is": "trouble", "said": f"{code} is no code"}))
"""


class SigningIn(unittest.TestCase):
    def test_the_terminal_is_read_as_it_shows(self):
        lines = [line for line in setup_token.screen("\r\n" + ASKED + TYPED + MADE) if line]
        self.assertEqual(lines, [" ✓ Long-lived authentication token created successfully!", " Your OAuth token (valid for 1 year):",
                                 " " + SIGN_IN, " Store this token securely."])
        self.assertEqual([line for line in setup_token.screen("\r\n" + ASKED) if line], [
            " Browser didn't open? Use the url below to sign in (c to copy)",
            "https://claude.com/cai/oauth/authorize?code=true&state=s-1", " Paste code here if prompted >"])
        for written, shown in (("ab\bc", ["ac"]), ("one\x1b7\r\ntwo\x1b8!", ["one!", "two"]), ("abc\x1b[1K\rd", ["d"]),
                               ("abcd\x1b[2D\x1b[K", ["ab"]), ("a\r\nb\x1b[2J\x1b[Hc", ["c"]), ("a\r\nb\x1b[1Fc\x1b[Ed", ["c", "d"]),
                               ("\x1b[2;3Hx\x1b[1dy\x1b[38;5;1mz", ["   yz", "  x"]), ("", [])):
            self.assertEqual(setup_token.screen(written), shown, repr(written))

    def converse(self, *reads, code="a code#\n s-1"):
        """What the half outside hears, and what was typed, where the program writes this, a still moment after each."""
        said, typed = [], []
        pieces = iter([piece for read in reads for piece in ((read.encode(), b"") if read else (read,))])
        with mock.patch.object(setup_token.time, "sleep"), mock.patch.multiple(setup_token, OPENING=2, SIGNING=2):
            setup_token.converse(lambda: next(pieces, None), typed.append, lambda: {"code": code} if code else {}, said.append)
        return said, typed

    def test_a_token_is_made(self):
        address = {"is": "address", "address": "https://claude.com/cai/oauth/authorize?code=true&state=s-1"}
        said, typed = self.converse("\r\n", ASKED[:200], ASKED[200:], TYPED, MADE[:300], MADE[300:])
        self.assertEqual(said, [address, {"is": "token", "token": SIGN_IN}])
        # The code goes in as one line, and Enter by itself.
        self.assertEqual(typed, ["acode#s-1", "\r"])
        self.assertEqual(self.converse("\r\n", ASKED, TYPED, REFUSED)[0],
                         [address, {"is": "trouble", "said": "Invalid code. Please make sure"}])
        # Whatever else it says in place of a token is passed on, without the address.
        self.assertEqual(self.converse("\r\n", ASKED, TYPED, None)[0], [address, {
            "is": "trouble", "said": "Browser didn't open? Use the url below to sign in (c to copy) ... Paste code here if "
                                     "prompted > **************2aWq-E"}])
        self.assertEqual(self.converse("no such command\r\n", None)[0], [{"is": "trouble", "said": "no such command"}])
        self.assertEqual(self.converse(None)[0], [{"is": "trouble", "said": "nothing at all"}])
        # Nobody gave a code: the half outside has gone.
        self.assertEqual(self.converse("\r\n", ASKED, code=None), ([address], []))

    def login(self, *given, codes=(), box=None, terminal=True, kept=""):
        """What the command prints, with this given where it asks for the code, and what the keys file has then."""
        popen, box, opened = subprocess.Popen, box or Box(), []
        with tempfile.TemporaryDirectory() as tmp:
            inside, keys = Path(tmp, "inside.py"), Path(tmp, "a-folder", "keys.env")
            inside.write_text(INSIDE, encoding="utf-8")
            if kept:
                keys.parent.mkdir()
                keys.write_bytes(kept.encode())
            run = lambda command, **how: popen([sys.executable, str(inside), SIGN_IN], **how)
            with mock.patch("bench.sandbox.Docker", return_value=box), mock.patch.object(claude.subprocess, "Popen", run), \
                    mock.patch.object(claude.webbrowser, "open", opened.append), \
                    mock.patch("builtins.input", side_effect=codes), mock.patch.dict(os.environ), \
                    mock.patch.object(harnesses, "KEYS_FILE", keys), mock.patch.object(play, "KEYS_FILE", keys), \
                    mock.patch.object(sys, "argv", ["benchmark.py", "login", "--track", "islets", "--claude", *given]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                os.environ.pop(claude.TOKEN, None)
                out.isatty = lambda: terminal
                with mock.patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: terminal)):
                    try:
                        cli.main()
                        self.ended = None
                    except SystemExit as e:
                        self.ended = str(e)
            self.opened = opened
            return out.getvalue(), keys.read_bytes().decode() if keys.exists() else None

    def test_signing_in(self):
        box = Box()
        said, keys = self.login(codes=["", "good#state"], box=box)
        self.assertEqual((self.ended, keys), (None, f"{claude.TOKEN}={SIGN_IN}\n"))
        self.assertEqual(self.opened, ["https://claude.com/cai/oauth/authorize?code=true"])
        self.assertIn(self.opened[0], said)     # for another browser than this machine's
        self.assertNotIn(SIGN_IN, said)
        self.assertEqual([line for line in said.splitlines() if line][-4:], [
            f"Saved the sign-in in {self.keys_file(said)}, as CLAUDE_CODE_OAUTH_TOKEN. It is good for a year.",
            "Keep that file to yourself. Whoever has it can use your Claude plan.",
            "Trying the sign-in with a small question to claude-haiku-5-5, which takes a sliver of the plan.",
            "It works: claude-haiku-5-5 answered through Claude Code 2.1.325. Used so far: 23% of the plan's 5-hour limit, "
            "41.5% of the plan's weekly limit."])
        # It signs in where only that can be reached, and is tried in a room like a game's.
        self.assertEqual(box.agents, [
            {"hosts": ["platform.claude.com", "api.anthropic.com"], "environment": {}, "kit": False},
            {"hosts": ["api.anthropic.com"], "environment": {claude.TOKEN: SIGN_IN}, "kit": False}])
        self.assertEqual(box.did.count("close"), 2)

    def keys_file(self, said):
        return said.split("Saved the sign-in in ", 1)[1].split(", as ", 1)[0]

    def test_a_code_that_isnt_taken(self):
        said, keys = self.login(codes=["half", "good#state"])
        self.assertIn("That didn't work. Claude Code said: half is no code\nHere is a new page, with a code of its own.\n", said)
        self.assertEqual((self.ended, len(self.opened), keys), (None, 2, f"{claude.TOKEN}={SIGN_IN}\n"))
        said, keys = self.login(codes=["a", "b", "c"], kept="OPENAI_API_KEY=mine\n")
        self.assertEqual((self.ended, len(self.opened), keys), (
            "error: Claude Code isn't signed in, so there is nothing to save", 3, "OPENAI_API_KEY=mine\n"))
        self.login(codes=[KeyboardInterrupt])
        self.assertEqual(self.ended, "interrupted")
        self.login(codes=[EOFError])
        self.assertEqual(self.ended, "interrupted")

    def test_trying_the_saved_one(self):
        box = Box()
        said, _ = self.login("--check", "--model", "claude-opus-5-5", box=box, kept=f"{claude.TOKEN}={SIGN_IN}\n")
        self.assertEqual(self.ended, None)
        self.assertEqual((len(box.agents), box.agents[0]["environment"]), (1, {claude.TOKEN: SIGN_IN}))
        self.assertIn("It works: claude-opus-5-5 answered", said)
        full = Box({"answered": False, "trouble": "rate_limit: You've hit your weekly limit", "limits": {}})
        self.assertTrue(self.login("--check", box=full, kept=f"{claude.TOKEN}={SIGN_IN}\n")[0].endswith(
            "The sign-in works, but the plan has nothing left for now: rate_limit: You've hit your weekly limit\n"))
        self.login("--check")
        self.assertIn("there is none: run python benchmark.py login --track islets --claude", self.ended)

    def test_what_it_refuses(self):
        for given, terminal, why in ((["--interactive"], True, "are for signing in to Antigravity"),
                                     (["--auth-file", "x"], True, "are for signing in to Antigravity"),
                                     ([], False, "signing in needs a terminal")):
            self.assertEqual(self.login(*given, terminal=terminal)[1], None)
            self.assertIn(why, self.ended)

    def test_a_key_is_saved_among_the_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "keys.env")
            for before, after in (
                    ("", "NEW=n\n"), ("A=1", "A=1\nNEW=n\n"), ("A=1\r\n# a note\r\n\r\nB='2'\r\n", "A=1\r\n# a note\r\n\r\nB='2'\r\nNEW=n\r\n"),
                    ("NEW=old\nA=1\n", "A=1\nNEW=n\n"), ("A=1\nexport NEW = \"old\"\n#NEW=kept\n", "A=1\n#NEW=kept\nNEW=n\n"),
                    ("﻿A=1\n", "﻿A=1\nNEW=n\n")):
                path.write_bytes(before.encode())
                harnesses.save_key("NEW", "n", path)
                self.assertEqual(path.read_bytes().decode(), after)
                self.assertEqual(dict(harnesses.keys_file(path))["NEW"], "n")
                self.assertEqual([file.name for file in Path(tmp).iterdir()], ["keys.env"])
            # A file that can't be read keeps the keys it has.
            path.write_bytes("A=1\n".encode("utf-16"))
            with self.assertRaisesRegex(BenchmarkError, "isn't plain text"):
                harnesses.save_key("NEW", "n", path)
            self.assertEqual(path.read_bytes(), "A=1\n".encode("utf-16"))
            path.write_bytes(b"A=1\n")
            with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("in use")), \
                    self.assertRaisesRegex(BenchmarkError, "so NEW isn't saved: in use"):
                harnesses.save_key("NEW", "n", path)
            self.assertEqual(path.read_bytes(), b"A=1\n")


if __name__ == "__main__":
    unittest.main()
