import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { gzipSync } from "node:zlib";
import worker from "./worker.mjs";
import leagues from "../web/leagues.js";
import ranked from "../web/ranked-maps.js";

test("Islets clocks and filters keep each player's overall position", () => {
  const last = { used_ms: 800, bank_ms: 1500 };
  assert.deepEqual(ranked.turnClock("fast", {}, last), { time: 2600, bank: 1600 });
  assert.deepEqual(ranked.turnClock("minute", {}, last), { time: 60000, bank: 0 });
  assert.deepEqual(ranked.turnClock("fast", {}, { used_ms: 5000, bank_ms: 2000 }), { time: 1000, bank: 0 });
  const field = leagues.rank([{ id: "a", name: "A", rating: 1111, type: "code" },
    { id: "b", name: "B", rating: 1110.7, type: "human" }, { id: "c", name: "C", rating: 1000, type: "reference" }]);
  assert.deepEqual(field.map(p => p.rank), [1, 1, 3]);
  assert.deepEqual(field.filter(p => leagues.matches(p.type, "benchmarks")).map(p => p.rank), [3]);
});

test("league publications have independent ratings, records, replays, and paged two-seat filters", async () => {
  const env = { DB: localDatabase(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const request = (path, data, token = env.BITBATH_RUNNER_TOKEN) => worker.fetch(new Request("https://test/api/" + path, {
    headers: { Authorization: "Bearer " + token }, method: data ? "POST" : "GET", body: JSON.stringify(data),
  }), env);
  const get = async path => {
    const response = await request(path);
    assert.equal(response.status, 200, path);
    return response.json();
  };
  const board = async league => (await get("arena/standings?league=" + league)).players;
  const before = await board("fast");
  const minute = await board("minute");
  assert.equal(minute.length, 7);
  assert.ok(minute.every(p => p.type === "reference" && p.games === 0));
  assert.ok(before.some(p => p.type === "coding-eval" && p.games > 0));
  assert.equal((await request("arena/standings?map=micro&league=minute")).status, 400);
  assert.equal((await request("arena/games?filter=unknown")).status, 400);
  assert.equal((await request("arena/games?league=other")).status, 400);
  const player = (type, rating) => ({ type, id: type, name: type.toUpperCase(), rating });
  const players = [player("agent", 1789), player("code", 1330), player("reasoning-eval", 1012), player("coding-eval", 1070)];
  const game = (name, p1, p2, winner) => ({ name, p1, p2, winner, seed: 123, round: 50, reason: "elimination",
    replay: gzipSync(Buffer.from("replay " + name)).toString("base64") });
  const games = [game("a", "naval", "agent", 2), game("b", "agent", "code", 0), game("c", "reasoning-eval", "coding-eval", 1)];
  const save = data => request("runner/games", { league: "minute", ...data });
  assert.equal((await request("runner/games", { league: "minute", players, games }, "bad")).status, 401);
  assert.equal((await save({ games })).status, 400);
  assert.equal((await request("runner/games", { season: "islets-3", players, games })).status, 400);
  assert.equal((await save({ players: [{ ...players[0], type: ["agent"] }], games: [] })).status, 400);
  assert.equal((await save({ players: [player("human", 1111)], games: [] })).status, 400);
  for (let n = 0; n < 2; n++) assert.equal((await save({ players, games })).status, 200);
  assert.deepEqual((await get("runner/games?league=minute")).names.sort(), ["a","b","c"]);
  assert.equal((await save({ players: [player("reasoning-eval", 1000)], games: [] })).status, 400);
  assert.equal((await save({ players: [player("agent", 1810)], games: [] })).status, 200);
  assert.deepEqual(await board("fast"), before);
  const after = await board("minute"), agent = after.find(p => p.id === "agent");
  assert.deepEqual([agent.rating, agent.games, agent.wins, agent.draws, agent.losses], [1810, 2, 1, 1, 0]);
  assert.equal(after.find(p => p.id === "naval").losses, 1);
  const feed = "arena/games?league=minute&filter=";
  const page = await get(feed + "agent&limit=1&offset=1");
  assert.equal(page.total, 2);
  assert.equal(page.games.length, 1);
  assert.equal(page.games[0].seats[0].name, "AGENT");
  assert.deepEqual(await get(feed + "agent&preview=1&limit=1"), { games: (await get(feed + "agent")).games.slice(0, 1) });
  assert.equal(await (await request(page.games[0].replay.slice(5))).text(), "replay b");
  assert.equal((await get(feed + "benchmarks")).total, 2);
  assert.equal((await get(feed + "competitors")).total, 2);
  assert.equal((await get(feed + "human")).total, 0);
  assert.equal((await get("arena/games?league=fast")).total, 0);
  assert.equal((await get("arena/bots/naval?league=minute")).games.length, 1);
  assert.equal((await get("arena/bots/naval?league=fast")).games.length, 0);
});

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
  const feed = await (await call("arena/games?league=fast")).json();
  assert.equal(feed.total, 5);
  assert.deepEqual(await (await call("arena/games?league=fast&preview=1&limit=1")).json(), { games: feed.games.slice(0, 1) });
  assert.equal((await (await call("arena/bots/naval?season=islets-minute&name=Naval")).json()).people.length, 0);
});
