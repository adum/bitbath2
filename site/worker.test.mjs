import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "./worker.mjs";
import Engine from "../web/engine.js";
import bots from "../web/bots.js";
import Kit from "../web/kit.js";

// Exercise the Worker's D1 statements and transactions against SQLite.
function localDatabase(withGuests = false) {
  const db = new DatabaseSync(":memory:");
  const migrations = new URL("./drizzle/", import.meta.url);
  for (const file of readdirSync(migrations).filter(n => n.endsWith(".sql")).sort()) {
    db.exec(readFileSync(new URL(file, migrations), "utf8"));
    if (withGuests && file.startsWith("0000")) {
      db.exec("INSERT INTO games VALUES ('old', 'Guest', 'Naval', 'Islets', 1, 1, 2, 3, '{}', NULL, NULL)");
      db.exec("INSERT INTO turns VALUES ('old', 1, 1, '{}')");
    }
  }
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

test("retries, partial games, and replay views preserve one result per match", async () => {
  const env = { DB: localDatabase(true) };
  const url = "https://bitbath.test/api/";
  const get = path => worker.fetch(new Request(url + path), env);
  const score = async () => (await get("scoreboard")).json();
  function post(path, data, token) {
    return worker.fetch(new Request(url + path, { method: "POST",
      headers: token ? { Authorization: "Bearer " + token } : {}, body: JSON.stringify(data) }), env);
  }
  assert.equal((await score()).summary.started, 0);
  assert.equal(env.DB.prepare("SELECT count(*) AS n FROM turns").first().n, 0);
  const details = { name: "Alice", email: " Alice@example.test ", password: "x" };
  const registration = await post("account/register", details);
  assert.equal(registration.status, 201);
  assert.equal(registration.headers.get("Set-Cookie"), null);
  const account = await registration.json();
  const other = await (await post("account/register", { ...details, email: "other@example.test" })).json();
  assert.notEqual(account.user.id, other.user.id);
  assert.equal((await post("account/register", { ...details, email: "alice@example.test" })).status, 409);
  assert.equal((await post("account/login", { ...details, password: "wrong" })).status, 401);
  const login = await post("account/login", { email: "ALICE@example.test", password: "x" });
  assert.equal(login.status, 200);
  const { token } = await login.json();
  assert.notEqual(token, account.token);
  assert.equal((await post("account/logout", {}, account.token)).status, 200);
  const save = (id, records, session = token) => post("games/" + id, records, session);
  const id = crypto.randomUUID(), guest = crypto.randomUUID();
  const header = { type: "header", setup: ["MAP 12 8"], players: [{ name: "A" }, { name: "B" }] };
  const record = (seq, revision, data) => ({ seq, revision, at: 100 + revision, data });
  const start = player => record(0, 1, { player, map: "Micro", opponent: "Smart", seat: 2, header });
  const partial = record(1, 2, { type: "turn", player: 1, round: 1, orders: [] });
  const turn = record(1, 3, { ...partial.data, orders: ["M 3 4"] });
  const end = record(1000000, 5, { type: "result", round: 2, winner: 2 });
  assert.equal((await save(id, [start("Alice")], null)).status, 401);
  assert.equal((await save(id, [start("Alice")], account.token)).status, 401);
  assert.equal((await save(id, [end])).status, 409);
  assert.equal((await save(id, [start("Alice"), turn])).status, 204);
  assert.equal((await save(id, [partial])).status, 204);
  assert.equal((await save(id, [start("Imposter"), end], other.token)).status, 403);
  assert.equal((await save(id, [turn], other.token)).status, 403);
  assert.equal((await save(guest, [start("Imposter")], other.token)).status, 204);
  assert.equal((await score()).summary.started, 2);
  assert.equal((await get("games/" + crypto.randomUUID() + "/replay")).status, 404);
  const unfinished = await get("games/" + id + "/replay");
  assert.equal(unfinished.status, 200);
  const saved = (await unfinished.text()).trim().split("\n").map(JSON.parse);
  assert.deepEqual(saved.map(r => r.type), ["header", "init", "turn"]);
  assert.equal(saved[0].players[1].name, "Alice");
  assert.deepEqual(saved[2].orders, ["M 3 4"]);
  const before = await score();
  assert.equal(before.players.length, 2);
  assert.ok(before.players.every(p => p.name === "Alice" && p.games === 1));
  assert.deepEqual(before.recent, []);
  const opening = await get("games/" + guest + "/replay");
  assert.deepEqual((await opening.text()).trim().split("\n").map(l => JSON.parse(l).type), ["header", "init"]);
  assert.equal((await save(id, [record(2, 4, { ...partial.data, round: 2 })])).status, 204);
  const [visible] = (await score()).recent;
  assert.equal(visible.id, id);
  assert.equal(visible.round, 2);
  assert.equal(visible.seat, 2);
  assert.equal(visible.outcome, null);
  for (let retry = 0; retry < 2; retry++) assert.equal((await save(id, [end])).status, 204);
  const replay = (await (await get("games/" + id + "/replay")).text()).trim().split("\n").map(JSON.parse);
  assert.deepEqual(replay.map(r => r.type), ["header", "init", "turn", "turn", "result"]);
  assert.deepEqual(replay[2].orders, ["M 3 4"]);
  assert.equal((await save(guest, [record(1000000, 2, { ...end.data, round: 1, winner: 1 })], other.token)).status, 204);
  const board = await score();
  assert.deepEqual(board.summary, { started: 2, finished: 2, wins: 1, avgRounds: 1.5 });
  assert.equal(board.players.length, 2);
  assert.deepEqual(board.players[0], { playerId: account.user.id, name: "Alice", games: 1, finished: 1, wins: 1, draws: 0, losses: 0 });
  assert.deepEqual(board.recent.map(r => [r.id, r.outcome]), [[id, "win"]]);
  await save(crypto.randomUUID(), [start("Alice")]);
  assert.deepEqual((await score()).players[0], { playerId: account.user.id, name: "Alice", games: 2, finished: 1, wins: 1, draws: 0, losses: 0 });
  assert.equal(JSON.stringify(await score()).includes("@example.test"), false);
  env.DB.prepare("UPDATE sessions SET expires = 0").all();
  assert.equal((await save(id, [end])).status, 401);
});

test("personal API keys, private games, revisions and full server matches", async () => {
  const module = new WebAssembly.Module(readFileSync(new URL("../dist/server/engine.wasm", import.meta.url)));
  const configs = Object.fromEntries(["micro", "islets"].map(id =>
    [id, readFileSync(new URL("../configs/" + id + ".toml", import.meta.url), "utf8")]));
  const env = { DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID(),
    runtime: { engine: () => new Engine(new WebAssembly.Instance(module).exports), configs, bots } };
  const api = (path, key, data) => worker.fetch(new Request("https://bitbath.test/api/" + path, {
    method: data === undefined ? "GET" : "POST", headers: { Authorization: "Bearer " + key },
    body: data === undefined ? undefined : JSON.stringify(data),
  }), env);
  async function register(name) {
    const { token } = await (await api("account/register", "", { name, email: name + "@example.test", password: "x" })).json();
    const { key } = await (await api("account/key", token)).json();
    return { token, key };
  }
  const { token, key } = await register("Player"), other = await register("Other");
  assert.equal((await (await api("account/key", token)).json()).key, key);
  assert.equal((await api("account/key", key)).status, 401);
  for (const invalid of ["", token, key.slice(0, -2), other.key.split(".")[0] + "." + key.split(".")[1]])
    assert.equal((await api("v1/me", invalid)).status, 401);
  const { account } = await (await api("v1/me", key)).json();
  assert.deepEqual(Object.keys(account).sort(), ["email", "id", "name"]);
  assert.equal(account.email, "player@example.test");
  assert.equal((await (await api("v1/games/current", key)).json()).game, null);
  const start = await api("v1/games", key, { seed: 1001 });
  assert.equal(start.status, 201);
  const { game } = await start.json();
  assert.equal(game.map, "Islets");
  assert.equal(game.rated, true);
  assert.equal((await api("v1/games", key, { rated: "true" })).status, 400);
  assert.ok(game.view.observation.includes("GO"));
  const path = "v1/games/" + game.id, advance = body => api(path + "/turns", key, body);
  assert.equal((await api(path, other.key)).status, 404);
  assert.equal((await api(path + "/turns", other.key, { revision: 0, orders: [] })).status, 404);
  assert.equal((await api("games/" + game.id, token, [{ seq: 1, revision: 99, at: 100,
    data: { type: "turn", round: 50, player: 1, orders: [] } }])).status, 409);
  assert.equal((await advance({ revision: 0, orders: ["M 1 0\nT 2"] })).status, 400);
  const city = game.setup.find(s => /^CITY \d+ -?\d+ \d+ 1$/.test(s)).split(" ")[1];
  const planner = new Kit.Kit();
  planner.world = new Kit.World(["PLAYER 1", ...game.setup]);
  planner.view = Kit.View.fromTurn(planner.world, 1, game.view.observation);
  const scout = planner.view.myUnits().find(u => u.type === "S");
  const dirs = planner.reachable(scout).values().next().value;
  const built = await advance({ revision: 0, orders: ["M " + scout.id + " " + dirs, "B " + city + " I"], endTurn: false });
  assert.equal(built.status, 200);
  const partial = await built.json();
  assert.match(partial.replies[0].reply.at(-1), /^OK/);
  assert.match(partial.replies[1].reply.at(-1), /^OK/);
  assert.equal(partial.game.round, 1);
  assert.ok(partial.game.view.ownUnits.some(u => u.fresh));
  assert.deepEqual((await (await api(path, key)).json()).game, partial.game);
  const concurrent = await Promise.all([advance({ revision: 1, orders: [] }), advance({ revision: 1, orders: ["C 9999"] })]);
  assert.deepEqual(concurrent.map(r => r.status).sort(), [200, 409]);
  const resumed = (await (await api("v1/games/current?source=api", key)).json()).game;
  assert.equal(resumed.round, 2);
  assert.equal(resumed.revision, 2);
  assert.equal(JSON.stringify(resumed).includes("checkpoint"), false);
  const replay = (await (await api("games/" + game.id + "/replay")).text()).trim().split("\n").map(JSON.parse);
  assert.deepEqual(replay.filter(t => t.type === "turn").map(t => t.player), [1, 2, 1]);
  assert.ok(replay[3].orders.length > 0);
  assert.equal((await (await api("scoreboard")).json()).recent[0].id, game.id);
  assert.deepEqual((await (await api("v1/games", other.key)).json()).games, []);
  const browserId = crypto.randomUUID();
  const browserHeader = { type: "header", setup: game.setup, players: [{ name: "Other" }, { name: "Greedy" }] };
  const browserTurn = { type: "turn", round: 1, player: 1, orders: [] };
  assert.equal((await api("games/" + browserId, other.token, [
    { seq: 0, at: Date.now(), revision: 1, data: { header: browserHeader, map: "Islets", opponent: "Greedy", seat: 1 } },
    { seq: 1, at: Date.now(), revision: 1, data: browserTurn },
  ])).status, 204);
  const browserGame = (await (await api("v1/games/current?source=browser", other.key)).json()).game;
  assert.equal(browserGame.id, browserId);
  assert.deepEqual(browserGame.lastTurn, browserTurn);
  assert.equal((await api("v1/games/" + browserId + "/turns", other.key, { revision: 0, orders: [] })).status, 409);

  let micro = (await (await api("v1/games", key, { map: "micro", opponent: "random", seed: 42 })).json()).game;
  assert.equal(micro.rated, true);
  assert.ok(micro.opponentElo < 1000);
  const page = await (await api("v1/games?limit=1", key)).json();
  assert.equal(page.games.length, 1);
  assert.equal(page.nextOffset, 1);
  for (let turn = 0; turn < 80 && !micro.outcome; turn++) {
    const response = await api("v1/games/" + micro.id + "/turns", key, { revision: micro.revision, orders: [] });
    assert.equal(response.status, 200);
    micro = (await response.json()).game;
  }
  assert.ok(micro.outcome);
  assert.equal(micro.ratingChange.before, 1000);
  assert.deepEqual((await (await api("v1/games/" + micro.id, key)).json()).game.ratingChange, micro.ratingChange);
  const myRatings = async () => (await (await api("v1/me", key)).json()).ratings;
  assert.deepEqual(await myRatings(), { micro: { elo: micro.ratingChange.after, games: 1 }, islets: { elo: 1000, games: 0 } });
  assert.equal(micro.view, null);
  assert.equal((await api("v1/games/" + micro.id + "/turns", key, { revision: micro.revision, orders: [] })).status, 409);
  assert.equal((await (await api("v1/games/current", key)).json()).game.id, game.id);
  const finished = (await (await api("games/" + micro.id + "/replay")).text());
  const parsed = Engine.parseReplay(finished);
  const verify = env.runtime.engine();
  const { steps } = verify.load(parsed.header.setup.join("\n"), parsed.script.join("\n"));
  assert.deepEqual(verify.seek(steps).outcome, [micro.result.winner, micro.result.reason]);
  const header = { ...browserHeader, seed: game.seed };
  const metadata = { header, map: "Islets", opponent: "Greedy", seat: 2, rated: true };
  const begin = (id, data) => api("games/" + id, token, [{ seq: 0, at: Date.now(), revision: 1, data }]);
  const end = (id, winner) => api("games/" + id, token, [{ seq: 1000000, at: Date.now(), revision: 2,
    data: { type: "result", winner, round: 5 } }]);
  const ratedId = crypto.randomUUID(), unratedId = crypto.randomUUID();
  assert.equal((await begin(ratedId, { ...metadata, map: "Small" })).status, 400);
  assert.equal((await begin(ratedId, { ...metadata, header: { ...header, setup: [] } })).status, 400);
  assert.equal((await begin(ratedId, metadata)).status, 204);
  assert.equal((await begin(unratedId, { ...metadata, rated: false })).status, 204);
  assert.equal((await begin(unratedId, metadata)).status, 204); // A retry cannot change the choice.
  await end(unratedId, 1);
  assert.deepEqual((await myRatings()).islets, { elo: 1000, games: 0 });
  const win = await end(ratedId, 2);
  assert.equal(win.headers.get("X-Rating-After"), "1016");
  await end(ratedId, 1); // Conflicting and duplicate finishes score once.
  assert.deepEqual((await myRatings()).islets, { elo: 1016, games: 1 });
  const lossId = crypto.randomUUID(), drawId = crypto.randomUUID();
  await begin(lossId, metadata);
  await begin(drawId, metadata);
  await Promise.all([end(lossId, 1), end(drawId, 0)]);
  const standings = (await (await api("scoreboard")).json()).ladders;
  assert.deepEqual(standings.filter(r => r.map === "Micro").map(r => [r.rank, r.elo]), [[1, micro.ratingChange.after]]);
  assert.equal(standings.find(r => r.map === "Islets").games, 3);
  const practice = await api("v1/games", key, { map: "micro", rated: false });
  assert.equal(practice.status, 201);
  const practiceGame = (await practice.json()).game;
  assert.equal(practiceGame.rated, false);
  assert.equal(practiceGame.opponentElo, null);
  const events = env.DB.prepare("SELECT elo_before, elo_after FROM rating_changes WHERE map_name='Islets' ORDER BY id").all().results;
  assert.equal(events[1].elo_before, events[0].elo_after);
  assert.equal(events[2].elo_before, events[1].elo_after);
  const publicPage = await (await api("players/" + account.id, "")).json();
  assert.deepEqual(publicPage.player, { id: account.id, name: "Player" });
  assert.equal(JSON.stringify(publicPage).includes(account.email), false);
  assert.ok(publicPage.active.games.every(g => g.round >= 2));
  const ownPage = await (await api("players/" + account.id, token)).json();
  assert.ok(ownPage.active.games.some(g => g.id === practiceGame.id));
  assert.equal(ownPage.record.finished, 5);
  assert.deepEqual(ownPage.ratings, await myRatings());
  assert.equal((await api("games/" + browserId + "/resume", token, {})).status, 404);
  assert.equal((await api("games/" + ratedId + "/resume", token, {})).status, 409);
  const restore = await (await api("games/" + browserId + "/resume", other.token, {})).json();
  assert.deepEqual(restore.turns, [browserTurn]);
  const record = { seq: 1, revision: restore.lastRevision + 1, at: Date.now(), data: { ...browserTurn, orders: ["C 999"] } };
  const stale = await api("games/" + browserId, other.token, [record]);
  assert.equal((await stale.json()).code, "superseded");
  assert.equal((await api("games/" + browserId, other.token, [{ ...record, writer: restore.writer }])).status, 204);
  const next = await (await api("games/" + browserId + "/resume", other.token, {})).json();
  assert.deepEqual(next.turns[0].orders, ["C 999"]);
  assert.notEqual(next.writer, restore.writer);
  const apiResume = await (await api("games/" + game.id + "/resume", token, {})).json();
  const submit = "games/" + game.id + "/turns", newTurn = { revision: apiResume.revision, orders: [], endTurn: true };
  assert.equal((await api(submit, other.token, newTurn)).status, 404);
  const advanced = await (await api(submit, token, newTurn)).json();
  assert.equal(advanced.game.revision, apiResume.revision + 1);
  assert.equal(advanced.turns.at(-1).turn.player, 1);
  assert.deepEqual((await (await api(path, key)).json()).game, advanced.game);
  await api("account/logout", token, {});
  assert.equal((await api("account/key", token)).status, 401);
  assert.equal((await api("v1/me", key)).status, 200);
});
