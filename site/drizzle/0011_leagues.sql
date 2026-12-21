CREATE TABLE `league_players` (
	`league` text NOT NULL,
	`bot` text NOT NULL,
	`name` text NOT NULL,
	`type` text NOT NULL,
	`rating` real NOT NULL,
	`seconds` real,
	PRIMARY KEY(`league`, `bot`)
);
--> statement-breakpoint
DROP INDEX `challenges_pair`;--> statement-breakpoint
ALTER TABLE `challenges` ADD `league` text DEFAULT 'fast' NOT NULL;--> statement-breakpoint
CREATE UNIQUE INDEX `challenges_pair` ON `challenges` (`sender`,`recipient`,`map`,`league`,`rated`);--> statement-breakpoint
DROP INDEX `rating_changes_sequence`;--> statement-breakpoint
ALTER TABLE `rating_changes` ADD `league` text DEFAULT 'fast' NOT NULL;--> statement-breakpoint
CREATE UNIQUE INDEX `rating_changes_sequence` ON `rating_changes` (`account_id`,`map_name`,`league`,`game_number`);--> statement-breakpoint
ALTER TABLE `games` ADD `league` text DEFAULT 'fast' NOT NULL;--> statement-breakpoint
CREATE INDEX `games_league_recent` ON `games` (`map_name`,`league`,`updated_at`) WHERE outcome IS NOT NULL;--> statement-breakpoint
CREATE INDEX `arena_games_recent` ON `arena_games` (`season`,`published_at`,`name`);