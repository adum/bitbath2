"""Export each homepage map's latest rated arena season."""

import json
import os
import tempfile
from pathlib import Path


def matches_games(path, expected, map_id):
    """Check the ratings against the games, including games inherited on resume."""
    count = 0
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            if json.loads(line)["config"] != map_id:
                return False
            count += 1
    return count == expected


def newest_season(root, map_id="micro"):
    """The newest season on the map with entries and ratings of all its games, as
    (its directory, its arena.json, its ratings.json), or None."""
    seasons = []
    for manifest in (root / "arena").glob("*/arena.json"):
        state = json.loads(manifest.read_text(encoding="utf-8"))
        maps = state.get("settings", {}).get("maps", [])
        if maps and all(Path(m["config"]).name == f"{map_id}.toml" for m in maps):
            seasons.append((state["updated"], manifest.parent, state))

    for updated, season, state in sorted(seasons, key=lambda item: item[:2], reverse=True):
        ratings, games = season / "ratings.json", season / "games.jsonl"
        if not ratings.is_file() or not games.is_file():
            continue
        scores = json.loads(ratings.read_text(encoding="utf-8"))
        has_entries = any(state["bots"][r["bot"]]["kind"] == "entry" for r in scores["ratings"])
        if has_entries and scores["games"] and matches_games(games, scores["games"], map_id):
            return season, state, scores
    return None


def refresh(root):
    for map_id, filename in (("islets", "islets-standings.js"), ("micro", "standings.js")):
        export_season(root, map_id, filename)


def export_season(root, map_id, filename):
    found = newest_season(root, map_id)
    if not found:
        # A fresh clone has the checked-in standings but no private arena data.
        return
    season, state, scores = found
    updated = state["updated"]

    rows = []
    for row in scores["ratings"]:
        entry = {k: row[k] for k in ("bot", "rating", "interval", "wins", "draws", "losses")}
        entry["kind"] = state["bots"][row["bot"]]["kind"]
        rows.append(entry)
    public = {"season": season.name, "date": updated[:10], "games": scores["games"], "anchor": scores["anchor"], "rows": rows}
    data = f"// Generated from {map_id.title()} arena results by bench/leaderboard.py.\n"
    data += f"const {map_id.upper()}_STANDINGS = " + json.dumps(public, indent=2, allow_nan=False) + ";\n"
    data += f'if (typeof module !== "undefined") module.exports = {map_id.upper()}_STANDINGS;\n'
    dest = root / "web" / filename
    with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False, encoding="utf-8", newline="\n") as tmp:
        tmp.write(data)
    os.replace(tmp.name, dest)


if __name__ == "__main__":
    refresh(Path(__file__).resolve().parents[1])
