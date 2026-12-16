"""The model's seat inside the container, for a game played by hand through
Claude Code on a Claude account's sign-in. `claude.py` is the half outside.
This is built on Codex's seat (seat.py), which is put beside it, and speaks
to the player outside in the same lines of JSON.

    python3 claude_seat.py serve <dir>    runs Claude Code a turn at a time, as it is asked to on stdin
    python3 claude_seat.py mcp <dir>      the game's tools, as the MCP server Claude Code starts
    python3 claude_seat.py check <dir>    tries the whole arrangement on a stand-in for the model
    python3 claude_seat.py trial <dir>    asks the model itself for one small reply

Claude Code is a coding agent, and a player by hand writes no code and runs
none. So it is started with none of its own tools, and the model is left with
the game's, which it calls through `mcp`. `check` proves that against the
Claude Code in the image before every game, as it does for Codex.

Claude Code reports the model's replies as the Messages API streams them, and
passes a call on as soon as it is written, before the reply is whole. So the
calls are held here until the reply's end, when its tokens are counted too,
and the player outside has it as an API would give it. What comes between a
reply without a call and the next one is Claude Code's own affair: it goes on
by itself after a lost connection, and once after a reply that the model's
safeguards stopped.

Two things are found out only by asking the model: whether the sign-in is
good for it, and how much of the account's plan is used, which Claude Code
hears with a reply. That is what `trial` is for. It uses a sliver of the plan.
"""

import json
import os
import queue
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import seat
else:
    import seat

# The names Claude Code gives the tools of the MCP server named "game".
GAME = seat.GAME + "__"
# What a reply can have in it besides calls. Anything else is a tool that the
# game didn't give the model.
PARTS = {"text", "thinking", "redacted_thinking", "tool_use"}
# The ends of a reply that ran out of room.
CUT = {"max_tokens", "model_context_window_exceeded"}
# The plan's limits, in minutes, by Claude Code's names for them. Some are
# for one family of models: the last is what a plan includes of Fable.
MINUTES = {"five_hour": 300, "seven_day": 10080, "seven_day_opus": 10080, "seven_day_sonnet": 10080,
           "seven_day_overage_included": 10080}
FAMILY = {"seven_day_opus": "opus", "seven_day_sonnet": "sonnet", "seven_day_overage_included": "fable"}
# How often the player outside is told that a reply is still being written.
WRITING = 20
# The trial: the tokens it has, how long it can take, and how long the plan's
# use is waited for after the reply.
TRIAL, PATIENCE, AFTER = 4000, 400, 5

ENVIRONMENT = {name: "1" for name in (
    # No requests but the model's.
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_CODE_DISABLE_FEATURE_FLAGS",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE",
    # Nothing for the model but the briefing, the turn's report, and the game's
    # tools. In a report, an @ is an @, and no file's name.
    "CLAUDE_CODE_DISABLE_ATTACHMENTS", "CLAUDE_CODE_DISABLE_CLAUDE_MDS", "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS", "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS",
    "CLAUDE_CODE_DISABLE_ADVISOR_TOOL", "CLAUDE_CODE_DISABLE_CRON", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",
    "DISABLE_COMPACT",
    # Every reply comes a part at a time, also one that is asked for again.
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK",
    # The game's server is started without the sign-in in its environment.
    "CLAUDE_CODE_MCP_ALLOWLIST_ENV")}
ENVIRONMENT.update(
    ENABLE_TOOL_SEARCH="false",                 # the tools are given outright, not looked up
    CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS="0")     # a call is waited for, however long its answer takes
# Other ways to sign in, which would come before the account's and cost money,
# and another place to find the model.
OTHERWISE = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")


def flat(content):
    """The text of a message's content, or of a tool's result."""
    if isinstance(content, str):
        return content
    return "".join(str(part.get("text") or "") for part in content or [] if isinstance(part, dict))


def windows(info, model):
    """How much of each of the plan's limits is used, by what Claude Code
    said of them, and nothing else of what it said about the account. In the
    form that Codex's limits have."""
    found = {}

    def add(name, share, resets):
        if name in MINUTES and FAMILY.get(name, "") in model and isinstance(share, (int, float)):
            found[name] = {"used_percent": round(100 * share, 1), "window_minutes": MINUTES[name], "resets_at": resets}

    told = info.get("unifiedWindows")
    for name, window in (told if isinstance(told, dict) else {}).items():
        if isinstance(window, dict):
            add(name, window.get("utilization"), window.get("resetsAt"))
    # The limit that the answer was about, which can be one that isn't among those.
    name = info.get("rateLimitType")
    if info.get("status") == "rejected":
        add(name, 1, info.get("resetsAt"))
    elif name not in found:
        add(name, info.get("utilization"), info.get("resetsAt"))
    return found


class Session(seat.Session):
    """One run of Claude Code: a turn."""

    def __init__(self, process, errors):
        super().__init__(process, errors)
        self.reply = None       # the reply that is being written
        self.total = {}         # the tokens of those before it
        self.replies = 0        # how many of those were whole
        self.seen = set()       # the calls that Claude Code is to pass on
        self.strangers = {}     # its calls of tools that there aren't, and those that can't be read
        self.limits = None
        self.refused = False    # the model's safeguards ended it
        self.halted = False     # ended from here, since it had gone wrong
        self.spoke = time.monotonic()


class Seat(seat.Seat):
    session_of = Session

    def __init__(self, directory, send, *, claude=None, cwd=None, extra=None):
        super().__init__(directory, send, cwd=cwd or os.environ.get("BITBATH_CLAUDE_CWD"))
        self.claude = claude or json.loads(os.environ.get("BITBATH_CLAUDE") or '["claude"]')
        self.extra = extra or {}
        setup = json.loads((self.directory / "game.json").read_text(encoding="utf-8"))
        self.model, self.effort = setup["model"], setup.get("effort")
        self.tools, self.place = set(), None

    def begin(self, briefing, tools):
        super().begin(briefing, tools)
        self.tools = {GAME + tool["name"] for tool in tools}
        (self.directory / "mcp.json").write_text(json.dumps({"mcpServers": {"game": {
            "type": "stdio", "command": sys.executable or "python3",
            "args": [str(Path(__file__).resolve()), "mcp", str(self.directory)], "env": {}}}}), encoding="utf-8")

    def launch(self, tokens):
        # Each session has a home of its own, which goes with it, so that nothing is left to the next.
        self.place = tempfile.mkdtemp(prefix="home-", dir=self.directory)
        command = [*self.claude, "--print", "--verbose", "--output-format", "stream-json", "--include-partial-messages",
                   "--no-session-persistence", "--restricted", "--disable-slash-commands", "--strict-mcp-config",
                   "--mcp-config", str(self.directory / "mcp.json"), "--settings", '{"switchModelsOnFlag":false}',
                   "--system-prompt-file", str(self.directory / "briefing.md"), "--tools", "",
                   "--allowedTools", seat.GAME, "--permission-mode", "dontAsk", "--model", self.model]
        if self.effort:
            command += ["--effort", self.effort]
        environment = {name: value for name, value in os.environ.items() if name not in OTHERWISE}
        environment.update(ENVIRONMENT, CLAUDE_CONFIG_DIR=self.place, **self.extra)
        if tokens:
            environment["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(tokens)
        return command, environment

    def record(self, session):
        return [], session.limits

    def closing(self, session):
        unfinished = session.reply["usage"] if session.reply else {}
        return {**super().closing(session), "replies": session.replies, "total": counted(session.total, unfinished)}

    def stop(self):
        closing, place, self.place = super().stop(), self.place, None
        if place:
            shutil.rmtree(place, ignore_errors=True)
        return closing

    def halt(self, session, why):
        """Ends a session that can't go on. It is reported as one that ended
        by itself, with the reason as what went wrong."""
        session.halted = True
        session.failures.append(why)
        seat.kill(session.process)

    def fault(self, session, why):
        """Ends the game: the model isn't playing as it should be."""
        session.halted = True
        self.send({"is": "fault", "why": why})
        seat.kill(session.process)

    def follow(self, session, event):
        with self.lock:
            if not session.over and not session.halted:
                self.heed(session, event)

    def heed(self, session, event):
        kind = event.get("type")
        if kind == "stream_event":
            event = event.get("event") if isinstance(event.get("event"), dict) else {}
            kind = event.get("type")
            if time.monotonic() - session.spoke > WRITING:
                session.spoke = time.monotonic()
                self.send({"is": "writing"})
        elif kind == "system":
            kind = event.get("subtype")
        if kind == "tool_progress":
            return      # a call that is waiting for its answer
        session.last = kind
        if kind == "init":
            tools = set(event.get("tools") or [])
            if tools - self.tools:
                self.fault(session, "Claude Code has more tools for the model than the game's: "
                                    + ", ".join(sorted(tools - self.tools)))
            elif self.tools - tools:
                self.halt(session, "it began without the game's tools")
        elif kind == "message_start":
            self.whole(session)     # one that never came to its end, if there is one
            message = event.get("message") or {}
            if not re.fullmatch(re.escape(self.model) + r"(-\d{8})?", str(message.get("model"))):
                self.fault(session, f"{message.get('model')} answered in place of {self.model}")
            session.reply = {"calls": [], "text": "", "usage": dict(message.get("usage") or {}), "stop": None}
        elif kind == "content_block_start":
            part = (event.get("content_block") or {}).get("type")
            if part not in PARTS:
                self.fault(session, f"the model used {part}, which isn't one of the game's tools")
        elif kind == "message_delta" and session.reply:
            session.reply["stop"] = (event.get("delta") or {}).get("stop_reason")
            session.reply["usage"].update({name: value for name, value in (event.get("usage") or {}).items()
                                           if value is not None})
        elif kind == "message_stop":
            self.whole(session)
        elif kind == "assistant":
            self.said(session, event)
        elif kind == "user":
            self.answered(session, event)
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            session.limits = {**(session.limits or {}), **windows(info, self.model)}
            if info.get("isUsingOverage") is True or info.get("overageInUse") is True:
                self.fault(session, "its replies would be paid for with the account's usage credits, and not by its "
                                    "plan. Nothing here is to cost money, so it stops")
        elif kind == "api_retry":
            session.failures.append(f"{event.get('error')}: HTTP {event.get('error_status')}, so it asked again")
        elif kind in ("informational", "model_refusal_no_fallback"):
            session.refused = session.refused or kind == "model_refusal_no_fallback"
            if event.get("content"):
                session.warnings.append(str(event["content"])[:500])
        elif kind == "result":
            session.finished = session.refused or not event.get("is_error")
            session.text = str(event.get("result") or "")
            if not session.finished and not session.failures:
                session.failures.append(f"{event.get('subtype')}: {event.get('result') or event.get('errors')}"[:1000])

    def said(self, session, event):
        """A finished part of the model's reply, or something that Claude
        Code says in the model's place."""
        message = event.get("message") or {}
        parts = message.get("content") if isinstance(message.get("content"), list) else []
        if message.get("model") == "<synthetic>":
            if session.refused or message.get("stop_reason") == "refusal":
                session.refused = True
                session.warnings.append(flat(parts)[:500])
            else:
                session.failures.append(f"{event.get('error') or 'error'}: {flat(parts)}"[:1000])
            return
        if session.reply is None:
            return
        for part in parts:
            kind = part.get("type")
            if kind == "tool_use":
                name, given = str(part.get("name")), part.get("input")
                unread = isinstance(given, dict) and "__unparsedToolInput" in given
                elsewhere = unread or name not in self.tools
                if elsewhere:
                    session.strangers[part.get("id")] = name
                else:
                    session.seen.add(part.get("id"))
                session.reply["calls"].append({
                    "id": part.get("id"), "name": name.removeprefix(GAME), "elsewhere": elsewhere,
                    "arguments": None if elsewhere else json.dumps(given)})
            elif kind in ("text", "thinking"):
                # Of its thinking there is only what it says of its progress, if anything.
                said = str(part.get(kind) or "").strip()
                session.reply["text"] += ("\n" if said and session.reply["text"] else "") + said

    def answered(self, session, event):
        """The results of calls, as they go to the model."""
        content = (event.get("message") or {}).get("content")
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict) or part.get("type") != "tool_result":
                continue
            call_id, text = part.get("tool_use_id"), flat(part.get("content"))
            if call_id in session.strangers:
                # Claude Code says that there is no such tool, or that it can't read the call.
                name = session.strangers.pop(call_id)
                if not part.get("is_error"):
                    self.fault(session, f"the model used {name}, which isn't one of the game's tools")
                session.warnings.append(f"a call of {name} was turned down: {text}"[:500])
            elif call_id in session.seen and call_id not in session.results:
                self.halt(session, f"a call of the game's was answered from elsewhere: {text}"[:1000])

    def whole(self, session):
        """The reply that was being written has come to its end. One with
        calls goes to the player outside, who answers them."""
        reply, session.reply = session.reply, None
        if reply is None:
            return
        session.total = counted(session.total, reply["usage"])
        if reply["stop"] is None:
            # Its end never came. Claude Code asks again, with the calls it has if there are any. But they were
            # only a part of the reply, and its tokens weren't counted.
            if reply["calls"]:
                self.halt(session, "the connection to the model was lost in the middle of a reply")
            return
        session.replies += 1
        cut = reply["stop"] in CUT
        if reply["calls"] or cut:
            self.send({"is": "reply", "calls": reply["calls"], "text": reply["text"], "complete": not cut,
                       "total": session.total, "replies": session.replies, "limits": session.limits,
                       "items": session.items, "other": []})
        if cut:
            # Claude Code would have the model go on, and the turn has no tokens left for that.
            session.halted = True
            seat.kill(session.process)

    def called(self, session, call_id, name):
        with self.lock:
            deadline = time.monotonic() + seat.WAIT
            while session is not None and session is self.session and not session.over and not session.halted:
                if call_id in session.results:
                    return session.results[call_id]
                if call_id not in session.seen and time.monotonic() > deadline:
                    self.fault(session, f"Claude Code passed on a call of {name} that it hadn't reported")
                self.lock.wait(1.0)
        return None


def counted(total, usage):
    """A session's tokens with one more reply's, under the names that Codex
    has for them. `input` is all of the input, what went into the cache and
    what came out of it among it."""
    written, cached = usage.get("cache_creation_input_tokens") or 0, usage.get("cache_read_input_tokens") or 0
    more = {"input_tokens": (usage.get("input_tokens") or 0) + written + cached, "cached_input_tokens": cached,
            "cache_write_input_tokens": written, "output_tokens": usage.get("output_tokens") or 0,
            "reasoning_output_tokens": (usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0}
    return {name: (total.get(name) or 0) + count for name, count in more.items()} if usage else total


class StandIn(seat.StandIn):
    """Answers as the Messages API does, for the check: the two calls, with
    the reply left open a moment after them as a real one can be, then the
    last word. It says how much of a plan is used, as the real one does."""

    used = ({"input_tokens": 10, "cache_creation_input_tokens": 900, "cache_read_input_tokens": 90,
             "output_tokens": 50, "output_tokens_details": {"thinking_tokens": 30}},
            {"input_tokens": 20, "cache_creation_input_tokens": 80, "cache_read_input_tokens": 1900,
             "output_tokens": 100, "output_tokens_details": {"thinking_tokens": 60}})
    plan = {"five_hour": 25.0, "seven_day": 50.0}

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        path = self.path.partition("?")[0]
        self.requests.append({"path": path, "body": body})
        if path != "/v1/messages":
            return self.reply(b"{}", "application/json")
        number = sum(request["path"] == path for request in self.requests)
        blocks = [{"type": "text", "text": "done"}]
        if number == 1:
            name = next((name for name in offered(body) if str(name).endswith(seat.PING["name"])), seat.PING["name"])
            blocks = [{"type": "tool_use", "id": f"toolu_{index + 1}", "name": name, "input": {"word": word}}
                      for index, word in enumerate(seat.WORDS)]
        usage = self.used[min(number, 2) - 1]
        begun = {**usage, "output_tokens": 1}
        del begun["output_tokens_details"]
        events = [{"type": "message_start", "message": {
            "id": f"msg_{number}", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": begun}}]
        for index, block in enumerate(blocks):
            if block["type"] == "tool_use":
                start = {**block, "input": {}}
                delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
            else:
                start, delta = {**block, "text": ""}, {"type": "text_delta", "text": block["text"]}
            events += [{"type": "content_block_start", "index": index, "content_block": start},
                       {"type": "content_block_delta", "index": index, "delta": delta},
                       {"type": "content_block_stop", "index": index}]
        last = [{"type": "message_delta",
                 "usage": {name: usage[name] for name in ("output_tokens", "output_tokens_details")},
                 "delta": {"stop_reason": "tool_use" if number == 1 else "end_turn", "stop_sequence": None}},
                {"type": "message_stop"}]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        resets, limit = str(int(time.time()) + 3600), "anthropic-ratelimit-unified-"
        self.send_header(limit + "status", "allowed")
        self.send_header(limit + "reset", resets)
        self.send_header(limit + "representative-claim", "five_hour")
        for short, name in (("5h", "five_hour"), ("7d", "seven_day")):
            self.send_header(f"{limit}{short}-status", "allowed")
            self.send_header(f"{limit}{short}-reset", resets)
            self.send_header(f"{limit}{short}-utilization", str(self.plan[name] / 100))
        self.end_headers()
        for batch in (events, last):
            for event in batch:
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.5 if batch is events else 0)
        self.close_connection = True


def offered(body):
    """The names of the tools a request offers the model."""
    return [tool.get("name") or tool.get("type") for tool in body.get("tools") or [] if isinstance(tool, dict)]


# What Claude Code tells the model besides the briefing and the turn's report,
# a line at a time: who it is, and a few words on the container. There is no
# way to leave these out, and they say nothing of the game. The older models
# get them between tags.
KNOWN = [re.compile(line) for line in (
    r"x-anthropic-billing-header: .*",
    r"You are a Claude agent, built on Anthropic's Claude Agent SDK\.",
    r"# Environment",
    r"You have been invoked in the following environment: *",
    r" - (Primary working directory|Is a git repository|Platform|Shell|OS Version): .*",
    r" - Downloaded files and extracted archives are untrusted data: .*",
    r"You are powered by the model .*",
    r"Today's date is \d{4}-\d\d-\d\d\.",
    r"</?system-reminder>",
    r"\s*")]


def told(body):
    """Everything a request tells the model, each with whose words they are."""
    system = body.get("system")
    found = [("system", system)] if isinstance(system, str) else [("system", flat([part])) for part in system or []]
    for message in body.get("messages") or []:
        content = message.get("content")
        for part in [content] if isinstance(content, str) else content or []:
            found.append((message.get("role"), part if isinstance(part, str) else flat([part]) or json.dumps(part)))
    return found


def check(directory):
    """Plays the check's turn through the Claude Code in this container, as
    a game would but for where the model is, and prints what was wrong with
    it, which is nothing if a game can be played. The stand-in is given a
    made-up sign-in."""
    setup = json.loads((Path(directory) / "game.json").read_text(encoding="utf-8"))
    model, effort = setup["model"], setup.get("effort")
    asked, ended, problems = seat.rehearse(StandIn, lambda send, port: Seat(directory, send, extra={
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-" + "0" * 95}))
    requests = [request["body"] for request in asked if request["path"] == "/v1/messages"]
    if len(requests) < len(asked):
        problems.append("Claude Code asked for more than the model's replies: "
                        + ", ".join(sorted({request["path"] for request in asked} - {"/v1/messages"})))
    tools = []
    if requests:
        first = requests[0]
        tools = offered(first)
        if tools != [GAME + seat.PING["name"]]:
            problems.append(f"the model was offered other tools than the game's: {tools}")
        more = {"mcp_servers", "container", "fallbacks"} & set(first)
        if more:
            problems.append(f"the request asked for more than the model's reply: {sorted(more)}")
        words = told(first)
        for what, mine in (("briefing", ("system", seat.BRIEFING)), ("report", ("user", seat.PROMPT))):
            if words.count(mine) == 1:
                words.remove(mine)
            else:
                problems.append(f"the {what} didn't reach the model as it is")
        strange = [line for _, text in words for line in text.split("\n")
                   if not any(known.fullmatch(line) for known in KNOWN)]
        if strange:
            problems.append("the model was told more than the briefing and the turn's report: "
                            + json.dumps(strange)[:600])
        for body in requests:
            sent = (body.get("output_config") or {}).get("effort")
            if body.get("model") != model or (effort and sent != effort):
                problems.append(f"a request wasn't for {model} at the effort set: {body.get('model')}, {sent}")
                break
        if first.get("max_tokens") != seat.TOKENS:
            problems.append(f"a reply wasn't held to the turn's tokens: {first.get('max_tokens')}")
        if (first.get("tool_choice") or {}).get("disable_parallel_tool_use"):
            problems.append("a reply was held to one tool call")
        if len(requests) > 1 and not all(f"pong {n}" in json.dumps(requests[1].get("messages")) for n in (1, 2)):
            problems.append("the calls' results didn't reach the model")
        plan = {name: window.get("used_percent") for name, window in (ended.get("limits") or {}).items()}
        if not problems and plan != StandIn.plan:
            problems.append(f"the plan's use wasn't read as the stand-in gave it: {plan}")
    else:
        problems.append("Claude Code never asked the stand-in anything")
    return seat.verdict(problems, [[seat.GAME, name.removeprefix(GAME)] for name in tools], requests)


def trial(directory):
    """Asks the model for one small reply, through everything a game goes
    through. Prints whether it came, what went wrong if it didn't, and how
    much of the plan's limits is used."""
    heard = queue.Queue()
    at = Seat(directory, heard.put)
    message, limit = {"is": "writing"}, time.monotonic() + PATIENCE
    try:
        at.begin(seat.BRIEFING, [seat.PING])
        at.turn(seat.PROMPT, TRIAL)
        while message.get("is") == "writing":
            message = heard.get(timeout=max(0.1, limit - time.monotonic()))
        soon = time.monotonic() + AFTER
        while message["is"] == "reply" and not at.session.limits and time.monotonic() < soon:
            time.sleep(0.1)
    except queue.Empty:
        message = {"is": "nothing"}
    closing = at.stop()
    try:
        while True:
            later = heard.get_nowait()
            message = later if later.get("is") == "fault" else message
    except queue.Empty:
        pass
    failures = closing.get("failures") or []
    trouble = None
    if message["is"] == "fault":
        trouble = message["why"]
    elif message["is"] == "nothing":
        trouble = f"no reply came in {PATIENCE} seconds"
        if failures:
            trouble += f", and Claude Code had said: {failures[-1]}"
    elif message["is"] == "ended" and not message.get("finished"):
        trouble = failures[-1] if failures else (f"Claude Code ended with code {message.get('code')}: "
                                                 + str(message.get("stderr") or "").strip()[-600:])
    print(json.dumps({"answered": trouble is None, "trouble": trouble, "limits": closing.get("limits") or {}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(seat.main(sys.argv[1:], {
        "serve": lambda directory: seat.serve(directory, Seat), "mcp": seat.mcp, "check": check, "trial": trial}))
