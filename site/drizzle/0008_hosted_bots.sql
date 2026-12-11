CREATE TABLE `hosts` (
	`id` text PRIMARY KEY NOT NULL,
	`bots` text NOT NULL,
	`seen_at` integer NOT NULL
);
--> statement-breakpoint
ALTER TABLE `games` ADD `hosted_bot` text;--> statement-breakpoint
CREATE INDEX `games_hosted` ON `games` (`hosted_bot`,`updated_at`) WHERE hosted_bot IS NOT NULL;--> statement-breakpoint
CREATE INDEX `games_hosted_open` ON `games` (`hosted_bot`) WHERE hosted_bot IS NOT NULL AND outcome IS NULL;