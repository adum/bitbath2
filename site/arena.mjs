// Tournament games, for the bot pages (web/bot.html). The arena runs on a PC,
// not here: its runner (bench/uploads.py) publishes each Islets season's
// games, and the games of the bots players upload, with their replays. This
// serves a bot's games and any of their replays, and the games people played
// against the bot on the site, which the games table holds.
import standings from "../web/islets-standings.js";

const json = (body, status = 200, cache = "no-store") => Response.json(body, { status, headers: { "Cache-Control": cache } });
const error = (message, status) => json({ error: message }, status);

const SEASON = /^[a-z0-9][a-z0-9-]{0,63}$/;
// A bot is a season's bot, or a guest, whose name is up to 32 letters, digits, '-' and '_'.
const BOT = /^[a-z0-9][a-z0-9_-]{0,63}$/i;
// A game is named for its folder in the arena: islets-seed1001-forager-vs-supply.
const GAME = /^[a-z0-9][a-z0-9_.-]{0,159}$/i;
// The most games the runner sends at once, and the most a replay may take.
const BATCH = 50;
const MAX_REPLAY = 1500 * 1024;

/** The runner: the names of the games the site has of a season, so it sends only the rest. */
export async function publishedGames(env, url) {
  const season = url.searchParams.get("season") || "";
  if (!SEASON.test(season)) return error("Give the season, such as ?season=islets-3.", 400);
  const { results } = await env.DB.prepare("SELECT name FROM arena_games WHERE season = ?").bind(season).all();
  return json({ season, names: results.map(row => row.name) });
}

/** The runner: a batch of a season's games. A game the site has already is replaced. */
export async function addGames(env, data) {
  const games = Array.isArray(data?.games) ? data.games : null;
  const int = x => Number.isSafeInteger(x) && x >= 0;
  if (!data || !SEASON.test(data.season ?? "") || !games || games.length > BATCH || !games.every(g => g &&
      GAME.test(g.name ?? "") && BOT.test(g.p1 ?? "") && BOT.test(g.p2 ?? "") && int(g.seed) && [0, 1, 2].includes(g.winner) &&
      int(g.round) && typeof g.reason === "string" && g.reason.length <= 32 &&
      typeof g.replay === "string" && g.replay.length <= MAX_REPLAY))
    return error(`Send a season and up to ${BATCH} games, each with its name, p1, p2, seed, winner (0 for a draw), ` +
      "round, reason, and replay (gzipped, in base64).", 400);
  const db = env.DB, now = Date.now();
  if (games.length) await db.batch(games.map(g => db.prepare(`INSERT INTO arena_games
      (season, name, p1, p2, seed, winner, round, reason, replay, published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT (season, name) DO UPDATE SET p1 = excluded.p1, p2 = excluded.p2, seed = excluded.seed,
      winner = excluded.winner, round = excluded.round, reason = excluded.reason, replay = excluded.replay,
      published_at = excluded.published_at`)
    .bind(data.season, g.name, g.p1, g.p2, g.seed, g.winner, g.round, g.reason, g.replay, now)));
  return json({ added: games.length });
}

/** A bot's games in a season, and with its name on the Play page, the games people played against it there. */
async function botGames(env, bot, url) {
  const season = url.searchParams.get("season") || standings.season;
  if (!SEASON.test(season)) return error("Invalid season.", 400);
  const name = (url.searchParams.get("name") || "").slice(0, 128);
  const db = env.DB;
  const [games, people] = await db.batch([
    db.prepare(`SELECT name, p1, p2, seed, winner, round, reason FROM arena_games
      WHERE season = ? AND (p1 = ? OR p2 = ?) ORDER BY seed, name`).bind(season, bot, bot),
    // A game against a bot has no second account. Its outcome is the person's.
    // A game against it where the arena's PC hosts it has its name.
    db.prepare(`SELECT g.id, g.account_id AS playerId, COALESCE(a.name, g.player_name) AS player, g.map_name AS map,
        g.human_seat AS seat, g.round, g.outcome, g.updated_at AS updatedAt, g.opponent_elo IS NOT NULL AS rated
      FROM games g LEFT JOIN accounts a ON a.id = g.account_id
      WHERE (g.opponent = ? OR g.hosted_bot = ?) AND g.second_account_id IS NULL AND g.outcome IS NOT NULL AND g.round >= 2
      ORDER BY g.updated_at DESC, g.id LIMIT 100`).bind(name, bot),
  ]);
  return json({ season, bot, games: games.results, people: people.results });
}

/** A game's replay, as the viewer reads it. */
async function replay(env, season, name) {
  const row = await env.DB.prepare("SELECT replay FROM arena_games WHERE season = ? AND name = ?").bind(season, name).first();
  if (!row) return error("No such game.", 404);
  const bytes = Uint8Array.from(atob(row.replay), c => c.charCodeAt(0));
  return new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip")), {
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "public, max-age=3600" },
  });
}

export async function arenaApi(env, request, url) {
  if (request.method !== "GET") return error("Use GET.", 405);
  let parts;
  try {
    parts = url.pathname.split("/").map(decodeURIComponent);
  } catch {
    return error("Unknown endpoint.", 404);
  }
  const [, , , what, a, b, extra] = parts;
  if (what === "bots" && BOT.test(a ?? "") && b === undefined) return botGames(env, a, url);
  if (what === "replays" && SEASON.test(a ?? "") && GAME.test(b ?? "") && extra === undefined) return replay(env, a, b);
  return error("Unknown endpoint.", 404);
}
