-- Luna through Codex shares one 1 Minute rating across reasoning efforts.
-- Preserve the original game names, replay bytes, opponents and provisional Elo.
UPDATE league_players SET bot='gpt-6-luna-codex-hand', name='Luna'
WHERE league='minute' AND type='reasoning-eval' AND bot='gpt-6-luna-medium-codex-hand';
--> statement-breakpoint
UPDATE arena_games SET p1='gpt-6-luna-codex-hand'
WHERE season='islets-minute' AND p1='gpt-6-luna-medium-codex-hand';
--> statement-breakpoint
UPDATE arena_games SET p2='gpt-6-luna-codex-hand'
WHERE season='islets-minute' AND p2='gpt-6-luna-medium-codex-hand';
