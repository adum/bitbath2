import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "./worker.mjs";
import { adminAccountId } from "./auth.mjs";
import { Match } from "./game-runtime.mjs";
import { againstBot, againstHuman, estimate, prior } from "./rating-model.mjs";
import Engine from "../web/engine.js";
import bots from "../web/bots.js";
import ranked from "../web/ranked-maps.js";
import Kit from "../web/kit.js";

const unrated = { elo: 1000, games: 0, deviation: 350, interval: [425, 1575], provisional: true };

test("uncertainty shrinks with evidence, then leaves room for a change in skill", () => {
  let p = prior;
  for (let i = 0; i < 100; i++) p = againstBot(p, 1000, 0.5);
  assert.deepEqual(estimate(p), { elo: 1000, deviation: 80, interval: [870, 1130] });
  const established = estimate(againstBot(p, 1000, 1)).elo;
  assert.ok(established > 1010 && established < 1020);
  const [winner, loser] = againstHuman(prior, p, 1).map(estimate);
  assert.ok(winner.elo > 1200 && winner.elo < 1213);
  assert.ok(loser.elo > 2000 - established && loser.elo < 1000);
  assert.deepEqual(againstHuman(p, prior, 0).map(estimate), [loser, winner]);
});

test("human invitations, private turns and two-sided map ratings", async () => {
  const module = new WebAssembly.Module(readFileSync(new URL("../dist/server/engine.wasm", import.meta.url)));
  const configs = Object.fromEntries(["micro","islets"].map(map => [map,readFileSync(new URL("../configs/"+map+".toml",import.meta.url),"utf8")]));
  const env={DB:localDatabase(),BITBATH_KEY_SECRET:crypto.randomUUID(),runtime:{engine:()=>new Engine(new WebAssembly.Instance(module).exports),configs,bots}};
  const req=(path,token,body)=>worker.fetch(new Request("https://game.test/api/"+path,{method:body===undefined?"GET":"POST",
    headers:{"Authorization":"Bearer "+token},body:JSON.stringify(body)}),env);
  const register=async name=>(await req("account/register","",{name,email:name+"@example.test",password:"x"})).json();
  const leaderboard=async map=>(await (await req("leaderboard/accounts?map="+map)).json()).accounts;
  const alice=await register("Alice"), bob=await register("Bob"), third=await register("Cora");
  assert.deepEqual(await leaderboard("micro"),[]);
  assert.equal((await req("leaderboard/accounts?map=unknown")).status,400);
  const invite=async (rated,map)=> (await req("challenges",alice.token,{recipient:bob.user.id,map,rated})).json();
  const action=(id,verb,who)=>req("challenges/"+id+"/"+verb,who.token,{});
  assert.equal((await req("challenges","")).status,401);
  assert.equal((await req("challenges",alice.token,{recipient:alice.user.id})).status,400);
  assert.deepEqual((await (await req("challenges/players?q=bo",alice.token)).json()).players,[{id:bob.user.id,name:"Bob"}]);
  let {id}=await invite(true,"micro");
  assert.equal((await action(id,"accept",third)).status,409);
  assert.equal((await action(id,"accept",alice)).status,409);
  assert.equal((await action(id,"cancel",bob)).status,409);
  assert.equal((await action(id,"decline",bob)).status,200);
  assert.equal((await action(id,"accept",bob)).status,409);
  ({id}=await invite(true,"micro"));
  assert.equal((await action(id,"cancel",alice)).status,200);
  for(const rated of [true,false]){
    ({id}=await invite(rated,"micro"));
    assert.equal((await req("challenges",alice.token,{recipient:bob.user.id,map:"micro",rated})).status,409);
    // An invitation counts only for the player who has to answer it.
    const count=async who=>(await req("challenges/count",who.token)).json();
    assert.deepEqual(await count(bob),{awaiting:1,playing:0,yourTurn:0,unfinished:0});
    assert.deepEqual(await count(alice),{awaiting:0,playing:0,yourTurn:0,unfinished:0});
    const accepted=await Promise.all([action(id,"accept",bob),action(id,"accept",bob)]);
    assert.ok(accepted.every(r=>r.status===200));
    const path="matches/"+id, turn=(who,revision,orders=[],endTurn=true)=>req(path+"/turns",who.token,{revision,orders,endTurn});
    const start=await (await req(path,alice.token)).json();
    const [first,second]=start.game.seat===1?[alice,bob]:[bob,alice];
    const initial=await (await req(path,first.token)).json();
    assert.equal(initial.report,null);
    if (rated) assert.deepEqual(await leaderboard("micro"),[]);
    assert.ok(initial.board.units.every(u=>u[1]===1 || +initial.board.vis[new Kit.World(initial.header.setup).index([u[3],u[4]])]===1));
    assert.ok(!JSON.stringify(initial).includes("checkpoint"));
    for(const p of [first,second]){
      const profile=await (await req("players/"+p.user.id,p.token)).json();
      assert.equal(profile.active.games[0].id,id);
      assert.equal(profile.active.games[0].yourTurn,p===first?1:0);
      assert.equal((await (await req("challenges",p.token)).json()).games[0].id,id);
      // Accepted, it counts as a game in progress for both players alike.
      assert.deepEqual(await count(p),{awaiting:0,playing:1,yourTurn:p===first?1:0,unfinished:0});
      const {games}=await (await req("account/games",p.token)).json();
      assert.deepEqual(games.map(g=>[g.id,g.multiplayer,g.yourTurn,g.opponentId]),[[id,true,p===first,(p===first?second:first).user.id]]);
      assert.equal((await req("games/"+id+"/resume",p.token,{})).status,404);
      const {key}=await (await req("account/key",p.token)).json();
      assert.equal((await (await req("v1/games/"+id,key)).json()).game.seat,p===first?1:2);
      assert.equal((await (await req("v1/games/current?source=human",key)).json()).game.id,id);
    }
    assert.equal((await req("games/"+id+"/replay")).status,404);
    assert.equal((await req(path,third.token)).status,404);
    assert.equal((await turn(second,0)).status,409);
    assert.equal((await req(path+"?since=0",second.token)).status,204);
    const c=initial.board.cities.findIndex(city=>city[0]===1);
    const build=await (await turn(first,0,["B "+c+" I"],false)).json();
    assert.equal(build.game.yourTurn,true);assert.equal(build.replies.length,1);
    const races=await Promise.all([turn(first,1),turn(first,1)]);
    assert.deepEqual(races.map(r=>r.status).sort(),[200,409]);
    const handoff=await (await req(path,second.token)).json();
    assert.equal(handoff.game.yourTurn,true);assert.equal(handoff.board.player,2);
    const visible = (board,seat) => board.units.filter(u=>u[1]!==seat && !u[12]).map(u=>u.slice(0,5));
    assert.deepEqual(handoff.report.after,handoff.board.units.filter(u=>u[1]===2));
    assert.ok(handoff.report.before.length && handoff.report.before.every(u=>u[1]===2));
    assert.deepEqual(handoff.report.sight[1],visible(handoff.board,2));
    assert.deepEqual(handoff.report.logs,[]);
    assert.equal((await (await req(path,first.token)).json()).report,null);
    assert.equal((await turn(second,2)).status,200);
    const back=await (await req(path,first.token)).json();
    assert.equal(back.game.round,2);
    assert.deepEqual(back.report.before,build.board.units.filter(u=>u[1]===1));
    assert.deepEqual(back.report.sight[1],visible(back.board,1));
    assert.deepEqual((await (await req(path,second.token)).json()).report,handoff.report);
    const after=await (await req(path+"/resign",second.token,{revision:3})).json();
    assert.equal(after.game.outcome,"loss");
    const rows=await leaderboard("micro");
    assert.equal(rows.length,2);
    assert.ok(rows.every(row=>row.games===1));
    if (rated) {
      assert.deepEqual(rows,[
        {id:first.user.id,name:first.user.name,rating:1168,games:1,wins:1,deviation:307,interval:[670,1680],provisional:true},
        {id:second.user.id,name:second.user.name,rating:832,games:1,wins:0,deviation:307,interval:[320,1330],provisional:true},
      ]);
    }
    assert.equal((await req(path+"/resign",second.token,{revision:3})).status,409);
    const replay=(await (await req("games/"+id+"/replay")).text()).trim().split("\n").map(JSON.parse);
    assert.equal(replay.at(-1).winner,1);
    assert.deepEqual(replay.filter(t=>t.type==="turn").map(t=>t.player),[1,2,1]);
    for(const p of [first,second]){
      const profile=await (await req("players/"+p.user.id,p.token)).json();
      assert.equal(profile.active.games.length,0);
      assert.equal(profile.finished.games.find(g=>g.id===id).outcome,p===first?"win":"loss");
      assert.equal(profile.ratings.micro.games,1);assert.equal(profile.ratings.islets.games,0);
      if(rated) assert.equal(profile.ratings.micro.elo,p===first?1168:832);
      const { elo, interval: [low, high] } = profile.ratings.micro;
      assert.deepEqual(profile.ratingHistory.micro.map(({ at, ...point }) => point), [{ elo, low, high }]);
    }
  }
  const board=await (await req("scoreboard")).json();
  assert.equal(board.summary.finished,2);assert.equal(board.players.length,2);
  assert.equal(board.recent.length,2);assert.equal(board.ladders.length,2);
  ({id}=await invite(true,"islets"));
  assert.deepEqual(await leaderboard("islets"),[]);
  await action(id,"accept",bob);
  const draw=(who,revision,decision)=>req("matches/"+id+"/draw",who.token,{revision,decision});
  assert.equal((await draw(alice,0,"offer")).status,200);
  assert.equal((await draw(alice,1,"accept")).status,409);
  assert.equal((await draw(bob,1,"decline")).status,200);
  assert.equal((await draw(bob,2,"offer")).status,200);
  assert.equal((await draw(bob,3,"withdraw")).status,200);
  assert.equal((await draw(alice,4,"offer")).status,200);
  assert.equal((await (await draw(bob,5,"accept")).json()).game.outcome,"draw");
  const drawn=await leaderboard("islets");
  assert.equal(drawn.length,2);
  assert.ok(drawn.every(row=>row.rating===1000 && row.games===1 && row.wins===0));
  for (const p of [alice,bob]) {
    const profile=await (await req("players/"+p.user.id,p.token)).json();
    assert.deepEqual(profile.ratings.islets,{elo:1000,games:1,deviation:298,interval:[510,1490],provisional:true});
  }
  const minute = {recipient:bob.user.id,league:"minute",map:"islets",rated:true};
  assert.equal((await req("challenges",alice.token,{...minute,map:"micro"})).status,400);
  const slow = await (await req("challenges",alice.token,minute)).json();
  assert.equal((await action(slow.id,"accept",bob)).status,200);
  const match = "matches/"+slow.id;
  const opened = await (await req(match,alice.token)).json();
  assert.equal(opened.game.league,"minute");
  assert.equal(opened.header.league,"minute");
  assert.equal((await req(match+"/resign",alice.token,{revision:0})).status,200);
  const standings = await leaderboard("islets&league=minute");
  assert.equal(standings.length,2);
  assert.equal(standings[0].id,bob.user.id);
  assert.equal(standings[0].rating,1168);
  assert.deepEqual(await leaderboard("islets"),drawn);
  configs.micro += "\nround_limit = 1";
  ({id}=await invite(false,"micro"));
  await action(id,"accept",bob);
  const first=(await (await req("matches/"+id,alice.token)).json()).game.yourTurn ? alice : bob;
  for (const [i,p] of [first,first===alice?bob:alice].entries()) {
    const data=await (await req("matches/"+id+"/turns",p.token,{revision:i,orders:[]})).json();
    if (i===1) assert.equal(data.game.status,"finished");
  }
});


test("a private report contains only committed hits, even across restores and undo", () => {
  const module = new WebAssembly.Module(readFileSync(new URL("../dist/server/engine.wasm", import.meta.url)));
  const configs = {micro: readFileSync(new URL("../configs/micro.toml", import.meta.url), "utf8")};
  const runtime = {engine: () => new Engine(new WebAssembly.Instance(module).exports), configs, bots};
  let match = new Match(runtime);
  const header = match.start("micro", null, 42, "Alpha", "Bravo");
  const restore = state => {
    match = new Match(runtime);
    match.restore(header, JSON.parse(state));
  };
  for (const move of ["M 1 34", "M 4 1", "M 1 3", "M 4 2", "M 1 3", "M 4 2"]) {
    match.play([move], true);
    restore(match.snapshot());
  }
  match.play([], true);
  const ready = JSON.parse(match.snapshot());
  delete ready.waiting; // A saved game from before the recap was added.
  restore(JSON.stringify(ready));
  match.play(["A 4 1"], false, true);
  assert.deepEqual(match.state.reports[1], ready.reports[1]);
  const pending = match.snapshot();
  restore(pending);
  assert.ok(match.undo(1));
  match.play([], true);
  assert.deepEqual(match.state.reports[1].logs, []);
  restore(pending);
  match.play([], true);
  const report = match.state.reports[1];
  assert.deepEqual(report.logs, [["HIT","4","I","2","3","1","67","78"]]);
  assert.equal(report.before.find(u=>u[0]===1)[5], 100);
  assert.equal(report.after.find(u=>u[0]===1)[5], 67);
});

test("a capture and a build stay distinct through a mid-turn reload and undo", () => {
  const module = new WebAssembly.Module(readFileSync(new URL("../dist/server/engine.wasm", import.meta.url)));
  const configs = {micro: readFileSync(new URL("../configs/micro.toml", import.meta.url), "utf8")};
  const runtime = {engine: () => new Engine(new WebAssembly.Instance(module).exports), configs, bots};
  const match = new Match(runtime);
  const header = match.start("micro", null, 42, "Alpha", "Bravo");
  for (let i = 0; i < 2; i++) {
    match.play(["M 1 5", "M 2 5"], true);
    match.play([], true);
  }
  match.play(["M 1 5", "M 2 5", "C 1"], false);
  match.snapshot();
  const orders = ["C 2", "B 0 I"];
  assert.deepEqual(match.play(orders, false, true).map(r => r.reply.at(-1)), ["OK captured", "OK 7"]);
  const saved = JSON.parse(match.snapshot());
  for (const legacy of [false, true]) {
    const state = structuredClone(saved);
    if (legacy) delete state.ownedAtStart;
    const resumed = new Match(runtime);
    resumed.restore(header, state);
    const cities = resumed.engine.seek(0).cities;
    assert.deepEqual(cities[0], cities[3]); // Same owner, progress and used flag.
    assert.equal(resumed.state.ownedAtStart[0], true);
    assert.equal(resumed.state.ownedAtStart[3], false);
    assert.ok(resumed.undo(2));
    assert.equal(resumed.engine.seek(resumed.steps).cities[3][0], 0);
    resumed.play(orders, true);
    resumed.play([], true);
    assert.equal(resumed.state.ownedAtStart[3], true);
    assert.equal(resumed.engine.seek(resumed.steps).cities[3][3], 0);
  }
  // A rejected build in a captured city must never count as a purchase.
  match.play(["B 3 I"], false);
  const rejected = JSON.parse(match.snapshot());
  assert.equal(rejected.ownedAtStart[3], false);
  delete rejected.ownedAtStart;
  const legacy = new Match(runtime);
  legacy.restore(header, rejected);
  assert.equal(legacy.state.ownedAtStart[3], null);
});

test("only the active browser seat can undo its own non-revealing orders", async () => {
  const module = new WebAssembly.Module(readFileSync(new URL("../dist/server/engine.wasm", import.meta.url)));
  const configs = {micro: readFileSync(new URL("../configs/micro.toml", import.meta.url), "utf8")};
  const env = {DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID(),
    runtime: {engine: () => new Engine(new WebAssembly.Instance(module).exports), configs, bots}};
  const req = (path, token, body) => worker.fetch(new Request("https://game.test/api/" + path, {
    method: body === undefined ? "GET" : "POST", headers: {Authorization: "Bearer " + token},
    body: JSON.stringify(body),
  }), env);
  const register = async name => (await req("account/register", "", {name, email:name+"@example.test", password:"x"})).json();
  const a = await register("Alpha"), b = await register("Bravo");
  const {id} = await (await req("challenges", a.token, {recipient:b.user.id, map:"micro", rated:false})).json();
  await req("challenges/" + id + "/accept", b.token, {});
  const path = "matches/" + id;
  const get = async who => (await req(path, who.token)).json();
  const [first, second] = (await get(a)).game.yourTurn ? [a, b] : [b, a];
  const before = await get(first), other = await get(second);
  assert.deepEqual(before.board.ownedAtStart, before.board.cities.map(c => c[0] === 1));
  assert.equal(other.board.ownedAtStart, undefined);
  const city = before.board.cities.findIndex(c => c[0] === 1);
  const move = await (await req(path+"/turns", first.token,
    {revision:0, orders:["B "+city+" I"], endTurn:false, manual:true})).json();
  assert.equal(move.board.units.length, before.board.units.length + 1);
  assert.deepEqual(move.board.ownedAtStart, before.board.ownedAtStart);
  assert.deepEqual((await get(second)).board, other.board);
  const undo = (who, revision, count=1) => req(path+"/undo", who.token, {revision, count});
  assert.equal((await undo(second, 1)).status, 409);
  assert.equal((await undo(first, 0)).status, 409);
  assert.equal((await undo(first, 1, 2)).status, 409);
  const restored = await (await undo(first, 1)).json();
  assert.deepEqual(restored.board, before.board);
  assert.equal(restored.game.revision, 2);
  assert.ok(!JSON.stringify(restored).includes("checkpoint"));
  await req(path+"/turns", first.token, {revision:2, orders:["B "+city+" I"], endTurn:true, manual:true});
  assert.equal((await undo(first, 3)).status, 409);
  assert.equal((await undo(second, 3)).status, 409);

  // Resume an API game in Play. The API key itself never receives undo,
  // and a client flag on API orders cannot make them reversible.
  const {key} = await (await req("account/key", a.token)).json();
  const {game} = await (await req("v1/games", key, {map:"micro", seed:42, rated:false})).json();
  const url = "games/" + game.id;
  const order = (revision, line, api = false) => req((api ? "v1/" : "") + url + "/turns", api ? key : a.token,
    {revision, orders:[line], endTurn:false, manual:true});
  const back = (revision, count = 1) => req(url+"/undo", a.token, {revision, count});
  const one = await (await order(0, "B 0 I")).json();
  await order(1, "M 1 3");
  assert.equal((await req("v1/"+url+"/undo", key, {revision:2, count:1})).status, 404);
  const partial = await (await back(2)).json();
  assert.deepEqual(partial.game.view, one.game.view);
  assert.deepEqual(partial.turns[0].turn.orders, ["B 0 I"]);
  const scout = await (await order(3, "M 3 0")).json();
  assert.equal(scout.replies[0].reply.length, 1); // Empty terrain, no SEE.
  assert.equal((await back(4)).status, 409);
  await order(4, "M 1 3");
  await order(5, "M 2 3");
  assert.equal((await back(6, 3)).status, 409);
  const group = await (await back(6, 2)).json();
  assert.deepEqual(group.game.view, scout.game.view);
  assert.deepEqual((await (await req(url+"/resume", a.token, {})).json()).turns[0].orders, ["B 0 I", "M 3 0"]);
  assert.equal((await order(7, "M 1 3", true)).status, 200);
  assert.equal((await back(8)).status, 409);
});

// Exercise the Worker's D1 statements and transactions against SQLite.
function localDatabase(withGuests = false, wanted = () => true) {
  const db = new DatabaseSync(":memory:");
  const migrations = new URL("./drizzle/", import.meta.url);
  for (const file of readdirSync(migrations).filter(n => n.endsWith(".sql")).sort().filter(wanted)) {
    db.exec(readFileSync(new URL(file, migrations), "utf8"));
    if (withGuests && file.startsWith("0000")) {
      db.exec("INSERT INTO games VALUES ('old', 'Guest', 'Naval', 'Islets', 1, 1, 2, 3, '{}', NULL, NULL)");
      db.exec("INSERT INTO turns VALUES ('old', 1, 1, '{}')");
    }
  }
  return {
    exec(sql) { db.exec(sql); },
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

test("only the designated account's active browser session can change eval matchmaking", async () => {
  const env = { DB: localDatabase(), BITBATH_ADMIN_TOKEN: "admin-secret", BITBATH_KEY_SECRET: "key-secret" };
  const call = (path, headers, body) => worker.fetch(new Request("https://game.test/api/" + path, {
    method: "POST", headers, body: JSON.stringify(body),
  }), env);
  const bot = "gemini-4-carbon-agy-hand", change = { bot, effort: "medium", disabled: false };
  env.DB.exec(`INSERT INTO league_players(league, bot, name, type, rating)
    VALUES ('minute', '${bot}', 'Carbon', 'reasoning-eval', 574)`);
  const signup = await call("account/register", {}, { name: "Adum", email: "player@example.test", password: "demo" });
  const ordinary = { Authorization: "Bearer " + (await signup.json()).token };
  const login = await call("admin/session", { Authorization: "Bearer admin-secret" }, {});
  const viewer = { Cookie: login.headers.get("Set-Cookie").split(";")[0] };
  for (const headers of [{}, ordinary, viewer])
    assert.equal((await call("admin/autoplay", headers, change)).status, 403);
  env.DB.exec(`DELETE FROM sessions; UPDATE accounts SET id='${adminAccountId}' WHERE name='Adum';`);
  const session = await call("account/login", {}, { login: "Adum", password: "demo" });
  const admin = { Authorization: "Bearer " + (await session.json()).token };
  assert.equal((await call("admin/autoplay", { ...admin, Origin: "https://elsewhere.test" }, change)).status, 403);
  for (const invalid of [{ effort: "xhigh" }, { effort: null }, { disabled: 0 }])
    assert.equal((await call("admin/autoplay", admin, { ...change, ...invalid })).status, 400);
  assert.equal((await call("admin/autoplay", admin, { bot: "naval", disabled: true })).status, 404);
  const board = async () => (await (await worker.fetch(new Request(
    "https://game.test/api/arena/standings?league=minute"), env)).json()).players.find(p => p.id === bot);
  assert.equal((await board()).disabled, true);
  for (const disabled of [false, true]) {
    assert.equal((await call("admin/autoplay", admin, { ...change, disabled })).status, 200);
    const row = await board();
    assert.deepEqual([row.rating, row.disabled, row.autoplayEffort], [574, disabled, "medium"]);
  }
  env.DB.exec("UPDATE sessions SET expires=1");
  assert.equal((await call("admin/autoplay", admin, change)).status, 403);
});

test("only the designated account's active browser session can inspect private games", async () => {
  const env = { DB: localDatabase(), BITBATH_ADMIN_TOKEN: "admin-secret", BITBATH_KEY_SECRET: "key-secret" };
  const call = (path, token, body) => worker.fetch(new Request("https://game.test/api/" + path, {
    method: body ? "POST" : "GET", headers: token ? { Authorization: "Bearer " + token } : {},
    body: body && JSON.stringify(body),
  }), env);
  const credentials = { name: "adum", email: "player@example.test", password: "demo" };
  const other = await (await call("account/register", null, { ...credentials, admin: true })).json();
  assert.ok(!other.user.admin);
  assert.equal((await call("admin/queue", other.token)).status, 401);

  // Keep the name and password, but give the fixture the real admin account ID.
  const game = crypto.randomUUID();
  env.DB.exec(`DELETE FROM sessions;
    UPDATE accounts SET id='${adminAccountId}' WHERE name='adum';
    INSERT INTO games(id,account_id,player_name,opponent,map_name,human_seat,started_at,updated_at,round,hosted_bot,active_seat,header)
      VALUES ('${game}','${adminAccountId}','adum','Riptide','Islets',2,1,1,1,'riptide',1,'{"type":"header"}');`);
  const login = async () => (await call("account/login", null, { login: "Adum", password: credentials.password })).json();
  const { user, token } = await login();
  assert.equal(user.admin, true);
  assert.equal((await (await call("account/me", token)).json()).user.admin, true);
  const queue = await call("admin/queue", token);
  assert.equal(queue.status, 200);
  assert.equal(queue.headers.get("Set-Cookie"), null);
  assert.deepEqual((await queue.json()).games.map(g => g.id), [game]);
  assert.equal((await call("admin/games", token)).status, 200);
  const replay = "admin/games/" + game + "/replay";
  assert.equal((await call(replay, token)).status, 200);
  assert.equal((await call("games/" + game + "/replay", token)).status, 404);
  assert.equal((await call("admin/queue", token, {})).status, 405);
  const { key } = await (await call("account/key", token)).json();
  assert.ok(key);
  assert.equal((await call("admin/queue", key)).status, 401);
  assert.equal((await call("account/logout", token, {})).status, 200);
  for (const path of ["admin/queue", "admin/games", replay]) assert.equal((await call(path, token)).status, 401);
  const second = await login();
  env.DB.exec("UPDATE sessions SET expires=1");
  assert.equal((await call("admin/queue", second.token)).status, 401);
});

test("admin token access is separate from ordinary player sessions and can inspect either seat without taking over", async () => {
  const db = localDatabase(), env = { DB: db, BITBATH_RUNNER_TOKEN: "runner-secret" };
  const [human, hosted, browser, api, done] = Array.from({ length: 5 }, () => crypto.randomUUID());
  db.exec(`INSERT INTO accounts (id,name,email,password_hash)
      VALUES ('a','Alice','a@example.test','x'),('b','Bob','b@example.test','x');
    INSERT INTO games (id,account_id,player_name,second_account_id,opponent,map_name,human_seat,started_at,
      updated_at,round,opponent_elo,hosted_bot,active_seat,api_revision,outcome,header,api_state,api_write_id) VALUES
      ('${human}','a','Alice','b','Bob','Micro',1,1,5,2,1000,NULL,2,1,NULL,'{"type":"header"}','private','writer'),
      ('${hosted}','b','Bob',NULL,'Guest','Islets',2,1,4,1,NULL,'guest',1,0,NULL,'{"type":"header"}','private','writer'),
      ('${browser}','a','Alice',NULL,'Naval','Islets',2,1,3,0,1000,NULL,NULL,NULL,NULL,'{"type":"header"}',NULL,'writer'),
      ('${api}','a','Alice',NULL,'Greedy','Micro',1,1,2,1,1000,NULL,NULL,0,NULL,'{"type":"header"}','private','writer'),
      ('${done}','a','Alice',NULL,'Greedy','Micro',1,1,6,3,NULL,NULL,NULL,NULL,'win','{"type":"header"}',NULL,NULL);
    INSERT INTO turns VALUES ('${human}',2,2,'{"type":"turn","player":2,"orders":[]}'),
      ('${human}',1,1,'{"type":"turn","player":1,"orders":["C 1"]}');`);
  const request = (path, headers = {}, method = "GET") =>
    worker.fetch(new Request("https://game.test/api/" + path, { method, headers }), env);
  const signIn = token => request("admin/session", { Authorization: "Bearer " + token }, "POST");
  const before = () => db.prepare("SELECT * FROM games ORDER BY id").all().results;
  const original = before();
  assert.equal((await request("admin/games")).status, 401);
  assert.equal((await request("admin/queue")).status, 401);
  assert.equal((await request("admin/queue", { Authorization: "Bearer runner-secret" })).status, 401);
  assert.equal((await signIn("wrong")).status, 401);
  assert.equal((await request("admin/games?token=runner-secret")).status, 401);
  assert.equal((await request("admin/session", { Origin: "https://elsewhere.test" }, "POST")).status, 403);
  const player = await worker.fetch(new Request("https://game.test/api/account/register", {
    method: "POST", body: JSON.stringify({ name: "Player", email: "player@example.test", password: "x" }),
  }), env);
  const user = { Authorization: "Bearer " + (await player.json()).token };
  assert.equal((await request("admin/games", user)).status, 401);
  assert.equal((await request("admin/queue", user)).status, 401);
  assert.equal((await request("admin/games/" + human + "/replay", user)).status, 401);
  const login = await signIn("runner-secret");
  assert.equal(login.status, 200);
  const cookie = login.headers.get("Set-Cookie");
  for (const flag of ["HttpOnly", "Secure", "SameSite=Strict", "Path=/api/admin/", "Max-Age=3600"]) assert.ok(cookie.includes(flag));
  assert.ok(!cookie.includes("runner-secret"));
  const admin = { Cookie: cookie.split(";")[0] };
  const get = path => request("admin/" + path, admin);
  const response = await get("games");
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  const data = await response.json();
  assert.ok(data.sessionMs > 0 && data.sessionMs <= 3600000);
  assert.equal(data.total, 4);
  assert.equal(data.waiting, 1);
  assert.equal((await (await get("games?player=a")).json()).waiting, 1);
  const queue = await get("queue");
  assert.equal(queue.headers.get("Cache-Control"), "no-store");
  const pending = await queue.json();
  assert.ok(pending.sessionMs > 0 && pending.sessionMs <= 3600000);
  assert.deepEqual(pending.games.map(g => [g.id, g.status]), [[hosted, "offline"]]);
  assert.doesNotMatch(JSON.stringify(pending), /private|writer|@example|runner-secret|header|api_state/);
  assert.equal((await request("admin/queue", admin, "POST")).status, 405);
  assert.equal((await request("admin/queue", { ...admin, Origin: "https://elsewhere.test" })).status, 403);
  assert.deepEqual(data.games.map(g => g.source), ["Human", "Hosted", "Browser", "API"]);
  assert.deepEqual(data.players.map(p => [p.name, p.games]), [["Alice", 3], ["Bob", 2]]);
  assert.doesNotMatch(JSON.stringify(data), /private|writer|@example|runner-secret/);
  assert.deepEqual((await (await get("games?player=b&order=oldest")).json()).games.map(g => g.id), [hosted, human]);
  assert.deepEqual((await (await get("games?player=b&rating=rated")).json()).games.map(g => g.id), [human]);
  assert.deepEqual((await (await get("games?rating=unrated")).json()).games.map(g => g.id), [hosted]);
  assert.deepEqual((await (await get("games?offset=3")).json()).games.map(g => g.id), [api]);
  assert.equal((await get("games?offset=-1")).status, 400);
  assert.equal((await request("admin/games/" + human + "/resume", admin, "POST")).status, 405);
  assert.equal((await request("games/" + browser + "/resume", admin, "POST")).status, 401);
  for (const id of [human, hosted]) {
    assert.equal((await request("games/" + id + "/replay", admin)).status, 404);
    const replay = await get("games/" + id + "/replay");
    assert.equal(replay.status, 200);
    assert.equal(replay.headers.get("Cache-Control"), "no-store");
    const text = await replay.text();
    assert.doesNotMatch(text, /private|writer/);
    if (id === human) assert.deepEqual(Engine.parseReplay(text).script, ["T 1","O C 1","T 2"]);
  }
  assert.equal((await get("games/" + done + "/replay")).status, 404);
  assert.deepEqual(before(), original);
  assert.equal((await request("admin/games", { Cookie: admin.Cookie.replace(/=\d+/, "=1000000000000") })).status, 401);
  assert.equal((await request("admin/games", { Cookie: admin.Cookie.slice(0, -3) + "xyz" })).status, 401);
  const logout = await request("admin/session", admin, "DELETE");
  assert.match(logout.headers.get("Set-Cookie"), /Max-Age=0/);
  env.BITBATH_ADMIN_TOKEN = "separate-secret";
  assert.equal((await get("games")).status, 401);
  assert.equal((await get("queue")).status, 401);
  assert.equal((await signIn("runner-secret")).status, 401);
  assert.equal((await signIn("separate-secret")).status, 200);
  delete env.BITBATH_ADMIN_TOKEN;
  delete env.BITBATH_RUNNER_TOKEN;
  assert.equal((await signIn("undefined")).status, 503);
  assert.equal((await get("games")).status, 503);
  assert.equal((await get("queue")).status, 503);
});

test("upgrade replays settled games once, in ledger order, on independent ladders", async () => {
  const db = localDatabase(false, file => file < "0010");
  db.exec(`INSERT INTO accounts (id,name,email,password_hash)
    VALUES ('a','A','a@example.test','x'),('b','B','b@example.test','x');
    INSERT INTO games (id,account_id,opponent,map_name,human_seat,started_at,updated_at,header,outcome,opponent_elo)
    VALUES ('open','a','Bot','Micro',1,1,2,'{}',NULL,1500),('practice','b','Bot','Islets',1,1,2,'{}','loss',NULL);`);
  // The same opponents and outcomes as the first two live players. Deliberately
  // reverse the timestamps to make sure they never choose the settlement order.
  const wins = [
    ["a", "Islets", 1270], ["b", "Islets", 1000], ["a", "Micro", 1000], ["a", "Islets", 1843],
    ["a", "Micro", 1952], ["b", "Islets", 1726], ["a", "Islets", 1843],
  ];
  for (const [i, [account, map, elo]] of wins.entries()) {
    db.prepare(`INSERT INTO games (id,account_id,opponent,map_name,human_seat,started_at,updated_at,header,outcome,opponent_elo)
      VALUES (?,?,'Bot',?,2,1,?,'{}','win',?)`).bind(String(i), account, map, 10 - i, elo).all();
    db.prepare(`INSERT INTO rating_changes (game_id,account_id,map_name,elo_before,elo_after)
      VALUES (?,?,?,1000,1016)`).bind(String(i), account, map).all();
  }
  const games = () => db.prepare("SELECT * FROM games ORDER BY id").all().results
    .map(game => ({ league: "fast", ...game }));
  const original = games();
  db.exec(readFileSync(new URL("./drizzle/0010_bayesian_ratings.sql", import.meta.url), "utf8"));
  db.exec(readFileSync(new URL("./drizzle/0011_leagues.sql", import.meta.url), "utf8"));
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM games WHERE league != 'fast'").first().n, 0);
  const read = async () => (await worker.fetch(new Request("https://game.test/api/scoreboard"), { DB: db })).json();
  const [one, two] = await Promise.all([read(), read()]);
  assert.deepEqual(one, two);
  assert.deepEqual(one, await read());
  assert.deepEqual(games(), original);
  assert.deepEqual(one.ladders.map(r => [r.playerId, r.map, r.elo, r.games, r.deviation, r.interval, r.provisional]), [
    ["a", "Islets", 1810, 3, 209, [1470, 2155], true],
    ["b", "Islets", 1542, 2, 253, [1125, 1960], true],
    ["a", "Micro", 1612, 2, 269, [1165, 2050], true],
  ]);
  const ledger = db.prepare("SELECT * FROM rating_changes ORDER BY id").all().results;
  assert.equal(ledger.length, 7);
  assert.equal(ledger.filter(r => r.posterior).length, 3);
  assert.deepEqual(ledger.filter(r => r.account_id === "a" && r.map_name === "Islets")
    .map(r => [r.elo_before, r.elo_after]), [[1000, 1319], [1319, 1628], [1628, 1810]]);
});

test("profile charts follow the ledger across result pages without exposing game or posterior data", async () => {
  const DB = localDatabase();
  const id = crypto.randomUUID();
  DB.prepare("INSERT INTO accounts (id, name, email, password_hash) VALUES (?, 'Test', 'test@example.test', 'x')").bind(id).all();
  const points = [];
  let weights = prior;
  for (let i = 0; i < 21; i++) {
    const game = crypto.randomUUID(), at = 1000 - i;
    const before = estimate(weights).elo;
    weights = againstBot(weights, 1000, i % 2);
    const { elo, interval: [low, high], deviation } = estimate(weights);
    DB.prepare(`INSERT INTO games (id,account_id,opponent,map_name,human_seat,started_at,updated_at,round,header,outcome,opponent_elo)
      VALUES (?,?,'Naval','Islets',1,1,?,5,'{}',?,1000)`).bind(game, id, at, i % 2 ? "win" : "loss").all();
    DB.prepare(`INSERT INTO rating_changes (game_id, account_id, map_name, elo_before, elo_after, game_number, deviation, rating_low, rating_high)
      VALUES (?,?,'Islets',?,?,?,?,?,?)`).bind(game, id, before, elo, i + 1, deviation, low, high).all();
    points.push({ at, elo, low, high });
  }
  const profile = async query => (await worker.fetch(new Request("https://test/api/players/" + id + query), { DB })).json();
  const page = await profile("");
  assert.equal(page.finished.games.length, 15);
  assert.deepEqual(page.ratingHistory, { islets: points, minute: [], micro: [] });
  assert.equal((await profile("?finished=" + page.finished.next)).ratingHistory, undefined);
});

test("browser and API settings share an owner-scoped public profile description", async () => {
  const env = { DB: localDatabase(), BITBATH_KEY_SECRET: crypto.randomUUID() };
  const request = (path, token, method = "GET", body) => worker.fetch(new Request("https://bitbath.test/api/" + path, {
    method, headers: token ? { Authorization: "Bearer " + token } : {}, body: JSON.stringify(body),
  }), env);
  const register = async name => (await request("account/register", null, "POST", {
    name, email: name + "@example.test", password: "x",
  })).json();
  const owner = await register("Owner"), other = await register("Other");
  const browser = "account/settings", api = "v1/me/settings";
  const { key } = await (await request("account/key", owner.token)).json();
  const profile = async id => (await (await request("players/" + id)).json()).player;
  const update = (path, token, description) => request(path, token, "PATCH", { description });
  for (const path of [browser, api]) {
    assert.equal((await request(path)).status, 401);
    assert.equal((await update(path, null, "anonymous")).status, 401);
  }
  assert.deepEqual(await (await request(api, key)).json(), { settings: { description: "" } });
  const maximum = "🙂".repeat(280);
  assert.deepEqual(await (await update(api, key, maximum)).json(), { settings: { description: maximum } });
  assert.equal((await (await request(browser, owner.token)).json()).settings.description, maximum);
  for (const value of [maximum + "x", false, null, "a\0b"])
    assert.equal((await update(browser, owner.token, value)).status, 400);
  assert.equal((await request(browser, other.token, "PATCH", { id: owner.user.id, description: "overwrite" })).status, 400);
  assert.equal((await profile(owner.user.id)).description, maximum);
  assert.equal((await profile(other.user.id)).description, "");
  assert.equal((await request(api, key, "POST", {})).status, 405);
  const description = "I play Islets.\n<b>Just text.</b>";
  assert.equal((await update(browser, owner.token, "  I play Islets.\r\n<b>Just text.</b> ")).status, 200);
  assert.deepEqual(await profile(owner.user.id), { id: owner.user.id, name: "Owner", description });
  assert.equal((await (await request(api, key)).json()).settings.description, description);
  assert.equal((await update(api, key, "")).status, 200);
  assert.equal((await profile(owner.user.id)).description, "");
});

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
  assert.equal((await post("account/register", { ...details, email: "other@example.test" })).status, 409);
  const other = await (await post("account/register", { ...details, name: "Alina", email: "other@example.test" })).json();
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
  const signed = path => worker.fetch(new Request(url + path, { headers: { Authorization: "Bearer " + token } }), env);
  const current = async () => (await (await signed("account/games")).json()).games;
  assert.equal((await get("account/games")).status, 401);
  assert.deepEqual((await current()).map(g => [g.id, g.opponent, g.multiplayer, g.yourTurn]), [[id, "Smart", false, null]]);
  assert.deepEqual(await (await signed("challenges/count")).json(), { awaiting: 0, playing: 0, yourTurn: 0, unfinished: 1 });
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
  assert.deepEqual(before.players.map(p => [p.name, p.games]).sort(), [["Alice", 1], ["Alina", 1]]);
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
  assert.deepEqual(await current(), []);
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
  const microEstimate = estimate(againstBot(prior, micro.opponentElo, { win: 1, draw: 0.5, loss: 0 }[micro.outcome]));
  assert.equal(micro.ratingChange.after, microEstimate.elo);
  assert.deepEqual(await myRatings(), { micro: { ...microEstimate, games: 1, provisional: true }, islets: unrated, minute: unrated });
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
  assert.deepEqual((await myRatings()).islets, unrated);
  const win = await end(ratedId, 2);
  assert.equal(win.headers.get("X-Rating-After"), "1213");
  await end(ratedId, 1); // Conflicting and duplicate finishes score once.
  assert.deepEqual((await myRatings()).islets, { elo: 1213, games: 1, deviation: 278, interval: [770, 1685], provisional: true });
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
  const publicIslets = await (await api("leaderboard/accounts")).json();
  assert.equal(events[2].elo_after, 1000);
  assert.deepEqual(publicIslets.accounts, [{ id: account.id, name: "Player", rating: 1000, games: 3, wins: 1,
    deviation: 189, interval: [690, 1310], provisional: true }]);
  const publicMicro = await (await api("leaderboard/accounts?map=micro")).json();
  assert.equal(publicMicro.accounts[0].rating, micro.ratingChange.after);
  const publicPage = await (await api("players/" + account.id, "")).json();
  assert.deepEqual(publicPage.player, { id: account.id, name: "Player", description: "" });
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
  // A short browser game can send the header and finish in one request.
  const single = "games/" + crypto.randomUUID();
  const packet = [
    { seq: 0, revision: 1, at: 1, data: metadata },
    { seq: 1000000, revision: 2, at: 2, data: { type: "result", winner: 2, round: 3 } },
  ];
  assert.equal((await api(single, token, packet.slice(1))).status, 409);
  const saved = await api(single, token, packet);
  assert.equal(saved.status, 204);
  assert.equal(saved.headers.get("X-Rating-Before"), "1000");
  assert.equal((await api(single, token, packet)).headers.get("X-Rating-After"), saved.headers.get("X-Rating-After"));
  assert.equal((await myRatings()).islets.games, 4);
  const slowId = crypto.randomUUID();
  assert.equal((await begin(slowId, { ...metadata, league: "slow" })).status, 400);
  assert.equal((await begin(slowId, { ...metadata, league: "minute" })).status, 400);
  assert.equal((await begin(slowId, { ...metadata, league: "minute", opponent: "Naval" })).status, 204);
  assert.equal((await end(slowId, 2)).status, 204);
  const me = await myRatings();
  assert.equal(me.minute.games, 1);
  assert.equal(me.minute.elo, 1213);
  assert.equal(me.islets.games, 4);
  const { ratingHistory } = await (await api("players/" + account.id)).json();
  for (const [ladder, rating] of Object.entries(me)) {
    const history = ratingHistory[ladder];
    assert.equal(history.length, rating.games);
    const { elo, low, high } = history.at(-1);
    assert.deepEqual([elo, low, high], [rating.elo, ...rating.interval]);
  }
  const minuteGames = async filter => (await (await api("arena/games?league=minute&filter=" + filter)).json()).games;
  const [slowGame] = await minuteGames("reference");
  assert.equal(slowGame.winner, 2);
  assert.equal(slowGame.seats[0].id, "naval");
  assert.equal(slowGame.seats[1].id, account.id);
  assert.deepEqual(slowGame.seats.map(p => p.rating), [1000, me.minute.elo]);
  assert.deepEqual(await minuteGames("human"), [slowGame]);
  assert.deepEqual(await minuteGames("coding-eval"), []);
  const minuteBoard = (await (await api("arena/standings?league=minute")).json()).players;
  assert.equal(minuteBoard.find(p => p.id === account.id).wins, 1);
  assert.equal(minuteBoard.find(p => p.id === "naval").rating, 1000);
  // A second account plays evenly against an anchor. Its displayed rating
  // stays constant, but becomes established as evidence accumulates.
  packet[1].data.winner = 0;
  for (let i = 0; i < 8; i++) {
    const draw = await api("games/" + crypto.randomUUID(), other.token, packet);
    assert.equal(draw.headers.get("X-Rating-After"), "1000");
  }
  const even = (await (await api("account/me", other.token)).json()).ratings.islets;
  assert.equal(even.provisional, false);
  assert.ok(even.deviation <= 150);
  assert.equal(even.games, 8);
  // The browser's Fast Coding Eval uses the current Elo at game start.
  const vsEval = () => begin(crypto.randomUUID(), { ...metadata, opponent: "GPT-6 Astra" });
  assert.equal((await vsEval()).status, 204);
  env.DB.exec(`INSERT INTO league_players (league, bot, name, type, rating)
    VALUES ('fast', 'gpt-6-astra', 'GPT-6 Astra', 'coding-eval', 1500)`);
  assert.equal((await vsEval()).status, 204);
  const opponents = env.DB.prepare("SELECT opponent_elo FROM games WHERE opponent='GPT-6 Astra' ORDER BY rowid").all().results;
  assert.deepEqual(opponents.map(r => r.opponent_elo), [ranked.opponentElo("islets", "gpt-6-astra"), 1500]);
  await api("account/logout", token, {});
  assert.equal((await api("account/key", token)).status, 401);
  assert.equal((await api("v1/me", key)).status, 200);
});

test("a login takes the account's name or its email", async () => {
  const env = { DB: localDatabase() };
  const url = "https://bitbath.test/api/account/";
  const post = (path, data) => worker.fetch(new Request(url + path, { method: "POST", body: JSON.stringify(data) }), env);
  const register = async (name, email, password) => (await (await post("register", { name, email, password })).json()).user;
  const login = async data => {
    const response = await post("login", data);
    return [response.status, await response.json()];
  };
  const alice = await register("Alice", "alice@example.test", "a's");
  const bob = await register("Bob Stone", "bob@example.test", "b's");
  assert.deepEqual(alice, { id: alice.id, name: "Alice", email: "alice@example.test" });

  // By its name, whatever the capitals and the spaces around it, and by its email.
  for (const who of ["Alice", "alice", " ALICE ", "alice@example.test", " Alice@Example.Test"]) {
    const [status, answer] = await login({ login: who, password: "a's" });
    assert.equal(status, 200, who);
    assert.deepEqual(answer.user, alice, who);
    const me = await worker.fetch(new Request(url + "me", { headers: { Authorization: "Bearer " + answer.token } }), env);
    assert.deepEqual((await me.json()).user, alice, who);
  }
  for (const who of ["bob stone", "BOB   Stone", "\tbob\u00a0stone\n"])
    assert.deepEqual((await login({ login: who, password: "b's" }))[1].user, bob, JSON.stringify(who));
  // A page from before sends it as the email, and a name there is a name.
  assert.deepEqual((await login({ email: "alice@example.test", password: "a's" }))[1].user, alice);
  assert.deepEqual((await login({ email: "Alice", password: "a's" }))[1].user, alice);

  // An unknown username identifies the field to correct, including for older clients.
  const missing = [401, { error: "That username doesn’t exist. Check the spelling or try your email.", field: "login" }];
  for (const who of ["Carol", " Alic ", "Al%", "_lice", "Bob", "@carol"])
    assert.deepEqual(await login({ login: who, password: "a's" }), missing, who);
  assert.deepEqual(await login({ email: "Carol", password: "a's" }), missing);

  // Wrong passwords and unknown email addresses still have the same response.
  const wrong = [401, { error: "Username, email or password is incorrect." }];
  for (const who of ["Alice", "alice@example.test", " CAROL@example.test "])
    assert.deepEqual(await login({ login: who, password: "b's" }), wrong, who);
  assert.deepEqual(await login({ email: "carol@example.test", password: "a's" }), wrong);

  // What is no login at all.
  for (const data of [{ login: "", password: "a's" }, { login: "   ", password: "a's" }, { password: "a's" },
      { login: 7, password: "a's" }, { login: "a".repeat(255), password: "a's" }])
    assert.deepEqual(await login(data), [400, { error: "Enter your username or email, and your password." }]);
  for (const data of [{ login: "Alice" }, { login: "Alice", password: "" }, { login: "Alice", password: 7 }])
    assert.deepEqual(await login(data), [400, { error: "Enter a password." }]);

  // An account named like another account's email doesn't get in its way: an email is its own account's.
  const mallory = await register("bob@example.test", "mallory@example.test", "m's");
  assert.deepEqual((await login({ login: "bob@example.test", password: "b's" }))[1].user, bob);
  assert.deepEqual(await login({ login: "bob@example.test", password: "m's" }), wrong);
  assert.deepEqual((await login({ login: "mallory@example.test", password: "m's" }))[1].user, mallory);

  // Registering still takes an email, and nothing else in its place.
  for (const email of ["Dan", "", undefined]) {
    const response = await post("register", { name: "Dan", email, login: "dan@example.test", password: "d's" });
    assert.deepEqual([response.status, await response.json()], [400, { error: "Enter a username, a valid email, and a password." }]);
  }

  // An account that is gone by the time its session is made gets the usual answer.
  const prepare = env.DB.prepare.bind(env.DB);
  env.DB.prepare = sql => {
    const statement = prepare(sql);
    if (!sql.startsWith("SELECT id, name, email, password_hash FROM accounts")) return statement;
    const all = statement.all.bind(statement);
    statement.all = () => {
      const found = all();
      for (const table of ["sessions", "accounts"]) prepare("DELETE FROM " + table).all();
      return found;
    };
    return statement;
  };
  assert.deepEqual(await login({ login: "Alice", password: "a's" }), wrong);
  assert.equal(prepare("SELECT count(*) AS n FROM accounts").first().n, 0);
});

test("a name is one account's", async () => {
  const env = { DB: localDatabase() };
  const url = "https://bitbath.test/api/account/";
  const post = (path, data) => worker.fetch(new Request(url + path, { method: "POST", body: JSON.stringify(data) }), env);
  const register = async (name, email, password = "x") => {
    const response = await post("register", { name, email, password });
    const answer = await response.json();
    return [response.status, answer.error ?? answer.user];
  };
  const login = async (who, password = "x") => (await (await post("login", { login: who, password })).json()).user;
  const count = () => env.DB.prepare("SELECT count(*) AS n FROM accounts").first().n;
  const [, alice] = await register("Alice", "alice@example.test");
  const [, bob] = await register("Bob Stone", "bob@example.test");

  // Registering refuses a name that another account has, whatever its capitals and however its spaces are typed.
  for (const name of ["Alice", "ALICE", " alice ", "bob stone", "BOB   STONE", "Bob\tStone", "Bob\u00a0Stone\n"])
    assert.deepEqual(await register(name, "new@example.test"), [409, "That username is taken. Choose another."], JSON.stringify(name));
  // A taken email says so, with a name that is free and with one that is taken.
  for (const name of ["Zed", "alice"])
    assert.deepEqual(await register(name, " ALICE@example.test"), [409, "That email is already registered."], name);
  assert.equal(count(), 2);
  assert.equal(await login("new@example.test"), undefined);

  // A free name is kept with one space wherever it had spaces, and found however they are typed.
  const [made, fresh] = await register("  New \t  Player\n", "new@example.test");
  assert.deepEqual([made, fresh], [201, { id: fresh.id, name: "New Player", email: "new@example.test" }]);
  for (const who of ["New Player", "new   player", "\tNEW\u00a0PLAYER "])
    assert.deepEqual(await login(who), fresh, JSON.stringify(who));
  assert.deepEqual([await login("alice"), await login("BOB STONE")], [alice, bob]);

  // An accented letter typed in two pieces is the same name as in one. Its capital makes another name:
  // the database folds the letters A to Z and no others.
  const [, zoe] = await register("Zoe\u0308", "zoe@example.test");
  assert.equal(zoe.name, "Zo\u00eb");
  assert.deepEqual(await register("zoe\u0308", "zoe2@example.test"), [409, "That username is taken. Choose another."]);
  assert.deepEqual(await login("ZOe\u0308"), zoe);
  const [status, capital] = await register("ZO\u00cb", "zo@example.test");
  assert.deepEqual([status, capital.name], [201, "ZO\u00cb"]);
  assert.deepEqual([await login("zo\u00eb"), await login("zo\u00cb")], [zoe, capital]);
  assert.equal(count(), 5);

  // A name of spaces alone is none, and 48 characters is the most.
  for (const name of ["", "  \t ", undefined, 7, "n".repeat(49)])
    assert.deepEqual(await register(name, "dan@example.test"), [400, "Enter a username, a valid email, and a password."]);
  assert.equal((await register(" " + "n".repeat(48) + " ", "dan@example.test"))[0], 201);
  // The database's own rule stands behind the server's.
  assert.throws(() => env.DB.prepare("INSERT INTO accounts (id, name, email, password_hash) VALUES ('x', 'aLiCe', 'x@example.test', 'x')").all(),
    /UNIQUE constraint failed/);
});

test("names that accounts shared, before a name was one account's", async () => {
  // A database as it was before the migration that makes a name one account's.
  const env = { DB: localDatabase(false, file => !file.startsWith("0009")) };
  const url = "https://bitbath.test/api/account/";
  const post = (path, data) => worker.fetch(new Request(url + path, { method: "POST", body: JSON.stringify(data) }), env);
  const login = async (who, password) => {
    const response = await post("login", { login: who, password });
    const answer = await response.json();
    return [response.status, answer.error ?? answer.user.id];
  };
  const { user: alice } = await (await post("register", { name: "Alice", email: "alice@example.test", password: "a's" })).json();
  const { user: bob } = await (await post("register", { name: "Bob", email: "bob@example.test", password: "b's" })).json();
  // Others took Alice's name then, in their own capitals. Here they have Alice's password, and their own ids and emails.
  const copy = (id, name) => env.DB.prepare(`INSERT INTO accounts (id, name, email, password_hash)
    SELECT ?, ?, ?, password_hash FROM accounts WHERE id = ?`).bind(id, name, id + "@example.test", alice.id).all();
  copy("twin-0123456789", "ALICE");
  copy("trio-0123456789", "alice");
  const long = "L".repeat(47) + "g";
  copy("long-one-0123", long);
  copy("long-two-0123", long.toLowerCase());

  // Such a name can't say which account it is, with any password. Each account still has its email.
  for (const password of ["a's", "neither"])
    assert.deepEqual(await login("alice", password), [409, "More than one account has that username. Log in with your email."]);
  assert.deepEqual(await login("alice@example.test", "a's"), [200, alice.id]);
  assert.deepEqual(await login("twin-0123456789@example.test", "a's"), [200, "twin-0123456789"]);
  assert.deepEqual(await login("bob", "b's"), [200, bob.id]);
  // Registering refuses a taken name without the database's help.
  const again = await post("register", { name: "bob", email: "bob2@example.test", password: "b's" });
  assert.deepEqual([again.status, await again.json()], [409, { error: "That username is taken. Choose another." }]);

  // The migration leaves the name with the first to register, and gives each later one a name of its own.
  const migration = readFileSync(new URL("./drizzle/0009_unique_names.sql", import.meta.url), "utf8");
  env.DB.exec(migration);
  const names = Object.fromEntries(env.DB.prepare("SELECT id, name FROM accounts").all().results.map(a => [a.id, a.name]));
  assert.deepEqual(names, {
    [alice.id]: "Alice", [bob.id]: "Bob", "twin-0123456789": "ALICE twin-012", "trio-0123456789": "alice trio-012",
    "long-one-0123": long, "long-two-0123": "l".repeat(39) + " long-two",
  });
  assert.equal(names["long-two-0123"].length, 48);
  assert.deepEqual(await login("alice", "a's"), [200, alice.id]);
  assert.deepEqual(await login("Alice Twin-012", "a's"), [200, "twin-0123456789"]);
  assert.deepEqual(await login(long.toUpperCase(), "a's"), [200, "long-one-0123"]);
  // From then on the database itself refuses a second account of a name.
  assert.throws(() => copy("late-0123456789", "aLiCe"), /UNIQUE constraint failed/);
  assert.equal(env.DB.prepare("SELECT count(*) AS n FROM accounts").first().n, 6);

  // On a database with no shared name, it changes no name.
  const clean = localDatabase(false, file => !file.startsWith("0009"));
  clean.exec("INSERT INTO accounts (id, name, email, password_hash) VALUES ('a', 'Ana', 'a@example.test', 'x'), ('b', 'Ben', 'b@example.test', 'x')");
  clean.exec(migration);
  assert.deepEqual(clean.prepare("SELECT name FROM accounts ORDER BY id").all().results.map(a => a.name), ["Ana", "Ben"]);
});
