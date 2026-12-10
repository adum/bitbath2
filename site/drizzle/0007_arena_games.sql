CREATE TABLE `arena_games` (
	`season` text NOT NULL,
	`name` text NOT NULL,
	`p1` text NOT NULL,
	`p2` text NOT NULL,
	`seed` integer NOT NULL,
	`winner` integer NOT NULL,
	`round` integer NOT NULL,
	`reason` text NOT NULL,
	`replay` text NOT NULL,
	`published_at` integer NOT NULL,
	PRIMARY KEY(`season`, `name`)
);
--> statement-breakpoint
CREATE INDEX `arena_games_p1` ON `arena_games` (`season`,`p1`);--> statement-breakpoint
CREATE INDEX `arena_games_p2` ON `arena_games` (`season`,`p2`);--> statement-breakpoint
CREATE INDEX `games_opponent_recent` ON `games` (`opponent`,`updated_at`);