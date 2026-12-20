import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "./worker.mjs";
import Engine from "../web/engine.js";
import bots from "../web/bots.js";
import standings from "../web/islets-standings.js";

// D1 as worker.test.mjs fakes it: every migration, in order, in memory.
function localDatabase() {
  const db = new DatabaseSync(":memory:");
  const migrations = new URL("./drizzle/", import.meta.url);
  for (const file of readdirSync(migrations).filter(n => n.endsWith(".sql")).sort())
    db.exec(readFileSync(new URL(file, migrations), "utf8"));
  return {
    raw: db,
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

const compiled = new WebAssembly.Module(readFileSync(new URL("../dist/server/engine.wasm", import.meta.url)));
const engine = () => new Engine(new WebAssembly.Instance(compiled).exports);
const configs = Object.fromEntries(["micro", "islets"].map(map =>
  [map, readFileSync(new URL("../configs/" + map + ".toml", import.meta.url), "utf8")]));

test("games against bots the arena's PC hosts", async () => {
  const env = { DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID(), BITBATH_RUNNER_TOKEN: "runner-secret",
    runtime: { engine, configs, bots } };
  const call = async (path, token, body, method) => {
    const response = await worker.fetch(new Request("https://bitbath.test/api/" + path, {
      method: method ?? (body === undefined ? "GET" : "POST"),
      headers: token ? { Authorization: "Bearer " + token } : {}, body: body === undefined ? undefined : JSON.stringify(body),
    }), env);
    const text = await response.text();
    // A replay is lines of JSON, and stays text.
    let data = text || null;
    try { data = text ? JSON.parse(text) : null; } catch { /* not one JSON value */ }
    return { status: response.status, data };
  };
  const runner = (path, body) => call("runner/host" + path, "runner-secret", body);
  const ana = (await call("account/register", null, { name: "Ana", email: "ana@example.test", password: "x" })).data;

  // Nothing is offered until the PC says what it hosts.
  assert.deepEqual((await call("hosted")).data, { online: false, seenAt: null, bots: [] });
  assert.equal((await call("runner/host", "wrong", { bots: [] })).status, 401);
  assert.equal((await runner("", { bots: [{ id: "has space" }] })).status, 400);
  assert.deepEqual((await runner("", { bots: [
    { id: "gunwale", label: "gunwale", kind: "guest", elo: 1500.4, interval: [1400, 1600], games: 100, extra: "dropped" },
    { id: "claude-opus-5-5", label: "Claude Opus 5.5", kind: "entry", elo: 1 },
    { id: "newbie", label: "newbie", kind: "guest" },
  ] })).data, { hosted: 3 });
  const offered = (await call("hosted")).data;
  assert.equal(offered.online, true);
  // A season bot plays at its leaderboard rating, and a guest at the one the PC sends.
  // The leaderboard's ratings move with every arena run, so the season bot's is read from it.
  const leaderboard = Math.round(standings.rows.find(r => r.bot === "claude-opus-5-5").rating);
  assert.notEqual(leaderboard, 1);
  assert.deepEqual(offered.bots.map(b => [b.id, b.elo]), [["gunwale", 1500], ["claude-opus-5-5", leaderboard], ["newbie", null]]);
  assert.equal(offered.bots[0].extra, undefined);

  // Starting a game.
  assert.equal((await call("hosted/games", null, { bot: "gunwale" })).status, 401);
  assert.equal((await call("hosted/games", ana.token, { bot: "nobody" })).status, 404);
  assert.equal((await call("hosted/games", ana.token, { bot: "newbie", rated: true })).status, 400);
  assert.equal((await call("hosted/games", ana.token, { bot: "gunwale", seat: 3 })).status, 400);
  const started = await call("hosted/games", ana.token, { bot: "gunwale", seat: 2, rated: true });
  assert.equal(started.status, 201);
  const { id } = started.data;
  assert.equal(started.data.seat, 2);

  // The bot moves first, so the PC finds its turn waiting.
  let waiting = (await runner("/games")).data.games;
  assert.deepEqual(waiting.map(g => [g.id, g.bot, g.seat, g.botTurn, g.player, g.rated]), [[id, "gunwale", 1, true, "Ana", true]]);
  const match = (await call("matches/" + id, ana.token)).data;
  assert.equal(match.game.source, "hosted");
  assert.equal(match.game.opponent, "gunwale");
  assert.equal(match.game.yourTurn, false);
  assert.equal(match.game.drawOffer, null);
  assert.ok(!JSON.stringify(match).includes("checkpoint"));
  assert.equal((await call("matches/" + id + "/turns", ana.token, { revision: match.game.revision, orders: [] })).status, 409);
  assert.equal((await call("matches/" + id + "/draw", ana.token, { revision: match.game.revision, decision: "offer" })).status, 409);
  // Until it's over, nobody sees its replay, and its page opens it as a match.
  assert.equal((await call("games/" + id + "/replay")).status, 404);
  assert.deepEqual((await call("games/" + id + "/resume", ana.token, {})).data.match, id);
  const mine = (await call("account/games", ana.token)).data.games;
  assert.deepEqual(mine.map(g => [g.id, g.hosted, g.multiplayer, g.yourTurn, g.rated]), [[id, true, false, false, true]]);
  // The player API leaves it to the match endpoints too.
  const { key } = (await call("account/key", ana.token)).data;
  assert.equal((await call("v1/games/current?source=hosted", key)).data.game.source, "hosted");
  assert.equal((await call("v1/games/" + id + "/turns", key, { revision: 0, orders: [] })).status, 409);

  /** Plays the bot's turn as the PC does: on its own engine, with Greedy choosing the orders. */
  async function botMoves(builds = 0) {
    const state = (await runner("/games/" + id)).data;
    assert.equal(state.game.botTurn, true);
    const local = engine();
    local.load(state.setup.join("\n"), "");
    local.call("bb_restore", state.checkpoint);
    const greedy = new bots.GreedyBot();
    greedy.init(local.initMessage(state.game.seat));
    greedy.builds = builds;
    const orders = [];
    greedy.turn(local.turnMessage(6000, 5000), line => {
      if (line.startsWith("D ")) return [];
      orders.push(line);
      return local.push("O " + line);
    });
    const sent = await runner("/games/" + id + "/turns", { revision: state.game.revision, orders, timeMs: 6000, usedMs: 12, bankMs: 5000 });
    assert.equal(sent.status, 200, JSON.stringify(sent.data));
    // The site's engine agrees with the PC's: every order did what it did there.
    assert.equal(sent.data.rejected, 0);
    assert.equal(sent.data.game.botTurn, false);
    // An old revision is refused.
    assert.equal((await runner("/games/" + id + "/turns", { revision: state.game.revision, orders: [] })).status, 409);
    return orders;
  }
  let orders = await botMoves();
  assert.ok(orders.length > 0);
  for (let round = 1; round <= 3; round++) {
    const now = (await call("matches/" + id, ana.token)).data;
    assert.equal(now.game.yourTurn, true);
    assert.deepEqual(now.report.after, now.board.units.filter(u => u[1] === 2));
    assert.deepEqual(now.report.sight[1], now.board.units.filter(u => u[1] === 1 && !u[12]).map(u => u.slice(0, 5)));
    assert.equal((await runner("/games")).data.games[0].botTurn, false);
    // It's the person's turn, so the PC can't move.
    assert.equal((await runner("/games/" + id + "/turns", { revision: now.game.revision, orders: [] })).status, 409);
    const ended = await call("matches/" + id + "/turns", ana.token, { revision: now.game.revision, orders: [] });
    assert.equal(ended.status, 200);
    assert.equal(ended.data.game.yourTurn, false);
    assert.deepEqual(ended.data.report, now.report);
    await botMoves();
  }
  // The bot's turns keep its clock.
  const turns = env.DB.raw.prepare("SELECT data FROM turns WHERE game_id = ? ORDER BY seq").all(id).map(t => JSON.parse(t.data));
  assert.deepEqual([turns[0].player, turns[0].time_ms, turns[0].used_ms, turns[0].bank_ms], [1, 6000, 12, 5000]);

  // Resigning ends it, rates it against the bot's Elo, and shows the replay.
  // A loss against this 1500 bot moves the initial estimate less than a loss to an equal.
  const last = (await call("matches/" + id, ana.token)).data;
  const resigned = await call("matches/" + id + "/resign", ana.token, { revision: last.game.revision });
  assert.equal(resigned.data.game.outcome, "loss");
  assert.deepEqual({ ...env.DB.raw.prepare("SELECT elo_before, elo_after FROM rating_changes WHERE game_id = ?").get(id) },
    { elo_before: 1000, elo_after: 933 });
  assert.deepEqual((await runner("/games")).data.games, []);
  assert.equal((await call("games/" + id + "/replay")).status, 200);
  assert.equal((await runner("/games/" + id)).data.game.outcome, "loss");
  // The bot's page lists it with the games people played against it.
  const page = (await call("arena/bots/gunwale?season=islets-3")).data;
  assert.deepEqual(page.people.map(g => [g.id, g.player, g.outcome, g.rated]), [[id, "Ana", "loss", 1]]);

  // A bot that can't play gives the game up: here an unrated one, where the person moves first.
  const second = (await call("hosted/games", ana.token, { bot: "newbie", seat: 1 })).data;
  assert.equal(second.seat, 1);
  assert.equal((await runner("/games")).data.games[0].botTurn, false);
  const lost = await runner("/games/" + second.id + "/resign", { reason: "crash", message: "the bot exited" });
  assert.equal(lost.status, 200);
  assert.equal(lost.data.game.outcome, "win");
  assert.equal(lost.data.game.result.reason, "crash");
  assert.deepEqual(lost.data.game.result.stderr, ["", "the bot exited"]);
  assert.equal(env.DB.raw.prepare("SELECT COUNT(*) AS n FROM rating_changes WHERE game_id = ?").get(second.id).n, 0);
  assert.equal((await runner("/games/" + second.id + "/resign", { reason: "crash" })).status, 409);

  // Three games at once at most, and none while the PC is off.
  for (let n = 0; n < 3; n++) assert.equal((await call("hosted/games", ana.token, { bot: "gunwale" })).status, 201);
  assert.equal((await call("hosted/games", ana.token, { bot: "gunwale" })).status, 429);
  env.DB.raw.exec("UPDATE hosts SET seen_at = seen_at - 600000");
  assert.equal((await call("hosted")).data.online, false);
  env.DB.raw.exec("UPDATE games SET outcome = 'draw' WHERE hosted_bot IS NOT NULL");
  assert.equal((await call("hosted/games", ana.token, { bot: "gunwale" })).status, 503);
  // A PC that stops says it hosts nothing.
  await runner("", { bots: [] });
  assert.equal((await call("hosted")).data.online, false);
});
