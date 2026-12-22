-- Keep the first estimate for every timed player. A benchmark can change
-- during calibration. The runner's existing rules still govern rating locks.
DROP TRIGGER league_rating_insert;
--> statement-breakpoint
CREATE TRIGGER league_rating_insert AFTER INSERT ON league_players
BEGIN
  INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
  VALUES (NEW.league, NEW.bot, CAST(unixepoch('subsec') * 1000 AS INTEGER), NEW.rating, NEW.rating_low, NEW.rating_high);
END;
--> statement-breakpoint
DROP TRIGGER league_rating_update;
--> statement-breakpoint
CREATE TRIGGER league_rating_update AFTER UPDATE OF rating, rating_low, rating_high ON league_players
WHEN NEW.rating IS NOT OLD.rating OR NEW.rating_low IS NOT OLD.rating_low OR NEW.rating_high IS NOT OLD.rating_high
BEGIN
  INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
  VALUES (NEW.league, NEW.bot, CAST(unixepoch('subsec') * 1000 AS INTEGER), NEW.rating, NEW.rating_low, NEW.rating_high);
END;
--> statement-breakpoint
-- Reconstructed with bench.rated.rating from each game's original opponent
-- Elo in runner order. Some games predate started_at. Use replay start times
-- and only include games actually published in this database.
WITH calibration (game, played, elo, low, high) AS (VALUES
  ('20261221-184743-gpt-6-luna-medium-codex-hand-vs-supply-p1-s8411-minute', 1797878863000, 453, 0, 945),
  ('20261221-184743-gpt-6-luna-medium-codex-hand-vs-supply-p2-s8411-minute', 1797878863000, 200, -160, 570),
  ('20261221-211711-gpt-6-luna-xhigh-codex-hand-vs-naval-p1-s8411-minute', 1797887831000, 194, -160, 555),
  ('20261221-211711-gpt-6-luna-xhigh-codex-hand-vs-naval-p2-s8411-minute', 1797887831000, 189, -160, 540),
  ('20261221-230947-claude-opus-5-6-high-cc-hand-vs-naval-p2-s8411-minute', 1797894588000, 1213, 770, 1685),
  ('20261221-231553-claude-opus-5-6-high-cc-hand-vs-armada-p1-s8411-minute', 1797894953000, 1492, 1090, 1900),
  ('20261222-001528-claude-opus-5-6-high-cc-hand-vs-armada-p1-s8412-minute', 1797898528000, 1643, 1300, 2005),
  ('20261222-002238-claude-opus-5-6-high-cc-hand-vs-breakwater-p2-s8411-minute', 1797898958000, 1750, 1445, 2085)
)
INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
SELECT p.league, p.bot, c.played, c.elo, c.low, c.high
FROM calibration c JOIN arena_games g ON g.season='islets-minute' AND g.name=c.game
JOIN league_players p ON p.league='minute' AND p.bot IN (g.p1, g.p2) AND p.type='reasoning-eval'
WHERE NOT EXISTS (SELECT 1 FROM bot_rating_changes r WHERE r.league=p.league AND r.bot=p.bot)
ORDER BY c.game;
--> statement-breakpoint
-- Include the current estimate if another publication arrived before this
-- migration, without repeating a point or changing any leaderboard ratings.
INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
SELECT p.league, p.bot, COALESCE((
    SELECT MAX(COALESCE(g.started_at, g.published_at)) FROM arena_games g
    WHERE g.season='islets-' || p.league AND p.bot IN (g.p1, g.p2)
  ), CAST(unixepoch('subsec') * 1000 AS INTEGER)), p.rating, p.rating_low, p.rating_high
FROM league_players p
LEFT JOIN bot_rating_changes r ON r.id=(
  SELECT MAX(id) FROM bot_rating_changes WHERE league=p.league AND bot=p.bot
)
WHERE r.rating IS NOT p.rating OR r.rating_low IS NOT p.rating_low OR r.rating_high IS NOT p.rating_high;
