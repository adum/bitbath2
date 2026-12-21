import { Match, maps, opponents } from "./game-runtime.mjs";
import ranked from "../web/ranked-maps.js";
import { personalRatings, resultBatch } from "./ratings.mjs";
import { participants, humanGame, challengeApi } from "./challenges.mjs";

const utf8 = new TextEncoder();
const uuid = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const bearer = new RegExp("^Bearer bb1_("+uuid+")\\.([0-9a-f]{64})$");
const gamePath = new RegExp("^/games/("+uuid+")(/turns|/resign|/draw)?$");
const json = (data, status = 200) => Response.json(data, { status, headers: { "Cache-Control": "no-store" } });
const error = (message, status) => json({ error: message }, status);
const columns = "id, opponent, map_name AS map, league, human_seat AS seat, round, outcome, started_at AS startedAt, updated_at AS updatedAt, api_revision AS revision, opponent_elo AS opponentElo";
// A game against a hosted bot is played as a match (site/challenges.mjs), not with these.
const owned = " FROM games WHERE account_id = ? AND second_account_id IS NULL AND hosted_bot IS NULL";

async function signingKey(secret) {
  if (!secret) throw new Error("Missing API signing secret");
  return crypto.subtle.importKey("raw", utf8.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
}
const keyMessage = id => utf8.encode("bitbath:player-api:v1:" + id);
export async function revealApiKey(env, id) {
  const sig = await crypto.subtle.sign("HMAC", await signingKey(env.BITBATH_KEY_SECRET), keyMessage(id));
  return "bb1_" + id + "." + Array.from(new Uint8Array(sig), b => b.toString(16).padStart(2, "0")).join("");
}
async function authenticate(env, request) {
  const parts = bearer.exec(request.headers.get("Authorization") || "");
  if (!parts) return null;
  const sig = Uint8Array.from(parts[2].match(/../g), s => parseInt(s, 16));
  if (!await crypto.subtle.verify("HMAC", await signingKey(env.BITBATH_KEY_SECRET), sig, keyMessage(parts[1]))) return null;
  return env.DB.prepare("SELECT id, name, email FROM accounts WHERE id = ?").bind(parts[1]).first();
}
function summary(row) {
  const { id, opponent, map, seat, round, outcome, startedAt, updatedAt, revision } = row;
  return { id, source: row.multiplayer ? "human" : row.hosted ? "hosted" : revision == null ? "browser" : "api", opponent, map, seat, round, outcome,
    league: row.league, status: outcome ? "finished" : "in_progress", rated: row.opponentElo != null, opponentElo: row.multiplayer ? null : row.opponentElo,
    startedAt, updatedAt, revision, replayUrl: (row.multiplayer || row.hosted) && !outcome ? null : "/api/games/" + id + "/replay",
    ...(row.multiplayer || row.hosted ? {yourTurn:row.active_seat === seat} : {}) };
}
function details(row) {
  const game = summary(row);
  const header = JSON.parse(row.header);
  game.setup = header.setup;
  game.seed = header.seed ?? null;
  game.result = row.result ? JSON.parse(row.result) : null;
  game.ratingChange = row.elo_after == null ? null : { before: row.elo_before, after: row.elo_after };
  game.view = row.api_state ? JSON.parse(row.api_state).view : null;
  if (row.revision == null) game.lastTurn = row.last_turn ? JSON.parse(row.last_turn) : null;
  return game;
}

const full = "SELECT " + columns + ", header, result, api_state, " +
  "(SELECT elo_before FROM rating_changes WHERE game_id = games.id) AS elo_before, " +
  "(SELECT elo_after FROM rating_changes WHERE game_id = games.id) AS elo_after, CASE WHEN api_revision IS NULL THEN " +
  "(SELECT data FROM turns WHERE game_id = games.id ORDER BY seq DESC LIMIT 1) END AS last_turn" + owned;
async function list(db, accountId, params) {
  const limit = Number(params.get("limit") ?? 25);
  const offset = Number(params.get("offset") ?? 0);
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > 100 || !Number.isSafeInteger(offset) || offset < 0)
    return error("Use limit 1–100 and a nonnegative offset.", 400);
  const { results } = await db.prepare("SELECT " + columns + ",multiplayer,hosted,active_seat FROM " + participants + " WHERE account_id=? ORDER BY updated_at DESC, id LIMIT ? OFFSET ?")
    .bind(accountId, limit + 1, offset).all();
  return json({ games: results.slice(0, limit).map(summary), nextOffset: results.length > limit ? offset + limit : null });
}
export async function bodyOf(request) {
  if (!request.body) return {};
  if (Number(request.headers.get("Content-Length")) > 32768) return null;
  // Also cap chunked requests before accumulating their contents.
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > 32768) { await reader.cancel(); return null; }
    chunks.push(value);
  }
  try {
    const body = JSON.parse(await new Blob(chunks).text());
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch { return null; }
}
export async function accountSettings(db, userId, request) {
  if (request.method === "GET") {
    const settings = await db.prepare("SELECT description FROM accounts WHERE id = ?").bind(userId).first();
    return json({ settings });
  }
  if (request.method !== "PATCH") {
    return Response.json({ error: "Use GET or PATCH." }, {
      status: 405, headers: { Allow: "GET, PATCH", "Cache-Control": "no-store" },
    });
  }
  const body = await bodyOf(request);
  if (typeof body?.description !== "string" || Object.keys(body).length !== 1)
    return error("Send a JSON object with a description string.", 400);
  const description = body.description.replace(/\r\n?/g, "\n").trim();
  if (description.includes("\0")) return error("Descriptions cannot contain null characters.", 400);
  if (Array.from(description).length > 280) return error("Use 280 characters or fewer.", 400);
  const settings = await db.prepare("UPDATE accounts SET description = ? WHERE id = ? RETURNING description")
    .bind(description, userId).first();
  return json({ settings });
}
async function create(env, user, body) {
  if (body.league !== undefined && body.league !== "fast") return error("Greedy and Random play in Fast.", 400);
  const { map = "islets", opponent = "greedy", seed = crypto.getRandomValues(new Uint32Array(1))[0] } = body;
  if (typeof map !== "string" || !Object.hasOwn(maps, map) || typeof opponent !== "string" || !Object.hasOwn(opponents, opponent) ||
      !Number.isInteger(seed) || seed < 0 || seed > 0xffffffff) return error("Choose islets or micro, greedy or random, and an optional unsigned 32-bit seed.", 400);
  const official = Object.hasOwn(ranked.names, map);
  const { rated = official } = body;
  if (typeof rated !== "boolean" || (rated && !official))
    return error("rated must be true or false. Only Islets and Micro support rated games.", 400);
  const match = new Match(env.runtime);
  const header = match.start(map, opponent, seed, user.name);
  header.rated = rated;
  header.opponentElo = rated ? ranked.opponentElo(map, opponent) : null;
  const id = crypto.randomUUID(), now = Date.now();
  const [created] = await env.DB.batch([
    env.DB.prepare(`INSERT INTO games (id, account_id, player_name, opponent, map_name, human_seat, started_at, updated_at,
      round, header, api_revision, api_state, opponent_elo) VALUES (?, ?, ?, ?, ?, 1, ?, ?, 1, ?, 0, ?, ?) RETURNING ${columns}, header, result, api_state`)
      .bind(id, user.id, user.name, opponents[opponent], maps[map], now, now, JSON.stringify(header), match.snapshot(), header.opponentElo),
    env.DB.prepare("INSERT INTO turns (game_id, seq, revision, data) VALUES (?, 1, 1, ?)").bind(id, JSON.stringify(match.state.turn)),
  ]);
  return json({ game: details(created.results[0]) }, 201);
}
async function advance(env, user, row, body, browserAction = "") {
  if (row.revision == null) return error("This match is played in the browser. Create an API game to submit orders.", 409);
  if (row.outcome) return error("This game has finished.", 409);
  const { revision, orders, endTurn = true } = body;
  const undo = browserAction === "undo";
  if (!undo && (typeof endTurn !== "boolean" || !Array.isArray(orders) ||
      orders.length > 64 || orders.some(s => typeof s !== "string" || !s.trim() || s.length > 256 || /[\r\n\x00]/.test(s)) ||
      (!endTurn && !orders.length))) return error("Supply revision, up to 64 single-line orders, and optionally endTurn.", 400);
  if (!Number.isSafeInteger(revision) || revision < 0) return error("Supply a valid revision.", 400);
  if (revision !== row.revision) return error("Revision changed. Fetch the game before sending more orders.", 409);
  const state = JSON.parse(row.api_state);
  if (!undo && state.turn.orders.length + orders.length > 256) return error("A turn allows 256 orders. End the turn with an empty orders list.", 400);
  const match = new Match(env.runtime);
  match.restore(JSON.parse(row.header), state);
  if (undo && !match.undo(body.count)) return error("That action cannot be undone.", 409);
  const replies = undo ? [] : match.play(orders, endTurn, browserAction === "turns" && body.manual === true);
  const next = match.snapshot(), result = match.result, writeId = crypto.randomUUID();
  const outcome = result ? ["draw", "win", "loss"][result.winner] : null;
  // The write ID makes every replay write depend on this specific CAS winning,
  // even when two requests start from the same revision. D1 batches are atomic.
  const writes = [env.DB.prepare(`UPDATE games SET api_revision = api_revision+1, api_write_id = ?, api_state = ?,
    updated_at = ?, round = ?, result = ?, outcome = ? WHERE id = ? AND account_id = ? AND api_revision = ? AND outcome IS NULL
    RETURNING ${columns}, header, result, api_state`).bind(writeId, next, Date.now(), match.state.turn.round,
      result ? JSON.stringify(result) : null, outcome, row.id, user.id, revision)];
  for (const [seq, turn] of match.turns) writes.push(env.DB.prepare(`INSERT INTO turns (game_id, seq, revision, data)
    SELECT id, ?, ?, ? FROM games WHERE id = ? AND api_write_id = ?
    ON CONFLICT(game_id, seq) DO UPDATE SET revision = excluded.revision, data = excluded.data`)
    .bind(seq, revision + 2, JSON.stringify(turn), row.id, writeId));
  const reads = result && row.opponentElo != null
    ? [env.DB.prepare("SELECT elo_before, elo_after FROM rating_changes WHERE game_id = ?").bind(row.id)] : [];
  const saved = await resultBatch(env.DB, writes, row.id, result?.winner, reads);
  const updated = saved[0].results[0];
  if (!updated) return error("Revision changed. Fetch the game again.", 409);
  if (result && row.opponentElo != null) Object.assign(updated, saved.at(-1).results[0]);
  return json({ game: details(updated), replies, ...(browserAction ? { turns: [...match.turns].map(([seq, turn]) => ({ seq, turn })) } : {}) });
}
export async function playAccountTurn(env, user, id, request, action) {
  const row = await env.DB.prepare(full + " AND id = ?").bind(user.id, id).first();
  if (!row) return error("Game not found.", 404);
  const body = await bodyOf(request);
  return body ? advance(env, user, row, body, action) : error("Invalid turn.", 400);
}
export async function playerApi(env, request, url) {
  const user = await authenticate(env, request);
  if (!user) return error("A valid player API key is required.", 401);
  const path = url.pathname.slice("/api/v1".length);
  if (path === "/me/settings") return accountSettings(env.DB, user.id, request);
  if (path === "/challenges" || path.startsWith("/challenges/")) return challengeApi(env,user,request,url,bodyOf);
  if (path === "/me" && request.method === "GET") return json({ account: user, ratings: await personalRatings(env.DB, user.id) });
  if (path === "/games" && request.method === "GET") return list(env.DB, user.id, url.searchParams);
  if (path === "/games/current" && request.method === "GET") {
    const source = url.searchParams.get("source");
    if (source && !["api", "browser", "human", "hosted"].includes(source)) return error("source must be api, browser, human or hosted.", 400);
    const filter = source === "api" ? " AND api_revision IS NOT NULL AND NOT multiplayer AND NOT hosted" : source === "browser" ? " AND api_revision IS NULL" :
      source === "human" ? " AND multiplayer" : source === "hosted" ? " AND hosted" : "";
    const latest = await env.DB.prepare("SELECT id,multiplayer,hosted FROM "+participants+" WHERE account_id=? AND outcome IS NULL"+filter+" ORDER BY updated_at DESC,id LIMIT 1").bind(user.id).first();
    if (!latest) return json({game:null});
    if (latest.multiplayer || latest.hosted) return humanGame(env,user,latest.id,url.searchParams);
    const row = await env.DB.prepare(full + " AND id=?").bind(user.id,latest.id).first();
    return json({ game: row ? details(row) : null });
  }
  if (path === "/games" && request.method === "POST") {
    const body = await bodyOf(request);
    return body ? create(env, user, body) : error("Expected a JSON object up to 32 KiB.", 400);
  }
  const route = gamePath.exec(path);
  if (route && (route[2] ? request.method === "POST" : request.method === "GET")) {
    if (route[2] === "/resign" || route[2] === "/draw") return humanGame(env,user,route[1],null,await bodyOf(request),route[2].slice(1));
    const row = await env.DB.prepare(full + " AND id = ?").bind(user.id, route[1]).first();
    if (!row) return humanGame(env,user,route[1],url.searchParams,route[2] ? await bodyOf(request) : undefined);
    if (!route[2]) return json({ game: details(row) });
    const body = await bodyOf(request);
    return body ? advance(env, user, row, body) : error("Expected a JSON object up to 32 KiB.", 400);
  }
  return error("Unknown endpoint or method.", 404);
}
