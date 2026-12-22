// Uploaded bots (README: Uploaded bots). Players upload a bot here, from the
// My bots page or with web/bitbath_upload.py. A runner on the PC that holds
// the arena (bench/uploads.py) fetches each version for its chosen clock.
// Fast publishes a guest table. 1 Minute publishes each game as it finishes.
import standings from "../web/islets-standings.js";
import ranked from "../web/ranked-maps.js";
import builds from "../bench/minute-builds.json" with { type: "json" };
import { addGames, publishedGames } from "./arena.mjs";
import { ratedUploads } from "./leagues.mjs";
import { hostRunner } from "./hosted.mjs";

const json = (body, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
const error = (message, status) => json({ error: message }, status);
const utf8 = new TextEncoder();
const hex = bytes => Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const apiKey = /^Bearer bb1_([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.([0-9a-f]{64})$/;

// A bot's name: what the standings show, and with its version, what the arena
// plays it under (a guest's name is up to 32 letters, digits, '-' and '_').
const NAME = /^[a-z0-9][a-z0-9-]{1,23}$/;
// A version's files as a zip. D1 keeps it as base64 in the row, and a row may
// hold 2 MB, so this leaves room.
export const MAX_ARCHIVE = 768 * 1024;
// Versions an account may have waiting for the runner at once.
const MAX_PENDING = 3;
const STATUSES = new Set(["waiting", "building", "playing", "rated", "failed"]);
// The season's own bots keep their names.
const reserved = new Set([...standings.rows.map(row => row.bot), ...Object.keys(builds)]);

const summary = row => ({
  id: row.id, name: row.name, version: row.version, guest: row.guest, league: row.league, status: row.status, message: row.message,
  size: row.size, uploadedAt: row.uploaded_at, updatedAt: row.updated_at, ratedAt: row.rated_at,
  rating: row.rating, interval: row.rating == null ? null : [row.rating_low, row.rating_high],
  games: row.games, wins: row.wins, draws: row.draws, losses: row.losses,
});
const columns = `id, name, version, guest, league, status, message, size, uploaded_at, updated_at, rated_at,
  rating, rating_low, rating_high, games, wins, draws, losses`;

/** A JSON object body of at most `limit` bytes, or null. */
async function body(request, limit) {
  if (!request.body || Number(request.headers.get("Content-Length")) > limit) return null;
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > limit) { await reader.cancel(); return null; }
    chunks.push(value);
  }
  try {
    const parsed = JSON.parse(await new Blob(chunks).text());
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch { return null; }
}

/** The account a request is from: a session token, as the pages send, or a
 * personal API key, as the upload script sends (site/player-api.mjs). */
async function player(env, request, currentUser) {
  const key = apiKey.exec(request.headers.get("Authorization") || "");
  if (!key) return currentUser(env.DB, request);
  if (!env.BITBATH_KEY_SECRET) return null;
  const secret = await crypto.subtle.importKey("raw", utf8.encode(env.BITBATH_KEY_SECRET),
    { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
  const sig = Uint8Array.from(key[2].match(/../g), s => parseInt(s, 16));
  if (!await crypto.subtle.verify("HMAC", secret, sig, utf8.encode("bitbath:player-api:v1:" + key[1]))) return null;
  return env.DB.prepare("SELECT id, name FROM accounts WHERE id = ?").bind(key[1]).first();
}

/** A one-line command for bot.toml, or undefined if none was given. */
function command(value, what) {
  if (value == null || value === "") return { value: null };
  if (typeof value !== "string" || /[\r\n\0]/.test(value) || !value.trim() || value.length > 300)
    return { problem: `${what} is one command on one line, of up to 300 characters.` };
  return { value: value.trim() };
}

async function upload(env, user, request) {
  const db = env.DB;
  const data = await body(request, Math.ceil(MAX_ARCHIVE / 3) * 4 + 4096);
  if (!data) return error(`Send a JSON object with a name and a zip of up to ${MAX_ARCHIVE / 1024} KB in base64.`, 413);
  const { league = "fast" } = data;
  if (!ranked.validLeague("islets", league)) return error("Choose fast or minute.", 400);
  const name = typeof data.name === "string" ? data.name.trim().toLowerCase() : "";
  if (!NAME.test(name)) return error("A bot's name is 2 to 24 lowercase letters, digits and dashes, starting with a letter or digit.", 400);
  if (reserved.has(name)) return error(`${name} is one of the season's own bots. Choose another name.`, 409);
  const run = command(data.run, "run"), build = command(data.build, "build");
  if (run.problem || build.problem) return error(run.problem || build.problem, 400);
  if (build.value && !run.value) return error("Give the run command with the build command: the two make the bot's bot.toml.", 400);
  const base64 = typeof data.archive === "string" ? data.archive.replace(/\s+/g, "") : "";
  let bytes;
  try { bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0)); } catch { bytes = null; }
  if (!bytes?.length) return error("archive is the bot's files as a zip, in base64.", 400);
  if (bytes.length > MAX_ARCHIVE) return error(`The zip is ${Math.ceil(bytes.length / 1024)} KB. Uploads may be ${MAX_ARCHIVE / 1024} KB: leave out build output and data the bot doesn't need.`, 413);
  if (bytes[0] !== 0x50 || bytes[1] !== 0x4b) return error("archive isn't a zip file.", 400);

  const [owner, pending] = await db.batch([
    db.prepare("SELECT account_id FROM uploads WHERE name = ? LIMIT 1").bind(name),
    db.prepare("SELECT COUNT(*) AS n FROM uploads WHERE account_id = ? AND status IN ('waiting', 'building')").bind(user.id),
  ]);
  if (owner.results[0] && owner.results[0].account_id !== user.id) return error(`Another player already has a bot named ${name}.`, 409);
  if (pending.results[0].n >= MAX_PENDING) return error("Wait until your earlier uploads have been built before sending more.", 429);
  const id = crypto.randomUUID(), now = Date.now();
  const sha256 = hex(await crypto.subtle.digest("SHA-256", bytes));
  // The next version, in the same statement as the insert, so two uploads
  // at once can't take one number. The unique index catches what's left.
  const row = await db.prepare(`INSERT INTO uploads (id, account_id, name, version, guest, archive, sha256, size,
      run_command, build_command, league, status, message, uploaded_at, updated_at)
    SELECT ?, ?, ?, v, ? || '-v' || v, ?, ?, ?, ?, ?, ?, 'waiting', '', ?, ?
    FROM (SELECT COALESCE(MAX(version), 0) + 1 AS v FROM uploads WHERE name = ?)
    RETURNING ${columns}`)
    .bind(id, user.id, name, name, base64, sha256, bytes.length, run.value, build.value, league, now, now, name).first();
  return json({ upload: summary(row) }, 201);
}

async function mine(env, user) {
  const { results } = await env.DB.prepare(`SELECT ${columns} FROM uploads WHERE account_id = ?
    ORDER BY uploaded_at DESC, version DESC LIMIT 100`).bind(user.id).all();
  return json({ uploads: results.map(summary) });
}

/** Every rated version, best first, for the homepage's guest rows. */
async function table(env, url) {
  const league = url.searchParams.get("league") ?? "fast";
  if (!ranked.validLeague("islets", league)) return error("Choose fast or minute.", 400);
  return json({ league, season: ranked.board("islets", league).season, bots: await ratedUploads(env.DB, league) });
}

// The runner's side. It authenticates with BITBATH_RUNNER_TOKEN, a secret set
// in the deployment (as BITBATH_KEY_SECRET is) and in the runner's settings.
// The PC that hosts bots for the Play page (site/hosted.mjs) uses it too.

async function queue(env, url) {
  // An unmodified Fast runner must never pick up jobs for the longer clock.
  const league = url.searchParams.get("league") ?? "fast";
  if (!ranked.validLeague("islets", league)) return error("Choose fast or minute.", 400);
  const wanted = (url.searchParams.get("status") || "waiting").split(",").filter(s => STATUSES.has(s));
  if (!wanted.length) return error("status is a comma-separated list of waiting, building, playing, rated and failed.", 400);
  const { results } = await env.DB.prepare(`SELECT u.id, u.name, u.version, u.guest, u.league, u.status, u.sha256, u.size,
      u.run_command AS run, u.build_command AS build, u.uploaded_at AS uploadedAt, a.name AS owner
    FROM uploads u JOIN accounts a ON a.id = u.account_id
    WHERE u.league = ? AND u.status IN (${wanted.map(() => "?").join(", ")}) ORDER BY u.uploaded_at, u.guest`)
    .bind(league, ...wanted).all();
  return json({ uploads: results });
}

async function archive(env, id) {
  const row = await env.DB.prepare("SELECT guest, archive FROM uploads WHERE id = ?").bind(id).first();
  if (!row) return error("No such upload.", 404);
  const bytes = Uint8Array.from(atob(row.archive), c => c.charCodeAt(0));
  return new Response(bytes, { headers: { "Content-Type": "application/zip", "Cache-Control": "no-store",
    "Content-Disposition": `attachment; filename="${row.guest}.zip"` } });
}

async function setStatus(env, id, request) {
  const data = await body(request, 65536);
  const message = typeof data?.message === "string" ? data.message.slice(-4000) : "";
  if (!data || !STATUSES.has(data.status)) return error("Send a status: waiting, building, playing, rated or failed.", 400);
  const { league = "fast" } = data;
  if (!ranked.validLeague("islets", league)) return error("Choose fast or minute.", 400);
  const row = await env.DB.prepare(`UPDATE uploads SET status = ?, message = ?, updated_at = ?
    WHERE id = ? AND league = ? AND (league = 'fast' OR ? <> 'rated' OR rating IS NOT NULL)
    RETURNING ${columns}`).bind(data.status, message, Date.now(), id, league, data.status).first();
  return row ? json({ upload: summary(row) }) : error("No such upload.", 404);
}

/** The ratings of a guest table (arena/<season>/guests/ratings.json): each
 * row whose bot is an upload's guest name sets that upload's rating. */
async function rate(env, request) {
  const data = await body(request, 1 << 20);
  if ((data?.league !== undefined && data.league !== "fast") || data?.season === "islets-minute")
    return error("Publish 1 Minute uploads one game at a time.", 400);
  const rows = Array.isArray(data?.rows) ? data.rows : null;
  const number = x => typeof x === "number" && Number.isFinite(x);
  if (!rows || rows.length > 1000 || !rows.every(r => r && typeof r.bot === "string" && number(r.rating) &&
      Array.isArray(r.interval) && r.interval.length === 2 && r.interval.every(number) &&
      ["games", "wins", "draws", "losses"].every(k => Number.isSafeInteger(r[k]))))
    return error("Send rows of the guest table: bot, rating, interval, games, wins, draws and losses.", 400);
  const db = env.DB, now = Date.now();
  const season = typeof data.season === "string" ? data.season.slice(0, 64) : standings.season;
  const results = rows.length ? await db.batch(rows.map(r => db.prepare(`UPDATE uploads SET rating = ?, rating_low = ?,
      rating_high = ?, games = ?, wins = ?, draws = ?, losses = ?, rated_at = ?, updated_at = ?,
      status = CASE WHEN status IN ('playing', 'rated') THEN 'rated' ELSE status END,
      message = CASE WHEN status IN ('playing', 'rated') THEN ? ELSE message END
    WHERE guest = ? AND league = 'fast' RETURNING id`).bind(r.rating, r.interval[0], r.interval[1], r.games, r.wins, r.draws, r.losses,
      now, now, `Rated in ${season}, from ${r.games} games against its field.`, r.bot))) : [];
  return json({ updated: results.reduce((n, r) => n + r.results.length, 0) });
}

export async function uploadsApi(env, request, url, currentUser) {
  const path = url.pathname, method = request.method;
  if (path === "/api/uploads/standings" && method === "GET") return table(env, url);
  if (path === "/api/uploads") {
    const user = await player(env, request, currentUser);
    if (!user) return error("Sign in, or send your API key, to upload bots.", 401);
    if (method === "GET") return mine(env, user);
    if (method === "POST") return upload(env, user, request);
    return error("Use GET or POST.", 405);
  }
  if (path.startsWith("/api/runner/")) {
    if (!env.BITBATH_RUNNER_TOKEN) return error("No runner is set up: set BITBATH_RUNNER_TOKEN.", 503);
    if (request.headers.get("Authorization") !== "Bearer " + env.BITBATH_RUNNER_TOKEN) return error("Runner token required.", 401);
    const [, , , what, id, part] = path.split("/");
    if (what === "host") return hostRunner(env, request, path.split("/").slice(4), limit => body(request, limit));
    if (what === "uploads" && !id && method === "GET") return queue(env, url);
    if (what === "uploads" && uuid.test(id ?? "") && part === "archive" && method === "GET") return archive(env, id);
    if (what === "uploads" && uuid.test(id ?? "") && part === "game" && method === "POST")
      return addGames(env, await body(request, 2 << 20), id);
    if (what === "uploads" && uuid.test(id ?? "") && !part && method === "POST") return setStatus(env, id, request);
    if (what === "ratings" && !id && method === "POST") return rate(env, request);
    if (what === "games" && !id && method === "GET") return publishedGames(env, url);
    if (what === "games" && !id && method === "POST") return addGames(env, await body(request, 8 << 20));
  }
  return error("Unknown endpoint.", 404);
}
