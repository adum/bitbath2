// Site-played games only. Tournament standings ship separately with the homepage.
import { playerApi, playAccountTurn, revealApiKey, bodyOf, accountSettings } from "./player-api.mjs";
import { challengeApi, currentGames, humanGame, participants } from "./challenges.mjs";
import ranked from "../web/ranked-maps.js";
import { backfillRatings, personalRatings, rankedStandings, ratedAccounts, resultBatch, withUncertainty } from "./ratings.mjs";
import { uploadsApi } from "./uploads.mjs";
import { arenaApi } from "./arena.mjs";
import { fastEvalRatings } from "./leagues.mjs";
import { hostedBots, startHosted } from "./hosted.mjs";
import { utf8, hex, random, digest, matches, overLimit } from "./auth.mjs";
import { adminApi } from "./admin.mjs";
const finalSeq = 1000000;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const json = (value, status = 200) => Response.json(value, { status, headers: { "Cache-Control": "no-store" } });

const unauthorized = () => json({ error: "Sign in to play." }, 401);

async function hashPassword(password, salt, iterations) {
  const key = await crypto.subtle.importKey("raw", utf8.encode(password), "PBKDF2", false, ["deriveBits"]);
  return hex(await crypto.subtle.deriveBits({ name: "PBKDF2", salt: utf8.encode(salt), iterations, hash: "SHA-512" }, key, 256));
}

async function tokenHash(request) {
  const match = /^Bearer ([a-f0-9]{64})$/.exec(request.headers.get("Authorization") || "");
  return match && digest(match[1]);
}

async function currentUser(db, request) {
  const hash = await tokenHash(request);
  return hash && db.prepare("SELECT a.id, a.name, a.email FROM sessions s JOIN accounts a ON a.id = s.account_id WHERE s.token_hash = ? AND s.expires > ?")
    .bind(hash, Date.now()).first();
}

// A name as it is kept and compared: one space wherever it has spaces, none
// at its ends, and its accented letters each in one piece.
const named = text => text.normalize("NFC").replace(/\s+/g, " ").trim();
const emailPattern = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

async function account(db, action, request) {
  if (action === "me" && request.method === "GET") {
    const user = await currentUser(db, request);
    return user ? json({ user, ratings: await personalRatings(db, user.id) }) : unauthorized();
  }
  if (action === "games" && request.method === "GET") {
    const user = await currentUser(db, request);
    return user ? await currentGames(db, user.id) : unauthorized();
  }
  if (request.method !== "POST") return json({ error: "Method not allowed" }, 405);
  if (action === "logout") {
    const hash = await tokenHash(request);
    if (hash) await db.batch([db.prepare("DELETE FROM sessions WHERE token_hash = ?").bind(hash)]);
    return json({ signedOut: true });
  }
  if (action !== "login" && action !== "register") return json({ error: "Unknown endpoint" }, 404);
  if (Number(request.headers.get("Content-Length")) > 65536) return json({ error: "Request too large." }, 413);
  let body;
  try { body = await request.json(); } catch { return json({ error: "Expected JSON." }, 400); }
  const email = typeof body?.email === "string" ? body.email.trim().toLowerCase() : "";
  const password = body?.password;
  const name = typeof body?.name === "string" ? named(body.name) : "";
  // A login says who it is by the account's name or its email. A page from
  // before it could be a name sends it as the email.
  const who = typeof body?.login === "string" ? body.login.trim() : typeof body?.email === "string" ? body.email.trim() : "";
  if (typeof password !== "string" || !password.length) return json({ error: "Enter a password." }, 400);
  if (action === "register") {
    if (!emailPattern.test(email) || email.length > 254 || !name || name.length > 48)
      return json({ error: "Enter a username, a valid email, and a password." }, 400);
  } else if (!who || who.length > 254) {
    return json({ error: "Enter your username or email, and your password." }, 400);
  }
  if (await overLimit(db, request, "", 40)) return json({ error: "Too many attempts. Try again in ten minutes." }, 429);
  const now = Date.now();
  const token = random(32);
  const tokenDigest = await digest(token);
  const writes = [db.prepare("DELETE FROM sessions WHERE expires <= ?").bind(now)];
  let user;
  if (action === "register") {
    user = { id: crypto.randomUUID(), name, email };
    const salt = random(16);
    const derived = await hashPassword(password, salt, 100000);
    // A name is one account's, whatever its capitals, as an email is. The
    // first statement says which of the two another account already has.
    writes.push(db.prepare(`SELECT EXISTS (SELECT 1 FROM accounts WHERE email = ?) AS email,
      EXISTS (SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE) AS name`).bind(email, name));
    writes.push(db.prepare(`INSERT INTO accounts (id, name, email, password_hash) SELECT ?, ?, ?, ?
      WHERE NOT EXISTS (SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE) ON CONFLICT(email) DO NOTHING`)
      .bind(user.id, name, email, ["pbkdf2-sha512", 100000, salt, derived].join("$"), name));
  } else {
    // The account whose email it is, or else the one account of that name,
    // whatever its capitals. A database from before names were one account's
    // each may hold a name that several have, which can't say which it is.
    const { results: found } = await db.prepare(`SELECT id, name, email, password_hash FROM accounts
      WHERE email = ? OR name = ? COLLATE NOCASE ORDER BY email = ? DESC LIMIT 2`)
      .bind(who.toLowerCase(), named(who), who.toLowerCase()).all();
    const row = found[0]?.email === who.toLowerCase() || found.length === 1 ? found[0] : null;
    if (!row && found.length)
      return json({ error: "More than one account has that username. Log in with your email." }, 409);
    const [, rounds, salt, expected] = row?.password_hash.split("$") || ["", "100000", "0".repeat(32), "0".repeat(64)];
    const derived = await hashPassword(password, salt, Number(rounds));
    if (!matches(derived, expected) || !row) {
      // Give feedback on public usernames without revealing whether an email is registered.
      if (!row && !emailPattern.test(who))
        return json({ error: "That username doesn’t exist. Check the spelling or try your email.", field: "login" }, 401);
      return json({ error: "Username, email or password is incorrect." }, 401);
    }
    user = { id: row.id, name: row.name, email: row.email };
  }
  writes.push(db.prepare("INSERT INTO sessions (token_hash, account_id, expires) SELECT ?, id, ? FROM accounts WHERE id = ? RETURNING account_id")
    .bind(tokenDigest, now + 30 * 86400000, user.id));
  const result = await db.batch(writes);
  if (!result.at(-1).results.length) {
    if (action === "login") return json({ error: "Username, email or password is incorrect." }, 401);
    return json({ error: result[1].results[0].email ? "That email is already registered."
      : "That username is taken. Choose another." }, 409);
  }
  return json({ token, user }, action === "register" ? 201 : 200);
}

function check(ok) {
  if (!ok) throw new TypeError("Invalid game record");
}

async function save(env, id, request, user) {
  const db = env.DB;
  let records;
  try { records = await request.json(); } catch { return json({ error: "Expected JSON" }, 400); }
  const writes = [];
  let latest = 0, round = 0, newGame = null, winner = null;
  const writer = records?.[0]?.writer ?? null;
  try {
    check(Array.isArray(records) && records.length > 0 && records.length <= 24);
    check(writer === null || (typeof writer === "string" && uuid.test(writer)));
    for (const record of records) {
      check((record.writer ?? null) === writer);
      const { seq, revision, at, data } = record;
      check(Number.isSafeInteger(seq) && seq >= 0 && seq <= finalSeq &&
        Number.isSafeInteger(revision) && revision >= 1 && Number.isSafeInteger(at) && at > 0 && data);
      latest = Math.max(latest, Math.min(at, Date.now()));
      if (seq === 0) {
        const { opponent, map, seat, header, rated = false, league = "fast" } = data;
        check(typeof rated === "boolean");
        check(typeof opponent === "string" && opponent.length <= 128 &&
          typeof map === "string" && map.length <= 48 && (seat === 1 || seat === 2) &&
          header?.type === "header" && Array.isArray(header.setup) && Array.isArray(header.players) && header.players.length === 2);
        check(ranked.validLeague(map.toLowerCase(), league));
        const bot = env.runtime?.bots?.list?.find(b => b.name === opponent);
        if (league === "minute" && !ranked.board("islets", league).rows.some(r => r.bot === bot?.id))
          return json({ error: "Choose a 1 Minute opponent." }, 400);
        let opponentElo = null;
        if (rated) {
          const mapId = map.toLowerCase();
          if (ranked.names[mapId] !== map) return json({ error: "Rated games require Islets or Micro." }, 400);
          check(Number.isSafeInteger(header.seed) && header.seed >= 0);
          const setup = env.runtime.engine().setup(env.runtime.configs[mapId] + "\nseed = " + header.seed);
          if (setup.length !== header.setup.length || !setup.every((line, i) => line === header.setup[i]))
            return json({ error: "Rated games require the official map settings." }, 400);
          opponentElo = ranked.opponentElo(mapId, bot?.id, league);
          if (mapId === "islets" && league === "fast" && bot?.kind === "entry")
            opponentElo = (await fastEvalRatings(db)).get(bot.id) ?? opponentElo;
        }
        header.rated = rated;
        if (map === "Islets") header.league = league;
        else delete header.league;
        header.opponentElo = opponentElo;
        newGame = { id, account_id: user.id, second_account_id: null, map_name: map, league, human_seat: seat, opponent_elo: opponentElo };
        header.players[seat - 1] = { ...header.players[seat - 1], name: user.name };
        writes.unshift(db.prepare(`INSERT INTO games
          (id, account_id, player_name, opponent, map_name, league, human_seat, started_at, updated_at, header, opponent_elo)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING`)
          .bind(id, user.id, user.name, opponent, map, league, seat, at, latest, JSON.stringify(header), opponentElo));
      } else {
        check(Number.isSafeInteger(data.round) && data.round >= 0);
        round = Math.max(round, data.round);
        if (seq === finalSeq) {
          check(data.type === "result" && [0, 1, 2].includes(data.winner));
          winner ??= data.winner;
          writes.push(db.prepare(`UPDATE games SET result = ?,
            outcome = CASE WHEN ? = 0 THEN 'draw' WHEN ? = human_seat THEN 'win' ELSE 'loss' END
            WHERE id = ? AND account_id = ? AND api_revision IS NULL AND api_write_id IS ? AND result IS NULL`).bind(JSON.stringify(data), data.winner, data.winner, id, user.id, writer));
        } else {
          check(data.type === "turn" && [1, 2].includes(data.player) && Array.isArray(data.orders));
          writes.push(db.prepare(`INSERT INTO turns (game_id, seq, revision, data)
            SELECT id, ?, ?, ? FROM games WHERE id = ? AND account_id = ? AND api_revision IS NULL AND api_write_id IS ?
            ON CONFLICT(game_id, seq) DO UPDATE SET revision = excluded.revision, data = excluded.data
            WHERE excluded.revision > turns.revision`).bind(seq, revision, JSON.stringify(data), id, user.id, writer));
        }
      }
    }
  } catch (error) {
    if (error instanceof TypeError) return json({ error: "Invalid game record" }, 400);
    throw error;
  }
  writes.push(db.prepare("UPDATE games SET updated_at = MAX(updated_at, ?), round = MAX(round, ?) WHERE id = ? AND account_id = ? AND api_revision IS NULL AND api_write_id IS ?")
    .bind(latest, round, id, user.id, writer));
  const ownerQuery = db.prepare(`SELECT g.account_id, g.api_revision, g.api_write_id, r.elo_before, r.elo_after
    FROM games g LEFT JOIN rating_changes r ON r.game_id = g.id AND r.account_id = g.account_id WHERE g.id = ?`).bind(id);
  const owner = (await resultBatch(db, writes, id, winner, [ownerQuery], newGame))?.at(-1).results[0];
  if (!owner) return json({ error: "Game header pending" }, 409);
  if (owner.account_id !== user.id) return json({ error: "This game belongs to another player." }, 403);
  if (owner.api_revision != null) return json({ error: "Use the turns API for this game." }, 409);
  if (owner.api_write_id !== writer) return json({ error: "This game was resumed in another tab.", code: "superseded" }, 409);
  const headers = winner != null && owner.elo_after != null
    ? { "X-Rating-Before": String(owner.elo_before), "X-Rating-After": String(owner.elo_after) } : {};
  return new Response(null, { status: 204, headers });
}

async function scoreboard(db) {
  const [summary, players, recent, ladders] = await db.batch([
    db.prepare(`SELECT COUNT(*) AS started, COUNT(outcome) AS finished,
      COUNT(CASE WHEN outcome = 'win' OR (second_account_id IS NOT NULL AND outcome='loss') THEN 1 END) AS wins,
      ROUND(AVG(CASE WHEN outcome IS NOT NULL THEN round END), 1) AS avgRounds FROM games`),
    db.prepare(`SELECT account_id AS playerId, MIN(player_name) AS name, COUNT(*) AS games, COUNT(outcome) AS finished,
      COUNT(CASE WHEN outcome = 'win' THEN 1 END) AS wins,
      COUNT(CASE WHEN outcome = 'draw' THEN 1 END) AS draws, COUNT(CASE WHEN outcome = 'loss' THEN 1 END) AS losses
      FROM ${participants} GROUP BY account_id
      ORDER BY (COUNT(outcome) > 0) DESC, wins DESC, 1.0 * COUNT(CASE WHEN outcome = 'win' THEN 1 END)
      / NULLIF(COUNT(outcome), 0) DESC, finished DESC, name COLLATE NOCASE LIMIT 100`),
    db.prepare(`SELECT g.id, g.account_id AS playerId, player_name AS player, opponent, human_seat AS seat, g.map_name AS map, g.league, round, outcome,
      updated_at AS updatedAt, second_account_id AS opponentId, opponent_elo IS NOT NULL AS rated, r.elo_before AS eloBefore, r.elo_after AS eloAfter,
      hosted_bot IS NOT NULL AS hosted FROM games g LEFT JOIN rating_changes r ON r.game_id = g.id AND r.account_id=g.account_id WHERE round >= 2 ORDER BY updated_at DESC, g.id LIMIT 12`),
    rankedStandings(db),
  ]);
  return json({ summary: summary.results[0], players: players.results, recent: recent.results, ladders: ladders.results.map(withUncertainty) });
}

async function profile(db, id, viewer, params) {
  const player = await db.prepare("SELECT id, name, description FROM accounts WHERE id = ?").bind(id).first();
  if (!player) return json({ error: "Player not found." }, 404);
  const active = Number(params.get("active") ?? 0), finished = Number(params.get("finished") ?? 0);
  if (![active, finished].every(n => Number.isSafeInteger(n) && n >= 0)) return json({ error: "Invalid page." }, 400);
  const limit = 15;
  const own = viewer?.id === id;
  const games = (unfinished, offset) => db.prepare(`SELECT g.id, opponent, g.map_name AS map, g.league, round, outcome,
    updated_at AS updatedAt, opponent_elo IS NOT NULL AS rated, elo_after - elo_before AS delta,
    multiplayer, hosted, opponent_id AS opponentId, active_seat=human_seat AS yourTurn
    FROM ${participants} g LEFT JOIN rating_changes r ON r.game_id = g.id AND r.account_id=g.account_id WHERE g.account_id = ?
    AND outcome IS ${unfinished ? "NULL" : "NOT NULL"} ${own ? "" : "AND round >= 2"}
    ORDER BY updated_at DESC, g.id LIMIT ? OFFSET ?`).bind(id, limit + 1, offset);
  // The graph covers the whole ledger, independent of the paged results.
  // Only send it on the initial profile request. Settlement order can differ
  // from the timestamps on games uploaded by a browser.
  const [record, playing, recent, changes] = await db.batch([
    db.prepare(`SELECT COUNT(*) AS games, COUNT(outcome) AS finished,
      COUNT(CASE WHEN outcome='win' THEN 1 END) AS wins, COUNT(CASE WHEN outcome='loss' THEN 1 END) AS losses,
      COUNT(CASE WHEN outcome='draw' THEN 1 END) AS draws FROM ${participants} WHERE account_id = ?`).bind(id),
    games(true, active), games(false, finished),
    ...(!active && !finished ? [db.prepare(`SELECT r.map_name, r.league, g.updated_at AS at,
      r.elo_after AS elo, r.rating_low AS low, r.rating_high AS high
      FROM rating_changes r JOIN games g ON g.id=r.game_id
      WHERE r.account_id=? AND r.game_number IS NOT NULL
      ORDER BY r.map_name, r.league, r.game_number`).bind(id)] : []),
  ]);
  const ratingHistory = changes && { islets: [], minute: [], micro: [] };
  for (const { map_name, league, ...point } of changes?.results ?? [])
    ratingHistory[league === "minute" ? "minute" : map_name.toLowerCase()].push(point);
  const page = (rows, offset) => ({ games: rows.slice(0, limit), next: rows.length > limit ? offset + limit : null });
  return json({ player, record: record.results[0], ratings: await personalRatings(db, id), ratingHistory,
    active: page(playing.results, active), finished: page(recent.results, finished) });
}

// Taking over a browser game rotates its writer in the same snapshot as the turn
// history. A delayed save from a previous tab cannot overwrite resumed play.
async function resume(db, id, user) {
  const writer = crypto.randomUUID();
  const [, game, turns] = await db.batch([
    db.prepare("UPDATE games SET api_write_id = ? WHERE id = ? AND account_id = ? AND api_revision IS NULL AND outcome IS NULL")
      .bind(writer, id, user.id),
    db.prepare("SELECT header, opponent, map_name AS map, league, human_seat AS seat, api_revision AS revision, outcome, hosted_bot FROM games WHERE id = ? AND account_id = ? AND second_account_id IS NULL")
      .bind(id, user.id),
    db.prepare("SELECT t.seq, t.revision, t.data FROM turns t JOIN games g ON g.id = t.game_id WHERE g.id = ? AND g.account_id = ? AND g.outcome IS NULL ORDER BY t.seq")
      .bind(id, user.id),
  ]);
  const row = game.results[0];
  if (!row) return json({ error: "Game not found." }, 404);
  if (row.outcome) return json({ error: "This game has finished.", finished: true, map: row.map, league: row.league }, 409);
  // A game against a hosted bot is played as a match, which the page opens instead.
  if (row.hosted_bot != null) return json({ error: "This game is played as a match.", match: id }, 409);
  return json({ id, map: row.map, opponent: row.opponent, seat: row.seat, revision: row.revision,
    writer: row.revision == null ? writer : null, header: JSON.parse(row.header),
    lastSeq: turns.results.at(-1)?.seq || 0,
    lastRevision: turns.results.reduce((max, t) => Math.max(max, t.revision), 1),
    turns: turns.results.map(t => JSON.parse(t.data)) });
}

async function replay(db, id, admin = false) {
  // Read the header, turns, and optional result from one consistent snapshot.
  // A game the site referees between two sides that each see only their own,
  // against a person or a hosted bot, has no public replay until it has finished.
  const shown = admin ? "outcome IS NULL" : "((second_account_id IS NULL AND hosted_bot IS NULL) OR outcome IS NOT NULL)";
  const [games, turns] = await db.batch([
    db.prepare("SELECT header, result FROM games WHERE id = ? AND " + shown).bind(id),
    db.prepare("SELECT data FROM turns WHERE game_id = ? AND EXISTS (SELECT 1 FROM games WHERE id=turns.game_id AND " + shown + ") ORDER BY seq").bind(id),
  ]);
  const game = games.results[0];
  if (!game) return json({ error: "Game not found" }, 404);
  const init = '{"type":"init","notes":["",""],"stderr":["",""]}';
  const records = [game.header, init, ...turns.results.map(r => r.data)];
  if (game.result) records.push(game.result);
  return new Response(records.join("\n") + "\n",
    { headers: { "Content-Type": "application/x-ndjson; charset=utf-8", "Cache-Control": "no-store" } });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url), path = url.pathname;
    if (!path.startsWith("/api/")) return env.ASSETS.fetch(request);
    try {
      if (path.startsWith("/api/admin/")) return await adminApi(env, request, url, replay);
      if (path === "/api/uploads" || path.startsWith("/api/uploads/") || path.startsWith("/api/runner/"))
        return await uploadsApi(env, request, url, currentUser);
      if (path.startsWith("/api/arena/")) return await arenaApi(env, request, url);
      if (request.method === "GET" && (path === "/api/scoreboard" || path === "/api/leaderboard/accounts" ||
          path === "/api/account/me" || path.startsWith("/api/players/") || path.startsWith("/api/v1/")))
        await backfillRatings(env.DB);
      if (path.startsWith("/api/v1/")) return await playerApi(env, request, url);
      if (path === "/api/account/settings") {
        const user = await currentUser(env.DB, request);
        return user ? await accountSettings(env.DB, user.id, request) : unauthorized();
      }
      if (path === "/api/account/key" && request.method === "GET") {
        const user = await currentUser(env.DB, request);
        return user ? json({ key: await revealApiKey(env, user.id) }) : unauthorized();
      }
      if (path === "/api/bots") return json({ bots: [] });
      if (path === "/api/hosted" && request.method === "GET") return await hostedBots(env, url.searchParams.get("league"));
      if (path === "/api/hosted/games" && request.method === "POST") {
        const user = await currentUser(env.DB, request);
        return user ? await startHosted(env, user, await bodyOf(request)) : unauthorized();
      }
      if (path === "/api/leaderboard/accounts" && request.method === "GET") {
        const map = url.searchParams.get("map") ?? "islets";
        const league = url.searchParams.get("league") ?? "fast";
        if (!Object.hasOwn(ranked.names, map) || !ranked.validLeague(map, league))
          return json({ error: "Choose a supported map and league." }, 400);
        return json({ accounts: await ratedAccounts(env.DB, ranked.names[map], league, url.searchParams.has("league")) });
      }
      if (path === "/api/scoreboard" && request.method === "GET") return await scoreboard(env.DB);
      const [, , route, id, suffix] = path.split("/");
      if (route === "challenges" || route === "matches") {
        const user = await currentUser(env.DB,request);
        if (!user) return unauthorized();
        if (route === "challenges") return await challengeApi(env,user,request,url,bodyOf);
        if (uuid.test(id) && !suffix && request.method === "GET") return await humanGame(env,user,id,url.searchParams);
        if (uuid.test(id) && ["turns","undo","resign","draw"].includes(suffix) && request.method === "POST")
          return await humanGame(env,user,id,null,await bodyOf(request),suffix,true);
        return json({error:"Unknown match endpoint."},404);
      }
      if (route === "players" && !suffix && uuid.test(id) && request.method === "GET")
        return await profile(env.DB, id, await currentUser(env.DB, request), url.searchParams);
      if (route === "account" && !suffix) return await account(env.DB, id, request);
      if (route === "games" && uuid.test(id)) {
        if (["resume","turns","undo"].includes(suffix) && request.method === "POST") {
          const user = await currentUser(env.DB, request);
          if (!user) return unauthorized();
          return suffix === "resume" ? await resume(env.DB, id, user) : await playAccountTurn(env, user, id, request, suffix);
        }
        if (!suffix && request.method === "POST") {
          const user = await currentUser(env.DB, request);
          return user ? await save(env, id, request, user) : unauthorized();
        }
        if (suffix === "replay" && request.method === "GET") return await replay(env.DB, id);
      }
      return json({ error: "Unknown endpoint" }, 404);
    } catch (error) {
      console.error("Game database request failed", error);
      return json({ error: "Game database unavailable" }, 503);
    }
  }
};
