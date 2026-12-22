"""One OpenCode conversation per turn, in the isolated game container.

Each 'run' asks OpenRouter for a single response. The CLI has no tools.
The player outside the container receives the whole batch of game actions
and the token counts before acting. Only that player can execute an order.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

if __package__:
    from . import seat
else:
    import seat


INSTRUCTIONS = """
Return one JSON object per reply. Its "calls" is an array of game tool
calls to perform in order, each with a "name" and an "arguments" object.
Leave "text" empty. You will receive the results and can submit more calls.
Include end_turn last when done. Use only the game tools described below.
"""


def configuration(setup, briefing, tools, tokens, port=None):
    model, effort, mode = (setup[key] for key in ("model", "effort", "mode"))
    slug = model.removeprefix("openrouter/")
    options = {"provider": {"require_parameters": True}}
    if mode == "json_schema":
        options["response_format"] = {"type": mode, "json_schema": {
            "name": "game_actions", "strict": True, "schema": seat.batch_schema(tools, strict=True)}}
    elif mode:
        options["response_format"] = {"type": mode}
    spec = {"options": options, "limit": {"context": 128000, "output": tokens}}
    if effort != "default":
        spec.update(reasoning=True, variants={effort: {"reasoning": {"effort": effort}}})
    provider = {"models": {slug: spec}}
    if port:
        provider["options"] = {"baseURL": f"http://127.0.0.1:{port}/api/v1"}
    prompt = briefing + INSTRUCTIONS + json.dumps(tools, separators=(",", ":"))
    return {
        "share": "disabled", "autoupdate": False, "formatter": False, "plugin": [], "mcp": {}, "instructions": [],
        "permission": {"*": "deny"}, "enabled_providers": ["openrouter"],
        "compaction": {"auto": False, "prune": False},
        "agent": {"bitbath": {"mode": "primary", "prompt": prompt, "permission": {"*": "deny"}}},
        "small_model": model, "provider": {"openrouter": provider},
    }


def tokens(part):
    """OpenCode splits cached input and reasoning output into separate counts."""
    counts = part["tokens"]
    cached = counts.get("cache") or {}
    read, written, thinking = cached.get("read", 0), cached.get("write", 0), counts.get("reasoning", 0)
    if not all(type(v) is int and v >= 0 for v in (counts["input"], counts["output"], read, written, thinking)):
        raise ValueError("Invalid OpenCode usage")
    return dict(input_tokens=counts["input"] + read + written, cached_input_tokens=read,
                cache_write_input_tokens=written, output_tokens=counts["output"] + thinking,
                reasoning_output_tokens=thinking)


def response(lines, names, previous, session):
    """Account for exactly one finished response. Never return raw CLI errors
    that could contain authorization headers or other private details."""
    text, end = [], None
    for line in lines.splitlines():
        event = json.loads(line)
        kind, part = event["type"], event.get("part") or {}
        if kind == "error":
            info = (event.get("error") or {}).get("data") or {}
            status = info.get("statusCode")
            suffix = f" (HTTP {status})" if type(status) is int else ""
            raise ValueError("OpenRouter rejected the request" + suffix + ". Check the key, credits and model options.")
        if kind in ("tool_use", "tool_error"):
            raise ValueError("OpenCode tried to use a tool outside the game")
        if kind == "text":
            text.append(part["text"])
        if kind == "step_finish":
            if end is not None or (session and event["sessionID"] != session):
                raise ValueError("Unexpected extra OpenCode step or conversation")
            session, end = event["sessionID"], part
    if not end or not session:
        raise ValueError("OpenCode stopped without a completed reply")
    total = {name: previous.get(name, 0) + count for name, count in tokens(end).items()}
    if end["reason"] == "length":
        return session, {"is": "reply", "complete": False, "calls": [], "total": total}
    if end["reason"] != "stop":
        raise ValueError("Unexpected OpenCode finish reason")
    output = json.loads("".join(text))
    calls = seat.batch_calls(output, names, "OpenCode")
    return session, {"is": "reply" if calls else "ended", "calls": calls, "total": total, "code": 0,
                     "finished": True, "text": output.get("text", "")}


class Seat:
    def __init__(self, directory, send, *, port=None):
        self.setup = json.loads((Path(directory) / "game.json").read_text())
        self.key = "stand-in" if port else (Path(directory) / "key").read_text()
        self.send, self.port = send, port
        self.lock = threading.Lock()
        self.process = None

    def begin(self, briefing, tools):
        self.briefing, self.tools = briefing, tools
        self.names = {tool["name"] for tool in tools}

    def turn(self, prompt, tokens):
        self.stop()
        self.session, self.total, self.budget = None, {}, tokens
        self.ask(prompt)

    def deliver(self, results):
        self.ask("Game results in call order:\n" + "\n".join(text for _, text in results))

    def ask(self, prompt):
        left = self.budget - self.total.get("output_tokens", 0)
        config = configuration(self.setup, self.briefing, self.tools, left, self.port)
        env = dict(os.environ, OPENROUTER_API_KEY=self.key, OPENCODE_CONFIG_CONTENT=json.dumps(config),
                   OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=str(left))
        command = ["opencode", "run", "--pure", "--format", "json", "--agent", "bitbath",
                   "--title", "bitbath", "--model", self.setup["model"], "--dir", "/workspace"]
        if self.setup["effort"] != "default":
            command += ["--variant", self.setup["effort"]]
        if self.session:
            command += ["--session", self.session]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env=env, encoding="utf-8", start_new_session=True)
        self.process = process
        threading.Thread(target=self.read, args=(process, prompt), daemon=True).start()

    def read(self, process, prompt):
        lines, _ = process.communicate(prompt)
        with self.lock:
            if self.process is not process:
                return  # timeout or game over
            self.process = None
            try:
                self.session, message = response(lines, self.names, self.total, self.session)
                if process.returncode:
                    raise ValueError("OpenCode failed before returning the reply")
                self.total = message["total"]
            except (TypeError, KeyError, AttributeError, json.JSONDecodeError):
                message = {"is": "fault", "why": "OpenCode returned an invalid response or incomplete game actions"}
            except ValueError as error:
                message = {"is": "fault", "why": str(error)}
            self.send(message)

    def stop(self):
        with self.lock:
            process, self.process = self.process, None
        if process:
            seat.kill(process)
        return {}


class StandIn(seat.StandIn):
    """OpenRouter-compatible loopback responses for the pregame CLI check."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        index = len(self.requests)
        self.requests.append(body)
        calls = [{"name": "ping", "arguments": {"word": word}} for word in seat.WORDS]
        answer = {"calls": calls, "text": ""} if not index else {"calls": [], "text": "done"}
        used = self.used[min(index, 1)]
        usage = dict(prompt_tokens=used["input_tokens"], completion_tokens=used["output_tokens"],
                     total_tokens=used["total_tokens"], completion_tokens_details=used["output_tokens_details"],
                     prompt_tokens_details=used["input_tokens_details"])
        base = {"id": f"gen-{index}", "model": body["model"], "object": "chat.completion.chunk", "created": 1}
        delta = {"role": "assistant", "content": json.dumps(answer)}
        start = dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}])
        end = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}], usage=usage)
        data = f"data: {json.dumps(start)}\n\ndata: {json.dumps(end)}\n\ndata: [DONE]\n\n"
        self.reply(data.encode(), "text/event-stream")


def check(directory):
    setup = json.loads((Path(directory) / "game.json").read_text())
    requests, ended, problems = seat.rehearse(StandIn, lambda send, port: Seat(directory, send, port=port))
    if len(requests) != 2:
        problems.append(f"expected two OpenRouter requests, got {len(requests)}")
    for body in requests:
        if body.get("tools") or body.get("model") != setup["model"].removeprefix("openrouter/"):
            problems.append("unexpected OpenCode tools or model")
        if setup["effort"] != "default" and (body.get("reasoning") or {}).get("effort") != setup["effort"]:
            problems.append("the reasoning effort did not reach OpenRouter")
        if (body.get("response_format") or {}).get("type") != setup["mode"]:
            problems.append("unexpected response format")
        messages = json.dumps(body.get("messages"))
        if not all(value in messages for value in (seat.BRIEFING, seat.PROMPT, seat.PING["description"])):
            problems.append("missing briefing, game tools or report")
    if requests and not all(f"pong {n}" in json.dumps(requests[-1]["messages"]) for n in (1, 2)):
        problems.append("game results did not reach the next reply")
    if (ended.get("total") or {}).get("reasoning_output_tokens") != 90:
        problems.append("OpenCode did not report the expected reasoning usage")
    return seat.verdict(problems, [], requests)


if __name__ == "__main__":
    raise SystemExit(seat.main(sys.argv[1:], {"serve": lambda directory: seat.serve(directory, Seat), "check": check}))
