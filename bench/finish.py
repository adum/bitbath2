"""Starter for the agent's editable finish.py. Runs in the offline kit only.

After a handoff this program controls every turn without a model. It sees
state.json again after each order batch. Print a JSON list of orders, [] to
end a productive turn, or null to return control. During review, test and
improve this policy on your own late-game views.
"""

import json
import sys


def position(bb, view):
    """Restore the kit's pathfinding and combat helpers from the visible board."""
    bot = bb.Bot()
    bot.player = view["player"]
    rules = bot.rules = bb.Rules()
    rules.constants, rules.damage = view["rules"], view["damage"]
    rules.terrains = {k: bb.Terrain(**v) for k, v in view["terrain"].items()}
    rules.unit_types = {k: bb.UnitType(**dict(v, flags=",".join(v["flags"]))) for k, v in view["types"].items()}
    bot.map = bb.Map(rules.map_width, rules.map_height, view["rows"], rules)
    state = bot.state = bb.State(bot.player, [])
    state.round = view["round"]
    for c in view["cities"]:
        city = bb.City(c["id"], c["q"], c["r"], c["owner"])
        vars(city).update(c)
        state.cities.append(city)
    for u in view["units"]:
        unit = bb.Unit(u["id"], u["owner"], u["type"], u["q"], u["r"], u["hp"])
        vars(unit).update(u)
        state.units[unit.id] = unit
    return bot


def orders(bot, distance):
    """Close a land assault on the last enemy city. Recompute after every order."""
    state = bot.state
    targets = [c for c in state.cities if c.owner == 3 - bot.player]
    if len(targets) != 1 or any(state.enemy_at(c.hex) for c in state.my_cities()):
        return None
    goal = targets[0].hex
    field = bot.distance_field([goal], blocked=set())
    army = [u for u in state.my_units() if u.hex in field and not u.carrier]
    if not any(bot.unit_type(u).capture for u in army):
        return None

    def move(u, h):
        return f"move {u.id} to {h[0]},{h[1]}"

    choices = []
    for u in army:
        if not bot.can_act(u):
            continue
        kind = bot.unit_type(u)
        if u.hex == goal and bot.can_capture(u):
            return [f"capture {u.id}"]
        reach = [h for h in bot.reachable(u) if h in field]
        if kind.capture and goal in reach:
            return [move(u, goal)]
        if kind.carry:
            continue
        # Focus fire on the garrison. Prefer ranged damage and keep capturers healthy.
        for h in [u.hex, *reach]:
            if kind.no_move_attack and (u.moved or h != u.hex):
                continue
            for enemy in bot.targets_in_range(u, h):
                if distance(enemy.hex, goal) > 2:
                    continue
                theirs, ours = bot.predict(u, enemy, h)
                score = enemy.hp - theirs - (u.hp - ours) + 50 * (theirs == 0)
                priority = 3 if enemy.hex == goal else 1
                order = f"attack {u.id} {enemy.id}" if h == u.hex else move(u, h)
                choices.append((priority, score, h == u.hex, -field[h], order))
        for h in reach:
            if field[h] < field[u.hex] and (kind.capture or h != goal):
                choices.append((2 if kind.capture else 0, -field[h], False, u.hp, move(u, h)))
    if choices:
        return [max(choices)[-1]]
    return []


if __name__ == "__main__":
    import bitbath
    sys.stdout = sys.__stdout__
    with open("state.json", encoding="utf-8") as src:
        print(json.dumps(orders(position(bitbath, json.load(src)), bitbath.distance)))
