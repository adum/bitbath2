"""Breakwater's decisions with different rules in the engine's init message."""

from collections import Counter
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bots"))
from breakwater_bot import Breakwater, bb


def game(*, capture=250, ration=2, cavalry=150, ferry=5):
    setup = f"""PLAYER 1
MAP 15 4
ROW ..R..~~R~~.....
ROW .C..C~~.~~C..C.
ROW .....~~R~~..R..
ROW .....~~~~~.....
CITY 0 1 1 1
CITY 1 13 1 2
CITY 2 4 1 0
CITY 3 10 1 0
SITE 0 2 0 0 30 850
SITE 1 11 2 0 30 850
SITE 2 7 0 0 50 1500
SITE 3 6 2 0 50 1500
TERRAIN . plains 1 0 0 0 0
TERRAIN R site 1 0 0 0 0
TERRAIN C city 1 30 0 0 0
TERRAIN ~ water 0 0 0 0 1
UNITTYPE I infantry 100 100 3 2 1 1 capture,zoc
UNITTYPE K cavalry {cavalry} 100 5 3 1 1 zoc
UNITTYPE W wagon 100 100 4 2 1 1 carry
UNITTYPE T transport 150 100 {ferry} 2 1 1 naval,transport
UNITTYPE G galley 200 100 5 3 1 1 naval,zoc
RULE capture_points {capture}
RULE ration_cost {ration}
RULE ration_max 60
RULE eat_base 1
RULE eat_move 1
RULE eat_attack 1
RULE stack_limit 4
RULE passengers_max 4
INIT"""
    bot = Breakwater()
    bb._parse_init(bot, iter(setup.splitlines()).__next__)
    bot.on_init()
    lines = [
        "CITY 0 1 0 0 300",
        "UNIT 1 1 I 1 1 100 0 0 0 0 60",
        "UNIT 2 1 I 1 1 100 0 0 0 0 60",
        "UNIT 3 1 W 1 1 100 0 0 0 0 60",
        "GO",
    ]
    bot.state = bb._parse_turn(bot, "TURN 1", iter(lines).__next__)
    return bot


class BreakwaterRules(unittest.TestCase):
    def test_invasion_counts_capture_hp_and_own_progress(self):
        bot = game()
        city = bot.state.city_at(bot.enemy_port)
        cargo = bot.mine("I") + [bb.Unit(4, 1, "K", 1, 1, 100)]
        self.assertFalse(bot.assault_ready(cargo, bot.capture_needed(city)))
        third = bb.Unit(5, 1, "I", 1, 1, 50)
        self.assertTrue(bot.assault_ready(bot.mine("I") + [third], bot.capture_needed(city)))
        third.hp -= 1
        self.assertFalse(bot.assault_ready(bot.mine("I") + [third], bot.capture_needed(city)))
        city.capturer, city.progress = 2, 50
        self.assertFalse(bot.assault_ready(cargo, bot.capture_needed(city)))
        city.capturer = 1
        self.assertTrue(bot.assault_ready(cargo, bot.capture_needed(city)))
        cargo[0].hp -= 1
        self.assertFalse(bot.assault_ready(cargo, bot.capture_needed(city)))
        old = game(capture=200)
        self.assertTrue(old.assault_ready(old.mine("I"), old.capture_needed(old.state.city_at(old.enemy_port))))

    def test_opening_bread_tracks_the_cost_of_rations(self):
        cheap, dear, free = game(), game(ration=5), game(ration=0)

        def provisions(bot):
            return bot.opening_shipment(bot.mine("W")[0]) - bot.rules.unit_types["G"].cost

        self.assertGreater(provisions(cheap), 0)
        self.assertEqual(provisions(cheap) * 5, provisions(dear) * 2)
        self.assertEqual(provisions(free), 0)

    def test_cavalry_needs_both_a_capture_party_and_local_bread(self):
        bot, expensive = game(), game(cavalry=225)
        city = bot.state.city_at(bot.home)
        party = Counter(I=3)
        self.assertEqual(bot.land_recruit(city, Counter(I=2)), "I")
        self.assertEqual(bot.land_recruit(city, party), "K")
        self.assertEqual(expensive.land_recruit(expensive.state.city_at(expensive.home), party), "I")
        city.bread = bot.rules.unit_types["K"].cost - 1
        self.assertEqual(bot.land_recruit(city, party), "I")

    def test_blockade_accounts_for_both_legs_of_the_wheat_run(self):
        for speed, expected in [(6, 7), (5, 9), (3, 11)]:
            with self.subTest(ferry_move=speed):
                bot = game(ferry=speed)
                bot.rival_port_round = 3
                bot.saw_rival_shipping = True
                self.assertEqual(bot.blockade_round(12, 1), expected)

    def test_port_replaces_the_escort_when_a_hostile_galley_can_catch_the_ferry(self):
        for speed, hostile, expected in [(5, True, "G"), (6, True, "T"), (5, False, "T")]:
            with self.subTest(ferry_move=speed, hostile=hostile):
                bot = game(ferry=speed)
                port = bot.state.city_at(bot.port)
                port.owner, port.bread = bot.player, 300
                bot.state.city_at(bot.home).built = True
                bot.launched_galley = True
                if hostile:
                    bot.last_galleys = bot.state.round, [(bot.enemy_port, 100)]
                with patch.object(bot, "build", return_value=None) as build:
                    bot.production()
                build.assert_called_once_with(port, expected)
