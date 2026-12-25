"""Rated model players. The by-hand games and their table:
`python benchmark.py play --rated`, `--standings`, and `--publish`.

A player is usually a model at one reasoning effort. In 1 Minute, Luna
through Codex and each Antigravity model keep one rating and schedule
per model across efforts. A
model reached through its provider's program on an account (`--account`,
through.py) is a player of its own, apart from the same model at the same
effort behind the API: it needn't play the same, and its name says which it
is.
Every player plays the same games in the same way, so that their results
can be set side by side:

- by the track's own rules and with the budget for a turn that player.py
  gives (LIMITS), against the track's reference bots, which run on this
  machine, and last the season's best LLM entry and best guest, which run
  in containers as they do in the arena (entrant.py);
- in stages, the weakest bots first (STAGES): each bot on the tournament's
  first maps, once from each side. A player goes on to the next stage if it
  took at least half the points of the one before, so a weak player isn't
  put through games it would lose.

A game counts if it was played as one of these and came to an end that the
rules give (play.void). A game that counts isn't played again; the others
are.

The bots' ratings are of the bots as the arena played them, so a rated game
is only begun against a bot that is still that one, file for file (same_bot).

A player's rating is worked out as the site rates a person
(site/rating-model.mjs): a distribution over Elo that starts wide around
1000 and is weighed by each result against the bot's rating on the
leaderboard (web/islets-standings.js), or against a guest's in the guests'
own table, since the leaderboard's file has no guest. So it is on the scale
of the bots and of the people who play them, and a player that has lost
every game still has one. The site's rule that keeps a person's rating
moving as they learn is left out: a model's play doesn't change, and without
the rule the order of the games doesn't matter.

The table goes to web/islets-hand-standings.js, which the homepage and the
players' pages read and which is committed, like the bots' table. The games
go to the site as a season of their own, <the bots' season>-hand, with the
runner's token (uploads.py).

Offline agents (combo.py) use their own budgets, player IDs, -agent season
and table. They can also play a single opponent from both sides. Their
games are serial because the workspace and the rating evolve with play.

In 1 Minute both modes use the referee's fixed clocks, the league's
opponents and their ratings at game time. Reasoning Eval can use a
staged schedule or draw a new opponent near its current Elo before each game.
"""

import base64
import collections
import gzip
import hashlib
import json
import math
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import agent, agy, minute, play as games, play_store, tracks
from .entrant import Entrant
from .kit import seeds_of
from .models import cost
from .player import LIMITS
from .run import bot_name
from .sandbox import ROOT, BenchmarkError, archive_of
from .through import ACCOUNTS, PROGRAMS

# The bots that a track's players meet, in order, a stage at a time: the reference bots, then the season's best LLM
# entry and its best guest, each rated above them all. The two are named here, and stay when a better bot joins the
# season, so that every player meets the same bots. A season without them needs others in their place.
REFERENCES = (("supply", "forager", "naval"), ("brigantine", "armada"), ("breakwater", "trident"))
STAGES = {"islets": (*REFERENCES, ("gemini-4-neon-high-8h", "bitbath-mcts-v1"))}
MINUTE_STAGES = (*REFERENCES, tuple(minute.BUILDS))
# For each track, the bots' table on the site and the players'.
BOTS = {"islets": "islets-standings.js"}
TABLE = {"islets": "islets-hand-standings.js"}
AGENT_TABLE = {"islets": "islets-agent-standings.js"}
# Seconds between looks at what a run has cost.
LOOK = 5
# How often one run starts a game that keeps not counting, before it gives up.
TRIES = 2
# The site's rating of a person (site/rating-model.mjs): the Elo each point of
# its grid stands for, where a player starts, and when a rating is provisional.
STEP, RADIUS, START, SPREAD = 5, 600, 1000, 350
THRESHOLDS = json.loads(Path(__file__).with_name("rating-thresholds.json").read_text(encoding="utf-8"))
PROVISIONAL = THRESHOLDS["provisional"]
EVAL_THRESHOLD = THRESHOLDS["evaluation"]
GRID = [START + (i - RADIUS) * STEP for i in range(2 * RADIUS + 1)]


def player_name(model, effort, provider=None):
    """A player's name, as its games and the site have it: the model's, its
    effort, account program and -hand, within the 32 characters a name may have."""
    program = {"codex": "codex", "claude-code": "cc", "agy": "agy", "opencode": "oc"}.get(provider)
    if provider == "opencode":
        # Vendor IDs and variants can differ beyond the 32-character name limit.
        program = hashlib.sha256(model.encode()).hexdigest()[:6] + "-" + program
    parts = (bot_name(effort) if effort else "", program, "hand")
    tail = "-".join(part for part in parts if part)
    return bot_name(model)[:31 - len(tail)].rstrip("-") + "-" + tail


def rating_identity(season, model, effort, provider):
    """Keep the actual effort on the game, even when efforts share a rating."""
    if season == minute.HAND_GROUP and ((model, provider) == ("gpt-6-luna", "codex")
                                        or (provider == "agy" and model in agy.EFFORTS)):
        effort = None
    return model, effort, provider


def record_identity(record):
    return rating_identity(record["rated"]["season"], record["model"], record["effort"], record["provider"])


def rating_player(record):
    """The leaderboard ID. The original seat ID still identifies the replay."""
    if record["rated"]["season"] == minute.HAND_GROUP:
        return player_name(*record_identity(record))
    return record["rated"]["player"]


def whose(season, player):
    """What a player's name stands for in a season's rated games, counted
    or not: (the model, its effort, how the model is reached), or None for
    a name that no game has."""
    return next((record_identity(record) for record in records(season) if rating_player(record) == player), None)


def said(model, effort, provider):
    """A model as a player, in words."""
    return (model + (f" at {effort} effort" if effort else "")
            + (f" through {PROGRAMS[provider]}" if provider in PROGRAMS else "")
            + (" on an account" if provider in ACCOUNTS else ""))


def leaderboard(root, track, *, agents=False):
    """The bots' table that the site shows for a track: its season, and each
    bot's rating as the site rounds it for a rated game (web/ranked-maps.js).
    The table has no guests. A guest that the players meet has the rating
    that the guests' own table gives it, which is also what a person who
    plays it is rated by (host.py). Only a machine with the arena's results
    has that table. It rates the season's bots too, a little apart from
    their own ratings, and those numbers aren't used."""
    text = (root / "web" / BOTS[track]).read_text(encoding="utf-8")
    table = json.loads(text[text.index("{"):text.rindex("}") + 1])
    guests = games.read_json(root / "arena" / table["season"] / "guests" / "ratings.json") or {"ratings": []}
    met = {bot for stage in STAGES[track] for bot in stage}
    # Agents can challenge any guest directly. The bots' own ratings
    # come last, overriding their estimates in the guests' table.
    rows = [row for row in guests["ratings"] if agents or row["bot"] in met] + table["rows"]
    return table["season"], {row["bot"]: math.floor(row["rating"] + 0.5) for row in rows}


def maps(track, count):
    """The seeds of the tournament's first `count` maps."""
    seeds = sorted(seeds_of(str(track["maps"][0]["seeds"])))
    if not 1 <= count <= len(seeds):
        raise BenchmarkError(f"--maps: the {track['name']} tournament has {len(seeds)} maps, so give 1 to {len(seeds)}")
    return seeds[:count]


def records(season):
    """The record of every rated game of a season of them, oldest first."""
    found = (games.read_json(path) for path in play_store.records(games.PLAYS))
    rows = [r for r in found if r and (r.get("rated") or {}).get("season") == season]
    # Earlier autoplay journals name an opposing Gemini eval by its old seat ID.
    if season in (minute.HAND_GROUP, minute.GROUP):
        for r in rows:
            if r["rated"].get("autoplay"):
                r["opponent"] = minute.profile_id(r["opponent"])
    return rows


def turn_limits(agents, timed):
    if timed:
        return minute.LIMITS if agents else minute.HAND_LIMITS
    return agent.LIMITS if agents else LIMITS


def uncounted(record):
    """Why a rated game doesn't count toward its player's rating, or None if
    it does."""
    if not record.get("finished"):
        return "it isn't over"
    if record.get("void"):
        return record["void"]
    if not record.get("result"):
        return "it has no result"
    if record.get("round_limit"):
        return "it was cut short"
    is_agent = record["rated"]["season"].endswith("-agent")
    if is_agent != bool(record.get("agent")):
        return "the player belongs to another mode"
    if is_agent and record["rated"]["player"] != agent.player_id(record["agent"]):
        return "the game belongs to another agent"
    timed = record["rated"]["season"] in (minute.GROUP, minute.HAND_GROUP)
    peer = (record["rated"].get("autoplay") and
            record["rated"].get("opponent_type") in ("agent", "reasoning-eval"))
    if timed and (record["rated"].get("league") != minute.LEAGUE or record.get("track") != "islets"
                  or not record.get("turn_clock") or record.get("bank")
                  or record.get("opponent_turn_seconds") != 60 or (not peer and record.get("opponent") not in minute.ORDER)
                  or not isinstance(record["rated"].get("opponent_rating"), int)):
        return "invalid 1 Minute opponent or clock"
    timing = record.get("runner") or {}
    if timed and (not timing.get("turns") or timing.get("think_ms") is None):
        return "missing referee timing"
    if record.get("limits") != turn_limits(is_agent, timed):
        return "it was played with another budget for a turn than the standing one"
    return None


def points(record):
    result = record["result"]
    return 1 if result["won"] else 0.5 if result["drawn"] else 0


def counted(season):
    """The rated games of a season that count, oldest first. Of two games of
    one player against one bot from one side on one map, the first counts."""
    seen, found = set(), []
    for record in records(season):
        game = (rating_player(record), record["opponent"], record["side"], record["seed"])
        if not uncounted(record) and game not in seen:
            seen.add(game)
            found.append(record)
    return found


def played(season, player):
    """A player's games that count, as {(the bot, the side, the map's seed):
    the points it took}."""
    return {(record["opponent"], record["side"], record["seed"]): points(record)
            for record in counted(season) if rating_player(record) == player}


def matchup(player, elo):
    """Draw a playable opponent, removing unavailable builds from this run's pool."""
    history = [r for r in counted(minute.HAND_GROUP) if rating_player(r) == player]
    level = rating([(r["rated"]["opponent_rating"], points(r)) for r in history])["rating"]
    taken = {(r["opponent"], r["side"], r["seed"]) for r in history}
    while True:
        spec = minute.match(elo, level, taken)
        bot = spec[0]
        if bot not in minute.BUILDS:
            return level, spec, None
        try:
            # Resolve the pinned source before opening a model session or counting an attempt.
            return level, spec, minute.CodeBot(bot)
        except BenchmarkError as error:
            if len(elo) == 1:
                raise
            print(f"Skipping {bot} for this run. {error}", flush=True)
            del elo[bot]


def here(track, name, root=None):
    """The sha256 of a reference bot as the arena would take it from the
    repository's files as they are now: of its directory, with the Python
    kit and its commands (arena.reference_files)."""
    from .arena import reference_files      # arena.py takes this module's refresh
    files = reference_files(track["references"][name], lambda path: ((root or games.ROOT) / path).read_bytes(),
                            track["python_kit"])
    return hashlib.sha256(archive_of(files)).hexdigest()


def as_rated(root, against):
    """Each reference bot of a season of bots as the arena played it: the
    sha256 of its directory and the commit its files are from, by the
    arena's record of the season. Empty where this machine hasn't the record."""
    state = games.read_json(root / "arena" / against / "arena.json") or {}
    return {name: (bot["sha256"], state.get("kit_commit")) for name, bot in (state.get("bots") or {}).items()
            if bot.get("kind") == "reference" and bot.get("sha256")}


def same_bot(track, against, name):
    """Raises unless a bot is the one the season of bots rated. Returns its
    sha256. Where the arena's record of the season isn't here to say which
    that was, it is None for a reference bot, and an LLM entry or a guest,
    whose files aren't in the repository, can't be played at all."""
    if name not in track["references"]:
        return Entrant(track, name).bot["sha256"]
    sha256, commit = as_rated(ROOT, against).get(name) or (None, None)
    if sha256 and here(track, name) != sha256:
        source = tracks.reference(track["references"][name])[0][0]
        raise BenchmarkError(f"{name} isn't the bot that {against} rated: {source}, or a file it runs with, isn't as it "
                             f"is in {'commit ' + commit[:12] if commit else 'the commit'} the season's bots are from. "
                             "A rated game against it wouldn't be against the bot its rating is of: put those files "
                             "back, or have the arena carry the season on with the bots as they are now")
    return sha256


def schedule(track, done, seeds, opponent=None, *, timed=False):
    """What a player plays next, from its games that count: the stage's
    number, the games of it still to play as (bot, side, seed), and, where
    there are none, why the player is through."""
    stages = ((opponent,),) if opponent else MINUTE_STAGES if timed else STAGES[track]
    for number, bots in enumerate(stages, 1):
        stage = [(bot, side, seed) for bot in bots for seed in seeds for side in (1, 2)]
        due = [game for game in stage if game not in done]
        if due:
            return number, due, None
        took = sum(done[game] for game in stage)
        if number < len(stages) and 2 * took < len(stage):
            return number, [], (f"it took {took:g} of {len(stage)} points in stage {number}, under the half that "
                                f"goes on to stage {number + 1}")
    return len(stages), [], "it has played every stage"


def total(numbers):
    """A sum taken in order, as the site's JavaScript takes it."""
    result = 0.0
    for number in numbers:
        result += number
    return result


def rating(results, adaptive=False, *, provisional_threshold=PROVISIONAL):
    """A player's rating from its results, each (the bot's rating, the
    points taken): the mean of the site's distribution for a person, how
    wide it is, and the range that holds 90% of it."""
    def normal(center, deviation):
        weights = [math.exp(-0.5 * ((r - center) / deviation) ** 2) for r in GRID]
        whole = total(weights)
        return [w / whole for w in weights]

    weights = normal(START, SPREAD)
    for elo, took in results:
        for i, r in enumerate(GRID):
            odds = 10 ** ((r - elo) / 400)
            weights[i] *= (odds if took == 1 else 1 if took == 0 else math.sqrt(odds)) / (1 + odds)
        whole = total(weights)
        weights = [w / whole for w in weights]
        # An agent keeps learning. Use the same deviation floor as accounts
        # in site/rating-model.mjs, in the order it played the games.
        if adaptive:
            mean = total(w * r for w, r in zip(weights, GRID))
            if total(w * (r - mean) ** 2 for w, r in zip(weights, GRID)) < 80 ** 2:
                weights = normal(mean, 80)
    mean = total(w * r for w, r in zip(weights, GRID))
    deviation = math.floor(math.sqrt(total(w * (r - mean) ** 2 for w, r in zip(weights, GRID))) + 0.5)

    def quantile(share):
        below = 0.0
        for w, r in zip(weights, GRID):
            below += w
            if below >= share:
                return r
        return GRID[-1]

    return {"rating": math.floor(mean + 0.5), "deviation": deviation, "interval": [quantile(0.05), quantile(0.95)],
            "provisional": deviation > provisional_threshold}


def built_by(root, season):
    """The bots of a season that models built, by the id of the model that
    built each, from the arena's record of the season and the entries'. They
    are what a model's play by hand is set beside."""
    found = collections.defaultdict(list)
    state = games.read_json(root / "arena" / season / "arena.json") or {}
    for name, bot in (state.get("bots") or {}).items():
        if bot.get("kind") == "entry":
            entry = games.read_json(root / "entries" / Path(str(bot.get("source"))).name / "entry.json") or {}
            if entry.get("model"):
                found[entry["model"]].append(name)
    return found


def standings(root, track, scripted=False, *, agents=False, timed=False):
    """The players' table: what it was played under, and a row for each
    player with a game that counts, best first. The stand-in that plays by
    rule isn't a player unless `scripted` says so."""
    if timed:
        season, elo, built = minute.BOARD, minute.ORDER, {}
        groups = (minute.ORDER,) if agents else MINUTE_STAGES
    else:
        season, elo = leaderboard(root, track, agents=agents)
        built = built_by(root, season)
        groups = STAGES[track]
    by_player = collections.defaultdict(list)
    group = season + ("-agent" if agents else "-hand")
    threshold = PROVISIONAL if agents else EVAL_THRESHOLD
    for record in counted(group):
        if (record["track"] == track and (record["opponent"] in elo or (timed and record["rated"].get("autoplay")))
                and (scripted or record["provider"] != "scripted")):
            by_player[rating_player(record)].append(record)
    rows = []
    for player, theirs in by_player.items():
        took = [points(r) for r in theirs]
        totals = [r.get("totals") or {} for r in theirs]
        turns = sum(t.get("turns", 0) for t in totals)
        if timed:
            # Use the referee's wall clock for the website, including code-only turns.
            ms = sum(r["runner"]["think_ms"] for r in theirs)
            seconds = ms / sum(r["runner"]["turns"] for r in theirs) / 1000
        else:
            seconds = round(sum(t.get("seconds", 0) for t in totals) / turns, 1) if turns else 0
        dollars = [r["cost"]["dollars"] for r in theirs if r.get("cost")]
        provider = theirs[0]["provider"]
        versions = sorted({r[provider]["version"] for r in theirs if (r.get(provider) or {}).get("version")})
        efforts = {r["effort"] for r in theirs}
        rows.append({
            "player": player, "model": theirs[0]["model"], "effort": theirs[0]["effort"] if len(efforts) == 1 else "mixed",
            # For an account, keep the program versions used across the player's games.
            "provider": provider, **({provider: versions} if provider in PROGRAMS else {}),
            **({"agent": theirs[0]["agent"]} if agents else {}),
            **rating([(r["rated"]["opponent_rating"] if timed else elo[r["opponent"]], p)
                      for r, p in zip(theirs, took)], adaptive=agents, provisional_threshold=threshold),
            "wins": took.count(1), "draws": took.count(0.5), "losses": took.count(0),
            # The last stage it has played a game of, and the season's bots that the same model built.
            "stage": max(r["rated"]["stage"] for r in theirs),
            "bots": sorted(bot for bot in built.get(theirs[0]["model"], ()) if bot in elo),
            # What its play took: turns, those that ran out of their budget, the tokens of output and the
            # seconds of an average turn, and the dollars of an average game where its prices are known.
            "turns": turns,
            "short": sum(n for t in totals for why, n in (t.get("ended") or {}).items() if why in games.SHORT),
            "tokens": round(sum((t.get("usage") or {}).get("output", 0) for t in totals) / turns) if turns else 0,
            "seconds": seconds,
            "dollars": round(sum(dollars) / len(dollars), 2) if dollars and len(dollars) == len(theirs) else None,
        })
    rows.sort(key=lambda row: (-row["rating"], row["player"]))
    finished = [r["finished"] for theirs in by_player.values() for r in theirs]
    return {"season": group, "against": season, "date": max(finished)[:10] if finished else None,
            "limits": dict(turn_limits(agents, timed)),
            "stages": [list(stage) for stage in groups],
            "rows": rows}


def refresh_players(root):
    refresh(root)
    refresh(root, agents=True)


def refresh(root, track="islets", *, agents=False):
    """Writes the players' table for the site from the rated games on this
    machine, and returns it. Where no game here counts, a table that is
    there is left as it is: a fresh clone has the table and not the games."""
    table = standings(root, track, agents=agents)
    dest = root / "web" / (AGENT_TABLE if agents else TABLE)[track]
    if table["rows"] or not dest.is_file():
        write(dest, track, table, agents=agents)
    return table


def write(dest, track, table, *, agents=False):
    variable = f"{track.upper()}_{'AGENT' if agents else 'HAND'}_STANDINGS"
    data = ("// Generated from offline agent games by bench/rated.py.\n" if agents else
            "// Generated from the games that models played by hand by bench/rated.py.\n")
    data += f"const {variable} = " + json.dumps(table, indent=2, allow_nan=False) + ";\n"
    data += f'if (typeof module !== "undefined") module.exports = {variable};\n'
    with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False, encoding="utf-8", newline="\n") as tmp:
        tmp.write(data)
    os.replace(tmp.name, dest)


def shown(table):
    """The players' table as it's printed."""
    if not table["rows"]:
        return f"No rated game counts yet in {table['season']}."
    minute_hand = table["season"] == minute.HAND_GROUP
    rows = [("#", "player", "rating", "90% range", "W", "D", "L", "tokens a turn", "ran out", "a game")]
    if minute_hand:
        rows[0] += ("s per turn",)
    for place, row in enumerate(table["rows"], 1):
        rows.append((place, row["player"], f"{row['rating']}{'?' if row['provisional'] else ''}",
                     f"{row['interval'][0]}..{row['interval'][1]}", row["wins"], row["draws"], row["losses"],
                     f"{row['tokens']:,}", f"{row['short']} of {row['turns']:,}",
                     "-" if row["dollars"] is None else f"${row['dollars']:.2f}"))
        if minute_hand:
            rows[-1] += (f"{row['seconds']:.1f}",)
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    heading = "Agents" if table["season"].endswith("-agent") else "Played by hand"
    lines = [f"{heading} against the bots of {table['against']}; a rating with a ? is provisional:"]
    if minute_hand:
        lines = ["1 Minute Reasoning Eval. A ? marks a provisional rating."]
    lines += ["  " + "  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows]
    return "\n".join(lines)


def hold(player):
    """Holds a player's lock while a run plays its games, so that two runs
    don't play the same ones. The lock goes when the process does."""
    path = play_store.live(games.PLAYS) / ".locks" / f"{player}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise BenchmarkError(f"another run is playing {player}'s rated games: {path} is locked") from None
    return handle


def halt(process):
    """Stops a game's runner and the two programs it started. On Windows the
    runner's end takes the two with it, each being in a job of its own, and
    the whole tree is stopped in case one isn't. Elsewhere the two end when
    the runner's pipes to them close: the opponent at once, the player with
    the reply it is waiting for."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run(game, stop):
    """Plays a game to its end with nothing printed: what the runner says
    goes to runner.log in the game's directory. Returns False if `stop`
    ended it first, or kept it from starting: a game on an account takes a
    while to get ready, and a run can be stopped in that time."""
    if stop.is_set():
        return False
    with open(game.directory / "runner.log", "w", encoding="utf-8") as log:
        # The runner starts where the repository's bots and configs are.
        process = subprocess.Popen(game.command, cwd=games.ROOT, env=game.env, stdout=log,
                                   stderr=subprocess.STDOUT)
        while process.poll() is None:
            if stop.wait(0.5):
                halt(process)
                return False
    return True


def spent(setup, directory):
    """What a game has cost so far, by the summary its player keeps."""
    usage = ((games.read_json(directory / "summary.json") or {}).get("totals") or {}).get("usage")
    return cost(usage, setup.prices) if usage and setup.prices else 0.0


class Enough(Exception):
    """Raised for a game that isn't to begin, nor any after it, with why."""


def plan_at(room):
    """How much of the plan is used as a room opens (`games.plan_used`)."""
    now = games.plan_used([room.limits])
    if room.spent and (now is None or now[0] < 100):
        raise BenchmarkError(f"the plan has nothing left for a game: {room.spent}")
    if now is None:
        raise BenchmarkError(f"{room.name} didn't say how much of the plan is used, which is what --max-plan goes by: "
                             "run this again to go on")
    return now


def reached(now, plan):
    """Why a run that goes by --max-plan is at its end, or None, with what
    `plan_used` gives."""
    if now and now[0] >= plan:
        return f"the plan's {now[1]} is at {now[0]:g}% used, and --max-plan is {plan:g}"


def hear(heard, records):
    """Keeps the last that a run's games were told of the plan, in `heard`:
    by the one that ended last."""
    told = [record for record in records if games.last_told(record.get("through"))]
    if told:
        heard["last"] = games.last_told(max(told, key=lambda record: record["finished"])["through"])


def title(spec):
    bot, side, seed = spec
    return f"{bot}, moving {'first' if side == 1 else 'second'}, map {seed}"


def outcome(record):
    """A finished game in a line."""
    result, void = record.get("result"), record.get("void")
    extra = f"; ${record['cost']['dollars']:.2f}" if record.get("cost") else ""
    timing = record.get("runner") or {}
    if record.get("turn_clock") and timing.get("turns") and timing.get("think_ms") is not None:
        extra = games.think_time(timing["think_ms"] / timing["turns"] / 1000) + extra
    if void:
        return f"doesn't count: {void}{extra}"
    how = "a draw" if result["drawn"] else ("won" if result["won"] else "lost") + " by " + result["reason"]
    return f"{how} in round {result['round']}{extra}"


def together(setup, specs, begin, at_once, most=None, before=0.0, say=print, plan=None):
    """Plays games several at a time, each begun by `begin(spec)`. Where that
    raises Enough, no more of them begin, and the games going play on to
    their ends. `most` is the most the run may cost, with `before` already
    spent: once it has cost more, which is looked at every LOOK seconds, the
    games still going are stopped, and none of those counts. `plan` is the
    same for games on an account, which cost nothing: they are stopped once
    this much of one of the plan's limits is used, in percent. Returns the
    games' records by spec, and why the run was stopped or began no more
    games, if that kept one from its end or its beginning."""
    stop, slots, lock = threading.Event(), threading.Semaphore(at_once), threading.Lock()
    going, done, why, enough, failed, cut, explained = {}, {}, [], [], [], [], []

    def one(spec):
        with slots:
            if stop.is_set() or enough:
                cut.append(spec)
                return
            game = None
            try:
                game = begin(spec)
                with lock:
                    going[spec] = game
                finished = run(game, stop)
                if not finished:
                    cut.append(spec)
                record = games.finish(setup, game, None if finished else why[0])
            except Enough as e:
                with lock:
                    cut.append(spec)
                    if not enough:
                        say(f"  [{datetime.now():%H:%M}] no new game begins: {e}")
                    enough.append(str(e))
                return
            except Exception as e:      # raised again below, once the other games are over
                with lock:
                    going.pop(spec, None)
                    failed.append(e)
                return
            finally:
                if game is not None:
                    game.close()
            with lock:
                del going[spec]
                done[spec] = record
                say(f"  [{datetime.now():%H:%M}] {title(spec)}: {outcome(record)}")

    def so_far():
        with lock:
            estimate = (before + sum(r["cost"]["dollars"] for r in done.values() if r.get("cost"))
                        + sum(spent(setup, game.directory) for game in going.values()))
        return setup.router.cost(estimate) if setup.router else estimate

    def used():
        """Of the plan, by the games that are going: theirs is the latest word."""
        with lock:
            directories = [game.directory for game in going.values()]
        return games.plan_used(games.last_told((games.read_json(directory / "summary.json") or {}).get("through"))
                               for directory in directories)

    def label(spec):
        bot, side, seed = spec
        return f"{bot}/{side}" + (f" on map {seed}" if len({seed for _, _, seed in specs}) > 1 else "")

    def status():
        """Says how the games going stand. A look at one takes a moment, and
        the lock isn't held for it: a game that ends meanwhile is left out."""
        with lock:
            now = sorted(going.items())
        stands = [(spec, *games.progress(setup, game)) for spec, game in now]
        used_by_now = games.used_so_far(setup, so_far(), used())
        with lock:
            still = [(spec, line, left) for spec, line, left in stands if spec in going]
            if still and not explained:
                bot, side, _ = first = still[0][0]
                explained.append(first)
                say("  How each game stands, once a minute, with the model's numbers before the bot's. "
                    f"{label(first)} is the game against {bot} in which the model moves "
                    f"{'first' if side == 1 else 'second'}.")
            if still:
                say(games.news([(f"{label(spec)} {line}", left) for spec, line, left in still], used_by_now))

    threads = [threading.Thread(target=one, args=(spec,), daemon=True) for spec in specs]
    for thread in threads:
        thread.start()
    told = looked = time.monotonic()
    try:
        while any(thread.is_alive() for thread in threads):
            time.sleep(0.1)
            if not stop.is_set() and time.monotonic() - looked >= LOOK:
                looked = time.monotonic()
                if most is not None and so_far() > most:
                    why.append(f"the run reached the ${most:g} it was allowed to cost")
                    stop.set()
                elif plan is not None:
                    full = reached(used(), plan)
                    if full:
                        why.append(full)
                        stop.set()
            if time.monotonic() - told >= games.BEAT:
                told = time.monotonic()
                status()
    except (KeyboardInterrupt, BenchmarkError) as error:
        why.append(str(error) or "the run was interrupted")
        stop.set()
        for thread in threads:
            thread.join()
        raise
    if failed:
        raise failed[0]
    return done, (why + enough)[0] if cut else None


def play_rated(args):
    """Plays the rated games a player hasn't played yet, a stage at a time."""
    if not args.model:
        raise BenchmarkError("play --rated needs --model")
    name = getattr(args, "agent", None)
    timed = args.league == minute.LEAGUE
    limits = turn_limits(bool(name), timed)
    selected = args.against if name or timed else None
    defaults = (("--against", args.against, selected), ("--seed", args.seed, 1), ("--side", args.side, 1),
                ("--rounds", args.rounds, None), ("--turn-replies", args.turn_replies, limits["replies"]),
                ("--turn-tokens", args.turn_tokens, limits["tokens"]),
                ("--turn-seconds", args.turn_seconds, limits["seconds"]), ("--notes", args.notes, limits["notes"]))
    given = [option for option, value, default in defaults if value != default]
    if given:
        raise BenchmarkError(f"every player's rated games are played the same way, so --rated doesn't take "
                             f"{', '.join(given)}")
    for option, value in (("--at-once", args.at_once), ("--max-games", args.max_games)):
        if value is not None and value < 1:
            raise BenchmarkError(f"{option}: give at least 1")
    track = args.track
    if track not in STAGES:
        raise BenchmarkError(f"rated games are played on these tracks so far: {', '.join(STAGES)}")
    by_rule = args.model == "scripted"
    provider = games.provider_of(args)
    if args.account:
        # Nothing is paid by the token there, so what bounds the run is how much of the plan is used.
        if args.max_plan is None:
            raise BenchmarkError("play --rated --account needs --max-plan: how much of the plan may be used, in "
                                 "percent, before the run begins no more games")
    elif not by_rule:
        if provider != "opencode" and not games.prices_for(args):
            raise BenchmarkError(f"rated games need prices, and there are none on file for {args.model}: give --prices")
        if args.max_cost is None:
            raise BenchmarkError("play --rated needs --max-cost: the most the whole run may cost, in dollars")
    publisher = None
    if timed:
        bots = minute.opponents(selected, matchmake=getattr(args, "matchmake", False))
        if args.publish_each:
            publisher = site() if name else minute.eval_site(args)
        profile = None if name else player_name(*rating_identity(minute.HAND_GROUP, args.model, args.effort, provider))
        season, elo = minute.BOARD, minute.ratings(bots, url=publisher.url if publisher else None, player=profile)
    else:
        season, elo = leaderboard(ROOT, track, agents=bool(name))
        bots = [selected] if selected else [bot for stage in STAGES[track] for bot in stage]
    references = tracks.load(track)["references"]
    # An LLM entry or a guest is readied as its stage comes, for each game its own. So a run gets as far as that on a
    # machine without the arena's record of the season, which can't play it and may not have its rating.
    unrated = [bot for bot in bots if bot not in elo and (selected or bot in references or as_rated(ROOT, season))]
    if unrated:
        raise BenchmarkError(f"{season} has no rating for {', '.join(unrated)}. A player's rated games are rated by "
                             f"the bots' ratings in web/{BOTS[track]}, and a guest's in "
                             f"arena/{season}/guests/ratings.json")
    setup = games.ready(args, [bot for bot in bots if bot in references], limits)
    seeds = maps(setup.track, args.maps)
    if timed:
        seeds = range(minute.FIRST_SEED, minute.FIRST_SEED + len(seeds))
    group = season + ("-agent" if name else "-hand")
    mine = rating_identity(group, args.model, setup.effort, setup.provider)
    player = agent.player_id(name) if name else player_name(*mine)
    theirs = whose(group, player)
    if theirs and theirs != mine:
        raise BenchmarkError(f"{player} is the name of {said(*theirs)} in {group}, and it would be the name of "
                             f"{said(*mine)} too: the two would be rated as one player")
    held = hold(player)
    try:
        return stages(args, setup, season, player, seeds, minute_ratings=elo if timed else None, publisher=publisher)
    finally:
        held.close()


def stages(args, setup, against, player, seeds, minute_ratings=None, publisher=None):
    agents = bool(setup.agent)
    timed = minute_ratings is not None
    # Keep the effort in filenames and replay headers, including for shared ratings.
    seat = player_name(setup.model, setup.effort, setup.provider) if timed and not agents else player
    matchmake = getattr(args, "matchmake", False)
    track, limits, season = setup.track["name"], setup.limits, against + ("-agent" if agents else "-hand")
    on_account = setup.provider in ACCOUNTS
    print(f"{player}: {args.model}" + (f" at {setup.effort} effort" if setup.effort else "") +
          (", offline agent" if agents else ", by hand")
          + (f" through {PROGRAMS[setup.provider]}" if setup.provider in PROGRAMS else "")
          + (" on the account" if on_account else "") + f", in {season}. A turn: "
          f"{limits['replies']} replies, {limits['tokens']:,} tokens, {limits['seconds']} seconds.")
    if not timed and not as_rated(ROOT, against):
        print(f"This machine hasn't the arena's record of {against}, so the bots can't be checked against the ones "
              "it rated, and the last stage, against bots that aren't in the repository, can't be played here.")
    tries, before, most = collections.Counter(), 0.0, args.max_cost
    over = 0    # how many games the run has played, whether or not they count
    # On the account: how much of the plan may be used before no more games begin, whether the games going are
    # stopped there, why no more are to begin, and how much was used as the run began and as its last game ended.
    plan, halts, enough, heard = args.max_plan if on_account else None, args.at_max_plan == "stop", None, {}
    deadline = getattr(args, "start_before", None)

    def expired():
        return deadline is not None and time.monotonic() >= deadline

    def publish():
        minute.publish(ROOT, publisher, setup.agent if agents else player, agents=agents)

    try:
        if publisher:
            publish()
        while True:
            if expired():
                print("The --hours window has ended. No more games will start.")
                break
            if matchmake:
                if over == args.max_games:
                    print(f"Finished {games.some(over, 'game')} in this run.")
                    break
                level, spec, selected_build = matchup(player, minute_ratings)
                number, due = next(i for i, group in enumerate(MINUTE_STAGES, 1) if spec[0] in group), [spec]
            elif timed and (agents or args.against):
                number, through = 1, "played both seats on all selected maps"
                due = minute.schedule(minute_ratings, played(season, player), seeds)
            else:
                number, due, through = schedule(track, played(season, player), seeds, args.against, timed=timed)
            if not due:
                print(f"{player} has no more games to play: {through}.")
                break
            if over == args.max_games:
                print(f"The run ends with {games.some(len(due), 'game')} of stage {number} still to play: it has played "
                      f"the {games.some(over, 'game')} that --max-games allows. Run this again to go on.")
                break
            specs = due if args.max_games is None else due[:args.max_games - over]
            if agents or publisher:
                # Review and publication each finish before the next game starts.
                specs = specs[:1]
            used = setup.router.cost(before, refresh=bool(over)) if setup.router else before
            if most is not None and used >= most:
                raise BenchmarkError(f"the run reached the ${most:g} it was allowed to cost, after ${used:.2f}, with "
                                     f"{games.some(len(due), 'game')} of stage {number} still to play: run this "
                                     "again to play them")
            if not enough:
                if not timed:
                    for bot in sorted({bot for bot, _, _ in specs}):
                        same_bot(setup.track, against, bot)
                if on_account and not heard:
                    # Once, before any game: what would keep every game from starting shows here, what version
                    # of the program it is, and how much of the plan was used before the run.
                    print(games.setting_up(setup), flush=True)
                    room = games.room_for(args, setup)
                    try:
                        print(games.through(room, args.model, setup.agent))
                    finally:
                        room.close()
                    now = plan_at(room)
                    heard.update(first=room.limits, last=room.limits)
                    print(f"The plan's {now[1]} is at {now[0]:g}% used." + ("" if reached(now, plan) else
                          f" At {plan:g}%, no new game begins, and the games in progress "
                          + ("are stopped and don't count." if halts else "play to their ends.")))
                if on_account:
                    enough = reached(games.plan_used([heard["last"]]), plan)
            if enough:
                left = (f"{args.max_games - over} of {args.max_games} games" if matchmake else
                        f"{games.some(len(due), 'game')} of stage {number}")
                print(f"The run ends with {left} still to play: {enough}. Run "
                      "this again with a higher --max-plan, or once the limit has reset, to go on.")
                break
            again = [spec for spec in due if tries[spec] >= TRIES]
            if again:
                where = play_store.live(games.PLAYS)
                location = where.as_posix() if where != games.PLAYS else "plays"
                raise BenchmarkError(f"{len(again)} of {player}'s games didn't count {TRIES} times running, the "
                                     f"first against {title(again[0])}: see why in {location}/, and run this again "
                                     "to go on")
            tries.update(specs)
            if matchmake:
                bot, side, seed = spec
                print(f"1 Minute game {over + 1} of {args.max_games}. {player} ({level} Elo) plays "
                      f"{bot} ({minute_ratings[bot]} Elo) as P{side} on seed {seed}.", flush=True)
            else:
                heading = "1 Minute" if timed else f"Stage {number} of {1 if args.against else len(STAGES[track])}"
                print(f"{heading}: "
                      + (f"{len(specs)} of the {len(due)} games still to play" if len(specs) < len(due)
                         else games.some(len(due), "game"))
                      + f", {min(args.at_once, len(specs))} at a time.", flush=True)

            def begin(spec, number=number):
                bot, side, seed = spec
                # Looked at again as each game begins: a stage's last games may begin hours after its first.
                code_bot = None
                if timed and bot in minute.BUILDS:
                    code_bot = selected_build if matchmake else minute.CodeBot(bot)
                if timed:
                    sha256 = code_bot.bot["sha256"] if code_bot else here(setup.track, bot)
                else:
                    sha256 = same_bot(setup.track, against, bot)
                room, other = games.room_for(args, setup), None
                try:
                    # And so is the plan, by the room's own word.
                    full = reached(plan_at(room), plan) if on_account else None
                    if full:
                        heard["last"] = room.limits     # unless a game that is going has a later word
                        raise Enough(full)
                    if bot not in setup.track["references"]:
                        other = (code_bot or Entrant(setup.track, bot)).open()
                    # The account check and opponent build can take minutes.
                    if expired():
                        raise Enough("the --hours window has ended")
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                    metadata = {"player": seat, "season": season, "stage": number, "opponent_sha256": sha256}
                    suffix = ""
                    if timed:
                        metadata.update(league=minute.LEAGUE, opponent_rating=minute_ratings[bot])
                        suffix = "-minute"
                    return games.begin(setup, bot, seed, side, max_cost=most, name=seat,
                                       play_id=f"{stamp}-{seat}-vs-{bot}-p{side}-s{seed}{suffix}",
                                       rated=metadata, room=room, other=other)
                except BaseException:
                    for container in (room, other):
                        if container is not None:
                            container.close()
                    raise

            done, stopped = together(setup, specs, begin, args.at_once, most, before,
                                     lambda text: print(text, flush=True), plan if halts else None)
            over += len(done)
            if agents and done and not timed:
                refresh(ROOT, track, agents=True)
            before += sum(r["cost"]["dollars"] for r in done.values() if r.get("cost"))
            hear(heard, done.values())
            if agents and done and not stopped:
                from .reflection import reflect
                review = reflect(args, setup, next(iter(done.values())), before, heard.get("last"))
                before += review.get("cost", {}).get("dollars", 0)
                hear(heard, [review])
            if publisher and done:
                publish()
            if stopped and not done and expired():
                break
            if stopped and not on_account:
                spent_now = setup.router.cost(before) if setup.router else before
                raise BenchmarkError(f"{stopped}, after ${spent_now:.2f}. The games that were going don't count: run "
                                     "this again with a higher --max-cost to play them")
            if stopped and any(record["void"] == stopped for record in done.values()):
                raise BenchmarkError(f"{stopped}. The games that were going don't count: run this again with a "
                                     "higher --max-plan, or once the limit has reset, to play them")
            enough = stopped
    finally:
        # Whatever ended the run, the table has the games that were played to their ends.
        table = standings(ROOT, track, agents=agents, timed=True) if timed else refresh(ROOT, track, agents=agents)
    if setup.router:
        print(f"Estimated cost of completed replies in this run: ${before:.2f}.")
    elif setup.prices:
        print(f"This run cost ${before:.2f}.")
    elif tries and games.plan_use(heard):
        print("Over this run," + games.plan_use(heard)[1:] + ".")
    print(shown(table))
    if setup.provider == "scripted":
        mine = next((row for row in standings(ROOT, track, scripted=True, agents=agents, timed=timed)["rows"]
                     if row["player"] == player), None)
        if mine:
            print(f"{player} plays by rule, so it isn't in the table. It would stand at {mine['rating']}, "
                  f"{mine['interval'][0]}..{mine['interval'][1]}, with {mine['wins']} won of "
                  f"{mine['wins'] + mine['draws'] + mine['losses']}.")
    elif timed and agents:
        print("Publish the timed games with python benchmark.py combo publish --league minute.")
    elif timed:
        print("Check local 1 Minute Reasoning Eval results with python benchmark.py play --league minute --standings.")
    elif any(row["player"] == player for row in table["rows"]):
        filename, command = (AGENT_TABLE[track], "combo publish") if agents else (TABLE[track], "play --publish")
        print(f"The table is in web/{filename}. `{command}` sends the games to the site; the table gets "
              "there when that file is committed and pushed.")


def site():
    """The site and the runner's token, as the uploads runner keeps them. It
    asks for nothing and writes nothing."""
    from . import uploads
    try:
        saved = json.loads(uploads.SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    url = (os.environ.get("BITBATH_SITE") or saved.get("site") or uploads.SITE).rstrip("/")
    token = os.environ.get("BITBATH_RUNNER_TOKEN") or (saved.get("token") if saved.get("site") == url else None)
    if not token:
        raise BenchmarkError(f"publishing needs the runner's token for {url}, and {uploads.SETTINGS} doesn't have "
                             "it: `python benchmark.py uploads` asks for it once and keeps it")
    return uploads.Site(url, token)


def public(replay, names, *, agents=False):
    """A replay as it's published: with its two players under the names the
    site has them by, and without the commands that started them, which are
    paths on this machine, or their final stderr. Agent games also keep
    all diagnostic output private, including individual turns."""
    lines = replay.split(b"\n")
    last = max(i for i, line in enumerate(lines) if line.strip())
    head, end = json.loads(lines[0]), json.loads(lines[last])
    for player, name in zip(head["players"], names):
        player.update(command="", name=name)
    end["stderr"] = ["" for _ in end.get("stderr") or ()]
    if agents:
        for i in range(1, last):
            if b'"stderr"' in lines[i] or b'"debug"' in lines[i]:
                turn = json.loads(lines[i])
                turn.pop("stderr", None)
                turn.pop("debug", None)
                lines[i] = json.dumps(turn, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    for at, record in ((0, head), (last, end)):
        lines[at] = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return b"\n".join(lines)


def publish(root, track, to=None, *, agents=False):
    """Sends the site the games of the players in the table that it doesn't
    have yet, each replay gzipped, for the players' pages."""
    from . import uploads
    table = standings(root, track, agents=agents)
    season, listed = table["season"], {row["player"] for row in table["rows"]}
    to = to or site()
    have = set(to.call("/api/runner/games?season=" + season)["names"])
    batch, size, sent = [], 0, 0

    def send():
        nonlocal batch, size, sent
        if batch:
            to.call("/api/runner/games", {"season": season, "games": batch})
            sent += len(batch)
            batch, size = [], 0

    for record in counted(season):
        player = record["rated"]["player"]
        if record["track"] != track or player not in listed or record["id"] in have:
            continue
        result, sides = record["result"], [player, record["opponent"]]
        if record["side"] == 2:
            sides.reverse()
        path = play_store.game(games.PLAYS, record["id"]) / "replay.bbr"
        replay = public(path.read_bytes(), sides, agents=agents)
        replay = base64.b64encode(gzip.compress(replay, 6, mtime=0)).decode()
        if len(replay) > uploads.MAX_REPLAY:
            print(f"{record['id']}: its replay is too big to publish")
            continue
        if len(batch) >= uploads.PUBLISH_GAMES or size + len(replay) > uploads.PUBLISH_BYTES:
            send()
        batch.append({"name": record["id"], "p1": sides[0], "p2": sides[1], "seed": record["seed"],
                      "winner": result["winner"], "round": result["round"], "reason": result["reason"],
                      "replay": replay})
        size += len(replay)
    send()
    print(f"Sent {games.some(sent, 'game')} of {season} to {to.url}." if sent
          else f"{to.url} has every game of {season} that counts.")
    return sent


def command(args):
    """`play --rated`, `--standings` and `--publish`."""
    if args.rated:
        if args.standings or args.publish:
            raise BenchmarkError("--rated plays games: give --standings or --publish on their own, afterward")
        return play_rated(args)
    track = args.track
    if track not in STAGES:
        raise BenchmarkError(f"rated games are played on these tracks so far: {', '.join(STAGES)}")
    timed = args.league == minute.LEAGUE
    if args.standings:
        table = standings(ROOT, track, timed=True) if timed else refresh(ROOT, track)
        print(shown(table))
        elo = minute.ORDER if timed else leaderboard(ROOT, track)[1]
        for record in records(table["season"]):
            why = uncounted(record)
            if not why and record["opponent"] not in elo:
                why = f"{record['opponent']} has no rating in {table['against']} on this machine"
            if why:
                print(f"  doesn't count: {record['id']}: {why}")
    if args.publish:
        if timed:
            if not args.model or args.model == "scripted":
                raise BenchmarkError("Select one player to publish with "
                                     "--model, --effort and, for an account, --account")
            identity = rating_identity(minute.HAND_GROUP, args.model, args.effort, games.provider_of(args))
            player = player_name(*identity)
            with hold(player):
                if whose(minute.HAND_GROUP, player) != identity or not played(minute.HAND_GROUP, player):
                    raise BenchmarkError(f"No 1 Minute record for {said(*identity)}")
                return minute.publish(ROOT, name=player, agents=False)
        publish(ROOT, track)
