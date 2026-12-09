CREATE TABLE `challenges` (
	`id` text PRIMARY KEY NOT NULL,
	`sender` text NOT NULL,
	`recipient` text NOT NULL,
	`map` text NOT NULL,
	`rated` integer NOT NULL,
	`created_at` integer NOT NULL,
	FOREIGN KEY (`sender`) REFERENCES `accounts`(`id`) ON UPDATE no action ON DELETE no action,
	FOREIGN KEY (`recipient`) REFERENCES `accounts`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE UNIQUE INDEX `challenges_pair` ON `challenges` (`sender`,`recipient`,`map`,`rated`);--> statement-breakpoint
CREATE INDEX `challenges_received` ON `challenges` (`recipient`,`created_at`);--> statement-breakpoint
DROP INDEX `rating_changes_game_id_unique`;--> statement-breakpoint
CREATE UNIQUE INDEX `rating_changes_game_player` ON `rating_changes` (`game_id`,`account_id`);--> statement-breakpoint
ALTER TABLE `games` ADD `second_account_id` text REFERENCES accounts(id);--> statement-breakpoint
ALTER TABLE `games` ADD `active_seat` integer;--> statement-breakpoint
CREATE INDEX `games_second_recent` ON `games` (`second_account_id`,`updated_at`);