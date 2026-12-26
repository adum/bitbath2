"""Select both seats of a new, playable Islets 1 Minute fixture."""

import itertools
import math
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import agent, claude, minute, play, rated, signin
from .sandbox import BenchmarkError


def label(name, kind):
    return f"{name} ({kind.replace('-', ' ').title()})" if kind else name


def legacy_kind(key):
    """Older local autoplay records kept player IDs but no leaderboard types."""
    if key.startswith("agent-"):
        return "agent"
    if key.endswith("-hand"):
        return "reasoning-eval"
    if key in minute.BUILDS:
        return "code"
    if key in minute.ORDER:
        return "reference"


@dataclass
class Player:
    id: str
    name: str
    kind: str
    elo: int
    deviation: int
    profile: dict | None = None

    @property
    def label(self):
        return label(self.name, self.kind)


@dataclass
class Match:
    seats: tuple
    seed: int
    meetings: int
    score: float

    @property
    def ids(self):
        return tuple(p.id for p in self.seats)

    @property
    def name(self):
        # The replay records the effort actually played. Reservations, ratings
        # and fixture history use the stable IDs in self.ids.
        a, b = (rated.player_name(p.profile["model"], p.profile["effort"], "agy")
                if p.profile and p.profile.get("provider") == "agy" else p.id for p in self.seats)
        return f"auto-{self.seed}-{a}-vs-{b}"

    def describe(self):
        a, b = self.seats
        return (f"P1 {a.label} {a.elo} vs P2 {b.label} {b.elo} on {self.seed} | "
                f"gap {abs(a.elo-b.elo)} Elo, uncertainty {a.deviation}/{b.deviation}, "
                f"{self.meetings} prior meeting{'s' if self.meetings != 1 else ''}")


def standings(site):
    board = site.call("/api/arena/standings?league=minute")
    if board.get("map") != "islets" or board.get("league") != minute.LEAGUE:
        raise BenchmarkError("Expected the Islets 1 Minute leaderboard")
    return {p["id"]: p for p in board["players"] if not p.get("account")}


def preferred_id(board, name):
    """Resolve the preference before filtering out disabled or busy players."""
    key = name.strip().casefold()
    if key in board:
        return key
    matches = [bot for bot, row in board.items() if row["name"].casefold() == key]
    if not matches:
        raise BenchmarkError(f"Unknown --prefer player {name!r}. Use a 1 Minute bot name or ID")
    if len(matches) > 1:
        raise BenchmarkError(f"Ambiguous --prefer player {name!r}. Use one of: " + ", ".join(matches))
    return matches[0]


def history(site):
    """Newest first. Get seats from the feed, never by splitting names on dashes."""
    result = {}
    for offset in itertools.count(0, 50):
        page = site.call(f"/api/arena/games?map=islets&league=minute&filter=all&limit=50&offset={offset}")
        for game in page["games"]:
            if game["replay"].startswith(f"/api/arena/replays/{minute.BOARD}/"):
                a, b = game["seats"]
                result[game["replay"].split("/")[-1]] = a["id"], b["id"], game["seed"]
        if not page["games"] or offset + len(page["games"]) >= page["total"]:
            return result


def profiles(records):
    """Only local, account-backed identities. Never ask for a login or use a metered key."""
    available = {"codex": (Path.home() / ".codex" / "auth.json").is_file(),
                 "claude-code": bool(play.provider_key(claude.TOKEN)), "agy": signin.saved().is_file()}
    found = {}
    for path in (play.PLAYS / "agents").glob("*/profile.json"):
        name = path.parent.name
        p = play.read_json(path) or {}
        if (re.fullmatch(r"[a-z][a-z0-9-]{0,23}", name) and p.get("account") is True
                and available.get(p.get("provider")) and p.get("model") and p["model"] != "scripted"
                and p.get("effort") and (path.parent / "workspace.json").is_file()):
            found[agent.player_id(name)] = dict(agent=name, model=p["model"], effort=p["effort"],
                                                provider=p["provider"])
    # Use the latest rated effort as a fallback when the site has no preference.
    for record in records:
        if record["rated"]["season"] == minute.HAND_GROUP and available.get(record["provider"]):
            found[rated.rating_player(record)] = dict(agent=None, model=record["model"], effort=record["effort"],
                                                       provider=record["provider"])
    return found


def players(board, models, builds):
    for key, row in board.items():
        if row.get("disabled"):
            continue
        kind = row["type"]
        if kind == "reference":
            if key not in minute.ORDER or key in minute.BUILDS or key == "supply":
                continue
        elif kind == "code":
            if key not in builds:
                continue
        elif key not in models or kind != ("agent" if models[key]["agent"] else "reasoning-eval"):
            continue
        value = row.get("rating")
        if isinstance(value, (int, float)) and math.isfinite(value):
            profile = models.get(key)
            if profile and kind == "reasoning-eval" and row.get("autoplayEffort"):
                profile = dict(profile, effort=row["autoplayEffort"])
            yield Player(key, row["name"], kind, math.floor(value + .5),
                         0 if kind == "reference" else row.get("deviation") or 150, profile)


def fixtures(online, records):
    # Skip even an unpublished rated seat. This run must never upload another run's backlog.
    seen = set(online.values())
    for r in records:
        a, b = rated.rating_player(r), r["opponent"]
        if r["side"] == 2:
            a, b = b, a
        seen.add((a, b, r["seed"]))
    return seen


def choices(pool, online, seen, *, prefer=None):
    """Rank the preferred player's games first, preserving normal scores and fallbacks."""
    pool = list(pool)
    lead = max((p.elo for p in pool), default=0)
    balance = Counter()
    maps = defaultdict(set)
    used = set()
    for a, b, seed in seen:
        balance[a] += 1
        balance[b] -= 1
        maps[a, b].add(seed)
        used.add(seed)
    recent = list(online.values())[:8]
    activity = Counter(p for a, b, _ in recent for p in (a, b))
    matches = []
    for a, b in itertools.combinations(pool, 2):
        if a.kind == b.kind == "reference":
            continue
        x, y = a.id, b.id
        forward, reverse = maps[x, y], maps[y, x]
        # A map played in just one direction still needs the opposite seats.
        # Older schedules can have several such maps. Finish those in seed order.
        pending = forward ^ reverse
        if pending:
            seed = min(pending)
            swap = seed in forward
        else:
            seed = random.randrange(1, 2**31)
            while seed in used:
                seed = random.randrange(1, 2**31)
            used.add(seed)
            swap = balance[x] > balance[y] or (balance[x] == balance[y] and random.choice((False, True)))
        if swap:
            a, b = b, a
        count = len(forward) + len(reverse)
        # p(1-p) measures how informative a result is. Cap provisional uncertainty
        # so that a single newcomer cannot monopolize the whole schedule.
        q = 10 ** (-abs(a.elo - b.elo) / 400)
        uncertainty = sum(min(180, p.deviation) for p in (a, b))
        # Give close contests at the top of the table extra weight.
        stakes = 1 + 3 * max(0, 1 - (lead - min(a.elo, b.elo)) / 600)
        score = q / (1 + q) ** 2 * uncertainty * stakes / math.sqrt(1 + count)
        score /= 1 + .25 * (activity[x] + activity[y])
        if any({x, y} == {l, r} for l, r, _ in recent[:3]):
            score *= .15
        matches.append(Match((a, b), seed, count, score))
    return sorted(matches, key=lambda m: (prefer in m.ids, m.score), reverse=True)
