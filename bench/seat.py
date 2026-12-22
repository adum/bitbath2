"""The model's seat inside the container, for a game played by hand through
Codex on an account's sign-in. `codex.py` is the half outside; this half
runs under the image's own Python and uses nothing but the standard library.
The seat for Claude Code (claude_seat.py) is built on this one.

    python3 seat.py serve <dir>     runs Codex a turn at a time, as it is asked to on stdin
    python3 seat.py mcp <dir>       the game's tools, as the MCP server Codex starts
    python3 seat.py check <dir>     tries the whole arrangement on a stand-in for the model
    python3 seat.py limits <dir>    says how much of the account's plan is used, without using any

Codex is a coding agent, and a player by hand writes no code and runs none.
So its own tools are switched off (`codex.settings`), and the model is left
with the game's tools, which it calls through `mcp` here. `check` proves
that against the Codex in the image before every game: it runs a turn with a
stand-in in the model's place, and looks at what Codex offered it.

`serve` speaks lines of JSON with the player outside:

    in   {"do": "begin", "briefing": ..., "tools": [...]}      once
         {"do": "turn", "prompt": ..., "tokens": ...}          a new session for a turn, with the tokens it has
         {"do": "results", "results": [[call id, text], ...]}  for the last reply's calls
         {"do": "stop"}                                        the turn is over: end the session
    out  {"is": "ready"}
         {"is": "reply", "calls": [...], "total": usage, ...}  one reply of the model's, whole
         {"is": "ended", "code": ..., "text": ..., ...}        the session ended by itself
         {"is": "stopped", ...}
         {"is": "fault", "why": ...}

A reply is one response of the model's, with every tool call in it. Codex
passes a call on the moment the model has written it, before the response
is finished and its tokens are counted, so the first call of a response is
held here until Codex's own record of the session shows the response whole.
The player outside then has the reply as an API would give it: all of its
calls, and what it used, before any of them is carried out.
"""

import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The namespace Codex gives the tools of the MCP server named "game".
GAME = "mcp__game"
# What Codex keeps of a session besides the model's tool calls, in its record.
QUIET = {"message", "reasoning", "function_call_output"}
# Tools of Codex's own that it offers whenever an MCP server is set up, and
# one for asking the user, which works only at a terminal. They reach
# nothing but the game's own server.
OWN = {"list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource", "request_user_input"}
# How long a call waits for Codex's record to show the response it is in.
WAIT = 120
# How often Codex is asked how much of the plan is used, until it says, and
# how long it has to answer.
ASKS, ANSWER = 3, 20


def responses(lines):
    """The model's responses in a session's record so far, and the account's
    limits as last reported. Each response has its calls of the game's
    tools, anything else it called, its text, and the session's usage up
    to it."""
    found, limits = [], None
    calls, other, text = [], [], []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue    # the last line, half written
        payload = entry.get("payload") if isinstance(entry, dict) else None
        if not isinstance(payload, dict):
            continue
        kind, what = entry.get("type"), payload.get("type")
        if kind == "response_item" and what == "function_call" and payload.get("namespace") == GAME:
            calls.append({"id": payload.get("call_id"), "name": payload.get("name"),
                          "arguments": payload.get("arguments")})
        elif kind == "response_item" and what == "message":
            if payload.get("role") == "assistant":
                text += [part.get("text") or "" for part in payload.get("content") or []
                         if isinstance(part, dict) and part.get("type") == "output_text"]
        elif kind == "response_item" and what not in QUIET:
            other.append(str(payload.get("name") or what))
        elif kind == "token_usage_record":
            found.append({"calls": calls, "other": other, "text": "".join(text),
                          "total": payload.get("thread_token_usage") or {}})
            calls, other, text = [], [], []
        elif kind == "event_msg" and what == "token_count" and payload.get("rate_limits"):
            limits = payload["rate_limits"]
    return found, limits


class Session:
    """One run of Codex: a turn."""

    def __init__(self, process, errors):
        self.process, self.errors = process, errors
        self.thread = None      # Codex's name for it, which its record's file carries
        self.results = {}       # the results the player has given, by call
        self.told = set()       # the calls of the replies the player has been sent
        self.text = ""          # the model's last message
        self.failures, self.warnings, self.items = [], [], []
        self.last = None        # the kind of the last event it reported
        self.finished = False   # it came to its own end, with nothing wrong
        self.over = False       # stopped from outside


class Seat:
    session_of = Session

    def __init__(self, directory, send, *, home=None, codex=None, cwd=None):
        self.directory = Path(directory)
        self.send = send
        self.home = Path(home or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.codex = codex or json.loads(os.environ.get("BITBATH_CODEX") or '["codex"]')
        self.cwd = cwd or os.environ.get("BITBATH_CODEX_CWD") or "/workspace"
        self.lock = threading.Condition()
        self.session = None
        self.token = secrets.token_hex(16)
        self.server = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self.accept, daemon=True).start()

    def begin(self, briefing, tools):
        """Leaves the briefing where Codex's settings name it as the model's
        instructions, and the tools where `mcp` finds them."""
        (self.directory / "briefing.md").write_text(briefing, encoding="utf-8", newline="\n")
        (self.directory / "seat.json").write_text(json.dumps({
            "port": self.server.getsockname()[1], "token": self.token, "tools": tools}), encoding="utf-8")

    def launch(self, tokens):
        """The command for a session, and the environment it runs in. Codex
        can't be held to a number of tokens, so it isn't told of the turn's."""
        return ([*self.codex, "exec", "--json", "--strict-config", "--ignore-rules", "--skip-git-repo-check",
                 "--dangerously-bypass-approvals-and-sandbox", "--cd", self.cwd, "-"],
                {**os.environ, "CODEX_HOME": str(self.home)})

    def turn(self, prompt, tokens=None):
        self.stop()
        command, environment = self.launch(tokens)
        errors = open(self.directory / "program.err", "w+", encoding="utf-8", errors="replace")
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, cwd=self.cwd, env=environment,
            encoding="utf-8", errors="replace", start_new_session=os.name == "posix")
        session = self.session_of(process, errors)
        with self.lock:
            self.session = session
        threading.Thread(target=self.watch, args=(session,), daemon=True).start()
        try:
            process.stdin.write(prompt)
            process.stdin.close()
        except OSError:
            pass    # it ended before it read: `watch` reports that

    def record(self, session):
        """What Codex's own record of a session holds so far."""
        if not session.thread:
            return [], None
        for path in self.home.glob(f"sessions/*/*/*/rollout-*{session.thread}.jsonl"):
            try:
                return responses(path.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                break
        return [], None

    def watch(self, session):
        """Follows a session's events to its end, and reports the end unless
        the session was stopped."""
        for line in session.process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                self.follow(session, event)
        code = session.process.wait()
        with self.lock:
            if session.over:
                return
            self.lock.notify_all()
            # Sent before the lock is let go: after it, the session can be stopped and another
            # begun, whose end this would be taken for.
            self.send({"is": "ended", "code": code, **self.closing(session)})

    def follow(self, session, event):
        """Takes in one event of a session's."""
        kind, item = event.get("type"), event.get("item")
        session.last, session.finished = kind, kind == "turn.completed"
        if kind == "thread.started":
            with self.lock:
                session.thread = event.get("thread_id")
                self.lock.notify_all()
        elif kind in ("error", "turn.failed"):
            problem = event.get("message") or event.get("error")
            while isinstance(problem, dict):
                problem = problem.get("message") or problem.get("error")
            session.failures.append(str(problem or json.dumps(event))[:1000])
        elif kind in ("item.started", "item.completed") and isinstance(item, dict):
            what = item.get("type")
            if what == "agent_message":
                session.text = str(item.get("text") or "")
            elif what == "error":
                if kind == "item.completed":
                    session.warnings.append(str(item.get("message") or "")[:500])
            elif what != "reasoning" and not (what == "mcp_tool_call" and item.get("server") == "game"):
                # Anything else the model did: a command, a file, a tool that isn't the game's.
                name = str(item.get("tool") if what == "mcp_tool_call" else what)
                if name not in session.items:
                    session.items.append(name)

    def closing(self, session):
        found, limits = self.record(session)
        try:
            session.errors.seek(0)
            stderr = session.errors.read()[-2000:]
        except (OSError, ValueError):
            stderr = ""
        return {"text": session.text, "replies": len(found), "total": found[-1]["total"] if found else {},
                "other": [name for response in found for name in response["other"]], "items": session.items,
                "failures": session.failures, "warnings": session.warnings, "stderr": stderr, "last": session.last,
                "finished": session.finished, "limits": limits}

    def accept(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.answer, args=(connection,), daemon=True).start()

    def answer(self, connection):
        """One call of a game tool, from `mcp`: answered with the result the
        player gives, or not at all if the turn ends first."""
        with connection, connection.makefile("rw", encoding="utf-8", newline="\n") as stream:
            try:
                call = json.loads(stream.readline())
            except ValueError:
                return
            if not isinstance(call, dict) or call.get("token") != self.token:
                return
            session = self.session
            result = self.called(session, call.get("id"), call.get("name"))
            if result is not None:
                try:
                    stream.write(json.dumps({"text": result}) + "\n")
                    stream.flush()
                except OSError:
                    pass    # the program has gone, and its server with it
            elif session is not None:
                # The turn is over. The program goes before its call is let go, or
                # it would take the call as answered and ask the model for more.
                try:
                    session.process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    pass

    def called(self, session, call_id, name):
        with self.lock:
            deadline = time.monotonic() + WAIT
            while session is not None and session is self.session and not session.over:
                if call_id in session.results:
                    return session.results[call_id]
                if call_id not in session.told:
                    found, limits = self.record(session)
                    reply = next((r for r in found if any(c["id"] == call_id for c in r["calls"])), None)
                    if reply is not None:
                        session.told.update(c["id"] for c in reply["calls"])
                        # Everything the session has used up to this reply, the responses
                        # before it that called none of the game's tools among it.
                        before = found[:found.index(reply)]
                        self.send({"is": "reply", "calls": reply["calls"], "text": reply["text"],
                                   "total": reply["total"], "replies": len(before) + 1, "limits": limits,
                                   "items": session.items,
                                   "other": [n for r in before + [reply] for n in r["other"]]})
                    elif time.monotonic() > deadline or session.process.poll() is not None:
                        session.told.add(call_id)
                        self.send({"is": "fault", "why": f"Codex passed on a call of {name} that its record of "
                                                         "the session doesn't hold"})
                self.lock.wait(1.0 if call_id in session.told else 0.05)
        return None

    def deliver(self, results):
        with self.lock:
            if self.session is not None:
                self.session.results.update({call_id: text for call_id, text in results})
                self.lock.notify_all()

    def stop(self):
        """Ends the session, if one is running, and says what it came to."""
        with self.lock:
            session, self.session = self.session, None
            if session is None:
                return {}
            session.over = True
        closing = self.closing(session)
        kill(session.process)
        with self.lock:
            self.lock.notify_all()
        session.errors.close()
        return closing


def kill(process):
    """The program can be a launcher and another that it starts: both go."""
    if process.poll() is None:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def serve(directory, kind=Seat):
    out = threading.Lock()

    def send(message):
        with out:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()

    seat = kind(directory, send)
    try:
        for line in sys.stdin:
            try:
                ask = json.loads(line)
            except ValueError:
                continue
            do = ask.get("do")
            if do == "begin":
                seat.begin(ask["briefing"], ask["tools"])
                send({"is": "ready"})
            elif do == "turn":
                seat.turn(ask["prompt"], ask.get("tokens"))
            elif do == "results":
                seat.deliver(ask["results"])
            elif do == "stop":
                send({"is": "stopped", **seat.stop()})
            elif do == "quit":
                break
    finally:
        seat.stop()     # the player outside has gone, or said so
    return 0


def mcp(directory):
    """The game's tools, as the program's MCP server: each call goes to
    `serve`, and its answer comes back from the player outside."""
    setup = json.loads((Path(directory) / "seat.json").read_text(encoding="utf-8"))
    tools = [{"name": tool["name"], "description": tool["description"], "inputSchema": tool["parameters"]}
             for tool in setup["tools"]]

    def call(params):
        about = params.get("_meta") or {}
        call_id = about.get("callId") or about.get("claudecode/toolUseId")      # as Codex has it, and Claude Code
        with socket.create_connection(("127.0.0.1", setup["port"])) as connection, \
                connection.makefile("rw", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps({"token": setup["token"], "id": call_id, "name": params.get("name")}) + "\n")
            stream.flush()
            line = stream.readline()
        if not line:
            return {"content": [{"type": "text", "text": "Not done: your turn is over."}], "isError": True}
        return {"content": [{"type": "text", "text": json.loads(line)["text"]}], "isError": False}

    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get("id") is None:
            continue    # a notification: nothing to answer
        method, params = message.get("method"), message.get("params") or {}
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                               "capabilities": {"tools": {}}, "serverInfo": {"name": "game", "version": "1"}}
        elif method == "tools/list":
            reply["result"] = {"tools": tools}
        elif method == "tools/call":
            reply["result"] = call(params)
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": f"no method {method}"}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
    return 0


def batch_schema(tools, *, strict=False):
    """One ordered batch of the player's tools for a structured response."""
    choices = [{"type": "object", "description": tool["description"],
                "properties": {"name": {"type": "string", "enum": [tool["name"]]},
                               "arguments": tool["parameters"]}, "required": ["name", "arguments"]}
               for tool in tools]
    form = {"type": "object", "required": ["calls"],
            "properties": {"calls": {"type": "array", "items": {"anyOf": choices}}, "text": {"type": "string"}}}
    if strict:
        form["required"].append("text")
        for obj in [form, *choices]:
            obj["additionalProperties"] = False
    return form


def batch_calls(output, names, program):
    batch = output.get("calls") if isinstance(output, dict) else None
    if not isinstance(batch, list):
        raise ValueError(f"{program} returned no structured game calls")
    calls = []
    for index, call in enumerate(batch):
        if not isinstance(call, dict) or call.get("name") not in names:
            raise ValueError(f"{program} requested a tool outside the game")
        calls.append(dict(id=str(index), name=call["name"], arguments=json.dumps(call.get("arguments"))))
    return calls


# The check's turn in miniature: a briefing, a prompt, one tool, and what the
# stand-in answers with: two calls in one response, then a last word.
BRIEFING = "You are being tested. Call the tool you are given."
PROMPT = "Call ping twice."
PING = {"name": "ping", "description": "Answers pong.",
        "parameters": {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"],
                       "additionalProperties": False}}
WORDS = ("one", "two")
TOKENS = 31000      # what the turn has for the model's output


def offered(body):
    """The tools a request offers the model, each with its namespace, and
    None for a tool that stands by itself."""
    names = []

    def gather(tools, space=None):
        for tool in tools or []:
            if tool.get("type") == "namespace":
                gather(tool.get("tools"), tool.get("name"))
            else:
                names.append((None if space == "functions" else space, tool.get("name") or tool.get("type")))

    gather(body.get("tools"))
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            gather(item.get("tools"))
    return names


class StandIn(BaseHTTPRequestHandler):
    """Answers as the Responses API does, for the check: the two calls, with
    the response left open a moment after them as a real one can be, then
    the last word."""

    protocol_version = "HTTP/1.1"
    requests = None     # the server's list of the bodies it was sent
    # What each of its responses says it used.
    used = ({"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 100}, "output_tokens": 50,
             "output_tokens_details": {"reasoning_tokens": 30}, "total_tokens": 1050},
            {"input_tokens": 2000, "input_tokens_details": {"cached_tokens": 200}, "output_tokens": 100,
             "output_tokens_details": {"reasoning_tokens": 60}, "total_tokens": 2100})

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply(b'{"data": [], "models": []}', "application/json")

    def reply(self, data, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"unread": self.headers.get("Content-Encoding") or "not JSON"}
        if not self.path.endswith("/responses"):
            return self.reply(b"{}", "application/json")
        self.requests.append(body)
        number = len(self.requests)
        items = []
        if number == 1:
            space = next((space for space, name in offered(body) if name == PING["name"]), None)
            for index, word in enumerate(WORDS):
                item = {"type": "function_call", "call_id": f"call_{index + 1}", "name": PING["name"],
                        "arguments": json.dumps({"word": word})}
                if space:
                    item["namespace"] = space
                items.append(item)
        else:
            items.append({"type": "message", "role": "assistant",
                          "content": [{"type": "output_text", "text": "done"}]})
        events = [{"type": "response.created", "response": {"id": f"resp_{number}"}}]
        events += [{"type": "response.output_item.done", "item": item} for item in items]
        usage = self.used[min(number, 2) - 1]
        last = {"type": "response.completed", "response": {"id": f"resp_{number}", "usage": usage}}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for event in events:
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
        self.wfile.flush()
        time.sleep(0.5)
        self.wfile.write(f"event: {last['type']}\ndata: {json.dumps(last)}\n\n".encode())
        self.wfile.flush()
        self.close_connection = True


def texts(body, role):
    return [part.get("text") for item in body.get("input") or []
            if isinstance(item, dict) and item.get("type") == "message" and item.get("role") == role
            for part in item.get("content") or [] if isinstance(part, dict)]


def rehearse(standin, seated, port=0):
    """Plays the check's turn with a stand-in in the model's place. `seated`
    makes the seat, from what is to hear it and the stand-in's port. Returns
    what the stand-in was asked, how the session ended, and what was wrong
    with the way the turn went."""
    requests, heard, arrived = [], [], threading.Condition()
    server = ThreadingHTTPServer(("127.0.0.1", port), type("Handler", (standin,), {"requests": requests}))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def send(message):
        with arrived:
            if message.get("is") != "writing":
                heard.append(message)
                arrived.notify_all()

    def wait(seconds=90):
        with arrived:
            if not arrived.wait_for(lambda: heard, seconds):
                return {"is": "nothing"}
            return heard.pop(0)

    problems, ended, wrote = [], {}, [used["output_tokens"] for used in standin.used]
    seat = seated(send, server.server_address[1])
    try:
        seat.begin(BRIEFING, [PING])
        seat.turn(PROMPT, TOKENS)
        reply = wait()
        calls = reply.get("calls") or []
        if reply.get("is") != "reply":
            problems.append(f"no reply came of the stand-in's two calls, but this: {json.dumps(reply)[:1500]}")
        else:
            got = [(call.get("name"), call.get("arguments")) for call in calls]
            if got != [(PING["name"], json.dumps({"word": word})) for word in WORDS]:
                problems.append(f"the reply's calls weren't the two the stand-in made: {got}")
            if (reply.get("total") or {}).get("output_tokens") != wrote[0]:
                problems.append(f"the reply's tokens weren't counted as the stand-in gave them: {reply.get('total')}")
            seat.deliver([[call.get("id"), f"pong {index + 1}"] for index, call in enumerate(calls)])
            ended = wait()
            total = (ended.get("total") or {}).get("output_tokens")
            if ended.get("is") != "ended" or ended.get("code") != 0 or ended.get("text") != "done":
                problems.append(f"the session didn't end as it should have: {json.dumps(ended)[:1500]}")
            elif total != sum(wrote):
                problems.append(f"the session's tokens weren't counted as the stand-in gave them: {ended.get('total')}")
            elif ended.get("items") or ended.get("other"):
                problems.append(f"something besides the game's tools was used: {ended.get('items')} {ended.get('other')}")
    finally:
        seat.stop()
        server.shutdown()
    return requests, ended, problems


def verdict(problems, offered, requests):
    """Prints what a check found, for the half outside."""
    print(json.dumps({"ok": not problems, "problems": problems, "offered": offered, "requests": len(requests)}))
    return 0


def check(directory):
    """Plays the check's turn through the Codex in this container, with the
    settings a game's Codex has but for where the model is, and prints what
    was wrong with it, which is nothing if a game can be played."""
    home = Path(directory) / "check"
    settings = (home / "config.toml").read_text(encoding="utf-8")
    port = int(re.search(r'base_url = "http://127\.0\.0\.1:(\d+)/', settings).group(1))
    model = re.search(r'^model = "([^"]+)"', settings, re.M).group(1)
    effort = re.search(r'^model_reasoning_effort = "([^"]+)"', settings, re.M)
    requests, _, problems = rehearse(StandIn, lambda send, port: Seat(directory, send, home=home), port)
    tools = []
    if requests:
        first = requests[0]
        tools = offered(first)
        mine = {(GAME, PING["name"])}
        extra = [tool for tool in tools if tool not in mine and not (tool[0] in (None, "message_user") and tool[1] in OWN)]
        if extra or not mine <= set(tools):
            problems.append(f"the model was offered other tools than the game's: {tools}")
        if texts(first, "developer") != [BRIEFING] or texts(first, "user") != [PROMPT] or first.get("instructions"):
            problems.append("the model was told more than the briefing and the turn's report: "
                            f"{json.dumps([first.get('instructions')] + texts(first, 'developer') + texts(first, 'user'))[:600]}")
        kinds = {item.get("type") for item in first.get("input") or [] if isinstance(item, dict)}
        if kinds - {"message", "additional_tools"}:
            problems.append(f"the request carried more than messages: {sorted(kinds)}")
        if first.get("model") != model or (effort and (first.get("reasoning") or {}).get("effort") != effort.group(1)):
            problems.append(f"the request wasn't for {model} at the effort set: {first.get('model')}, {first.get('reasoning')}")
        if first.get("parallel_tool_calls") is not True:
            problems.append("a reply was held to one tool call")
        if len(requests) > 1 and not all(f"pong {n}" in json.dumps(requests[1].get("input")) for n in (1, 2)):
            problems.append("the calls' results didn't reach the model")
    else:
        problems.append("Codex never asked the stand-in anything")
    return verdict(problems, tools, requests)


def told(home):
    """How much of each of the plan's limits is used, as Codex tells the apps
    that are built on it, and nothing else of what it tells them about the
    account. In the form that a session's record has it, or {} if Codex
    doesn't say. `home` is a directory with the sign-in in it."""
    codex = json.loads(os.environ.get("BITBATH_CODEX") or '["codex"]')
    try:
        with subprocess.Popen([*codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env={**os.environ, "CODEX_HOME": str(home)}, encoding="utf-8",
                              errors="replace", start_new_session=os.name == "posix") as process:
            late = threading.Timer(ANSWER, kill, (process,))
            late.start()
            try:
                return asked(process)
            finally:
                late.cancel()
                kill(process)
    except OSError:
        return {}   # it couldn't be started, or it ended before it was asked


def asked(process):
    """`told`, with Codex running."""
    def say(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    say({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "client", "version": "1"}}})
    for line in process.stdout:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or "method" in message:
            continue    # something Codex says or asks by itself
        if message.get("id") == 1:
            say({"method": "initialized"})
            say({"id": 2, "method": "account/rateLimits/read", "params": {"excludeResetCreditDetails": True}})
        elif message.get("id") == 2:
            windows = (message.get("result") or {}).get("rateLimits") or {}
            return {name: {"used_percent": window.get("usedPercent"), "window_minutes": window.get("windowDurationMins"),
                           "resets_at": window.get("resetsAt")}
                    for name, window in windows.items() if name in ("primary", "secondary") and isinstance(window, dict)}
    return {}


def limits(directory):
    """Prints how much of the account's plan is used. No model is asked
    anything, so it takes nothing of the plan."""
    signed_in = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
    for ask in range(ASKS):
        if ask:
            time.sleep(1)
        # Codex, run this way, fills its home with things of its own, skills among them. The
        # game's Codex does without those, so this one has a home that goes when it is done.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            if signed_in.is_file():
                shutil.copyfile(signed_in, Path(home) / "auth.json")
            windows = told(home)
        if windows:
            break
    print(json.dumps(windows))
    return 0


def main(argv, commands=None):
    commands = commands or {"serve": serve, "mcp": mcp, "check": check, "limits": limits}
    if len(argv) == 2 and argv[0] in commands:
        return commands[argv[0]](argv[1])
    print(f"usage: python3 {Path(sys.argv[0]).name} {'|'.join(commands)} <directory>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
