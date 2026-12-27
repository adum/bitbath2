// Bots the arena's PC hosts for the Play page (README: Hosted bots).
// `python benchmark.py host` runs on the PC that holds the arena. Every minute
// it tells the site which bots it can play, and every few seconds it asks for
// the games against them. People start those games here, and the site
// referees them as it does matches between people (site/challenges.mjs): the
// person's moves come from the Play page, and the bot's from the PC. The PC
// plays each of the bot's turns against its own copy of the engine, so the
// bot gets each order's reply at once, then sends the orders, and the site
// plays them again and keeps what they did.
import standings from "../web/islets-standings.js";
import builds from "../bench/minute-builds.json" with { type: "json" };
import { Match, maps } from "./game-runtime.mjs";
import { saveMatch } from "./challenges.mjs";
import { fastEvalRatings } from "./leagues.mjs";

const json = (body, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
const error = (message, status) => json({ error: message }, status);
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
// Keep the original Fast host and its pending games independent of 1 Minute.
const hosts = { fast: "pc", minute: "pc-minute" };
// A PC that hasn't checked in for this long is off, and its bots aren't offered.
export const ONLINE_MS = 3 * 60 * 1000;
// Games against hosted bots a player may have going at once per league. Each keeps a
// bot's program running on the PC.
const MAX_GAMES = 3;
// A bot's name, as the arena's guests and the season's bots have them.
const NAME = /^[a-z0-9][a-z0-9_-]{0,31}$/i;
// The most orders a hosted bot's turn may have, and the longest one.
const MAX_ORDERS = 2000, MAX_LINE = 1024;
// What a hosted bot that stops playing loses by, as the arena says it.
const FORFEITS = new Set(["crash", "hang", "init", "resignation"]);

const ratedBuild = b => typeof b?.id === "string" && Object.hasOwn(builds, b.id) &&
  b.build === builds[b.id] && b.threads === 2;

export async function host(db, league) {
  const [row, evals, roster] = await Promise.all([
    db.prepare("SELECT bots, seen_at FROM hosts WHERE id = ?").bind(hosts[league]).first(),
    league === "fast" ? fastEvalRatings(db) : null,
    league === "minute" ? db.prepare(`SELECT bot AS id, name, rating, rating_low, rating_high
      FROM league_players WHERE league='minute' AND type='code' ORDER BY bot`).all() : null,
  ]);
  let bots = row ? JSON.parse(row.bots) : [];
  const fresh = !!row && Date.now() - row.seen_at < ONLINE_MS;
  const offlineBots = [];
  if (roster) {
    // A heartbeat advertises availability, never a name or rating. Recheck
    // revisions on read too, in case the pinned build changed after the beat.
    const ready = new Set(bots.filter(ratedBuild).map(b => b.id));
    bots = [];
    for (const p of roster.results) {
      if (!Object.hasOwn(builds, p.id)) continue;
      const bot = { id: p.id, league, kind: "code", language: "rust", label: p.name,
        elo: Math.round(p.rating), interval: [p.rating_low, p.rating_high] };
      if (fresh && ready.has(p.id)) bots.push({ ...bot, build: builds[p.id], threads: 2 });
      else offlineBots.push(bot);
    }
  } else {
    bots = bots.map(bot => ({ ...bot, league, elo: evals?.get(bot.id) ?? eloOf(bot) }));
  }
  return { online: fresh && bots.length > 0, seenAt: row?.seen_at ?? null, bots, offlineBots, evals };
}

/**
 * A hosted bot's Elo for rated games: the season's, as the leaderboard shows
 * it, or else the one the PC sent from the guests' table. Null if it has none.
 */
function eloOf(bot) {
  const row = standings.rows.find(r => r.bot === bot.id);
  if (row) return Math.round(row.rating);
  return typeof bot.elo === "number" && Number.isFinite(bot.elo) ? Math.round(bot.elo) : null;
}

/** Only offer a league while its own host is online. */
export async function hostedBots(env, league = null) {
  if (league !== null && !Object.hasOwn(hosts, league)) return error("Invalid league.", 400);
  const rows = await Promise.all((league ? [league] : Object.keys(hosts)).map(key => host(env.DB, key)));
  const bots = rows.flatMap(row => row.online ? row.bots : []);
  const offlineBots = rows.flatMap(row => row.offlineBots);
  // The browser can run some entries locally even while the PC is offline.
  const evals = rows.find(row => row.evals?.size)?.evals;
  return json({ online: bots.length > 0, seenAt: Math.max(...rows.map(row => row.seenAt ?? 0)) || null, bots,
    ...(offlineBots.length && { offlineBots }), ...(evals && { fastEvalRatings: Object.fromEntries(evals) }) });
}

/**
 * Starts a game against a hosted bot, on Islets. `seat` is the person's: 1,
 * 2, or 0 for either. `seed` picks the map, or else a random one does.
 */
export async function startHosted(env, user, data) {
  const { bot: name, league = "fast", seat = 0, rated = false, seed = crypto.getRandomValues(new Uint32Array(1))[0] } = data ?? {};
  if (typeof league !== "string" || !Object.hasOwn(hosts, league)) return error("Invalid league.", 400);
  if (typeof name !== "string" || ![0, 1, 2].includes(seat) || typeof rated !== "boolean" ||
      !Number.isInteger(seed) || seed < 0 || seed > 0xffffffff)
    return error("Send the bot's name, your seat (1, 2, or 0 for either), whether the game is rated, and if you like, the map's seed.", 400);
  const db = env.DB;
  const { online, bots, offlineBots } = await host(db, league);
  const offline = offlineBots.find(b => b.id === name);
  if (offline) return error(`${offline.label} is offline. Choose another opponent or try again later.`, 503);
  const bot = bots.find(b => b.id === name);
  if (!bot) return error("No bot of that name is hosted.", 404);
  if (!online) return error(`The PC that runs ${bot.label} is off, so it can't play just now.`, 503);
  const elo = bot.elo;
  if (rated && elo == null) return error(`${bot.label} has no rating yet, so games against it are unrated.`, 400);
  const going = await db.prepare(`SELECT COUNT(*) AS n FROM games WHERE account_id = ? AND league = ?
    AND hosted_bot IS NOT NULL AND outcome IS NULL`).bind(user.id, league).first();
  if (going.n >= MAX_GAMES)
    return error(`You have ${going.n} games against hosted bots going. Finish or resign one to start another.`, 429);
  const human = seat || 1 + (crypto.getRandomValues(new Uint8Array(1))[0] & 1);
  const match = new Match(env.runtime);
  const header = match.start("islets", null, seed, ...(human === 1 ? [user.name, bot.label] : [bot.label, user.name]));
  header.players[2 - human] = { name: bot.label, command: "hosted on the arena's PC: " + bot.id };
  header.league = league;
  if (league === "minute") Object.assign(header.players[2 - human], { turn_ms: 60000, build: bot.build });
  header.rated = rated;
  header.opponentElo = rated ? elo : null;
  header.map = maps.islets;
  const id = crypto.randomUUID(), now = Date.now();
  await db.batch([
    db.prepare(`INSERT INTO games (id, account_id, player_name, opponent, map_name, human_seat, started_at, updated_at,
      round, header, api_revision, api_state, active_seat, opponent_elo, hosted_bot, league)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0, ?, 1, ?, ?, ?)`)
      .bind(id, user.id, user.name, bot.label, maps.islets, human, now, now, JSON.stringify(header), match.snapshot(),
        rated ? elo : null, bot.id, league),
    db.prepare("INSERT INTO turns (game_id, seq, revision, data) VALUES (?, 1, 1, ?)").bind(id, JSON.stringify(match.state.turn)),
  ]);
  return json({ id, seat: human }, 201);
}

// The PC's side. It authenticates with the runner token (site/uploads.mjs).

/** What the PC sends about a bot, kept to what the pages show. */
function hostedBot(b) {
  if (!b || typeof b.id !== "string" || !NAME.test(b.id)) return null;
  const text = (value, limit) => typeof value === "string" ? value.slice(0, limit) : "";
  const number = value => typeof value === "number" && Number.isFinite(value) ? value : null;
  const interval = Array.isArray(b.interval) && b.interval.length === 2 && b.interval.every(v => number(v) != null) ? b.interval : null;
  return { id: b.id, label: text(b.label, 64) || b.id, kind: text(b.kind, 16), about: text(b.about, 400),
    language: text(b.language, 16), elo: number(b.elo), interval, games: Number.isSafeInteger(b.games) ? b.games : null };
}

const summary = row => ({
  id: row.id, bot: row.hosted_bot, league: row.league, seat: 3 - row.human_seat, player: row.player_name, rated: row.opponent_elo != null,
  revision: row.api_revision, round: row.round, botTurn: !row.outcome && row.active_seat === 3 - row.human_seat,
  outcome: row.outcome, result: row.result ? JSON.parse(row.result) : null, updatedAt: row.updated_at,
});

/** The bot's turn: the orders it gave, which end it. */
async function botTurn(env, row, data) {
  const { revision, orders } = data;
  if (row.outcome) return error("This game has finished.", 409);
  if (revision !== row.api_revision) return error("The game has changed since the bot's turn began.", 409);
  if (row.active_seat !== 3 - row.human_seat) return error("It's the player's turn, not the bot's.", 409);
  if (row.league === "minute" && (data.timeMs !== 60000 || data.bankMs !== 0 ||
      !Number.isSafeInteger(data.usedMs) || data.usedMs < 0 || data.usedMs > 60000))
    return error("A 1 Minute turn has 60000 ms and no bank.", 400);
  if (!Array.isArray(orders) || orders.length > MAX_ORDERS ||
      orders.some(s => typeof s !== "string" || !s.trim() || s.length > MAX_LINE || /[\r\n\x00]/.test(s)))
    return error(`Send up to ${MAX_ORDERS} orders, each one line of up to ${MAX_LINE} characters.`, 400);
  const header = JSON.parse(row.header);
  const match = new Match(env.runtime);
  match.restore(header, JSON.parse(row.api_state));
  // The bot's clock, as the PC kept it, for the replay.
  const turn = match.state.turn;
  for (const [key, field] of [["timeMs", "time_ms"], ["usedMs", "used_ms"], ["bankMs", "bank_ms"]])
    if (Number.isSafeInteger(data[key]) && data[key] >= 0) turn[field] = data[key];
  match.turns.set(match.state.seq, turn);
  const replies = match.play(orders, true);
  if (!await saveMatch(env.DB, row, header, match)) return error("The game has changed since the bot's turn began.", 409);
  return json({ game: summary(row), rejected: replies.filter(r => r.reply.at(-1)?.startsWith("ERR")).length });
}

/** The bot gives up the game: it can't start, it crashed, or it stopped answering. */
async function botForfeit(env, row, data) {
  if (row.outcome) return error("This game has finished.", 409);
  const header = JSON.parse(row.header);
  const match = new Match(env.runtime);
  match.restore(header, JSON.parse(row.api_state));
  const tip = match.engine.seek(0);
  const stderr = ["", ""];
  stderr[2 - row.human_seat] = typeof data.message === "string" ? data.message.slice(-4000) : "";
  match.result = { type: "result", winner: row.human_seat, reason: FORFEITS.has(data.reason) ? data.reason : "resignation",
    round: row.round, stderr, cities: [1, 2].map(p => tip.cities.filter(c => c[0] === p).length),
    units: [1, 2].map(p => tip.units.filter(u => u[1] === p).length) };
  if (!await saveMatch(env.DB, row, header, match)) return error("The game has changed.", 409);
  return json({ game: summary(row) });
}

/** /api/runner/host…, for the PC. `parts` is the path after it, and `body` reads the request's JSON. */
export async function hostRunner(env, request, parts, body) {
  const db = env.DB, method = request.method;
  // The separate path also keeps a new runner from registering as a Fast
  // host on an older deployment that doesn't understand 1 Minute.
  const league = parts[0] === "minute" ? "minute" : "fast";
  const [what, id, action] = league === "minute" ? parts.slice(1) : parts;
  if (!what && method === "POST") {
    const data = await body(256 * 1024);
    if (!Array.isArray(data?.bots) || data.bots.length > 200) return error("Send the bots the PC can play, as a list.", 400);
    let bots;
    if (league === "minute") {
      if (!data.bots.every(ratedBuild) || new Set(data.bots.map(b => b.id)).size !== data.bots.length)
        return error("Host each rated 1 Minute Code build once, with two threads.", 400);
      bots = data.bots.map(b => ({ id: b.id, build: b.build, threads: b.threads, kind: "code", language: "rust" }));
    } else bots = data.bots.map(hostedBot);
    if (bots.some(b => !b)) return error("Each bot needs a name: letters, digits, '-' and '_'.", 400);
    await db.batch([db.prepare(`INSERT INTO hosts (id, bots, seen_at) VALUES (?, ?, ?)
      ON CONFLICT(id) DO UPDATE SET bots = excluded.bots, seen_at = excluded.seen_at`)
      .bind(hosts[league], JSON.stringify(bots), Date.now())]);
    return json({ hosted: bots.length });
  }
  if (what !== "games") return error("Unknown endpoint.", 404);
  if (!id && method === "GET") {
    // The games in progress, which the PC asks for every few seconds.
    const { results } = await db.prepare(`SELECT id, hosted_bot, human_seat, active_seat, api_revision, round, player_name,
      league, opponent_elo, outcome, result, updated_at FROM games WHERE hosted_bot IS NOT NULL AND outcome IS NULL
      AND league = ?`).bind(league).all();
    return json({ games: results.map(summary).sort((a, b) => a.updatedAt - b.updatedAt) });
  }
  if (!uuid.test(id ?? "")) return error("Unknown game.", 404);
  const row = await db.prepare("SELECT * FROM games WHERE id = ? AND league = ? AND hosted_bot IS NOT NULL").bind(id, league).first();
  if (!row) return error("No such game.", 404);
  if (!action && method === "GET") {
    if (row.outcome) return json({ game: summary(row) });
    // What the PC's engine starts the bot's turn from: the map, and the game as it stands.
    return json({ game: summary(row), setup: JSON.parse(row.header).setup, checkpoint: JSON.parse(row.api_state).checkpoint });
  }
  if (method !== "POST" || (action !== "turns" && action !== "resign")) return error("Unknown endpoint.", 404);
  const data = await body(256 * 1024);
  if (!data) return error("Send a JSON object.", 400);
  return action === "turns" ? botTurn(env, row, data) : botForfeit(env, row, data);
}
