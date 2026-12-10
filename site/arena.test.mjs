import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { gzipSync } from "node:zlib";
import worker from "./worker.mjs";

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
        run() { return stmt.run(...this.args); },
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

test("arena games: the runner publishes them, and the bot pages read them and their replays", async () => {
  const env = { DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const call = (path, token, body) => worker.fetch(new Request("https://bitbath.test/api/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: token ? { Authorization: "Bearer " + token } : {},
    body: body === undefined ? undefined : JSON.stringify(body),
  }), env);
  const replay = text => gzipSync(Buffer.from(text)).toString("base64");
  const game = (p1, p2, seed, winner, extra = {}) => ({
    name: `islets-seed${seed}-${p1}-vs-${p2}`, p1, p2, seed, winner, round: 40 + seed % 7, reason: "elimination",
    replay: replay(`{"bitbath":"0.1.0","seed":${seed}}\nreplay of ${p1} against ${p2}\n`), ...extra,
  });

  const games = [game("forager", "supply", 1001, 1), game("supply", "forager", 1001, 2), game("naval", "supply", 1002, 0)];
  assert.equal((await call("runner/games", null, { season: "islets-3", games })).status, 401);
  assert.equal((await call("runner/games", "runner-secret", { season: "islets-3", games: [{ ...games[0], winner: 3 }] })).status, 400);
  assert.equal((await call("runner/games", "runner-secret", { season: "Not a season!", games })).status, 400);
  assert.deepEqual(await (await call("runner/games", "runner-secret", { season: "islets-3", games })).json(), { added: 3 });
  // Sending a game again replaces it.
  await call("runner/games", "runner-secret", { season: "islets-3", games: [{ ...games[2], winner: 1 }] });
  const { names } = await (await call("runner/games?season=islets-3", "runner-secret")).json();
  assert.deepEqual(names.sort(), games.map(g => g.name).sort());
  assert.equal((await call("runner/games?season=islets-3")).status, 401);

  const forager = await (await call("arena/bots/forager?season=islets-3")).json();
  assert.deepEqual(forager.games.map(g => [g.p1, g.p2, g.seed, g.winner]), [["forager", "supply", 1001, 1], ["supply", "forager", 1001, 2]]);
  assert.deepEqual(forager.people, []);
  const naval = await (await call("arena/bots/naval?season=islets-3")).json();
  assert.deepEqual(naval.games.map(g => g.winner), [1]);
  assert.deepEqual((await (await call("arena/bots/nobody?season=islets-3")).json()).games, []);
  assert.equal((await call("arena/bots/bad%20name")).status, 404);

  const text = await call("arena/replays/islets-3/" + games[1].name);
  assert.equal(text.status, 200);
  assert.equal(await text.text(), '{"bitbath":"0.1.0","seed":1001}\nreplay of supply against forager\n');
  assert.equal((await call("arena/replays/islets-3/islets-seed9-none")).status, 404);

  // The games people played against a bot on the site, under its name there.
  const ana = await (await call("account/register", null, { name: "Ana", email: "ana@example.test", password: "x" })).json();
  assert.ok(ana.token);
  const { id } = env.DB.prepare("SELECT id FROM accounts WHERE name = ?").bind("Ana").first();
  const add = (gid, opponent, outcome, round) => env.DB.prepare(`INSERT INTO games (id, account_id, player_name, opponent, map_name,
      human_seat, started_at, updated_at, round, header, outcome) VALUES (?, ?, 'Ana', ?, 'Islets', 1, 1, ?, ?, '{}', ?)`)
    .bind(gid, id, opponent, 1000 + round, round, outcome).run();
  add("g1", "Naval", "win", 30);
  add("g2", "Naval", null, 12);
  add("g3", "Naval", "loss", 1);
  add("g4", "Trident", "loss", 50);
  const people = (await (await call("arena/bots/naval?season=islets-3&name=Naval")).json()).people;
  assert.deepEqual(people.map(g => [g.id, g.player, g.playerId, g.outcome, g.round]), [["g1", "Ana", id, "win", 30]]);
});
