"""Tests of a sealed entry's games in its league (league.py), with the games
themselves, the site, and Docker stood in for."""

import base64
import contextlib
import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench import cli, league, minute, rated
from bench.sandbox import BenchmarkError, archive_of

NAME = "Claude Opus 5.6 \u00b7 xhigh \u00b7 1h"

ELO = {"trident": 1735, "breakwater": 1668, "armada": 1582, "brigantine": 1277, "naval": 1000, "forager": 605,
       "supply": 138, "fathom": 1793, "deepwater": 1769, "riptide": 2135, "undertow": 2396, "underflow": 2100}
REFERENCES = [name for name in minute.ORDER if name not in minute.BUILDS]
# The seconds a turn that the site has for the Code builds. It has none for a reference bot.
SECONDS = {"underflow": 2.3, "fathom": 14.4, "riptide": 21.3, "deepwater": 41.4, "undertow": 41.6}
QUICKEST_FIRST = REFERENCES + ["underflow", "fathom", "riptide", "deepwater", "undertow"]


def site_players(names=None, url=None):
    """What the site says of the league's bots."""
    return {name: {"id": name, "rating": ELO[name], "type": "code" if name in minute.BUILDS else "reference",
                   "seconds": SECONDS.get(name)} for name in ELO}


def entry(directory, **changes):
    """A sealed entry of the 1 Minute track in `directory`, and its id."""
    archive = archive_of({"bot.py": b"print('END')\n", "bot.toml": b'run = "python bot.py"\n'})
    record = {"id": "20261226-012209-claude-opus-5-6-1h", "name": "claude-opus-5-6-1h", "track": "islets-minute",
              "model": "claude-opus-5-6", "effort": "xhigh", "conditions": {"hours": 1.0}, "sealed": True,
              "state": "done", "submission_sha256": hashlib.sha256(archive).hexdigest(), **changes}
    folder = Path(directory) / record["id"]
    folder.mkdir()
    (folder / "entry.json").write_text(json.dumps(record), encoding="utf-8")
    (folder / "submission.tar").write_bytes(archive)
    return record["id"]


def replay(seed, winner, round=40, reason="elimination", turn_ms=60000):
    """A league game's replay as it is kept, with its first line and its last."""
    lines = [{"type": "start", "seed": seed, "players": [{"name": "", "turn_ms": turn_ms}] * 2},
             {"type": "result", "winner": winner, "round": round, "reason": reason}]
    return base64.b64encode(gzip.compress("\n".join(map(json.dumps, lines)).encode(), mtime=0)).decode()


class Games:
    """Stands in for the games: the entry beats the bots named, and loses to
    the others. `broken` names opponents whose games can't be played."""

    def __init__(self, beats=(), broken=()):
        self.beats, self.broken, self.played, self.builds = set(beats), set(broken), [], set()

    def match(self, binary, bot, label, other, side, seed, game_id, *, builds=None):
        if other in self.broken:
            raise BenchmarkError(f"The runner could not finish {game_id} (exit 1)")
        self.played.append((other, side, seed, bot.name, label))
        self.builds.add(builds)
        sides = [bot.name, other] if side == 1 else [other, bot.name]
        winner = side if other in self.beats else 3 - side
        return dict(name=game_id, seed=seed, p1=sides[0], p2=sides[1], replay=replay(seed, winner), round=40,
                    reason="elimination", winner=winner, turns=40, usedMs=40 * 30_000)


class Site:
    """Stands in for the site and the runner's token for it: the league's
    players and games that it has, and what it is sent."""

    url = "https://site.test"

    def __init__(self, players=(), games=()):
        self.players = {player["id"]: dict(player) for player in players}
        self.games = {name: tuple(seats) for name, seats in dict(games).items()}
        self.sent = []

    def call(self, path, data=None):
        if data is None and path == minute.RUNNER_GAMES:
            return {"names": sorted(self.games)}
        if data is None and path == "/api/arena/standings?league=minute":
            # As the site counts them: a player's games are the ones it has a seat in.
            return {"players": [dict(player, games=sum(player["id"] in seats for seats in self.games.values()))
                                for player in self.players.values()]}
        assert path == "/api/runner/games" and data["league"] == "minute", (path, data)
        self.sent.append(data)
        for player in data["players"]:
            self.players[player["id"]] = dict(player)
        for game in data["games"]:
            self.games[game["name"]] = (game["p1"], game["p2"])
        return {"added": len(data["games"])}


def run(*arguments, games=None, linked=None, unreadable=(), site=None):
    """Runs `league` as the command line does, and returns what it printed.
    `unreadable` names Code builds that the results checkout hasn't. Without
    a `site`, a run that reaches for the runner's token fails."""
    games = games or Games()

    def code_bot(name, repo):
        if name in unreadable:
            raise BenchmarkError(f"Cannot read {name} in {repo}. Git reported a bad object")

    def token():
        if site is None:
            raise AssertionError("reached for the site's token")
        return site

    with mock.patch.object(sys, "argv", ["benchmark.py", "league", *arguments]), \
            mock.patch.object(cli, "load_keys", return_value=([], [])), \
            mock.patch.object(league.minute_uploads, "match", games.match), \
            mock.patch.object(league.minute, "standings", site_players), \
            mock.patch.object(league.minute, "CodeBot", code_bot), \
            mock.patch.object(league.play, "runner", return_value="bitbath"), \
            mock.patch.object(league.play, "opponent", return_value="python bot.py"), \
            mock.patch.object(league.play_store, "LINKED", linked), \
            mock.patch.object(league.rated, "site", token), \
            contextlib.redirect_stdout(io.StringIO()) as said:
        cli.main()
    return said.getvalue()


class League(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.entries = Path(directory.name)
        patch = mock.patch.object(league, "ENTRIES", self.entries)
        patch.start()
        self.addCleanup(patch.stop)

    def games(self, entry_id):
        return sorted(path.name for path in (self.entries / entry_id / "league").glob("*.json"))

    def test_an_entry_is_called_by_its_model_its_effort_and_its_time(self):
        def called(model, effort, hours):
            return league.title({"model": model, "effort": effort, "conditions": {"hours": hours}})

        self.assertEqual(called("claude-opus-5-6", "xhigh", 1.0), "Claude Opus 5.6 \u00b7 xhigh \u00b7 1h")
        self.assertEqual(called("gpt-6.3-astra", None, 4), "GPT\u20116.3 Astra \u00b7 4h")
        self.assertEqual(called("openrouter/deepseek/deepseek-v4.1-flash", "high", 0.5),
                         "Deepseek V4.1 Flash \u00b7 high \u00b7 30m")

    def test_only_a_sealed_entry_of_a_league_track_plays(self):
        for changes, words in (({"track": "islets"}, "whose entries play in an arena"),
                               ({"sealed": False, "state": "paused"}, "isn't sealed"),
                               ({"submission_sha256": "0" * 64}, "isn't the submission that was sealed")):
            with tempfile.TemporaryDirectory() as directory, mock.patch.object(league, "ENTRIES", Path(directory)):
                with self.assertRaisesRegex(BenchmarkError, words):
                    league.sealed(entry(directory, **changes))
        with self.assertRaisesRegex(BenchmarkError, "no entry nothing"):
            league.sealed("nothing")

    def test_it_plays_the_leagues_field_once_from_each_side_and_is_rated(self):
        entry_id, games = entry(self.entries), Games(beats={"naval", "forager", "supply"})
        said = run(entry_id, games=games, linked=Path("results/plays"))
        # Every opponent of the league, the Code builds too, on the league's first seed, from both sides.
        self.assertEqual(sorted(games.played), sorted((bot, side, minute.FIRST_SEED, "claude-opus-5-6-1h",
                                                       "Claude Opus 5.6 \u00b7 xhigh \u00b7 1h")
                                                      for bot in minute.ORDER for side in (1, 2)))
        self.assertIn("24 games to play, 0 already played, 1 at a time", said)
        self.assertIn("game 24 of 24:", said)
        # The opponents that answer soonest come first, and the slowest Code builds last.
        self.assertEqual([(bot, side) for bot, side, *_ in games.played],
                         [(bot, side) for side in (1, 2) for bot in REFERENCES]
                         + [(bot, side) for bot in ("underflow", "fathom", "riptide", "deepwater", "undertow") for side in (1, 2)])
        self.assertIn("The quickest opponents first: Trident, Breakwater, Armada, Brigantine, Naval, Forager, Supply, "
                      "Underflow (2 s a turn), Fathom (14 s a turn), Riptide (21 s a turn), Deepwater (41 s a turn), "
                      "Undertow (42 s a turn).", said)
        self.assertLess(said.index("started: against Trident, moving first"),
                        said.index("started: against Trident, moving second"))
        self.assertLess(said.index("started: against Supply, moving second"),
                        said.index("started: against Underflow, moving first"))
        self.assertEqual(games.builds, {Path("results")})    # the linked checkout
        self.assertIn("won against Naval by elimination in round 40, 30.0 s a turn", said)
        self.assertNotIn("Left out", said)
        self.assertNotIn("hasn't played", said)
        # The games are kept with the entry, each with its replay and the opponent's rating then.
        kept = self.games(entry_id)
        self.assertEqual(len(kept), 25)
        self.assertIn(f"eval-{entry_id}-trident-2-8411.json", kept)
        game = json.loads((self.entries / entry_id / "league" / f"eval-{entry_id}-trident-2-8411.json").read_text())
        self.assertEqual((game["p1"], game["p2"], game["opponent"], game["side"], game["elo"], game["replay"]),
                         ("trident", "claude-opus-5-6-1h", "trident", 2, 1735, replay(8411, 1)))
        # Its rating is the league's own estimate from those results.
        results = [(ELO[bot], 1 if bot in games.beats else 0) for bot in minute.ORDER for _ in (1, 2)]
        expected = rated.rating(results, provisional_threshold=rated.EVAL_THRESHOLD)
        rating = json.loads((self.entries / entry_id / "league" / "rating.json").read_text())
        self.assertEqual({key: rating[key] for key in expected}, expected)
        self.assertEqual((rating["id"], rating["name"], rating["type"], rating["games"], rating["seconds"]),
                         ("claude-opus-5-6-1h", "Claude Opus 5.6 \u00b7 xhigh \u00b7 1h", "coding-eval", 24, 30.0))
        self.assertEqual(rating["against"]["naval"], {"elo": 1000, "won": 2, "drawn": 0, "lost": 0})
        self.assertTrue(1000 < rating["rating"] < 1277)   # it beat the kit's three bots and nothing else
        self.assertIn(f"Claude Opus 5.6 \u00b7 xhigh \u00b7 1h: {rating['rating']}", said)
        self.assertIn(f"(90% range {rating['interval'][0]} to {rating['interval'][1]}), from 24 games, "
                      "30 seconds a turn on average.", said)
        self.assertIn("  naval          1000     2      0     0", said)

        # Run again, it plays nothing and says the same. So does --standings, which asks the site nothing.
        again = Games()
        self.assertIn(f": {rating['rating']}", run(entry_id, games=again, linked=Path("results/plays")))
        with mock.patch.object(league.minute, "standings", side_effect=AssertionError("asked the site")):
            self.assertIn(f": {rating['rating']}", run(entry_id, "--standings", games=again))
        self.assertEqual(again.played, [])

    def test_without_the_results_checkout_it_plays_the_reference_bots(self):
        entry_id, games = entry(self.entries), Games()
        said = run(entry_id, games=games)
        self.assertIn("Left out: fathom, deepwater, riptide, undertow, underflow. They are kept in the private results checkout: "
                      "name it with --results, or link it (.bitbath-results).", said)
        self.assertEqual(sorted({bot for bot, *_ in games.played}), sorted(REFERENCES))
        self.assertIn("14 games to play", said)
        self.assertIn("It hasn't played fathom, deepwater, riptide, undertow, underflow, so this isn't its rating against the "
                      "league's whole field.", said)
        # With a results checkout named, the builds are taken from it, and only the missing games are played.
        results = self.entries / "results"
        (results / "bots").mkdir(parents=True)
        more = Games()
        said = run(entry_id, "--results", str(results), games=more)
        self.assertEqual([bot for bot, *_ in more.played],
                         ["underflow", "underflow", "fathom", "fathom", "riptide", "riptide", "deepwater", "deepwater",
                          "undertow", "undertow"])
        self.assertEqual(more.builds, {results.resolve()})
        self.assertIn("10 games to play, 14 already played", said)
        self.assertIn("The quickest opponents first: Underflow (2 s a turn), Fathom (14 s a turn), Riptide (21 s a turn), "
                      "Deepwater (41 s a turn), Undertow (42 s a turn).", said)
        self.assertIn("from 24 games", said)
        self.assertNotIn("hasn't played", said)
        self.assertNotIn("Left out", said)

    def test_the_results_checkout_is_checked_before_a_game_starts(self):
        entry_id, games = entry(self.entries), Games()
        with self.assertRaisesRegex(SystemExit, "isn't a results checkout: it has no bots directory"):
            run(entry_id, "--results", str(self.entries / "nothing"), games=games)
        results = self.entries / "results"
        (results / "bots").mkdir(parents=True)
        # A build that the checkout hasn't stops the run at once, and not after the quick games.
        with self.assertRaisesRegex(SystemExit, "Cannot read riptide"):
            run(entry_id, "--results", str(results), games=games, unreadable={"riptide"})
        self.assertEqual(games.played, [])
        self.assertEqual(self.games(entry_id), [])

    def test_chosen_opponents_more_seeds_and_games_at_once(self):
        entry_id, games = entry(self.entries), Games(beats={"naval"})
        said = run(entry_id, "--against", "naval,trident", "--seeds", "2", "--jobs", "3", games=games)
        self.assertEqual(sorted(games.played), sorted((bot, side, seed, "claude-opus-5-6-1h",
                                                       "Claude Opus 5.6 \u00b7 xhigh \u00b7 1h")
                                                      for bot in ("naval", "trident") for side in (1, 2)
                                                      for seed in (8411, 8412)))
        self.assertIn("8 games to play, 0 already played, 3 at a time", said)
        self.assertIn("from 8 games", said)
        self.assertIn("It hasn't played fathom, breakwater, deepwater, armada, riptide, undertow, underflow, brigantine, "
                      "forager, supply", said)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            run(entry_id, "--against", "naval,nobody")

    def test_a_game_that_cant_be_played_is_left_for_the_next_run(self):
        entry_id = entry(self.entries)
        said = run(entry_id, "--against", "naval,trident", games=Games(broken={"trident"}))
        self.assertIn("2 games couldn't be played. Run the command again to play them. The first: against trident: "
                      "The runner could not finish", said)
        self.assertIn("from 2 games", said)
        self.assertEqual(len(self.games(entry_id)), 3)
        said = run(entry_id, "--against", "naval,trident", games=Games())
        self.assertIn("2 games to play, 2 already played", said)
        self.assertIn("from 4 games", said)
        # With no game at all, there is nothing to rate.
        other = entry(self.entries, id="20261226-020000-other-1h", name="other-1h")
        said = run(other, "--against", "trident", games=Games(broken={"trident"}))
        self.assertIn("other-1h has played no league game yet.", said)
        self.assertEqual(self.games(other), [])

    def whole_field(self, **games):
        """An entry that has played the league's whole field on its first map."""
        entry_id = entry(self.entries)
        run(entry_id, games=Games(**games), linked=Path("results/plays"))
        return entry_id

    def rating(self, entry_id):
        return json.loads((self.entries / entry_id / "league" / "rating.json").read_text())

    def test_publishing_lists_the_entry_with_its_games(self):
        entry_id = self.whole_field(beats={"naval", "forager", "supply"})
        rating, site, nothing = self.rating(entry_id), Site(), Games()
        mark = "?" if rating["provisional"] else ""
        said = run(entry_id, "--publish", games=nothing, site=site)
        self.assertEqual(nothing.played, [])
        sent, = site.sent
        # Its standing, as the site keeps a league's players, and nothing else of it.
        self.assertEqual(sent["players"], [{"id": "claude-opus-5-6-1h", "name": NAME, "type": "coding-eval",
                                            "rating": rating["rating"], "deviation": rating["deviation"],
                                            "interval": rating["interval"], "seconds": 30.0}])
        # Every game of it, each as the site takes a game.
        self.assertEqual(sorted(game["name"] for game in sent["games"]),
                         sorted(f"eval-{entry_id}-{bot}-{side}-8411" for bot in minute.ORDER for side in (1, 2)))
        self.assertIn({"name": f"eval-{entry_id}-naval-2-8411", "seed": 8411, "p1": "naval", "p2": "claude-opus-5-6-1h",
                       "winner": 2, "round": 40, "reason": "elimination", "replay": replay(8411, 2)}, sent["games"])
        self.assertIn(f"{NAME} is listed on https://site.test as a Coding Eval of the 1 Minute league: "
                      f"{rating['rating']}{mark} (deviation {rating['deviation']}), with 24 games, 24 of them sent now. "
                      "https://site.test/bot.html?id=claude-opus-5-6-1h&league=minute", said)

        # Published again, nothing goes: the site has all of it.
        said = run(entry_id, "--publish", site=site)
        self.assertEqual(len(site.sent), 1)
        self.assertIn(f"https://site.test already lists {NAME} as it stands here: {rating['rating']}{mark}, with all 24 "
                      "of its games.", said)

        # After a second map only its games go, in batches, each with the standing from all 48.
        run(entry_id, "--seeds", "2", games=Games(beats={"naval", "forager", "supply", "brigantine", "armada"}),
            linked=Path("results/plays"))
        later = self.rating(entry_id)
        self.assertNotEqual(later["rating"], rating["rating"])
        with mock.patch.object(league.uploads, "PUBLISH_GAMES", 10):
            said = run(entry_id, "--publish", site=site)
        batches = site.sent[1:]
        self.assertEqual([len(batch["games"]) for batch in batches], [10, 10, 4])
        self.assertEqual({game["seed"] for batch in batches for game in batch["games"]}, {8412})
        self.assertEqual({batch["players"][0]["rating"] for batch in batches}, {later["rating"]})
        self.assertIn("with 48 games, 24 of them sent now.", said)

    def test_only_whole_maps_against_the_whole_field_are_published(self):
        entry_id, site = entry(self.entries), Site()
        self.assertIn("has played no league game yet", run(entry_id, "--publish", site=site))
        # Some of the field.
        run(entry_id, "--against", "naval,trident")
        with self.assertRaisesRegex(SystemExit, "claude-opus-5-6-1h has 20 league games still to play on the maps it "
                                                "began"):
            run(entry_id, "--publish", site=site)
        # The reference bots and no Code build, as without the results checkout.
        run(entry_id)
        with self.assertRaisesRegex(SystemExit, "has 10 league games still to play"):
            run(entry_id, "--publish", site=site)
        # A second map that was begun and not finished.
        run(entry_id, linked=Path("results/plays"))
        run(entry_id, "--against", "naval", "--seeds", "2")
        with self.assertRaisesRegex(SystemExit, "has 22 league games still to play"):
            run(entry_id, "--publish", site=site)
        self.assertEqual(site.sent, [])

    def test_an_entry_isnt_listed_under_a_name_that_another_player_has(self):
        entry_id = self.whole_field()
        other = {"id": "claude-opus-5-6-1h", "name": "Somebody", "rating": 1500}
        site = Site([dict(other, type="reasoning-eval")])
        with self.assertRaisesRegex(SystemExit, "already has a player called claude-opus-5-6-1h, and it isn't a "
                                                "Coding Eval"):
            run(entry_id, "--publish", site=site)
        # Another entry that was called the same has its games there.
        theirs = {f"eval-20261101-000000-claude-opus-5-6-1h-naval-{side}-8411": ("claude-opus-5-6-1h", "naval")
                  for side in (1, 2)}
        again = Site([dict(other, type="coding-eval")], theirs)
        with self.assertRaisesRegex(SystemExit, "lists claude-opus-5-6-1h with 2 games, and 0 of them are this "
                                                "entry's"):
            run(entry_id, "--publish", site=again)
        self.assertEqual(site.sent + again.sent, [])

    def test_a_game_is_checked_before_anything_is_sent(self):
        entry_id, site = self.whole_field(), Site()
        path = self.entries / entry_id / "league" / f"eval-{entry_id}-naval-1-8411.json"
        kept = json.loads(path.read_text())
        for changes, words in (({"winner": 1}, "has the replay of another game, or of one that ended otherwise"),
                               ({"replay": replay(8412, 2)}, "has the replay of another game"),
                               ({"replay": replay(8411, 2, turn_ms=1000)}, "has the replay of another game"),
                               ({"replay": "H4sI"}, "has a replay that can't be read"),
                               ({"p1": "somebody"}, "isn't one of"),
                               ({"name": "eval-other-naval-1-8411"}, "isn't one of")):
            path.write_text(json.dumps(dict(kept, **changes)))
            with self.assertRaisesRegex(SystemExit, words):
                run(entry_id, "--publish", site=site)
        self.assertEqual(site.sent, [])

    def test_a_draw_is_half_a_win(self):
        self.assertEqual([league.points({"winner": winner, "side": 2}) for winner in (2, 1, 0, None)], [1, 0, 0.5, 0.5])


if __name__ == "__main__":
    unittest.main()
