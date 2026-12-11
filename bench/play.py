"""`python benchmark.py play`: a model plays a game itself, giving its
orders by hand, against one of a track's reference bots (SPEC §5, mode 1).
It measures how well the model plays, where the rest of the benchmark
measures the bot it can build.

`player.py` is the model's side of a game. The runner starts it like any
bot and takes its seat off the clock. The model writes no code and runs
none, and it sees only what its side of the game is sent, so there is
nothing here to sandbox: the opponent is one of the repository's own bots,
and the game is played on this machine, outside the arena's container.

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

import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path, PurePosixPath

from . import tracks
from .harnesses import KEYS_FILE, PROVIDERS, keys_file
from .models import PRICES, ModelError, OpenAI, cost
from .player import FLOOR, LIMITS
from .run import bot_name, now, write_json
from .sandbox import ROOT, BenchmarkError

PLAYS = ROOT / "plays"
# The briefing describes the strategic rules, so those are the tracks a
# model can play by hand.
TRACKS = ("islets",)
# How long the player keeps trying a model whose API is failing, in
# seconds, and how long it waits for one reply.
PATIENCE = 900
TIMEOUT = 300
# How a game ends by the rules (SPEC §6.4). Any other ending is a forfeit.
ENDINGS = ("elimination", "cities", "army", "draw")
# How a turn ended, other than by the player ending it, as it's printed. The
# first four are a turn's budget running out.
ENDED = {"replies": "out of replies", "tokens": "out of tokens", "time": "out of time",
         "silent": "it called no tool", "won": "the game was won", "over": "the game ended",
         "stopped": "the player stopped"}
SHORT = ("replies", "tokens", "time", "silent")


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
    repository, as the practice games run them."""
    references = track["references"]
    if name not in references:
        raise BenchmarkError(f"'{name}' isn't a reference bot of the {track['name']} track: "
                             f"they are {', '.join(references)}")
    files, run, build = tracks.reference(references[name])
    program = run.split()
    if program[0] == "python":
        script = next(f for f in files if PurePosixPath(f).name == program[1])
        return " ".join([quoted(sys.executable), script, *program[2:]])
    binary = ROOT / "target" / "release" / (program[0] + (".exe" if os.name == "nt" else ""))
    how = f"its files are {', '.join(files)}, built with `{build}`, and its program goes in target/release/"
    if not binary.is_file():
        raise BenchmarkError(f"{name} has to be built first: {how}")
    changed = changed_since(binary, [ROOT / f for f in files])
    if changed:
        raise BenchmarkError(f"{name}'s program is older than {changed[0].relative_to(ROOT).as_posix()}, so it "
                             f"has to be built again: {how}")
    return quoted(binary.relative_to(ROOT))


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


def play(args):
    if args.list:
        return listing()
    if not args.model or not args.against:
        raise BenchmarkError("play needs --model and --against, or --list for the games played so far")
    if args.track not in TRACKS:
        raise BenchmarkError(f"a model can play by hand on these tracks so far: {', '.join(TRACKS)}")
    track = tracks.load(args.track)
    provider = "scripted" if args.model == "scripted" else args.provider
    limits = {"replies": args.turn_replies, "tokens": args.turn_tokens, "seconds": args.turn_seconds,
              "notes": args.notes}
    if min(limits.values()) < 1 or (args.rounds is not None and args.rounds < 1):
        raise BenchmarkError("a turn's limits, and --rounds, are all at least 1")
    if limits["tokens"] < FLOOR:
        raise BenchmarkError(f"a turn needs at least {FLOOR} tokens: with fewer, the player would never be asked")
    prices = None if provider == "scripted" else prices_for(args)
    if args.max_cost is not None and not prices:
        raise BenchmarkError(f"--max-cost needs prices, and there are none on file for {args.model}: give "
                             "--prices too")
    binary = runner()
    other = opponent(track, args.against)
    effort = None if provider == "scripted" else args.effort
    key = None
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

    play_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-") + f"{bot_name(args.model)}-vs-{args.against}"
    directory = PLAYS / play_id
    directory.mkdir(parents=True)
    settings = {"id": play_id, "model": args.model, "provider": provider, "effort": effort, "limits": limits,
                "directory": directory.as_posix(), "timeout": TIMEOUT, "patience": PATIENCE,
                "prices": prices, "max_cost": args.max_cost}
    write_json(directory / "settings.json", settings)
    record = {"id": play_id, "track": args.track, "config": track["check_config"], "seed": args.seed,
              "side": args.side, "round_limit": args.rounds, "model": args.model, "provider": provider,
              "effort": effort, "limits": limits, "opponent": args.against, "opponent_command": other,
              "commit": commit(), "started": now()}
    write_json(directory / "play.json", record)

    mine = player_command(directory / "settings.json")
    players = [(mine, bot_name(args.model)[:24] + "-by-hand"), (other, args.against)]
    if args.side == 2:
        players.reverse()
    # The seat's time is a backstop, longer than a turn can take: the
    # player's own limit on a turn, then one more reply, which waits out a
    # failing API for PATIENCE between a first try and a last.
    seat_seconds = limits["seconds"] + 2 * TIMEOUT + PATIENCE + 180
    command = [str(binary), "play", "--p1", players[0][0], "--p2", players[1][0],
               "--name1", players[0][1], "--name2", players[1][1],
               "--map", f"seed:{args.seed}", "--config", track["check_config"],
               f"--time{args.side}", str(seat_seconds), "--replay", str(directory / "replay.bbr")]
    if args.rounds:
        command += ["--set", f"round_limit={args.rounds}"]
    print(f"Play {play_id}: {args.model} by hand against {args.against}, the {args.track} track's seed {args.seed}, "
          f"moving {'first' if args.side == 1 else 'second'}"
          + (f", in a game cut to {args.rounds} rounds." if args.rounds else "."))
    print(f"  A turn: {limits['replies']} replies, {limits['tokens']:,} tokens, {limits['seconds']} seconds."
          + (f" Effort: {effort}." if effort else ""))
    try:
        follow(command, directory, args.verbose, environment("OPENAI_API_KEY", key))
    except KeyboardInterrupt:
        record.update(finished=now(), void="the game was interrupted")
        write_json(directory / "play.json", record)
        raise

    header, result = replay_ends(directory / "replay.bbr")
    summary = read_json(directory / "summary.json") or {}
    if result is None:
        record.update(finished=now(), void="the game didn't finish")
        write_json(directory / "play.json", record)
        raise BenchmarkError(f"the game didn't finish: see {directory}")
    winner = result["winner"]
    record.update(
        finished=now(),
        versions={part: header.get(part) for part in ("bitbath", "protocol", "generator")},
        result={"winner": winner, "won": winner == args.side, "drawn": winner == 0, "reason": result["reason"],
                "round": result["round"], "cities": result["cities"], "units": result["units"],
                "army": result["army"]},
        void=void(summary, result, args.side, args.against),
        totals=summary.get("totals"),
        runner=result["stats"][args.side - 1])
    usage = (summary.get("totals") or {}).get("usage")
    if prices and usage:
        record["cost"] = {"dollars": round(cost(usage, prices), 4), "prices": prices}
    write_json(directory / "play.json", record)
    print(describe(record))
    where = directory.relative_to(ROOT).as_posix() if directory.is_relative_to(ROOT) else directory
    print(f"  Its record is in {where}. To watch the game, open web/play.html and drop replay.bbr on the page.")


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
    one key the player needs. The runner hands its environment to both bots,
    so the opponent, one of the repository's own bots, has that key too."""
    secret = {key_name for _, names in PROVIDERS.values() for key_name in names}
    env = {k: v for k, v in os.environ.items() if k not in secret}
    if key:
        env[name] = key
    return env


def commit():
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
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


def follow(command, directory, verbose, env):
    """Runs the game, printing the runner's lines and each of the model's
    turns, as the player records it, in the order they happened."""
    process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace")
    said = []

    def listen():
        for line in process.stdout:
            said.append((time.time(), line.rstrip()))

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    turns, heard = Tail(directory / "turns.jsonl"), 0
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
        usage = totals.get("usage") or {}
        if usage.get("input") or usage.get("output"):
            price = f"; about ${record['cost']['dollars']:.2f}" if record.get("cost") else ""
            lines.append(f"  Tokens: {usage['input']:,} in, {usage['cached']:,} of them from the cache, and "
                         f"{usage['output']:,} out, {usage['reasoning']:,} of them reasoning{price}.")
        lines.append(f"  Its turns took {totals['seconds'] / 60:.1f} minutes in all.")
    return "\n".join(lines)


def listing():
    """The games played so far, oldest first."""
    records = [r for r in (read_json(p) for p in sorted(PLAYS.glob("*/play.json"))) if r]
    if not records:
        print("No game has been played by hand yet.")
        return
    rows = [("game", "model", "effort", "against", "seed", "side", "result", "round", "replies", "refused",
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
        rows.append((r["id"], r["model"], r.get("effort") or "-", r["opponent"], r["seed"], r["side"], outcome,
                     result["round"] if result else "-", totals.get("replies", "-"), totals.get("refused", "-"),
                     f"{usage.get('output', 0):,}", f"${r['cost']['dollars']:.2f}" if r.get("cost") else "-"))
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip())


def add_arguments(p):
    p.add_argument("--model", help="the model that plays, such as gpt-6-luna; `scripted` plays by a few fixed "
                                   "rules with no model, to try the harness out")
    p.add_argument("--against", metavar="BOT", help="the reference bot it plays, by its name in the track")
    p.add_argument("--track", default="islets", choices=TRACKS, help="the game they play (default: islets)")
    p.add_argument("--provider", default="openai", choices=("openai",), help="whose API the model is behind (default: openai)")
    p.add_argument("--effort", default="medium", help="the model's reasoning effort (default: medium)")
    p.add_argument("--seed", type=int, default=1, help="the map's seed (default: 1)")
    p.add_argument("--side", type=int, default=1, choices=(1, 2), help="which player the model is; 1 moves first (default: 1)")
    p.add_argument("--rounds", type=int, metavar="N",
                   help="end the game after N rounds, in place of the track's own limit: a shorter, cheaper game, "
                        "though not one played by the track's rules")
    p.add_argument("--turn-replies", type=int, default=LIMITS["replies"], metavar="N",
                   help=f"the model's replies in a turn, each a round of tool calls (default: {LIMITS['replies']})")
    p.add_argument("--turn-tokens", type=int, default=LIMITS["tokens"], metavar="N",
                   help=f"its tokens of output in a turn, reasoning counted (default: {LIMITS['tokens']})")
    p.add_argument("--turn-seconds", type=int, default=LIMITS["seconds"], metavar="N",
                   help=f"how long it has for a turn (default: {LIMITS['seconds']})")
    p.add_argument("--notes", type=int, default=LIMITS["notes"], metavar="N",
                   help=f"characters of notes it can leave itself for its next turn (default: {LIMITS['notes']})")
    p.add_argument("--max-cost", type=float, metavar="DOLLARS",
                   help="give the game up once it has cost more than this; such a game isn't a measure of play")
    p.add_argument("--prices", metavar="IN,CACHED,WRITTEN,OUT",
                   help="dollars per million tokens, for the cost: input, input read from the cache, input written "
                        "to it, output; or just input,output (default: the list in bench/models.py, if the model "
                        "is on it)")
    p.add_argument("--no-check", action="store_true", help="skip the two small requests that check the model answers")
    p.add_argument("--verbose", action="store_true", help="print each turn's orders and notes as it's played")
    p.add_argument("--list", action="store_true", help="list the games played so far")
