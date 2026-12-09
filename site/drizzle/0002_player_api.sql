ALTER TABLE `games` ADD `api_revision` integer;--> statement-breakpoint
ALTER TABLE `games` ADD `api_state` text;--> statement-breakpoint
ALTER TABLE `games` ADD `api_write_id` text;--> statement-breakpoint
CREATE INDEX `games_account_recent` ON `games` (`account_id`,`updated_at`,`id`);