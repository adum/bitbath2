"""A sealed entry's games in the league that its track is for.

A track can be for one of the site's leagues (tracks.py). Its entries play in
no arena: `league` plays one of them in that league instead, as the uploads
runner plays an uploaded program there (minute_uploads.py). The entry meets
each of the league's reference bots and each of its pinned Code builds on a
map, once from each side, on the league's clock. It runs as any program that
a model wrote runs: in a container of its own track's image, with no network,
made for one game.

The games are kept with the entry, under league/, and its rating is the
estimate that the league makes of a player from results like these
(rated.rating), against each opponent's rating on the site when the games
began. Nothing here is sent to the site.
"""

import hashlib
import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import minute, minute_uploads, play, play_store, rated, tracks, uploads
from .entrant import Entrant
from .run import ENTRIES
from .sandbox import BenchmarkError

SEEDS = 1


class EntryBot(Entrant):
    """A sealed entry, and the container that it plays one league game in."""

    def __init__(self, record, archive):
        self.track, self.name, self.season = record["track"], record["name"], minute.BOARD
        self.archive = archive
        self.bot = dict(kind="entry", source=record["id"], sha256=hashlib.sha256(archive).hexdigest())
        self.docker = self.command = None
        self.about = {}


def sealed(entry):
    """An entry's record and its submission, if it is one that plays in a
    league: sealed, and built on a track that is for one."""
    directory = ENTRIES / entry
    try:
        record = json.loads((directory / "entry.json").read_text(encoding="utf-8"))
    except OSError:
        raise BenchmarkError(f"no entry {entry} in {ENTRIES}") from None
    track = tracks.load(record.get("track", tracks.FIRST))
    if track.get("league") != minute.LEAGUE:
        raise BenchmarkError(f"{entry} was built on the {track['name']} track, whose entries play in an arena: "
                             "`python benchmark.py arena` plays them")
    if not record.get("sealed"):
        raise BenchmarkError(f"{entry} isn't sealed: only a finished entry that passed its check plays in the league")
    try:
        archive = (directory / "submission.tar").read_bytes()
    except OSError:
        raise BenchmarkError(f"{entry}'s submission isn't on this machine: there's no submission.tar in {directory}") from None
    if hashlib.sha256(archive).hexdigest() != record.get("submission_sha256"):
        raise BenchmarkError(f"{directory / 'submission.tar'} isn't the submission that was sealed")
    return record, archive


def title(record):
    """What an entry is called in a replay: its model, its effort, and the
    time it had."""
    # The model's name as the league's other players have theirs (minute.display_name).
    model = record["model"].split("/")[-1].replace("gpt-", "GPT\u2011", 1)
    model = re.sub(r"(\d)-(\d)(?=-|$)", r"\1.\2", model)
    name = " ".join(part[:1].upper() + part[1:] for part in model.split("-"))
    hours = record["conditions"]["hours"]
    time = f"{hours:g}h" if hours >= 1 else f"{round(hours * 60)}m"
    return " \u00b7 ".join(filter(None, (name, record.get("effort"), time)))


def say(text):
    """Prints a line, with what the terminal can't show replaced: a name can
    hold a character that a Windows pipe has no code for."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, errors="replace").decode(encoding), flush=True)


def played(directory):
    """The entry's league games so far, in the order they were played."""
    games = []
    for path in sorted((directory / "league").glob("*.json")):
        if path.name != "rating.json":
            games.append(json.loads(path.read_text(encoding="utf-8")))
    return sorted(games, key=lambda game: game["finished"])


def points(game):
    """What the entry took from a game: 1 for a win, a half for a draw."""
    return 1 if game["winner"] == game["side"] else 0 if game["winner"] else 0.5


def standing(record, games):
    """An entry's rating in the league from its games, with what it rests on."""
    if not games:
        return None
    result = rated.rating([(game["elo"], points(game)) for game in games], provisional_threshold=rated.EVAL_THRESHOLD)
    turns, used = sum(game["turns"] for game in games), sum(game["usedMs"] for game in games)
    against = {}
    for game in games:
        row = against.setdefault(game["opponent"], {"elo": game["elo"], "won": 0, "drawn": 0, "lost": 0})
        row[{1: "won", 0.5: "drawn", 0: "lost"}[points(game)]] += 1
    return dict(result, id=record["name"], name=title(record), type="coding-eval", league=minute.LEAGUE,
                games=len(games), seconds=round(used / turns / 1000, 1) if turns else None, against=against)


def table(rating, left_out=()):
    """The entry's standing, in words and a table."""
    lines = [f"  {'opponent':<12}{'rating':>7}{'won':>6}{'drawn':>7}{'lost':>6}"]
    for name, row in sorted(rating["against"].items(), key=lambda item: -item[1]["elo"]):
        lines.append(f"  {name:<12}{row['elo']:>7}{row['won']:>6}{row['drawn']:>7}{row['lost']:>6}")
    low, high = rating["interval"]
    pace = f", {rating['seconds']:g} seconds a turn on average" if rating["seconds"] is not None else ""
    lines.append(f"\n{rating['name']}: {rating['rating']}{'?' if rating['provisional'] else ''} in the 1 Minute league "
                 f"(90% range {low} to {high}), from {rating['games']} game{'s' * (rating['games'] != 1)}{pace}.")
    if left_out:
        lines.append(f"It hasn't played {', '.join(left_out)}, so this isn't its rating against the league's whole field.")
    return "\n".join(lines)


def outcome(game):
    """How a game went for the entry, in a few words."""
    took = {1: "won", 0.5: "drew", 0: "lost"}[points(game)]
    pace = f", {game['usedMs'] / game['turns'] / 1000:.1f} s a turn" if game["turns"] else ""
    return f"{took} against {game['opponent'].capitalize()} by {game['reason']} in round {game['round']}{pace}"


def league(args):
    """Plays the league games that an entry hasn't played yet, and says where it stands."""
    record, archive = sealed(args.entry)
    directory = ENTRIES / record["id"]
    names = minute.opponents(args.against)
    left_out = [name for name in names if name in minute.BUILDS and not play_store.LINKED]
    if left_out and not args.standings:
        say(f"Left out: {', '.join(left_out)}. They are kept in the private results checkout, and this checkout "
            "isn't linked to one (.bitbath-results).")
    names = [name for name in names if name not in left_out]
    games = played(directory)
    done = {(game["opponent"], game["side"], game["seed"]) for game in games}
    seeds = range(minute.FIRST_SEED, minute.FIRST_SEED + args.seeds)
    fixtures = [] if args.standings else minute.schedule(names, done, seeds)
    if fixtures:
        elo = minute.ratings(sorted({bot for bot, _, _ in fixtures}), url=args.site)
        binary = play.runner()
        # A reference bot that has to be built is built here, once, and not by two games at the same time.
        for name in sorted({bot for bot, _, _ in fixtures} - set(minute.BUILDS)):
            play.opponent(tracks.load(uploads.TRACK), name)
        lock, count = threading.Lock(), len(done)
        (directory / "league").mkdir(exist_ok=True)
        say(f"{record['name']} in the 1 Minute league: {len(fixtures)} game{'s' * (len(fixtures) != 1)} to play, "
            f"{len(done)} already played, {args.jobs} at a time. A game lasts as long as its bots think.")

        def one(fixture):
            nonlocal count
            other, side, seed = fixture
            game_id = f"eval-{record['id']}-{other}-{side}-{seed}"
            # A container is made for one game, so each game has a bot of its own to open.
            game = minute_uploads.match(binary, EntryBot(record, archive), title(record), other, side, seed, game_id)
            game.update(opponent=other, side=side, elo=elo[other],
                        finished=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            with lock:
                staged = directory / "league" / (game_id + ".tmp")
                staged.write_text(json.dumps(game), encoding="utf-8")
                staged.replace(staged.with_suffix(".json"))
                count += 1
                say(f"[{datetime.now():%H:%M:%S}] game {count} of {len(done) + len(fixtures)}: {outcome(game)}")

        # Every game is played to its end, and one that fails doesn't stop the others.
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            failed = [error for error in pool.map(lambda fixture: attempt(one, fixture), fixtures) if error]
        games = played(directory)
        if failed:
            say(f"{len(failed)} game{'s' * (len(failed) != 1)} couldn't be played. Run the command again to play "
                f"{'them' if len(failed) != 1 else 'it'}. The first: {failed[0]}")
    rating = standing(record, games)
    if not rating:
        say(f"{record['name']} has played no league game yet.")
        return None
    (directory / "league" / "rating.json").write_text(json.dumps(rating, indent=2) + "\n", encoding="utf-8",
                                                      newline="\n")
    missing = [name for name in minute.ORDER if name not in rating["against"]]
    say(table(rating, missing))
    return rating


def attempt(one, fixture):
    """Plays one game, and returns what stopped it or None."""
    try:
        one(fixture)
    except (BenchmarkError, ValueError) as error:
        return f"against {fixture[0]}: {error}"
    return None
