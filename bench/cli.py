"""The benchmark's command line. See the README's benchmark section."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import kit, tracks
from .harnesses import HARNESSES, KEYS_FILE, load_keys
from .sandbox import ROOT, TRAIN_IMAGE, BenchmarkError


def cmd_export(args):
    manifest = kit.export(args.directory, args.rev, args.track)
    if args.manifest:
        Path(args.manifest).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Starter kit of the {args.track} track: {args.directory}")
    print(f"  commit {manifest['commit']}")
    print(f"  sha256 {manifest['sha256']}")
    print(f"  {len(manifest['files'])} files")


def cmd_build(args):
    """Builds a track's benchmark image around its freshly exported kit, or,
    with --gpu, the training image, which holds PyTorch and no kit."""
    if not shutil.which("docker"):
        raise BenchmarkError("Docker is required: install and start Docker Desktop or Docker Engine")
    if args.gpu:
        if args.track or args.rev or args.image:
            raise BenchmarkError("--gpu builds the training image, which holds no kit and has one name: "
                                 "leave out --track, --rev, and --image")
        from . import gpu
        return gpu.build(args)
    if not args.track:
        raise BenchmarkError("build needs --track, for a track's image, or --gpu, for the training image")
    image = args.image or tracks.image(args.track)
    with tempfile.TemporaryDirectory(prefix="bb-image-") as temporary:
        context = Path(temporary)
        manifest = kit.export(context / "kit", args.rev or "HEAD", args.track)
        (context / "kit.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
        (context / "bench").mkdir()
        for name in ("proxy.py", "bwrap.py", "agy_policy.py"):
            # Written with Unix line endings: two of them are run by their first line.
            text = (ROOT / "bench" / name).read_text(encoding="utf-8")
            (context / "bench" / name).write_text(text, encoding="utf-8", newline="\n")
        command = ["docker", "build", "--file", str(ROOT / "containers" / "benchmark.Dockerfile"),
                   "--tag", image, "--label", f"bitbath.track={args.track}",
                   "--label", f"bitbath.kit.commit={manifest['commit']}",
                   "--label", f"bitbath.kit.sha256={manifest['sha256']}"]
        for pin in args.build_arg:
            command += ["--build-arg", pin]
        if subprocess.run([*command, str(context)]).returncode:
            raise BenchmarkError("docker build failed")
    print(f"Image {image}: the {args.track} track's kit, commit {manifest['commit'][:12]}, "
          f"sha256 {manifest['sha256'][:12]}")


def cmd_run(args):
    from .run import run
    run(args)


def cmd_resume(args):
    from .run import resume
    resume(args)


def cmd_login(args):
    if args.claude:
        from .claude import login
    else:
        from .signin import login
    login(args)


def cmd_list(args):
    from .run import listing
    listing(args)


def cmd_arena(args):
    from .arena import arena
    arena(args)


def cmd_league(args):
    from .league import league
    league(args)


def cmd_guest(args):
    from . import guests
    {"add": guests.add, "list": guests.listing}[args.action](args)


def cmd_uploads(args):
    from .uploads import run
    run(args)


def cmd_host(args):
    from .host import run
    run(args)


def cmd_play(args):
    from .play import play
    play(args)


def main():
    parser = argparse.ArgumentParser(description="The Bitbath bot-building benchmark.")
    commands = parser.add_subparsers(dest="command", required=True)
    names = tracks.names()

    def track(p):
        p.add_argument("--track", required=True, choices=names,
                       help="the game the bots are built for: its kit, its practice bots, and its tournament")

    def image(p, about="the benchmark image"):
        p.add_argument("--image", help=f"{about} (default: {tracks.image('<track>')})")

    def sign_in(p):
        p.add_argument("--auth-file",
                       help="a saved sign-in to use where the provider's key isn't set, or with --account: "
                            "a Codex auth.json (default: ~/.codex/auth.json), or Antigravity's from `login` "
                            "(default: ~/.bitbath/agy-signin.tar)")
        p.add_argument("--account", action="store_true",
                       help="for codex and agy: run on the account's saved sign-in, and so on its plan, even if "
                            "the provider's key is set")

    p = commands.add_parser("export", help="write a track's starter kit to a directory")
    track(p)
    p.add_argument("directory", help="where to write the kit; it must be empty or not exist yet")
    p.add_argument("--rev", default="HEAD", help="the commit to take the kit from (default: HEAD)")
    p.add_argument("--manifest", help="also write the kit's manifest, with every file's hash, to this file")
    p.set_defaults(run=cmd_export)

    p = commands.add_parser("build", help="build a track's benchmark image, with its starter kit inside, "
                                          "or the training image for runs with a GPU")
    p.add_argument("--track", choices=names, help="the track whose image to build, around its kit")
    p.add_argument("--gpu", action="store_true",
                   help=f"build the training image instead, {TRAIN_IMAGE}: PyTorch, for runs with --gpu. "
                        "It holds no kit, so one serves every track")
    p.add_argument("--rev", help="the commit to take the kit from (default: HEAD)")
    image(p, "the image's name")
    p.add_argument("--build-arg", action="append", default=[], metavar="NAME=VERSION",
                   help="pin a version in the Dockerfile, such as CLAUDE_VERSION=2.1.325, "
                        "or TORCH_VERSION=2.15.0 with --gpu; repeatable")
    p.set_defaults(run=cmd_build)

    p = commands.add_parser("run", help="have a model build a bot, and seal it as an entry")
    track(p)
    p.add_argument("--harness", required=True, choices=HARNESSES, help="the coding agent the model works through")
    p.add_argument("--model", required=True, help="the model's exact id; for opencode, provider/model; for agy, a slug such as gemini-4-carbon-high")
    p.add_argument("--effort", help="the model's reasoning effort, if the harness takes one")
    p.add_argument("--name", help="the bot's name in the tournament (default: the model id with the working time, "
                                  "as in gpt-6-astra-4h)")
    p.add_argument("--hours", type=float, default=4, help="working time for the model (default: 4)")
    p.add_argument("--at-a-time", type=float, metavar="HOURS",
                   help="pause the entry after this much of the working time; `resume` goes on with it "
                        "(default: use all of it now)")
    p.add_argument("--max-sessions", type=int, default=50,
                   help="most sessions the time may be split over, as a backstop (default: 50)")
    p.add_argument("--fix-minutes", type=float, default=15,
                   help="length of the one extra session a failed check gets, or 0 for none (default: 15)")
    p.add_argument("--cpus", type=float, default=16, help="CPUs for the container (default: 16)")
    p.add_argument("--memory", default="8g", help="memory for the container (default: 8g)")
    p.add_argument("--gpu", action="store_true",
                   help="give the model the host's NVIDIA GPU to train with, and PyTorch from the training image "
                        "(`build --gpu`). The check and the tournament have neither")
    image(p)
    sign_in(p)
    p.set_defaults(run=cmd_run)

    p = commands.add_parser("resume", help="go on with a paused entry")
    p.add_argument("entry", metavar="ID", help="the entry's id: its directory name under entries/")
    p.add_argument("--at-a-time", type=float, metavar="HOURS",
                   help="pause again after this much of the working time (default: use all that is left)")
    p.add_argument("--seal", action="store_true",
                   help="give up the time that is left: check the bot as it stands and seal it")
    p.add_argument("--image", help="the benchmark image (default: the image of the entry's track)")
    sign_in(p)
    p.set_defaults(run=cmd_resume)

    p = commands.add_parser("login", help="sign in to an account once, for what can run on one without an API key: "
                                          "Antigravity on a Google account, or with --claude, a Claude model")
    track(p)
    p.add_argument("--claude", action="store_true",
                   help="sign in to a Claude account, for `play --account` with a Claude model. The sign-in is saved "
                        "with the providers' keys, in ~/.bitbath/keys.env")
    p.add_argument("--check", action="store_true",
                   help="don't sign in: only check that the saved sign-in works in a run's container")
    p.add_argument("--interactive", action="store_true",
                   help="sign in on Antigravity's own screen, which has no time limit, "
                        "and not by pasting a code within its 60 seconds")
    p.add_argument("--model", help="the model the check asks its one question (default: the account's own choice, or "
                                   "Claude's smallest)")
    p.add_argument("--auth-file", help="where the sign-in is saved (default: ~/.bitbath/agy-signin.tar)")
    image(p)
    p.set_defaults(run=cmd_login)

    p = commands.add_parser("list", help="list the entries: sealed, paused, and how much time each has left")
    p.add_argument("--all", action="store_true", help="also list the entries that failed")
    p.set_defaults(run=cmd_list)

    p = commands.add_parser("arena", help="play a track's sealed entries and reference bots against each other")
    track(p)
    p.add_argument("--season",
                   help="the results directory under arena/; running again continues it (default: the track's name)")
    p.add_argument("--entry", action="append", default=[], metavar="ID",
                   help="play only this entry; repeatable (default: every sealed entry of the track)")
    p.add_argument("--name", action="append", default=[], metavar="ID=NAME",
                   help="play this entry under another name than its own, as when two entries have one name; "
                        "repeatable, and a season remembers it")
    p.add_argument("--keep-seasons", action="store_true",
                   help="leave the other seasons under arena/ as they are, as for a trial in a season of its own "
                        "(default: delete them once this one has finished)")
    p.add_argument("--no-references", action="store_true", help="leave the reference bots out")
    p.add_argument("--allow-other-kits", action="store_true",
                   help="also play entries that were built from another kit than the image's")
    p.add_argument("--new-kit", action="store_true",
                   help="go on with a season that was played with another kit than the image's, for a change to "
                        "the rules too small to start a season over: its games stay, the games played from now "
                        "on are the image's engine's, and its reference bots are the image's kit's (default: "
                        "such a season is refused)")
    p.add_argument("--guest", action="append", default=[], metavar="NAME",
                   help="also play this guest from guests/ against the whole field; repeatable. Its games and "
                        "the ratings with it go to the season's guests/ directory, and the season's own "
                        "games and ratings stay as they are")
    p.add_argument("--guest-seeds", type=int, metavar="N",
                   help="play the guests on only the first N seeds of each map size, where the season's own bots "
                        "play all of them; a run with a higher N plays the guests' missing games (default: all)")
    p.add_argument("--jobs", type=int, help="games to play at once (default: half the CPUs)")
    p.add_argument("--hours", type=float, default=12, help="longest one map size may take (default: 12)")
    p.add_argument("--cpus", type=float, default=16, help="CPUs for the container (default: 16)")
    p.add_argument("--memory", default="8g", help="memory for the container (default: 8g)")
    image(p)
    p.set_defaults(run=cmd_arena)

    p = commands.add_parser("league", help="play a sealed entry of a league's track in that league, and rate it")
    p.add_argument("entry", help="the entry's id, as `list` shows it")
    p.add_argument("--against", metavar="BOTS",
                   help="the opponents, by name with commas between (default: the league's seven reference bots and "
                        "its four Code builds)")
    p.add_argument("--seeds", type=int, default=1, metavar="N",
                   help="maps to meet each opponent on, once from each side (default: 1, as an upload plays)")
    p.add_argument("--jobs", type=int, default=1,
                   help="games to play at once (default: 1, as the uploads runner plays them). A game takes 2 CPUs "
                        "for each bot that thinks")
    p.add_argument("--results", metavar="DIR",
                   help="the results checkout that holds the Code builds (default: the linked one, .bitbath-results)")
    p.add_argument("--standings", action="store_true", help="play nothing, and show where the entry stands")
    p.add_argument("--publish", action="store_true",
                   help="play nothing, and list the entry on the site as a Coding Eval: send its standing and the games "
                        "the site hasn't, with the uploads runner's token. Its games must be whole maps against the "
                        "league's whole field")
    p.add_argument("--site", help="the site whose ratings the opponents have (default: the hosted site)")
    p.set_defaults(run=cmd_league)

    p = commands.add_parser("guest", help="keep bots from elsewhere, which play a season's field without being "
                                          "entries: add one, or list them")
    actions = p.add_subparsers(dest="action", required=True)
    a = actions.add_parser("add", help="copy a bot into guests/, from a commit of its repository or from a folder")
    a.add_argument("name", help="the name it plays under: up to 32 letters, digits, '-' and '_'. "
                                "Each version of a bot gets a name of its own")
    a.add_argument("source", metavar="directory",
                   help="the bot's directory, which holds its bot.toml. If it is in a git repository, "
                        "the files come from a commit and not from the disk")
    track(a)
    a.add_argument("--rev", help="the commit to take the bot from (default: HEAD)")
    a.add_argument("--as-is", action="store_true",
                   help="take the files as they are on disk, committed or not: for a bot that is in no "
                        "repository's history, or one that was built beforehand")
    # Not kept as `run`, which is where each command's own function is.
    a.add_argument("--run", dest="run_command", metavar="COMMAND",
                   help="the command that starts the bot, for one that has no bot.toml; it replaces one that is there")
    a.add_argument("--build", dest="build_command", metavar="COMMAND",
                   help="with --run: the command that builds the bot, if it needs building")
    a.add_argument("--by", metavar="WHO", help="who or what built it, for its record")
    a.add_argument("--how", metavar="TEXT", help="how it was built, for its record")
    a.add_argument("--no-check", action="store_true",
                   help="add it without building it and playing it against itself in the track's image first")
    image(a, "the image to check it in")
    a.set_defaults(run=cmd_guest)
    a = actions.add_parser("list", help="list the guests, with where each came from")
    a.set_defaults(run=cmd_guest)

    p = commands.add_parser("uploads", help="play uploaded bots against the selected Islets league and publish results")
    p.add_argument("--league", choices=("fast", "minute"), default="fast",
                   help="which queue to run (default: fast). Run one process per league to play both clocks")
    p.add_argument("--site", help="the site (default: the one used last, or the hosted site)")
    p.add_argument("--season", help="Fast season (default: the one web/islets-standings.js shows)")
    p.add_argument("--every", type=int, default=10, metavar="SECONDS", help="how often to look for uploads (default: 10)")
    p.add_argument("--new-token", action="store_true",
                   help="ask for the runner token again, and keep the new one in place of the old")
    p.add_argument("--once", action="store_true", help="look once, play what there is, and stop")
    p.add_argument("--jobs", type=int, default=8, help="Fast games to play at once (default: 8)")
    p.add_argument("--seeds", type=int, metavar="N",
                   help="seeds an upload plays the field on, both ways round (default: 5 in Fast, 1 in 1 Minute)")
    p.set_defaults(run=cmd_uploads)

    p = commands.add_parser("host", help="host Islets opponents for people on the site's Play page")
    p.add_argument("--league", choices=("fast", "minute"), default="fast",
                   help="Fast season and guests (default), or the rated 1 Minute Riptide build")
    p.add_argument("--stop", action="store_true", help="stop this league's local host after its current turns")
    p.add_argument("--site", help="the site (default: the one used last, or the hosted site)")
    p.add_argument("--season", help="the Islets season whose bots to host (default: the one web/islets-standings.js shows)")
    p.add_argument("--new-token", action="store_true",
                   help="ask for the runner token again, and keep the new one in place of the old")
    p.add_argument("--bot", action="append", default=[], metavar="NAME",
                   help="host only this bot in the selected league; repeatable (default: all of them)")
    p.add_argument("--jobs", type=int, default=4, help="bots' turns to play at once (default: 4)")
    p.add_argument("--cpus", default="6", help="CPUs for the bots' container (default: 6)")
    p.add_argument("--memory", default="12g", help="memory for the bots' container (default: 12g)")
    p.set_defaults(run=cmd_host)

    p = commands.add_parser("play", help="have a model play a game itself, giving its orders by hand, against one of "
                                         "the bots")
    from .play import add_arguments
    add_arguments(p)
    p.set_defaults(run=cmd_play)

    from . import combo
    combo.commands(commands.add_parser("combo", help="create, play and rate an offline Islets agent (COMBO.md)"))

    from . import autoplay
    autoplay.commands(commands.add_parser("autoplay", help="pick both seats and publish rated 1 Minute games until stopped"))

    args = parser.parse_args()
    try:
        if args.command in ("run", "resume"):
            taken, unknown = load_keys()
            if taken:
                print(f"From {KEYS_FILE}: {', '.join(taken)}")
            if unknown:
                print(f"{KEYS_FILE} names {', '.join(unknown)}, which no harness reads")
        args.run(args)
    except BenchmarkError as e:
        sys.exit(f"error: {e}")
    except KeyboardInterrupt:
        sys.exit("interrupted")
