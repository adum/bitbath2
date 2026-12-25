import leagues from "../web/leagues.js";
import ranked from "../web/ranked-maps.js";
import minuteNames from "../bench/minute-names.json" with { type: "json" };
import agyModels from "../bench/agy-models.json" with { type: "json" };
import { backfillRatings, ratedAccounts } from "./ratings.mjs";
import { ratingThreshold } from "./rating-model.mjs";
import { fillStartTimes } from "./arena-replay.mjs";

const json = (body, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });

// The old runner keeps its storage keys and replay URLs. New publishers need
// only a league. Earlier long-clock model trials belong to neither feed.
export const publication = league => "islets-" + league;
export function sources(map, league) {
  const original = ranked.board(map, league).season;
  return map === "islets" && league === "fast" ? [original, publication(league)] : [original];
}

export async function ratedUploads(db, league = "fast") {
  const { results } = await db.prepare(`SELECT u.guest AS bot, u.name, u.version, a.name AS owner, a.id AS ownerId,
      u.league, u.deviation, u.think_ms / 1000.0 / NULLIF(u.turns, 0) AS seconds,
      u.rating, u.rating_low, u.rating_high, u.games, u.wins, u.draws, u.losses, u.rated_at AS ratedAt
    FROM uploads u JOIN accounts a ON a.id = u.account_id
    WHERE u.league = ? AND u.rating IS NOT NULL AND (u.status = 'rated' OR (u.league = 'minute' AND u.status = 'playing'))
    ORDER BY u.rating DESC, u.guest`).bind(league).all();
  return results.map(({ rating_low, rating_high, ...row }) => ({ ...row, interval: [rating_low, rating_high] }));
}

// Stored results and older runners can both use the longer model, effort and provider label.
function profileName(league, { id, type, name }) {
  return league === "minute" && type === "reasoning-eval" && Object.hasOwn(minuteNames, id)
    ? minuteNames[id] : name.trim();
}

function efforts(id) {
  const model = id.endsWith("-agy-hand") && id.slice(0, -"-agy-hand".length);
  return Object.hasOwn(agyModels, model) ? agyModels[model] : [];
}

export async function setAutoplay(db, data) {
  const { bot, disabled, effort = null } = data ?? {};
  if (typeof bot !== "string" || typeof disabled !== "boolean" ||
      (efforts(bot).length ? !efforts(bot).includes(effort) : effort !== null))
    return json({ error: "Invalid matchmaking settings." }, 400);
  const saved = await db.prepare(`INSERT INTO autoplay_settings (bot, disabled, effort)
    SELECT bot, ?, ? FROM league_players WHERE league='minute' AND type='reasoning-eval' AND bot=?
    ON CONFLICT (bot) DO UPDATE SET disabled=excluded.disabled, effort=excluded.effort RETURNING bot`)
    .bind(+disabled, effort, bot).first();
  if (!saved) return json({ error: "Unknown 1 Minute reasoning eval." }, 404);
  return json({ disabled, autoplayEffort: effort });
}

// A new game against a Fast entry uses its latest published Elo. The
// tournament table is the fallback until the runner posts an update.
export async function fastEvalRatings(db) {
  const { results } = await db.prepare(`SELECT bot, rating FROM league_players
    WHERE league='fast' AND type='coding-eval'`).all();
  return new Map(results.map(p => [p.bot, Math.round(p.rating)]));
}

async function roster(db, map, league) {
  const field = leagues.field(map, league);
  if (map === "micro") return field;
  for (const u of await ratedUploads(db, league)) field.push({
    ...u, id: u.bot, name: u.name + " v" + u.version, kind: "guest", type: "code",
    provisional: u.deviation != null && u.deviation > ratingThreshold(league, "code"),
  });
  const { results } = await db.prepare(`SELECT p.bot AS id, name, type, rating, seconds, deviation, rating_low, rating_high,
      a.disabled, a.effort
    FROM league_players p LEFT JOIN autoplay_settings a ON a.bot=p.bot AND p.league='minute'
    WHERE p.league=?`)
    .bind(league).all();
  // Fast's original Coding Evals already have tournament records. Apply a
  // newer estimate to the same row so those games still count exactly once.
  const entries = new Map(field.filter(p => leagues.isEval(p.type)).map(p => [p.id, p]));
  for (const { deviation, rating_low, rating_high, disabled, effort, ...p } of results) {
    const entry = entries.get(p.id);
    const player = entry ?? { kind: p.type, games: 0, wins: 0, draws: 0, losses: 0 };
    Object.assign(player, p, { name: profileName(league, p) });
    if (league === "minute" && p.type === "reasoning-eval") {
      player.disabled = !!disabled;
      if (effort) Object.assign(player, { autoplayEffort: effort, efforts: efforts(p.id) });
    }
    if (deviation != null) {
      Object.assign(player, { deviation, interval: [rating_low, rating_high],
        provisional: !leagues.locked(p) && deviation > ratingThreshold(league, p.type) });
    } else if (entry) {
      delete player.interval;
    }
    if (!entry) field.push(player);
  }
  return field;
}

// Runner ratings come from its evaluation, as with uploaded code. Count
// games from unique replays, so retries can't increment a player's record.
async function standings(db, map, league) {
  await backfillRatings(db);
  const [bots, accounts] = await Promise.all([roster(db, map, league), ratedAccounts(db, ranked.names[map], league, true)]);
  if (map === "islets") {
    const key = publication(league);
    const { results } = await db.prepare(`WITH seats AS (
      SELECT p1 AS id, winner, 1 AS seat FROM arena_games WHERE season=?
      UNION ALL SELECT p2, winner, 2 FROM arena_games WHERE season=?
    ) SELECT id, COUNT(*) AS games, SUM(winner=seat) AS wins, SUM(winner=0) AS draws,
      SUM(winner=3-seat) AS losses FROM seats GROUP BY id`).bind(key, key).all();
    const extra = new Map(results.map(r => [r.id, r]));
    for (const bot of bots) {
      // Each 1 Minute upload already counts its matches as they are published.
      if (league === "minute" && bot.kind === "guest") continue;
      const stats = extra.get(bot.id);
      if (stats) for (const k of ["wins", "draws", "losses", "games"]) bot[k] += stats[k];
    }
  }
  const players = leagues.rank(bots.concat(accounts.map(a => ({ ...a, account: true }))));
  return json({ map, league, players });
}

// One feed includes both public, completed account games and arena replays.
// Filter *before* paging and match either seat, counting a match only once.
async function games(env, map, league, params) {
  const filter = params.get("filter") ?? "all";
  const offset = Number(params.get("offset") ?? 0), limit = Number(params.get("limit") ?? 20);
  if (!leagues.validFilter(filter) || !Number.isSafeInteger(offset) || offset < 0 ||
      !Number.isInteger(limit) || limit < 1 || limit > 50) return json({ error: "Invalid filter or page." }, 400);
  const db = env.DB, bots = await roster(db, map, league);
  const byId = new Map(bots.map(b => [b.id, b]));
  const aliases = new Map(bots.map(b => [b.name, b.id]));
  // Older browser and player API games store an opponent's display name.
  // Some practice bots (e.g. Greedy) have no Islets tournament result.
  for (const b of env.runtime?.bots?.list || []) {
    if (!byId.has(b.id)) byId.set(b.id, { id: b.id, name: b.name, type: b.kind === "entry" ? "coding-eval" : "reference" });
    aliases.set(b.name, b.id);
  }
  const selected = [...byId.values()].filter(b => leagues.matches(b.type, filter)).map(b => b.id);
  const ids = new Set(selected);
  const labels = [...aliases].filter(([, id]) => ids.has(id)).map(([label]) => label);
  const human = leagues.matches("human", filter), code = leagues.matches("code", filter);
  const filtered = filter !== "all";
  // The rankings preview only needs the newest games. Merge the indexed
  // streams directly so it doesn't have to count the entire game history.
  const preview = params.get("preview") === "1";
  const keys = sources(map, league);
  const arena = `
    SELECT season, name, p1, p2, seed, round, winner, published_at AS played, started_at AS startedAt, NULL AS person,
      NULL AS personName, NULL AS other, NULL AS opponent, NULL AS hosted, NULL AS seat, NULL AS api
    FROM arena_games WHERE season=?
      ${filtered ? "AND (p1 IN (SELECT value FROM json_each(?)) OR p2 IN (SELECT value FROM json_each(?)))" : ""}`;
  const { results } = await db.prepare(`WITH feed AS (
    ${keys.map(() => arena).join(" UNION ALL ")}
    UNION ALL
    SELECT NULL, g.id, NULL, NULL, json_extract(g.header,'$.seed'), g.round,
      CASE g.outcome WHEN 'draw' THEN 0 WHEN 'win' THEN g.human_seat ELSE 3-g.human_seat END,
      g.updated_at, g.started_at, g.account_id, COALESCE(a.name, g.player_name), g.second_account_id, g.opponent, g.hosted_bot,
      g.human_seat, g.api_revision IS NOT NULL AND g.second_account_id IS NULL AND g.hosted_bot IS NULL AS api
    FROM games g LEFT JOIN accounts a ON a.id=g.account_id
    WHERE g.map_name=? AND g.league=? AND g.outcome IS NOT NULL AND g.round >= 2
      ${filtered ? `AND (CASE WHEN api THEN ? ELSE ? END OR (g.second_account_id IS NULL AND
        (g.hosted_bot IN (SELECT value FROM json_each(?)) OR g.opponent IN (SELECT value FROM json_each(?)))))` : ""}
  ) SELECT *${preview ? "" : ", COUNT(*) OVER () AS total"} FROM feed ORDER BY played DESC, season, name LIMIT ? OFFSET ?`)
    .bind(...keys.flatMap(key => filtered ? [key, JSON.stringify(selected), JSON.stringify(selected)] : [key]),
      ranked.names[map], league, ...(filtered ? [Number(code), Number(human), JSON.stringify(selected), JSON.stringify(labels)] : []),
      limit, offset).all();
  await fillStartTimes(db, results);
  // Show current standings for both seats. Only look up the accounts on
  // this page, including the second player in a human challenge.
  const accounts = new Set(results.flatMap(g => [g.person, g.other]).filter(Boolean));
  const ratings = new Map();
  if (accounts.size) {
    const { results: rows } = await db.prepare(`SELECT ids.value AS account,
        (SELECT elo_after FROM rating_changes WHERE account_id=ids.value AND map_name=? AND league=?
         ORDER BY id DESC LIMIT 1) AS rating
      FROM json_each(?) AS ids`).bind(ranked.names[map], league, JSON.stringify([...accounts])).all();
    for (const r of rows) ratings.set(r.account, r.rating);
  }
  function account(id, name, type) {
    return { account: true, id, name: name || "Guest", type, rating: ratings.get(id) ?? null };
  }
  function bot(id, label) {
    const p = byId.get(id);
    return { id: p?.id, name: p?.name ?? label ?? id, type: p?.type ?? "code", rating: p?.rating ?? null };
  }
  const list = results.map(g => {
    const seats = g.season ? [bot(g.p1), bot(g.p2)] : [
      account(g.person, g.personName, g.api ? "code" : "human"),
      g.other ? account(g.other, g.opponent, "human")
        : bot(g.hosted ?? aliases.get(g.opponent), g.opponent),
    ];
    if (g.seat === 2) seats.reverse();
    const replay = g.season ? "/api/arena/replays/" + g.season + "/" + g.name : "/api/games/" + g.name + "/replay";
    return { seats, round: g.round, seed: g.seed, winner: g.winner, replay, startedAt: g.startedAt, played: g.played };
  });
  return json(preview ? { games: list } : { games: list, total: results[0]?.total ?? 0 });
}

export function leaguePage(env, page, params) {
  const map = params.get("map") ?? "islets", league = params.get("league") ?? "fast";
  if (!Object.hasOwn(ranked.names, map) || !ranked.validLeague(map, league))
    return json({ error: "Choose a supported map and league." }, 400);
  return page === "games" ? games(env, map, league, params) : standings(env.DB, map, league);
}

// Only the authenticated runner can introduce timed bots. A player's type
// stays the same. Reference bots keep their original Elo in each league.
export async function playerWrites(db, league, players, games) {
  if (!Array.isArray(players) || players.length > 50) return null;
  const known = new Map((await roster(db, "islets", league)).map(p => [p.id, p]));
  const seen = new Set(), writes = [];
  for (const p of players) {
    if (typeof p?.id !== "string" || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(p.id) || seen.has(p.id) ||
        typeof p.name !== "string" || !p.name.trim() || p.name.length > 100 ||
        typeof p.type !== "string" || !Object.hasOwn(leagues.types, p.type) || p.type === "human" || !Number.isFinite(p.rating) ||
        (p.seconds != null && (!Number.isFinite(p.seconds) || p.seconds < 0 || (league === "minute" && p.seconds > 60))))
      return null;
    // An older runner must not reintroduce a separate rating for a single effort.
    if (leagues.profileId(p.id, league) !== p.id) return null;
    // Optional Bayesian estimate, as for accounts. Replace the whole estimate
    // when re-rating a bot, so a new Elo can't retain an old interval.
    if (p.deviation != null || p.interval != null) {
      if (!Number.isSafeInteger(p.deviation) || p.deviation < 0 || !Array.isArray(p.interval) ||
          p.interval.length !== 2 || !p.interval.every(Number.isSafeInteger) ||
          p.interval[0] > p.rating || p.interval[1] < p.rating) return null;
    }
    const old = known.get(p.id);
    if (old && (old.type !== p.type || (old.bot && !leagues.isEval(p.type)))) return null;
    if (old && leagues.locked(old) && old.rating !== p.rating) return null;
    // Dropping an eval's uncertainty would hide its provisional marker.
    if (old?.deviation != null && leagues.isEval(p.type) && p.deviation == null) return null;
    known.set(p.id, p);
    seen.add(p.id);
    writes.push(db.prepare(`INSERT INTO league_players (league, bot, name, type, rating, seconds, deviation, rating_low, rating_high)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (league, bot) DO UPDATE SET name=excluded.name, seconds=excluded.seconds,
        deviation=excluded.deviation, rating_low=excluded.rating_low, rating_high=excluded.rating_high,
        rating=excluded.rating
        WHERE league_players.type=excluded.type AND
          (league_players.type <> 'reference' OR league_players.rating=excluded.rating)`)
      .bind(league, p.id, profileName(league, p), p.type, p.rating, p.seconds ?? null,
        p.deviation ?? null, p.interval?.[0] ?? null, p.interval?.[1] ?? null));
  }
  const eligible = id => known.has(id) && !(league === "minute" && known.get(id).kind === "guest");
  return games.every(g => g.p1 !== g.p2 && eligible(g.p1) && eligible(g.p2)) ? writes : null;
}
