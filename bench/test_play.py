"""Tests for a model playing by hand: the game as the player is told it
(hand.py), a turn (player.py), the model's API (models.py), and the command
(play.py), with the season's bots that it plays in a container (entrant.py).
The games at the end are played through the runner, and are skipped where it
isn't built.

    python -m unittest bench.test_play
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bench import cli, entrant, guests, play, uploads
from bench.hand import ORDERS_MAX, Hand, bb, tools
from bench.models import Call, ModelError, OpenAI, Reply, Usage, cost, make
from bench.player import Journal, Player
from bench.sandbox import ROOT, BenchmarkError, archive_of

# The strategic rules as an init message gives them.
RULES = """\
TERRAIN . plains 1 0 0 0 0
TERRAIN f forest 2 25 0 1 0
TERRAIN h hills 2 40 1 0 0
TERRAIN C city 1 30 0 0 0
TERRAIN ^ mountains 0 0 0 0 0
TERRAIN ~ water 0 0 0 0 1
TERRAIN R site 1 0 0 0 0
UNITTYPE I infantry 100 100 3 2 1 1 capture,zoc
UNITTYPE P pikeman 125 100 3 2 1 1 capture,zoc,fortify
UNITTYPE K cavalry 150 100 5 3 1 1 zoc
UNITTYPE A archer 200 100 3 2 2 2 zoc
UNITTYPE S scout 80 100 6 4 1 1 skirmish
UNITTYPE W wagon 100 100 4 2 1 1 carry
UNITTYPE T transport 150 100 5 2 1 1 naval,transport
UNITTYPE G galley 200 100 5 3 1 1 zoc,naval
DAMAGE I 55 45 40 65 75 70 0 0
DAMAGE P 45 50 80 55 70 60 0 0
DAMAGE K 70 35 55 85 90 90 0 0
DAMAGE A 50 55 40 45 70 70 40 40
DAMAGE S 20 15 10 25 40 40 0 0
DAMAGE W 0 0 0 0 0 0 0 0
DAMAGE T 0 0 0 0 0 0 0 0
DAMAGE G 25 25 25 30 35 50 80 55
RULE map_width 8
RULE map_height 6
RULE neutral_cities 2
RULE stack_limit 4
RULE round_limit 300
RULE start_gold 300
RULE city_income 100
RULE unit_upkeep 5
RULE city_heal 20
RULE city_vision 2
RULE capture_points 250
RULE fortify_pct 10
RULE fortify_max 2
RULE time_bank_ms 10000
RULE time_increment_ms 1000
RULE time_keep_pct 50
RULE time_bank_cap_ms 20000
RULE init_ms 10000
RULE hang_turns 3
RULE max_orders_per_turn 20000
RULE max_line_bytes 1024
RULE supply 1
RULE sites 2
RULE water_pct 6
RULE map_layout 1
RULE start_bread 300
RULE city_bread 10
RULE site_output_min 10
RULE site_output_max 50
RULE site_cap_min 200
RULE site_cap_max 1500
RULE cargo_max 1000
RULE passengers_max 4
RULE ration_max 60
RULE eat_base 1
RULE eat_move 1
RULE eat_attack 1
RULE ration_cost 2
RULE starve_hp 10
"""

# Two strips of land with two columns of water between them. Player 1's
# home is the port at the top of the west strip, and player 2's a port on
# the east one.
MAP = """\
BITBATH 1
PLAYER 1
MAP 8 6
ROW ...C~~..
ROW .f..~~..
ROW ..R.~~C.
ROW ...h~~.R
ROW ^...~~.f
ROW ...C~~.C
CITY 0 3 0 1
CITY 1 5 2 2
CITY 2 1 5 0
CITY 3 5 5 0
SITE 0 1 2 0 30 850
SITE 1 6 3 0 50 1500
"""
INIT = MAP + RULES + "INIT\n"

TURN_1 = """\
TURN 1
TIME 1920000 0
CITY 0 1 0 0 302
CITY 1 2 0 0 0
CITY 2 0 0 0 0
CITY 3 0 0 0 0
SITE 0 0 0 0 0
SITE 1 0 0 0 0
UNIT 1 1 I 3 0 100 0 0 0 0 60
UNIT 2 1 I 3 0 100 0 0 0 0 60
UNIT 3 1 S 3 0 100 0 0 0 0 60
UNIT 4 1 W 3 0 100 0 0 0 0 60
GO
"""

TURN_2 = TURN_1.replace("TURN 1", "TURN 2").replace("UNIT 1 1 I 3 0", "UNIT 1 1 I 2 1")

# The turn before the one most tests look at, for what was there then.
TURN_6 = """\
TURN 6
TIME 1920000 0
CITY 0 1 0 0 130
CITY 1 2 0 0 0
CITY 2 0 0 0 0
CITY 3 0 0 0 0
SITE 0 0 0 0 150
SITE 1 0 0 0 0
UNIT 1 1 I 1 5 100 0 0 0 0 53
UNIT 2 1 I 2 1 100 0 0 0 0 56
UNIT 3 1 S -1 4 100 0 0 0 0 1
UNIT 4 1 W 1 2 100 0 0 0 0 59
UNIT 5 1 T 4 0 100 0 0 0 0 60
UNIT 6 1 I 4 0 100 0 5 0 0 60
UNIT 7 1 G 4 1 100 0 0 0 0 60
UNIT 8 1 K 0 3 100 0 0 0 0 50
GO
"""

# An infantry on a neutral city it is capturing, another beside an enemy, a
# starving scout, a wagon on a site, a transport with an infantry aboard, and
# a galley, with an enemy infantry and an enemy galley in view.
TURN_7 = """\
TURN 7
TIME 1920000 0
CITY 0 1 0 0 140
CITY 1 2 0 0 0
CITY 2 0 1 100 0
CITY 3 2 0 0 0
SITE 0 0 0 0 180
SITE 1 0 0 0 0
UNIT 1 1 I 1 5 100 0 0 0 0 52
UNIT 2 1 I 2 1 70 0 0 0 0 55
UNIT 3 1 S -1 4 100 0 0 0 0 0
UNIT 4 1 W 1 2 100 0 0 0 0 58
UNIT 5 1 T 4 0 100 0 0 0 0 60
UNIT 6 1 I 4 0 100 0 5 0 0 60
UNIT 7 1 G 4 1 100 0 0 0 0 60
UNIT 9 2 I 3 1 60 0 0 0 0 40
UNIT 10 2 G 5 0 100 0 0 0 0 44
LOG HIT 9 I 3 1 2 70 60
LOG CITY 3 0 2
GO
"""

# Three of player 1's units on the neutral port: two infantry, one of them
# hurt, and a pikeman, with a wagon beside them and a new infantry at home.
TURN_8 = """\
TURN 8
TIME 1920000 0
CITY 0 1 0 0 140
CITY 1 2 0 0 0
CITY 2 0 1 100 0
CITY 3 2 0 0 0
SITE 0 0 0 0 180
SITE 1 0 0 0 0
UNIT 1 1 I 1 5 100 0 0 0 0 52
UNIT 2 1 I 1 5 70 0 0 0 0 55
UNIT 4 1 W 1 5 100 0 0 0 0 58
UNIT 11 1 P 1 5 100 0 0 0 0 60
UNIT 12 1 I 3 0 100 4 0 0 0 60
GO
"""

# The game with the turn's end capturing nothing, which is the only time an
# init message names the rule.
INIT_BY_ORDER = MAP + RULES + "RULE auto_capture 0\nINIT\n"

# The same with no enemy infantry beside the home city.
TURN_7_CLEAR = "".join(line for line in TURN_7.splitlines(True) if not line.startswith(("UNIT 9 ", "LOG ")))


class Referee:
    """The other end of the protocol. It says what a test gives it: the init
    and turn messages, an answer to each order as it comes, and what follows
    each END."""

    def __init__(self, *messages):
        self.lines = deque(line for message in messages for line in message.splitlines())
        self.sent, self.answers, self.next = [], deque(), deque()

    def read(self):
        if not self.lines:
            raise bb.GameOver()
        return self.lines.popleft()

    def write(self, line):
        self.sent.append(line)
        word = line.split()[0]
        if word == "END":
            if self.next:
                self.lines.extend(self.next.popleft().splitlines())
        elif word != "READY":
            if not self.answers:
                raise AssertionError("the test gave no answer for " + line)
            self.lines.extend(self.answers.popleft())

    def answer(self, *lines):
        self.answers.append(lines)
        return self

    def then(self, message):
        self.next.append(message)
        return self


def entered(case, manager):
    """Enters a context for the length of a test, as TestCase.enterContext does from Python 3.11."""
    value = manager.__enter__()
    case.addCleanup(manager.__exit__, None, None, None)
    return value


def no_containers():
    """For a module of tests: none of them makes a container, be it one that
    would take the account's sign-in to the network or one for a game's
    opponent. Where a test needs a room for Codex, or one of the season's
    other bots, it has a stand-in."""
    made = mock.Mock(side_effect=AssertionError("a test would have made a container"))
    return mock.patch.multiple("bench.sandbox.Docker", agent=made, offline=made)


GUARD = no_containers()


def setUpModule():
    GUARD.start()


def tearDownModule():
    GUARD.stop()


def position(*turns, init=INIT):
    """A hand at the start of the last of some turns, and its referee."""
    referee = Referee(init, *turns)
    hand = Hand(referee.read, referee.write)
    hand.start()
    for i, _ in enumerate(turns):
        if i:
            hand.end_turn()
        hand.begin_turn(referee.read())
    return hand, referee


def orders(hand, *given):
    """The results of some orders, one line each without its number."""
    text = hand.tool("orders", {"orders": list(given)})
    return [line.split(" -> ", 1)[1] if " -> " in line else line for line in text.splitlines()]


class TheBriefing(unittest.TestCase):
    def test_it_gives_the_rules_with_this_games_numbers(self):
        hand, _ = position(TURN_1)
        text = hand.briefing(8, 16000, 2000)
        for said in ("You are player 1, and the enemy is player 2.",
                     "If nobody has lost when round 300 ends",
                     "When the progress reaches 250, the city is yours",
                     "must end on a hex holding fewer than 4 of them",
                     "plus 10 for each level it has dug in",
                     "A wagon carries up to 1000 goods",
                     "Transports carry up to 4 land units",
                     "When it comes into view during your turn, you learn them as your next turn starts",
                     "at 2 bread a ration",
                     "it loses 10 HP",
                     "A full unit can hold still for 60 turns, or move for 30.",
                     "a city sees 2 hexes",
                     "at most 8 replies, and about 16,000 tokens",
                     "They can be up to 2,000 characters."):
            self.assertIn(said, text)
        self.assertNotRegex(text, r"\{[a-z_]+\}")
        for row in (r"^f\s+forest\s+2\s+-\s+25%\s+0\s+1$",                 # terrain: no ship can enter, it conceals
                    r"^~\s+water\s+-\s+1\s+0%\s+0\s+0$",
                    r"^I\s+infantry\s+100\s+100\s+3\s+2\s+1\s+capture, zoc$",
                    r"^A\s+archer\s+200\s+100\s+3\s+2\s+2 only\s+zoc$",
                    r"^W\s+wagon\s+100\s+100\s+4\s+2\s+-\s+carry$",           # a wagon attacks nothing
                    r"^I infantry\s+55\s+45\s+40\s+65\s+75\s+70\s+0\s+0$",    # base damage
                    r"^G galley\s+25\s+25\s+25\s+30\s+35\s+50\s+80\s+55$"):
            self.assertRegex(text, re.compile(row, re.M))

    def test_it_gives_the_map_from_the_players_own_side(self):
        hand, _ = position(TURN_1)
        text = hand.briefing(8, 16000, 2000)
        for said in ("The map is 8 hexes wide and 6 high.",
                     "r=2  q=-1  . . R . ~ ~ C .",
                     "r=5  q=-2   . . . C ~ ~ . C",       # an odd row lies half a hex east
                     "  city 0 at (3,0): your home, a port, on landmass A",
                     "  city 1 at (5,2): the enemy's home, a port, on landmass B",
                     "  city 2 at (1,5): neutral at the start, a port, on landmass A",
                     "  city 3 at (5,5): neutral at the start, on landmass B",
                     "  site 1 at (6,3): grows 50 wheat a round and piles up to 1500, on landmass B",
                     "  landmass A: 23 hexes in rows 0 to 5, with city 0, city 2, site 0",
                     "  landmass B: 12 hexes in rows 0 to 5, with city 1, city 3, site 1"):
            self.assertIn(said, text)
        other, _ = position(TURN_1, init=INIT.replace("PLAYER 1", "PLAYER 2"))
        text = other.briefing(8, 16000, 2000)
        self.assertIn("You are player 2, and the enemy is player 1.", text)
        self.assertIn("  city 1 at (5,2): your home, a port, on landmass A", text)
        self.assertIn("  landmass A: 12 hexes in rows 0 to 5, with city 1, city 3, site 1", text)

    def test_it_says_whether_a_capture_needs_an_order(self):
        hand, _ = position(TURN_1)
        text = hand.briefing(8, 16000, 2000)
        self.assertIn("Units you give no orders stay where they are. When you end your turn, your units left on "
                      "cities they can capture do so: see Capture below.\n", text)
        self.assertIn("starts with none of your units on the city. A capture needs no order: when your turn ends, "
                      "each of your units that still has its action and stands on such a city captures, lowest id "
                      "first, until the city is yours. The capture order does it at once instead", text)
        self.assertIn("You can leave this order out", tools(2000)[0]["description"])
        self.assertIn("You can leave this order out", tools(2000, True)[0]["description"])

        hand, _ = position(TURN_1, init=INIT_BY_ORDER)
        self.assertFalse(hand.rules.auto_capture)
        text = hand.briefing(8, 16000, 2000)
        self.assertIn("Units you give no orders stay where they are.\n", text)
        self.assertIn("starts with none of your units on the city. A unit captures only when you order it to.\n",
                      text)
        self.assertNotIn("needs no order", text)
        self.assertNotIn("You can leave this order out", tools(2000, False)[0]["description"])
        self.assertIn("  capture <unit>            the unit must be standing on a city that isn't yours\n",
                      tools(2000, False)[0]["description"])

    def test_the_tools_are_strict_schemas(self):
        listed = tools(2000)
        self.assertEqual([t["name"] for t in listed], ["orders", "end_turn", "reach", "route", "forecast", "look"])
        for tool in listed:
            parameters = tool["parameters"]
            self.assertEqual(parameters["required"], list(parameters["properties"]))
            self.assertIs(parameters["additionalProperties"], False)
        self.assertIn("up to 2000 characters", listed[1]["parameters"]["properties"]["notes"]["description"])


class TheReport(unittest.TestCase):
    def test_the_first_turn(self):
        hand, _ = position(TURN_1)
        text = hand.report("", False, [], 8, 16000)
        self.assertTrue(text.startswith("Round 1 of 300. You are player 1.\n\nYour notes from last turn:\n(none)\n"))
        self.assertNotIn("Since your last turn", text)
        self.assertNotIn("Your orders last turn", text)
        self.assertIn("  city 0 at (3,0): yours, a port, 302 bread", text)
        self.assertIn("  city 2 at (1,5): neutral, a port, not in view", text)
        self.assertIn("  4 wagon at (3,0) city: 100 HP, 4 MP, 60 rations, carrying 0 wheat and 0 bread; "
                      "on city 0, which is yours", text)
        self.assertIn("No enemy unit is in view.", text)
        self.assertTrue(text.endswith("This turn you have 8 replies and about 16,000 tokens."))

    def test_a_later_turn(self):
        hand, _ = position(TURN_6, TURN_7)
        text = hand.report("hold the ford", False, [("move 1 to 1,5", "moved to (1,5); 0 MP left")], 8, 16000)
        for said in ("Your notes from last turn:\nhold the ford\n",
                     "Your orders last turn:\n  move 1 to 1,5 -> moved to (1,5); 0 MP left\n\n"
                     "As your last turn ended, with no order:\n"
                     "  infantry 1 captured at city 2, which now has 100 of the 250 capture points it takes\n\n"
                     "Since your last turn:\n",
                     "Since your last turn:\n"
                     "  enemy infantry 9, at (3,1), attacked your infantry 2, which has 70 HP left; the attacker has "
                     "60 HP\n"
                     "  city 3 at (5,5) changed hands: it was neutral and is now the enemy's\n"
                     "  you lost cavalry 8, which was at (0,3)\n"
                     "  scout 3 has no rations left: it starves every turn until it's on or next to bread of yours\n",
                     "  city 2 at (1,5): neutral, a port, 0 bread; you have 100 of the 250 capture points it takes\n",
                     "  city 3 at (5,5): the enemy's, not in view\n",
                     "  site 0 at (1,2): grows 30 a round up to 850; 180 wheat piled\n",
                     "  site 1 at (6,3): grows 50 a round up to 1500; pile not in view\n",
                     "Your units (7):\n",
                     "  1 infantry at (1,5) city: 100 HP, 3 MP, 52 rations; on city 2, which is neutral, and "
                     "captures as your turn ends if it stays here and doesn't attack\n",
                     "  2 infantry at (2,1) plains: 70 HP, 3 MP, 55 rations; can attack enemy infantry 9\n",
                     "  4 wagon at (1,2) site: 100 HP, 4 MP, 58 rations, carrying 0 wheat and 0 bread; on site 0\n",
                     "  5 transport at (4,0) water: 100 HP, 5 MP, 60 rations, carrying infantry 6\n",
                     "  6 infantry aboard transport 5 at (4,0): 100 HP, 3 MP, 60 rations\n",
                     "  7 galley at (4,1) water: 100 HP, 5 MP, 60 rations; can attack enemy infantry 9, enemy galley "
                     "10\n",
                     "Enemy units in view:\n  9 infantry at (3,1) plains: 60 HP, 40 rations\n"
                     "  10 galley at (5,0) water: 100 HP, 44 rations\n"):
            self.assertIn(said, text)
        self.assertNotIn("budget ran out", text)

    def test_what_the_turns_end_captures_is_the_engines_rule(self):
        # 100 points are there, and 250 take the city: infantry 1 makes it
        # 200 and infantry 2, at 70 HP, takes it, so the pikeman has nothing
        # left to capture. The wagon can't capture.
        hand, _ = position(TURN_7, TURN_8)
        expected = ["infantry 1 captured at city 2, which now has 200 of the 250 capture points it takes",
                    "infantry 2 captured city 2, with the bread in it"]
        self.assertEqual(hand.turn_end_captures(), expected)
        # Asking changes nothing: the answer is the same again, and the board is as it was.
        self.assertEqual(hand.turn_end_captures(), expected)
        city = hand.state.cities[2]
        self.assertEqual((city.owner, city.capturer, city.progress), (0, 1, 100))
        self.assertTrue(hand.can_capture(1))

        # A unit that has used its action captures nothing, so the city is
        # the pikeman's to take: 100 there, 70 from infantry 2, and its 100.
        hand, referee = position(TURN_7, TURN_8)
        referee.answer("OK 200 250")
        self.assertEqual(orders(hand, "capture 1"), ["city 2 now has 200 of the 250 capture points it takes"])
        self.assertEqual(hand.turn_end_captures(), ["infantry 2 captured city 2, with the bread in it"])

        hand, referee = position(TURN_7, TURN_8)
        referee.answer("OK 1 4 2")
        orders(hand, "move 2 to 1,4")
        self.assertEqual(hand.turn_end_captures(), [
            "infantry 1 captured at city 2, which now has 200 of the 250 capture points it takes",
            "pikeman 11 captured city 2, with the bread in it"])

        # Nobody captures a city that is already their own.
        hand, _ = position(TURN_6, TURN_7_CLEAR.replace("CITY 2 0 1 100 0", "CITY 2 1 0 0 0"))
        self.assertEqual(hand.turn_end_captures(), [])

    def test_the_next_report_says_what_the_turns_end_captured(self):
        hand, referee = position(TURN_7, TURN_8)
        referee.then(TURN_8.replace("TURN 8", "TURN 9").replace("CITY 2 0 1 100 0", "CITY 2 1 0 0 0"))
        hand.end_turn()
        self.assertEqual(referee.sent[-1], "END 8")
        hand.begin_turn(referee.read())
        text = hand.report("", False, [], 8, 16000)
        self.assertIn("\nAs your last turn ended, with no order:\n"
                      "  infantry 1 captured at city 2, which now has 200 of the 250 capture points it takes\n"
                      "  infantry 2 captured city 2, with the bread in it\n", text)
        self.assertIn("  city 2 at (1,5): yours, a port, 0 bread\n", text)
        # Nobody can capture now, so the turn after has nothing to say of it.
        referee.then(TURN_8.replace("TURN 8", "TURN 10").replace("CITY 2 0 1 100 0", "CITY 2 1 0 0 0"))
        hand.end_turn()
        hand.begin_turn(referee.read())
        self.assertNotIn("As your last turn ended", hand.report("", False, [], 8, 16000))

    def test_taking_the_enemys_last_city_ends_the_captures(self):
        # Infantry 1 is on an enemy city that is 50 points short, and
        # infantry 2 on a neutral one. The first capture is made either way.
        two = (TURN_8.replace("CITY 2 0 1 100 0", "CITY 2 2 1 200 0").replace("CITY 3 2 0 0 0", "CITY 3 0 0 0 0")
               .replace("UNIT 2 1 I 1 5 70", "UNIT 2 1 I 5 5 70"))
        hand, _ = position(TURN_7, two)
        self.assertEqual(hand.turn_end_captures(), [
            "infantry 1 captured city 2, with the bread in it",
            "infantry 2 captured at city 3, which now has 70 of the 250 capture points it takes"])
        # When that city is the enemy's last, the game ends there.
        hand, _ = position(TURN_7, two.replace("CITY 1 2 0 0 0", "CITY 1 0 0 0 0"))
        self.assertEqual(hand.turn_end_captures(), ["infantry 1 captured city 2, with the bread in it"])

    def test_with_the_rule_off_the_turns_end_captures_nothing(self):
        hand, referee = position(TURN_7, TURN_8, init=INIT_BY_ORDER)
        self.assertEqual(hand.turn_end_captures(), [])
        text = hand.report("", False, [], 8, 16000)
        self.assertNotIn("As your last turn ended", text)
        self.assertIn("  1 infantry at (1,5) city: 100 HP, 3 MP, 52 rations; on city 2, which is neutral, and can "
                      "capture it\n", text)
        referee.then(TURN_8.replace("TURN 8", "TURN 9"))
        hand.end_turn()
        hand.begin_turn(referee.read())
        self.assertNotIn("As your last turn ended", hand.report("", False, [], 8, 16000))

    def test_a_turn_cut_short_says_whose_notes_these_are(self):
        hand, _ = position(TURN_6, TURN_7)
        text = hand.report("hold the ford", True, [], 8, 16000)
        self.assertIn("hold the ford\n(Your last turn ended when its budget ran out, before you called end_turn, so "
                      "these notes are from the turn before.)", text)

    def test_what_an_order_brings_into_view_is_reported_from_then_on(self):
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("SEE 12 2 K 0 4 80 0 0 0 0 33", "PART -1 4 ambush")
        orders(hand, "move 3 to 1,4")
        text = hand.report("", False, [], 8, 16000)
        self.assertIn("  12 cavalry at (0,4) plains: 80 HP, 33 rations", text)
        self.assertIn("  3 scout at (-1,4) plains: 100 HP, 0 MP, 0 rations; can attack enemy cavalry 12", text)


class Orders(unittest.TestCase):
    def test_they_are_read_as_written(self):
        hand, referee = position(TURN_1)
        referee.answer("OK 1 3 0").answer("OK 2 1 2").answer("OK 21")
        referee.answer("ERR cannot_capture unit 1 is not on a city it can capture")
        referee.answer("ERR load wagon 4 has nothing here to load")
        referee.answer("ERR built city 0 has already built this turn")
        text = hand.tool("orders", {"orders": [
            "move 1 to 1,5", "Move unit 2 to (2, 1)", "m 3 5 2", "build 0 infantry", "attack 1 9", "capture 1",
            "load 4", "dance 1", "move 1", "move 77 to 0,0", "build 0 dragon", "build 9 I", "move 4 to 9,9",
            "move 4 to 3,0", "build city 0: a P"]})
        self.assertEqual(text.splitlines(), [
            "1. move 1 to 1,5 -> moved to (1,3), on the way to (1,5); 0 MP left",
            "2. Move unit 2 to (2, 1) -> moved to (2,1); 2 MP left",
            "3. m 3 5 2 -> refused: there's no way by land: (5,2) is on landmass B, and scout 3 is on landmass A. "
            "It would have to go by transport",
            "4. build 0 infantry -> built infantry 21 on city 0; it can move and act from your next turn; the city "
            "has 202 bread left",
            "5. attack 1 9 -> refused: no enemy unit 9 is in view",
            "6. capture 1 -> refused (cannot_capture): unit 1 is not on a city it can capture",
            "7. load 4 -> refused (load): wagon 4 has nothing here to load",
            "8. dance 1 -> refused: an order starts with move, attack, capture, build, load or unload",
            "9. move 1 -> refused: move takes a unit's id and a hex, as in: move 3 to 5,2",
            "10. move 77 to 0,0 -> refused: you have no unit 77",
            "11. build 0 dragon -> refused: build takes a unit type by its code or name: I infantry, P pikeman, "
            "K cavalry, A archer, S scout, W wagon, T transport, G galley",
            "12. build 9 I -> refused: there's no city 9",
            "13. move 4 to 9,9 -> refused: (9,9) is off the map",
            "14. move 4 to 3,0 -> refused: wagon 4 is already at (3,0)",
            "15. build city 0: a P -> refused (built): city 0 has already built this turn"])
        # Only what could be an order went to the referee: the farthest step toward (1,5), and so on.
        self.assertEqual(referee.sent, ["M 1 445", "M 2 4", "B 0 I", "C 1", "L 4", "B 0 P"])
        self.assertEqual((hand.sent, hand.refused, len(hand.given)), (6, 12, 15))
        self.assertEqual(hand.given[1], ("Move unit 2 to (2, 1)", "moved to (2,1); 2 MP left"))

    def test_a_call_that_isnt_the_tools_is_said_to_be_so(self):
        hand, referee = position(TURN_1)
        wrong = "{}: these aren't the arguments the tool takes, so nothing was done"
        self.assertEqual(hand.tool("orders", {}), wrong.format("orders"))
        self.assertEqual(hand.tool("reach", {"unit": "the scout"}), wrong.format("reach"))
        self.assertEqual(hand.tool("look", [3, 0, 1]), wrong.format("look"))
        self.assertEqual(hand.tool("fly", {}), "there's no tool named fly")
        self.assertEqual(hand.tool("orders", {"orders": []}),
                         "orders takes a list of orders, one per string, and there were none")
        self.assertEqual(hand.tool("orders", {"orders": [" ", ""]}),
                         "orders takes a list of orders, one per string, and there were none")
        self.assertEqual(referee.sent, [])

    def test_several_orders_in_one_string_are_taken_apart(self):
        hand, referee = position(TURN_1)
        referee.answer("OK 2 0 5").answer("OK 21").answer("OK 2 1 2").answer("OK 2 1 2")
        self.assertEqual(hand.tool("orders", {"orders": "move 3 to 2,0\nbuild 0 W\n"}).splitlines(), [
            "1. move 3 to 2,0 -> moved to (2,0); 5 MP left",
            "2. build 0 W -> built wagon 21 on city 0; it can move and act from your next turn; the city has 202 "
            "bread left"])
        self.assertEqual(hand.tool("orders", {"orders": ["move 1 to 2,1; move 2 to 2,1"]}).splitlines(), [
            "1. move 1 to 2,1 -> moved to (2,1); 2 MP left", "2. move 2 to 2,1 -> moved to (2,1); 2 MP left"])
        self.assertEqual(referee.sent, ["M 3 3", "B 0 W", "M 1 4", "M 2 4"])

    def test_an_error_in_carrying_a_call_out_isnt_passed_off_as_the_players(self):
        hand, _ = position(TURN_1)
        with mock.patch.object(hand, "reachable", side_effect=KeyError("a bug")):
            with self.assertRaises(KeyError):
                hand.tool("reach", {"unit": 1})
            with self.assertRaises(KeyError):
                hand.tool("orders", {"orders": ["move 1 to 2,1"]})

    def test_a_call_takes_only_so_many(self):
        hand, referee = position(TURN_1)
        lines = hand.tool("orders", {"orders": ["capture 99"] * (ORDERS_MAX + 5)}).splitlines()
        self.assertEqual(len(lines), ORDERS_MAX + 1)
        self.assertEqual(lines[-1], f"The orders after these weren't carried out: a call takes {ORDERS_MAX} at most.")
        self.assertEqual((hand.refused, referee.sent), (ORDERS_MAX, []))

    def test_a_move_cut_short_says_what_it_found(self):
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("SEE 12 2 K 0 4 80 0 0 0 0 33", "PART -1 4 ambush")
        referee.answer("SEE 13 2 I 2 3 90 0 0 0 0 30", "PART 1 4 zoc")
        self.assertEqual(orders(hand, "move 3 to 1,4", "move 1 to 1,3"), [
            "didn't get away from (-1,4), with no MP left: an enemy unit was hidden in its way; now in view: enemy "
            "cavalry 12 at (0,4) with 80 HP",
            "stopped at (1,4), with no MP left: it came next to an enemy unit that was hidden; now in view: enemy "
            "infantry 13 at (2,3) with 90 HP"])
        self.assertEqual(hand.state.units[1].hex, (1, 4))
        self.assertEqual(hand.refused, 0)

    def test_a_move_that_cant_be_made_says_why(self):
        hand, referee = position(TURN_6, TURN_7)
        self.assertEqual(orders(hand, "move 5 to 6,0", "move 2 to 3,1", "move 2 to 5,5", "move 1 to 2,5",
                                "move 6 to 5,5"), [
            "refused: (6,0) is plains, which ships can't enter; the water next to it is (5,0), (5,1)",
            "refused: an enemy unit is on (3,1), and a unit can't move onto it: attack it instead",
            "refused: there's no way by land: (5,5) is on landmass B, and infantry 2 is on landmass A. It would "
            "have to go by transport",
            "refused: (2,5) is water, which land units can't enter, and no transport of yours is there to board",
            "refused: infantry 6 is aboard transport 5, and can only land on a hex next to it; none of those leads "
            "to (5,5)"])
        self.assertEqual(referee.sent, ["END 6"])
        full, referee = position(TURN_1.replace("GO", "UNIT 5 1 I 2 0 100 0 0 0 0 60\nGO"))
        self.assertEqual(orders(full, "move 5 to 3,0"), [
            "refused: (3,0) already holds 4 of your units, the most a hex takes: move one off it first"])

    def test_boarding_and_landing(self):
        hand, referee = position(TURN_6, TURN_7_CLEAR)
        referee.answer("OK 3 0 2").answer("OK 4 0 0")
        self.assertEqual(orders(hand, "move 6 to 3,0", "move 2 to 4,0"),
                         ["landed at (3,0); 2 MP left", "boarded transport 5 at (4,0)"])
        self.assertEqual(referee.sent[1:], ["M 6 3", "M 2 10"])
        self.assertEqual((hand.state.units[6].carrier, hand.state.units[2].carrier), (0, 5))
        self.assertIn("  2 infantry aboard transport 5 at (4,0): 70 HP, 0 MP, 55 rations", hand.report())

    def test_attacks(self):
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("OK 22 58").answer("OK 0 76")
        self.assertEqual(orders(hand, "attack 2 9", "attack 7 10", "attack 9 2", "attack 1 10"), [
            "hit enemy infantry 9, which has 22 HP left; infantry 2 has 58 HP",
            "destroyed enemy galley 10; galley 7 has 76 HP",
            "refused: unit 9 is the enemy's",
            "refused: no enemy unit 10 is in view"])
        self.assertEqual(referee.sent[1:], ["A 2 9", "A 7 10"])
        self.assertNotIn(10, hand.state.units)
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("OK 50 0")
        self.assertEqual(orders(hand, "attack 2 9"), [
            "hit enemy infantry 9, which has 50 HP left, and infantry 2 was destroyed when it struck back"])
        hand.end_turn()
        self.assertNotIn(2, hand.before)    # so the next report doesn't call it lost on the enemy's turn

    def test_captures(self):
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("OK 200 250")
        self.assertEqual(orders(hand, "capture 1"), ["city 2 now has 200 of the 250 capture points it takes"])
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("OK captured")
        self.assertEqual(orders(hand, "capture 1"),
                         ["captured city 2, with the bread in it; it can build from your next turn"])
        self.assertEqual((hand.state.cities[2].owner, hand.won), (1, False))

    def test_taking_the_enemys_last_city_ends_the_orders(self):
        last = TURN_7.replace("CITY 1 2 0 0 0", "CITY 1 1 0 0 90").replace("CITY 2 0 1 100 0", "CITY 2 2 1 200 0") \
                     .replace("CITY 3 2 0 0 0", "CITY 3 1 0 0 0")
        hand, referee = position(TURN_6, last)
        referee.answer("OK captured")
        self.assertEqual(orders(hand, "capture 1", "move 4 to 1,1"),
                         ["captured city 2, the enemy's last: you have won"])
        self.assertTrue(hand.won)
        self.assertEqual(referee.sent[1:], ["C 1"])

    def test_building(self):
        hand, referee = position(TURN_1)
        referee.answer("OK 21")
        self.assertEqual(orders(hand, "build 0 G", "move 21 to 4,1"), [
            "built galley 21 on the water at (4,0), next to city 0; it can move and act from your next turn; the "
            "city has 102 bread left",
            "refused: galley 21 was built this turn, and can move from your next turn"])
        self.assertEqual(hand.tool("reach", {"unit": 21}),
                         "galley 21 at (4,0) was built this turn: it can move and act from your next turn.")
        self.assertIn("  21 galley at (4,0) water: 100 HP, 0 MP, 60 rations; built this turn", hand.report())

    def test_a_wagon_loads_and_unloads(self):
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("OK 180 0 0")
        self.assertEqual(orders(hand, "load 4"), ["wagon 4 now carries 180 wheat and 0 bread; site 0 has 0 wheat left"])
        home = TURN_1.replace("UNIT 4 1 W 3 0 100 0 0 0 0 60", "UNIT 4 1 W 3 0 100 0 0 180 0 60")
        hand, referee = position(home)
        referee.answer("OK 0 0 482").answer("OK 0 100 382")
        self.assertEqual(orders(hand, "unload 4", "load 4 100"), [
            "wagon 4 now carries 0 wheat and 0 bread; city 0 has 482 bread",
            "wagon 4 now carries 0 wheat and 100 bread; city 0 has 382 bread"])
        self.assertEqual(referee.sent, ["U 4", "L 4 100"])

    def test_the_game_ending_on_an_order(self):
        hand, referee = position(TURN_6, TURN_7)
        referee.answer("GAMEOVER 2 elimination")
        with self.assertRaises(bb.GameOver):
            hand.tool("orders", {"orders": ["attack 2 9"]})
        self.assertEqual(hand.over, (2, "elimination"))


class Questions(unittest.TestCase):
    """The tools that only answer. None of them sends the referee anything."""

    def setUp(self):
        self.hand, self.referee = position(TURN_6, TURN_7)

    def tearDown(self):
        self.assertEqual(self.referee.sent, ["END 6"])

    def test_reach(self):
        hand = self.hand
        self.assertEqual(hand.tool("reach", {"unit": 2}),
                         "infantry 2 at (2,1) has 3 MP, and can end its move on 16 hexes: (2,0). (3,0)C* (1,1)f "
                         "(1,2)R (2,2).* (1,0). (0,1). (0,2). (0,3). (1,3). (0,0). (-1,2). (-1,3). (-1,4). (0,4). "
                         "(1,4).\n"
                         "From where it stands it can attack enemy infantry 9 at (3,1): it would be left with 22 "
                         "HP, and infantry 2 with 58.")
        self.assertEqual(hand.tool("reach", {"unit": 1}).splitlines()[1],
                         "After a move it could attack enemy infantry 9 at (3,1), from (2,2).")
        # The transport is hemmed in: the one hex of water it can enter is next to the enemy galley.
        self.assertEqual(hand.tool("reach", {"unit": 5}),
                         "transport 5 at (4,0) has 5 MP, and can end its move on 1 hex: (4,1)~*")
        self.assertEqual(hand.tool("reach", {"unit": 6}),
                         "infantry 6 at (4,0), aboard transport 5, can land on: (3,0)C*")
        self.assertEqual(hand.tool("reach", {"unit": 7}).splitlines()[1:], [
            "From where it stands it can attack enemy infantry 9 at (3,1): it would be left with 35 HP, and galley "
            "7 would take no damage.",
            "From where it stands it can attack enemy galley 10 at (5,0): it would be left with 45 HP, and galley 7 "
            "with 76."])
        self.assertEqual(hand.tool("reach", {"unit": 9}), "you have no unit 9")

    def test_reach_shows_a_transport_to_board(self):
        hand, _ = position(TURN_6, TURN_7_CLEAR)
        self.assertIn("It can board transport 5 at (4,0).", hand.tool("reach", {"unit": 2}).splitlines())

    def test_route(self):
        hand, route = self.hand, lambda unit, q, r: self.hand.tool("route", {"unit": unit, "q": q, "r": r})
        self.assertEqual(route(1, 3, 0),
                         "infantry 1 at (1,5) to (3,0): 5 MP of movement by land, with 3 MP a turn. It would "
                         "arrive in about 2 turns, counting this one, if nothing is in the way. This turn it can "
                         "get as far as (1,2).")
        self.assertEqual(route(4, 1, 1), "wagon 4 at (1,2) to (1,1): 2 MP of movement by land, with 4 MP a turn. "
                                         "It can get there this turn.")
        self.assertEqual(route(2, 5, 2), "infantry 2 at (2,1) to (5,2): there's no way by land: (5,2) is on "
                                         "landmass B, and infantry 2 is on landmass A. It would have to go by "
                                         "transport.")
        self.assertEqual(route(1, 2, 5), "(2,5) is water, which land units can't enter, and no transport of yours "
                                         "is there to board.")
        # Boarding is two steps away, but the first is beside the enemy, and ends the move.
        self.assertEqual(route(2, 4, 0),
                         "infantry 2 at (2,1) to (4,0): 2 MP of movement by land, with 3 MP a turn. It would "
                         "arrive in about 2 turns, counting this one, if nothing is in the way. This turn it can "
                         "get as far as (3,0). The last step boards the transport there, if it has room.")
        self.assertEqual(route(6, 5, 2), "infantry 6 is aboard transport 5 at (4,0). It goes where the transport "
                                         "goes, and can land on (3,0).")
        self.assertEqual(route(7, 3, 0), "(3,0) is city, which ships can't enter. The water next to it is (4,0).")
        self.assertEqual(route(7, 3, 5), "galley 7 at (4,1) to (3,5): 4 MP of movement by water, with 5 MP a turn. "
                                         "It can get there this turn.")
        self.assertEqual(route(7, 4, 1), "galley 7 is already at (4,1).")
        self.assertEqual(route(7, 9, 9), "(9,9) is off the map")
        self.assertEqual(hand.tool("route", {"unit": 9, "q": 0, "r": 0}), "you have no unit 9")

    def test_forecast(self):
        hand = self.hand
        ask = lambda attacker, target, q=None, r=None: hand.tool(      # noqa: E731
            "forecast", {"attacker": attacker, "target": target, "from_q": q, "from_r": r})
        # 55 x 70% = 38 off its 60 HP. It strikes back with 55 x 22% = 12, or 8 at a unit in a city.
        self.assertEqual(hand.predict(hand.state.units[2], hand.state.units[9]), (22, 58))
        self.assertEqual(ask(2, 9), "infantry 2, with 70 HP, attacking enemy infantry 9, with 60 HP and 0% defense, "
                                    "from (2,1): it would be left with 22 HP, and infantry 2 with 58.")
        self.assertEqual(ask(2, 9, 3, 0), "infantry 2, with 70 HP, attacking enemy infantry 9, with 60 HP and 0% "
                                          "defense, from (3,0): it would be left with 22 HP, and infantry 2 with "
                                          "62. It can get to (3,0) this turn.")
        self.assertEqual(ask(2, 10), "an infantry can't attack a galley: its base damage against one is 0")
        self.assertEqual(ask(1, 9), "enemy infantry 9 at (3,1) is 4 hexes from (1,5), and an infantry attacks at a "
                                    "distance of 1")
        self.assertEqual(ask(6, 9), "infantry 6 is aboard a transport, and can't attack until it lands.")
        self.assertEqual(ask(2, 1), "no enemy unit 1 is in view")
        self.assertEqual(ask(9, 2), "you have no unit 9")

    def test_look(self):
        hand = self.hand
        self.assertEqual(hand.tool("look", {"q": 4, "r": 0, "radius": 1}).splitlines(), [
            "(3,0) city; city 0, yours, a port, 140 bread",
            "(4,0) water; transport 5 with 100 HP; infantry 6 with 100 HP, aboard transport 5",
            "(5,0) water; enemy galley 10 with 100 HP",
            "(3,1) plains; enemy infantry 9 with 60 HP",
            "(4,1) water; galley 7 with 100 HP"])
        self.assertEqual(hand.tool("look", {"q": 6, "r": 3, "radius": 0}),
                         "(6,3) site; site 1, pile not in view; not in view")
        self.assertEqual(hand.tool("look", {"q": 2, "r": 2, "radius": 99}),
                         hand.tool("look", {"q": 2, "r": 2, "radius": 3}))
        self.assertEqual(hand.tool("look", {"q": 0, "r": 9, "radius": 1}), "(0,9) is off the map")


class WhatComesIntoViewInATurn(unittest.TestCase):
    """A turn's message gives 0 for what a city or a site out of view holds,
    and nothing more is said when an order brings it into view. That 0 isn't
    a number to tell a player."""

    @staticmethod
    def look(hand, q, r):
        return hand.tool("look", {"q": q, "r": r, "radius": 0})

    def test_what_they_hold_isnt_known_until_the_next_turn(self):
        hand, referee = position(TURN_1.replace("CITY 3 0 0 0 0", "CITY 3 2 0 0 0"))
        self.assertEqual(self.look(hand, 1, 5), "(1,5) city; city 2, neutral, a port, not in view; not in view")
        self.assertEqual(self.look(hand, 6, 3), "(6,3) site; site 1, pile not in view; not in view")
        # From the hill the scout sees a neutral port with an enemy on it, a city of the enemy's, and the far site.
        referee.answer("SEE 9 2 I 1 5 100 0 0 0 0 60", "OK 2 3 2")
        orders(hand, "move 3 to 2,3")
        seen = {
            (1, 5): "(1,5) city; city 2, neutral, a port, bread and capture progress not known until your next turn; "
                    "enemy infantry 9 with 100 HP",
            (5, 5): "(5,5) city; city 3, the enemy's, bread not known until your next turn",
            (6, 3): "(6,3) site; site 1, pile not known until your next turn"}
        self.assertEqual({at: self.look(hand, *at) for at in seen}, seen)
        self.assertIn("  site 1 at (6,3): grows 50 a round up to 1500; pile not known until your next turn\n",
                      hand.report())
        # What was in view as the turn began is known, and some of it is really empty.
        self.assertEqual(self.look(hand, 5, 2), "(5,2) city; city 1, the enemy's, a port, 0 bread")
        self.assertEqual(self.look(hand, 1, 2), "(1,2) site; site 0, 0 wheat piled")
        self.assertIn("city 0, yours, a port, 302 bread; ", self.look(hand, 3, 0))

        referee.then(TURN_2.replace("UNIT 3 1 S 3 0", "UNIT 3 1 S 2 3").replace("CITY 2 0 0 0 0", "CITY 2 0 2 100 0")
                     .replace("CITY 3 0 0 0 0", "CITY 3 2 0 0 340").replace("SITE 1 0 0 0 0", "SITE 1 0 0 0 100")
                     .replace("GO\n", "UNIT 9 2 I 1 5 100 0 0 0 0 60\nGO\n"))
        hand.end_turn()
        hand.begin_turn(referee.read())
        self.assertEqual([self.look(hand, *at) for at in seen], [
            "(1,5) city; city 2, neutral, a port, 0 bread; the enemy has 100 of the 250 capture points it takes; "
            "enemy infantry 9 with 100 HP",
            "(5,5) city; city 3, the enemy's, 340 bread",
            "(6,3) site; site 1, 100 wheat piled"])
        self.assertNotIn("not known", hand.report())

    def test_a_wagon_that_loads_there_tells_what_is_left(self):
        hand, referee = position(TURN_1.replace("UNIT 4 1 W 3 0", "UNIT 4 1 W 6 0"))
        referee.answer("OK 6 3 1").answer("ERR no_goods there is nothing to load").answer("OK 60 0 40")
        orders(hand, "move 4 to 6,3")
        unknown = "(6,3) site; site 1, pile not known until your next turn; wagon 4 with 100 HP"
        self.assertEqual(self.look(hand, 6, 3), unknown)
        orders(hand, "load 4")          # refused, so it tells nothing
        self.assertEqual(self.look(hand, 6, 3), unknown)
        self.assertEqual(orders(hand, "load 4 60"),
                         ["wagon 4 now carries 60 wheat and 0 bread; site 1 has 40 wheat left"])
        self.assertEqual(self.look(hand, 6, 3), "(6,3) site; site 1, 40 wheat piled; wagon 4 with 100 HP")

    def test_a_city_taken_on_sight(self):
        hand, referee = position(
            TURN_1.replace("UNIT 1 1 I 3 0", "UNIT 1 1 I 2 2").replace("UNIT 2 1 I 3 0", "UNIT 2 1 I 2 2")
                  .replace("UNIT 4 1 W 3 0 100 0 0 0", "UNIT 4 1 W 1 2 100 0 0 90"))
        referee.answer("OK 1 5 0").answer("OK 200 250").answer("OK 1 5 0").answer("OK captured")
        referee.answer("OK 1 5 1").answer("OK 0 0 130")
        orders(hand, "move 1 to 1,5", "capture 1")
        self.assertEqual(self.look(hand, 1, 5),
                         "(1,5) city; city 2, neutral, a port, bread not known until your next turn; you have 200 of "
                         "the 250 capture points it takes; infantry 1 with 100 HP")
        orders(hand, "move 2 to 1,5", "capture 2")
        self.assertEqual(self.look(hand, 1, 5),
                         "(1,5) city; city 2, yours, a port, bread not known until your next turn; infantry 1 with "
                         "100 HP; infantry 2 with 100 HP")
        # Wheat brought there tells what the city has.
        self.assertEqual(orders(hand, "move 4 to 1,5", "unload 4")[1],
                         "wagon 4 now carries 0 wheat and 0 bread; city 2 has 130 bread")
        self.assertIn("city 2, yours, a port, 130 bread; ", self.look(hand, 1, 5))


class Model:
    """A model that says what a test gives it."""

    def __init__(self, *replies):
        self.replies = deque(replies)
        self.begun, self.reports, self.told, self.asked = None, [], [], []

    def begin(self, instructions, tools):
        self.begun = (instructions, tools)

    def turn(self, report):
        self.reports.append(report)

    def tell(self, results, note=""):
        self.told.append((results, note))

    def ask(self, max_tokens):
        self.asked.append(max_tokens)
        reply = self.replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply


def say(*calls, output=100, complete=True, **usage):
    """A model's reply: its calls as (tool, arguments), and what it used."""
    return Reply([Call(f"call{i}", name, arguments) for i, (name, arguments) in enumerate(calls)],
                 Usage(output=output, **usage), complete)


def end(notes=""):
    return "end_turn", {"notes": notes}


def give(*given):
    return "orders", {"orders": list(given)}


class Turns(unittest.TestCase):
    def setUp(self):
        self.directory = Path(entered(self, tempfile.TemporaryDirectory()))
        entered(self, contextlib.redirect_stderr(io.StringIO()))

    def player(self, referee, *replies, **settings):
        self.model = Model(*replies)
        return Player({"id": "test", "model": "stand-in", **settings}, referee.read, referee.write,
                      model=self.model, journal=Journal(self.directory))

    def records(self, name):
        return [json.loads(line) for line in (self.directory / name).read_text(encoding="utf-8").splitlines()]

    def summary(self):
        return json.loads((self.directory / "summary.json").read_text(encoding="utf-8"))

    def test_a_turn(self):
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2").then("GAMEOVER 1 cities")
        player = self.player(referee,
                             say(("reach", {"unit": 1}), give("move 1 to 2,1"), output=300, input=900, cached=800,
                                 reasoning=200),
                             say(end("go south"), input=1200))
        player.play()
        self.assertEqual(referee.sent, ["READY", "M 1 4", "END 1"])
        self.assertIsNone(player.stopped)
        # The model was given the rules and its tools once, and the report at the turn's start.
        instructions, listed = self.model.begun
        self.assertIn("== Winning ==", instructions)
        self.assertEqual([t["name"] for t in listed], ["orders", "end_turn", "reach", "route", "forecast", "look"])
        self.assertEqual((self.directory / "briefing.txt").read_text(encoding="utf-8"), instructions)
        self.assertTrue(self.model.reports[0].startswith("Round 1 of 300. You are player 1."))
        # It asks with what is left of the turn's tokens, and is told the results and what is left then.
        self.assertEqual(self.model.asked, [32000, 31700])
        (results, note), = self.model.told
        self.assertEqual(results[0][0], "call0")
        self.assertTrue(results[0][1].startswith("infantry 1 at (3,0) has 3 MP"))
        self.assertEqual(results[1], ("call1", "1. move 1 to 2,1 -> moved to (2,1); 2 MP left"))
        self.assertEqual(note, "[This turn you have 7 replies and about 31,700 tokens left.]")
        self.assertEqual((player.notes, player.cut_short), ("go south", False))
        # The game's record.
        turn, = self.records("turns.jsonl")
        self.assertEqual((turn["round"], turn["ended"], turn["replies"], turn["refused"], turn["notes"]),
                         (1, "player", 2, 0, "go south"))
        self.assertEqual(turn["orders"], [["move 1 to 2,1", "moved to (2,1); 2 MP left"]])
        self.assertEqual(turn["usage"], {"input": 2100, "cached": 800, "written": 0, "output": 400, "reasoning": 200})
        self.assertEqual(turn["report"], self.model.reports[0])
        first, second = self.records("calls.jsonl")
        self.assertEqual([call["tool"] for call in first["calls"]], ["reach", "orders"])
        self.assertEqual(second["calls"], [{"tool": "end_turn", "arguments": {"notes": "go south"},
                                            "result": "Your turn is over."}])
        summary = self.summary()
        self.assertEqual(summary["result"], {"winner": 1, "reason": "cities"})
        self.assertEqual((summary["stopped"], summary["player"], summary["round"]), (None, 1, 1))
        totals = summary["totals"]
        self.assertEqual((totals["turns"], totals["replies"], totals["orders"], totals["refused"], totals["sent"]),
                         (1, 2, 1, 0, 1))
        self.assertEqual(totals["ended"], {"player": 1})
        self.assertEqual(totals["usage"]["output"], 400)

    def test_the_summary_is_rewritten_though_another_program_is_reading_it(self):
        # As the command that plays the game does, to say how it stands. Windows doesn't replace a file that is open.
        journal = Journal(self.directory)
        journal.summary({"round": 1})
        reader = open(self.directory / "summary.json", encoding="utf-8")
        threading.Timer(0.3, reader.close).start()
        journal.summary({"round": 2})
        self.assertEqual((self.summary(), [path.name for path in self.directory.iterdir()]), ({"round": 2}, ["summary.json"]))
        # One that never lets go of it is an error in the end.
        with mock.patch.object(Path, "replace", side_effect=PermissionError("in use")) as replace, \
                mock.patch("bench.player.time.sleep") as sleep, self.assertRaises(PermissionError):
            journal.summary({"round": 3})
        self.assertEqual((replace.call_count, sleep.call_count), (201, 200))

    def test_the_next_turn_is_told_the_notes_and_the_orders(self):
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2").then(TURN_2).then("GAMEOVER 0 draw")
        player = self.player(referee, say(give("move 1 to 2,1"), end("hold (2,1)")), say(end("still holding")))
        player.play()
        self.assertEqual(referee.sent, ["READY", "M 1 4", "END 1", "END 2"])
        self.assertIn("Your notes from last turn:\nhold (2,1)\n\nYour orders last turn:\n"
                      "  move 1 to 2,1 -> moved to (2,1); 2 MP left\n", self.model.reports[1])
        self.assertEqual(player.notes, "still holding")
        self.assertEqual(self.summary()["result"], {"winner": 0, "reason": "draw"})

    def test_a_turn_ends_when_its_replies_run_out(self):
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2").then(TURN_2).then("GAMEOVER 0 draw")
        player = self.player(referee, say(("look", {"q": 3, "r": 0, "radius": 1})), say(give("move 1 to 2,1")),
                             say(end("second turn")), limits={"replies": 2})
        player.play()
        self.assertEqual(referee.sent, ["READY", "M 1 4", "END 1", "END 2"])    # the orders given stand
        self.assertEqual(self.model.told[0][1], "[This turn you have 1 reply and about 31,900 tokens left. Give any "
                                                "orders you still have, and call end_turn, in that reply.]")
        self.assertEqual(len(self.model.told), 1)       # nothing is told after the last reply
        first, second = self.records("turns.jsonl")
        self.assertEqual((first["ended"], first["notes"], second["ended"]), ("replies", None, "player"))
        self.assertIn("(none)\n(Your last turn ended when its budget ran out", self.model.reports[1])
        self.assertEqual(self.summary()["totals"]["ended"], {"replies": 1, "player": 1})

    def test_a_turn_ends_when_its_tokens_run_out(self):
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2").then(TURN_2).answer("OK 2 0 2").then("GAMEOVER 0 draw")
        player = self.player(referee,
                             say(give("move 1 to 2,1"), output=700),                    # 300 left: too few to go on
                             say(give("move 1 to 2,0"), output=200, complete=False),    # cut off: what it gave stands
                             limits={"tokens": 1000})
        player.play()
        self.assertEqual(referee.sent, ["READY", "M 1 4", "END 1", "M 1 2", "END 2"])
        self.assertEqual(self.model.asked, [1000, 1000])
        self.assertEqual([turn["ended"] for turn in self.records("turns.jsonl")], ["tokens", "tokens"])
        self.assertEqual(self.model.told, [])

    def test_a_reply_with_no_call_ends_the_turn(self):
        referee = Referee(INIT, TURN_1).then("GAMEOVER 0 draw")
        self.player(referee, say()).play()
        self.assertEqual(referee.sent, ["READY", "END 1"])
        self.assertEqual(self.records("turns.jsonl")[0]["ended"], "silent")

    def test_a_turn_ends_when_its_time_runs_out(self):
        referee = Referee(INIT, TURN_1).then("GAMEOVER 0 draw")
        self.player(referee, limits={"seconds": -1}).play()
        self.assertEqual(referee.sent, ["READY", "END 1"])
        self.assertEqual((self.records("turns.jsonl")[0]["ended"], self.model.asked), ("time", []))

    def test_minute_deadline_stops_a_batch_and_discards_late_notes(self):
        referee = Referee(INIT, TURN_1).answer("OK 9").then(TURN_1.replace("TURN 1", "TURN 2")).then("GAMEOVER 0 draw")
        player = self.player(referee, say(give("build 0 I", "move 1 to 2,1"), end("late")), say(end("on time")),
                             turn_clock=True, limits={"seconds": 60})
        now = [0]

        def write(line):
            referee.write(line)
            if line == "B 0 I":
                now[0] = 60

        player.hand.write = write
        with mock.patch("time.monotonic", lambda: now[0]):
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(referee.sent, ["READY", "B 0 I", "END 1", "END 2"])
        self.assertEqual(player.totals["ended"], {"time": 1, "player": 1})
        self.assertEqual(player.notes, "on time")
        briefing, tools = self.model.begun
        self.assertIn("60 seconds per turn with no time bank", briefing)
        self.assertEqual([t["name"] for t in tools], ["orders", "end_turn", "reach", "route", "forecast", "look"])
        self.assertIn("seconds remaining", self.model.reports[0])
        self.assertIn("built infantry 9", self.model.reports[1])
        self.assertNotIn("late", self.model.reports[1])

    def test_minute_late_reply_cannot_replace_notes(self):
        referee = Referee(INIT, TURN_1).then("GAMEOVER 0 draw")
        player = self.player(referee, turn_clock=True, limits={"seconds": 60})
        now = [0]

        def late(tokens):
            now[0] = 60
            return say(end("late"))

        self.model.ask = late
        with mock.patch("time.monotonic", lambda: now[0]):
            player.play()
        self.assertIsNone(player.stopped)
        self.assertEqual(referee.sent, ["READY", "END 1"])
        self.assertEqual((player.notes, player.cut_short), ("", "time"))

    def test_nothing_is_done_after_end_turn(self):
        referee = Referee(INIT, TURN_1).then("GAMEOVER 0 draw")
        self.player(referee, say(end("done"), give("move 1 to 2,1"))).play()
        self.assertEqual(referee.sent, ["READY", "END 1"])
        self.assertEqual(self.records("calls.jsonl")[0]["calls"][1]["result"], "Not done: your turn was already over.")

    def test_a_call_that_cant_be_read_is_said_to_be_so(self):
        referee = Referee(INIT, TURN_1).then("GAMEOVER 0 draw")
        self.player(referee, say(("orders", None)), say(end())).play()
        self.assertEqual(self.model.told[0][0], [("call0", "orders: its arguments couldn't be read, so nothing was done")])

    def test_notes_are_kept_to_their_length(self):
        referee = Referee(INIT, TURN_1).then("GAMEOVER 0 draw")
        player = self.player(referee, say(end("x" * 50)), limits={"notes": 20})
        player.play()
        self.assertEqual(player.notes, "x" * 20)

    def test_the_game_ending_in_a_turn(self):
        referee = Referee(INIT, TURN_6.replace("TURN 6", "TURN 1")).answer("GAMEOVER 1 elimination")
        player = self.player(referee, say(give("capture 1")))
        player.play()
        self.assertEqual(referee.sent, ["READY", "C 1"])
        self.assertIsNone(player.stopped)
        self.assertEqual(self.summary()["result"], {"winner": 1, "reason": "elimination"})
        self.assertEqual(self.records("turns.jsonl")[0]["ended"], "over")

    def test_a_game_won_by_a_capture(self):
        last = TURN_7.replace("TURN 7", "TURN 1").replace("CITY 1 2 0 0 0", "CITY 1 1 0 0 90") \
                     .replace("CITY 2 0 1 100 0", "CITY 2 2 1 200 0").replace("CITY 3 2 0 0 0", "CITY 3 1 0 0 0")
        referee = Referee(INIT, last).answer("OK captured").then("GAMEOVER 1 elimination")
        player = self.player(referee, say(give("capture 1", "move 4 to 1,1"), ("reach", {"unit": 2})))
        player.play()
        self.assertEqual(referee.sent, ["READY", "C 1", "END 1"])
        self.assertEqual(self.records("turns.jsonl")[0]["ended"], "won")
        self.assertEqual(self.records("calls.jsonl")[0]["calls"][1]["result"], "Not done: your turn was already over.")
        self.assertEqual(self.summary()["result"], {"winner": 1, "reason": "elimination"})

    def test_a_model_that_cant_be_asked_stops_the_game(self):
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2")
        player = self.player(referee, say(give("move 1 to 2,1")), ModelError("the account has no credit for this model"))
        player.play()
        self.assertEqual(player.stopped, "the account has no credit for this model")
        self.assertEqual(referee.sent, ["READY", "M 1 4"])      # no END: the player has left the game
        summary = self.summary()
        self.assertEqual((summary["stopped"], summary["result"]), ("the account has no credit for this model", None))
        self.assertEqual(self.records("turns.jsonl")[0]["ended"], "stopped")

    def test_a_game_stops_at_its_cost(self):
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2")
        player = self.player(referee, say(give("move 1 to 2,1"), output=1000, input=1000),
                             prices={"input": 1.0, "output": 1.0}, max_cost=0.001)
        player.play()
        self.assertEqual(player.stopped, "the game has cost more than $0.001, the most it was allowed")
        self.assertEqual(referee.sent, ["READY", "M 1 4"])

    def test_an_error_of_the_players_own_stops_the_game(self):
        referee = Referee(INIT, TURN_1)
        player = self.player(referee, say(("reach", {"unit": 1})))
        with mock.patch.object(Hand, "reachable", side_effect=KeyError("a bug")):
            player.play()
        self.assertEqual(player.stopped, "an error in the player: KeyError: 'a bug'")
        self.assertIn("KeyError", (self.directory / "player.log").read_text(encoding="utf-8"))

    def test_only_the_strategic_rules_are_played(self):
        referee = Referee(INIT.replace("RULE supply 1", "RULE supply 0"), TURN_1)
        player = self.player(referee)
        player.play()
        self.assertIn("strategic rules", player.stopped)
        self.assertEqual(referee.sent, [])


class Api:
    """A stand-in for the provider on this machine. It answers each request
    with the next response a test gave it, a body or (status, body, headers),
    and the last again after that."""

    def __init__(self, *responses):
        self.responses, self.requests = deque(responses), []

    def __enter__(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                api.requests.append((self.path, dict(self.headers), json.loads(body)))
                response = api.responses.popleft() if len(api.responses) > 1 else api.responses[0]
                status, answer, headers = response if isinstance(response, tuple) else (200, response, {})
                data = json.dumps(answer).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/responses"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def model(self, **options):
        self.waits = []
        return OpenAI("gpt-test", KEY, url=self.url, sleep=self.waits.append, **options)


KEY = "sk-test-0123456789abcdef"
REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAA"}
USAGE = {"input_tokens": 900, "input_tokens_details": {"cached_tokens": 800, "cache_write_tokens": 50},
         "output_tokens": 300, "output_tokens_details": {"reasoning_tokens": 200}, "total_tokens": 1200}


def called(name, arguments, call_id="call_1", status="completed"):
    return {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id, "name": name,
            "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments), "status": status}


def response(*output, status="completed", usage=USAGE):
    return {"id": "resp_1", "status": status, "output": list(output), "usage": usage}


class TheModelsApi(unittest.TestCase):
    def test_a_turn_is_sent_whole_each_time_and_nothing_is_kept_there(self):
        first = response(REASONING, called("orders", {"orders": ["move 1 to 2,1"]}))
        with Api(first, response(called("end_turn", {"notes": "n"}, "call_2"))) as api:
            model = api.model(effort="low", cache_key="game-1")
            model.begin("The rules.", tools(2000))
            model.turn("Round 1.")
            reply = model.ask(16000)
            self.assertEqual(reply.calls, [Call("call_1", "orders", {"orders": ["move 1 to 2,1"]})])
            self.assertEqual(reply.usage, Usage(input=900, cached=800, written=50, output=300, reasoning=200))
            self.assertTrue(reply.complete)
            model.tell([("call_1", "moved")], "[7 replies left]")
            self.assertEqual(model.ask(15700).calls, [Call("call_2", "end_turn", {"notes": "n"})])
        (path, headers, body), (_, _, second) = api.requests
        self.assertEqual((path, headers["Authorization"]), ("/v1/responses", "Bearer " + KEY))
        self.assertEqual({k: v for k, v in body.items() if k not in ("tools", "input")}, {
            "model": "gpt-test", "instructions": "The rules.", "tool_choice": "required", "parallel_tool_calls": True,
            "max_output_tokens": 16000, "store": False, "include": ["reasoning.encrypted_content"],
            "reasoning": {"effort": "low"}, "prompt_cache_key": "game-1"})
        self.assertEqual(body["input"], [{"role": "user", "content": "Round 1."}])
        self.assertEqual([t["name"] for t in body["tools"]], ["orders", "end_turn", "reach", "route", "forecast", "look"])
        self.assertTrue(all(t["type"] == "function" and t["strict"] is True for t in body["tools"]))
        # The second request carries the turn so far: the model's own output as it came, then the result.
        self.assertEqual(second["max_output_tokens"], 15700)
        self.assertEqual(second["input"], [
            {"role": "user", "content": "Round 1."}, REASONING, first["output"][1],
            {"type": "function_call_output", "call_id": "call_1", "output": "moved\n\n[7 replies left]"}])
        # The next turn starts afresh.
        model.turn("Round 2.")
        self.assertEqual(model.items, [{"role": "user", "content": "Round 2."}])

    def test_a_reply_cut_off_keeps_only_its_whole_calls(self):
        cut = response(REASONING, called("orders", {"orders": ["capture 1"]}),
                       called("orders", '{"orders": ["move 1 t', "call_2", status="incomplete"), status="incomplete")
        with Api(cut) as api:
            model = api.model()
            model.turn("Round 1.")
            reply = model.ask(500)
        self.assertEqual((reply.complete, [call.id for call in reply.calls]), (False, ["call_1"]))
        self.assertNotIn("reasoning", api.requests[0][2])       # no effort was asked for

    def test_arguments_that_arent_an_object_are_left_unread(self):
        with Api(response(called("orders", '{"orders": ['), called("reach", "[1]", "call_2"),
                          {"type": "message", "content": [{"type": "output_text", "text": "I move."}]})) as api:
            model = api.model()
            model.turn("Round 1.")
            reply = model.ask(500)
        self.assertEqual([call.arguments for call in reply.calls], [None, None])
        self.assertEqual(reply.text, "I move.")

    def test_trouble_that_passes_is_waited_out(self):
        busy = (429, {"error": {"message": "Rate limit reached", "code": "rate_limit_exceeded"}}, {"retry-after": "7"})
        down = (503, {"error": {"message": "overloaded"}}, {})
        logged = []
        with Api(busy, down, response(called("end_turn", {"notes": ""}))) as api:
            model = api.model(log=logged.append)
            model.turn("Round 1.")
            self.assertEqual(len(model.ask(500).calls), 1)
        self.assertEqual(len(api.requests), 3)
        self.assertEqual(api.waits, [7.0, 4.0])     # what the API asked for, then the client's own next wait
        self.assertEqual(logged[0], "the model's API: HTTP 429: Rate limit reached; trying again in 7 s")

    def test_trouble_that_lasts_ends_the_game(self):
        with Api((500, {"error": {"message": "server error"}}, {})) as api:
            model = api.model(patience=0)
            model.turn("Round 1.")
            with self.assertRaisesRegex(ModelError, r"has been failing for \d+ seconds \(HTTP 500: server error\)"):
                model.ask(500)
        self.assertGreaterEqual(len(api.requests), 2)

    def test_a_request_the_api_refuses_isnt_tried_again(self):
        refused = (401, {"error": {"message": f"Incorrect API key provided: {KEY}.", "code": "invalid_api_key"}}, {})
        broke = (429, {"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}}, {})
        for answer, said in ((refused, "refused the request (HTTP 401: Incorrect API key provided: [key].)"),
                             (broke, "the account has no credit for this model (HTTP 429: You exceeded your current "
                                     "quota)")):
            with Api(answer) as api:
                model = api.model()
                model.turn("Round 1.")
                with self.assertRaises(ModelError) as raised:
                    model.ask(500)
            self.assertIn(said, str(raised.exception))
            self.assertNotIn(KEY, str(raised.exception))
            self.assertEqual((len(api.requests), api.waits), (1, []))

    def test_a_reply_that_failed_ends_the_game(self):
        for answer, said in (({"status": "failed", "error": {"message": "the model broke"}, "output": []},
                              "the model broke"),
                             ({"status": "failed", "error": "it broke", "output": []}, "it broke"),
                             ({"status": "failed", "output": []}, "no reason given")):
            with Api(answer) as api:
                model = api.model()
                model.turn("Round 1.")
                with self.assertRaisesRegex(ModelError, "the model's reply failed: " + said):
                    model.ask(500)

    def test_an_answer_that_isnt_a_response_is_asked_for_again(self):
        with Api([], response(called("end_turn", {"notes": ""}))) as api:
            model = api.model()
            model.turn("Round 1.")
            self.assertEqual(len(model.ask(500).calls), 1)
        self.assertEqual((len(api.requests), api.waits), (2, [2.0]))

    def test_the_key_goes_nowhere_a_response_sends_it(self):
        with Api((307, {}, {"Location": "/elsewhere"})) as api:
            api.responses[0] = (307, {}, {"Location": api.url.replace("/v1/responses", "/elsewhere")})
            model = api.model()
            model.turn("Round 1.")
            with self.assertRaisesRegex(ModelError, "HTTP 307"):
                model.ask(500)
        self.assertEqual([path for path, _, _ in api.requests], ["/v1/responses"])

    def test_the_check_is_a_turn_in_small(self):
        with Api(response(called("ping", {"word": "ready"})), response(called("ping", {"word": "ready"}, "call_2"))) as api:
            used = api.model().check()
        self.assertEqual((used.input, used.output), (1800, 600))
        self.assertEqual(api.requests[1][2]["input"][-1],
                         {"type": "function_call_output", "call_id": "call_1", "output": "pong"})
        with Api(response({"type": "message", "content": [{"type": "output_text", "text": "ready"}]})) as api:
            with self.assertRaisesRegex(ModelError, "without calling its tool"):
                api.model().check()

    def test_cost(self):
        prices = {"input": 0.10, "cached": 0.01, "written": 0.125, "output": 0.50}
        usage = Usage(input=1_000_000, cached=600_000, written=100_000, output=200_000, reasoning=150_000)
        self.assertAlmostEqual(cost(usage, prices), 0.03 + 0.006 + 0.0125 + 0.10)
        # Without prices of their own, cached and written input cost what other input does.
        self.assertAlmostEqual(cost({"input": 1_000_000, "cached": 600_000, "written": 0, "output": 0},
                                    {"input": 2.0, "output": 8.0}), 2.0)

    def test_the_key_comes_from_the_environment_and_goes_to_the_provider(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": KEY}):
            model = make({"provider": "openai", "model": "gpt-test", "effort": "low", "id": "game-1",
                          "url": "http://elsewhere.example/v1"})
        self.assertEqual((model.url, model.key, model.effort, model.cache_key),
                         ("https://api.openai.com/v1/responses", KEY, "low", "game-1"))
        with mock.patch.dict(os.environ):
            os.environ.pop("OPENAI_API_KEY", None)
            with self.assertRaisesRegex(ModelError, "OPENAI_API_KEY isn't set"):
                make({"provider": "openai", "model": "gpt-test"})
        with self.assertRaisesRegex(ModelError, "no provider 'acme'"):
            make({"provider": "acme"})

    def test_a_turn_through_the_api(self):
        """The player, the client and the game together, with only the provider stood in for."""
        referee = Referee(INIT, TURN_1).answer("OK 2 1 2").then("GAMEOVER 1 cities")
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()), \
                Api(response(REASONING, called("orders", {"orders": ["move 1 to 2,1"]})),
                    response(called("end_turn", {"notes": "go south"}, "call_2"))) as api:
            player = Player({"id": "test", "model": "gpt-test", "prices": {"input": 0.1, "output": 0.5}},
                            referee.read, referee.write, model=api.model(), journal=Journal(directory))
            player.play()
            summary = json.loads(Path(directory, "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(referee.sent, ["READY", "M 1 4", "END 1"])
        self.assertEqual((player.stopped, player.notes), (None, "go south"))
        first, second = (body for _, _, body in api.requests)
        self.assertIn("== How you play ==", first["instructions"])
        self.assertTrue(first["input"][0]["content"].startswith("Round 1 of 300."))
        self.assertEqual(second["input"][-1], {
            "type": "function_call_output", "call_id": "call_1",
            "output": "1. move 1 to 2,1 -> moved to (2,1); 2 MP left\n\n"
                      "[This turn you have 7 replies and about 31,700 tokens left.]"})
        self.assertEqual(summary["totals"]["usage"],
                         {"input": 1800, "cached": 1600, "written": 100, "output": 600, "reasoning": 400})


def arguments(*given):
    parser = argparse.ArgumentParser()
    play.add_arguments(parser)
    return parser.parse_args(list(given))


def unstamped(text):
    """What a run printed, without the times of day."""
    return re.sub(r"\[\d\d:\d\d\]", "[..]", text)


RESULT = {"type": "result", "winner": 2, "reason": "cities", "round": 300,
          "stats": [{"timeouts": 0, "missed_turns": 0}, {"timeouts": 0, "missed_turns": 0}]}


class TheCommand(unittest.TestCase):
    def test_only_minute_luna_defaults_to_high(self):
        for model, options, expected in (
                ("gpt-6-luna", ["--league", "minute"], "high"),
                ("gpt-6-luna", ["--league", "minute", "--effort", "medium"], "medium"),
                ("gpt-6-luna", [], "medium"),
                ("gpt-6.3-astra", ["--league", "minute"], "medium")):
            with self.subTest(model=model, options=options), \
                    mock.patch.object(play, "ready", side_effect=BenchmarkError("stop before model setup")) as setup:
                with self.assertRaisesRegex(BenchmarkError, "stop before model setup"):
                    play.play(arguments("--model", model, "--against", "supply", *options))
                self.assertEqual(setup.call_args.args[0].effort, expected)

    def test_a_missing_git_executable_leaves_the_game_revision_unknown(self):
        with mock.patch.object(play.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(play.commit())

    def test_an_opponent_is_one_of_the_tracks_reference_bots(self):
        track = {"name": "islets", "references": {
            "one": "bots/naval_bot.py",
            "several": {"files": ["bots/naval_bot.py", "bots/supply_bot.py"], "run": "python supply_bot.py"}}}
        python = play.quoted(sys.executable)
        self.assertEqual(play.opponent(track, "one"), f"{python} bots/naval_bot.py")
        self.assertEqual(play.opponent(track, "several"), f"{python} bots/supply_bot.py")
        with self.assertRaisesRegex(BenchmarkError, "'two' isn't a reference bot of the islets track: they are one, "):
            play.opponent(track, "two")
        self.assertEqual(play.quoted(Path("C:/Program Files/Python/python.exe")),
                         '"C:/Program Files/Python/python.exe"')

    def test_a_bot_that_has_to_be_built_is_built_in_a_place_of_its_own(self):
        track = {"name": "islets", "references": {
            "built": {"files": ["bots/forager_bot.rs"], "run": "its_bot --fast", "build": "rustc -O forager_bot.rs -o its_bot"},
            "unbuildable": {"files": ["bots/forager_bot.rs"], "run": "its_bot"}}}
        builds = []

        def build(command, cwd, **how):
            builds.append((command, sorted(p.name for p in Path(cwd).iterdir())))
            if made:
                (Path(cwd) / made).write_bytes(b"a program")
            return subprocess.CompletedProcess(command, 0 if made else 1, "", "error: it doesn't compile")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "BUILT", Path(tmp, "hand")), \
                mock.patch.object(play.subprocess, "run", side_effect=build):
            made = "its_bot.exe"
            command = play.opponent(track, "built")
            program = Path(tmp, "hand", "built", "its_bot.exe")
            self.assertEqual(command, f"{play.quoted(program)} --fast")
            # It was built from its own copy of the source, by the track's command.
            self.assertEqual(builds, [(["rustc", "-O", "forager_bot.rs", "-o", "its_bot"], ["forager_bot.rs"])])
            self.assertEqual((program.parent / "forager_bot.rs").read_bytes(), (ROOT / "bots/forager_bot.rs").read_bytes())
            # Once built it is played as it is, until its source changes.
            self.assertEqual(play.opponent(track, "built"), command)
            self.assertEqual(len(builds), 1)
            os.utime(program, (1_000, 1_000))
            self.assertEqual(play.opponent(track, "built"), command)
            self.assertEqual(len(builds), 2)
            # A build that fails, or leaves the old program, isn't played.
            os.utime(program, (1_000, 1_000))
            made = None
            with self.assertRaisesRegex(BenchmarkError, "built couldn't be built with `rustc -O forager_bot.rs -o "
                                                        "its_bot` in .*: error: it doesn't compile"):
                play.opponent(track, "built")
            with self.assertRaisesRegex(BenchmarkError, "unbuildable runs `its_bot`, and the track has no command"):
                play.opponent(track, "unbuildable")
        # A program with no suffix is found too, and the built runner's own folder isn't touched.
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "BUILT", Path(tmp, "hand")), \
                mock.patch.object(play.subprocess, "run", side_effect=build):
            made = "its_bot"
            self.assertEqual(play.opponent(track, "built"), f"{play.quoted(Path(tmp, 'hand', 'built', 'its_bot'))} --fast")

    def test_a_program_older_than_its_source_isnt_played(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, program = Path(tmp, "bot.rs"), Path(tmp, "bot.exe")
            source.write_text("fn main() {}")
            program.write_bytes(b"")
            os.utime(source, (1_000, 1_000))
            os.utime(program, (2_000, 2_000))
            self.assertEqual(play.changed_since(program, [source, Path(tmp, "gone.rs")]), [])
            os.utime(source, (3_000, 3_000))
            self.assertEqual(play.changed_since(program, [source]), [source])

    def test_prices(self):
        self.assertEqual(play.prices_for(arguments("--model", "gpt-6-luna")),
                         {"input": 0.10, "cached": 0.01, "written": 0.125, "output": 0.50})
        self.assertIsNone(play.prices_for(arguments("--model", "gpt-unlisted")))
        self.assertEqual(play.prices_for(arguments("--prices", "1,4")), {"input": 1.0, "output": 4.0})
        self.assertEqual(play.prices_for(arguments("--prices", "1,0.1,4")), {"input": 1.0, "cached": 0.1, "output": 4.0})
        self.assertEqual(play.prices_for(arguments("--prices", "1,0.1,1.25,4")),
                         {"input": 1.0, "cached": 0.1, "written": 1.25, "output": 4.0})
        for wrong in ("cheap", "1", "1,2,3,4,5"):
            with self.assertRaisesRegex(BenchmarkError, "--prices takes dollars per million tokens"):
                play.prices_for(arguments("--prices", wrong))

    def test_which_games_count(self):
        summary = {"stopped": None, "totals": {}}
        self.assertIsNone(play.void(summary, RESULT, 1, "naval"))
        self.assertIsNone(play.void(summary, {**RESULT, "winner": 1, "reason": "elimination"}, 1, "naval"))
        self.assertEqual(play.void({}, {**RESULT, "reason": "crash"}, 1, "naval"),
                         "the player left no record of the game, so it never started")
        self.assertEqual(play.void({"stopped": "the account has no credit"}, {**RESULT, "reason": "crash"}, 1, "naval"),
                         "the player gave the game up: the account has no credit")
        self.assertEqual(play.void(summary, {**RESULT, "reason": "hang"}, 1, "naval"), "the player forfeited by hang")
        self.assertEqual(play.void(summary, {**RESULT, "winner": 1, "reason": "crash"}, 1, "naval"),
                         "naval forfeited by crash")
        late = {**RESULT, "stats": [{"timeouts": 0, "missed_turns": 0}, {"timeouts": 1, "missed_turns": 2}]}
        self.assertIsNone(play.void(summary, late, 1, "naval"))         # the opponent's clock is its own affair
        self.assertEqual(play.void(summary, late, 2, "naval"), "the player's seat ran out of time on 3 of its turns")

    def test_a_game_gets_the_one_key_it_needs(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp, "keys.env")
            keys.write_text("# keys\nOPENROUTER_API_KEY=sk-or-file\nexport OPENAI_API_KEY='sk-file'\n", encoding="utf-8")
            with mock.patch.object(play, "KEYS_FILE", keys), mock.patch.dict(os.environ, clear=True):
                self.assertEqual(play.provider_key("OPENAI_API_KEY"), "sk-file")
                self.assertIsNone(play.provider_key("ANTHROPIC_API_KEY"))
                self.assertNotIn("OPENROUTER_API_KEY", os.environ)      # the file's other keys stay in the file
                os.environ["OPENAI_API_KEY"] = "sk-environment"
                self.assertEqual(play.provider_key("OPENAI_API_KEY"), "sk-environment")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-old", "ANTHROPIC_API_KEY": "sk-ant",
                                          "BITBATH_RUNNER_TOKEN": "runner", "PLAIN": "1"}):
            env = play.environment("OPENAI_API_KEY", "sk-new")
            self.assertEqual((env["OPENAI_API_KEY"], env["PLAIN"], "ANTHROPIC_API_KEY" in env), ("sk-new", "1", False))
            self.assertNotIn("OPENAI_API_KEY", play.environment("OPENAI_API_KEY", None))
            self.assertNotIn("BITBATH_RUNNER_TOKEN", env)

    def test_a_file_is_followed_a_whole_line_at_a_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            tail = play.Tail(Path(tmp, "turns.jsonl"))
            self.assertEqual(tail.lines(), [])
            with open(tail.path, "ab") as f:
                f.write(b'{"round": 1}\n{"round"')
            self.assertEqual(tail.lines(), ['{"round": 1}'])
            self.assertEqual(tail.lines(), [])
            with open(tail.path, "ab") as f:
                f.write(b': 2}\n')
            self.assertEqual(tail.lines(), ['{"round": 2}'])

    def test_what_is_said_of_a_game(self):
        record = {"id": "20261211-000000-gpt-6-luna-vs-naval", "model": "gpt-6-luna", "effort": "medium",
                  "opponent": "naval", "seed": 1, "side": 1, "void": None,
                  "result": {"winner": 2, "won": False, "drawn": False, "reason": "cities", "round": 300},
                  "totals": {"turns": 300, "replies": 840, "orders": 2100, "refused": 37, "seconds": 5400.0,
                             "ended": {"player": 280, "tokens": 15, "replies": 5},
                             "usage": {"input": 4_000_000, "cached": 3_500_000, "written": 0, "output": 900_000,
                                       "reasoning": 700_000}},
                  "cost": {"dollars": 0.537}}
        self.assertEqual(play.describe(record).splitlines(), [
            "gpt-6-luna lost to naval by cities in round 300.",
            "  300 turns, 840 replies, 2,100 orders with 37 refused; 20 turns ran out of budget.",
            "  Tokens: 4,000,000 in, 3,500,000 of them from the cache, and 900,000 out, 700,000 of them reasoning; "
            "about $0.54.",
            "  Its turns took 90.0 minutes in all."])
        one = {**record, "totals": {**record["totals"], "turns": 1, "replies": 1, "orders": 1, "refused": 0,
                                    "ended": {"replies": 1}}}
        self.assertEqual(play.describe(one).splitlines()[1],
                         "  1 turn, 1 reply, 1 order with 0 refused; 1 turn ran out of budget.")
        turn = {"round": 7, "ended": "player", "replies": 1, "orders": [["build 0 I", "built infantry 9"]],
                "refused": 0, "usage": {"output": 1234}, "seconds": 8.4, "notes": "hold"}
        self.assertEqual(play.turn_lines(turn, False), ["  round   7: 1 reply, 1 order, 0 refused, 1,234 tokens out, 8 s"])
        self.assertEqual(play.turn_lines({**turn, "replies": 8, "orders": [], "ended": "replies"}, True), [
            "  round   7: 8 replies, 0 orders, 0 refused, 1,234 tokens out, 8 s  (out of replies)",
            "      notes: hold"])
        void = {**record, "void": "the player gave the game up: no credit"}
        self.assertEqual(play.describe(void).splitlines()[1],
                         "  The game is no measure of its play: the player gave the game up: no credit.")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                play.listing()
            self.assertEqual(out.getvalue(), "No game has been played by hand yet.\n")
            for name, game in (("a", record), ("b", void), ("c", {k: v for k, v in record.items() if k != "result"})):
                Path(tmp, name).mkdir()
                Path(tmp, name, "play.json").write_text(json.dumps({**game, "id": name}), encoding="utf-8")
            with contextlib.redirect_stdout(out):
                play.listing()
        rows = [line.split() for line in out.getvalue().splitlines()[2:]]
        self.assertEqual(rows[0][:14], ["a", "gpt-6-luna", "medium", "key", "naval", "1", "1", "lost", "by", "cities",
                                        "300", "840", "37", "900,000"])
        self.assertEqual((rows[0][-1], rows[1][7], rows[2][7]), ("$0.54", "void", "unfinished"))

    def test_what_it_refuses_to_start(self):
        for given, said in ((("--against", "naval"), "play needs --model and --against"),
                            (("--model", "scripted", "--against", "naval", "--turn-replies", "0"), "are all at least 1"),
                            (("--model", "scripted", "--against", "naval", "--rounds", "0"), "are all at least 1"),
                            (("--model", "scripted", "--against", "naval", "--turn-tokens", "500"),
                             "a turn needs at least 600 tokens"),
                            (("--model", "gpt-unlisted", "--against", "naval", "--max-cost", "1"),
                             "--max-cost needs prices"),
                            (("--model", "scripted", "--against", "nobody"),
                             "there's no bot named 'nobody' to play. The islets track's reference bots are supply, ")):
            with mock.patch.object(play, "runner", return_value=Path("bitbath")), \
                    self.assertRaisesRegex(BenchmarkError, said):
                play.play(arguments(*given))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "KEYS_FILE", Path(tmp, "keys.env")), \
                mock.patch.object(play, "runner", return_value=Path("bitbath")), mock.patch.dict(os.environ), \
                mock.patch.object(play, "PLAYS", Path(tmp, "plays")):
            os.environ.pop("OPENAI_API_KEY", None)
            with self.assertRaisesRegex(BenchmarkError, "play needs OPENAI_API_KEY: set it, or put a line"):
                play.play(arguments("--model", "gpt-6-luna", "--against", "naval"))
            self.assertFalse(Path(tmp, "plays").exists())

    def test_it_is_one_of_the_benchmarks_commands(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(play, "PLAYS", Path(tmp)), \
                mock.patch.object(sys, "argv", ["benchmark.py", "play", "--list"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main()
        self.assertEqual(out.getvalue(), "No game has been played by hand yet.\n")


class Box:
    """In place of sandbox.Docker: it keeps what it is asked for, and there is no container."""
    made, failing = [], None

    def __init__(self, image, **limits):
        self.image, self.limits, self.calls, self.files, self.closed = image, limits, [], {}, False
        Box.made.append(self)

    def preflight(self, track):
        return {"id": "sha256:the-image", "track": track, "kit_commit": "c0ffee", "kit_sha256": "kit"}

    def offline(self, label, **how):
        self.calls.append(("offline", how["user"]))
        return f"bb-1-{label}"

    def put(self, container, archive, destination):
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            self.files.update((f"{destination}/{m.name}", tar.extractfile(m).read().decode()) for m in tar.getmembers())

    def run(self, container, *command, user=None, workdir=None, timeout=120):
        if self.failing and self.failing in command:
            raise BenchmarkError("docker exec failed: error: it doesn't compile")
        self.calls.append((*command[3:], user, workdir))

    def close(self):
        self.closed = True


def a_season(case, command="./its_bot --name 'a b'"):
    """A season of the arena's with an LLM entry and a guest, in a directory for the length of a test. Both run
    `command`. Returns the directory."""
    tmp = Path(entered(case, tempfile.TemporaryDirectory()))
    files = archive_of({"bot.toml": f'run = "{command}"\nbuild = "rustc bot.rs -o its_bot"\n'.encode(),
                        "bot.rs": b"fn main() {}"})
    sha256 = hashlib.sha256(files).hexdigest()
    for path, text in (("arena/nines/arena.json", {"bots": {
                            "supply": {"kind": "reference", "source": "bots/supply_bot.py", "sha256": "its own"},
                            "model-x-4h": {"kind": "entry", "source": "2026-model-x", "sha256": sha256}}}),
                       ("arena/nines/guests/guests.json", {"bots": {
                            "otter-2": {"kind": "guest", "source": "otter@c0ffee", "sha256": sha256}}})):
        (tmp / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp / path).write_text(json.dumps(text), encoding="utf-8")
    for path in ("entries/2026-model-x", "guests/otter-2"):
        (tmp / path).mkdir(parents=True)
        (tmp / path / "submission.tar").write_bytes(files)
    for patch in (mock.patch.object(uploads, "SEASONS", tmp / "arena"), mock.patch.object(guests, "GUESTS", tmp / "guests"),
                  mock.patch.object(uploads, "current_season", return_value="nines"),
                  mock.patch.object(entrant, "ENTRIES", tmp / "entries"), mock.patch.object(entrant, "Docker", Box),
                  mock.patch.object(Box, "made", [])):
        entered(case, patch)
    return tmp


class TheSeasonsOtherBots(unittest.TestCase):
    """An LLM entry or a guest as the opponent, in a container."""
    track = {"name": "islets", "references": {"supply": "bots/supply_bot.py", "naval": "bots/naval_bot.py"}}

    def test_they_are_found_by_the_arenas_records(self):
        tmp = a_season(self)
        self.assertEqual(play.across(self.track, "supply"), f"{play.quoted(sys.executable)} bots/supply_bot.py")
        entry, guest = play.across(self.track, "model-x-4h"), play.across(self.track, "otter-2")
        self.assertEqual((entry.bot["kind"], guest.bot["kind"], entry.season), ("entry", "guest", "nines"))
        self.assertEqual(entry.archive, (tmp / "entries/2026-model-x/submission.tar").read_bytes())
        self.assertEqual(Box.made, [])      # finding one makes no container
        with self.assertRaisesRegex(BenchmarkError, "there's no bot named 'model-x' to play. The islets track's "
                                                    "reference bots are supply, naval. nines's LLM entries are "
                                                    "model-x-4h. nines's guests are otter-2.$"):
            play.across(self.track, "model-x")

    def test_they_are_the_files_that_the_arena_played(self):
        tmp = a_season(self)
        path = tmp / "entries/2026-model-x/submission.tar"
        path.write_bytes(path.read_bytes() + b"more")
        with self.assertRaisesRegex(BenchmarkError, "submission.tar isn't the file that nines played as model-x-4h"):
            play.across(self.track, "model-x-4h")
        (tmp / "guests/otter-2/submission.tar").unlink()
        with self.assertRaisesRegex(BenchmarkError, "otter-2's files aren't on this machine: there's no "):
            play.across(self.track, "otter-2")

    def test_without_the_arenas_records_there_are_only_the_reference_bots(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(uploads, "SEASONS", Path(tmp)), \
                mock.patch.object(uploads, "current_season", return_value="nines"), \
                self.assertRaisesRegex(BenchmarkError, "are supply, naval. This machine hasn't the arena's records of "
                                                       "nines, which say what other bots it has.$"):
            play.across(self.track, "model-x-4h")

    def test_one_is_built_in_a_container_with_no_network_and_started_there(self):
        a_season(self)
        other = play.across(self.track, "otter-2").open()
        box, = Box.made
        self.assertEqual((box.image, box.limits), ("bitbath-bench:islets", {"cpus": 2, "memory": "4g"}))
        # The bot's directory is its own while it is built, as its user, and root's afterward.
        self.assertEqual(box.calls, [
            ("offline", "0:0"), ("sh", "2001", "/workspace/hand/bot", None, None),
            ("sh", "/workspace/hand/bot", "rustc", "bot.rs", "-o", "its_bot", "2001:2001", "/workspace/hand/bot"),
            ("sh", "2001", "/workspace/hand/bot", None, None), ("sh", "/workspace/hand/work", "2001", None, None)])
        self.assertEqual(box.files["/workspace/hand/bot/bot.rs"], "fn main() {}")
        self.assertEqual(box.files["/workspace/hand/start/bot.sh"].splitlines()[:2],
                         ["ulimit -v 2097152", "set -- /workspace/hand/bot ./its_bot --name 'a b'"])
        self.assertEqual(other.command, "docker exec -i --user 2001:2001 --workdir /workspace/hand/work --env "
                                        "PYTHONUNBUFFERED=1 bb-1-bot sh /workspace/hand/start/bot.sh")
        self.assertEqual({key: value for key, value in other.about.items() if key != "sha256"},
                         {"season": "nines", "kind": "guest", "source": "otter@c0ffee", "image": "sha256:the-image"})
        self.assertFalse(box.closed)
        other.close()
        self.assertTrue(box.closed)

    def test_one_that_doesnt_build_leaves_no_container_and_no_game(self):
        tmp = a_season(self)
        with mock.patch.object(Box, "failing", "rustc"), mock.patch.object(play, "PLAYS", tmp / "plays"), \
                mock.patch.object(play, "runner", return_value=Path("bitbath")), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(BenchmarkError, "it doesn't compile"):
            play.play(arguments("--model", "scripted", "--against", "model-x-4h"))
        self.assertEqual([box.closed for box in Box.made], [True])
        self.assertFalse((tmp / "plays").exists())


class HowAGameStands(unittest.TestCase):
    """The lines that say once a minute how the games being played stand."""

    ONE, TWO = {"army": 3318, "cities": 2, "units": 18}, {"army": 2602, "cities": 1, "units": 9}
    USAGE = {"input": 4_123_456, "cached": 3_000_000, "written": 0, "output": 281_950, "reasoning": 200_000}

    def setUp(self):
        self.directory = Path(entered(self, tempfile.TemporaryDirectory()))
        self.file("play.json", {})

    def file(self, name, value, ago=0):
        path = self.directory / name
        path.write_text(json.dumps(value), encoding="utf-8")
        os.utime(path, (time.time() - ago,) * 2)

    def progress(self, side=1, sides=None, last=300):
        sides = {1: self.ONE, 2: self.TWO} if sides is None else sides
        with mock.patch.object(play, "standing", return_value=(sides, last, None)) as standing:
            told = play.progress(SimpleNamespace(binary="a runner"), play.Game(self.directory, {"side": side}, [], {}))
        standing.assert_called_once_with("a runner", self.directory / "replay.bbr", side)
        return told

    def test_a_game_in_a_line(self):
        # Before the model has finished a turn, there is the round and what stands on the map.
        self.assertEqual(self.progress(sides={}), ("round 1 of 300", 0))
        self.assertEqual(self.progress(side=2), ("round 1 of 300: army 2602 vs 3318, cities 1 vs 2, units 9 vs 18", 0))
        # It has finished 112 turns, at 78 seconds each, and is in the next.
        self.file("summary.json", {"round": 112, "totals": {"turns": 112, "seconds": 8736.0, "usage": self.USAGE}})
        self.assertEqual(self.progress(), ("round 113 of 300: army 3318 vs 2602, cities 2 vs 1, units 18 vs 9; 4.1M "
                                           "tokens in, 282k out", 188 * 78))
        # Where a side isn't known there are no numbers, rather than one side's.
        self.assertEqual(self.progress(sides={1: self.ONE})[0], "round 113 of 300; 4.1M tokens in, 282k out")
        self.assertEqual(self.progress(sides={}, last=None), ("round 113; 4.1M tokens in, 282k out", 0))
        # With its last turn behind it, it isn't in a round after the last.
        self.file("summary.json", {"round": 300, "totals": {"turns": 300, "seconds": 9000.0, "usage": {}}})
        self.assertEqual(self.progress(sides={}), ("round 300 of 300", 0))

    def test_model_think_time_averages_only_its_completed_turns(self):
        setup = SimpleNamespace(binary=self.directory / "no-runner")
        game = play.Game(self.directory, {"side": 2, "turn_clock": True}, [], {})
        replay = self.directory / "replay.bbr"
        header = b'{"type":"header","setup":["RULE round_limit 300"]}\n'
        theirs = b'{"type":"turn","player":1,"round":1,"used_ms":59000}\n'
        first = b'{"type":"turn","player":2,"round":1,"used_ms":15200}\n'
        second = b'{"type":"turn","player":2,"round":2,"used_ms":21300}\n'
        replay.write_bytes(header + theirs + first[:20])
        self.assertEqual(play.progress(setup, game)[0], "round 1")
        self.file("summary.json", {"round": 1, "totals": {"turns": 1, "seconds": 15.1}})
        self.assertEqual(play.progress(setup, game)[0], "round 2, avg think time 15.1 s/turn")
        replay.write_bytes(header + theirs + first + second[:-1])
        self.assertEqual(play.progress(setup, game)[0], "round 2, avg think time 15.2 s/turn")
        self.file("summary.json", {"round": 2, "totals": {"turns": 2, "seconds": 36.4, "usage": self.USAGE}})
        replay.write_bytes(header + theirs + first + second)
        self.assertEqual(play.progress(setup, game)[0], "round 3; 4.1M tokens in, 282k out, avg think time 18.2 s/turn")

    def test_a_long_turn_says_how_long_it_has_gone_on(self):
        self.file("play.json", {}, ago=110)
        self.assertEqual(self.progress(sides={})[0], "round 1 of 300")
        self.file("play.json", {}, ago=200)
        self.assertEqual(self.progress(sides={})[0], "round 1 of 300, 3 min into the turn")
        # From the second turn on, it began when the one before it was written down.
        self.file("summary.json", {"round": 7, "totals": {}}, ago=15)
        self.assertEqual(self.progress(sides={})[0], "round 8 of 300")
        self.file("summary.json", {"round": 7, "totals": {}}, ago=660)
        self.assertEqual(self.progress()[0], "round 8 of 300, 11 min into the turn: army 3318 vs 2602, cities 2 vs 1, "
                                             "units 18 vs 9")

    def test_what_is_printed(self):
        self.assertEqual([play.short(n) for n in (0, 950, 1000, 24_904, 999_499, 999_500, 4_123_456)],
                         ["0", "950", "1k", "25k", "999k", "1.0M", "4.1M"])
        paid, on_account = SimpleNamespace(prices={"input": 1}), SimpleNamespace(prices=None)
        used = [play.used_so_far(paid, 1.1, None), play.used_so_far(on_account, 0.0, (28, "weekly limit")),
                play.used_so_far(on_account, 0.0, None)]
        self.assertEqual(used, ["$1.10 so far", "the plan's weekly limit at 28% used", ""])
        # The game with the most still to go says how long that is.
        self.assertEqual(unstamped(play.news([("supply/1 round 9 of 300", 600), ("supply/2 round 4 of 300", 14_700)],
                                             used[0])),
                         "  [..] supply/1 round 9 of 300\n          supply/2 round 4 of 300\n"
                         "          up to 4 h 5 min more at this pace; $1.10 so far")
        self.assertEqual(unstamped(play.news([("round 9", 0)], used[1])),
                         "  [..] round 9\n          the plan's weekly limit at 28% used")
        self.assertEqual(unstamped(play.news([("round 1 of 300", 0)], used[2])), "  [..] round 1 of 300")

    def test_a_game_played_alone_says_what_it_has_used(self):
        """What a command that plays one game prints of it, on a key and on an account."""
        said = []
        week = {"used_percent": 28.0, "window_minutes": 10080}

        def follow(command, directory, verbose, env, status):
            summary = {"round": 2, "totals": {"turns": 2, "seconds": 90.0,
                                              "usage": {"input": 1_000_000, "cached": 0, "written": 0, "output": 1_000_000}},
                       "through": {"limits": {"first": {}, "last": {"primary": week}}}}
            (directory / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            said.append(unstamped(status()))

        for provider, prices in (("openai", {"input": 0.10, "cached": 0.01, "output": 0.50}), ("codex", None)):
            setup = play.Setup({"name": "islets", "check_config": "configs/islets.toml"}, "a-model", provider, "high",
                               {"replies": 8, "tokens": 32000, "seconds": 600, "notes": 2000}, prices, Path("no runner"),
                               {"naval": "python bots/naval_bot.py"}, None)
            with mock.patch.object(play, "PLAYS", self.directory / provider), mock.patch.object(play, "follow", follow), \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    self.assertRaisesRegex(BenchmarkError, "the game didn't finish"):
                play.one(arguments("--model", "a-model", "--against", "naval"), setup)
            self.assertIn("\n  Once a minute it says how the game stands, with the model's numbers before the bot's.\n",
                          out.getvalue())
        self.assertEqual(said, ["  [..] round 3; 1.0M tokens in, 1.0M out\n          " + used
                                for used in ("$0.60 so far", "the plan's weekly limit at 28% used")])

    def test_a_replay_that_cant_be_read_tells_nothing(self):
        replay = self.directory / "replay.bbr"
        header = json.dumps({"type": "header", "setup": ["MAP 24 18", "RULE round_limit 300"]})
        for written in (None, "", header[:20], "not json\n", "5\n", "{}\n", header + "\n"):
            if written is not None:
                replay.write_text(written, encoding="utf-8")
            # There is no runner there either, and that is no reason to stop a game.
            self.assertEqual(play.standing(self.directory / "no-runner", replay, 1), ({}, None, None), written)


def runner_built():
    try:
        play.runner()
    except BenchmarkError:
        return False
    return True


# A player that plays by rule for two rounds and then finds its model gone.
QUITTER = """\
import sys
sys.path.insert(0, sys.argv[2])
import bench.player as player
from bench.models import ModelError, Scripted


class Quitter(Scripted):
    def ask(self, max_tokens):
        if self.hand.state.round >= 3:
            raise ModelError("the model's API has been failing for 900 seconds (a test)")
        return super().ask(max_tokens)


player.make = lambda settings, log=None: Quitter()
raise SystemExit(player.main(sys.argv[1:2]))
"""


# A player that plays by rule but never orders a capture: what it takes, its
# turns' ends take for it.
IDLER = """\
import sys
sys.path.insert(0, sys.argv[2])
import bench.player as player
from bench.models import Scripted


class Idler(Scripted):
    def orders(self):
        return [order for order in super().orders() if not order.startswith("capture ")]


player.make = lambda settings, log=None: Idler()
raise SystemExit(player.main(sys.argv[1:2]))
"""


# A player that plays by rule and takes its time, above all over round 3.
PAUSER = """\
import sys, time
sys.path.insert(0, sys.argv[2])
import bench.player as player
from bench.models import Scripted


class Pauser(Scripted):
    def ask(self, max_tokens):
        time.sleep(1 if self.hand.state.round == 3 else 0.1)
        return super().ask(max_tokens)


player.make = lambda settings, log=None: Pauser()
raise SystemExit(player.main(sys.argv[1:2]))
"""


def pauser(directory):
    """In place of play.player_command: the player above, kept in a directory."""
    script = Path(directory, "pauser.py")
    script.write_text(PAUSER, encoding="utf-8", newline="\n")
    return lambda settings: " ".join(play.quoted(part) for part in (sys.executable, script, settings, ROOT))


def held(replay):
    """What each side had as each of its turns began, by the runner's text of a whole game's replay."""
    shown = subprocess.run([str(play.runner()), "replay", str(replay), "--text"], capture_output=True, text=True,
                           check=True).stdout
    had, turn_round = {}, 0
    for line in shown.splitlines():
        words = line.split()
        if line.startswith("Round "):
            turn_round = int(words[1])
        elif line.startswith(("  P1 ", "  P2 ")) and "army" in words:
            had[turn_round, int(words[0][1])] = {what: int(words[words.index(what) + 1])
                                                 for what in ("army", "cities", "units")}
    return had


def standings_line(had, side, turn_round):
    """How a game stands that is in the model's turn of a round, as it is printed."""
    mine, theirs = had[turn_round, side], had[turn_round - (side == 1), 3 - side]
    return ", ".join(f"{what} {mine[what]} vs {theirs[what]}" for what in ("army", "cities", "units"))


@unittest.skipUnless(runner_built(), "the runner isn't built from the source as it stands")
class Games(unittest.TestCase):
    """Whole games through the runner, with no model: the stand-in that plays by rule."""

    def setUp(self):
        self.tmp = Path(entered(self, tempfile.TemporaryDirectory()))
        entered(self, mock.patch.object(play, "PLAYS", self.tmp / "plays"))

    def play(self, *given):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            play.play(arguments("--model", "scripted", "--against", "naval", *given))
        directory, = (self.tmp / "plays").iterdir()
        return directory, json.loads((directory / "play.json").read_text(encoding="utf-8")), out.getvalue()

    def test_minute_trial_gives_each_seat_a_fresh_minute_without_rating_it(self):
        directory, record, said = self.play("--league", "minute", "--rounds", "3", "--side", "2")
        self.assertIsNone(record["void"])
        self.assertNotIn("rated", record)
        self.assertIn("scripted 60 seconds, naval 60 seconds", said)
        self.assertIn("Referee time per turn averaged", said)
        self.assertIn("The clock ended 0 turns.", said)
        self.assertTrue(play.read_json(directory / "settings.json")["turn_clock"])
        rows = list(map(json.loads, (directory / "replay.bbr").read_bytes().splitlines()))
        self.assertEqual([p["turn_ms"] for p in rows[0]["players"]], [60000, 60000])
        self.assertEqual([(t["time_ms"], t["bank_ms"]) for t in rows if t["type"] == "turn"], [(60000, 0)] * 6)
        self.assertEqual(record["runner"]["late"], 0)

    def test_a_game_isnt_played_twice(self):
        """Started again, as a replay's Redo would start it, the player refuses and leaves the record alone."""
        directory, _, _ = self.play("--rounds", "3")
        before = {p.name: p.read_bytes() for p in directory.iterdir()}
        again = subprocess.run([sys.executable, str(ROOT / "bench" / "player.py"), str(directory / "settings.json")],
                               input="", capture_output=True, text=True)
        self.assertEqual((again.returncode, again.stdout), (2, ""))
        self.assertIn("this game has been played already", again.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)

    def test_a_game(self):
        directory, record, said = self.play("--rounds", "6", "--seed", "3")
        self.assertRegex(directory.name, r"^\d{8}-\d{6}-scripted-vs-naval$")
        self.assertEqual(sorted(p.name for p in directory.iterdir()),
                         ["briefing.txt", "calls.jsonl", "play.json", "replay.bbr", "settings.json", "summary.json",
                          "turns.jsonl"])
        self.assertEqual((record["track"], record["seed"], record["side"], record["round_limit"], record["opponent"]),
                         ("islets", 3, 1, 6, "naval"))
        self.assertIsNone(record["void"])
        result, totals, runner = record["result"], record["totals"], record["runner"]
        self.assertEqual(result["round"], 6)
        self.assertIn(result["reason"], ("cities", "army", "draw"))
        self.assertEqual(result["won"], result["winner"] == 1)
        self.assertEqual((totals["turns"], totals["ended"], runner["turns"]), (6, {"player": 6}, 6))
        self.assertEqual((runner["timeouts"], runner["missed_turns"], runner["late"]), (0, 0, 0))
        self.assertEqual(totals["sent"], runner["orders"])
        self.assertGreater(totals["orders"], 6)
        self.assertNotIn("cost", record)
        self.assertEqual(sorted(record["versions"]), ["bitbath", "generator", "protocol"])
        turns = [json.loads(line) for line in (directory / "turns.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([turn["round"] for turn in turns], [1, 2, 3, 4, 5, 6])
        self.assertTrue(turns[0]["report"].startswith("Round 1 of 6. You are player 1."))
        self.assertIn("round 1 played by rule", turns[1]["report"])
        # The model's seat was off the clock, and the opponent's wasn't.
        header = json.loads((directory / "replay.bbr").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual([p["name"] for p in header["players"]], ["scripted-by-hand", "naval"])
        self.assertEqual([p.get("turn_ms") for p in header["players"]], [2_280_000, None])
        # What was printed: the game in order, then how it came out.
        lines = said.splitlines()
        self.assertEqual(lines[0], f"Play {directory.name}: scripted by hand against naval, the islets track's seed 3, "
                                   "moving first, in a game cut to 6 rounds.")
        self.assertLess(said.index("scripted-by-hand vs naval on seed:3"), said.index("  round   1: 2 replies"))
        self.assertRegex(said, r"  round   6: 2 replies[^$]*\nscripted (beat|lost to|drew with) naval by \w+ in "
                               r"round 6\.\n")
        self.assertNotIn("no measure", said)

    def test_a_game_from_the_other_side(self):
        directory, record, _ = self.play("--rounds", "4", "--side", "2", "--turn-replies", "1")
        self.assertEqual((record["side"], record["result"]["won"]), (2, record["result"]["winner"] == 2))
        header = json.loads((directory / "replay.bbr").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual([p["name"] for p in header["players"]], ["naval", "scripted-by-hand"])
        self.assertEqual([p.get("turn_ms") for p in header["players"]], [None, 2_280_000])
        # With one reply a turn the stand-in never gets to end_turn: every turn runs out, and the game goes on.
        self.assertEqual((record["totals"]["ended"], record["void"]), ({"replies": 4}, None))
        first = json.loads((directory / "turns.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertTrue(first["report"].startswith("Round 1 of 4. You are player 2."))

    def test_a_game_against_another_of_the_seasons_bots(self):
        """With one of the repository's own bots in the place of the one in a container."""
        a_season(self)

        def start(other):
            other.docker = Box("image")
            other.command = f"{play.quoted(sys.executable)} {play.quoted(ROOT / 'bots' / 'naval_bot.py')}"
            other.about = {"season": other.season, "kind": other.bot["kind"], "sha256": other.bot["sha256"]}

        with mock.patch.object(entrant.Entrant, "open", autospec=True, side_effect=start):
            directory, record, said = self.play("--rounds", "4", "--against", "model-x-4h")
        self.assertRegex(directory.name, r"^\d{8}-\d{6}-scripted-vs-model-x-4h$")
        self.assertEqual((record["opponent"], record["void"], record["result"]["round"]), ("model-x-4h", None, 4))
        self.assertEqual({key: record["entrant"][key] for key in ("season", "kind")}, {"season": "nines", "kind": "entry"})
        self.assertNotIn("rated", record)       # it isn't one of the games that rate a player
        self.assertEqual(said.splitlines()[0], "Building model-x-4h, one of nines's LLM entries, in a container with no "
                                               "network, as in the arena.")
        self.assertIn("\nscripted ", said)
        self.assertEqual([box.closed for box in Box.made], [True])

    def test_a_game_the_player_gives_up_doesnt_count(self):
        script = self.tmp / "quitter.py"
        script.write_text(QUITTER, encoding="utf-8", newline="\n")
        command = lambda settings: " ".join(      # noqa: E731
            [play.quoted(sys.executable), play.quoted(script), play.quoted(settings), play.quoted(ROOT)])
        with mock.patch.object(play, "player_command", command):
            _, record, said = self.play("--rounds", "8")
        self.assertEqual(record["void"], "the player gave the game up: the model's API has been failing for 900 "
                                         "seconds (a test)")
        self.assertEqual((record["result"]["won"], record["result"]["reason"], record["result"]["round"]),
                         (False, "crash", 3))
        self.assertEqual(record["totals"]["ended"], {"player": 2, "stopped": 1})
        self.assertIn("  The game is no measure of its play: the player gave the game up", said)

    def test_a_turns_end_captures_what_the_player_was_told_it_would(self):
        """What each report says the turn before captured with no order is what the engine did then, by the
        runner's own account of the replay."""
        script = self.tmp / "idler.py"
        script.write_text(IDLER, encoding="utf-8", newline="\n")
        command = lambda settings: " ".join(      # noqa: E731
            [play.quoted(sys.executable), play.quoted(script), play.quoted(settings), play.quoted(ROOT)])
        with mock.patch.object(play, "player_command", command):
            directory, record, _ = self.play("--rounds", "24")
        self.assertIsNone(record["void"])
        turns = [json.loads(line) for line in (directory / "turns.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertFalse([text for turn in turns for text, _ in turn["orders"] if text.startswith("capture")])

        told = {}       # round -> what its end captured, as the next round's report had it
        for turn in turns:
            section = re.search(r"\nAs your last turn ended, with no order:\n((?:  .*\n)+)", turn["report"])
            for line in section.group(1).splitlines() if section else ():
                part = re.fullmatch(r"  \w+ (\d+) captured at city (\d+), which now has (\d+) of the 250 capture "
                                    r"points it takes", line)
                whole = re.fullmatch(r"  \w+ (\d+) captured city (\d+), with the bread in it", line)
                self.assertTrue(part or whole, line)
                told.setdefault(turn["round"] - 1, []).append(
                    (int(part[1]), int(part[2]), part[3] + " 250") if part else (int(whole[1]), int(whole[2]), "captured"))

        shown = subprocess.run([str(play.runner()), "replay", str(directory / "replay.bbr"), "--text", "--orders"],
                               capture_output=True, text=True, check=True).stdout
        did, turn_round, mine = {}, 0, False
        for line in shown.splitlines():
            if line.startswith("Round "):
                turn_round = int(line.split()[1])
            elif re.match(r"  P[12] ", line):
                mine = line.startswith("  P1 ")
            capture = re.fullmatch(r"\s+turn ends: unit (\d+) captures at city (\d+) -> OK (.+)", line)
            # The last round's report was never written: the game ended with it.
            if capture and mine and turn_round < turns[-1]["round"]:
                did.setdefault(turn_round, []).append((int(capture[1]), int(capture[2]), capture[3]))
        self.assertEqual(told, did)
        # It did take a city that way, and not just add to one.
        self.assertTrue([c for captures in did.values() for c in captures if c[2] == "captured"], did)

    def test_how_a_game_stands_by_its_replay_so_far(self):
        directory, _, _ = self.play("--rounds", "8", "--seed", "3")
        whole = (directory / "replay.bbr").read_bytes()
        had, lines = held(directory / "replay.bbr"), whole.splitlines(keepends=True)
        self.assertEqual(sorted(had), [(n, side) for n in range(1, 9) for side in (1, 2)])
        self.assertGreater(len({str(numbers) for numbers in had.values()}), 8)      # they do change from turn to turn
        so_far, binary = self.tmp / "so-far.bbr", play.runner()
        for at, line in enumerate(lines[1:], 1):
            record = json.loads(line)
            # With the next line half written, as it can be found while the game goes on.
            so_far.write_bytes(b"".join(lines[:at + 1]) + b"".join(lines[at + 1:at + 2])[:30])
            for side in (1, 2):
                sides, last, average = play.standing(binary, so_far, side)
                times = [t["used_ms"] for t in map(json.loads, lines[:at + 1])
                         if t.get("type") == "turn" and t["player"] == side]
                self.assertEqual(average, sum(times) / len(times) / 1000 if times else None)
                # The latest turn of each side that has had one.
                latest = {turn["player"]: turn["round"] for turn in map(json.loads, lines[2:at + 1]) if "player" in turn}
                if at == len(lines) - 2:
                    latest = {}         # the rules have ended the game here, and its result isn't written yet
                elif record["type"] == "turn" and record["player"] != side and (side, record["round"]) != (2, 8):
                    # It is this side's turn, as the game had it. Player 2's last turn ends the game with no order.
                    latest[side] = record["round"] + (side == 1)
                self.assertEqual((sides, last), ({player: had[n, player] for player, n in latest.items()}, 8), (at, side))
        self.assertEqual((directory / "replay.bbr").read_bytes(), whole)

    def test_a_game_says_how_it_stands_while_it_is_played(self):
        with mock.patch.object(play, "player_command", pauser(self.tmp)), mock.patch.object(play, "BEAT", 0.1):
            directory, record, said = self.play("--rounds", "6", "--side", "2")
        self.assertIsNone(record["void"])
        line = standings_line(held(directory / "replay.bbr"), 2, 3)
        self.assertIn(f"\n  [..] round 3 of 6: {line}\n          up to 1 min more at this pace\n", unstamped(said))
        self.assertIn("\n  Once a minute it says how the game stands, with the model's numbers before the bot's.\n", said)
        # The model was told none of it: its reports have its own side's army only, and no file of the game has these.
        for path in directory.iterdir():
            self.assertNotIn(line, path.read_text(encoding="utf-8"), path.name)

    def test_a_player_that_never_starts_doesnt_count(self):
        script = self.tmp / "absent.py"
        script.write_text("raise SystemExit(3)\n", encoding="utf-8", newline="\n")
        command = lambda settings: f"{play.quoted(sys.executable)} {play.quoted(script)}"      # noqa: E731
        with mock.patch.object(play, "player_command", command):
            _, record, _ = self.play("--rounds", "8")
        self.assertEqual(record["void"], "the player left no record of the game, so it never started")
        self.assertEqual((record["result"]["won"], record["totals"]), (False, None))


if __name__ == "__main__":
    unittest.main()
