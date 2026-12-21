import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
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

test("uploads: versions, owners, limits, the runner's queue and ratings, and the public table", async () => {
  const env = { DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const call = (path, token, body, method) => worker.fetch(new Request("https://bitbath.test/api/" + path, {
    method: method ?? (body === undefined ? "GET" : "POST"),
    headers: token ? { Authorization: "Bearer " + token } : {},
    body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
  }), env);
  const register = async name => (await call("account/register", null, { name, email: name + "@example.test", password: "x" })).json();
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
