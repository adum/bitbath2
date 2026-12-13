ALTER TABLE `rating_changes` ADD `game_number` integer;--> statement-breakpoint
ALTER TABLE `rating_changes` ADD `deviation` integer;--> statement-breakpoint
ALTER TABLE `rating_changes` ADD `rating_low` integer;--> statement-breakpoint
ALTER TABLE `rating_changes` ADD `rating_high` integer;--> statement-breakpoint
ALTER TABLE `rating_changes` ADD `posterior` text;--> statement-breakpoint
CREATE UNIQUE INDEX `rating_changes_sequence` ON `rating_changes` (`account_id`,`map_name`,`game_number`);--> statement-breakpoint
CREATE INDEX `rating_changes_pending` ON `rating_changes` (`id`) WHERE game_number IS NULL;