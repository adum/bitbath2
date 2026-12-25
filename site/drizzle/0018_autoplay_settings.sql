CREATE TABLE `autoplay_settings` (
	`bot` text PRIMARY KEY NOT NULL,
	`disabled` integer DEFAULT false NOT NULL,
	`effort` text
);
--> statement-breakpoint
-- Keep the two live profiles, including their Elo curves and previous games,
-- under stable IDs. Each replay retains its original name and effort.
UPDATE league_players SET bot=replace(bot, '-high-agy-hand', '-agy-hand')
WHERE league='minute' AND type='reasoning-eval'
  AND bot IN ('gemini-4-neon-high-agy-hand', 'gemini-4-carbon-high-agy-hand');
--> statement-breakpoint
UPDATE bot_rating_changes SET bot=replace(bot, '-high-agy-hand', '-agy-hand')
WHERE league='minute' AND bot IN ('gemini-4-neon-high-agy-hand', 'gemini-4-carbon-high-agy-hand');
--> statement-breakpoint
UPDATE arena_games SET p1=replace(p1, '-high-agy-hand', '-agy-hand')
WHERE season='islets-minute' AND p1 IN ('gemini-4-neon-high-agy-hand', 'gemini-4-carbon-high-agy-hand');
--> statement-breakpoint
UPDATE arena_games SET p2=replace(p2, '-high-agy-hand', '-agy-hand')
WHERE season='islets-minute' AND p2 IN ('gemini-4-neon-high-agy-hand', 'gemini-4-carbon-high-agy-hand');
--> statement-breakpoint
INSERT INTO autoplay_settings (bot, disabled, effort) VALUES
  ('gemini-4-neon-agy-hand', 0, 'medium'),
  ('gemini-4-carbon-agy-hand', 1, 'high');
