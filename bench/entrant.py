"""A bot of the season as the opponent of a model that plays by hand
(play.py): one of its LLM entries, or one of its guests.

A track's reference bots are the repository's own, and run on this machine.
These others are programs that a model wrote or that came from elsewhere, so
they run nowhere but in the track's image, in a container with no network,
as the arena runs them: built there from the files that the arena played, in
a directory the bot can read and not write to, with the arena's cap on its
memory. An `Entrant` is that container, made for one game and removed after
it. The runner stays outside. It starts the bot with `docker exec`, and
holds it to the rules' clock as it does any bot.

The season is the one whose standings the homepage shows, and the arena's
records of it say which bots it has and which files each one is. So these
games are played on the machine that holds the arena.
"""

import hashlib
import json
import shlex

from . import guests, tracks, uploads
from .run import ENTRIES
from .sandbox import BenchmarkError, Docker, archive_of

# Where the bot, what starts it, and its working directory are in the container.
HOME = "/workspace/hand"
BOT, START, WORK = f"{HOME}/bot", f"{HOME}/start", f"{HOME}/work"
# The bot's user and group there, numbered as the arena numbers its bots'.
USER = 2001
# What the runner caps a bot's memory at in the arena, in MB (runner/src/main.rs, --memory-mb).
MEMORY = 2048
# A game's share of the arena's CPUs, by its defaults (cli.py), and room for the bot and its build.
CPUS, ROOM = 2, "4g"
KINDS = {"entry": "LLM entries", "guest": "guests"}


def field(season):
    """The bots of a season that aren't reference bots, by name, as the
    arena's records of the season have them: its entries, then its guests."""
    directory, found = uploads.SEASONS / season, {}
    for path, kind in ((directory / "arena.json", "entry"), (directory / "guests" / "guests.json", "guest")):
        try:
            bots = json.loads(path.read_text(encoding="utf-8"))["bots"]
        except (OSError, ValueError, KeyError):
            continue
        found.update((name, bot) for name, bot in bots.items() if bot["kind"] == kind)
    return found


class Entrant:
    """One of the season's bots, and the container that it plays a game in.
    It is found when this is made, and there is a container from `open` to
    `close`."""

    run_args = ()
    run_env = ()

    def __init__(self, track, name):
        self.track, self.name, self.season = track["name"], name, uploads.current_season()
        bots = field(self.season)
        if name not in bots:
            listed = [f"The {self.track} track's reference bots are {', '.join(track['references'])}."]
            for kind, called in KINDS.items():
                names = [other for other, bot in bots.items() if bot["kind"] == kind]
                if names:
                    listed.append(f"{self.season}'s {called} are {', '.join(names)}.")
            if not bots:
                listed.append(f"This machine hasn't the arena's records of {self.season}, which say what other bots "
                              "it has.")
            raise BenchmarkError(f"there's no bot named '{name}' to play. " + " ".join(listed))
        self.bot = bots[name]
        path = (ENTRIES / self.bot["source"] if self.bot["kind"] == "entry" else guests.GUESTS / name) / "submission.tar"
        try:
            self.archive = path.read_bytes()
        except OSError:
            raise BenchmarkError(f"{name}'s files aren't on this machine: there's no {path}") from None
        if hashlib.sha256(self.archive).hexdigest() != self.bot["sha256"]:
            raise BenchmarkError(f"{path} isn't the file that {self.season} played as {name}")
        self.docker = None
        self.command = None     # what starts the bot, for the runner, while there is a container
        self.about = {}         # what a game's record keeps of it

    def open(self):
        """Makes the container and builds the bot in it."""
        from .arena import CAPABILITIES     # arena.py and host.py take from rated.py, which takes from play.py
        from .host import COMMAND, install, manifest
        self.docker = Docker(tracks.image(self.track), cpus=CPUS, memory=ROOM)
        try:
            image = self.docker.preflight(self.track)
            run, build = manifest(self.archive)
            container = self.docker.offline("bot", user="0:0", caps=CAPABILITIES, pids=4096)
            install(self.docker, container, {"archive": self.archive, "build": build, "group": USER, "directory": BOT})
            # The runner takes a command apart at its spaces, so the bot's own is in a file there.
            argv = [BOT, *shlex.split(run), *self.run_args]
            script = (f"ulimit -v {MEMORY * 1024}\nset -- " + " ".join(map(shlex.quote, argv))
                      + f"\n{COMMAND}\n")
            self.docker.put(container, archive_of({"bot.sh": script.encode()}), START)
            self.docker.run(container, "sh", "-c", 'mkdir "$1" && chown "$2:$2" "$1" && chmod 700 "$1"', "sh",
                            WORK, str(USER))
        except BaseException:
            self.close()
            raise
        env = "".join(f"--env {item} " for item in self.run_env)
        self.command = (f"docker exec -i --user {USER}:{USER} --workdir {WORK} --env PYTHONUNBUFFERED=1 {env}{container} "
                        f"sh {START}/bot.sh")
        self.about = {"season": self.season, **{key: self.bot[key] for key in ("kind", "source", "sha256")},
                      "image": image["id"]}
        return self

    def close(self):
        if self.docker is not None:
            self.docker.close()
