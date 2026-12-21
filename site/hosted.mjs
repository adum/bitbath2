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
import { Match, maps } from "./game-runtime.mjs";
import { saveMatch } from "./challenges.mjs";

const json = (body, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
const error = (message, status) => json({ error: message }, status);
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
// The one PC that hosts bots: its row in the hosts table.
const HOST = "pc";
// A PC that hasn't checked in for this long is off, and its bots aren't offered.
export const ONLINE_MS = 3 * 60 * 1000;
// Games against hosted bots a player may have going at once. Each keeps a
// bot's program running on the PC.
const MAX_GAMES = 3;
// A bot's name, as the arena's guests and the season's bots have them.
const NAME = /^[a-z0-9][a-z0-9_-]{0,31}$/i;
// The most orders a hosted bot's turn may have, and the longest one.
const MAX_ORDERS = 2000, MAX_LINE = 1024;
// What a hosted bot that stops playing loses by, as the arena says it.
const FORFEITS = new Set(["crash", "hang", "init", "resignation"]);

async function host(db) {
  const row = await db.prepare("SELECT bots, seen_at FROM hosts WHERE id = ?").bind(HOST).first();
  const bots = row ? JSON.parse(row.bots) : [];
  return { online: !!row && bots.length > 0 && Date.now() - row.seen_at < ONLINE_MS, seenAt: row?.seen_at ?? null, bots };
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

/** The bots the PC hosts, as it last said, and whether it's on. */
export async function hostedBots(env) {
  const { online, seenAt, bots } = await host(env.DB);
  return json({ online, seenAt, bots: bots.map(bot => ({ ...bot, elo: eloOf(bot) })) });
}

/**
 * Starts a game against a hosted bot, on Islets. `seat` is the person's: 1,
 * 2, or 0 for either. `seed` picks the map, or else a random one does.
 */
export async function startHosted(env, user, data) {
  if (data?.league !== undefined && data.league !== "fast") return error("Hosted bots currently play Fast games.", 400);
  const { bot: name, seat = 0, rated = false, seed = crypto.getRandomValues(new Uint32Array(1))[0] } = data ?? {};
  if (typeof name !== "string" || ![0, 1, 2].includes(seat) || typeof rated !== "boolean" ||
      !Number.isInteger(seed) || seed < 0 || seed > 0xffffffff)
    return error("Send the bot's name, your seat (1, 2, or 0 for either), whether the game is rated, and if you like, the map's seed.", 400);
  const db = env.DB;
  const { online, bots } = await host(db);
  const bot = bots.find(b => b.id === name);
  if (!bot) return error("No bot of that name is hosted.", 404);
  if (!online) return error(`The PC that runs ${bot.label} is off, so it can't play just now.`, 503);
  const elo = eloOf(bot);
  if (rated && elo == null) return error(`${bot.label} has no rating yet, so games against it are unrated.`, 400);
  const going = await db.prepare(`SELECT COUNT(*) AS n FROM games WHERE account_id = ? AND hosted_bot IS NOT NULL
    AND outcome IS NULL`).bind(user.id).first();
  if (going.n >= MAX_GAMES)
    return error(`You have ${going.n} games against hosted bots going. Finish or resign one to start another.`, 429);
  const human = seat || 1 + (crypto.getRandomValues(new Uint8Array(1))[0] & 1);
  const match = new Match(env.runtime);
  const header = match.start("islets", null, seed, ...(human === 1 ? [user.name, bot.label] : [bot.label, user.name]));
  header.players[2 - human] = { name: bot.label, command: "hosted on the arena's PC: " + bot.id };
  header.rated = rated;
  header.opponentElo = rated ? elo : null;
  header.map = maps.islets;
  const id = crypto.randomUUID(), now = Date.now();
  await db.batch([
    db.prepare(`INSERT INTO games (id, account_id, player_name, opponent, map_name, human_seat, started_at, updated_at,
      round, header, api_revision, api_state, active_seat, opponent_elo, hosted_bot)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0, ?, 1, ?, ?)`)
      .bind(id, user.id, user.name, bot.label, maps.islets, human, now, now, JSON.stringify(header), match.snapshot(),
        rated ? elo : null, bot.id),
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
  id: row.id, bot: row.hosted_bot, seat: 3 - row.human_seat, player: row.player_name, rated: row.opponent_elo != null,
  revision: row.api_revision, round: row.round, botTurn: !row.outcome && row.active_seat === 3 - row.human_seat,
  outcome: row.outcome, result: row.result ? JSON.parse(row.result) : null, updatedAt: row.updated_at,
});

/** The bot's turn: the orders it gave, which end it. */
async function botTurn(env, row, data) {
  const { revision, orders } = data;
  if (row.outcome) return error("This game has finished.", 409);
  if (revision !== row.api_revision) return error("The game has changed since the bot's turn began.", 409);
  if (row.active_seat !== 3 - row.human_seat) return error("It's the player's turn, not the bot's.", 409);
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
  const [what, id, action] = parts;
  if (!what && method === "POST") {
    const data = await body(256 * 1024);
    if (!Array.isArray(data?.bots) || data.bots.length > 200) return error("Send the bots the PC can play, as a list.", 400);
    const bots = data.bots.map(hostedBot);
    if (bots.some(b => !b)) return error("Each bot needs a name: letters, digits, '-' and '_'.", 400);
    await db.batch([db.prepare(`INSERT INTO hosts (id, bots, seen_at) VALUES (?, ?, ?)
      ON CONFLICT(id) DO UPDATE SET bots = excluded.bots, seen_at = excluded.seen_at`)
      .bind(HOST, JSON.stringify(bots), Date.now())]);
    return json({ hosted: bots.length });
  }
  if (what !== "games") return error("Unknown endpoint.", 404);
  if (!id && method === "GET") {
    // The games in progress, which the PC asks for every few seconds.
    const { results } = await db.prepare(`SELECT id, hosted_bot, human_seat, active_seat, api_revision, round, player_name,
      opponent_elo, outcome, result, updated_at FROM games WHERE hosted_bot IS NOT NULL AND outcome IS NULL`).all();
    return json({ games: results.map(summary).sort((a, b) => a.updatedAt - b.updatedAt) });
  }
  if (!uuid.test(id ?? "")) return error("Unknown game.", 404);
  const row = await db.prepare("SELECT * FROM games WHERE id = ? AND hosted_bot IS NOT NULL").bind(id).first();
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
