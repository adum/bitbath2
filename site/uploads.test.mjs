import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { gzipSync } from "node:zlib";
import worker from "./worker.mjs";
import { MAX_ARCHIVE } from "./uploads.mjs";

// D1 as worker.test.mjs fakes it: every migration, in order, in memory.
function localDatabase() {
  const db = new DatabaseSync(":memory:");
  const migrations = new URL("./drizzle/", import.meta.url);
  for (const file of readdirSync(migrations).filter(n => n.endsWith(".sql")).sort())
    db.exec(readFileSync(new URL(file, migrations), "utf8"));
  return {
    prepare(sql) {
      const stmt = db.prepare(sql);
      return {
        args: [],
        bind(...args) { this.args = args; return this; },
        first() { return stmt.get(...this.args); },
        all() { return { results: stmt.all(...this.args) }; },
      };
    },
    batch(statements) {
      db.exec("BEGIN");
      try {
        const result = statements.map(s => s.all());
        db.exec("COMMIT");
        return result;
      } catch (error) {
        db.exec("ROLLBACK");
        throw error;
      }
    },
  };
}

const zip = text => Buffer.concat([Buffer.from("PK\x03\x04"), Buffer.from(text)]);

function fixture() {
  const env = { DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const call = (path, token, body, method) => worker.fetch(new Request("https://bitbath.test/api/" + path, {
    method: method ?? (body === undefined ? "GET" : "POST"),
    headers: token ? { Authorization: "Bearer " + token } : {},
    body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
  }), env);
  const register = async name => (await call("account/register", null, { name, email: name + "@example.test", password: "x" })).json();
  return { call, register, env };
}

test("uploads: versions, owners, limits, the runner's queue and ratings, and the public table", async () => {
  const { call, register, env } = fixture();
  const ana = await register("Ana"), ben = await register("Ben");
  const { key } = await (await call("account/key", ana.token)).json();
  const send = (token, name, files = "bot", extra = {}) =>
    call("uploads", token, { name, archive: zip(files).toString("base64"), ...extra });

  assert.equal((await send(null, "otter")).status, 401);
  const first = await send(ana.token, "Otter", "v1 files", { run: "python bot.py" });
  assert.equal(first.status, 201);
  const one = (await first.json()).upload;
  assert.deepEqual([one.name, one.version, one.guest, one.status, one.rating], ["otter", 1, "otter-v1", "waiting", null]);
  // The upload script sends the API key, which names the same account.
  const two = (await (await send(key, "otter", "v2 files")).json()).upload;
  assert.deepEqual([two.version, two.guest], [2, "otter-v2"]);
  assert.equal((await send(ben.token, "otter")).status, 409);
  assert.equal((await send(ben.token, "naval")).status, 409);
  assert.equal((await send(ben.token, "x")).status, 400);
  assert.equal((await send(ben.token, "-dash")).status, 400);
  assert.equal((await send(ben.token, "otter2", "bot", { build: "make" })).status, 400);
  assert.equal((await send(ben.token, "otter2", "bot", { run: "a\nb" })).status, 400);
  assert.equal((await call("uploads", ben.token, { name: "notzip", archive: Buffer.from("hello").toString("base64") })).status, 400);
  assert.equal((await call("uploads", ben.token, { name: "big", archive: zip("x".repeat(MAX_ARCHIVE)).toString("base64") })).status, 413);
  assert.equal((await call("uploads", ben.token, "not json")).status, 413);
  // Three waiting versions at most.
  assert.equal((await send(ana.token, "otter", "v3")).status, 201);
  assert.equal((await send(ana.token, "otter", "v4")).status, 429);
  const listed = (await (await call("uploads", ana.token)).json()).uploads;
  assert.deepEqual(listed.map(u => u.guest), ["otter-v3", "otter-v2", "otter-v1"]);
  assert.deepEqual((await (await call("uploads", ben.token)).json()).uploads, []);

  // The runner.
  const runner = "runner-secret";
  assert.equal((await call("runner/uploads", "wrong")).status, 401);
  assert.equal((await call("runner/uploads", key)).status, 401);
  assert.equal((await worker.fetch(new Request("https://bitbath.test/api/runner/uploads",
    { headers: { Authorization: "Bearer x" } }), { ...env, BITBATH_RUNNER_TOKEN: "" })).status, 503);
  const queue = (await (await call("runner/uploads", runner)).json()).uploads;
  assert.deepEqual(queue.map(u => [u.guest, u.owner, u.run]), [["otter-v1", "Ana", "python bot.py"], ["otter-v2", "Ana", null], ["otter-v3", "Ana", null]]);
  const files = Buffer.from(await (await call(`runner/uploads/${one.id}/archive`, runner)).arrayBuffer());
  assert.deepEqual(files, zip("v1 files"));
  assert.equal((await call(`runner/uploads/${one.id}`, runner, { status: "lost" })).status, 400);
  assert.equal((await (await call(`runner/uploads/${one.id}`, runner, { status: "playing", message: "Playing 640 games" })).json()).upload.status, "playing");
  await call(`runner/uploads/${two.id}`, runner, { status: "failed", message: "It fails the check." });
  assert.deepEqual((await (await call("runner/uploads?status=playing,failed", runner)).json()).uploads.map(u => u.guest), ["otter-v1", "otter-v2"]);
  const row = (bot, rating) => ({ bot, rating, interval: [rating - 50, rating + 50], games: 640, wins: 400, draws: 0, losses: 240 });
  assert.equal((await call("runner/ratings", runner, { rows: [{ bot: "otter-v1" }] })).status, 400);
  const rated = await (await call("runner/ratings", runner, { season: "islets-3", rows: [row("otter-v1", 1234.5), row("naval", 1000), row("otter-v2", 900)] })).json();
  assert.equal(rated.updated, 2);

  const mine = (await (await call("uploads", key)).json()).uploads;
  const v1 = mine.find(u => u.guest === "otter-v1"), v2 = mine.find(u => u.guest === "otter-v2");
  assert.deepEqual([v1.status, v1.rating, v1.interval, v1.games, v1.wins], ["rated", 1234.5, [1184.5, 1284.5], 640, 400]);
  assert.match(v1.message, /islets-3/);
  // A failed version keeps its status and message, and stays out of the table.
  assert.deepEqual([v2.status, v2.message], ["failed", "It fails the check."]);
  const table = await (await call("uploads/standings")).json();
  assert.equal(table.season, "islets-3");
  assert.deepEqual(table.bots.map(b => [b.bot, b.name, b.version, b.owner, b.rating, b.interval]),
    [["otter-v1", "otter", 1, "Ana", 1234.5, [1184.5, 1284.5]]]);
  const history = async id => (await (await call("arena/bots/" + id)).json()).ratingHistory;
  for (const rating of [1234.5, 1300, 1300]) {
    await call("runner/ratings", runner, { rows: [row("otter-v1", rating)] });
  }
  const updates = await history("otter-v1");
  assert.deepEqual(updates.map(({ at, ...point }) => point), [
    { elo: 1234.5, low: 1184.5, high: 1284.5 }, { elo: 1300, low: 1250, high: 1350 },
  ]);
  assert.equal(updates[0].at, v1.ratedAt);
  for (const id of ["otter-v2", "otter-v1?league=minute", "otter-v1?map=micro", "naval"])
    assert.deepEqual(await history(id), []);
  assert.equal((await call("uploads", ana.token, {}, "DELETE")).status, 405);
  assert.equal((await call("runner/nothing", runner)).status, 404);
});

test("1 Minute uploads have their own queue, rated replays, standings, and history", async () => {
  const { call, register } = fixture();
  const { token } = await register("Ana"), runner = "runner-secret";
  const archive = zip("bot").toString("base64");
  const send = (league, name = "otter") => call("uploads", token, { name, archive, league });
  const read = async (path, key) => (await call(path, key)).json();
  assert.equal((await send("slow")).status, 400);
  assert.equal((await send("minute", "riptide")).status, 409);
  assert.equal((await send()).status, 201);
  const { upload } = await (await send("minute")).json();
  const { id, guest } = upload;
  assert.equal(guest, "otter-v2");
  assert.deepEqual((await read("uploads", token)).uploads.map(u => u.league), ["minute", "fast"]);
  assert.deepEqual((await read("runner/uploads", runner)).uploads.map(u => u.guest), ["otter-v1"]);
  assert.deepEqual((await read("runner/uploads?league=minute", runner)).uploads.map(u => u.guest), [guest]);
  const path = "runner/uploads/" + id;
  const mark = status => call(path, runner, { league: "minute", status });
  assert.equal((await call(path, runner, { status: "playing" })).status, 404);
  assert.equal((await mark("rated")).status, 404);
  assert.equal((await mark("playing")).status, 200);
  const fast = { bot: guest, rating: 100, interval: [0, 200], games: 1, wins: 0, losses: 1, draws: 0 };
  assert.equal((await (await call("runner/ratings", runner, { rows: [fast] })).json()).updated, 0);
  const replay = ms => gzipSync(JSON.stringify({ started: 1700000000, seed: 8411,
    players: [{ turn_ms: ms }, { turn_ms: ms }] }) + "\n").toString("base64");
  const game = { name: `upload-${id}-naval-1-8411`, seed: 8411, p1: guest, p2: "naval", winner: 1,
    round: 10, reason: "elimination", turns: 10, usedMs: 15000, replay: replay(60000) };
  const publish = g => call(path + "/game", runner, { league: "minute", games: [g] });
  assert.equal((await publish({ ...game, replay: replay(1000) })).status, 400);
  assert.equal((await publish({ ...game, p1: "otter-v1" })).status, 400);
  assert.equal((await publish({ ...game, usedMs: 600001 })).status, 400);
  assert.equal((await publish({ ...game, p2: "agent-astra", name: `upload-${id}-agent-astra-1-8411` })).status, 400);
  assert.deepEqual(await (await publish(game)).json(), { added: 1 });
  assert.deepEqual(await (await publish(game)).json(), { added: 0 });
  const table = async league => (await read("arena/standings?league=" + league)).players;
  const interim = (await table("minute")).find(p => p.id === guest);
  assert.ok(interim.rating > 1000 && interim.provisional);
  assert.deepEqual([interim.owner, interim.type, interim.games, interim.wins, interim.seconds], ["Ana", "code", 1, 1, 1.5]);
  const reverse = { ...game, name: `upload-${id}-riptide-2-8411`, p1: "riptide", p2: guest, usedMs: 25000 };
  assert.deepEqual(await (await publish(reverse)).json(), { added: 1 });
  assert.equal((await mark("rated")).status, 200);
  assert.deepEqual(await (await publish(reverse)).json(), { added: 0 });
  assert.equal((await call("runner/games", runner, { league: "minute", games: [game] })).status, 400);
  const final = (await table("minute")).find(p => p.id === guest);
  assert.deepEqual([final.games, final.wins, final.draws, final.losses, final.seconds], [2, 1, 0, 1, 2]);
  assert.ok(final.rating < interim.rating);
  assert.equal((await read("uploads/standings?league=minute")).bots[0].rating, final.rating);
  assert.deepEqual((await read("uploads/standings")).bots, []);
  assert.equal((await table("fast")).some(p => p.id === guest), false);
  const profile = await read("arena/bots/" + guest + "?league=minute");
  assert.equal(profile.games.length, 2);
  assert.equal(profile.games[0].startedAt, 1700000000000);
  assert.deepEqual(profile.ratingHistory.map(p => p.elo), [interim.rating, final.rating]);
  assert.deepEqual((await read("arena/bots/" + guest)).games, []);
  const games = await read("arena/games?league=minute&filter=code");
  assert.equal(games.games.filter(g => g.seats.some(s => s.id === guest)).length, 2);
});
