CREATE TABLE `uploads` (
	`id` text PRIMARY KEY NOT NULL,
	`account_id` text NOT NULL,
	`name` text NOT NULL,
	`version` integer NOT NULL,
	`guest` text NOT NULL,
	`archive` text NOT NULL,
	`sha256` text NOT NULL,
	`size` integer NOT NULL,
	`run_command` text,
	`build_command` text,
	`status` text DEFAULT 'waiting' NOT NULL,
	`message` text DEFAULT '' NOT NULL,
	`uploaded_at` integer NOT NULL,
	`updated_at` integer NOT NULL,
	`rating` real,
	`rating_low` real,
	`rating_high` real,
	`games` integer,
	`wins` integer,
	`draws` integer,
	`losses` integer,
	`rated_at` integer,
	FOREIGN KEY (`account_id`) REFERENCES `accounts`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE UNIQUE INDEX `uploads_name_version` ON `uploads` (`name`,`version`);--> statement-breakpoint
CREATE UNIQUE INDEX `uploads_guest` ON `uploads` (`guest`);--> statement-breakpoint
CREATE INDEX `uploads_account` ON `uploads` (`account_id`,`uploaded_at`);--> statement-breakpoint
CREATE INDEX `uploads_status` ON `uploads` (`status`,`uploaded_at`);