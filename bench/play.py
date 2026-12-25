"""`python benchmark.py play`: a model plays a game itself, giving its
orders by hand, against one of a track's reference bots or another bot of
the season (SPEC §5, mode 1). It measures how well the model plays, where
the rest of the benchmark measures the bot it can build.

`player.py` is the model's side of a game. The runner starts it like any
bot. In 1 Minute it enforces a fixed clock for both players. The by-hand
player writes no code.
`combo play` uses the same runner and model providers with another set of
tools, including a separate container for its programs (agent.py). The
opponent runs here too if it is one of the repository's own bots. Any other
is in a container, as in the arena (entrant.py).

A game's record is a directory in plays/:

  play.json      what was played, how it ended, whether it counts, and what
                 it used and cost
  replay.bbr     the replay, for the viewer and for `bitbath replay`
  briefing.txt   what the model was told once: the rules and the map
  turns.jsonl    each turn: the report the model got, its orders with their
                 results, and the notes it left itself
  calls.jsonl    each reply of the model: its tool calls, their results, its tokens
  summary.json   the player's own totals, rewritten after every turn
  settings.json  what the player was started with
"""

import dataclasses
import datetime as dt
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

from . import agy, minute, play_store, tracks, uploads
from .entrant import KINDS, Entrant
from .harnesses import KEYS_FILE, PROVIDERS, keys_file
from .models import PRICES, ModelError, OpenAI, cost
from .player import FLOOR, LIMITS
from .run import bot_name, now, write_json
from .sandbox import ROOT, BenchmarkError
from .through import ACCOUNTS, PROGRAMS

PLAYS = play_store.PLAYS
# Where play builds its own copy of a reference bot that has to be built: the
# bot as its source stands, apart from the copy in target/release/ that other
# things run.
BUILT = ROOT / "target" / "hand"
# The briefing describes the strategic rules, so those are the tracks a
# model can play by hand.
TRACKS = ("islets",)
# How long the player keeps trying a model whose API is failing, in
# seconds, and how long it waits for one reply.
PATIENCE = 900
TIMEOUT = 300
# Fewer tokens a second than any model writes, for the longest that a reply
# which fills a turn could take.
SLOWEST = 15
# The families of Claude, and their newest models so far. Claude Code takes
# the family's name too, for whichever model is its newest by then.
CLAUDES = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5",
           "fable": "claude-fable-5-2"}
# How a game ends by the rules (SPEC §6.4). Any other ending is a forfeit.
ENDINGS = ("elimination", "cities", "army", "draw")
# How a turn ended, other than by the player ending it, as it's printed. The
# first four are a turn's budget running out.
ENDED = {"replies": "out of replies", "tokens": "out of tokens", "time": "out of time",
         "silent": "it called no tool", "unanswered": "no more replies came", "won": "the game was won",
         "over": "the game ended", "stopped": "the player stopped"}
SHORT = ("replies", "tokens", "time", "silent")
# Seconds between the times that a command says how the games it is playing
# stand. Of a turn that has gone on for LONG seconds it says how long that is.
BEAT = 60
LONG = 120
# The plan's limits that are for one family of models.
OF_A_FAMILY = {"seven_day_opus": "Opus", "seven_day_sonnet": "Sonnet", "seven_day_overage_included": "Fable",
               "gemini-5h": "Gemini", "gemini-weekly": "Gemini"}
# What a side had as a turn of its began, in the runner's text of a replay.
HOLDS = re.compile(r"^  P([12]) .* bread +\d+ +cities +(\d+) +units +(\d+) +army +(\d+) ", re.MULTILINE)


def changed_since(program, sources):
    """The sources that changed after a program was built from them."""
    built = program.stat().st_mtime
    return [s for s in sources if s.is_file() and s.stat().st_mtime > built]


def runner():
    """The built runner, checked to be built from the source as it stands:
    an older one can deal other maps, or not know how to take a seat off
    the clock."""
    path = ROOT / "target" / "release" / ("bitbath.exe" if os.name == "nt" else "bitbath")
    build = "cargo build --release -p bitbath-runner"
    if not path.is_file():
        raise BenchmarkError(f"the runner isn't built: run {build}")
    sources = [ROOT / "Cargo.toml", ROOT / "Cargo.lock"]
    for crate in ("engine", "runner"):
        sources += [ROOT / crate / "Cargo.toml", *sorted((ROOT / crate / "src").rglob("*.rs"))]
    changed = changed_since(path, sources)
    if changed:
        raise BenchmarkError(f"the built runner is older than {changed[0].relative_to(ROOT).as_posix()}: "
                             f"rebuild it with {build}")
    probe = subprocess.run([str(path), "play", "--p1", "x", "--p2", "x", "--time1", "0"],
                           capture_output=True, text=True)
    if "--time1" not in probe.stderr or "unknown option" in probe.stderr:
        raise BenchmarkError(f"the built runner is older than play by hand: rebuild it with {build}")
    return path


def quoted(path):
    """A path as one word of a bot command, which the runner splits on spaces."""
    text = Path(path).as_posix()
    return f'"{text}"' if " " in text else text


def opponent(track, name):
    """The command that runs one of the track's reference bots from the
    repository. A bot that has to be built is built first, if it hasn't been
    since its source last changed."""
    references = track["references"]
    if name not in references:
        raise BenchmarkError(f"'{name}' isn't a reference bot of the {track['name']} track: "
                             f"they are {', '.join(references)}")
    files, run, build = tracks.reference(references[name])
    program = run.split()
    if program[0] == "python":
        script = next(f for f in files if PurePosixPath(f).name == program[1])
        return " ".join([quoted(sys.executable), script, *program[2:]])
    binary = built(name, files, program[0], build)
    return " ".join([quoted(binary.relative_to(ROOT) if binary.is_relative_to(ROOT) else binary), *program[1:]])


def across(track, name):
    """Who plays the other side: the command that runs a reference bot, or
    an `Entrant` for another of the season's bots, whose container is opened
    for the game."""
    return opponent(track, name) if name in track["references"] else Entrant(track, name)


def built(name, files, program, build):
    """The program of a reference bot that has to be built, in a directory of
    its own under BUILT that holds its files side by side, as the arena
    builds it. It is built again when a file of its source is newer."""
    directory = BUILT / name
    sources = [ROOT / f for f in files]

    def found():
        return next((p for p in (directory / (program + ".exe"), directory / program) if p.is_file()), None)

    binary = found()
    if binary and not changed_since(binary, sources):
        return binary
    if not build:
        raise BenchmarkError(f"{name} runs `{program}`, and the track has no command that builds it")
    directory.mkdir(parents=True, exist_ok=True)
    for source in sources:
        shutil.copyfile(source, directory / source.name)
    try:
        done = subprocess.run(shlex.split(build), cwd=directory, capture_output=True, text=True)
    except OSError as e:
        raise BenchmarkError(f"{name} has to be built with `{build}`, which couldn't be started: {e}") from None
    binary = found()
    if done.returncode or not binary or changed_since(binary, sources):
        raise BenchmarkError(f"{name} couldn't be built with `{build}` in {directory}: "
                             + (done.stderr.strip()[-600:] or "it left no new program"))
    return binary


def player_command(settings):
    """The command that starts the model's side of a game."""
    return " ".join([quoted(sys.executable), quoted(ROOT / "bench" / "player.py"), quoted(settings)])


def prices_for(args):
    """Dollars per million tokens for the model, from --prices or the list
    in models.py, or None if neither has them."""
    if not args.prices:
        return PRICES.get(args.model)
    try:
        numbers = [float(x) for x in args.prices.split(",")]
    except ValueError:
        numbers = []
    if len(numbers) == 2:
        return {"input": numbers[0], "output": numbers[1]}
    if len(numbers) == 3:
        return {"input": numbers[0], "cached": numbers[1], "output": numbers[2]}
    if len(numbers) == 4:
        return {"input": numbers[0], "cached": numbers[1], "written": numbers[2], "output": numbers[3]}
    raise BenchmarkError("--prices takes dollars per million tokens: input,output or input,cached,output or "
                         "input,cached,written,output")


@dataclasses.dataclass
class Setup:
    """What the games of one command have in common."""
    track: dict
    model: str
    provider: str
    effort: str
    limits: dict
    prices: dict
    binary: Path
    opponents: dict     # each bot the command plays, with the command that runs it or its Entrant
    key: str
    agent: str = None
    quick_finish: bool = False
    turn_clock: bool = False
    opponent_seconds: int = None
    router: object = dataclasses.field(default=None, repr=False)


@dataclasses.dataclass
class Game:
    """One game, with its record begun and its runner's command ready, and
    with the containers that are its own: the room the account program
    is in, for a game on an account, and the opened `Entrant` it is against,
    where that isn't a reference bot."""
    directory: Path
    record: dict
    command: list
    env: dict
    room: object = None
    other: object = None
    code: object = None

    def close(self):
        """Removes its containers, once it is over."""
        for container in (self.code, self.room, self.other):
            if container is not None:
                container.close()


def provider_of(args):
    """How a command's model is reached: the name of its API's provider, or
    of the program that it is played through on an account."""
    if args.provider == "openrouter" or args.model.startswith("openrouter/"):
        from .opencode import validate
        if args.account or args.auth_file:
            raise BenchmarkError("OpenRouter uses OPENROUTER_API_KEY. Omit --account and --auth-file.")
        if getattr(args, "agent", None):
            raise BenchmarkError("Use benchmark.py play for OpenCode reasoning evals.")
        validate(args.model, args.effort)
        return "opencode"
    if args.model == "scripted":
        return "scripted"
    if args.model.startswith("gemini-") or args.model in ("carbon", "neon"):
        try:
            agy.validate(args.model, args.effort)
        except ModelError as e:
            raise BenchmarkError(str(e)) from None
        if not args.account:
            raise BenchmarkError(f"{args.model} plays through Antigravity (agy) on your Google account. Add --account.")
        if getattr(args, "agent", None):
            raise BenchmarkError("Antigravity supports playing by hand only. Use benchmark.py play.")
        return "agy"
    claude = args.model.startswith("claude-")
    if args.model in CLAUDES:
        raise BenchmarkError(f"'{args.model}' is whichever {args.model.title()} is the newest: give the model's own "
                             f"id, such as {CLAUDES[args.model]}, so that its name says which it was")
    if claude and not args.account:
        raise BenchmarkError(f"{args.model} plays by hand on your Claude account, through Claude Code: add --account. "
                             "There is no way here to reach it with an API key")
    if claude and args.auth_file:
        raise BenchmarkError("--auth-file names a sign-in for Codex, and a Claude model is played through Claude Code")
    return args.provider if not args.account else "claude-code" if claude else "codex"


def ready(args, opponents, limits=None):
    """Checks what a command asks for and what its games need: the track, a
    turn's limits, the prices, the built runner, each opponent, the
    provider's key, and that the model answers. `limits` stands in for the
    command line's."""
    if args.track not in TRACKS:
        raise BenchmarkError(f"a model can play by hand on these tracks so far: {', '.join(TRACKS)}")
    track = tracks.load(args.track)
    if args.account and args.model == "scripted":
        raise BenchmarkError("--account is for a model: the scripted player has none to reach")
    if args.account and (args.max_cost is not None or args.prices):
        raise BenchmarkError("a game on the account isn't paid for by the token, so it has no cost to cap: "
                             "--max-cost and --prices are for a game on an API key"
                             + (". What bounds a run of rated games on the account is --max-plan" if args.rated else ""))
    provider = provider_of(args)
    limits = dict(limits) if limits else {"replies": args.turn_replies, "tokens": args.turn_tokens,
                                          "seconds": args.turn_seconds, "notes": args.notes}
    if min(limits.values()) < 1 or (args.rounds is not None and args.rounds < 1):
        raise BenchmarkError("a turn's limits, and --rounds, are all at least 1")
    if limits["tokens"] < FLOOR:
        raise BenchmarkError(f"a turn needs at least {FLOOR} tokens: with fewer, the player would never be asked")
    prices = None if provider == "scripted" or provider in ACCOUNTS else prices_for(args)
    if args.max_cost is not None and not prices and provider != "opencode":
        raise BenchmarkError(f"--max-cost needs prices, and there are none on file for {args.model}: give "
                             "--prices too")
    binary = runner()
    timed = getattr(args, "league", None) == minute.LEAGUE
    others = {name: minute.CodeBot(name) if timed and name in minute.BUILDS else across(track, name)
              for name in opponents}
    effort = None if provider == "scripted" else args.effort
    key = router = None
    if provider == "opencode":
        from .opencode import Router
        router = Router(args.model, effort, prices)
        prices = router.prices
        print(f"OpenCode via OpenRouter. Estimated rates per million tokens are ${prices['input']:g} input "
              f"and ${prices['output']:g} output."
              + (f" Run budget ${args.max_cost:g}, including other spending on this key during the run."
                 if args.max_cost else ""), flush=True)
    if provider == "openai":
        key = provider_key("OPENAI_API_KEY")
        if not key:
            raise BenchmarkError(f"play needs OPENAI_API_KEY: set it, or put a line OPENAI_API_KEY=... in {KEYS_FILE}")
        if not args.no_check:
            try:
                used = OpenAI(args.model, key, effort=effort, timeout=TIMEOUT, patience=60).check()
            except ModelError as e:
                raise BenchmarkError(f"{args.model} can't be played: {e}") from None
            print(f"{args.model} answers: the check used {used.input:,} tokens in and {used.output:,} out.")
    return Setup(track, args.model, provider, effort, limits, prices, binary, others, key, getattr(args, "agent", None),
                 getattr(args, "quick_finish", False), getattr(args, "turn_clock", False),
                 getattr(args, "opponent_seconds", None), router)


def begin(setup, against, seed, side, rounds=None, max_cost=None, name=None, play_id=None, rated=None, room=None,
          other=None, human_clock=None):
    """Begins a game's record in a new directory of PLAYS, and returns the
    game ready for the runner. `name` is what the model's side is called in
    the replay, and `rated` what makes the game one of a player's rated ones.
    `room` is the container that a game on an account has its program in, and
    `other` the opened `Entrant` that the game is against, if it isn't among
    the command's opponents. For a local human opponent, human_clock gives
    the rules for the agent's bank. The person plays without a deadline."""
    track, limits, other = setup.track, setup.limits, other or setup.opponents[against]
    if rated:
        if rated.get("season") in (minute.GROUP, minute.HAND_GROUP):
            if (rated["season"] != (minute.GROUP if setup.agent else minute.HAND_GROUP)
                    or rated.get("league") != minute.LEAGUE or track["name"] != "islets"
                    or not setup.turn_clock or human_clock or rounds
                    or limits != (minute.LIMITS if setup.agent else minute.HAND_LIMITS)
                    or setup.opponent_seconds != limits["seconds"]):
                raise BenchmarkError("1 Minute requires a full Islets game with both clocks set to 60 seconds")
        elif setup.turn_clock or setup.opponent_seconds is not None or human_clock:
            raise BenchmarkError("custom clocks are for trials only")
    opponent_command, entrant = (other, None) if isinstance(other, str) else (other.command, other.about)
    if setup.agent:
        from . import agent
        name = agent.player_id(setup.agent)
    play_id = play_id or (dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-")
                          + f"{name or bot_name(setup.model)}-vs-{against}")
    working = play_store.live(PLAYS)
    directory, again = working / play_id, 1
    while directory.exists() or (PLAYS / directory.name).exists():
        again += 1
        directory = working / f"{play_id}-{again}"
    play_id = directory.name
    directory.mkdir(parents=True)
    # Codex asks again by itself for a reply that stops part-way, once it has heard nothing of it for
    # 5 minutes, but it goes on waiting for one that never begins. Neither can be told from a long
    # reply. So a reply has as long there as a whole turn may take, which lets Codex see to the first.
    # Claude Code sees to both, within about 6 minutes, and says when a reply is on its way: it has as
    # long again from there.
    timeout = max(TIMEOUT, limits["seconds"]) if room else TIMEOUT
    settings = {"id": play_id, "model": setup.model, "provider": setup.provider, "effort": setup.effort,
                "limits": limits, "directory": directory.as_posix(), "timeout": timeout, "patience": PATIENCE,
                "prices": setup.prices, "max_cost": max_cost}
    if room:
        settings["container"] = room.container
    record = {"id": play_id, "track": track["name"], "config": track["check_config"], "seed": seed,
              "side": side, "round_limit": rounds, "model": setup.model, "provider": setup.provider,
              "effort": setup.effort, "limits": limits, "opponent": against, "opponent_command": opponent_command,
              "commit": commit(), "started": now()}
    if rated:
        record["rated"] = rated
    if setup.turn_clock or human_clock:
        settings["turn_clock"] = record["turn_clock"] = True
    if human_clock:
        settings["bank"] = record["bank"] = human_clock
    if setup.opponent_seconds is not None:
        record["opponent_turn_seconds"] = setup.opponent_seconds
    if entrant:
        record["entrant"] = entrant
    if room:
        record[setup.provider] = {key: room.about[key] for key in ("version", "image", "offered")}
    code = None
    try:
        if setup.agent:
            from .sandbox import Docker
            settings.update(agent=setup.agent, opponent=against)
            if setup.quick_finish and setup.provider != "scripted":
                settings["quick_finish"] = record["quick_finish"] = True
            season = rated["season"].removesuffix("-agent") if rated else uploads.current_season()
            record.update(agent=setup.agent, workspace_before=agent.prepare(PLAYS, directory, setup.agent, season))
            if setup.provider != "scripted":
                code = Docker(tracks.image(track["name"]), cpus=2, memory="2g")
                record["code_image"] = code.preflight(track["name"])["id"]
                settings["code_container"] = code.offline("analysis", pids=128)
        write_json(directory / "settings.json", settings)
        write_json(directory / "play.json", record)
    except BaseException:
        if code is not None:
            code.close()
        raise

    mine = player_command(directory / "settings.json")
    players = [(mine, name or bot_name(setup.model)[:24] + "-by-hand"), (opponent_command, against)]
    if side == 2:
        players.reverse()
    # The seat's time is a backstop, longer than a turn can take: the
    # player's own limit on a turn, then one more reply, which waits out a
    # failing API for PATIENCE between a first try and a last. On an account
    # it is the turn's first reply that is waited out so, and the player's
    # limit begins with the last try, which comes to the same. A reply that
    # Claude Code says is on its way has as long as the turn's tokens take.
    seat_seconds = limits["seconds"] + 2 * timeout + PATIENCE + 180
    if setup.provider == "claude-code":
        seat_seconds += limits["tokens"] // SLOWEST
    if setup.turn_clock:
        seat_seconds = limits["seconds"]
    command = [str(setup.binary), "play"]
    if human_clock:
        command += ["--human", str(3-side), f"--p{side}", mine]
        for key, value in human_clock.items():
            command += ["--set", f"{key}={value}"]
    else:
        command += ["--p1", players[0][0], "--p2", players[1][0], f"--time{side}", str(seat_seconds)]
    command += ["--name1", players[0][1], "--name2", players[1][1],
                "--map", f"seed:{seed}", "--config", track["check_config"],
                "--replay", str(directory / "replay.bbr")]
    if setup.opponent_seconds is not None:
        command += [f"--time{3-side}", str(setup.opponent_seconds)]
    if rounds:
        command += ["--set", f"round_limit={rounds}"]
    return Game(directory, record, command, environment("OPENAI_API_KEY", setup.key), room, other if entrant else None, code)


def finish(setup, game, void_as=None):
    """Completes a game's record from its replay and the player's summary,
    and returns it. A game with no result never ended. `void_as` is why the
    game doesn't count, whatever it came to: that it was stopped, say."""
    record, directory = game.record, game.directory
    side = record["side"]
    header, result = replay_ends(directory / "replay.bbr")
    summary = read_json(directory / "summary.json") or {}
    record["finished"] = now()
    if result is None:
        record["void"] = void_as or "the game didn't finish"
        if summary.get("totals"):
            record["totals"] = summary["totals"]
    else:
        winner = result["winner"]
        record.update(
            versions={part: header.get(part) for part in ("bitbath", "protocol", "generator")},
            result={"winner": winner, "won": winner == side, "drawn": winner == 0, "reason": result["reason"],
                    "round": result["round"], "cities": result["cities"], "units": result["units"],
                    "army": result["army"]},
            void=void_as or void(summary, result, side, record["opponent"]),
            totals=summary.get("totals"),
            runner=result["stats"][side - 1])
    if (record.get("rated") or {}).get("league") == minute.LEAGUE and not record.get("void"):
        if not minute.clocks(header):
            record["void"] = "the referee did not give both players 60 seconds"
    if summary.get("through"):
        record["through"] = summary["through"]
    usage = (summary.get("totals") or {}).get("usage")
    if setup.prices and usage:
        record["cost"] = {"dollars": round(cost(usage, setup.prices), 4), "prices": setup.prices}
    if setup.agent and not record["void"]:
        from . import agent
        record["workspace_after"] = agent.save(PLAYS, directory, setup.agent)
    write_json(directory / "play.json", record)
    return record


def play(args):
    if args.list:
        return listing()
    if args.provider == "openrouter" and args.model and not args.model.startswith("openrouter/"):
        args.model = "openrouter/" + args.model
    if args.max_cost is not None and (not math.isfinite(args.max_cost) or args.max_cost <= 0):
        raise BenchmarkError("--max-cost must be a finite positive amount")
    if not getattr(args, "agent", None):
        if (args.matchmake or args.publish_each) and not (args.rated and args.league == minute.LEAGUE):
            raise BenchmarkError("--matchmake and --publish-each need --rated --league minute")
        if args.matchmake and (args.max_games is None or args.maps != 1):
            raise BenchmarkError("--matchmake needs --max-games N and chooses its own maps")
        if args.publish_each and args.model == "scripted":
            raise BenchmarkError("scripted games cannot be published")
        if args.new_token and not args.publish_each:
            raise BenchmarkError("--new-token needs --publish-each")
    if args.effort is None and not getattr(args, "agent", None):
        high = args.league == minute.LEAGUE and (args.model in ("gpt-6-luna", "gemini-4-carbon")
                                                 or (args.model or "").startswith("openrouter/"))
        args.effort = "high" if high else "medium"
    if args.league == minute.LEAGUE and not getattr(args, "agent", None):
        args.turn_clock = True
        args.turn_seconds = args.opponent_seconds = minute.HAND_LIMITS["seconds"]
    if args.max_plan is not None:
        if not (args.rated and args.account):
            raise BenchmarkError("--max-plan is for --rated with --account: how much of the plan may be used, in "
                                 "percent, before a run of rated games begins no more")
        if not 1 <= args.max_plan <= 100:
            raise BenchmarkError("--max-plan: give a percent from 1 to 100")
    elif args.at_max_plan:
        if args.at_max_plan == "stop":
            raise BenchmarkError("--stop-at-max-plan (or --at-max-plan stop) requires --max-plan PERCENT")
        raise BenchmarkError("--at-max-plan says what becomes of the games in progress at --max-plan: give that too")
    if args.max_games is not None and not args.rated:
        raise BenchmarkError("--max-games is for --rated: the most games that one run plays")
    if args.rated or args.standings or args.publish:
        from . import rated
        return rated.command(args)
    if not args.model or not args.against:
        raise BenchmarkError("play needs --model and --against, or --list for the games played so far")
    setup = ready(args, [args.against])
    other, room = setup.opponents[args.against], None
    try:
        if isinstance(other, Entrant):
            kind = KINDS.get(other.bot["kind"], "Code players")
            print(f"Building {args.against}, one of {other.season}'s {kind}, in a container with no "
                  "network, as in the arena.", flush=True)
            other.open()
        if setup.provider in PROGRAMS:
            print(setting_up(setup), flush=True)
            room = room_for(args, setup)
            if room.spent:
                raise BenchmarkError(f"the plan has nothing left for a game: {room.spent}")
            print(through(room, args.model, setup.agent))
        record = one(args, setup, room)
    finally:
        if room is not None:
            room.close()
        if isinstance(other, Entrant):
            other.close()
    if setup.agent:
        from .reflection import reflect
        reflect(args, setup, record, before=record.get("cost", {}).get("dollars", 0))


def setting_up(setup):
    """What is said before the first room of a command is opened."""
    if setup.provider == "opencode":
        return "Checking OpenCode in an isolated container before using the OpenRouter key."
    return f"Setting up {PROGRAMS[setup.provider]} in a container of its own, with the account's sign-in."


def room_for(args, setup):
    """The room for a game on an account, opened and checked: the game's
    own, to close when the game is over. None for a game that has no use
    for one."""
    if setup.provider == "codex":
        from .codex import Room
        return Room(args.track, args.model, setup.effort, args.auth_file).open()
    if setup.provider == "claude-code":
        from .claude import Room
        return Room(args.track, args.model, setup.effort).open()
    if setup.provider == "agy":
        return agy.Room(args.track, args.model, setup.effort, args.auth_file).open()
    if setup.provider == "opencode":
        from .opencode import Room
        return Room(args.track, args.model, setup.effort, setup.router).open()
    return None


def through(room, model, agent=False):
    """What a room found of the program in it, in a line."""
    if room.name == "OpenCode":
        return f"OpenCode {room.about['version']} plays {model} via OpenRouter with game actions only."
    detail = ("Agent programs run in a separate offline container." if agent else
              "Tried on a stand-in for the model, it offers the game's tools and none to run code with.")
    return (f"{room.name} {room.about['version']} plays {model} on the sign-in in {room.about['sign_in']}, not on an "
            f"API key. {detail}")


def one(args, setup, room=None):
    """Plays the one game a command asks for."""
    game = begin(setup, args.against, args.seed, args.side, args.rounds, args.max_cost, room=room)
    try:
        return follow_game(args, setup, game)
    finally:
        if game.code is not None:
            game.code.close()


def follow_game(args, setup, game):
    directory, limits = game.directory, setup.limits
    mode = f"as agent {setup.agent}" if setup.agent else "by hand"
    print(f"Play {game.record['id']}: {args.model} {mode} against {args.against}, the {args.track} track's seed "
          f"{args.seed}, moving {'first' if args.side == 1 else 'second'}"
          + (f", in a game cut to {args.rounds} rounds." if args.rounds else "."))
    print(f"  A turn: {limits['replies']} replies, {limits['tokens']:,} tokens, {limits['seconds']} seconds."
          + (f" Effort: {setup.effort}." if setup.effort else ""))
    if setup.turn_clock or setup.opponent_seconds:
        mine = f"{limits['seconds']} seconds" if setup.turn_clock else "normal agent budget"
        theirs = f"{setup.opponent_seconds} seconds" if setup.opponent_seconds else "tournament clock"
        print(f"  Trial clocks per turn: {setup.agent or setup.model} {mine}, {args.against} {theirs}.")
    print("  Once a minute it says how the game stands, with the model's numbers before the bot's.")

    def status():
        summary = read_json(directory / "summary.json") or {}
        usage = (summary.get("totals") or {}).get("usage")
        dollars = cost(usage, setup.prices) if usage and setup.prices else 0.0
        plan = plan_used([last_told(summary.get("through"))])
        return news([progress(setup, game)], used_so_far(setup, dollars, plan))

    try:
        follow(game.command, directory, args.verbose, game.env, status)
    except KeyboardInterrupt:
        finish(setup, game, "the game was interrupted")
        raise
    record = finish(setup, game)
    if not record.get("result"):
        raise BenchmarkError(f"the game didn't finish: see {directory}")
    print(describe(record))
    where = directory.relative_to(ROOT).as_posix() if directory.is_relative_to(ROOT) else directory
    print(f"  Its record is in {where}. To watch the game, open web/play.html and drop replay.bbr on the page.")
    return record


def void(summary, result, side, against):
    """Why a finished game is no measure of the model's play, or None if it
    is one: it has to be played to an end the rules give, by a player that
    kept up with it."""
    stats = result["stats"][side - 1]
    late = stats.get("timeouts", 0) + stats.get("missed_turns", 0)
    if not summary:
        return "the player left no record of the game, so it never started"
    if summary.get("stopped"):
        return "the player gave the game up: " + summary["stopped"]
    if result["reason"] not in ENDINGS:
        return f"{against if result['winner'] == side else 'the player'} forfeited by {result['reason']}"
    if late:
        return f"the player's seat ran out of time on {late} of its turns"
    return None


def provider_key(name):
    """A provider's key, from the environment or else the keys file. The
    file's other keys stay out of this process."""
    return os.environ.get(name) or next((value for key, value in keys_file(KEYS_FILE) if key == name and value), None)


def environment(name, key):
    """The game's environment: this one without any provider's key, plus the
    one key the player needs. The runner hands its environment to both
    bots, so an opponent that is one of the repository's own has that key
    too. One in a container isn't given it: `docker exec` passes on only
    what it is told to."""
    secret = {key_name for _, names in PROVIDERS.values() for key_name in names}
    secret.add("BITBATH_RUNNER_TOKEN")
    env = {k: v for k, v in os.environ.items() if k not in secret}
    if key:
        env[name] = key
    return env


def commit():
    """Record the revision when available. A built game can run without Git."""
    try:
        done = subprocess.run([play_store.git_executable(), "rev-parse", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def replay_ends(replay):
    """A replay's header and its result. The result is None if the game
    never got that far."""
    try:
        lines = Path(replay).read_text(encoding="utf-8").splitlines()
        header, result = json.loads(lines[0]), json.loads(lines[-1])
    except (OSError, ValueError, IndexError):
        return {}, None
    return header, result if result.get("type") == "result" else None


class Tail:
    """The whole lines added to a file since the last look."""

    def __init__(self, path):
        self.path, self.offset = path, 0

    def lines(self):
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return []
        end = data.rfind(b"\n") + 1    # a line still being written waits
        self.offset += end
        return data[:end].decode("utf-8", "replace").splitlines()


def standing(binary, replay, side):
    """What each side of a game that is going has, by its replay so far, and
    the rules' last round: the model's `side` as the turn it is in began, and
    the other as its latest turn did. Neither is there where it can't be told.
    Also return the referee's average seconds per completed model turn.

    These are the true numbers of both sides, for whoever runs the command.
    The model is told what its side can see, and these mustn't reach it."""
    average = None
    try:
        data = Path(replay).read_bytes()
        lines = data[:data.rfind(b"\n") + 1].splitlines()     # a line still being written waits
        # Count only real turns, before adding a synthetic turn for the board display.
        times = [turn["used_ms"] for turn in map(json.loads, lines[1:])
                 if turn["type"] == "turn" and turn["player"] == side and "used_ms" in turn]
        if times:
            average = sum(times) / len(times) / 1000
        last = json.loads(lines[-1])
        limit = next((int(line.split()[2]) for line in json.loads(lines[0])["setup"]
                      if line.startswith("RULE round_limit ")), None)
        # The runner's text of a replay has what a side holds as each of its turns begins, and it wants a result.
        # So the copy it reads goes on to the turn the model is in, with no orders, and ends there by a forfeit. A
        # turn that would end the game by the rules, as the last round's can, doesn't go with that, and is left out.
        end = [] if last["type"] == "result" else [{"type": "result", "winner": 3 - side, "reason": "crash"}]
        ways = [end]
        if last["type"] == "turn" and last["player"] != side:
            turn = {"type": "turn", "player": side, "round": last["round"] + (side == 1), "orders": []}
            ways.insert(0, [turn, *end])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp, "so-far.bbr")
            for more in ways:
                copy.write_bytes(b"\n".join([*lines, *(json.dumps(record).encode() for record in more)]) + b"\n")
                shown = subprocess.run([str(binary), "replay", str(copy), "--text"], stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
                if shown.returncode == 0:
                    break
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        return {}, None, average
    return {int(player): {"army": int(army), "cities": int(cities), "units": int(units)}
            for player, cities, units, army in HOLDS.findall(shown.stdout)}, limit, average


def think_time(average):
    return f", avg think time {average:.1f} s/turn" if average is not None else ""


def progress(setup, game):
    """How a game that is going stands, in a line: the round it is in, what
    the model has against what the bot has, and the tokens of the turns the
    model has finished. With it, how many seconds the game would still take
    at the pace of those turns, if it went on to the rules' last round."""
    directory, side = game.directory, game.record["side"]
    summary = read_json(directory / "summary.json") or {}
    totals, done = summary.get("totals") or {}, summary.get("round", 0)
    sides, last, average = standing(setup.binary, directory / "replay.bbr", side)
    line = f"round {min(done + 1, last)} of {last}" if last else f"round {done + 1}"
    try:
        since = time.time() - (directory / ("summary.json" if summary else "play.json")).stat().st_mtime
    except OSError:
        since = 0
    if since >= LONG:
        line += f", {uploads.minutes(since)} into the turn"
    mine, theirs = sides.get(side), sides.get(3 - side)
    if mine and theirs:
        line += ": " + ", ".join(f"{what} {mine[what]} vs {theirs[what]}" for what in mine)
    usage = totals.get("usage") or {}
    if usage.get("output"):
        line += f"; {short(usage['input'])} tokens in, {short(usage['output'])} out"
    pace = totals["seconds"] / totals["turns"] if totals.get("turns") else None
    if game.record.get("turn_clock"):
        # The player's summary can arrive before the referee flushes the replay.
        line += think_time(average if average is not None else pace)
    return line, (last - done) * pace if last and pace else 0


def short(number):
    """A number of tokens in a few characters: 950, 25k, 4.1M."""
    return str(number) if number < 1000 else f"{number / 1e3:.0f}k" if number < 999_500 else f"{number / 1e6:.1f}M"


def used_so_far(setup, dollars, plan):
    """What has been used, as the status has it: dollars on a key, and on an
    account how much of its plan, by `plan_used`."""
    if setup.prices:
        return f"${dollars:.2f} so far"
    return f"the plan's {plan[1]} at {plan[0]:g}% used" if plan else ""


def news(games, used):
    """The status that is printed once a minute: how each of some games
    stands, by `progress`, then how long they may go on and what is used."""
    left = max(seconds for _, seconds in games)
    rest = [f"up to {uploads.minutes(left)} more at this pace" if left else "", used]
    lines = [line for line, _ in games] + ["; ".join(part for part in rest if part)]
    return f"  [{dt.datetime.now():%H:%M}] " + "\n          ".join(line for line in lines if line)


def follow(command, directory, verbose, env, status):
    """Runs the game, printing the runner's lines and each of the model's
    turns, as the player records it, in the order they happened, and what
    `status` says every BEAT seconds."""
    process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace")
    said = []

    def listen():
        for line in process.stdout:
            said.append((time.time(), line.rstrip()))

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    turns, heard, told = Tail(directory / "turns.jsonl"), 0, time.monotonic()
    try:
        while True:
            over = process.poll() is not None
            if over:
                listener.join(timeout=5)
            events = []
            for line in turns.lines():
                turn = json.loads(line)
                events.append((turn.get("at", 0), turn_lines(turn, verbose)))
            count = len(said)
            events += [(at, ["  " + line]) for at, line in said[heard:count] if not line.startswith("Replay:")]
            heard = count
            for _, lines in sorted(events, key=lambda event: event[0]):
                print("\n".join(lines), flush=True)
            if over:
                break
            if time.monotonic() - told >= BEAT:
                told = time.monotonic()
                print(status(), flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        process.terminate()
        raise
    finally:
        listener.join(timeout=5)
        process.stdout.close()


def some(number, one, many=None):
    """A count with its noun: 1 reply, 2 replies."""
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def turn_lines(turn, verbose):
    """One of the model's turns, as the lines printed while a game is played."""
    ended = "" if turn["ended"] == "player" else f"  ({ENDED.get(turn['ended'], turn['ended'])})"
    lines = [f"  round {turn['round']:>3}: {some(turn['replies'], 'reply', 'replies')}, "
             f"{some(len(turn['orders']), 'order')}, {turn['refused']} refused, "
             f"{turn['usage']['output']:,} tokens out, {turn['seconds']:.0f} s{ended}"]
    if verbose:
        lines += [f"      {text} -> {result}" for text, result in turn["orders"]]
        if turn.get("notes"):
            lines.append(f"      notes: {turn['notes']}")
    return lines


def describe(record):
    """A finished game in a few lines."""
    result, totals = record["result"], record.get("totals") or {}
    program = PROGRAMS.get(record.get("provider"))
    how = "drew with" if result["drawn"] else "beat" if result["won"] else "lost to"
    lines = [f"{record['model']} {how} {record['opponent']} by {result['reason']} in round {result['round']}."]
    if record.get("void"):
        lines.append(f"  The game is no measure of its play: {record['void']}.")
    if totals:
        ended = totals.get("ended") or {}
        short = sum(n for why, n in ended.items() if why in SHORT)
        lines.append(f"  {some(totals['turns'], 'turn')}, {some(totals['replies'], 'reply', 'replies')}, "
                     f"{some(totals['orders'], 'order')} with {totals['refused']:,} refused; "
                     f"{some(short, 'turn')} ran out of budget.")
        if ended.get("unanswered"):
            lines.append(f"  {some(ended['unanswered'], 'turn')} ended early, with the orders given so far, because "
                         f"{program} failed or went quiet.")
        usage = totals.get("usage") or {}
        if usage.get("input") or usage.get("output"):
            price = f"; about ${record['cost']['dollars']:.2f}" if record.get("cost") else ""
            lines.append(f"  Tokens: {usage['input']:,} in, {usage['cached']:,} of them from the cache, and "
                         f"{usage['output']:,} out, {usage['reasoning']:,} of them reasoning{price}.")
        lines.append(f"  Its turns took {totals['seconds'] / 60:.1f} minutes in all.")
        runner = record.get("runner") or {}
        if record.get("turn_clock") and runner.get("turns"):
            mean = runner["think_ms"] / runner["turns"] / 1000
            lines.append(f"  Referee time per turn averaged {mean:.1f} s and peaked at "
                         f"{runner['max_think_ms'] / 1000:.1f} s. The clock ended {some(ended.get('time', 0), 'turn')}.")
    if program:
        through = record.get("through") or {}
        access = "on the account's sign-in" if record["provider"] in ACCOUNTS else "on an API key"
        lines.append(f"  Played through {program} {record[record['provider']]['version']} {access}"
                     + plan_use(through.get("limits")) + ".")
        own = through.get("own_tools") or {}
        if own:
            lines.append(f"  The model also called tools of {program}'s own, which reach nothing: "
                         + ", ".join(f"{name} {some(count, 'time')}" for name, count in sorted(own.items())) + ".")
    return "\n".join(lines)


def plan_use(limits):
    """What a game took of the account's plan, as the program reported the
    plan's limits at the game's first reply and at its last."""
    first, last = (limits or {}).get("first") or {}, (limits or {}).get("last") or {}
    parts = []
    for name, limit in last.items():
        before, after = (first.get(name) or {}).get("used_percent"), (limit or {}).get("used_percent")
        minutes = (limit or {}).get("window_minutes")
        if before is None or after is None or not minutes:
            continue
        parts.append(f"the plan's {window(minutes, name)} went from {before:g}% used to {after:g}%")
    return ": " + ", and ".join(parts) if parts else ""


def last_told(through):
    """What a game was last told of the plan's limits, by what it keeps of
    the program it is played through (`through`)."""
    return ((through or {}).get("limits") or {}).get("last")


def plan_used(words):
    """How much of an account's plan is used, by what some games were told
    of its limits, or the rooms they are played in: the most-used limit as
    (the percent used, what the limit is called), or None where nothing has
    been said of them."""
    most = None
    for limits in words:
        for name, limit in (limits or {}).items():
            percent = (limit or {}).get("used_percent")
            if isinstance(percent, (int, float)) and (most is None or percent > most[0]):
                most = (percent, window(limit.get("window_minutes"), name))
    return most


def window(minutes, name=None):
    """What one of a plan's limits is called, by how long its window is, and
    by its name where it is for one family of models."""
    if not minutes:
        return "limit"
    length = "weekly" if minutes == 10080 else f"{minutes // 60}-hour" if minutes % 60 == 0 else f"{minutes}-minute"
    return " ".join(word for word in (length, OF_A_FAMILY.get(name), "limit") if word)


def listing():
    """The games played so far, oldest first."""
    records = [r for r in (read_json(p) for p in play_store.records(PLAYS)) if r]
    if not records:
        print("No game has been played by hand yet.")
        return
    rows = [("game", "model", "effort", "on", "against", "seed", "side", "result", "round", "replies", "refused",
             "tokens out", "cost")]
    for r in records:
        result, totals = r.get("result"), r.get("totals") or {}
        if not result:
            outcome = "unfinished"
        elif r.get("void"):
            outcome = "void"
        else:
            outcome = "draw" if result["drawn"] else ("won" if result["won"] else "lost") + " by " + result["reason"]
        usage = totals.get("usage") or {}
        on = "account" if r.get("provider") in ACCOUNTS else "-" if r.get("provider") == "scripted" else "key"
        rows.append((r["id"], r["model"], r.get("effort") or "-", on, r["opponent"], r["seed"], r["side"], outcome,
                     result["round"] if result else "-", totals.get("replies", "-"), totals.get("refused", "-"),
                     f"{usage.get('output', 0):,}", f"${r['cost']['dollars']:.2f}" if r.get("cost") else "-"))
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip())


def add_plan_arguments(p, *, review=False):
    """Keep the account usage policy the same for by-hand and agent games."""
    p.add_argument("--max-plan", type=float, metavar="PERCENT",
                   help="only start the review below this account usage percentage" if review else
                        "stop starting rated games when any account usage window reaches this percentage, "
                        "including prior use. Games in progress finish and count by default")
    policy = p.add_mutually_exclusive_group()
    policy.add_argument("--stop-at-max-plan", dest="at_max_plan", action="store_const", const="stop",
                        help="also interrupt the review at the next usage check" if review else
                             "also interrupt games in progress at the next usage check. Interrupted games do not count")
    policy.add_argument("--at-max-plan", choices=("finish", "stop"),
                        help="explicit usage policy. The default is finish. Stop is equivalent to --stop-at-max-plan")


def add_arguments(p):
    p.add_argument("--model", help="the model that plays, such as gpt-6-luna or, with --account, claude-opus-5-5; "
                                   "`scripted` plays by a few fixed rules with no model, to try the harness out")
    p.add_argument("--against", metavar="BOT",
                   help="a reference bot, entry or guest for a trial. In 1 Minute you can also play a league Code "
                        "bot. With --rated --league minute, select one or more opponents separated by commas")
    p.add_argument("--track", default="islets", choices=TRACKS, help="the game they play (default: islets)")
    p.add_argument("--provider", default="openai", choices=("openai", "openrouter"),
                   help="OpenRouter runs vendor/model through OpenCode. A model ID starting with openrouter/ "
                        "selects it automatically.")
    p.add_argument("--effort", help="reasoning effort (high for Luna, Carbon and OpenRouter in 1 Minute, "
                                    "medium otherwise)")
    p.add_argument("--seed", type=int, default=1, help="the map's seed (default: 1)")
    p.add_argument("--side", type=int, default=1, choices=(1, 2), help="which player the model is; 1 moves first (default: 1)")
    p.add_argument("--rounds", type=int, metavar="N",
                   help="end the game after N rounds, in place of the track's own limit: a shorter, cheaper game, "
                        "though not one played by the track's rules")
    p.add_argument("--turn-replies", type=int, default=LIMITS["replies"], metavar="N",
                   help=f"the model's replies in a turn, each a round of tool calls (default: {LIMITS['replies']})")
    p.add_argument("--turn-tokens", type=int, default=LIMITS["tokens"], metavar="N",
                   help=f"its tokens of output in a turn, reasoning counted (default: {LIMITS['tokens']})")
    timing = p.add_mutually_exclusive_group()
    timing.add_argument("--league", choices=[minute.LEAGUE],
                        help="use the Islets 1 Minute clock for both players, with no bank")
    timing.add_argument("--turn-seconds", type=int, default=LIMITS["seconds"], metavar="N",
                        help=f"model's soft time budget per turn (default: {LIMITS['seconds']})")
    p.add_argument("--notes", type=int, default=LIMITS["notes"], metavar="N",
                   help=f"characters of notes it can leave itself for its next turn (default: {LIMITS['notes']})")
    p.add_argument("--max-cost", type=float, metavar="DOLLARS",
                   help="give the game up once it has cost more than this; such a game isn't a measure of play. "
                        "With --rated, the most the whole run may cost")
    p.add_argument("--prices", metavar="IN,CACHED,WRITTEN,OUT",
                   help="dollars per million tokens, for the cost: input, input read from the cache, input written "
                        "to it, output; or just input,output (default: the list in bench/models.py, if the model "
                        "is on it)")
    p.add_argument("--account", action="store_true",
                   help="play on your account's plan in place of an API key: a Claude model through Claude Code, on "
                        "the sign-in that `login --claude` saves, gemini-4-carbon and gemini-4-neon through Antigravity "
                        "on the sign-in from `login`, and GPT models through Codex on the ChatGPT sign-in "
                        "in ~/.codex/auth.json. The program runs in the track's image, in a container, with the "
                        "game's tools alone")
    p.add_argument("--auth-file", metavar="PATH",
                   help="with --account, another Codex auth.json or Antigravity sign-in archive")
    p.add_argument("--no-check", action="store_true", help="skip the two small requests that check the model answers")
    p.add_argument("--verbose", action="store_true", help="print each turn's orders and notes as it's played")
    p.add_argument("--list", action="store_true", help="list the games played so far")
    p.add_argument("--rated", action="store_true",
                   help="play missing games from both seats, starting with the weakest reference bots by default. "
                        "Use --max-cost for API use or --account with --max-plan. In 1 Minute, Luna on Codex "
                        "and each Gemini model on Antigravity share their own rating across reasoning efforts")
    add_plan_arguments(p)
    p.add_argument("--max-games", type=int, metavar="N",
                   help="with --rated, the most games that this run plays, the weakest bots' first (default: as many "
                        "as the player has left). A game that doesn't count is one of them. Run it again to go on")
    p.add_argument("--matchmake", action="store_true",
                   help="with --rated --league minute --max-games N, draw one opponent near the player's "
                        "current Elo before each game. Use --against to restrict the pool")
    p.add_argument("--publish-each", action="store_true",
                   help="with --rated --league minute, verify publishing access and send this player's missing "
                        "games and updated rating at startup and after each game")
    p.add_argument("--new-token", action="store_true",
                   help="with --publish-each, prompt again for the Bitbath runner token")
    p.add_argument("--at-once", type=int, default=6, metavar="N",
                   help="with --rated, how many games are played at once (default: 6)")
    p.add_argument("--maps", type=int, default=1, metavar="N",
                   help="with --rated, how many of the tournament's maps the model plays each bot on (default: 1)")
    p.add_argument("--standings", action="store_true",
                   help="show local ratings. Without --league, also write the historical table for the site")
    p.add_argument("--publish", action="store_true",
                   help="send missing rated games to the site. In 1 Minute, select one player with "
                        "--model, --effort and optionally --account. Luna on Codex includes all efforts.")
