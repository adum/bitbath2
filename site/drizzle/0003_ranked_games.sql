CREATE TABLE `rating_changes` (
	`id` integer PRIMARY KEY NOT NULL,
	`game_id` text NOT NULL,
	`account_id` text NOT NULL,
	`map_name` text NOT NULL,
	`elo_before` integer NOT NULL,
	`elo_after` integer NOT NULL,
	FOREIGN KEY (`game_id`) REFERENCES `games`(`id`) ON UPDATE no action ON DELETE no action,
	FOREIGN KEY (`account_id`) REFERENCES `accounts`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE UNIQUE INDEX `rating_changes_game_id_unique` ON `rating_changes` (`game_id`);--> statement-breakpoint
CREATE INDEX `rating_changes_account_map` ON `rating_changes` (`account_id`,`map_name`,`id`);--> statement-breakpoint
ALTER TABLE `games` ADD `opponent_elo` integer;