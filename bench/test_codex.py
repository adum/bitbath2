"""Tests for a model playing by hand through Codex on an account's sign-in:
Codex's settings and the model's turns (codex.py), and the seat that runs
Codex in the container (seat.py). No Codex is needed and no container: a
script here stands in for Codex, and the seat runs as it does in a game.

    python -m unittest bench.test_codex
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
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bench import codex, play, rated, seat, tracks
from bench.codex import Codex
from bench.models import ModelError, Usage, make
from bench.player import LIMITS, Journal, Player
from bench.sandbox import ROOT, BenchmarkError, Docker
from bench.test_play import INIT, TURN_1, TURN_2, Model, Referee, arguments, end, give, no_containers, say
from bench.turn_clock import TurnClock, TurnExpired

TOOLS = [{"name": name, "description": f"The {name} tool.",
          "parameters": {"type": "object", "properties": {}, "additionalProperties": True}}
         for name in ("look", "orders", "end_turn")]

GUARD = no_containers()


def setUpModule():
    GUARD.start()


def tearDownModule():
    GUARD.stop()


# Stands in for the Codex program. It does what Codex does with a turn, as
# far as the seat can tell: names its session, starts the MCP server, keeps
# a record of the session with each response's calls and tokens, passes a
# response's first call on before the response is counted, and reports its
# events. What the model "says" is a plan, one for each session in turn.
FAKE = r'''
import json, os, subprocess, sys, time, uuid
from pathlib import Path

assert sys.argv[1] == "exec" and sys.argv[-1] == "-", sys.argv
prompt = sys.stdin.read()
plans = Path(os.environ["FAKE_PLANS"])
count = plans.with_suffix(".count")
number = int(count.read_text()) if count.exists() else 0
count.write_text(str(number + 1))
every = json.loads(plans.read_text())
plan = every[min(number, len(every) - 1)]
plans.with_suffix(f".prompt{number}").write_text(prompt)
plans.with_suffix(f".pid{number}").write_text(str(os.getpid()))

def say(event):
    print(json.dumps(event), flush=True)

def fail(message):
    say({"type": "error", "message": message})
    say({"type": "turn.failed", "error": {"message": message}})
    sys.exit(1)

thread = uuid.uuid4().hex
say({"type": "thread.started", "thread_id": thread})
if plan.get("fail"):
    fail(plan["fail"])
if plan.get("quiet"):
    if isinstance(plan["quiet"], str):
        say({"type": "error", "message": plan["quiet"]})
    time.sleep(600)
rollout = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "12" / "15" / f"rollout-2026-12-15T00-00-00-{thread}.jsonl"
rollout.parent.mkdir(parents=True, exist_ok=True)

def record(kind, payload):
    with open(rollout, "a") as f:
        f.write(json.dumps({"type": kind, "payload": payload}) + "\n")

server = subprocess.Popen(json.loads(os.environ["FAKE_MCP"]), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
sent = 0

def ask(method, params=None):
    global sent
    sent += 1
    server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": sent, "method": method, "params": params or {}}) + "\n")
    server.stdin.flush()

def answer():
    return json.loads(server.stdout.readline())

ask("server/discover")
assert "error" in answer()
ask("initialize", {"protocolVersion": "2025-06-18"})
answer()
ask("tools/list")
plans.with_suffix(".tools").write_text(json.dumps(answer()["result"]["tools"]))
total = {"input_tokens": 0, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 0,
         "reasoning_output_tokens": 0}
for index, response in enumerate(plan["responses"]):
    if response.get("again"):
        say({"type": "error", "message": response["again"]})
    if response.get("fail"):
        fail(response["fail"])
    if response.get("quiet"):
        time.sleep(600)
    calls = response.get("calls") or []
    ids = [f"call_{index}_{i}" for i in range(len(calls))]
    for name in response.get("other") or []:
        record("response_item", {"type": "function_call", "name": name, "arguments": "{}", "call_id": "other"})
    for call_id, (name, given) in zip(ids, calls):
        record("response_item", {"type": "function_call", "name": name, "namespace": "mcp__game",
                                 "arguments": json.dumps(given), "call_id": call_id})
    if response.get("text"):
        record("response_item", {"type": "message", "role": "assistant",
                                 "content": [{"type": "output_text", "text": response["text"]}]})
    if calls:
        ask("tools/call", {"name": calls[0][0], "arguments": calls[0][1], "_meta": {"callId": ids[0]}})
        time.sleep(0.3)
    for key, value in (response.get("usage") or {}).items():
        total[key] += value
    record("event_msg", {"type": "token_count", "rate_limits": {
        "primary": {"used_percent": 20.0 + index, "window_minutes": 10080, "resets_at": 7},
        "secondary": None, "credits": {"balance": "9"}, "plan_type": "pro"}})
    record("token_usage_record", {"usage": response.get("usage"), "thread_token_usage": dict(total)})
    for item in response.get("items") or []:
        say({"type": "item.completed", "item": {"id": "i", "type": item}})
    if not calls:
        say({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": response.get("text") or ""}})
        break
    results = [answer()["result"]]
    for call_id, (name, given) in list(zip(ids, calls))[1:]:
        ask("tools/call", {"name": name, "arguments": given, "_meta": {"callId": call_id}})
        results.append(answer()["result"])
    with open(plans.with_suffix(f".results{number}"), "a") as f:
        f.write(json.dumps([result["content"][0]["text"] for result in results]) + "\n")
say({"type": "turn.completed", "usage": total})
'''

USED = {"input_tokens": 1000, "cached_input_tokens": 100, "output_tokens": 50, "reasoning_output_tokens": 30}
MORE = {"input_tokens": 1100, "cached_input_tokens": 1000, "output_tokens": 40, "reasoning_output_tokens": 10}


def alive(pid):
    if os.name == "nt":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in listed
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class ThroughTheSeat(unittest.TestCase):
    """The model as the player uses it, with the seat running for real and a
    script in Codex's place."""

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(self.clear)
        (self.directory / "fake.py").write_text(FAKE, encoding="utf-8")
        for name in ("home", "seat"):
            (self.directory / name).mkdir()
        self.plans, self.seat = self.directory / "plans.json", self.directory / "seat"
        script = str(ROOT / "bench" / "seat.py")
        environment = mock.patch.dict(os.environ, {
            "BITBATH_CODEX": json.dumps([sys.executable, str(self.directory / "fake.py")]),
            "BITBATH_CODEX_CWD": str(self.directory), "CODEX_HOME": str(self.directory / "home"),
            "FAKE_PLANS": str(self.plans), "FAKE_MCP": json.dumps([sys.executable, script, "mcp", str(self.seat)])})
        environment.start()
        self.addCleanup(environment.stop)
        self.command, self.logged = [sys.executable, script, "serve", str(self.seat)], []

    def clear(self):
        # A stopped session's last program can hold a file a moment longer.
        for _ in range(50):
            shutil.rmtree(self.directory, ignore_errors=True)
            if not self.directory.exists():
                break
            time.sleep(0.1)

    def model(self, *plans):
        self.plans.write_text(json.dumps(plans), encoding="utf-8")
        # With little time to wait, so that a model that never answers fails its test soon.
        model = Codex("gpt-test", self.command, effort="medium", log=self.logged.append, sleep=lambda seconds: None,
                      errors=self.directory / "seat.log", timeout=20, patience=20)
        self.addCleanup(model.close)
        model.begin("The briefing.", TOOLS)
        return model

    def pid(self, session):
        """The process of one of the model's sessions, once it is up."""
        path, until = self.plans.with_suffix(f".pid{session}"), time.monotonic() + 60
        while not (path.exists() and path.read_text()) and time.monotonic() < until:
            time.sleep(0.02)
        return int(path.read_text())

    def told(self, session=0):
        """What the model was told its calls came to, a response a line."""
        path = self.plans.with_suffix(f".results{session}")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_reply_is_all_of_a_responses_calls_with_what_it_used(self):
        model = self.model({"responses": [
            {"calls": [["look", {"at": "1,2"}], ["orders", {"orders": ["move 1 to 2,2"]}]], "usage": USED},
            {"calls": [["end_turn", {"notes": "hold the city"}]], "usage": MORE},
            {"text": "never said", "usage": USED}]})
        model.turn("Round 1.")
        first = model.ask(32000)
        self.assertEqual([(call.name, call.arguments) for call in first.calls],
                         [("look", {"at": "1,2"}), ("orders", {"orders": ["move 1 to 2,2"]})])
        self.assertEqual((first.usage, first.complete), (Usage(1000, 100, 0, 50, 30), True))
        # Neither call was answered before the player had the whole reply.
        self.assertEqual(self.told(), [])
        model.tell([(first.calls[0].id, "a wagon"), (first.calls[1].id, "moved")], "[2 replies left.]")
        second = model.ask(31950)
        self.assertEqual([(call.name, call.arguments) for call in second.calls], [("end_turn", {"notes": "hold the city"})])
        # What the second reply used, not the session's running count.
        self.assertEqual(second.usage, Usage(1100, 1000, 0, 40, 10))
        self.assertEqual(self.told(), [["a wagon", "moved\n\n[2 replies left.]"]])
        model.rest()
        # The model had the briefing as its instructions, the report as its prompt, and the game's tools.
        self.assertEqual((self.seat / "briefing.md").read_text(encoding="utf-8"), "The briefing.")
        self.assertEqual(self.plans.with_suffix(".prompt0").read_text(), "Round 1.")
        offered = json.loads(self.plans.with_suffix(".tools").read_text())
        self.assertEqual([(tool["name"], tool["inputSchema"]) for tool in offered],
                         [(tool["name"], tool["parameters"]) for tool in TOOLS])
        # The turn over, its last call goes unanswered, and Codex with it.
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(model.record()["sessions"], 1)

    def test_the_turns_end_stops_codex(self):
        model = self.model({"responses": [{"calls": [["end_turn", {"notes": ""}]], "usage": USED},
                                          {"text": "after", "usage": USED}]})
        model.turn("Round 1.")
        model.ask(32000)
        pid = int(self.plans.with_suffix(".pid0").read_text())
        self.assertTrue(alive(pid))
        started = time.monotonic()
        model.rest()
        self.assertLess(time.monotonic() - started, 15)
        # It is stopped, and not left to end by itself, which it would in half a minute.
        while alive(pid) and time.monotonic() - started < 10:
            time.sleep(0.1)
        self.assertFalse(alive(pid))
        self.assertLess(time.monotonic() - started, 20)
        # The next turn is a new session, with nothing of the last one's.
        model.turn("Round 2.")
        self.assertEqual(model.ask(32000).usage, Usage(1000, 100, 0, 50, 30))
        self.assertEqual(self.plans.with_suffix(".prompt1").read_text(), "Round 2.")
        self.assertEqual(model.record()["sessions"], 2)

    def test_a_call_isnt_answered_while_codex_is_being_stopped(self):
        self.plans.write_text(json.dumps([{"responses": [{"calls": [["end_turn", {}]], "usage": USED},
                                                         {"text": "after", "usage": USED}]}]), encoding="utf-8")
        heard = queue.Queue()
        one = seat.Seat(self.seat, heard.put, home=self.directory / "home",
                        codex=[sys.executable, str(self.directory / "fake.py")], cwd=str(self.directory))
        self.addCleanup(one.server.close)
        one.begin("The briefing.", TOOLS)
        one.turn("Round 1.")
        self.assertEqual(heard.get(timeout=60)["is"], "reply")
        kill = seat.kill

        def slowly(process):
            time.sleep(2.5)     # long enough for the waiting call to see that the turn is over
            kill(process)

        with mock.patch.object(seat, "kill", slowly):
            one.stop()
        # Told that its call wasn't done, Codex would have asked the model what to do next.
        self.assertEqual(self.told(), [])
        self.assertFalse(alive(int(self.plans.with_suffix(".pid0").read_text())))

    def test_a_reply_past_the_turns_tokens_is_cut_off(self):
        model = self.model({"responses": [{"calls": [["orders", {"orders": ["build 0 infantry"]}]], "usage": USED}]})
        model.turn("Round 1.")
        reply = model.ask(49)
        self.assertEqual((reply.calls, reply.complete, reply.usage.output), ([], False, 50))
        model.rest()
        self.assertEqual(self.told(), [])       # and nothing of it was carried out

    def test_a_reply_within_the_turns_tokens_is_whole(self):
        model = self.model({"responses": [{"calls": [["orders", {}]], "usage": USED}]})
        model.turn("Round 1.")
        reply = model.ask(50)
        self.assertEqual(([call.name for call in reply.calls], reply.complete), (["orders"], True))

    def test_a_last_word_with_no_call(self):
        model = self.model({"responses": [{"text": "I pass.", "usage": USED}]})
        model.turn("Round 1.")
        reply = model.ask(32000)
        self.assertEqual((reply.calls, reply.complete, reply.text, reply.usage.output), ([], True, "I pass.", 50))
        # Codex may have had to ask for it again: that isn't a failure of the turn's.
        model = self.model({"responses": [{"again": "Reconnecting... 1/5", "text": "I pass.", "usage": USED}]})
        model.turn("Round 1.")
        self.assertEqual(model.ask(32000).text, "I pass.")
        self.assertEqual((self.logged, model.record()["sessions"]), ([], 1))

    def test_arguments_that_cant_be_read(self):
        model = self.model({"responses": [{"calls": [["orders", "not an object"]], "usage": USED}]})
        model.turn("Round 1.")
        self.assertIsNone(model.ask(32000).calls[0].arguments)

    def test_a_tool_that_isnt_the_games_stops_the_game(self):
        for response in ({"other": ["exec"]}, {"items": ["command_execution"]}):
            with self.subTest(response=response):
                model = self.model({"responses": [
                    {"calls": [["look", {}]], "usage": USED}, {**response, "calls": [["look", {}]], "usage": USED}]})
                model.turn("Round 1.")
                first = model.ask(32000)
                model.tell([(first.calls[0].id, "plains")])
                with self.assertRaisesRegex(ModelError, f"the model used {(response.get('other') or response.get('items'))[0]}, "
                                                        "which isn't one of the game's tools"):
                    model.ask(32000)
                model.close()

    def test_a_tool_of_codexs_own_that_reaches_nothing_is_counted(self):
        model = self.model({"responses": [{"other": ["list_mcp_resources"], "calls": [["look", {}]], "usage": USED},
                                          {"calls": [["look", {}]], "usage": USED}]})
        model.turn("Round 1.")
        first = model.ask(32000)
        model.tell([(first.calls[0].id, "plains")])
        model.ask(32000)
        self.assertEqual(model.record()["own_tools"], {"list_mcp_resources": 1})

    def test_the_record_keeps_the_plans_windows_and_nothing_else_of_the_account(self):
        model = self.model({"responses": [{"calls": [["look", {}]], "usage": USED},
                                          {"calls": [["end_turn", {}]], "usage": USED}]})
        model.turn("Round 1.")
        first = model.ask(32000)
        model.tell([(first.calls[0].id, "plains")])
        model.ask(32000)
        model.rest()
        window = {"used_percent": 20.0, "window_minutes": 10080, "resets_at": 7}
        self.assertEqual(model.record()["limits"], {"first": {"primary": window},
                                                    "last": {"primary": {**window, "used_percent": 21.0}}})

    def test_a_failure_before_any_reply_is_tried_again(self):
        model = self.model({"fail": "stream disconnected before completion: reset"},
                           {"responses": [{"calls": [["look", {}]], "usage": USED}]})
        model.turn("Round 1.")
        self.assertEqual([call.name for call in model.ask(32000).calls], ["look"])
        self.assertEqual(self.logged, ["Codex: stream disconnected before completion: reset; trying again in 2 s"])
        self.assertEqual(model.record()["sessions"], 2)

    def test_a_failure_that_lasts_ends_the_game(self):
        model = self.model({"fail": "stream disconnected before completion: reset"})
        model.patience = 0
        model.turn("Round 1.")
        with mock.patch("bench.through.time.monotonic", side_effect=iter(range(0, 1000, 5))):
            with self.assertRaisesRegex(ModelError, "Codex failed for too long: stream disconnected"):
                model.ask(32000)

    def test_a_sign_in_that_cant_play_stops_at_once(self):
        model = self.model({"fail": "You've hit your usage limit. Write to someone@example.com about it."})
        model.patience = 0      # so that a failure it tried again would be given up on soon, and differently
        model.turn("Round 1.")
        with self.assertRaisesRegex(ModelError, r"Codex can't play on this sign-in: You've hit your usage limit. "
                                                r"Write to \[address\] about it"):
            model.ask(32000)
        self.assertEqual(self.logged, [])

    def test_fixed_clock_cancels_a_silent_session_and_starts_fresh(self):
        model = self.model({"quiet": True}, {"responses": [{"calls": [["end_turn", {}]], "usage": USED}]})
        model.turn("First")
        model.start(32000)
        pid = self.pid(0)
        sent = []
        hand = SimpleNamespace(write=sent.append, state=SimpleNamespace(time_ms=250, round=1),
                               _turn_start=time.monotonic())
        model.clock = TurnClock(hand, 60)
        with self.assertRaises(TurnExpired):
            model.ask(32000)
        model.clock.end()
        model.rest()
        self.assertEqual(sent, ["END 1"])
        self.assertFalse(alive(pid))
        model.clock = None
        model.turn("Second")
        self.assertEqual(model.ask(32000).calls[0].name, "end_turn")
        self.assertEqual(model.sessions, 2)

    def test_a_turn_that_goes_quiet_begins_again(self):
        model = self.model({"quiet": "Reconnecting... 1/5 for someone@example.com"},
                           {"responses": [{"calls": [["look", {}]], "usage": USED}]})
        start = model.start

        def up(tokens):
            start(tokens)
            self.pid(model.sessions - 1)    # its time is counted from when it is up, however busy the machine is

        # The session that goes quiet has a second, and the one after it all it needs.
        model.start, model.timeout, model.sleep = up, 1, lambda seconds: setattr(model, "timeout", 20)
        model.turn("Round 1.")
        started = time.monotonic()
        reply = model.ask(32000)
        took = time.monotonic() - started
        self.assertEqual(([call.name for call in reply.calls], reply.usage), (["look"], Usage(1000, 100, 0, 50, 30)))
        self.assertEqual(self.logged, ["Codex: no reply came in 1 seconds, the last event being error, and Codex had "
                                       "said: Reconnecting... 1/5 for [address]; trying again in 2 s"])
        # The same turn, in a session of its own, and the quiet one is gone.
        self.assertEqual([self.plans.with_suffix(f".prompt{n}").read_text() for n in (0, 1)], ["Round 1."] * 2)
        self.assertEqual((model.record()["sessions"], alive(self.pid(0)), alive(self.pid(1))), (2, False, True))
        # What it lost is told apart from what the reply took.
        self.assertTrue(1 <= reply.lost < 15, reply.lost)
        self.assertAlmostEqual(reply.lost + reply.seconds, took, delta=0.5)
        model.tell([(reply.calls[0].id, "plains")])
        self.assertEqual(model.ask(32000).lost, 0)      # and only once

    def test_a_turn_that_goes_quiet_part_way_ends_there(self):
        model = self.model({"responses": [{"calls": [["look", {}]], "usage": USED}, {"quiet": True}]},
                           {"responses": [{"calls": [["end_turn", {}]], "usage": MORE}]})
        model.turn("Round 1.")
        first = model.ask(32000)
        model.tell([(first.calls[0].id, "plains")])
        model.timeout = 1
        self.assertIsNone(model.ask(31950))
        self.assertEqual((model.record()["sessions"], alive(self.pid(0))), (1, False))
        self.assertEqual(self.logged, ["Codex: no reply came in 1 seconds, the last event being thread.started; "
                                       "the turn ends there"])
        # The next turn is a new session, as ever.
        model.timeout = 20
        model.rest()
        model.turn("Round 2.")
        reply = model.ask(32000)
        self.assertEqual(([call.name for call in reply.calls], reply.usage), (["end_turn"], Usage(1100, 1000, 0, 40, 10)))
        self.assertEqual(self.plans.with_suffix(".prompt1").read_text(), "Round 2.")

    def test_a_failure_part_way_through_a_turn_ends_the_turn(self):
        model = self.model({"responses": [{"calls": [["look", {}]], "usage": USED}, {"fail": "the stream broke"}]},
                           {"responses": [{"calls": [["look", {}]], "usage": USED},
                                          {"fail": "You've hit your usage limit."}]})
        for failure in ("the stream broke", None):
            model.turn("A round.")
            first = model.ask(32000)
            model.tell([(first.calls[0].id, "plains")])
            if failure:
                self.assertIsNone(model.ask(31950))
        self.assertEqual(self.logged, ["Codex: the stream broke; the turn ends there"])
        # One that no later turn would be without ends the game.
        with self.assertRaisesRegex(ModelError, "Codex can't play on this sign-in: You've hit your usage limit"):
            model.ask(31950)

    def test_trouble_that_goes_on_from_turn_to_turn_ends_the_game(self):
        cut = {"responses": [{"calls": [["look", {}]], "usage": USED}, {"fail": "the stream broke"}]}
        whole = {"responses": [{"calls": [["end_turn", {}]], "usage": USED}]}
        model, clock = self.model(cut, whole, cut, cut, cut), [0]
        self.assertEqual(model.patience, 20)

        def turn(at):
            """Plays the turn that comes at a time, and returns whether trouble ended it."""
            clock[0] = at
            model.turn("A round.")
            reply = model.ask(32000)
            if reply.calls[0].name == "end_turn":
                return False
            model.tell([(reply.calls[0].id, "plains")])
            return model.ask(31950) is None

        with mock.patch("bench.through.time.monotonic", lambda: clock[0]):
            # A turn that goes by whole ends the trouble before it, so the third turn's is new.
            self.assertEqual([turn(0), turn(15), turn(30), turn(50)], [True, False, True, True])
            with self.assertRaisesRegex(ModelError, "Codex failed for too long: the stream broke"):
                turn(51)

    def test_a_session_that_ends_as_it_is_stopped_isnt_heard_of_later(self):
        self.plans.write_text(json.dumps([{"responses": [{"text": "I pass.", "usage": USED}]}]), encoding="utf-8")
        heard, ending, naps = queue.Queue(), threading.Event(), iter((2, 0))
        one = seat.Seat(self.seat, heard.put, home=self.directory / "home",
                        codex=[sys.executable, str(self.directory / "fake.py")], cwd=str(self.directory))
        self.addCleanup(one.server.close)
        one.begin("The briefing.", TOOLS)
        closing = one.closing

        def slowly(session):
            nap = next(naps)
            ending.set()
            time.sleep(nap)
            return closing(session)

        with mock.patch.object(one, "closing", slowly):
            one.turn("Round 1.")
            self.assertTrue(ending.wait(60))    # it has ended by itself, and is about to say so
            self.assertEqual(one.stop()["text"], "I pass.")
            # It has said so by now. Later, it would be taken for the end of the session after it.
            before = heard.qsize()
            time.sleep(2.5)
        self.assertEqual((before, heard.qsize(), heard.get()["is"]), (1, 1, "ended"))

    def test_a_seat_that_doesnt_answer(self):
        model = self.model({"quiet": True})
        model.turn("Round 1.")
        model.start(32000)
        with mock.patch.object(model.heard, "get", side_effect=queue.Empty), \
                self.assertRaisesRegex(ModelError, "^the seat for Codex gave no answer in 60 seconds$"):
            model.ask(32000)

    def test_a_seat_that_isnt_there(self):
        model = Codex("gpt-test", [sys.executable, "-c", "raise SystemExit(3)"])
        with self.assertRaisesRegex(ModelError, "the seat for Codex has gone away"):
            model.begin("The briefing.", TOOLS)


class Going(Model):
    """A model that goes on by itself once it is answered, as Codex does."""

    def __init__(self, *replies, rested=None):
        super().__init__(*replies)
        self.did, self.rested = [], rested

    def turn(self, report):
        super().turn(report)
        self.did.append("turn")

    def ask(self, max_tokens):
        self.did.append("ask")
        return super().ask(max_tokens)

    def rest(self):
        self.did.append("rest")
        if self.rested:
            raise self.rested

    def record(self):
        return {"sessions": len(self.reports)}

    def close(self):
        self.did.append("close")


class ThePlayer(unittest.TestCase):
    """What the player does with a model that has a session to end."""

    def play(self, referee, model):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        player = Player({"id": "test", "model": "stand-in"}, referee.read, referee.write, model=model,
                        journal=Journal(Path(directory.name)))
        with contextlib.redirect_stderr(io.StringIO()):
            player.play()
        return player, json.loads((Path(directory.name) / "summary.json").read_text(encoding="utf-8"))

    def test_the_model_rests_after_each_turn_and_is_closed_after_the_game(self):
        model = Going(say(give("move 1 to 2,1")), say(end("go south")))
        player, summary = self.play(Referee(INIT, TURN_1).answer("OK 2 1 2").then("GAMEOVER 1 cities"), model)
        self.assertEqual(model.did, ["turn", "ask", "ask", "rest", "close"])
        self.assertIsNone(player.stopped)
        self.assertEqual(summary["through"], {"sessions": 1})

    def test_a_model_that_fails_is_closed_and_not_rested(self):
        model = Going(ModelError("the model used exec, which isn't one of the game's tools"),
                      rested=ModelError("the seat for Codex has gone away"))
        player, summary = self.play(Referee(INIT, TURN_1), model)
        self.assertEqual(model.did, ["turn", "ask", "close"])
        # The game's record says what stopped it, and not what stopping did.
        self.assertEqual(player.stopped, "the model used exec, which isn't one of the game's tools")
        self.assertEqual(summary["stopped"], player.stopped)

    def test_a_turn_that_gets_no_more_replies_ends_and_its_orders_stand(self):
        model = Going(say(give("move 1 to 2,1")), None, say(end("on")))
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2").then(TURN_2).then("GAMEOVER 0 draw")
        player, summary = self.play(referee, model)
        self.assertEqual(referee.sent, ["READY", "M 1 4", "END 1", "END 2"])
        self.assertEqual(model.did, ["turn", "ask", "ask", "rest", "turn", "ask", "rest", "close"])
        self.assertIsNone(player.stopped)
        self.assertEqual((summary["totals"]["ended"], summary["totals"]["replies"]), ({"unanswered": 1, "player": 1}, 2))
        # The model isn't told that its budget ran out.
        self.assertIn("Your notes from last turn:\n(none)\n(Your last turn was cut off by a failure that wasn't yours, "
                      "before you called end_turn, so these notes are from the turn before.)\n\nYour orders last turn:\n"
                      "  move 1 to 2,1 -> moved to (2,1); 2 MP left\n", model.reports[1])

    def test_a_turn_that_began_again_has_its_whole_time(self):
        clock = [0.0]

        class Slow(Going):
            def ask(self, max_tokens):
                reply = super().ask(max_tokens)
                clock[0] += reply.lost + reply.seconds
                return reply

        first, second = say(give("move 1 to 2,1")), say(end())
        first.lost, first.seconds, second.seconds = 1300.0, 590.0, 40.0
        with mock.patch("bench.player.time.monotonic", lambda: clock[0]):
            _, summary = self.play(Referee(INIT, TURN_1).answer("OK 2 1 2").then("GAMEOVER 0 draw"), Slow(first, second))
        self.assertEqual((summary["totals"]["ended"], summary["totals"]["seconds"]), ({"player": 1}, 630.0))

    def test_a_model_with_no_session_to_end(self):
        model = Model(say(end()))
        player, summary = self.play(Referee(INIT, TURN_1).then("GAMEOVER 1 cities"), model)
        self.assertIsNone(player.stopped)
        self.assertNotIn("through", summary)


class TheRecord(unittest.TestCase):
    """Reading Codex's own record of a session."""

    def lines(self, *entries):
        return [json.dumps({"type": kind, "payload": payload}) for kind, payload in entries]

    def test_responses(self):
        call = {"type": "function_call", "namespace": "mcp__game", "name": "look", "arguments": '{"at": "1,2"}', "call_id": "a"}
        found, limits = seat.responses(self.lines(
            ("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Round 1."}]}),
            ("response_item", {"type": "reasoning", "encrypted_content": "x"}),
            ("response_item", call),
            ("response_item", {**call, "name": "orders", "call_id": "b"}),
            ("token_usage_record", {"usage": {"output_tokens": 5}, "thread_token_usage": {"output_tokens": 5}}),
            ("response_item", {"type": "function_call_output", "call_id": "a", "output": "plains"}),
            ("event_msg", {"type": "token_count", "rate_limits": {"primary": {"used_percent": 3}}}),
            ("response_item", {"type": "function_call", "name": "list_mcp_resources", "arguments": "{}", "call_id": "c"}),
            ("response_item", {"type": "custom_tool_call", "name": "exec", "input": "1"}),
            ("response_item", {"type": "local_shell_call", "action": {}}),
            ("response_item", {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}),
            ("token_usage_record", {"usage": {"output_tokens": 7}, "thread_token_usage": {"output_tokens": 12}}),
            ("response_item", {**call, "call_id": "d"}),
        ) + ['{"type": "token_usage_rec'])
        self.assertEqual(found, [
            {"calls": [{"id": "a", "name": "look", "arguments": '{"at": "1,2"}'},
                       {"id": "b", "name": "orders", "arguments": '{"at": "1,2"}'}],
             "other": [], "text": "", "total": {"output_tokens": 5}},
            {"calls": [], "other": ["list_mcp_resources", "exec", "local_shell_call"], "text": "done",
             "total": {"output_tokens": 12}}])
        self.assertEqual(limits, {"primary": {"used_percent": 3}})

    def test_the_tools_a_request_offers(self):
        game = {"type": "namespace", "name": "mcp__game", "tools": [{"type": "function", "name": "look"}]}
        own = {"type": "function", "name": "list_mcp_resources"}
        self.assertEqual(seat.offered({"tools": [own, game, {"type": "web_search"}]}),
                         [(None, "list_mcp_resources"), ("mcp__game", "look"), (None, "web_search")])
        # As Codex sends them for the models it has call tools from code.
        self.assertEqual(seat.offered({"input": [{"type": "additional_tools", "tools": [
            {"type": "namespace", "name": "functions", "tools": [own, {"type": "custom", "name": "exec"}]}, game]}]}),
            [(None, "list_mcp_resources"), (None, "exec"), ("mcp__game", "look")])


# Stands in for the server that Codex runs for the apps built on it, as far
# as a question about the plan's limits goes. How it takes each of its runs
# is in a plan: the limits it answers with, or what goes wrong.
SERVER = r'''
import json, os, sys, time
from pathlib import Path

assert sys.argv[1:] == ["app-server"], sys.argv
plan, home = Path(os.environ["FAKE_SERVER"]), Path(os.environ["CODEX_HOME"])
runs = plan.with_suffix(".runs")
before = runs.read_text().splitlines() if runs.exists() else []
with open(runs, "a") as f:
    f.write(json.dumps({"home": str(home), "auth": (home / "auth.json").read_text(), "pid": os.getpid()}) + "\n")
(home / "skills").mkdir()
answer = json.loads(plan.read_text())[len(before)]
if answer == "ends":
    sys.exit(1)

def say(message):
    print(json.dumps(message), flush=True)

ready = False
for line in sys.stdin:
    message = json.loads(line)
    if message["method"] == "initialize":
        assert message["params"]["clientInfo"] == {"name": "client", "version": "1"}, message
        print("not json", flush=True)
        say({"method": "remoteControl/status/changed", "params": {"status": "disabled"}})
        say({"id": message["id"], "result": {"userAgent": "client"}})
    elif message["method"] == "initialized":
        ready = True
    else:
        assert ready and message["method"] == "account/rateLimits/read", message
        # Something Codex asks by itself, under the number of the question it was asked.
        say({"id": message["id"], "method": "account/chatgptAuthTokens/refresh", "params": {}})
        if answer == "silent":
            time.sleep(60)
        say({"id": message["id"], **answer})
'''


class HowMuchOfThePlanIsUsed(unittest.TestCase):
    """The seat asks Codex, and no model is asked anything."""

    def asked(self, *answers, asks=seat.ASKS, answer=seat.ANSWER):
        """What the seat prints where Codex answers like this, one for each time it is run, and those runs."""
        with tempfile.TemporaryDirectory() as tmp:
            home, plan, server = Path(tmp, "home"), Path(tmp, "plan.json"), Path(tmp, "server.py")
            home.mkdir()
            (home / "auth.json").write_text("the sign-in", encoding="utf-8")
            plan.write_text(json.dumps(answers), encoding="utf-8")
            server.write_text(SERVER, encoding="utf-8")
            environment = {"BITBATH_CODEX": json.dumps([sys.executable, str(server)]), "CODEX_HOME": str(home),
                           "FAKE_SERVER": str(plan)}
            out, started = io.StringIO(), time.monotonic()
            with mock.patch.dict(os.environ, environment), mock.patch.multiple(seat, ASKS=asks, ANSWER=answer), \
                    mock.patch.object(seat.time, "sleep") as slept, contextlib.redirect_stdout(out):
                self.assertEqual(seat.main(["limits", str(Path(tmp, "seat"))]), 0)
            self.took, self.slept = time.monotonic() - started, slept.call_count
            runs = plan.with_suffix(".runs")
            runs = [json.loads(line) for line in runs.read_text().splitlines()] if runs.exists() else []
            # The sign-in's own directory, which the game's Codex runs in, has nothing new in it.
            self.assertEqual([path.name for path in home.iterdir()], ["auth.json"])
            for run in runs:
                self.assertEqual((run["auth"], run["home"] == str(home), Path(run["home"]).exists(), alive(run["pid"])),
                                 ("the sign-in", False, False, False))
            return json.loads(out.getvalue()), runs

    def test_the_windows_and_nothing_else_of_the_account(self):
        week, five = ({"usedPercent": 24, "windowDurationMins": 10080, "resetsAt": 1797000000},
                      {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": None})
        kept = {"used_percent": 24, "window_minutes": 10080, "resets_at": 1797000000}
        answer = {"result": {"accountId": "an-account", "rateLimitsByLimitId": {"codex": {"primary": week}},
                             "rateLimits": {"primary": week, "secondary": None, "credits": {"balance": "9"},
                                            "planType": "pro", "limitId": "codex"}}}
        limits, runs = self.asked(answer)
        self.assertEqual((limits, len(runs), self.slept), ({"primary": kept}, 1, 0))
        # The same form as a game's record of the plan has, so that the two can be set side by side.
        self.assertEqual(play.plan_used([limits]), (24, "weekly limit"))
        limits, _ = self.asked({"result": {"rateLimits": {"primary": five, "secondary": week}}})
        self.assertEqual(limits, {"primary": {"used_percent": 3, "window_minutes": 300, "resets_at": None},
                                  "secondary": kept})

    def test_codex_is_asked_again_if_it_doesnt_say(self):
        week = {"usedPercent": 24, "windowDurationMins": 10080, "resetsAt": 7}
        refused = {"error": {"code": -32600, "message": "codex account authentication required to read rate limits"}}
        limits, runs = self.asked("ends", refused, {"result": {"rateLimits": {"primary": week}}})
        self.assertEqual((limits["primary"]["used_percent"], len(runs), self.slept), (24, 3, 2))
        # Three times, and no more.
        limits, runs = self.asked(refused, {"result": None}, {"result": {"rateLimits": {"primary": None}}}, "never asked")
        self.assertEqual((limits, len(runs), self.slept), ({}, 3, 2))

    def test_a_codex_that_never_answers_is_given_up_on(self):
        limits, runs = self.asked("silent", "silent", asks=2, answer=2)
        self.assertEqual((limits, len(runs)), ({}, 2))
        self.assertLess(self.took, 30)

    def test_a_codex_that_isnt_there(self):
        with mock.patch.dict(os.environ, {"BITBATH_CODEX": json.dumps([str(ROOT / "no-such-program")])}):
            self.assertEqual(seat.told(ROOT), {})


class Box:
    """In place of Docker, for opening a room: it keeps what is run in the
    container, and answers as the Codex there does."""

    def __init__(self, limits):
        self.limits, self.did = limits, []

    def preflight(self, track):
        return {"id": "sha256:an-image"}

    def agent(self, **how):
        self.did.append("agent")
        return "bb-1-agent"

    def put(self, container, archive, destination, **how):
        self.did.append("put")

    def close(self):
        self.did.append("close")

    def run(self, container, *command, **how):
        said = " ".join(command)
        step = next((step for step in ("--version", "debug models", "limits", "check", "config.toml", "auth.json")
                     if step in said), said)
        self.did.append(step)
        return {"--version": "codex-cli 0.177.4", "limits": self.limits,
                "debug models": json.dumps({"models": [{"slug": "gpt-6-luna",
                                                        "supported_reasoning_levels": [{"effort": "high"}]}]}),
                "check": json.dumps({"ok": True, "problems": [], "offered": [["mcp__game", "look"]]})}.get(step, "")


class TheSettings(unittest.TestCase):
    def test_codexs_own_tools_are_off(self):
        text = codex.settings("gpt-6-luna", "high")
        for line in ('model = "gpt-6-luna"', 'model_reasoning_effort = "high"',
                     'model_instructions_file = "/home/bench/hand/briefing.md"', 'web_search = "disabled"',
                     "[agents]\nenabled = false", "[skills.bundled]\nenabled = false",
                     'args = ["/home/bench/hand/seat.py", "mcp", "/home/bench/hand"]',
                     *(f"{feature} = false" for feature in codex.OFF)):
            self.assertIn(line + "\n", text)
        for feature in ("shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use"):
            self.assertIn(feature, codex.OFF)
        self.assertNotIn("standin", text)
        self.assertNotIn("model_provider", text)

    def test_the_checks_settings_differ_only_in_where_the_model_is(self):
        game, check = codex.settings("gpt-6-luna", "high"), codex.settings("gpt-6-luna", "high", standin=True)
        extra = [line for line in check.splitlines() if line not in game.splitlines()]
        self.assertEqual(extra, ['model_provider = "standin"', "[model_providers.standin]", 'name = "standin"',
                                 'base_url = "http://127.0.0.1:8399/v1"', 'wire_api = "responses"'])
        self.assertEqual([line for line in game.splitlines() if line not in check.splitlines()], [])

    def test_no_effort(self):
        self.assertNotIn("model_reasoning_effort", codex.settings("gpt-6-luna", None))

    def test_a_name_that_could_write_settings_of_its_own(self):
        for model, effort in (('x"\nshell_tool = true', "high"), ("gpt-6-luna", 'high"\n[features]'), ("", "high")):
            with self.assertRaisesRegex(ModelError, "isn't a model's name or an effort"):
                codex.settings(model, effort)

    def test_the_models_entry_loses_codexs_ways_with_tools(self):
        listed = "a warning\n" + json.dumps({"models": [
            {"slug": "gpt-6-sol", "tool_mode": "code_mode_only"},
            {"slug": "gpt-6-luna", "tool_mode": "code_mode_only", "supports_search_tool": True,
             "apply_patch_tool_type": "freeform", "experimental_supported_tools": ["clock"], "use_responses_lite": True,
             "context_window": 272000,
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}]}]})
        catalog, efforts = codex.plain(listed, "gpt-6-luna")
        self.assertEqual(catalog, {"models": [{
            "slug": "gpt-6-luna", "tool_mode": None, "supports_search_tool": False, "apply_patch_tool_type": None,
            "experimental_supported_tools": [], "use_responses_lite": False, "context_window": 272000,
            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}]}]})
        self.assertEqual(efforts, ["low", "medium"])

    def test_a_model_the_sign_in_isnt_offered(self):
        listed = json.dumps({"models": [{"slug": "gpt-6-sol"}, {"slug": "gpt-6-luna"}]})
        with self.assertRaisesRegex(ModelError, "the sign-in isn't offered gpt-7 through this Codex. It is offered: "
                                                "gpt-6-luna, gpt-6-sol"):
            codex.plain(listed, "gpt-7")
        with self.assertRaisesRegex(ModelError, r"Codex didn't list the models the sign-in is offered: .*\[address\]"):
            codex.plain("Not logged in as someone@example.com", "gpt-6-luna")

    def test_the_model_the_settings_name(self):
        model = make({"provider": "codex", "model": "gpt-6-luna", "effort": "high", "container": "bb-1-agent",
                      "directory": "plays/x"})
        self.assertIsInstance(model, Codex)
        self.assertEqual(model.command, ["docker", "exec", "-i", "bb-1-agent", "python3", "/home/bench/hand/seat.py",
                                         "serve", "/home/bench/hand"])
        self.assertEqual((model.model, model.effort), ("gpt-6-luna", "high"))


class TheCommand(unittest.TestCase):
    def refused(self, *given):
        # Whatever the command does, no game starts here, rated or not: not on the account, and not on a key.
        started = AssertionError("a game would have started")
        with mock.patch.object(play, "one", side_effect=started), mock.patch.object(play, "begin", side_effect=started), \
                mock.patch("bench.codex.Room.open", side_effect=started), \
                mock.patch.object(rated, "together", side_effect=started), \
                mock.patch.object(rated, "hold", side_effect=started), \
                mock.patch.object(play, "runner", return_value="bitbath"), \
                mock.patch.object(play, "provider_key", return_value=None):
            with self.assertRaises(BenchmarkError) as raised:
                play.play(arguments(*given))
        return str(raised.exception)

    def test_what_the_account_cant_be_asked_for(self):
        self.assertIn("the scripted player has none to reach",
                      self.refused("--model", "scripted", "--against", "naval", "--account"))
        for extra in (["--max-cost", "5"], ["--prices", "1,2"]):
            said = self.refused("--model", "gpt-6-luna", "--against", "naval", "--account", *extra)
            self.assertIn("a game on the account isn't paid for by the token", said)
            self.assertNotIn("--max-plan", said)
        # Rated games are played on the account, with a bound on what they take of the plan and not on what they cost.
        self.assertIn("play --rated --account needs --max-plan", self.refused("--rated", "--model", "gpt-6-luna", "--account"))
        self.assertIn("--max-cost and --prices are for a game on an API key. What bounds a run of rated games on the "
                      "account is --max-plan",
                      self.refused("--rated", "--model", "gpt-6-luna", "--account", "--max-plan", "40", "--max-cost", "5"))
        self.assertIn("the scripted player has none to reach",
                      self.refused("--rated", "--model", "scripted", "--account", "--max-plan", "40"))

    def test_a_sign_in_that_is_about_to_be_renewed_isnt_played_on(self):
        now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            auth = Path(tmp, "auth.json")

            def signed(**fields):
                auth.write_text(json.dumps({"tokens": {"access_token": "a-secret-token"}, **fields}), encoding="utf-8")
                return auth

            # How long ago the sign-in was renewed is what its file says, to the second, and nothing where it doesn't say.
            self.assertEqual(codex.renewed(signed(last_refresh="2026-12-12T12:00:00.123456789Z"), now), 3.0)
            self.assertEqual(codex.renewed(signed(last_refresh="2026-12-15T06:00:00Z"), now), 0.25)
            for unsaid in (signed(), signed(last_refresh=None), signed(last_refresh="last week"), Path(tmp, "no-such-file")):
                self.assertIsNone(codex.renewed(unsaid, now))
            auth.write_text("not json", encoding="utf-8")
            self.assertIsNone(codex.renewed(auth, now))

            def opened(days):
                """What opening a room on a sign-in renewed so long ago comes to, with no container made."""
                then = datetime.now(timezone.utc) - timedelta(days=days)
                signed(last_refresh=then.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
                with mock.patch("bench.sandbox.Docker", side_effect=AssertionError("a container would have been made")):
                    try:
                        codex.Room("islets", "gpt-6-luna", "high", auth).open()
                    except (BenchmarkError, AssertionError) as e:
                        return f"{type(e).__name__}: {e}"

            # Codex renews a sign-in at about 8 days old, which would end every other copy of it: a day short of
            # that, no room is opened on it. The refusal names the file and says nothing that is in it.
            for days, about in ((7.01, 7), (8.4, 8), (40, 40)):
                said = opened(days)
                self.assertRegex(said, rf"^BenchmarkError: the sign-in in .*auth\.json was last renewed {about} days "
                                       "ago\\. Codex renews one at about 8 days")
                self.assertIn("Sign in again with `codex login`, then run this again", said)
                self.assertNotIn("a-secret-token", said)
            for days in (0, 3, 6.9):
                self.assertEqual(opened(days), "AssertionError: a container would have been made")
            # Where the file doesn't say when, the room is opened as before.
            signed()
            with mock.patch("bench.sandbox.Docker", side_effect=AssertionError("a container would have been made")), \
                    self.assertRaisesRegex(AssertionError, "a container would have been made"):
                codex.Room("islets", "gpt-6-luna", "high", auth).open()

    def test_a_room_knows_how_much_of_the_plan_was_used_as_it_opened(self):
        week = {"used_percent": 24, "window_minutes": 10080, "resets_at": 1797000000}
        with tempfile.TemporaryDirectory() as tmp:
            auth = Path(tmp, "auth.json")
            auth.write_text(json.dumps({"tokens": {"access_token": "a-secret-token"}}), encoding="utf-8")
            # Where Codex doesn't say, the room opens all the same: one game alone has no use for it.
            for said, limits in ((json.dumps({"primary": week}), {"primary": week}), ("{}", {}), ("", {}), ("what?", {})):
                box = Box(said)
                with mock.patch("bench.sandbox.Docker", return_value=box):
                    room = codex.Room("islets", "gpt-6-luna", "high", auth).open()
                self.assertEqual((room.limits, room.container, room.about["version"]), (limits, "bb-1-agent", "0.177.4"))
                # Asked once the seat is there, and before the game's settings are.
                self.assertEqual(box.did, ["agent", "auth.json", "--version", "debug models", "put", "limits",
                                           "config.toml", "check"])

    def test_a_game_on_the_account_has_a_room_for_as_long_as_it_is_played(self):
        events = []

        class Room:
            name, spent = "Codex", None

            def __init__(self, track, model, effort, auth_file=None):
                self.about = {"version": "0.177.4", "sign_in": "/home/someone/.codex/auth.json"}
                events.append(("made for", track, model, effort, auth_file))

            def open(self):
                events.append("opened")
                return self

            def close(self):
                events.append("closed")

        def one(args, setup, room):
            events.append(("played in", type(room).__name__, setup.provider))
            if args.against == "forager":
                raise BenchmarkError("the game didn't finish")

        ready = lambda args, opponents, limits=None: play.Setup({}, args.model, "codex", args.effort, {}, None, Path("bitbath"),
                                                                dict.fromkeys(opponents, "its command"), None)
        for against, auth in (("naval", None), ("forager", "another.json")):
            events.clear()
            given = ["--model", "gpt-6-luna", "--effort", "high", "--against", against, "--account"]
            with mock.patch.object(play, "ready", ready), mock.patch("bench.codex.Room", Room), \
                    mock.patch.object(play, "one", one), contextlib.redirect_stdout(io.StringIO()) as out:
                try:
                    play.play(arguments(*given, *(["--auth-file", auth] if auth else [])))
                except BenchmarkError as e:
                    events.append(str(e))
            # The room is closed after the game, however the game ends.
            self.assertEqual(events, [("made for", "islets", "gpt-6-luna", "high", auth), "opened",
                                      ("played in", "Room", "codex"), "closed",
                                      *(["the game didn't finish"] if against == "forager" else [])])
            self.assertEqual(out.getvalue().splitlines(), [
                "Setting up Codex in a container of its own, with the account's sign-in.",
                "Codex 0.177.4 plays gpt-6-luna on the sign-in in /home/someone/.codex/auth.json, not on an API key. "
                "Tried on a stand-in for the model, it offers the game's tools and none to run code with."])

    def test_how_long_a_reply_is_waited_for(self):
        room = SimpleNamespace(container="bb-1-agent", about={"version": "0.177.4", "image": "sha256:1", "offered": []})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)):
            # Through Codex, as long as a whole turn may take, and never less than from the API. The seat's own
            # time is longer than any turn can come to.
            for seconds, where, reply, whole in ((600, room, 600, 2880), (60, room, 300, 1740), (600, None, 300, 2280)):
                setup = play.Setup(tracks.load("islets"), "gpt-6-luna", "codex" if where else "openai", "high",
                                   {**LIMITS, "seconds": seconds}, None, Path("bitbath"), {"naval": "a-bot"}, None)
                game = play.begin(setup, "naval", 1, 2, room=where)
                settings = json.loads((game.directory / "settings.json").read_text(encoding="utf-8"))
                self.assertEqual((settings["timeout"], settings["patience"], settings.get("container")),
                                 (reply, 900, where and "bb-1-agent"))
                self.assertEqual(game.command[game.command.index("--time2") + 1], str(whole))
                self.assertGreaterEqual(whole, seconds + 2 * reply + 900)

    def test_a_room_is_opened_and_closed_as_it_is_entered_and_left(self):
        room = codex.Room("islets", "gpt-6-luna", "high")
        room.close()        # one that was never opened has nothing to remove
        with mock.patch.object(codex.Room, "open", return_value=room) as opened, \
                mock.patch.object(codex.Room, "close") as closed:
            with room as entered:
                self.assertIs(entered, room)
                self.assertEqual((opened.call_count, closed.call_count), (1, 0))
            self.assertEqual((opened.call_count, closed.call_count), (1, 1))

    def test_what_a_game_took_of_the_plan(self):
        week = {"used_percent": 20.0, "window_minutes": 10080}
        self.assertEqual(play.plan_use({"first": {"primary": week}, "last": {"primary": {**week, "used_percent": 20.5}}}),
                         ": the plan's weekly limit went from 20% used to 20.5%")
        five = {"used_percent": 3, "window_minutes": 300}
        self.assertEqual(play.plan_use({"first": {"primary": five, "secondary": week},
                                        "last": {"primary": {**five, "used_percent": 9}, "secondary": week}}),
                         ": the plan's 5-hour limit went from 3% used to 9%, and the plan's weekly limit went from "
                         "20% used to 20%")
        self.assertEqual(play.plan_use(None), "")
        self.assertEqual(play.plan_use({"first": {}, "last": {}}), "")

    def test_what_is_said_of_a_game_on_the_account(self):
        week = {"used_percent": 20.0, "window_minutes": 10080}
        record = {"id": "a", "model": "gpt-6-luna", "provider": "codex", "effort": "high", "opponent": "naval",
                  "seed": 1, "side": 1, "void": None,
                  "result": {"winner": 2, "won": False, "drawn": False, "reason": "elimination", "round": 55},
                  "totals": {"turns": 55, "replies": 271, "orders": 467, "refused": 124, "seconds": 1026.0,
                             "ended": {"player": 55},
                             "usage": {"input": 1_791_832, "cached": 1_550_688, "written": 0, "output": 25_896,
                                       "reasoning": 7_911}},
                  "codex": {"version": "0.177.4", "image": "sha256:1", "offered": []},
                  "through": {"sessions": 55, "own_tools": {}, "warnings": [],
                              "limits": {"first": {"primary": week}, "last": {"primary": {**week, "used_percent": 21.0}}}}}
        self.assertEqual(play.describe(record).splitlines()[2:], [
            "  Tokens: 1,791,832 in, 1,550,688 of them from the cache, and 25,896 out, 7,911 of them reasoning.",
            "  Its turns took 17.1 minutes in all.",
            "  Played through Codex 0.177.4 on the account's sign-in: the plan's weekly limit went from 20% used to 21%."])
        record["through"]["own_tools"] = {"read_mcp_resource": 1, "list_mcp_resources": 3}
        self.assertEqual(play.describe(record).splitlines()[-1],
                         "  The model also called tools of Codex's own, which reach nothing: list_mcp_resources 3 times, "
                         "read_mcp_resource 1 time.")
        # A turn that trouble with Codex ended isn't one that ran out of its budget.
        cut = {**record, "totals": {**record["totals"], "ended": {"player": 53, "tokens": 1, "unanswered": 1}}}
        self.assertEqual(play.describe(cut).splitlines()[1:3], [
            "  55 turns, 271 replies, 467 orders with 124 refused; 1 turn ran out of budget.",
            "  1 turn ended early, with the orders given so far, because Codex failed or went quiet."])
        turn = {"round": 7, "ended": "unanswered", "replies": 1, "orders": [], "refused": 0, "usage": {"output": 50},
                "seconds": 612.3, "notes": None}
        self.assertEqual(play.turn_lines(turn, False),
                         ["  round   7: 1 reply, 0 orders, 0 refused, 50 tokens out, 612 s  (no more replies came)"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            for name, game in (("a", record), ("b", {**record, "provider": "openai"}), ("c", {**record, "provider": "scripted"})):
                Path(tmp, name).mkdir()
                Path(tmp, name, "play.json").write_text(json.dumps({**game, "id": name}), encoding="utf-8")
            play.listing()
        head, *rows = [line.split() for line in out.getvalue().splitlines()]
        self.assertEqual(head[:5], ["game", "model", "effort", "on", "against"])
        self.assertEqual([row[:5] for row in rows], [["a", "gpt-6-luna", "high", "account", "naval"],
                                                     ["b", "gpt-6-luna", "high", "key", "naval"],
                                                     ["c", "gpt-6-luna", "high", "-", "naval"]])
        self.assertEqual(rows[0][-1], "-")      # and no cost

    def test_a_room_has_no_kit(self):
        with mock.patch("bench.sandbox.shutil.which", return_value="docker"):
            docker = Docker("bitbath-bench:islets")
        bare, usual = docker.base("x", kit=False), docker.base("x")
        self.assertIn("/workspace:ro,noexec,nosuid,nodev,size=1m", bare)
        self.assertFalse([arg for arg in bare if "type=volume" in arg])
        self.assertIn("type=volume,destination=/workspace", usual)
        self.assertFalse([arg for arg in usual if arg.startswith("/workspace:")])


if __name__ == "__main__":
    unittest.main()
