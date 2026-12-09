CREATE TABLE `accounts` (
	`id` text PRIMARY KEY NOT NULL,
	`name` text NOT NULL,
	`email` text NOT NULL,
	`password_hash` text NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `accounts_email_unique` ON `accounts` (`email`);--> statement-breakpoint
CREATE TABLE `auth_attempts` (
	`source` text PRIMARY KEY NOT NULL,
	`until` integer NOT NULL,
	`attempts` integer NOT NULL
);
--> statement-breakpoint
CREATE TABLE `sessions` (
	`token_hash` text PRIMARY KEY NOT NULL,
	`account_id` text NOT NULL,
	`expires` integer NOT NULL,
	FOREIGN KEY (`account_id`) REFERENCES `accounts`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE INDEX `sessions_expiry` ON `sessions` (`expires`);--> statement-breakpoint
-- Start the account-based scoreboard with empty game and replay tables.
DROP TABLE `turns`;
--> statement-breakpoint
DROP TABLE `games`;
--> statement-breakpoint
CREATE TABLE `games` (
	`id` text PRIMARY KEY NOT NULL,
	`account_id` text NOT NULL REFERENCES accounts(id),
	`player_name` text,
	`opponent` text NOT NULL,
	`map_name` text NOT NULL,
	`human_seat` integer NOT NULL,
	`started_at` integer NOT NULL,
	`updated_at` integer NOT NULL,
	`round` integer DEFAULT 0 NOT NULL,
	`header` text NOT NULL,
	`outcome` text,
	`result` text
);
--> statement-breakpoint
CREATE INDEX `games_recent` ON `games` (`updated_at`);--> statement-breakpoint
CREATE TABLE `turns` (
	`game_id` text NOT NULL,
	`seq` integer NOT NULL,
	`revision` integer NOT NULL,
	`data` text NOT NULL,
	PRIMARY KEY(`game_id`, `seq`),
	FOREIGN KEY (`game_id`) REFERENCES `games`(`id`) ON UPDATE no action ON DELETE no action
);
