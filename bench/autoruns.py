"""Local coordination between autoplay processes sharing a results checkout."""

import re
import time
from contextlib import ExitStack, contextmanager
from itertools import count

from . import play, rated
from .sandbox import BenchmarkError


def status_path(root, slot):
    # Keep the first viewer and an already-running pre-concurrency supervisor intact.
    return root / ("status.json" if slot == 1 else f"status-{slot}.json")


def slot_key(slot):
    return "autoplay" if slot == 1 else f"autoplay-{slot}"


@contextmanager
def slot_lock():
    """The OS releases the run number on exit, even after a crash."""
    for slot in count(1):
        try:
            handle = rated.hold(slot_key(slot))
        except BenchmarkError:
            continue
        with handle:
            yield slot
        return


def busy(key):
    try:
        with rated.hold(key):
            return False
    except BenchmarkError:
        return True


def runs(root):
    """List live runs, or retain the last status of each idle number for inspection."""
    result = {}
    for path in root.glob("status*.json"):
        match = re.fullmatch(r"status(?:-([1-9]\d*))?\.json", path.name)
        if not match:
            continue
        slot = int(match[1] or 1)
        state = play.read_json(path)
        if state:
            state["running"] = state["running"] and busy(slot_key(slot))
            result[slot] = state
    return dict(sorted(result.items()))


def select(root, slot=None, *, multiple=False):
    states = runs(root)
    if slot is not None:
        if slot not in states:
            raise BenchmarkError(f"No autoplay run {slot} here. List runs with --status")
        return {slot: states[slot]}
    active = {n: s for n, s in states.items() if s["running"]}
    if len(active) > 1 and not multiple:
        choices = ", ".join(map(str, active))
        raise BenchmarkError(f"Several autoplay runs are active ({choices}). Choose one with --run NUMBER. "
                             "Use --status to see the matchups and viewer links")
    if active or not states:
        return active
    latest = max(states, key=lambda n: states[n]["updated"])
    return {latest: states[latest]}


@contextmanager
def coordinate():
    """Serialize matchmaking and rating transactions, never a game or review."""
    while True:
        try:
            handle = rated.hold("autoplay-coordinator")
            break
        except BenchmarkError:
            time.sleep(.1)
    with handle:
        yield


def reserve(stack, ids):
    """Reserve both seats, including Code and Reference, or release both."""
    with ExitStack() as pair:
        for key in sorted(ids):
            try:
                pair.enter_context(rated.hold(key))
            except BenchmarkError:
                return False
        stack.enter_context(pair.pop_all())
        return True


def legacy_state(root):
    state = play.read_json(status_path(root, 1))
    if state and "slot" not in state and state.get("running") and busy(slot_key(1)):
        return state


def legacy_players(root):
    """The original single runner only locked models and cannot see other games."""
    state = legacy_state(root)
    if not state:
        return set()
    if not (root / ("stop-" + state["run"])).exists():
        raise BenchmarkError("An older autoplay cannot see new reservations. Run python benchmark.py autoplay "
                             "--stop --run 1, then start another run while its current game finishes")
    game = state.get("watch", {}).get("game", "")
    if not game and not state.get("match"):
        return set()
    ids = game.partition("-auto-")[2].partition("-")[2].split("-vs-")
    if len(ids) != 2 or not all(ids):
        raise BenchmarkError("Cannot identify both players in the older autoplay game")
    return set(ids)
