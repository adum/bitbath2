"""One local game against an offline agent, using the Play page's match API.

The native runner owns the game and clock. Closing the browser has no
effect on the seat, and no private game directory is served over HTTP.
"""

import json
import secrets
import subprocess
import threading
import time
from contextlib import ExitStack
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import agent, play, rated, reflection
from .sandbox import BenchmarkError, ROOT

REPLAY_SECONDS = 600
WEB = ROOT / "web"
MAX_SECONDS = (2**32 - 1) // 1000  # The rules store milliseconds in u32.


class Match:
    def __init__(self, game):
        self.id = secrets.token_hex(12)
        self.seat = 3 - game.record["side"]
        self.opponent = game.record["agent"].capitalize()
        self.names = ["Human", self.opponent] if self.seat == 1 else [self.opponent, "Human"]
        self.path = game.directory / "replay.bbr"
        self.bank = game.record["bank"]
        self.changed = threading.Condition()
        self.revision = 0
        self.undoable = 0
        self.pending = False
        self.report = None
        self.header = self.frame = self.result = self.replay = self.error = None

    def update(self, frame):
        with self.changed:
            if not self.header:
                self.header, _ = play.replay_ends(self.path)
                self.header["players"] = [dict(name=name, command="") for name in self.names]
                self.header["rated"] = False
            # As in the hosted match API, distinguish a capture from a build
            # even if the player reloads midway through the turn.
            board = frame["board"]
            if board["player"] == self.seat:
                if "logs" in frame or not self.frame:
                    board["ownedAtStart"] = [c[0] == self.seat for c in board["cities"]]
                else:
                    board["ownedAtStart"] = self.frame["board"]["ownedAtStart"]
            if "logs" in frame and self.frame:
                # Both frames already have this seat's fog of war applied by the referee.
                old, new = self.frame["board"]["units"], frame["board"]["units"]
                self.report = dict(before=[u for u in old if u[1] == self.seat],
                                   after=[u for u in new if u[1] == self.seat],
                                   sight=[[u[:5] for u in units if u[1] != self.seat and not (len(u) > 12 and u[12])]
                                          for units in (old, new)],
                                   logs=[line.split()[1:] for line in frame["logs"]])
            self.frame = frame
            self.started = time.monotonic()
            self.revision += 1
            self.changed.notify_all()

    def complete(self):
        with self.changed:
            _, result = play.replay_ends(self.path)
            if result:
                self.replay = rated.public(self.path.read_bytes(), self.names, agents=True)
                self.result = json.loads(self.replay.rstrip().splitlines()[-1])
            else:
                self.error = "The local referee stopped before the game finished."
            self.revision += 1
            self.changed.notify_all()

    def state(self, since=None, order=None, revision=None, manual=False, undo=0):
        with self.changed:
            if self.error:
                return 503, {"error": self.error}
            if not self.revision:
                return 503, {"error": "The game is starting. Reload in a moment."}
            if order is not None:
                if (self.result or self.pending or revision != self.revision
                        or self.frame["board"]["player"] != self.seat):
                    return 409, {"error": "The position has changed. Refreshing the board."}
                if undo > self.undoable:
                    return 409, {"error": "That action cannot be undone."}
                before = self.frame["board"]["vis"]
                self.pending = True
                try:
                    self.pipe.write(order + "\n")
                    self.pipe.flush()
                    self.changed.wait_for(lambda: self.revision != revision)
                except OSError:
                    return 503, {"error": "Lost contact with the referee."}
                finally:
                    self.pending = False
                if self.error:
                    return 503, {"error": self.error}
                if undo:
                    if self.frame["reply"] != ["OK undone"]:
                        return 409, {"error": "That action cannot be undone."}
                    self.undoable -= undo
                elif (manual and self.frame["board"]["vis"] == before and len(self.frame["reply"]) == 1
                      and self.frame["reply"][0].startswith("OK")):
                    self.undoable += 1
                else:
                    self.undoable = 0
            elif since == str(self.revision):
                return 204, None
            game = dict(id=self.id, seat=self.seat, opponent=self.opponent, revision=self.revision,
                        source="local-agent", rated=False, result=self.result)
            if self.result:
                game["replayUrl"] = "/api/games/" + self.id + "/replay"
                return 200, dict(game=game)
            frame = self.frame
            mine = frame["board"]["player"] == self.seat
            elapsed = 0 if mine else round(1000 * (time.monotonic() - self.started))
            game.update(yourTurn=mine, clock=dict(turnMs=frame["time_ms"], bankMs=frame["bank_ms"],
                        leftMs=max(0, frame["time_ms"] - elapsed), capMs=self.bank["time_bank_cap_ms"],
                        keepPct=self.bank["time_keep_pct"]))
            replies = [dict(order=order, reply=frame["reply"])] if order and frame["reply"] else []
            return 200, dict(game=game, header=self.header, board=frame["board"], replies=replies, report=self.report)


class ViewerHandler(SimpleHTTPRequestHandler):
    """Serve only the local viewer assets, never game directories."""
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript", ".wasm": "application/wasm"}

    def __init__(self, *args):
        super().__init__(*args, directory=str(WEB))

    def log_message(self, *args):
        pass

    def respond(self, code, data=None, mime="application/json"):
        body = data if isinstance(data, bytes) else b"" if data is None else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return (self.headers.get("Host") == self.server.address
                and self.headers.get("Origin", self.server.origin) == self.server.origin)

    def send_head(self):
        path = Path(self.translate_path(self.path)).resolve()
        if not self.local() or not path.is_relative_to(WEB) or not path.is_file():
            self.send_error(404)
            return None
        return super().send_head()


class Handler(ViewerHandler):
    def do_GET(self):
        if not self.local():
            return self.respond(403)
        url = urlsplit(self.path)
        match = self.server.match
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", "/play.html?match=" + match.id)
            self.end_headers()
        elif url.path == "/api/matches/" + match.id:
            self.respond(*match.state(since=parse_qs(url.query).get("since", [None])[0]))
        elif url.path == "/api/games/" + match.id + "/replay" and match.replay:
            self.respond(200, match.replay, "text/plain; charset=utf-8")
        elif url.path.startswith("/api/"):
            self.respond(404, {"error": "No such local game."})
        else:
            super().do_GET()

    def do_POST(self):
        if not self.local() or self.headers.get_content_type() != "application/json":
            return self.respond(403)
        match = self.server.match
        base = "/api/matches/" + match.id
        if self.path not in (base + "/turns", base + "/undo", base + "/resign"):
            return self.respond(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2048:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict) or type(body.get("revision")) is not int:
                raise ValueError
            undo = 0
            if self.path == base + "/undo":
                undo = body.get("count")
                if type(undo) is not int or undo < 1:
                    raise ValueError
                order = f"UNDO {undo}"
            elif self.path == base + "/resign":
                order = "RESIGN"
            elif body.get("endTurn") is True and body.get("orders") == []:
                order = "END"
            elif body.get("endTurn") is False and isinstance(body.get("orders"), list):
                order, = body["orders"]
                if (not isinstance(order, str) or not order.isascii() or not 0 < len(order) <= 256
                        or not order.isprintable() or order.partition(" ")[0] not in {"M", "A", "C", "B", "L", "U"}):
                    raise ValueError
            else:
                raise ValueError
        except (ValueError, RecursionError):
            return self.respond(400, {"error": "Send one order or end the turn."})
        self.respond(*match.state(order=order, revision=body["revision"], manual=body.get("manual") is True, undo=undo))


def run(server, setup, game):
    match = server.match
    with (game.directory / "runner.log").open("w") as log, subprocess.Popen(
            game.command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            env=game.env, encoding="utf-8") as process:
        match.pipe = process.stdin
        try:
            for line in process.stdout:
                match.update(json.loads(line))
                if match.revision == 1:
                    print(f"Play {match.opponent} as P{match.seat} on Islets seed {game.record['seed']}. "
                          f"Open {server.origin}/play.html?match={match.id}", flush=True)
            process.wait()
        finally:
            if process.poll() is None:
                rated.halt(process)
            match.complete()
    record = play.finish(setup, game)
    if match.error:
        raise BenchmarkError(f"{match.error} See {game.directory}")
    if not match.frame:
        raise BenchmarkError(f"The agent failed to start. See {game.directory}")
    print(play.describe(record), flush=True)
    return record


def serve(args):
    if not 0 <= args.port <= 65535:
        raise BenchmarkError("--port must be from 0 to 65535")
    if not (1 <= args.increment <= MAX_SECONDS and 0 <= args.bank <= args.bank_cap <= MAX_SECONDS):
        raise BenchmarkError(f"give a positive increment and 0 <= bank <= bank-cap in seconds (maximum {MAX_SECONDS})")
    if args.seed is None:
        args.seed = secrets.randbelow(2**31)
    if not 0 <= args.seed < 2**64:
        raise BenchmarkError("give an unsigned 64-bit seed")
    if args.max_plan is not None and not (args.account and 1 <= args.max_plan <= 100):
        raise BenchmarkError("--max-plan needs an account and a percentage from 1 to 100")
    if not (WEB / "bitbath_wasm.js").is_file():
        raise BenchmarkError("build the local Play page first with python scripts/build_web.py")
    clock = dict(time_increment_ms=args.increment * 1000, time_bank_ms=args.bank * 1000,
                 time_bank_cap_ms=args.bank_cap * 1000, time_keep_pct=50)
    setup = play.ready(args, [], dict(agent.LIMITS, seconds=args.increment + args.bank_cap))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        raise BenchmarkError(f"Cannot open local port {args.port}: {exc}") from None
    with server, ExitStack() as cleanup:
        server.address = f"127.0.0.1:{server.server_port}"
        server.origin = "http://" + server.address
        with rated.hold(agent.player_id(args.agent)):
            game = None
            room = play.room_for(args, setup)
            try:
                if room and args.max_plan is not None:
                    usage = rated.plan_at(room)
                    print(f"Account {usage[1]} at {usage[0]:g}% used. Start limit {args.max_plan:g}%.", flush=True)
                    if full := rated.reached(usage, args.max_plan):
                        raise BenchmarkError(full)
                if room and room.spent:
                    raise BenchmarkError(room.spent)
                game = play.begin(setup, "human", args.seed, args.side, max_cost=args.max_cost, room=room,
                                  other="human", human_clock=clock)
                server.match = Match(game)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                cleanup.callback(server.shutdown)
                record = run(server, setup, game)
            finally:
                if game:
                    game.close()
                elif room:
                    room.close()
            reflection.reflect(args, setup, record, before=record.get("cost", {}).get("dollars", 0),
                               last=play.last_told(record.get("through")))
        print(f"Replay saved in {game.directory}. Serving the finished game for 10 more minutes.", flush=True)
        time.sleep(REPLAY_SECONDS)
