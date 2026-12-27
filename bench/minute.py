"""Islets 1 Minute players. Match the public Code builds and keep their sources private."""

import base64
import gzip
import hashlib
import io
import json
import math
import os
import random
import re
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from . import agent, guests, play_store, uploads
from .entrant import Entrant
from .player import LIMITS as PLAYER_LIMITS
from .sandbox import BenchmarkError, archive_of
from .through import PROGRAMS

LEAGUE = "minute"
BOARD = "islets-minute"
GROUP = BOARD + "-agent"  # local history key, distinct from the earlier long-clock trials
LIMITS = dict(agent.LIMITS, seconds=60)
HAND_GROUP = BOARD + "-hand"
HAND_LIMITS = dict(PLAYER_LIMITS, seconds=60)
FIRST_SEED = 8411  # the opening Code games used 8401 through 8410
RUNNER_GAMES = "/api/runner/games?league=minute"
PROFILE_NAMES = json.loads(Path(__file__).with_name("minute-names.json").read_text(encoding="utf-8"))
ORDER = ("trident", "fathom", "breakwater", "deepwater", "armada", "riptide", "undertow",
         "underflow", "ripple", "brigantine", "naval", "forager", "supply")

# The revisions that earned the Code ratings. Never play an uncommitted
# experiment from the working tree under a published bot's name.
BUILDS = json.loads(Path(__file__).with_name("minute-builds.json").read_text(encoding="utf-8"))


def opponents(selected, *, matchmake=False):
    if matchmake and not selected:
        # Supply can leave an idle player on the board for all 300 rounds.
        return [bot for bot in ORDER if bot != "supply" and (bot not in BUILDS or play_store.LINKED)]
    names = selected.split(",") if selected else list(ORDER)
    if len(set(names)) != len(names) or not set(names).issubset(ORDER):
        raise BenchmarkError("Choose each 1 Minute opponent once from " + ", ".join(ORDER))
    return names


def profile_id(key):
    """Map earlier 1 Minute AGY seat IDs to their shared profiles."""
    return re.sub(r"^(gemini-4-(?:carbon|neon))-(?:low|medium|high|xhigh)-agy-hand$", r"\1-agy-hand", key)


def standings(url=None):
    """The league's players on the site, by id."""
    url = (url or os.environ.get("BITBATH_SITE") or uploads.SITE).rstrip("/")
    request = urllib.request.Request(url + "/api/arena/standings?league=minute",
                                     headers={"User-Agent": "bitbath-runner/1"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            table = json.load(response)
        players = {p["id"]: p for p in table["players"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise BenchmarkError(f"Could not read 1 Minute standings from {url}: {e}") from None
    if table.get("league") != LEAGUE or table.get("map") != "islets":
        raise BenchmarkError("Unexpected leaderboard for 1 Minute")
    return players


def ratings(names, url=None, *, player=None, players=None):
    """Snapshot the league's own opponent ratings at the start of the run."""
    players = standings(url) if players is None else players
    if players.get(player, {}).get("disabled"):
        raise BenchmarkError(f"{player} is disabled for matchmaking on the site")
    result = {}
    for name in names:
        opponent = players.get(name, {})
        value = opponent.get("rating")
        if (opponent.get("type") != ("code" if name in BUILDS else "reference") or
                not isinstance(value, (int, float)) or not math.isfinite(value)):
            raise BenchmarkError(f"No 1 Minute rating for {name}")
        result[name] = math.floor(value + 0.5)
    return result


def match(elo, level, played):
    """Favor close games and balance the seats across runs, including odd game counts."""
    gaps = {bot: abs(value - level) for bot, value in elo.items()}
    # Within 400 Elo the underdog has at least a 1 in 11 chance. At the edges
    # of the field, always include the closest available opponent.
    limit = max(400, min(gaps.values()))
    pool = [bot for bot in elo if gaps[bot] <= limit]
    # Expected information for an Elo result is proportional to p * (1 - p).
    odds = [10 ** (-gaps[bot] / 400) for bot in pool]
    bot, = random.choices(pool, weights=[q / (1 + q) ** 2 for q in odds])
    counts = {side: sum(s == side for _, s, _ in played) for side in (1, 2)}
    side = random.choice([s for s in counts if counts[s] == min(counts.values())])
    seed = FIRST_SEED
    while (bot, side, seed) in played:
        seed += 1
    return bot, side, seed


def schedule(names, done, seeds):
    # Play each opponent before returning for the reverse fixtures. An agent
    # learns between games and must never run two seats concurrently.
    return [(bot, side, seed) for seed in seeds for side in (1, 2) for bot in names
            if (bot, side, seed) not in done]


def clocks(header):
    return [p.get("turn_ms") for p in header.get("players", [])] == [60000, 60000]


def display_name(player):
    """Use short profile names. Individual replays still show the actual effort."""
    if player.get("agent"):
        return player["agent"].capitalize()
    if player.get("player") in PROFILE_NAMES:
        return PROFILE_NAMES[player["player"]]
    model = player["model"].split("/")[-1].replace("gpt-", "GPT‑", 1)
    model = re.sub(r"(\d)-(\d)(?=-|$)", r"\1.\2", model)
    title = " ".join(part[:1].upper() + part[1:] for part in model.split("-"))
    if player["provider"] == "opencode":
        title = title.replace("Deepseek", "DeepSeek").replace("Glm ", "GLM ")
        return title if player["effort"] == "high" else f"{title} · {player['effort']}"
    return " · ".join(filter(None, (title, player["effort"], PROGRAMS.get(player["provider"]))))


def public_game(record, path, binary):
    from . import rated
    sides = [record["rated"]["player"], record["opponent"]]
    names = [display_name(record), record["opponent"].capitalize()]
    if record["side"] == 2:
        sides.reverse()
        names.reverse()
    game = verified_game(path, binary, record["id"], record["seed"], sides, names, expected=record["result"])
    game[f"p{record['side']}"] = rated.rating_player(record)
    return game


def bot_timeouts(journals):
    """The model clock can send END before the referee times out. Only expose the affected turns."""
    from .play import Tail
    expired = set()
    for player, path in journals.items():
        for line in Tail(path).lines():
            try:
                turn = json.loads(line)
            except ValueError:
                continue
            if isinstance(turn, dict) and turn.get("ended") == "time" and isinstance(turn.get("round"), int):
                expired.add((player, turn["round"]))
    return expired


def verified_game(path, binary, game_id, seed, sides, names, *, expected=None, upload_side=None, expired=()):
    """Validate and replay exactly the bytes that will go on the site."""
    from . import rated
    original = path.read_bytes()
    header = json.loads(original.splitlines()[0])
    if (not clocks(header) or header.get("seed") != seed
            or [p["name"] for p in header["players"]] != sides):
        raise BenchmarkError(f"{path} has different clocks, seats or seed")
    rows = [json.loads(line) for line in rated.public(original, names, agents=True).splitlines()]
    if any(t.get("time_ms") != 60000 or t.get("bank_ms") != 0 for t in rows if t["type"] == "turn"):
        raise BenchmarkError(f"{path} has a non-league turn clock")
    for row in rows:
        row.pop("note", None)
        if row["type"] == "init":
            row["notes"] = ["", ""]
        elif row["type"] == "turn" and (row["player"], row["round"]) in expired:
            row["bot_timeout"] = True
    result = {k: (expected or rows[-1]).get(k) for k in ("winner", "round", "reason")}
    if rows[-1]["type"] != "result" or any(rows[-1].get(k) != v for k, v in result.items()):
        raise BenchmarkError(f"{path} does not match the recorded result")
    replay = b"".join(json.dumps(t, sort_keys=True, separators=(",", ":")).encode() + b"\n" for t in rows)
    with tempfile.TemporaryDirectory() as temp:
        exported = Path(temp) / "replay.bbr"
        exported.write_bytes(replay)
        check = subprocess.run([binary, "replay", exported], capture_output=True)
        if check.returncode:
            raise BenchmarkError(f"Public replay failed verification for {game_id}")
    packed = base64.b64encode(gzip.compress(replay, 9, mtime=0)).decode()
    if len(packed) > uploads.MAX_REPLAY:
        raise BenchmarkError(f"{game_id} has a replay too big to publish")
    if upload_side:
        turns = [t for t in rows if t["type"] == "turn" and t["player"] == upload_side]
        result.update(turns=len(turns), usedMs=sum(min(60000, t["used_ms"]) for t in turns))
    return dict(name=game_id, seed=seed, p1=sides[0], p2=sides[1], replay=packed, **result)


def publications(root, have, name=None, *, agents=True, current=None):
    """Pair each selected player's complete local rating with its missing public games."""
    from . import play, rated
    if not agents and not name:
        raise BenchmarkError("Select one Reasoning Eval player to publish")
    table = rated.standings(root, "islets", agents=agents, timed=True)
    rows = table["rows"]
    counted = rated.counted(table["season"])
    if current:
        known = {r["rated"].get("autoplay", r["id"]) for r in counted if rated.rating_player(r) == name} & have
        if current["type"] != "reasoning-eval" or len(known) != current["games"]:
            raise BenchmarkError(f"Check the local results for {name} before publishing. They cover "
                                 f"{len(known)} of {current['games']} games on the site.")
    for row in rows:
        if name and row.get("agent", row["player"]) != name:
            continue
        bot = row["player"]
        player = dict(id=bot, name=display_name(row), type="agent" if agents else "reasoning-eval",
                      **{k: row[k] for k in ("rating", "seconds", "deviation", "interval")})
        # Autoplay can have two private journals for one public game. Its outbox
        # alone publishes those games, with a single rating decision for both seats.
        missing = [r for r in counted if rated.rating_player(r) == bot and r["id"] not in have
                   and not r["rated"].get("autoplay")]
        if not missing:
            continue
        binary = play.runner()
        batch, size = [], 0
        for r in missing:
            path = play_store.game(play.PLAYS, r["id"]) / "replay.bbr"
            game = public_game(r, path, binary)
            if batch and (len(batch) >= uploads.PUBLISH_GAMES or size + len(game["replay"]) > uploads.PUBLISH_BYTES):
                yield dict(league=LEAGUE, players=[player], games=batch)
                batch, size = [], 0
            batch.append(game)
            size += len(game["replay"])
        yield dict(league=LEAGUE, players=[player], games=batch)


def eval_site(args):
    """Check the token before saving it or allowing the first model request."""
    def check(site):
        if not isinstance(site.call(RUNNER_GAMES).get("names"), list):
            raise BenchmarkError(f"Unexpected 1 Minute game list from {site.url}")

    return uploads.Site(*uploads.settings(args, verify=check))


def publish(root, to=None, name=None, *, agents=True):
    from . import rated
    to = to or rated.site()
    have = set(to.call(RUNNER_GAMES)["names"])
    current = None
    if not agents:
        players = to.call("/api/arena/standings?league=minute")["players"]
        current = next((p for p in players if not p.get("account") and p["id"] == name), None)
    sent = 0
    for payload in publications(root, have, name, agents=agents, current=current):
        to.call("/api/runner/games", payload)
        sent += len(payload["games"])
        if not agents:
            player, = payload["players"]
            marker = "?" if player["deviation"] > rated.EVAL_THRESHOLD else ""
            print(f"{player['name']} on {to.url} has {player['rating']}{marker} Elo (deviation {player['deviation']}).")
    print(f"Published {sent} new 1 Minute {'agent' if agents else 'Reasoning Eval'} games.")
    return sent


class CodeBot(Entrant):
    """Build a pinned submission in the same isolated container as a guest."""

    def __init__(self, name, repo=None):
        # A build is pinned by its commit, so any checkout of the results repository holds the same one.
        repo = repo or (play_store.LINKED.parent if play_store.LINKED else None)
        if not repo:
            raise BenchmarkError(f"Link the private results checkout in .bitbath-results to play {name}")
        source = BUILDS[name] + ":bots/" + name
        paths = ["Cargo.toml", "bot.toml", "src"]
        if name in ("riptide", "ripple"):
            paths.append("vendor/fathom")
        try:
            data = subprocess.check_output([play_store.git_executable(), "-C", str(repo), "archive",
                                            "--format=tar", source, *paths], stderr=subprocess.PIPE)
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                files = {f.name: tar.extractfile(f).read() for f in tar if f.isfile()}
        except FileNotFoundError:
            raise BenchmarkError(f"Git is required to load {name}. Install Git or add it to PATH.") from None
        except subprocess.CalledProcessError as e:
            detail = e.stderr.decode(errors="replace").strip()[:500] if e.stderr else f"exit {e.returncode}"
            raise BenchmarkError(f"Cannot read {source} in {repo}. Git reported {detail}") from None
        except (OSError, tarfile.TarError) as e:
            raise BenchmarkError(f"Cannot read {source} in {repo}. {e}") from None
        guests.own_workspace(files)
        self.track, self.name, self.season = "islets", name, BOARD
        self.archive = archive_of(files)
        self.bot = dict(kind="code", source=source, sha256=hashlib.sha256(self.archive).hexdigest())
        self.docker = self.command = None
        self.threads = 2
        self.run_args = () if name == "fathom" else ("--threads", str(self.threads))
        self.run_env = (f"FATHOM_THREADS={self.threads}",) if name == "fathom" else ()
