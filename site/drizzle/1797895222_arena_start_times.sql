ALTER TABLE arena_games ADD COLUMN started_at INTEGER;
--> statement-breakpoint
-- The 126 original 1 Minute games were seeded by SQL with the replay
-- header's start time in published_at. Runner uploads use the upload clock.
UPDATE arena_games SET started_at = published_at
WHERE season = 'islets-minute' AND published_at <= 1797893204000;
