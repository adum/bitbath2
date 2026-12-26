"""Tests of a sealed entry's games in its league (league.py), with the games
themselves, the site, and Docker stood in for."""

import contextlib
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

ELO = {"trident": 1735, "breakwater": 1668, "armada": 1582, "brigantine": 1277, "naval": 1000, "forager": 605,
       "supply": 138, "fathom": 1793, "deepwater": 1769, "riptide": 2135, "undertow": 2396}
REFERENCES = [name for name in minute.ORDER if name not in minute.BUILDS]
# The seconds a turn that the site has for the Code builds. It has none for a reference bot.
SECONDS = {"fathom": 14.4, "riptide": 21.3, "deepwater": 41.4, "undertow": 41.6}
QUICKEST_FIRST = REFERENCES + ["fathom", "riptide", "deepwater", "undertow"]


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
        return dict(name=game_id, seed=seed, p1=sides[0], p2=sides[1], replay="H4sI", round=40, reason="elimination",
                    winner=side if other in self.beats else 3 - side, turns=40, usedMs=40 * 30_000)


def run(*arguments, games=None, linked=None, unreadable=()):
    """Runs `league` as the command line does, and returns what it printed.
    `unreadable` names Code builds that the results checkout hasn't."""
    games = games or Games()

    def code_bot(name, repo):
        if name in unreadable:
            raise BenchmarkError(f"Cannot read {name} in {repo}. Git reported a bad object")

    with mock.patch.object(sys, "argv", ["benchmark.py", "league", *arguments]), \
            mock.patch.object(cli, "load_keys", return_value=([], [])), \
            mock.patch.object(league.minute_uploads, "match", games.match), \
            mock.patch.object(league.minute, "standings", site_players), \
            mock.patch.object(league.minute, "CodeBot", code_bot), \
            mock.patch.object(league.play, "runner", return_value="bitbath"), \
            mock.patch.object(league.play, "opponent", return_value="python bot.py"), \
            mock.patch.object(league.play_store, "LINKED", linked), \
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
        self.assertIn("22 games to play, 0 already played, 1 at a time", said)
        self.assertIn("game 22 of 22:", said)
        # The opponents that answer soonest come first, and the slowest Code builds last.
        self.assertEqual([(bot, side) for bot, side, *_ in games.played],
                         [(bot, side) for side in (1, 2) for bot in REFERENCES]
                         + [(bot, side) for bot in ("fathom", "riptide", "deepwater", "undertow") for side in (1, 2)])
        self.assertIn("The quickest opponents first: Trident, Breakwater, Armada, Brigantine, Naval, Forager, Supply, "
                      "Fathom (14 s a turn), Riptide (21 s a turn), Deepwater (41 s a turn), Undertow (42 s a turn).",
                      said)
        self.assertLess(said.index("started: against Trident, moving first"),
                        said.index("started: against Trident, moving second"))
        self.assertLess(said.index("started: against Supply, moving second"),
                        said.index("started: against Fathom, moving first"))
        self.assertEqual(games.builds, {Path("results")})    # the linked checkout
        self.assertIn("won against Naval by elimination in round 40, 30.0 s a turn", said)
        self.assertNotIn("Left out", said)
        self.assertNotIn("hasn't played", said)
        # The games are kept with the entry, each with its replay and the opponent's rating then.
        kept = self.games(entry_id)
        self.assertEqual(len(kept), 23)
        self.assertIn(f"eval-{entry_id}-trident-2-8411.json", kept)
        game = json.loads((self.entries / entry_id / "league" / f"eval-{entry_id}-trident-2-8411.json").read_text())
        self.assertEqual((game["p1"], game["p2"], game["opponent"], game["side"], game["elo"], game["replay"]),
                         ("trident", "claude-opus-5-6-1h", "trident", 2, 1735, "H4sI"))
        # Its rating is the league's own estimate from those results.
        results = [(ELO[bot], 1 if bot in games.beats else 0) for bot in minute.ORDER for _ in (1, 2)]
        expected = rated.rating(results, provisional_threshold=rated.EVAL_THRESHOLD)
        rating = json.loads((self.entries / entry_id / "league" / "rating.json").read_text())
        self.assertEqual({key: rating[key] for key in expected}, expected)
        self.assertEqual((rating["id"], rating["name"], rating["type"], rating["games"], rating["seconds"]),
                         ("claude-opus-5-6-1h", "Claude Opus 5.6 \u00b7 xhigh \u00b7 1h", "coding-eval", 22, 30.0))
        self.assertEqual(rating["against"]["naval"], {"elo": 1000, "won": 2, "drawn": 0, "lost": 0})
        self.assertTrue(1000 < rating["rating"] < 1277)   # it beat the kit's three bots and nothing else
        self.assertIn(f"Claude Opus 5.6 \u00b7 xhigh \u00b7 1h: {rating['rating']}", said)
        self.assertIn(f"(90% range {rating['interval'][0]} to {rating['interval'][1]}), from 22 games, "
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
        self.assertIn("Left out: fathom, deepwater, riptide, undertow. They are kept in the private results checkout: "
                      "name it with --results, or link it (.bitbath-results).", said)
        self.assertEqual(sorted({bot for bot, *_ in games.played}), sorted(REFERENCES))
        self.assertIn("14 games to play", said)
        self.assertIn("It hasn't played fathom, deepwater, riptide, undertow, so this isn't its rating against the "
                      "league's whole field.", said)
        # With a results checkout named, the builds are taken from it, and only the missing games are played.
        results = self.entries / "results"
        (results / "bots").mkdir(parents=True)
        more = Games()
        said = run(entry_id, "--results", str(results), games=more)
        self.assertEqual([bot for bot, *_ in more.played],
                         ["fathom", "fathom", "riptide", "riptide", "deepwater", "deepwater", "undertow", "undertow"])
        self.assertEqual(more.builds, {results.resolve()})
        self.assertIn("8 games to play, 14 already played", said)
        self.assertIn("The quickest opponents first: Fathom (14 s a turn), Riptide (21 s a turn), "
                      "Deepwater (41 s a turn), Undertow (42 s a turn).", said)
        self.assertIn("from 22 games", said)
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
        self.assertIn("It hasn't played fathom, breakwater, deepwater, armada, riptide, undertow, brigantine, forager, "
                      "supply", said)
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

    def test_a_draw_is_half_a_win(self):
        self.assertEqual([league.points({"winner": winner, "side": 2}) for winner in (2, 1, 0, None)], [1, 0, 0.5, 0.5])


if __name__ == "__main__":
    unittest.main()
