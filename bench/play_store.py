"""Paths shared by the offline players and the local replay server."""

import os
import shutil
import sys
from pathlib import Path


def git_executable():
    """A Windows terminal opened before Git was installed can still have the old PATH."""
    if sys.platform == "win32" and not shutil.which("git.exe"):
        for key, directory in (("ProgramFiles", "Git"), ("ProgramW6432", "Git"), ("LOCALAPPDATA", "Programs/Git")):
            if base := os.environ.get(key):
                git = Path(base) / directory / "cmd" / "git.exe"
                if git.is_file():
                    return str(git)
    return "git"


def linked_plays(root):
    """An opt-in results checkout. Never silently start a new player if it goes missing."""
    link = root / ".bitbath-results"
    try:
        value = link.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return None
    results = (root / Path(value).expanduser()).resolve()
    if not value or results.is_relative_to(root) or not (results / "plays").is_dir():
        raise ValueError(f"Check {link}: expected a separate results checkout with a plays/ directory")
    return results / "plays"


ROOT = Path(__file__).resolve().parents[1]
LINKED = linked_plays(ROOT)
PLAYS = LINKED or ROOT / "plays"


def live(plays):
    """Keep working records, including settings and model calls, out of the tracked archive."""
    return plays.parent / ".local" / "plays" if plays == LINKED else plays


def records(plays):
    """Include games from other machines, counting each local game just once."""
    paths = {p.parent.name: p for p in plays.glob("*/play.json")}
    working = live(plays)
    if working != plays:
        paths.update((p.parent.name, p) for p in working.glob("*/play.json"))
    return [paths[key] for key in sorted(paths)]


def game(plays, name):
    working = live(plays) / name
    return working if (working / "play.json").is_file() else plays / name
