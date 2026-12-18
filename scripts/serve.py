"""Serves the repository over HTTP for the replay viewer.

    python scripts/serve.py [port]

Then open http://localhost:8000/web/play.html, adding
?replay=/runs/<game>/replay.bbr to open a replay directly.

Unlike `python -m http.server`, this tells browsers to check every file for
changes before using a cached copy. Otherwise a browser can keep running an
old viewer or engine after `scripts/build_web.py` rebuilds it, and replay
games the engine now plays differently.
"""

import functools
import http.server
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bench import play_store


def replay_path(plays, name):
    """Prefer the cleaned replay. Live games are only in the working directory."""
    for folder in (plays, play_store.live(plays)):
        path = folder / name / "replay.bbr"
        if path.is_file() and path.resolve().is_relative_to(folder.resolve()):
            return path
    return None


class Handler(http.server.SimpleHTTPRequestHandler):
    def send_head(self):
        # A separate results checkout is never a web root. Only the replay
        # for a single game is readable, including for HEAD requests.
        path = unquote(urlsplit(self.path).path)
        if Path(self.translate_path(self.path)).name.lower() == ".bitbath-results":
            return self.send_error(404)
        if play_store.LINKED and path.startswith("/plays/"):
            match = re.fullmatch(r"/plays/([A-Za-z0-9][A-Za-z0-9._-]*)/replay\.bbr", path)
            replay = replay_path(play_store.PLAYS, match[1]) if match else None
            if replay is None:
                return self.send_error(404)
            try:
                source = replay.open("rb")
            except OSError:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(os.fstat(source.fileno()).st_size))
            self.end_headers()
            return source
        return super().send_head()

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", "/web/" + ("?" + url.query if url.query else ""))
            self.end_headers()
            return
        super().do_GET()

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    handler = functools.partial(Handler, directory=root)
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print("Serving the viewer at http://localhost:%d/web/play.html" % port, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
