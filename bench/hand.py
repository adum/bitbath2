"""A game as a player who gives its orders by hand sees it (SPEC §5, mode 1):
what it's told about the rules and the map, each turn's report, the
questions it can ask about the board, and the orders it can give.
`player.py` puts a model in the player's place. Nothing here knows about
models.

All of it is made from the game's own init and turn messages, through the
Python kit, so the numbers and the arithmetic are the engine's. The
questions are the play page's aids in words: where a unit can go, what an
attack would do, what stands where. They show nothing a player can't see.
"""

import importlib.util
import re
import sys
import time
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The most orders one call may give, and how far `look` reaches.
ORDERS_MAX = 60
LOOK_MAX = 3


def load_kit():
    """The Python kit. It points stdout at stderr when it loads, for bots,
    which mustn't happen to whatever imports this module."""
    out = sys.stdout
    try:
        spec = importlib.util.spec_from_file_location("bitbath_kit", ROOT / "kits" / "python" / "bitbath.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.stdout = out
    return module


bb = load_kit()

RULES = """\
You are playing Bitbath, a turn-based strategy game for two players on a map of hexes. You are player {me}, and \
the enemy is player {enemy}. You give every order yourself, a turn at a time, with the tools described at the end.

== Winning ==
A player who owns no city loses at once. If nobody has lost when round {round_limit} ends, the player with more \
cities wins. With equal cities the bigger army wins: each unit counts its cost times the share of its HP it has \
left, and the bread a player holds counts too. Equal on both is a draw.

== Hexes and terrain ==
A hex is named (q, r). r is its row: 0 at the north edge, growing southward. q grows eastward along a row. The six \
hexes next to (q, r) are: east (q+1, r), west (q-1, r), northeast (q+1, r-1), northwest (q, r-1), southeast \
(q, r+1), southwest (q-1, r+1). The distance between two hexes is (|dq| + |dr| + |dq + dr|) / 2.

The terrain never changes, and both players know all of it from the start.

{terrain_table}

Move cost is what entering the hex costs a land unit, and ship cost what it costs a ship: "-" means that kind of \
unit can't enter. Defense is the share of damage the terrain takes off a unit standing on it. A unit on terrain \
with a vision bonus sees that much farther. A hex that conceals is seen only from that many hexes closer than \
usual, though always from the hex next to it.

== Units ==
{unit_table}

Cost is in bread. Range is how far away a unit can attack: 1 is the hex next to it.
{abilities}

Base damage, attacker down the side and defender along the top: the HP a full-strength attacker takes off a \
defender standing on terrain with no defense. 0 means that unit can't attack the other at all, or strike back at it.

{damage_table}

== Your turn ==
You and the enemy take turns. A round is one turn each, and player 1 moves first. When your turn starts, these \
happen in order:
1. Wheat and bread. At the start of player 1's turn, every site grows its wheat. Then each of your cities makes \
{city_bread} bread, unless an enemy unit stands on it or next to it.
2. Eating. Each of your units eats the rations its last turn cost: {eat_base}, plus {eat_move} if it changed \
hexes, plus {eat_attack} if it attacked. Then it refills, up to the {ration_max} rations a unit carries, from \
your cities, and your wagons that carry bread, on its hex or next to it, at {ration_cost} bread a ration. A unit \
that can't pay for what it ate is left with no rations and starves: it loses {starve_hp} HP, and can die of it.
3. Healing. Your units standing on your own cities heal {city_heal} HP, and so do your ships next to your cities. \
A unit that starved this turn doesn't heal.
4. A city loses its capture progress if the player capturing it has no unit left on it.
5. Your units get their move points (MP) back, and their one action for the turn.
Then you give orders. Each takes effect at once. Units you give no orders stay where they are.{turn_end}

== Orders ==
Move. Entering a hex costs its move cost in MP. A unit can pass through hexes that hold your own units, but must \
end on a hex holding fewer than {stack_limit} of them. It can't enter a hex with an enemy unit on it. When it \
enters a hex next to an enemy unit that has a zone of control, its move ends there, unless it's a skirmisher. \
Leaving such a hex costs nothing extra. A unit can't move after it has attacked or captured. An enemy you \
couldn't see can cut a move short: the unit stops, and you're told what it found.

Attack. A unit attacks one enemy unit that you can see and that is within its range. Other units on that hex \
aren't involved. The attack is the unit's action for the turn and ends its movement, so a unit that is to move \
and attack moves first. The defender loses
    base damage x (attacker's HP / attacker's full HP) x (100 - defender's defense) / 100
HP, rounded down and at least 1. A defender's defense is its terrain's, plus {fortify_pct} for each level it has \
dug in, and 100 at most. A defender that survives strikes back at once, by the same sum with the HP it has left, \
if the attacker is within its own range and its base damage against the attacker isn't 0. The attacker doesn't \
move into the hex.

Capture. A unit that can capture, standing on a city that isn't yours, uses its action to add its current HP to \
your capture progress on that city. Several units can add to it in one turn. When the progress reaches \
{capture_points}, the city is yours, with all the bread in it. The progress is lost if a turn, yours or the \
enemy's, starts with none of your units on the city. {capture_when}

Build. One of your cities, with no enemy unit on it and fewer than {stack_limit} of your units, can build one unit \
a turn, paid for with bread from that city's own stock. It can't build on the turn you capture it. The new unit \
appears on the city, and can't move or act until your next turn.

Digging in. A unit that can fortify gains a level at the end of each turn of yours in which it didn't move, \
attack or capture, up to {fortify_max} levels. Moving loses them.

== Wheat and bread ==
There is no money. Sites grow wheat, wagons carry it to cities, and cities turn it into bread, which pays for \
units and feeds them.

Sites. Each site grows its own amount of wheat a round, and piles it up to its cap. A site has no owner and can't \
be captured. Either player's wagon standing on it can load what's piled there, and a unit standing on a site \
keeps the other player's units off it.

Cities. Each city keeps its own stock of bread. Wheat unloaded into your city becomes bread at once, one for one.

Wagons. A wagon carries up to {cargo_max} goods, wheat and bread together. On a site it loads wheat. On your own \
city it loads bread from the city, or unloads into it. It can load and unload as often as you like in a turn, \
but it can't move afterward in that turn. So a wagon can drive into a city, unload, and take bread on, all in one \
turn, but it takes one turn to load at a site and another to deliver. A wagon carrying bread feeds your units on \
its hex and next to it. A wagon that is destroyed loses its cargo.

Rations. Away from your cities and wagons, a unit lives on the rations it carries. A full unit can hold still for \
{still_turns} turns, or move for {move_turns}. An army that goes far needs bread to follow it, or a city to take.

== Ships ==
Land units can't enter water, and ships can't enter anything else. A city next to water is a port, and only a \
port can build ships: a new ship appears on the water next to its port. Ships never enter a city, but a ship next \
to one of your cities heals there and refills its rations from it.

Transports carry up to {passengers_max} land units, wagons included. A land unit boards by moving onto the hex \
of one of your transports, as the last step of its move, which costs 1 MP. Aboard, it travels with the transport. \
It can't attack, capture, load or unload, and it can't be attacked, but it still sees and still eats. It lands \
by moving one step onto land next to the transport, which can be a city. It can land after its transport has \
moved in the same turn, and after landing it can still attack or capture. A unit can't board and land in the \
same turn. When a transport is destroyed, everything aboard is lost with it.

Zones of control reach across the shore, both ways.

== What you can see ==
You always see your own units. You see enemy units only on hexes that one of your units or cities sees: a unit \
sees as far as its vision, plus its hex's vision bonus, and a city sees {city_vision} hexes. What you're shown of \
an enemy unit in view is all true: its HP, rations, cargo and passengers. Who owns each city is always known. A \
city's bread and capture progress, and the wheat piled at a site, are known only while that hex is in view. When it \
comes into view during your turn, you learn them as your next turn starts, if it is still in view then. Enemy units \
out of view could be anywhere, and they move on the enemy's turn.
"""

HOW = """\
== How you play ==
At the start of each of your turns you get a report: what happened since your last turn, your cities and units, \
and the enemy units in view. Then you act by calling tools. You can call several in one reply.
- orders gives orders. They are carried out at once, in the order you give them, and you get each one's result.
- reach, route, forecast and look answer questions about the board. They change nothing in the game.
- end_turn ends your turn.
Every reply must call at least one tool. Nobody reads text outside tool calls.

Each turn you have at most {calls} replies, and about {tokens} tokens of thinking and output across them. When \
either runs out, your turn ends there, and the orders you've given stand. So give your orders early, several to a \
call, and ask a question only when the answer would change what you do.
"""

MEMORY = """\
You don't remember earlier turns. Each report carries the notes you gave to end_turn the turn before, and the \
orders you gave then. Nothing else of your thinking is kept. Use the notes for your plan, what each unit is in \
the middle of, and what you've learned about the enemy. They can be up to {notes} characters.
"""


def at(h):
    return "(%d,%d)" % (h[0], h[1])


def a(noun):
    return ("an " if noun[0] in "aeiou" else "a ") + noun


def table(rows):
    """Rows of cells as lines, with each column as wide as its widest cell."""
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows)


def tool(name, description, properties):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(properties),
                           "additionalProperties": False}}


def tools(notes_max, auto_capture=True):
    """The tools a player has, as JSON schemas. Every property is required,
    and one that can be left out takes null, as strict function calling
    wants."""
    def number(description):
        return {"type": "integer", "description": description}

    return [
        tool("orders",
             "Gives orders to your units and cities. They are carried out at once, in the order given, and each "
             "gets a result. One order per string:\n"
             "  move <unit> to <q>,<r>    to that hex, or as far toward it as the unit can get this turn. A land "
             "unit boards a transport of yours by moving onto its hex, and a unit aboard lands by moving onto land "
             "next to its transport.\n"
             "  attack <unit> <enemy unit>\n"
             "  capture <unit>            the unit must be standing on a city that isn't yours" + (
                 ". You can leave this order out: such a unit captures anyway as your turn ends, and the order "
                 "only makes it happen at once\n" if auto_capture else "\n") +
             "  build <city> <type>       the type is a unit's code or name, such as I or infantry\n"
             "  load <wagon> [amount]     wheat from the site, or bread from your city, that the wagon stands on\n"
             "  unload <wagon> [amount]   into your city that the wagon stands on\n"
             "Units, cities and enemies are named by their id numbers.",
             {"orders": {"type": "array", "items": {"type": "string"},
                         "description": "The orders, in the order to carry them out."}}),
        tool("end_turn",
             "Ends your turn. Give your orders before you call it.",
             {"notes": {"type": "string",
                        "description": f"What you want to remember next turn, up to {notes_max} characters: your "
                                       "plan, what each unit is in the middle of, what you've learned about the "
                                       "enemy. It replaces the notes you gave last turn."}}),
        tool("reach",
             "Where one of your units can end a move this turn, which enemy units it can attack from where it "
             "stands, and which it could attack after moving. Each hex is followed by its terrain's map "
             "character, and * marks a hex next to an enemy unit in view.",
             {"unit": number("The unit's id.")}),
        tool("route",
             "How one of your units would travel to a hex that may be more than a turn away: how much movement "
             "it takes, about how many turns, and how far it gets this turn. Land units are routed over land and "
             "ships over water.",
             {"unit": number("The unit's id."), "q": number("The hex's q."), "r": number("The hex's r.")}),
        tool("forecast",
             "What an attack by one of your units on an enemy unit in view would do: the HP each would be left "
             "with.",
             {"attacker": number("Your unit's id."), "target": number("The enemy unit's id."),
              "from_q": {"type": ["integer", "null"],
                         "description": "To ask about attacking from another hex, after a move there: its q. "
                                        "Otherwise null."},
              "from_r": {"type": ["integer", "null"], "description": "That hex's r, or null."}}),
        tool("look",
             "What is on a hex and around it: the terrain, cities, sites, the units you can see, and whether "
             "each hex is in view right now.",
             {"q": number("The hex's q."), "r": number("The hex's r."),
              "radius": number(f"How many hexes around it to show, 0 to {LOOK_MAX}.")}),
    ]


class Hand(bb.Bot):
    """One side of a game: the kit's view of it, kept up to date as orders
    run, with the texts a player reads and the tools it uses. `read` returns
    the referee's next line and raises the kit's GameOver when there is none,
    and `write` sends a line."""

    def __init__(self, read, write):
        self.read, self.write = read, write
        self.state = None
        self.over = None        # (winner, reason), once the referee says so
        self.won = False        # the enemy's last city was just taken: the game is ending
        self.known = set()      # the hexes whose city's bread, or site's wheat, the player has been told this turn
        self.revealed = []      # enemy units that the order being carried out brought into view
        self.before = {}        # my units as my last turn ended: id -> (type code, hex)
        self.took = []          # what my last turn's end captured with no order, in words
        self.given = []         # this turn's orders: (the order as written, its result)
        self.sent = 0           # orders that went to the referee, all game
        self.refused = 0        # orders refused, here or by the referee, all game
        self.partial = False    # the most recent order stopped part-way
        self._turn_start = time.monotonic()
        self.clock = None

    # The protocol, through the kit.

    def _send(self, line):
        if self.clock:
            return self.clock.send(line)
        self.write(line)

    def _order(self, line):
        """Sends an order and reads its reply, noting what it reveals. The
        kit's own stops sending when a bot's clock runs low. For timed
        play, _send checks the shared deadline before each order."""
        self.revealed = []
        self._send(line)
        self.sent += 1
        while True:
            reply = self.read()
            kind = reply.split(None, 1)[0] if reply.strip() else ""
            if kind == "SEE":
                unit = bb._unit(reply.split())
                self.state.units[unit.id] = unit
                self.revealed.append(unit)
            elif kind in ("OK", "PART", "ERR"):
                self.partial = kind == "PART"
                return bb.Reply(reply)
            elif kind == "GAMEOVER":
                self.finish(reply)
                raise bb.GameOver()

    def start(self):
        """Reads the init message."""
        bb._parse_init(self, self.read)
        self.enemy = 3 - self.player
        self.lands, self.land_of = self.landmasses()

    def begin_turn(self, first):
        """Reads a turn's state, given its first line."""
        self._turn_start = time.monotonic()
        self.state = bb._parse_turn(self, first, self.read)
        # The message has the bread, capture progress and wheat of what is in view now, and 0 for the rest. An order
        # that brings a city or a site into view tells none of that, so the kit's 0 stays, and isn't to be believed.
        self.known = self.visible()
        self.given = []

    def end_turn(self):
        self.before = {u.id: (u.type, u.hex) for u in self.state.my_units()}
        self.took = self.turn_end_captures()
        self._send("END %d" % self.state.round)

    def turn_end_captures(self):
        """What ending the turn now captures with no order (SPEC §3.5), in
        words. It is the engine's rule, applied to this side's own units and
        the cities under them, all of which it knows exactly: each unit that
        could still be ordered to capture does, in id order. It changes
        nothing here."""
        if not self.rules.auto_capture or self.won:
            return []
        out, points = [], self.rules.constants["capture_points"]
        taken = set()       # the cities these captures take
        progress = {}       # city id -> this side's capture points on it, as they add up
        left = sum(c.owner == self.enemy for c in self.state.cities)
        for unit in sorted(self.state.my_units(), key=lambda u: u.id):
            city = self.state.city_at(unit.hex)
            if not self.can_capture(unit) or city.id in taken:
                continue
            had = progress.get(city.id, city.progress if city.capturer == self.player else 0)
            progress[city.id] = had + unit.hp
            if progress[city.id] < points:
                out.append(f"{self.name(unit)} captured at city {city.id}, which now has {progress[city.id]} of the "
                           f"{points} capture points it takes")
                continue
            taken.add(city.id)
            out.append(f"{self.name(unit)} captured city {city.id}, with the bread in it")
            if city.owner == self.enemy:
                left -= 1
                if left == 0:
                    break       # the enemy's last city: the game is over
        return out

    def finish(self, line):
        tokens = line.split()
        self.over = (int(tokens[1]), tokens[2] if len(tokens) > 2 else "")

    # Names.

    def kind(self, code):
        return self.rules.unit_types[code].name

    def name(self, unit):
        """"infantry 3" for one of mine, "enemy galley 31" for one of theirs."""
        mine = unit.owner == self.player
        return ("%s %d" if mine else "enemy %s %d") % (self.kind(unit.type), unit.id)

    def owner(self, player):
        return "yours" if player == self.player else "the enemy's" if player else "neutral"

    def place(self, h):
        """A hex with its terrain's map character."""
        return at(h) + self.map.terrain(h).ch

    def mine(self, unit_id):
        unit = self.state.units.get(unit_id)
        return unit if unit is not None and unit.owner == self.player else None

    def foe(self, unit_id):
        unit = self.state.units.get(unit_id)
        return unit if unit is not None and unit.owner != self.player else None

    # What is where.

    def landmasses(self):
        """The map's pieces of land, the one with my home first and the
        enemy's second, and which piece each land hex belongs to."""
        seen, lands = set(), []
        for start in self.map.hexes():
            if start in seen or not self.map.passable(start):
                continue
            land, queue = {start}, deque([start])
            while queue:
                for n in bb.neighbors(queue.popleft()):
                    if n not in land and self.map.passable(n):
                        land.add(n)
                        queue.append(n)
            seen |= land
            lands.append(land)
        homes = {owner: h for _, h, owner in self.map.cities if owner}

        def rank(land):
            return (homes.get(self.player) not in land, homes.get(3 - self.player) not in land, -len(land), min(land))

        lands.sort(key=rank)
        return lands, {h: i for i, land in enumerate(lands) for h in land}

    def land_name(self, h):
        index = self.land_of.get(h)
        return None if index is None else "landmass " + chr(ord("A") + index)

    def visible(self):
        """The hexes in view now."""
        seen = set()
        for unit in self.state.my_units():
            seen.update(self.unit_sight(unit))
        for city in self.state.my_cities():
            seen.update(self.map.sight(city.hex, self.rules.city_vision))
        return seen

    def guarded(self):
        """Hexes next to an enemy unit in view that isn't aboard a transport."""
        out = set()
        for enemy in self.state.enemy_units():
            if not enemy.carrier:
                out.update(bb.neighbors(enemy.hex))
        return out

    def fights(self, code):
        """Whether a unit type can attack anything."""
        return any(self.rules.damage.get(code, {}).values())

    # What a player is told once: the rules, and this game's map.

    memory = MEMORY

    def tools(self, notes):
        return tools(notes, self.rules.auto_capture)

    def rules_and_map(self):
        fields = dict(self.rules.constants)
        auto = self.rules.auto_capture
        fields.update(me=self.player, enemy=self.enemy, terrain_table=self.terrain_table(),
                      turn_end=" When you end your turn, your units left on cities they can capture do so: see "
                               "Capture below." if auto else "",
                      capture_when="A capture needs no order: when your turn ends, each of your units that still "
                                   "has its action and stands on such a city captures, lowest id first, until the "
                                   "city is yours. The capture order does it at once instead, so the city is yours "
                                   "for the rest of that turn: it sees around it, and a wagon on it can unload."
                                   if auto else "A unit captures only when you order it to.",
                      unit_table=self.unit_table(), abilities=self.abilities(), damage_table=self.damage_table(),
                      still_turns=fields["ration_max"] // max(1, fields["eat_base"]),
                      move_turns=fields["ration_max"] // max(1, fields["eat_base"] + fields["eat_move"]))
        return RULES.format_map(fields) + "\n" + self.geography()

    def briefing(self, calls, tokens, notes):
        how = (HOW + "\n" + self.memory).format(calls=calls, tokens=f"{tokens:,}", notes=f"{notes:,}")
        return self.rules_and_map() + "\n" + how

    def terrain_table(self):
        rows = [("char", "terrain", "move cost", "ship cost", "defense", "vision bonus", "conceals")]
        for t in self.rules.terrains.values():
            rows.append((t.ch, t.name, t.move_cost or "-", t.naval_move_cost or "-", f"{t.defense}%",
                         t.vision_bonus, t.conceal))
        return table(rows)

    def unit_table(self):
        rows = [("code", "unit", "cost", "HP", "move", "vision", "range", "abilities")]
        for t in self.rules.unit_types.values():
            if not self.fights(t.code):
                reach = "-"
            elif t.range_min == t.range_max:
                reach = "%d%s" % (t.range_max, " only" if t.range_min > 1 else "")
            else:
                reach = "%d to %d" % (t.range_min, t.range_max)
            rows.append((t.code, t.name, t.cost, t.max_hp, t.move, t.vision, reach, ", ".join(sorted(t.flags)) or "-"))
        return table(rows)

    def abilities(self):
        meaning = {
            "capture": "can capture cities",
            "zoc": "has a zone of control",
            "skirmish": "a skirmisher: it ignores zones of control",
            "fortify": "can fortify, which is to dig in",
            "carry": "carries wheat and bread",
            "naval": "a ship: it moves on water",
            "transport": "carries land units",
            "no_move_attack": "can't attack on a turn in which it moved",
        }
        used = sorted({flag for t in self.rules.unit_types.values() for flag in t.flags})
        return "The abilities: " + "; ".join(f"{flag}, {meaning.get(flag, 'a rule variant')}" for flag in used) + "."

    def damage_table(self):
        types = list(self.rules.unit_types.values())
        rows = [("",) + tuple(t.code for t in types)]
        for t in types:
            rows.append((f"{t.code} {t.name}",) + tuple(self.rules.damage[t.code][d.code] for d in types))
        return table(rows)

    def geography(self):
        m = self.map
        lines = ["== This game's map ==",
                 f"The map is {m.width} hexes wide and {m.height} high. Each line below is a row, from west to east, "
                 "and gives the q of its first hex: the hex in column i of row r, counting from 0, is "
                 "(i - floor(r/2), r). Odd rows lie half a hex east of even rows, as drawn.", ""]
        for r, row in enumerate(m.rows):
            lines.append("r=%-2d q=%-3d %s%s" % (r, -(r // 2), " " if r % 2 else "", " ".join(row)))
        lines += ["", "Cities:"]
        for cid, h, owner in m.cities:
            whose = {self.player: "your home", self.enemy: "the enemy's home"}.get(owner, "neutral at the start")
            lines.append(f"  city {cid} at {at(h)}: {whose}{', a port' if m.is_port(h) else ''}, on {self.land_name(h)}")
        if m.sites:
            lines.append("Sites:")
        for sid, h, output, cap in m.sites:
            lines.append(f"  site {sid} at {at(h)}: grows {output} wheat a round and piles up to {cap}, "
                         f"on {self.land_name(h)}")
        lines.append("Land, which is in separate pieces with water between them:")
        for i, land in enumerate(self.lands):
            holds = [f"city {cid}" for cid, h, _ in m.cities if h in land]
            holds += [f"site {sid}" for sid, h, _, _ in m.sites if h in land]
            rows = sorted({h[1] for h in land})
            lines.append(f"  landmass {chr(ord('A') + i)}: {len(land)} hexes in rows {rows[0]} to {rows[-1]}, "
                         f"with {', '.join(holds) if holds else 'no city or site'}")
        return "\n".join(lines) + "\n"

    # What a player is told each turn.

    def report(self, notes="", cut_short=False, last_orders=(), calls=0, tokens=0):
        s, c = self.state, self.rules.constants
        seen = self.visible()
        lines = [f"Round {s.round} of {c['round_limit']}. You are player {self.player}.", ""]
        lines.append("Your notes from last turn:")
        lines.append(notes.strip() or "(none)")
        if cut_short:
            how = ("was cut off by a failure that wasn't yours" if cut_short == "unanswered"
                   else "ended when its budget ran out")
            lines.append(f"(Your last turn {how}, before you called end_turn, so these notes are from the turn "
                         "before.)")
        if last_orders:
            lines += ["", "Your orders last turn:"]
            lines += [f"  {text} -> {result}" for text, result in last_orders]
        if self.took:
            lines += ["", "As your last turn ended, with no order:"] + ["  " + line for line in self.took]
        news = self.news()
        if news:
            lines += ["", "Since your last turn:"] + ["  " + line for line in news]
        lines += ["", "Cities:"]
        for city in s.cities:
            lines.append("  " + self.city_line(city, seen))
        if s.sites:
            lines.append("Sites:")
        for site in s.sites:
            lines.append(f"  site {site.id} at {at(site.hex)}: grows {site.output} a round up to {site.cap}; "
                         f"{self.pile(site, seen)}")
        mine = sorted(s.my_units(), key=lambda u: u.id)
        lines.append(f"Your units ({len(mine)}):" if mine else "You have no units.")
        lines += ["  " + self.unit_line(u) for u in mine]
        theirs = sorted(s.enemy_units(), key=lambda u: u.id)
        lines.append("Enemy units in view:" if theirs else "No enemy unit is in view.")
        lines += ["  " + self.unit_line(u) for u in theirs]
        lines += ["", f"This turn you have {calls} replies and about {tokens:,} tokens."]
        return "\n".join(lines)

    def news(self):
        """What the enemy's turn did, from the referee's log and from which
        of my units are gone."""
        s, out = self.state, []
        for log in s.logs:
            if log[0] == "HIT" and len(log) >= 8:
                attacker, code = log[1], log[2]
                where = (int(log[3]), int(log[4]))
                victim, hp, attacker_hp = int(log[5]), int(log[6]), int(log[7])
                known = self.before.get(victim)
                mine = f"your {self.kind(known[0])} {victim}" if known else f"your unit {victim}"
                did = f"{mine}, which has {hp} HP left" if hp > 0 else f"{mine} and destroyed it"
                after = f"has {attacker_hp} HP" if attacker_hp > 0 else "died of the fight"
                out.append(f"enemy {self.kind(code)} {attacker}, at {at(where)}, attacked {did}; the attacker {after}")
            elif log[0] == "CITY" and len(log) >= 4:
                city = s.cities[int(log[1])]
                out.append(f"city {city.id} at {at(city.hex)} changed hands: it was {self.owner(int(log[2]))} "
                           f"and is now {self.owner(int(log[3]))}")
        alive = {u.id for u in s.my_units()}
        for uid, (code, h) in sorted(self.before.items()):
            if uid not in alive:
                out.append(f"you lost {self.kind(code)} {uid}, which was at {at(h)}")
        for unit in sorted(s.my_units(), key=lambda u: u.id):
            if unit.rations <= 0:
                out.append(f"{self.name(unit)} has no rations left: it starves every turn until it's on or next to "
                           "bread of yours")
        return out

    def city_line(self, city, seen):
        c = self.rules.constants
        text = f"city {city.id} at {at(city.hex)}: {self.owner(city.owner)}"
        if self.map.is_port(city.hex):
            text += ", a port"
        if city.owner != self.player and city.hex not in seen:
            text += ", not in view"
        elif city.hex in self.known:
            text += f", {city.bread} bread"
        else:
            # Only a neutral city can have capture progress that the player hasn't been told of: the enemy's.
            untold = "bread" if city.owner or city.capturer else "bread and capture progress"
            text += f", {untold} not known until your next turn"
        if city.capturer:
            who = "you have" if city.capturer == self.player else "the enemy has"
            text += f"; {who} {city.progress} of the {c['capture_points']} capture points it takes"
        return text

    def pile(self, site, seen):
        if site.hex not in seen:
            return "pile not in view"
        if site.hex not in self.known:
            return "pile not known until your next turn"
        return f"{site.wheat} wheat piled"

    def unit_line(self, unit):
        t = self.unit_type(unit)
        mine = unit.owner == self.player
        if unit.carrier:
            where = f"aboard transport {unit.carrier} at {at(unit.hex)}"
        else:
            where = f"at {at(unit.hex)} {self.map.terrain(unit.hex).name}"
        parts = [f"{unit.hp} HP"]
        if mine:
            parts.append(f"{unit.mp} MP")
        parts.append(f"{unit.rations} rations")
        if unit.fort:
            parts.append(f"dug in {unit.fort}")
        if t.carry:
            parts.append(f"carrying {unit.wheat} wheat and {unit.bread} bread")
        if t.transport:
            aboard = sorted(u.id for u in self.state.passengers(unit))
            parts.append("carrying " + (", ".join(self.name(self.state.units[i]) for i in aboard) if aboard else "nobody"))
        text = f"{unit.id} {t.name} {where}: " + ", ".join(parts)
        if not mine:
            return text
        notes = []
        if unit.fresh:
            notes.append("built this turn")
        city, site = self.state.city_at(unit.hex), self.state.site_at(unit.hex)
        if city is not None and not unit.carrier:
            can = ""
            if self.can_capture(unit):
                can = (", and captures as your turn ends if it stays here and doesn't attack"
                       if self.rules.auto_capture else ", and can capture it")
            notes.append(f"on city {city.id}, which is {self.owner(city.owner)}{can}")
        if site is not None and not unit.carrier:
            notes.append(f"on site {site.id}")
        if self.can_act(unit) and not unit.carrier and self.fights(unit.type):
            targets = sorted(self.targets_in_range(unit), key=lambda e: e.id)
            if targets:
                notes.append("can attack " + ", ".join(self.name(e) for e in targets))
        return text + ("; " + "; ".join(notes) if notes else "")

    # The tools.

    def tool(self, name, arguments):
        """Carries out one tool call, and returns what the player is told."""
        try:
            # Only reading the arguments is forgiven. An error in carrying
            # the call out is the harness's own, and mustn't pass for the
            # player's.
            if name == "orders":
                act, given = self.give, (arguments["orders"],)
            elif name == "reach":
                act, given = self.reach, (int(arguments["unit"]),)
            elif name == "route":
                act, given = self.route, (int(arguments["unit"]), (int(arguments["q"]), int(arguments["r"])))
            elif name == "forecast":
                q, r = arguments.get("from_q"), arguments.get("from_r")
                origin = None if q is None or r is None else (int(q), int(r))
                act, given = self.forecast, (int(arguments["attacker"]), int(arguments["target"]), origin)
            elif name == "look":
                act, given = self.look, ((int(arguments["q"]), int(arguments["r"])), int(arguments["radius"]))
            else:
                return f"there's no tool named {name}"
        except (AttributeError, KeyError, TypeError, ValueError):
            return f"{name}: these aren't the arguments the tool takes, so nothing was done"
        return act(*given)

    def give(self, orders, *, pause=False):
        if isinstance(orders, str):
            orders = [orders]
        if isinstance(orders, list):
            # Several orders in one string, on lines of their own or with semicolons between, are taken apart.
            orders = [part for text in orders for part in re.split(r"[;\n]+", str(text)) if part.strip()]
        if not isinstance(orders, list) or not orders:
            return "orders takes a list of orders, one per string, and there were none"
        lines = []
        for number, text in enumerate(orders, 1):
            text = " ".join(str(text).split())
            if number > ORDERS_MAX:
                lines.append(f"The orders after these weren't carried out: a call takes {ORDERS_MAX} at most.")
                break
            before = self.refused
            result = self.order(text)
            self.given.append((text, result))
            lines.append(f"{number}. {text} -> {result}")
            if self.won:
                break
            if pause and (self.refused != before or self.partial or self.revealed):
                if number < len(orders):
                    lines.append("Paused. Reassess before issuing further orders.")
                break
        return "\n".join(lines)

    def refuse(self, why):
        self.refused += 1
        return "refused: " + why

    def order(self, text):
        """Carries out one order as written, and says what came of it."""
        tokens = re.findall(r"-?\d+|[A-Za-z_]+", text)
        verbs = {"move": "move", "m": "move", "go": "move", "attack": "attack", "a": "attack",
                 "capture": "capture", "c": "capture", "build": "build", "b": "build",
                 "load": "load", "l": "load", "unload": "unload", "u": "unload"}
        verb = verbs.get(tokens[0].lower()) if tokens else None
        if verb is None:
            return self.refuse("an order starts with move, attack, capture, build, load or unload")
        numbers = [int(t) for t in tokens[1:] if t.lstrip("-").isdigit()]
        words = [t for t in tokens[1:] if not t.lstrip("-").isdigit()]
        if verb == "build":
            if len(numbers) != 1:
                return self.refuse("build takes a city's id and a unit type, as in: build 0 I")
            code = self.type_named(words)
            if code is None:
                return self.refuse("build takes a unit type by its code or name: " + ", ".join(
                    f"{t.code} {t.name}" for t in self.rules.unit_types.values()))
            return self.do_build(numbers[0], code)
        wanted = {"move": (3, 3, "move takes a unit's id and a hex, as in: move 3 to 5,2"),
                  "attack": (2, 2, "attack takes your unit's id and the enemy unit's, as in: attack 3 17"),
                  "capture": (1, 1, "capture takes a unit's id, as in: capture 3"),
                  "load": (1, 2, "load takes a wagon's id, and an amount if you want less than it can take"),
                  "unload": (1, 2, "unload takes a wagon's id, and an amount if you want to keep some aboard")}[verb]
        if not wanted[0] <= len(numbers) <= wanted[1]:
            return self.refuse(wanted[2])
        unit = self.mine(numbers[0])
        if unit is None:
            if self.foe(numbers[0]) is not None:
                return self.refuse(f"unit {numbers[0]} is the enemy's")
            return self.refuse(f"you have no unit {numbers[0]}")
        if verb == "move":
            return self.do_move(unit, (numbers[1], numbers[2]))
        if verb == "attack":
            return self.do_attack(unit, numbers[1])
        if verb == "capture":
            return self.do_capture(unit)
        return self.do_carry(verb, unit, numbers[1] if len(numbers) > 1 else None)

    def type_named(self, words):
        """The unit type among an order's words: a name, or else a code,
        where a capital letter beats a small one, so that "build a P" isn't
        an archer."""
        types = self.rules.unit_types
        names = {t.name.lower(): t.code for t in types.values()}
        for word in words:
            for name, code in names.items():
                if word.lower() in (name, name + "s"):
                    return code
        letters = [w for w in words if len(w) == 1 and w.upper() in types]
        capitals = [w for w in letters if w.isupper()]
        chosen = capitals or letters
        return chosen[-1].upper() if chosen else None

    def told(self, reply):
        """A refused order's reason, in the referee's words."""
        self.refused += 1
        return f"refused ({reply.code}): {reply.text}" if reply.code else "refused"

    def sighted(self):
        """What the last order brought into view, to add to its result."""
        if not self.revealed:
            return ""
        found = ", ".join(f"{self.name(u)} at {at(u.hex)} with {u.hp} HP" for u in self.revealed)
        return f"; now in view: {found}"

    def do_move(self, unit, target):
        if not self.map.contains(target):
            return self.refuse(f"{at(target)} is off the map")
        if unit.fresh:
            return self.refuse(f"{self.name(unit)} was built this turn, and can move from your next turn")
        if unit.acted:
            return self.refuse(f"{self.name(unit)} has attacked or captured this turn, so it can't move")
        if unit.mp <= 0:
            return self.refuse(f"{self.name(unit)} has no move points left this turn")
        if target == unit.hex and not unit.carrier:
            return self.refuse(f"{self.name(unit)} is already at {at(target)}")
        reach = self.reachable(unit)
        heading = None
        if target in reach:
            stop = target
        else:
            stop, why = self.toward(unit, target, reach)
            if stop is None:
                return self.refuse(why)
            heading = target
        was_aboard, started = unit.carrier, unit.hex
        reply = self.move(unit, reach[stop])
        if not reply.ok:
            return self.told(reply)
        here = at(unit.hex)
        if reply.kind == "PART":
            found = "an enemy unit was hidden in its way" if "ambush" in reply.values else \
                "it came next to an enemy unit that was hidden"
            where = f"stopped at {here}" if unit.hex != started else f"didn't get away from {here}"
            return f"{where}, with no MP left: {found}{self.sighted()}"
        if unit.carrier and not was_aboard:
            done = f"boarded transport {unit.carrier} at {here}"
        elif was_aboard and not unit.carrier:
            done = f"landed at {here}"
        else:
            done = f"moved to {here}"
        if heading is not None:
            done += f", on the way to {at(heading)}"
        if not unit.carrier:
            done += f"; {unit.mp} MP left"
        return done + self.sighted()

    def toward(self, unit, target, reach):
        """The hex within this turn's reach that is nearest to a target
        farther off, or None and why there's none."""
        t = self.unit_type(unit)
        terrain = self.map.terrain(target)
        if t.naval:
            if not terrain.navigable:
                water = [at(n) for n in bb.neighbors(target) if self.map.navigable(n)]
                near = f"; the water next to it is {', '.join(water)}" if water else ""
                return None, f"{at(target)} is {terrain.name}, which ships can't enter{near}"
            goals = [target]
        elif terrain.passable:
            goals = [target]
        elif any(self.unit_type(u).transport and u.hex == target for u in self.state.my_units()):
            goals = [n for n in bb.neighbors(target) if self.map.passable(n)]
        else:
            return None, (f"{at(target)} is {terrain.name}, which land units can't enter, and no transport of "
                          "yours is there to board")
        field = self.distance_field(goals, naval=t.naval)
        here = None if unit.carrier else field.get(unit.hex)
        best = None
        for h, dirs in reach.items():
            d = field.get(h)
            if d is None or (here is not None and d >= here):
                continue
            key = (d, len(dirs), h)
            if best is None or key < best[0]:
                best = (key, h)
        if best is not None:
            return best[1], None
        if unit.carrier:
            return None, (f"{self.name(unit)} is aboard transport {unit.carrier}, and can only land on a hex next "
                          f"to it; none of those leads to {at(target)}")
        if here is None:
            return None, self.no_route(unit, target)
        if self.state.enemy_at(target):
            return None, f"an enemy unit is on {at(target)}, and a unit can't move onto it: attack it instead"
        held = self.state.friends_at(target, excluding=unit)
        if held >= self.rules.stack_limit:
            return None, (f"{at(target)} already holds {held} of your units, the most a hex takes: move one off "
                          "it first")
        return None, f"{self.name(unit)} can't get any nearer to {at(target)} this turn"

    def no_route(self, unit, target):
        t = self.unit_type(unit)
        if t.naval:
            return f"there's no way by water from {at(unit.hex)} to {at(target)}"
        a, b = self.land_name(unit.hex), self.land_name(target)
        if a and b and a != b:
            return (f"there's no way by land: {at(target)} is on {b}, and {self.name(unit)} is on {a}. "
                    "It would have to go by transport")
        return f"there's no way by land from {at(unit.hex)} to {at(target)} past the enemy units in view"

    def do_attack(self, unit, target_id):
        target = self.foe(target_id)
        if target is None:
            return self.refuse(f"no enemy unit {target_id} is in view")
        reply = self.attack(unit, target)
        if not reply.ok:
            return self.told(reply)
        theirs, ours = int(reply.values[0]), int(reply.values[1])
        what = f"enemy {self.kind(target.type)} {target.id}"
        result = f"destroyed {what}" if theirs <= 0 else f"hit {what}, which has {theirs} HP left"
        if ours <= 0:
            result += f", and {self.kind(unit.type)} {unit.id} was destroyed when it struck back"
        else:
            result += f"; {self.kind(unit.type)} {unit.id} has {ours} HP"
        return result

    def do_capture(self, unit):
        reply = self.capture(unit)
        if not reply.ok:
            return self.told(reply)
        city = self.state.city_at(unit.hex)
        if reply.values == ["captured"]:
            if not any(c.owner == self.enemy for c in self.state.cities):
                self.won = True
                return f"captured city {city.id}, the enemy's last: you have won"
            return f"captured city {city.id}, with the bread in it; it can build from your next turn"
        return f"city {city.id} now has {reply.values[0]} of the {reply.values[1]} capture points it takes"

    def do_build(self, city_id, code):
        if not 0 <= city_id < len(self.state.cities):
            return self.refuse(f"there's no city {city_id}")
        city = self.state.cities[city_id]
        t = self.rules.unit_types[code]
        launch = self.launch_hex(city) if t.naval else None
        reply = self.build(city, code)
        if not reply.ok:
            return self.told(reply)
        where = f"on the water at {at(launch)}, next to city {city.id}" if launch else f"on city {city.id}"
        return (f"built {t.name} {reply.values[0]} {where}; it can move and act from your next turn; "
                f"the city has {city.bread} bread left")

    def do_carry(self, verb, unit, amount):
        reply = self.load(unit, amount) if verb == "load" else self.unload(unit, amount)
        if not reply.ok:
            return self.told(reply)
        self.known.add(unit.hex)        # the reply says what is left there
        city, site = self.state.city_at(unit.hex), self.state.site_at(unit.hex)
        left = f"city {city.id} has {city.bread} bread" if city is not None else f"site {site.id} has {site.wheat} wheat left"
        return f"{self.name(unit)} now carries {unit.wheat} wheat and {unit.bread} bread; {left}"

    def reach(self, unit_id):
        unit = self.mine(unit_id)
        if unit is None:
            return f"you have no unit {unit_id}"
        t = self.unit_type(unit)
        head = f"{self.name(unit)} at {at(unit.hex)}"
        lines = []
        guarded = self.guarded()
        reach = self.reachable(unit)
        if unit.fresh:
            lines.append(f"{head} was built this turn: it can move and act from your next turn.")
        elif unit.acted:
            lines.append(f"{head} has attacked or captured this turn, so it can't move.")
        elif unit.mp <= 0:
            lines.append(f"{head} has no move points left this turn.")
        elif not reach:
            lines.append(f"{head} has {unit.mp} MP, but nowhere it can go.")
        else:
            order = sorted(reach, key=lambda h: (bb.distance(unit.hex, h), h[1], h[0]))
            boarding = [h for h in order if not t.naval and not self.map.passable(h)]
            ends = [h for h in order if h not in boarding]
            if unit.carrier:
                lines.append(f"{head}, aboard transport {unit.carrier}, can land on: " + self.places(ends, guarded))
            else:
                if ends:
                    lines.append(f"{head} has {unit.mp} MP, and can end its move on {len(ends)} "
                                 f"hex{'es' if len(ends) > 1 else ''}: " + self.places(ends, guarded))
                for h in boarding:
                    ship = self.transport_with_room(h)
                    lines.append(f"It can board transport {ship.id} at {at(h)}.")
        if self.can_act(unit) and not unit.carrier and self.fights(unit.type):
            now = sorted(self.targets_in_range(unit), key=lambda e: e.id)
            for enemy in now:
                theirs, ours = self.predict(unit, enemy)
                lines.append(f"From where it stands it can attack {self.name(enemy)} at {at(enemy.hex)}: "
                             f"{self.outcome(enemy, theirs, unit, ours)}.")
            if not t.no_move_attack:
                later = {}
                for h in reach:
                    if self.map.terrain(h).cost_for(t.naval) == 0:
                        continue    # boarding: a unit aboard can't attack
                    for enemy in self.targets_in_range(unit, h):
                        if enemy not in now:
                            later.setdefault(enemy.id, []).append(h)
                for enemy_id in sorted(later):
                    enemy = self.state.units[enemy_id]
                    spots = sorted(later[enemy_id], key=lambda h: (bb.distance(unit.hex, h), h[1], h[0]))
                    more = f" and {len(spots) - 4} more" if len(spots) > 4 else ""
                    lines.append(f"After a move it could attack {self.name(enemy)} at {at(enemy.hex)}, from "
                                 + ", ".join(at(h) for h in spots[:4]) + more + ".")
        return "\n".join(lines)

    def places(self, hexes, guarded):
        return " ".join(self.place(h) + ("*" if h in guarded else "") for h in hexes)

    def outcome(self, enemy, theirs, unit, ours):
        """An attack's result in words: the HP each side is left with."""
        hit = "it would be destroyed" if theirs <= 0 else f"it would be left with {theirs} HP"
        if ours <= 0:
            back = f"{self.name(unit)} would be destroyed striking back"
        elif ours < unit.hp:
            back = f"{self.name(unit)} with {ours}"
        else:
            back = f"{self.name(unit)} would take no damage"
        return f"{hit}, and {back}"

    def path(self, unit, goals, naval):
        """The cheapest way from a unit's hex to the nearest of some goals,
        as the hexes entered and the cost of each, or None if there's none."""
        field = self.distance_field(goals, naval=naval)
        here = unit.hex
        if here not in field:
            return None
        steps = []
        while field[here] > 0:
            for n in bb.neighbors(here):
                terrain = self.map.terrain(n)
                if terrain is None or n not in field:
                    continue
                cost = terrain.cost_for(naval)
                if cost and field[n] + cost == field[here]:
                    steps.append((n, cost))
                    here = n
                    break
            else:
                return None
        return steps

    def route(self, unit_id, target):
        unit = self.mine(unit_id)
        if unit is None:
            return f"you have no unit {unit_id}"
        if not self.map.contains(target):
            return f"{at(target)} is off the map"
        t = self.unit_type(unit)
        terrain = self.map.terrain(target)
        head = f"{self.name(unit)} at {at(unit.hex)} to {at(target)}"
        if unit.carrier:
            lands = sorted(self.reachable(unit), key=lambda h: (h[1], h[0]))
            where = "can land on " + ", ".join(at(h) for h in lands) if lands else "can't land anywhere this turn"
            return (f"{self.name(unit)} is aboard transport {unit.carrier} at {at(unit.hex)}. It goes where the "
                    f"transport goes, and {where}.")
        if target == unit.hex:
            return f"{self.name(unit)} is already at {at(target)}."
        boarding = False
        if t.naval:
            if not terrain.navigable:
                water = [at(n) for n in bb.neighbors(target) if self.map.navigable(n)]
                near = f" The water next to it is {', '.join(water)}." if water else " No water is next to it."
                return f"{at(target)} is {terrain.name}, which ships can't enter.{near}"
            goals = [target]
        elif terrain.passable:
            goals = [target]
        elif any(self.unit_type(u).transport and u.hex == target for u in self.state.my_units()):
            goals, boarding = [n for n in bb.neighbors(target) if self.map.passable(n)], True
        else:
            return (f"{at(target)} is {terrain.name}, which land units can't enter, and no transport of yours is "
                    "there to board.")
        steps = self.path(unit, goals, t.naval)
        if steps is None:
            return head + ": " + self.no_route(unit, target) + "."
        if boarding:
            steps = steps + [(target, 1)]
        turns, mp = 1, unit.mp if self.can_act(unit) else 0
        for _, cost in steps:
            if cost > mp:
                turns, mp = turns + 1, t.move
            mp -= cost
        total = sum(cost for _, cost in steps)
        way = "by water" if t.naval else "by land"
        text = f"{head}: {total} MP of movement {way}, with {t.move} MP a turn"
        # This turn is answered as a move order would go, zones of control and all.
        reach = self.reachable(unit)
        if target in reach:
            text += ". It can get there this turn."
        else:
            text += (f". It would arrive in about {max(turns, 2)} turns, counting this one, if nothing is in the "
                     "way.")
            stop, _ = self.toward(unit, target, reach)
            text += f" This turn it can get as far as {at(stop)}." if stop else " This turn it can't get nearer."
        if boarding:
            text += " The last step boards the transport there, if it has room."
        return text

    def forecast(self, attacker_id, target_id, origin):
        unit = self.mine(attacker_id)
        if unit is None:
            return f"you have no unit {attacker_id}"
        enemy = self.foe(target_id)
        if enemy is None:
            return f"no enemy unit {target_id} is in view"
        t = self.unit_type(unit)
        spot = origin or unit.hex
        if not self.map.contains(spot):
            return f"{at(spot)} is off the map"
        base = self.rules.damage[unit.type][enemy.type]
        if base == 0:
            return f"{a(t.name)} can't attack {a(self.kind(enemy.type))}: its base damage against one is 0"
        if enemy.carrier:
            return f"{self.name(enemy)} is aboard a transport, and can't be attacked. Only the transport can."
        if unit.carrier:
            return f"{self.name(unit)} is aboard a transport, and can't attack until it lands."
        distance = bb.distance(spot, enemy.hex)
        if not t.in_range(distance):
            reach = f"{t.range_max}" if t.range_min == t.range_max else f"{t.range_min} to {t.range_max}"
            return (f"{self.name(enemy)} at {at(enemy.hex)} is {distance} hexes from {at(spot)}, and {a(t.name)} "
                    f"attacks at a distance of {reach}")
        theirs, ours = self.predict(unit, enemy, spot)
        text = f"{self.name(unit)}, with {unit.hp} HP, attacking {self.name(enemy)}, with {enemy.hp} HP"
        defense = self.map.terrain(enemy.hex).defense + enemy.fort * self.rules.constants.get("fortify_pct", 0)
        text += f" and {min(defense, 100)}% defense, from {at(spot)}: {self.outcome(enemy, theirs, unit, ours)}."
        if spot != unit.hex:
            can = spot in self.reachable(unit)
            text += f" It {'can' if can else 'cannot'} get to {at(spot)} this turn."
            if can and t.no_move_attack:
                text += f" But {a(t.name)} can't attack on a turn in which it moved."
        return text

    def look(self, center, radius):
        if not self.map.contains(center):
            return f"{at(center)} is off the map"
        radius = max(0, min(LOOK_MAX, radius))
        seen = self.visible()
        cities = {c.hex: c for c in self.state.cities}
        sites = {s.hex: s for s in self.state.sites}
        units = {}
        for unit in sorted(self.state.units.values(), key=lambda u: u.id):
            units.setdefault(unit.hex, []).append(unit)
        lines = []
        for h in sorted(bb.disk(center, radius), key=lambda h: (h[1], h[0])):
            terrain = self.map.terrain(h)
            if terrain is None:
                continue
            parts = [terrain.name]
            if h in cities:
                parts.append(self.city_line(cities[h], seen).split(": ", 1)[1])
                parts[-1] = f"city {cities[h].id}, {parts[-1]}"
            if h in sites:
                parts.append(f"site {sites[h].id}, {self.pile(sites[h], seen)}")
            for unit in units.get(h, []):
                extra = f", aboard transport {unit.carrier}" if unit.carrier else ""
                parts.append(f"{self.name(unit)} with {unit.hp} HP{extra}")
            if h not in seen:
                parts.append("not in view")
            lines.append(f"{at(h)} " + "; ".join(parts))
        return "\n".join(lines)
