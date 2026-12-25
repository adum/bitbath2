import { adminAccountId, digest, hex, matches, overLimit, random, tokenHash, utf8 } from "./auth.mjs";
import { host } from "./hosted.mjs";
import { setAutoplay } from "./leagues.mjs";
import { bodyOf } from "./player-api.mjs";

const json = (data, status = 200, headers = {}) => Response.json(data, {
  status, headers: { "Cache-Control": "no-store", ...headers },
});
const error = (message, status) => json({ error: message }, status);
const lifetime = 3600;
const cookie = (value, seconds) => ({
  "Set-Cookie": `bb_admin=${value}; Max-Age=${seconds}; Path=/api/admin/; HttpOnly; Secure; SameSite=Strict`,
});

// The shared secret is only needed at sign-in. The replay viewer can fetch
// a snapshot with a short-lived cookie that grants no player or runner access.
async function signature(secret, value) {
  const key = await crypto.subtle.importKey("raw", utf8.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", key, utf8.encode("bitbath-admin-v1:" + value)));
}

async function sessionExpiry(request, secret) {
  const match = /(?:^|;\s*)bb_admin=(\d{13})\.([a-f0-9]{32})\.([a-f0-9]{64})(?:;|$)/.exec(request.headers.get("Cookie") || "");
  if (!match || Number(match[1]) <= Date.now()) return null;
  const expected = await signature(secret, match[1] + "." + match[2]);
  return matches(expected, match[3]) ? Number(match[1]) : null;
}

// Verify the player's session on every read. Logging out revokes access
// immediately, without leaving a separate admin cookie behind.
async function accountExpiry(db, request) {
  const hash = await tokenHash(request);
  if (!hash) return null;
  const now = Date.now();
  const session = await db.prepare(`SELECT expires FROM sessions
    WHERE token_hash = ? AND account_id = ? AND expires > ?`).bind(hash, adminAccountId, now).first();
  return session ? Math.min(session.expires, now + lifetime * 1000) : null;
}

// Match the runner's botTurn test even when the PC is offline. A turn stays
// here until the site accepts its orders or the game ends.
const waiting = `hosted_bot IS NOT NULL AND outcome IS NULL AND second_account_id IS NULL
  AND active_seat = 3 - human_seat`;

async function botQueue(db, expires) {
  const [pending, minute, fast] = await Promise.all([
    db.prepare(`SELECT id, player_name AS player, opponent, hosted_bot AS bot, league, map_name AS map,
        round, opponent_elo IS NOT NULL AS rated, updated_at AS updatedAt
      FROM games WHERE ${waiting} ORDER BY updated_at, id`).all(),
    host(db, "minute"), host(db, "fast"),
  ]);
  const hosts = { minute, fast };
  const games = pending.results.map(game => {
    const pc = hosts[game.league];
    const status = !pc?.online ? "offline" : pc.bots.some(b => b.id === game.bot) ? "online" : "unavailable";
    return { ...game, status };
  });
  const now = Date.now();
  return json({ games, now, sessionMs: Math.max(0, expires - now),
    hosts: Object.entries(hosts).map(([league, { online, seenAt }]) => ({ league, online, seenAt })) });
}

async function listGames(db, params, expires) {
  const player = params.get("player") || "";
  const rating = params.get("rating") || "all";
  const offset = Number(params.get("offset") || 0);
  const order = params.get("order") || "newest";
  const limit = 25;
  if (!Number.isSafeInteger(offset) || offset < 0 || !["all", "rated", "unrated"].includes(rating) ||
      !["newest", "oldest"].includes(order)) return error("Invalid game filter.", 400);

  // Filter either seat but keep a single row per game. The player menu counts
  // all unfinished games, including ones with only the initial setup saved.
  let where = "g.outcome IS NULL";
  const args = [];
  if (player) {
    where += " AND (g.account_id = ? OR g.second_account_id = ?)";
    args.push(player, player);
  }
  if (rating !== "all") where += rating === "rated" ? " AND g.opponent_elo IS NOT NULL" : " AND g.opponent_elo IS NULL";
  const [people, count, page] = await db.batch([
    db.prepare(`WITH seats AS (
      SELECT account_id AS id FROM games WHERE outcome IS NULL
      UNION ALL SELECT second_account_id FROM games WHERE outcome IS NULL AND second_account_id IS NOT NULL
    ) SELECT a.id, a.name, COUNT(*) AS games FROM seats JOIN accounts a ON a.id = seats.id
      GROUP BY a.id ORDER BY a.name COLLATE NOCASE, a.id`),
    db.prepare(`SELECT COUNT(*) AS total, (SELECT COUNT(*) FROM games WHERE ${waiting}) AS waiting
      FROM games g WHERE ${where}`).bind(...args),
    db.prepare(`SELECT g.id, g.player_name AS player, g.opponent, g.map_name AS map,
        g.human_seat AS seat, g.active_seat AS activeSeat, g.round, g.updated_at AS updatedAt,
        g.started_at AS startedAt, g.opponent_elo IS NOT NULL AS rated,
        CASE WHEN g.second_account_id IS NOT NULL THEN 'Human' WHEN g.hosted_bot IS NOT NULL THEN 'Hosted'
          WHEN g.api_revision IS NOT NULL THEN 'API' ELSE 'Browser' END AS source
      FROM games g WHERE ${where} ORDER BY g.updated_at ${order === "oldest" ? "ASC" : "DESC"}, g.id
      LIMIT ? OFFSET ?`).bind(...args, limit, offset),
  ]);
  return json({ players: people.results, games: page.results, total: count.results[0].total, waiting: count.results[0].waiting,
    offset, limit, sessionMs: Math.max(0, expires - Date.now()) });
}

export async function adminApi(env, request, url, replay) {
  const path = url.pathname.slice("/api/admin/".length);
  const origin = request.headers.get("Origin");
  if (origin && origin !== url.origin) return error("Invalid origin.", 403);
  if (path === "session" && request.method === "DELETE") return json({ signedOut: true }, 200, cookie("", 0));

  // An explicit admin token replaces the runner token, including on rotation.
  const secret = env.BITBATH_ADMIN_TOKEN ?? env.BITBATH_RUNNER_TOKEN;
  if (path === "session" && request.method === "POST") {
    if (!secret) return error("Admin token access is not configured.", 503);
    if (await overLimit(env.DB, request, "admin:", 10)) return error("Too many attempts. Try again in ten minutes.", 429);
    const supplied = request.headers.get("Authorization") || "";
    if (!matches(await digest(supplied), await digest("Bearer " + secret))) return error("Invalid admin token.", 401);
    const expires = Date.now() + lifetime * 1000;
    const value = expires + "." + random(16);
    return json({ expires }, 200, cookie(value + "." + await signature(secret, value), lifetime));
  }
  const account = await accountExpiry(env.DB, request);
  // Token sign-in grants read-only access. Changes require the admin's player account.
  if (path === "autoplay" && request.method === "POST") {
    if (!account) return error("Sign in with the admin account to change matchmaking.", 403);
    return setAutoplay(env.DB, await bodyOf(request));
  }
  const expires = account ?? (secret && await sessionExpiry(request, secret));
  if (!expires && !secret) return error("Sign in with an admin account. Token access is not configured.", 503);
  if (!expires) return error("Sign in to view games.", 401);
  if (request.method !== "GET") return error("Read-only access.", 405);
  if (path === "queue") return botQueue(env.DB, expires);
  if (path === "games") return listGames(env.DB, url.searchParams, expires);
  const match = /^games\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\/replay$/i.exec(path);
  if (match) return replay(env.DB, match[1], true);
  return error("Unknown endpoint.", 404);
}
