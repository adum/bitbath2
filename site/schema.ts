import { index, integer, primaryKey, real, sqliteTable, text, uniqueIndex } from "drizzle-orm/sqlite-core";
import { sql } from "drizzle-orm";

export const accounts = sqliteTable("accounts", {
  id: text("id").primaryKey(),
  name: text("name").notNull(),
  description: text("description").notNull().default(""),
  email: text("email").notNull().unique(),
  passwordHash: text("password_hash").notNull(),
  // A name is one account's, whatever its capitals: a login gives it in place
  // of the email. The database folds the letters A to Z and no others.
}, (a) => [uniqueIndex("accounts_name_unique").on(sql`${a.name} COLLATE NOCASE`)]);

export const sessions = sqliteTable("sessions", {
  tokenHash: text("token_hash").primaryKey(),
  accountId: text("account_id").notNull().references(() => accounts.id),
  expires: integer("expires").notNull(),
}, (s) => [index("sessions_expiry").on(s.expires)]);

export const authAttempts = sqliteTable("auth_attempts", {
  source: text("source").primaryKey(),
  until: integer("until").notNull(),
  attempts: integer("attempts").notNull(),
});

export const games = sqliteTable("games", {
  id: text("id").primaryKey(),
  accountId: text("account_id").notNull().references(() => accounts.id),
  playerName: text("player_name"),
  opponent: text("opponent").notNull(),
  mapName: text("map_name").notNull(),
  league: text("league").notNull().default("fast"),
  humanSeat: integer("human_seat").notNull(),
  startedAt: integer("started_at").notNull(),
  updatedAt: integer("updated_at").notNull(),
  round: integer("round").notNull().default(0),
  header: text("header").notNull(),
  outcome: text("outcome"),
  result: text("result"),
  opponentElo: integer("opponent_elo"),
  apiRevision: integer("api_revision"),
  apiState: text("api_state"),
  apiWriteId: text("api_write_id"),
  secondAccountId: text("second_account_id").references(() => accounts.id),
  activeSeat: integer("active_seat"),
  // A game against a bot that the arena's PC hosts (site/hosted.mjs): the
  // bot's name there. The site referees it as it does a match between
  // people, and the PC plays the bot's turns.
  hostedBot: text("hosted_bot"),
}, (g) => [index("games_recent").on(g.updatedAt), index("games_account_recent").on(g.accountId, g.updatedAt, g.id),
  index("games_league_recent").on(g.mapName, g.league, g.updatedAt).where(sql`outcome IS NOT NULL`),
  index("games_second_recent").on(g.secondAccountId, g.updatedAt), index("games_opponent_recent").on(g.opponent, g.updatedAt),
  index("games_hosted").on(g.hostedBot, g.updatedAt).where(sql`hosted_bot IS NOT NULL`),
  // The PC asks for these every few seconds, so they are read on their own.
  index("games_hosted_open").on(g.hostedBot).where(sql`hosted_bot IS NOT NULL AND outcome IS NULL`)]);

// The PC that hosts bots for the Play page, as it last said: the bots it can
// play, as JSON, and when it said so. It says so every minute while it runs,
// and its bots are offered while it has said so in the last three.
export const hosts = sqliteTable("hosts", {
  id: text("id").primaryKey(),
  bots: text("bots").notNull(),
  seenAt: integer("seen_at").notNull(),
});

// Only pending invitations live here. Acceptance creates a game with the same id.
export const challenges = sqliteTable("challenges", {
  id: text("id").primaryKey(),
  sender: text("sender").notNull().references(() => accounts.id),
  recipient: text("recipient").notNull().references(() => accounts.id),
  map: text("map").notNull(),
  league: text("league").notNull().default("fast"),
  rated: integer("rated").notNull(),
  createdAt: integer("created_at").notNull(),
}, (c) => [uniqueIndex("challenges_pair").on(c.sender, c.recipient, c.map, c.league, c.rated),
  index("challenges_received").on(c.recipient, c.createdAt)]);

export const turns = sqliteTable("turns", {
  gameId: text("game_id").notNull().references(() => games.id),
  seq: integer("seq").notNull(),
  revision: integer("revision").notNull(),
  data: text("data").notNull(),
}, (t) => [primaryKey({ columns: [t.gameId, t.seq] })]);

// One rating change per finished rated game, in database settlement order.
export const ratingChanges = sqliteTable("rating_changes", {
  id: integer("id").primaryKey(),
  gameId: text("game_id").notNull().references(() => games.id),
  accountId: text("account_id").notNull().references(() => accounts.id),
  mapName: text("map_name").notNull(),
  league: text("league").notNull().default("fast"),
  before: integer("elo_before").notNull(),
  after: integer("elo_after").notNull(),
  gameNumber: integer("game_number"),
  deviation: integer("deviation"),
  low: integer("rating_low"),
  high: integer("rating_high"),
  posterior: text("posterior"),
}, (c) => [index("rating_changes_account_map").on(c.accountId, c.mapName, c.id),
  uniqueIndex("rating_changes_sequence").on(c.accountId, c.mapName, c.league, c.gameNumber),
  index("rating_changes_pending").on(c.id).where(sql`game_number IS NULL`),
  uniqueIndex("rating_changes_game_player").on(c.gameId, c.accountId)]);

// Bots players upload, one row per version (site/uploads.mjs). The runner
// plays each as an Islets guest named `<name>-v<version>`. Fast uses the
// guests' table. 1 Minute updates the posterior with each published game.
export const uploads = sqliteTable("uploads", {
  id: text("id").primaryKey(),
  accountId: text("account_id").notNull().references(() => accounts.id),
  name: text("name").notNull(),
  version: integer("version").notNull(),
  guest: text("guest").notNull(),
  league: text("league").notNull().default("fast"),
  posterior: text("posterior"),
  deviation: integer("deviation"),
  turns: integer("turns").notNull().default(0),
  thinkMs: integer("think_ms").notNull().default(0),
  archive: text("archive").notNull(),
  sha256: text("sha256").notNull(),
  size: integer("size").notNull(),
  runCommand: text("run_command"),
  buildCommand: text("build_command"),
  status: text("status").notNull().default("waiting"),
  message: text("message").notNull().default(""),
  uploadedAt: integer("uploaded_at").notNull(),
  updatedAt: integer("updated_at").notNull(),
  rating: real("rating"),
  ratingLow: real("rating_low"),
  ratingHigh: real("rating_high"),
  games: integer("games"),
  wins: integer("wins"),
  draws: integer("draws"),
  losses: integer("losses"),
  ratedAt: integer("rated_at"),
}, (u) => [uniqueIndex("uploads_name_version").on(u.name, u.version), uniqueIndex("uploads_guest").on(u.guest),
  index("uploads_account").on(u.accountId, u.uploadedAt), index("uploads_status").on(u.status, u.uploadedAt)]);

// Timed entries published by the runner. The same bot can play both clocks.
export const leaguePlayers = sqliteTable("league_players", {
  league: text("league").notNull(),
  bot: text("bot").notNull(),
  name: text("name").notNull(),
  type: text("type").notNull(),
  rating: real("rating").notNull(),
  seconds: real("seconds"),
  deviation: integer("deviation"),
  ratingLow: integer("rating_low"),
  ratingHigh: integer("rating_high"),
}, (p) => [primaryKey({ columns: [p.league, p.bot] })]);

// 1 Minute matchmaking settings are independent of runner rating updates.
export const autoplaySettings = sqliteTable("autoplay_settings", {
  bot: text("bot").primaryKey(),
  disabled: integer("disabled", { mode: "boolean" }).notNull().default(false),
  effort: text("effort"),
});

// Timed players and rated uploads share the Islets leaderboard. Each
// uploaded version has its own bot ID. Publications can include many games.
export const botRatingChanges = sqliteTable("bot_rating_changes", {
  id: integer("id").primaryKey(),
  league: text("league").notNull(),
  bot: text("bot").notNull(),
  ratedAt: integer("rated_at").notNull(),
  rating: real("rating").notNull(),
  low: real("rating_low"),
  high: real("rating_high"),
}, (r) => [index("bot_rating_history").on(r.league, r.bot, r.id)]);

// Tournament games, for the bot pages (site/arena.mjs). The arena runs on a
// PC, and its runner (bench/uploads.py) publishes each Islets season's games
// and those of the uploads it plays. `winner` is 1 or 2, or 0 for a draw. The
// replay is kept gzipped, in base64.
export const arenaGames = sqliteTable("arena_games", {
  season: text("season").notNull(),
  name: text("name").notNull(),
  p1: text("p1").notNull(),
  p2: text("p2").notNull(),
  seed: integer("seed").notNull(),
  winner: integer("winner").notNull(),
  round: integer("round").notNull(),
  reason: text("reason").notNull(),
  replay: text("replay").notNull(),
  startedAt: integer("started_at"),
  publishedAt: integer("published_at").notNull(),
}, (g) => [primaryKey({ columns: [g.season, g.name] }), index("arena_games_p1").on(g.season, g.p1),
  index("arena_games_recent").on(g.season, g.publishedAt, g.name),
  index("arena_games_p2").on(g.season, g.p2)]);
