-- A name becomes one account's, whatever its capitals. Of accounts that
-- share one, the first to register keeps it. Each later one has the start
-- of its id added to its name, so that the index can be made.
UPDATE `accounts` SET `name` = rtrim(substr(`name`, 1, 39)) || ' ' || substr(`id`, 1, 8)
WHERE `rowid` NOT IN (SELECT min(`rowid`) FROM `accounts` GROUP BY `name` COLLATE NOCASE);
--> statement-breakpoint
CREATE UNIQUE INDEX `accounts_name_unique` ON `accounts` ("name" COLLATE NOCASE);
