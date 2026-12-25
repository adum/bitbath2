// Tournament games, for the bot pages (web/bot.html). The arena runs on a PC,
// not here: its runner (bench/uploads.py) publishes each Islets season's
// games, and the games of the bots players upload, with their replays. This
// serves a bot's games and any of their replays, and the games people played
// against the bot on the site, which the games table holds.
import ranked from "../web/ranked-maps.js";
import leagues from "../web/leagues.js";
import builds from "../bench/minute-builds.json" with { type: "json" };
import { leaguePage, playerWrites, publication, sources } from "./leagues.mjs";
import { againstBot, estimate, prior } from "./rating-model.mjs";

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

function replayStream(encoded) {
  const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
  return new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
}

// Read the runner's Unix seconds once, at publication. An upload may be
// delayed or retried, and the game ID is assigned before the match starts.
async function replayStart(encoded, minuteGame) {
  try {
    let header = "";
    for await (const chunk of replayStream(encoded).pipeThrough(new TextDecoderStream())) {
      header += chunk;
      const end = header.indexOf("\n");
      if (end >= 0) {
        const { started, players, seed } = JSON.parse(header.slice(0, end));
        if (minuteGame && (seed !== minuteGame.seed || players?.length !== 2 ||
            !players.every(p => p.turn_ms === 60000))) return null;
        const ms = started * 1000;
        return Number.isSafeInteger(started) && started > 0 && Number.isFinite(new Date(ms).getTime()) ? ms : null;
      }
      if (header.length > 65536) break;
    }
  } catch {
    // Replays without a readable header still have a result to display.
  }
  return null;
}

/** The runner: the names of the games the site has of a season, so it sends only the rest. */
export async function publishedGames(env, url) {
  const league = url.searchParams.get("league");
  if (league !== null && !ranked.validLeague("islets", league)) return error("Invalid league.", 400);
  const season = league ? publication(league) : url.searchParams.get("season") || "";
  if (!SEASON.test(season)) return error("Give the season, such as ?season=islets-3.", 400);
  const { results } = await env.DB.prepare("SELECT name FROM arena_games WHERE season = ?").bind(season).all();
  return json({ season, names: results.map(row => row.name) });
}

// The upload's record and the replay advance together. The game count guards
// both writes against a concurrent result computed from the same prior.
async function uploadGame(db, id, g) {
  const season = publication("minute");
  const u = await db.prepare(`SELECT guest, posterior, status, COALESCE(games, 0) AS games,
    EXISTS(SELECT 1 FROM arena_games WHERE season=? AND name=?) AS published
    FROM uploads WHERE id=? AND league='minute'`).bind(season, g.name, id).first();
  if (!u) return error("No such 1 Minute upload.", 404);
  const seat = g.p1 === u.guest ? 1 : g.p2 === u.guest ? 2 : 0;
  const other = seat === 1 ? g.p2 : g.p1;
  if (!seat || g.name !== `upload-${id}-${other}-${seat}-${g.seed}` ||
      !Number.isSafeInteger(g.turns) || g.turns < 0 || !Number.isSafeInteger(g.usedMs) ||
      g.usedMs < 0 || g.usedMs > 60000 * g.turns) return error("Invalid upload game.", 400);
  if (u.published) return json({ added: 0 });
  if (u.status !== "playing") return error("This upload is not playing.", 409);
  const opponent = Object.hasOwn(builds, other)
    ? await db.prepare("SELECT rating FROM league_players WHERE league='minute' AND type='code' AND bot=?").bind(other).first()
    : ranked.board("islets", "minute").rows.find(r => r.bot === other);
  if (!opponent) return error("Unknown 1 Minute opponent.", 400);
  const start = await replayStart(g.replay, g);
  if (!start) return error("Expected a 1 Minute replay for this seed.", 400);
  const score = g.winner === 0 ? 0.5 : g.winner === seat ? 1 : 0;
  const weights = againstBot(u.posterior ? JSON.parse(u.posterior) : prior, Math.round(opponent.rating), score);
  const { elo, deviation, interval } = estimate(weights);
  const now = Date.now();
  const [insert] = await db.batch([
    db.prepare(`INSERT INTO arena_games (season, name, p1, p2, seed, winner, round, reason, replay, published_at, started_at)
      SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? FROM uploads
      WHERE id=? AND status='playing' AND COALESCE(games, 0)=? RETURNING name`)
      .bind(season, g.name, g.p1, g.p2, g.seed, g.winner, g.round, g.reason, g.replay, now, start, id, u.games),
    db.prepare(`UPDATE uploads SET rating=?, rating_low=?, rating_high=?, deviation=?, posterior=?,
      games=?, wins=COALESCE(wins,0)+?, draws=COALESCE(draws,0)+?, losses=COALESCE(losses,0)+?,
      turns=turns+?, think_ms=think_ms+?, updated_at=?, rated_at=?
      WHERE id=? AND status='playing' AND COALESCE(games, 0)=?`)
      .bind(elo, ...interval, deviation, JSON.stringify(weights), u.games + 1, +(score === 1), +(score === 0.5),
        +(score === 0), g.turns, g.usedMs, now, now, id, u.games),
  ]);
  return insert.results.length ? json({ added: 1 }) : error("Another game finished first. Retry this result.", 409);
}

/** The runner: a batch of a season's games. A game the site has already is replaced. */
export async function addGames(env, data, uploadId) {
  const league = data?.league;
  if (league !== undefined && (!ranked.validLeague("islets", league) || data.season !== undefined))
    return error("Send either a league or an archive key.", 400);
  if (!league && (data?.players !== undefined || ["islets-minute", "islets-fast"].includes(data?.season)))
    return error("Specify a league for timed publications.", 400);
  const season = league ? publication(league) : data?.season;
  const games = Array.isArray(data?.games) ? data.games : null;
  const int = x => Number.isSafeInteger(x) && x >= 0;
  if (!data || !SEASON.test(season ?? "") || !games || games.length > BATCH || !games.every(g => g &&
      GAME.test(g.name ?? "") && BOT.test(g.p1 ?? "") && BOT.test(g.p2 ?? "") && int(g.seed) && [0, 1, 2].includes(g.winner) &&
      int(g.round) && typeof g.reason === "string" && g.reason.length <= 32 &&
      typeof g.replay === "string" && g.replay.length <= MAX_REPLAY))
    return error(`Send a league or archive key and up to ${BATCH} games, each with its name, p1, p2, seed, winner (0 for a draw), ` +
      "round, reason, and replay (gzipped, in base64).", 400);
  const db = env.DB, now = Date.now();
  if (uploadId) {
    if (league !== "minute" || games.length !== 1 || data.players !== undefined)
      return error("Send one 1 Minute upload game.", 400);
    return uploadGame(db, uploadId, games[0]);
  }
  if (league === "minute" && games.some(g => g.name.startsWith("upload-")))
    return error("Publish upload games with their upload.", 400);
  const players = league ? await playerWrites(db, league, data.players ?? [], games) : [];
  if (!players) return error("Invalid league players, unknown opponent or change to a fixed rating.", 400);
  const starts = await Promise.all(games.map(g => replayStart(g.replay)));
  if (games.length || players.length) await db.batch([...players, ...games.map((g, i) => db.prepare(`INSERT INTO arena_games
      (season, name, p1, p2, seed, winner, round, reason, replay, published_at, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT (season, name) DO UPDATE SET p1 = excluded.p1, p2 = excluded.p2, seed = excluded.seed,
      winner = excluded.winner, round = excluded.round, reason = excluded.reason, replay = excluded.replay,
      published_at = excluded.published_at, started_at = excluded.started_at`)
    .bind(season, g.name, g.p1, g.p2, g.seed, g.winner, g.round, g.reason, g.replay, now, starts[i]))]);
  return json({ added: games.length });
}

/** A bot's games in a season, and with its name on the Play page, the games people played against it there. */
async function botGames(env, bot, url) {
  const archive = url.searchParams.get("season");
  const league = url.searchParams.get("league") ?? (archive === publication("minute") ? "minute" : "fast");
  const map = url.searchParams.get("map") ?? "islets";
  if (!Object.hasOwn(ranked.names, map) || !ranked.validLeague(map, league)) return error("Invalid map or league.", 400);
  const keys = archive && !url.searchParams.has("league") ? [archive] : sources(map, league);
  const season = keys[0];
  if (!SEASON.test(season)) return error("Invalid season.", 400);
  if (season === publication("minute")) bot = leagues.profileId(bot, league);
  const name = (url.searchParams.get("name") || "").slice(0, 128);
  const db = env.DB;
  const [games, people, changes] = await db.batch([
    db.prepare(`SELECT season, name, p1, p2, seed, winner, round, reason, started_at AS startedAt,
        CASE WHEN started_at IS NULL AND season = 'islets-minute' THEN replay END AS missingStart
      FROM arena_games
      WHERE season IN (SELECT value FROM json_each(?)) AND (p1 = ? OR p2 = ?) ORDER BY seed, name`).bind(JSON.stringify(keys), bot, bot),
    // A game against a bot has no second account. Its outcome is the person's.
    // A game against it where the arena's PC hosts it has its name.
    db.prepare(`SELECT g.id, g.account_id AS playerId, COALESCE(a.name, g.player_name) AS player, g.map_name AS map,
        CASE WHEN g.api_revision IS NOT NULL AND g.hosted_bot IS NULL THEN 'code' ELSE 'human' END AS playerType,
        g.human_seat AS seat, g.round, g.outcome, g.updated_at AS updatedAt, g.opponent_elo IS NOT NULL AS rated
      FROM games g LEFT JOIN accounts a ON a.id = g.account_id
      WHERE (g.opponent = ? OR g.hosted_bot = ?) AND g.second_account_id IS NULL AND g.outcome IS NOT NULL AND g.round >= 2
        AND g.map_name = ? AND g.league = ?
      ORDER BY g.updated_at DESC, g.id LIMIT 100`).bind(name, bot, ranked.names[map], league),
    ...(!archive && map === "islets" ? [db.prepare(`SELECT rated_at AS at, rating AS elo,
      rating_low AS low, rating_high AS high FROM bot_rating_changes
      WHERE league=? AND bot=? ORDER BY id`).bind(league, bot)] : []),
  ]);
  // A 1 Minute game can also be published directly in a SQL migration.
  // Read the header only for missing starts. Never send replays in the list.
  for (const g of games.results) {
    if (g.missingStart) g.startedAt = await replayStart(g.missingStart);
    delete g.missingStart;
  }
  // The original seat in each game name retains the effort used for that replay.
  if (season === publication("minute") && (bot === leagues.luna || bot.endsWith("-agy-hand"))) {
    for (const g of games.results) {
      for (const [seat, effort] of g.name.matchAll(/(?:gpt-6-luna|gemini-4-(?:carbon|neon))-([a-z]+)-(?:codex|agy)-hand/g)) {
        if (leagues.profileId(seat, league) === bot) g.effort = effort;
      }
    }
  }
  return json({ season, bot, games: games.results, people: people.results, ratingHistory: changes?.results ?? [] });
}

/** A game's replay, as the viewer reads it. */
async function replay(env, season, name) {
  const row = await env.DB.prepare("SELECT replay FROM arena_games WHERE season = ? AND name = ?").bind(season, name).first();
  if (!row) return error("No such game.", 404);
  return new Response(replayStream(row.replay), {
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
  if ((what === "standings" || what === "games") && a === undefined) return leaguePage(env, what, url.searchParams);
  if (what === "bots" && BOT.test(a ?? "") && b === undefined) return botGames(env, a, url);
  if (what === "replays" && SEASON.test(a ?? "") && GAME.test(b ?? "") && extra === undefined) return replay(env, a, b);
  return error("Unknown endpoint.", 404);
}
