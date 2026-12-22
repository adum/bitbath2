-- Existing uploads and clients that omit a league stay on Fast.
ALTER TABLE `uploads` ADD `league` text DEFAULT 'fast' NOT NULL;--> statement-breakpoint
ALTER TABLE `uploads` ADD `posterior` text;--> statement-breakpoint
ALTER TABLE `uploads` ADD `deviation` integer;--> statement-breakpoint
ALTER TABLE `uploads` ADD `turns` integer DEFAULT 0 NOT NULL;--> statement-breakpoint
ALTER TABLE `uploads` ADD `think_ms` integer DEFAULT 0 NOT NULL;
--> statement-breakpoint
DROP TRIGGER upload_rating_update;
--> statement-breakpoint
CREATE TRIGGER upload_rating_update AFTER UPDATE OF rating, rating_low, rating_high, status ON uploads
WHEN (NEW.status = 'rated' OR (NEW.league = 'minute' AND NEW.status = 'playing')) AND NEW.rating IS NOT NULL AND
    ((NEW.league = 'fast' AND OLD.status != 'rated') OR NEW.rating IS NOT OLD.rating OR
     NEW.rating_low IS NOT OLD.rating_low OR NEW.rating_high IS NOT OLD.rating_high)
BEGIN
  INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
  VALUES (NEW.league, NEW.guest, NEW.rated_at, NEW.rating, NEW.rating_low, NEW.rating_high);
END;
