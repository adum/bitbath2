"""Read-only, loopback spectator for the current autoplay game."""

import json
import re
import socket
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import autoruns, manual, matchmaker, minute, play
from .sandbox import BenchmarkError

PORT = 8791
GAME = re.compile(r"\d{4}-\d\d-\d\dT\d{6}-auto-\d+-[a-z0-9_-]+")


def replay_data(raw, seats, written_at, expired=()):
    """Only completed lines and public game fields. Never send model logs or commands."""
    data = {"turn": None}
    next_player = None
    lines = []
    for line in raw[:raw.rfind(b"\n") + 1].splitlines():
        row = json.loads(line)
        kind = row["type"]
        if kind == "header":
            if row.get("started"):
                data["startedAt"] = row["started"] * 1000
            names = [p["name"] for p in seats] if seats else [p["name"] for p in row["players"]]
            record = {k: row[k] for k in ("type", "seed", "map", "setup")}
            record["players"] = [dict(name=name, command="", turn_ms=60000) for name in names]
        elif kind == "init":
            if not any(row.get("notes", [])):
                next_player = 1
            continue
        elif kind == "turn":
            next_player = 3 - row["player"]
            fields = ("type", "round", "player", "orders", "rejected", "used_ms", "timeout", "skipped")
            record = {k: row[k] for k in fields if k in row}
            if (row["player"], row["round"]) in expired:
                record["bot_timeout"] = True
        elif kind == "result":
            # The referee closes the replay here, before publication and reviews.
            next_player = None
            data["finishedAt"] = written_at
            record = {k: row[k] for k in ("type", "round", "winner", "reason")}
            record["stats"] = [{k: s[k] for k in ("turns", "think_ms", "invalid", "orders", "late", "timeouts") if k in s}
                               for s in row.get("stats", [])]
        else:
            continue
        lines.append(json.dumps(record, separators=(",", ":")))
    # The referee flushes init and each completed turn just before the next
    # bot starts. A partial write has already changed the file timestamp.
    if next_player and raw.endswith(b"\n"):
        data["turn"] = dict(player=next_player, startedAt=written_at)
    data["replay"] = "\n".join(lines)
    return data


def public_seats(info):
    """Keep only the matchup details needed by spectators."""
    seats = []
    # Runs started before we recorded types have IDs in the fixture name.
    keys = info["game"].partition("-auto-")[2].partition("-")[2].split("-vs-")
    for i, p in enumerate(info["seats"]):
        seat = dict(name=p["name"], elo=p["elo"])
        kind = p.get("type")
        if not kind and len(keys) == len(info["seats"]):
            kind = matchmaker.legacy_kind(keys[i])
        if kind:
            seat["type"] = kind
        seats.append(seat)
    return seats


def snapshot(root, since=None, *, slot=1):
    state = play.read_json(autoruns.status_path(root, slot)) or {}
    info = state.get("watch")
    if info:
        game = info["game"]
        seats = public_seats(info)
    elif slot == 1 and state and "slot" not in state:
        # A standalone viewer can also attach to a run started before watch support.
        game = max((p.name for p in root.glob("*-auto-*") if GAME.fullmatch(p.name)), default="")
        match = re.match(r"P1 (.+?) \((\d+)\) vs P2 (.+?) \((\d+)\) on (\d+) \|", state.get("match") or "")
        seats = []
        if match and f"-auto-{match[5]}-" in game:
            seats = [dict(name=match[i], elo=int(match[i+1])) for i in (1, 3)]
    else:
        game = ""
    data = dict(running=bool(state.get("running")), games=state.get("games", 0),
                reviewing=state.get("message", "").startswith("Reviewing "))
    if not GAME.fullmatch(game):
        return data
    path = root / game / "replay.bbr"
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        return data
    stat = path.stat()
    # A model writes its journal just after sending END. Refresh on a late
    # journal write too, but keep the thinking clock tied to the replay.
    journals = {p: root.parent / f"{game}-p{p}" / "turns.jsonl" for p in (1, 2)}
    journals = {p: log for p, log in journals.items()
                if log.is_file() and log.resolve().is_relative_to(root.parent.resolve())}
    journal_version = "-".join(str(log.stat().st_mtime_ns) for log in journals.values())
    version = f"{game}-{stat.st_size}-{journal_version}-{stat.st_mtime_ns}"
    data.update(game=game, version=version, seats=seats)
    written_at = stat.st_mtime_ns // 1_000_000
    if not data["running"]:
        # An interrupted game can stop without a result or another replay update.
        data["finishedAt"] = written_at
    if since != version:
        data.update(replay_data(path.read_bytes(), seats, written_at, minute.bot_timeouts(journals)))
    if not data["running"] or data["reviewing"]:
        data["turn"] = None
    return data


class Handler(manual.ViewerHandler):
    def end_headers(self):
        # Revalidate the viewer and watch scripts together on page reload.
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):
        if not self.local():
            return self.respond(403)
        url = urlsplit(self.path)
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", "/play.html?watch=autoplay")
            self.end_headers()
        elif url.path == "/api/autoplay":
            try:
                data = snapshot(self.server.root, parse_qs(url.query).get("since", [None])[0],
                                slot=self.server.slot)
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                return self.respond(503)
            self.server.last_poll = time.monotonic()
            self.respond(200, data)
            if not data["running"]:
                self.server.stopped.set()
            else:
                self.server.stopped.clear()
        elif url.path.startswith("/api/"):
            self.respond(404)
        else:
            super().do_GET()


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR can silently bind a second active listener.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def server(root, port, *, fallback=False, slot=1):
    if not (manual.WEB / "bitbath_wasm.js").is_file():
        raise BenchmarkError("Build the viewer with python scripts/build_web.py")
    try:
        http = Server(("127.0.0.1", port), Handler)
    except OSError as exc:
        if fallback and port:
            print(f"Spectator port {port} is busy. Choosing a free port.", flush=True)
            return server(root, 0, slot=slot)
        raise BenchmarkError(f"Cannot serve the viewer on port {port} ({exc}). Choose another --port") from exc
    http.root = root
    http.slot = slot
    http.last_poll = None
    http.stopped = threading.Event()
    http.address = f"127.0.0.1:{http.server_port}"
    http.origin = "http://" + http.address
    print(f"Watch autoplay at {http.origin}/", flush=True)
    return http


def serve(root, port, *, slot=1):
    with server(root, port, fallback=True, slot=slot) as http:
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


@contextmanager
def background(root, port, *, slot=1):
    if port is None:
        yield None
        return
    try:
        http = server(root, port, fallback=True, slot=slot)
    except BenchmarkError as exc:
        print(f"Continuing without a new viewer. {exc}", flush=True)
        yield None
        return
    with http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield http.origin + "/"
        finally:
            # If someone is watching, leave one poll for the final position.
            if http.last_poll is not None and time.monotonic() - http.last_poll < 4:
                http.stopped.wait(2.5)
            http.shutdown()
            thread.join()
