import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "./worker.mjs";
import Engine from "../web/engine.js";
import bots from "../web/bots.js";
import standings from "../web/islets-standings.js";
import builds from "../bench/minute-builds.json" with { type: "json" };
import { againstBot, estimate, prior } from "./rating-model.mjs";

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

async function setup() {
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
  return { env, call, runner, ana };
}

test("games against bots the arena's PC hosts", async () => {
  const { env, call, runner, ana } = await setup();

  // Offline Code bots are listed separately from playable opponents.
  const offline = (await call("hosted")).data;
  assert.deepEqual([offline.online, offline.seenAt, offline.bots], [false, null, []]);
  assert.ok(offline.offlineBots.some(b => b.id === "riptide" && b.league === "minute"));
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
  const updated = { id: "claude-opus-5-5", type: "coding-eval", name: "Claude Opus 5.5", rating: 1420 };
  assert.equal((await call("runner/games", "runner-secret", { league: "fast", players: [updated], games: [] })).status, 200);
  const refreshed = (await call("hosted")).data;
  assert.equal(refreshed.bots.find(b => b.id === updated.id).elo, 1420);
  assert.deepEqual(refreshed.fastEvalRatings, { [updated.id]: 1420 });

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

test("admin queue follows both hosts and only shows outstanding bot turns, oldest first", async () => {
  const { env, call, runner, ana } = await setup();
  const base = "https://bitbath.test/api/admin/";
  const login = await worker.fetch(new Request(base + "session", {
    method: "POST", headers: { Authorization: "Bearer runner-secret" },
  }), env);
  const headers = { Cookie: login.headers.get("Set-Cookie").split(";")[0] };
  const queue = async () => (await worker.fetch(new Request(base + "queue", { headers }), env)).json();
  assert.deepEqual((await queue()).games, []);
  await runner("", { bots: [{ id: "gunwale", label: "Gunwale" }] });
  await runner("/minute", { bots: [{ id: "riptide", build: builds.riptide, threads: 2 }] });
  const fast = (await call("hosted/games", ana.token, { bot: "gunwale", seat: 1 })).data.id;
  const minute = (await call("hosted/games", ana.token, { bot: "riptide", league: "minute", seat: 2, rated: true })).data.id;
  assert.deepEqual((await queue()).games.map(g => g.id), [minute]);
  assert.equal((await call("matches/" + fast + "/turns", ana.token, { revision: 0, orders: [] })).status, 200);
  env.DB.raw.prepare("UPDATE games SET updated_at=updated_at-5000 WHERE id=?").run(minute);
  const active = await queue();
  assert.deepEqual(active.games.map(g => [g.id, g.player, g.bot, g.league, g.status, g.rated]), [
    [minute, "Ana", "riptide", "minute", "online", 1], [fast, "Ana", "gunwale", "fast", "online", 0],
  ]);
  assert.ok(active.now - active.games[0].updatedAt >= 5000);
  // An expired heartbeat and a live host with a different bot both leave the game waiting.
  env.DB.raw.exec("UPDATE hosts SET seen_at=seen_at-600000 WHERE id='pc-minute'");
  await runner("", { bots: [{ id: "other" }] });
  const waiting = await queue();
  assert.deepEqual(waiting.hosts.map(h => [h.league, h.online]), [["minute", false], ["fast", true]]);
  assert.deepEqual(waiting.games.map(g => g.status), ["offline", "unavailable"]);
  await runner("", { bots: [{ id: "gunwale" }] });
  assert.equal((await runner("/games/" + fast + "/turns", { revision: 1, orders: [] })).status, 200);
  assert.deepEqual((await queue()).games.map(g => g.id), [minute]);
  assert.equal((await call("matches/" + minute + "/resign", ana.token, { revision: 0 })).status, 200);
  assert.deepEqual((await queue()).games, []);
});

test("1 Minute advertises each rated Code build independently and refuses offline starts", async () => {
  const { env, call, runner, ana } = await setup();
  const ids = Object.keys(builds).sort();
  const bots = ids.map(id => ({ id, build: builds[id], threads: 2 }));
  const register = env.DB.raw.prepare(`INSERT OR REPLACE INTO league_players (league,bot,type,name,rating)
      VALUES ('minute',?,'code',?,1700)`);
  for (const id of [...ids, "unlisted"]) register.run(id, id.toUpperCase());
  const beat = bots => runner("/minute", { bots });
  const list = async () => (await call("hosted?league=minute")).data;
  const start = bot => call("hosted/games", ana.token, { league: "minute", bot, seat: 1, rated: true });
  assert.deepEqual((await list()).offlineBots.map(b => b.id), ids);
  assert.equal((await start(ids[0])).status, 503);
  assert.equal((await start("unlisted")).status, 404);
  assert.equal((await beat([bots[0], bots[0]])).status, 400);
  assert.equal((await beat([...bots, { id: "unlisted", threads: 2 }])).status, 400);
  assert.equal((await beat([bots[0]])).status, 200);
  assert.deepEqual((await list()).offlineBots.map(b => b.id), ids.slice(1));
  assert.equal((await start(ids[1])).status, 503);
  // A deployment can change a pin while an earlier heartbeat is still fresh.
  env.DB.raw.prepare("UPDATE hosts SET bots=? WHERE id='pc-minute'").run(JSON.stringify([
    { ...bots[0], build: "prior revision" }, bots[1],
  ]));
  assert.deepEqual((await list()).bots.map(b => b.id), [ids[1]]);
  assert.equal((await start(ids[0])).status, 503);
  assert.equal((await beat(bots)).data.hosted, ids.length);
  const all = await list();
  assert.deepEqual(all.bots.map(b => b.id), ids);
  for (const bot of all.bots) {
    assert.deepEqual([bot.label, bot.elo, bot.build, bot.threads], [bot.id.toUpperCase(), 1700, builds[bot.id], 2]);
    const game = await start(bot.id);
    assert.equal(game.status, 201);
    const stored = env.DB.raw.prepare("SELECT hosted_bot, header FROM games WHERE id=?").get(game.data.id);
    const seat = JSON.parse(stored.header).players[1];
    assert.deepEqual([stored.hosted_bot, seat.turn_ms, seat.build], [bot.id, 60000, bot.build]);
    assert.equal((await call("matches/" + game.data.id + "/resign", ana.token, { revision: 0 })).status, 200);
  }
  env.DB.raw.exec("UPDATE hosts SET seen_at=seen_at-600000 WHERE id='pc-minute'");
  assert.deepEqual((await list()).bots, []);
  assert.deepEqual((await list()).offlineBots.map(b => b.id), ids);
  assert.equal((await start(ids[0])).status, 503);
  await beat([]);
  assert.deepEqual((await list()).offlineBots.map(b => b.id), ids);
});

test("rated 1 Minute Riptide uses its league build, clock and Elo independently of Fast", async () => {
  const { env, call, runner, ana } = await setup();
  const minute = (path, body) => runner("/minute" + path, body);
  const bot = { id: "riptide", build: builds.riptide, threads: 2, label: "Fake", elo: 1 };
  for (const change of [{ id: "other" }, { threads: 6 }, { build: "HEAD" }])
    assert.equal((await minute("", { bots: [{ ...bot, ...change }] })).status, 400);
  assert.equal((await minute("", { bots: [bot] })).status, 200);
  await runner("", { bots: [{ id: "gunwale", elo: 1599 }] });
  const offered = async query => (await call("hosted" + query)).data;
  const player = (await offered("?league=minute")).bots[0];
  const rating = () => env.DB.raw.prepare("SELECT rating FROM league_players WHERE league='minute' AND bot='riptide'").get().rating;
  const elo = Math.round(rating());
  assert.deepEqual([player.league, player.label, player.elo, player.kind], ["minute", "Riptide", elo, "code"]);
  assert.deepEqual((await offered("?league=fast")).bots.map(b => b.id), ["gunwale"]);
  assert.equal((await offered("")).bots.length, 2);
  const start = data => call("hosted/games", ana.token, { bot: bot.id, rated: true, ...data });
  assert.equal((await start({ league: "other" })).status, 400);
  assert.equal((await start({ league: "minute", bot: "gunwale" })).status, 404);
  assert.equal((await start({})).status, 404);
  for (let i = 0; i < 3; i++) assert.equal((await start({ bot: "gunwale" })).status, 201);

  // Simulate a rating update after the picker loaded. Snapshot the new
  // database value at game creation and keep it even if the table changes.
  const change = env.DB.raw.prepare("UPDATE league_players SET rating=? WHERE league='minute' AND bot='riptide'");
  change.run(elo + 5);
  const started = await start({ league: "minute", seat: 2, opponentElo: 4000 });
  assert.equal(started.status, 201);
  change.run(elo);
  const { id } = started.data;
  const path = "/games/" + id;
  const match = (await call("matches/" + id, ana.token)).data;
  assert.deepEqual([match.game.source, match.game.league, match.game.seat, match.game.rated],
    ["hosted", "minute", 2, true]);
  assert.equal(match.header.opponentElo, elo + 5);
  assert.equal(match.header.players[0].build, bot.build);
  assert.ok(!JSON.stringify(match).includes("checkpoint"));
  assert.equal((await runner("/games")).data.games.length, 3);
  assert.equal((await runner(path)).status, 404);
  assert.equal((await runner(path + "/resign", {})).status, 404);
  assert.deepEqual((await minute("/games")).data.games.map(g => [g.id, g.league]), [[id, "minute"]]);
  assert.equal((await minute(path)).data.game.league, "minute");
  const turn = { revision: 0, orders: [], timeMs: 60000, usedMs: 173, bankMs: 0 };
  for (const invalid of [{ timeMs: 11000 }, { bankMs: 1 }, { usedMs: 60001 }])
    assert.equal((await minute(path + "/turns", { ...turn, ...invalid })).status, 400);
  assert.equal((await minute(path + "/turns", turn)).status, 200);
  assert.equal((await call("matches/" + id + "/resign", ana.token, { revision: 1 })).status, 200);
  const record = env.DB.raw.prepare("SELECT league, elo_after FROM rating_changes WHERE game_id=?").all(id);
  assert.deepEqual(record.map(r => [r.league, r.elo_after]), [["minute", estimate(againstBot(prior, elo + 5, 0)).elo]]);
  assert.equal(rating(), elo);
  const replay = (await call("games/" + id + "/replay")).data.trim().split("\n").map(JSON.parse);
  assert.deepEqual([replay[0].league, replay[0].opponentElo, replay[2].time_ms, replay[2].bank_ms, replay[2].used_ms],
    ["minute", elo + 5, 60000, 0, 173]);
  const practice = await start({ league: "minute", seat: 1, rated: false });
  assert.equal(practice.status, 201);
  assert.equal((await minute("/games")).data.games[0].rated, false);
  await minute("", { bots: [] });
  assert.equal((await offered("?league=minute")).online, false);
  assert.equal((await offered("?league=fast")).online, true);
  assert.notEqual((await start({ league: "minute" })).status, 201);
});
