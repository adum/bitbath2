"""The Antigravity half of the by-hand player, run inside the room.

One agy process per game turn. Each message in that conversation requests
one batch of game calls through the CLI's structured finish tool. The player
outside the room applies the batch and returns its results, including the
remaining time. Only the player has access to the referee.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

if __package__:
    from . import seat
else:
    import seat

AGENT = """\
---
name: bitbath
description: Play one Bitbath turn by hand.
excludeDefaultComponents: true
tools: [finish]
---
{briefing}

Use finish for EVERY reply. Its calls array holds the game tool calls to
make in order, each with a name and an arguments object. No other tools
are available.
"""
PLAY = """
Aim to play the whole turn in your FIRST reply. Thinking counts against
the clock and a late reply is discarded in full. Plan briefly, then put
orders and end_turn together in one finish, with end_turn last. Only
end_turn ends the turn. Spend a reply on a lookup only if its result
is essential and you have time to send another batch.

Use one string per order in arguments.orders. Objects, help and ? are
invalid orders. Here are two examples of complete finish arguments.
Use the IDs and coordinates from your own report.

{"calls":[
  {"name":"orders","arguments":{"orders":["move 6 to 3,0","attack 2 9","capture 1","load 4"]}},
  {"name":"end_turn","arguments":{"notes":"Return wagon 4 to city 0."}}
]}

{"calls":[
  {"name":"orders","arguments":{"orders":["unload 4","build 0 I"]}},
  {"name":"end_turn","arguments":{"notes":""}}
]}

If you have no orders, send just the end_turn call with brief notes.
"""
WINDOWS = {"gemini-5h": 300, "gemini-weekly": 10080}
CONVERSATION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def policy(directory):
    """PreToolUse hook. Even agy's automatically added manage_task is off limits."""
    try:
        allowed = json.load(sys.stdin)["toolCall"]["name"] == "finish"
    except (ValueError, KeyError, TypeError):
        allowed = False
    print(json.dumps({"decision": "allow"} if allowed else
                     {"decision": "deny", "reason": "Use finish to submit a batch of game calls."}))


def windows(result):
    """Only the Gemini pools count toward this player's --max-plan."""
    limits = {}
    for group in result["command"]["data"]["groups"]:
        for bucket in group["buckets"]:
            name = bucket.get("id")
            if name in WINDOWS:
                left = bucket.get("remaining_fraction")
                if type(left) not in (int, float) or not 0 <= left <= 1:
                    raise ValueError("invalid remaining fraction")
                limits[name] = {"used_percent": round(100 * (1 - left), 6), "window_minutes": WINDOWS[name],
                                "resets_at": bucket.get("reset_time")}
    return limits


def quota():
    """A standalone CLI command, with no model turn. Keep the account's
    private details, including any errors, inside the container."""
    try:
        done = subprocess.run(["agy", "--print", "/usage", "--output-format", "json"],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=40, check=True)
        return windows(json.loads(done.stdout))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def limits(directory):
    usage = quota()
    (Path(directory) / "limits.json").write_text(json.dumps(usage))
    print(json.dumps({"limits": usage}))


def reply(result, names):
    """The closing usage is cumulative. Output already includes thinking."""
    if result.get("status") != "SUCCESS":
        error = str(result.get("error") or "").lower()
        if any(word in error for word in ("quota", "rate limit", "resource_exhausted", "credits")):
            raise ValueError("Antigravity reported a quota or rate limit. Check /usage before trying again.")
        if any(word in error for word in ("auth", "login", "sign in", "permission")):
            raise ValueError("Antigravity needs a new sign-in. Run python benchmark.py login --track islets.")
        raise ValueError("Antigravity failed to answer. Check the model and effort with benchmark.py login --check.")
    usage = result["usage"]
    total = dict(input_tokens=usage["input_tokens"], cached_input_tokens=usage.get("cache_read_tokens", 0),
                 output_tokens=usage["output_tokens"], reasoning_output_tokens=usage.get("thinking_tokens", 0))
    if (not all(type(n) is int and n >= 0 for n in total.values())
            or total["output_tokens"] < total["reasoning_output_tokens"]):
        raise ValueError("Invalid Antigravity token usage")
    output = result.get("structured_output") or {}
    calls = seat.batch_calls(output, names, "Antigravity")
    return {"is": "reply" if calls else "ended", "calls": calls, "text": output.get("text", ""),
            "total": total, "finished": True, "code": 0}


def discard(conversation):
    """Remove only this turn's SQLite files and artifacts from the room's limited home."""
    if not isinstance(conversation, str) or not CONVERSATION_ID.fullmatch(conversation):
        return
    root = Path.home() / ".gemini/antigravity-cli"
    for suffix in (".db", ".db-wal", ".db-shm", ".db-journal"):
        (root / "conversations" / (conversation + suffix)).unlink(missing_ok=True)
    shutil.rmtree(root / "brain" / conversation, ignore_errors=True)


class Seat:
    def __init__(self, directory, send, *, port=None):
        self.directory, self.send, self.port = Path(directory), send, port
        self.setup = json.loads((self.directory / "game.json").read_text())
        self.lock = threading.Lock()
        self.process = None
        self.conversation = None
        self.limits = {}

    def begin(self, briefing, tools):
        self.names = {t["name"] for t in tools}
        agents = Path.home() / ".gemini/config/agents"
        agents.mkdir(parents=True, exist_ok=True)
        instructions = AGENT.format(briefing=briefing)
        if {"orders", "end_turn"} <= self.names:
            instructions += PLAY
        (agents / "bitbath.md").write_text(instructions, encoding="utf-8")
        self.form = self.directory / "calls.json"
        self.form.write_text(json.dumps(seat.batch_schema(tools)))
        if not self.port:
            self.limits = json.loads((self.directory / "limits.json").read_text())
            threading.Thread(target=self.refresh, daemon=True).start()

    def refresh(self):
        """Avoid charging the player's turn clock for quota reads."""
        while True:
            time.sleep(60)
            usage = quota()
            if usage:
                self.limits = usage

    def turn(self, prompt, tokens=None):
        self.stop()
        settings, env = self.setup["settings"].copy(), os.environ.copy()
        if self.port:
            settings["modelProvider"] = "gemini"
            env.update(GEMINI_API_KEY="stand-in", GOOGLE_GEMINI_BASE_URL=f"http://127.0.0.1:{self.port}")
        command = ["agy", "--agent", "bitbath", "--model", self.setup["model"], "--effort", self.setup["effort"],
                   "--disable-slash-commands", "--settings", json.dumps(settings), "--json-schema", str(self.form),
                   "--input-format", "stream-json", "--output-format", "stream-json"]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env=env, encoding="utf-8", start_new_session=True)
        threading.Thread(target=self.watch, args=(self.process,), daemon=True).start()
        self.write(prompt)

    def write(self, text):
        try:
            self.process.stdin.write(json.dumps({"event": "user", "message": {"content": text}}) + "\n")
            self.process.stdin.flush()
        except OSError:
            pass  # The reader reports the process exit.

    def deliver(self, results):
        self.write("Game results in call order:\n" + "\n".join(text for _, text in results))

    def watch(self, process):
        problem = "Antigravity exited without a reply"
        try:
            for line in process.stdout:
                event = json.loads(line)
                if event.get("event") == "init":
                    with self.lock:
                        if self.process is not process:
                            return
                        self.conversation = event.get("conversation_id")
                if event.get("event") == "step_update":
                    step = event["step_update"]
                    tool = step.get("tool_name") or (step.get("tool_info") or {}).get("name")
                    if (step.get("subagent_info") or step.get("step_type") == "subagent"
                            or (tool or step.get("step_type") == "tool") and tool != "finish"):
                        raise ValueError("Antigravity tried to use a tool outside the game")
                if event.get("event") == "result":
                    message = reply(event["result"], self.names)
                    with self.lock:
                        if self.process is not process:
                            return
                        self.send({**message, "limits": self.limits})
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            problem = "Unexpected Antigravity response format"
        except ValueError as error:
            problem = str(error)
        finally:
            process.stdout.close()
        with self.lock:
            if self.process is process:
                self.send({"is": "fault", "why": problem})

    def stop(self):
        with self.lock:
            process, self.process = self.process, None
            conversation, self.conversation = self.conversation, None
        if process:
            seat.kill(process)
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            if process.returncode is not None:
                try:
                    discard(conversation)
                except OSError as error:
                    print(f"Antigravity could not remove the turn's files: {error.strerror}", file=sys.stderr)
        return {"limits": self.limits}


class StandIn(seat.StandIn):
    """Two structured responses from a loopback Gemini endpoint."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        body["path"] = self.path
        n = len(self.requests)
        self.requests.append(body)
        calls = [{"name": "ping", "arguments": {"word": word}} for word in seat.WORDS]
        args = {"calls": calls} if n == 0 else {"calls": [], "text": "done"}
        part = {"functionCall": {"name": "finish", "args": args}}
        usage = self.used[min(n, 1)]
        thinking = usage["output_tokens_details"]["reasoning_tokens"]
        data = {"candidates": [{"index": 0, "content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": usage["input_tokens"], "thoughtsTokenCount": thinking,
                                  "candidatesTokenCount": usage["output_tokens"] - thinking,
                                  "totalTokenCount": usage["total_tokens"]}}
        self.reply(("data: " + json.dumps(data) + "\n\n").encode(), "text/event-stream")


def check(directory):
    """Inspect actual model requests before giving the room a sign-in."""
    setup = json.loads((Path(directory) / "game.json").read_text())
    requests, _, problems = seat.rehearse(StandIn, lambda send, port: Seat(directory, send, port=port))
    offered = set()
    if len(requests) != 2:
        problems.append(f"expected two requests, got {len(requests)}")
    for body in requests:
        tools = body.get("tools", [])
        names = {d["name"] for group in tools for d in group.get("functionDeclarations", [])}
        # agy includes its task manager even for a custom agent. The hook denies it.
        if (names - {"manage_task"} != {"finish"} or
                any(set(group) != {"functionDeclarations"} for group in tools)):
            problems.append(f"unexpected tools: {sorted(names)}")
        offered.update(names)
        if seat.BRIEFING not in json.dumps(body.get("systemInstruction")) or seat.PROMPT not in json.dumps(body):
            problems.append("missing game briefing or turn report")
        thinking = body.get("generationConfig", {}).get("thinkingConfig", {}).get("thinkingLevel")
        if f"/models/{setup['model']}:" not in body["path"] or thinking != setup["effort"].upper():
            problems.append(f"unexpected model or effort: {body['path']}, {thinking}")
    if requests and not all(f"pong {n}" in json.dumps(requests[-1]["contents"]) for n in (1, 2)):
        problems.append("the model didn't get both results")
    return seat.verdict(problems, [(None, name) for name in sorted(offered)], requests)


if __name__ == "__main__":
    raise SystemExit(seat.main(sys.argv[1:], {
        "serve": lambda directory: seat.serve(directory, Seat),
        "policy": policy, "limits": limits, "check": check,
    }))
