"""Play uploaded programs on the Islets 1 Minute clock, one verified replay at a time."""

import hashlib
import json
import subprocess
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

from . import guests, minute, play, tracks, uploads
from .entrant import Entrant
from .sandbox import ROOT, BenchmarkError, Docker, archive_of


class BuildError(BenchmarkError):
    """A problem preparing the uploaded program itself."""


class UploadedBot(Entrant):
    """Use the same networkless, per-game container as the pinned Code bots."""

    def __init__(self, upload, data):
        folder = uploads.unpack(upload, data)
        uploads.complete(folder)
        files = guests.folder_files(folder)
        if upload.get("run"):
            files["bot.toml"] = guests.manifest(upload["run"], upload.get("build"))
        guests.own_workspace(files)
        self.track, self.name, self.season = uploads.TRACK, upload["guest"], minute.BOARD
        self.archive = archive_of(files)
        self.bot = dict(kind="guest", source=upload["id"], sha256=hashlib.sha256(self.archive).hexdigest())
        self.docker = self.command = None

    def open(self):
        try:
            return super().open()
        except (BenchmarkError, ValueError) as error:
            raise BuildError(str(error)) from error


def match(binary, bot, label, other, side, seed, game_id, *, builds=None):
    with ExitStack() as stack:
        if other in minute.BUILDS:
            # `builds` is a results checkout to take the build from, where none is linked.
            build = minute.CodeBot(other, builds) if builds else minute.CodeBot(other)
            opponent = stack.enter_context(closing(build.open())).command
        else:
            opponent = play.opponent(tracks.load(uploads.TRACK), other)
        guest = stack.enter_context(closing(bot.open()))
        sides, names, commands = [bot.name, other], [label, other.capitalize()], [guest.command, opponent]
        if side == 2:
            for pair in (sides, names, commands):
                pair.reverse()
        path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "replay.bbr"
        result = subprocess.run([binary, "play", "--config", "configs/islets.toml", "--map", f"seed:{seed}",
                                 "--p1", commands[0], "--name1", sides[0], "--time1", "60",
                                 "--p2", commands[1], "--name2", sides[1], "--time2", "60",
                                 "--quiet", "--replay", path], cwd=ROOT, capture_output=True)
        if result.returncode:
            raise BenchmarkError(f"The runner could not finish {game_id} (exit {result.returncode})")
        return minute.verified_game(path, binary, game_id, seed, sides, names, upload_side=side)


def play_upload(site, upload, binary, seeds):
    guest = upload["guest"]
    path = f"/api/runner/uploads/{upload['id']}"
    label = f"{upload['name']} v{upload['version']}"
    fixtures = minute.schedule(minute.ORDER, set(), range(minute.FIRST_SEED, minute.FIRST_SEED + seeds))
    published = set(site.call(minute.RUNNER_GAMES)["names"])
    remaining = {}
    for other, side, seed in fixtures:
        name = f"upload-{upload['id']}-{other}-{side}-{seed}"
        if name not in published:
            remaining[name] = (other, side, seed)
    count = len(fixtures) - len(remaining)
    if not count:
        site.mark(upload, "building", "Preparing the bot for 1 Minute.")
    if remaining:
        data = site.call(path + "/archive", raw=True)
        try:
            bot = UploadedBot(upload, data)
        except (BenchmarkError, ValueError, RecursionError) as error:
            site.mark(upload, "failed", str(error))
            return
    for game_id, (other, side, seed) in remaining.items():
        progress = f"Game {count + 1} of {len(fixtures)} against {other.capitalize()}."
        uploads.say(f"{guest}: {progress}")
        site.mark(upload, "playing", progress)
        # Keep a verified result until the server acknowledges it, even if
        # the network drops after a long game.
        pending = uploads.WORK / "minute" / (game_id + ".json")
        if pending.exists():
            game = json.loads(pending.read_bytes())
        else:
            try:
                game = match(binary, bot, label, other, side, seed, game_id)
            except BuildError as error:
                if count or not uploads.docker_ready():
                    raise
                site.mark(upload, "failed", str(error))
                return
            # A Fast self-check can time out a valid long-clock submission.
            # Use the opening fixture to check the program under its actual clock.
            if not count and game["winner"] != side and game["reason"] in ("crash", "memory", "hang", "init"):
                site.mark(upload, "failed", f"The bot forfeited its first game ({game['reason']}) in round {game['round']}.")
                return
            staged = pending.with_suffix(".tmp")
            staged.write_text(json.dumps(game), encoding="utf-8")
            staged.replace(pending)
        site.call(path + "/game", {"league": "minute", "games": [game]})
        pending.unlink()
        count += 1
    site.mark(upload, "rated", f"Rated from {count} games in 1 Minute.")
    uploads.say(f"{guest}: finished {count} games")


def cycle(site, seeds):
    pending = site.uploads("waiting", "building", "playing", league="minute")
    if not pending:
        return
    Docker(tracks.image(uploads.TRACK)).preflight(uploads.TRACK)
    binary = play.runner()
    for upload in pending:
        play_upload(site, upload, binary, seeds)
