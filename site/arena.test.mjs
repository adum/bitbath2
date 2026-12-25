import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { gzipSync } from "node:zlib";
import worker from "./worker.mjs";
import { prior, againstBot, againstHuman, estimate, provisionalThreshold } from "./rating-model.mjs";
import leagues from "../web/leagues.js";
import ranked from "../web/ranked-maps.js";

test("Islets pages default to 1 Minute and respect explicit Fast and Micro links", () => {
  const league = query => leagues.pageLeague(new URLSearchParams(query));
  assert.equal(league(""), "minute");
  assert.equal(league("map=islets&view=games"), "minute");
  assert.equal(league("league=minute"), "minute");
  assert.equal(league("league=fast"), "fast");
  assert.equal(league("map=micro"), "fast");
  assert.equal(league("map=micro&league=minute"), "fast");
});

test("records only include draws when a visible player has one", () => {
  const code = { type: "code", wins: 12, draws: 0, losses: 3 };
  const human = { type: "human", wins: 0, draws: 1, losses: 2 };
  const players = [code, human];
  const all = leagues.recordFormat(players);
  assert.equal(all.label, "W–D–L");
  assert.equal(all.format(code), "12–0–3");
  assert.equal(all.format(human), "0–1–2");
  const filtered = leagues.recordFormat(players.filter(p => leagues.matches(p.type, "code")));
  assert.equal(filtered.label, "W–L");
  assert.equal(filtered.format(code), "12–3");
  assert.equal(leagues.recordFormat([]).label, "W–L");
});

test("Islets clocks and filters keep each player's overall position", () => {
  const last = { used_ms: 800, bank_ms: 1500 };
  assert.deepEqual(ranked.turnClock("fast", {}, last), { time: 2600, bank: 1600 });
  assert.deepEqual(ranked.turnClock("minute", {}, last), { time: 60000, bank: 0 });
  assert.deepEqual(ranked.turnClock("fast", {}, { used_ms: 5000, bank_ms: 2000 }), { time: 1000, bank: 0 });
  const field = leagues.rank([{ id: "a", name: "A", rating: 1111, type: "code" },
    { id: "b", name: "B", rating: 1110.7, type: "human" }, { id: "c", name: "C", rating: 1000, type: "reference" }]);
  assert.deepEqual(field.map(p => p.rank), [1, 1, 3]);
  assert.deepEqual(field.filter(p => leagues.matches(p.type, "benchmarks")).map(p => p.rank), [3]);
  const account = { id: "a", account: true };
  assert.equal(leagues.link(account, "micro", "fast"), "player.html?id=a&map=micro");
  assert.equal(leagues.link(account, "islets", "minute"), "player.html?id=a&league=minute");
});

// Check each publication at the migration that introduced it. Later opponents
// add games to both seats, even when only one player is being rated.
async function publicTurns(request, game, names = game.seats.map(p => p.name)) {
  const replay = await request(game.replay);
  assert.equal(replay.status, 200);
  const rows = (await replay.text()).trim().split("\n").map(line => JSON.parse(line));
  const head = rows[0], end = rows.at(-1);
  assert.deepEqual(head.players, names.map(name => ({ name, command: "", turn_ms: 60000 })));
  assert.deepEqual([head.seed, head.started * 1000, end.winner, end.round], [game.seed, game.played, game.winner, game.round]);
  assert.equal(game.startedAt, head.started * 1000);
  assert.ok(!rows[1].notes.some(Boolean) && !end.stderr.some(Boolean));
  const turns = rows.slice(2, -1);
  for (const turn of turns)
    assert.ok(turn.time_ms === 60000 && turn.bank_ms === 0 && !turn.debug && !turn.stderr && !turn.note);
  return turns;
}

test("the 1 Minute field has balanced replays and reproducible Code ratings", async () => {
  const env = { DB: localDatabase(14) };
  const request = path => worker.fetch(new Request("https://test" + path), env);
  const get = async path => (await request("/api/arena/" + path)).json();
  const { players } = await get("standings?league=minute");
  const code = players.filter(p => p.type === "code");
  assert.deepEqual(Object.fromEntries(code.map(p => [p.id, [p.games, p.wins, p.draws, p.losses]])), {
    riptide: [80, 76, 0, 4], deepwater: [32, 13, 0, 19], fathom: [32, 13, 0, 19],
  });
  const ratings = new Map(ranked.board("islets", "minute").rows.map(b => [b.bot, b.rating]));
  for (const [id, rating] of ratings) assert.equal(players.find(p => p.id === id).rating, rating);
  const feed = "games?league=minute&filter=code&limit=40&offset=";
  const first = await get(feed + 0);
  assert.equal(first.total, 108);
  const games = [...first.games, ...(await get(feed + 40)).games, ...(await get(feed + 80)).games].reverse();
  assert.equal(games.length, first.total);
  const expected = new Set();
  const references = ["armada", "breakwater", "trident"];
  function pair(seed, a, b) {
    expected.add([seed, a, b].join("/"));
    expected.add([seed, b, a].join("/"));
  }
  for (let seed = 8401; seed <= 8408; seed++) {
    for (const id of [...references, "deepwater", "fathom"]) pair(seed, id, "riptide");
  }
  for (const seed of [8409, 8410]) {
    for (const ref of references) {
      pair(seed, "deepwater", ref);
      pair(seed, "fathom", ref);
    }
    pair(seed, "deepwater", "fathom");
  }
  const timing = new Map(code.map(p => [p.id, { ms: 0, turns: 0 }]));
  for (const game of games) {
    assert.ok(expected.delete([game.seed, ...game.seats.map(p => p.id)].join("/")));
    for (const turn of await publicTurns(request, game)) {
      const t = timing.get(game.seats[turn.player - 1].id);
      if (t) { t.ms += turn.used_ms; t.turns++; }
    }
  }
  assert.equal(expected.size, 0);
  // Reconstruct both publications independently from the public games.
  // Replay the concurrent matches in a stable order by seed and first player.
  const opening = games.filter(g => g.seed <= 8408);
  const next = games.filter(g => g.seed > 8408).sort((a, b) => a.replay.localeCompare(b.replay));
  const points = (g, seat) => g.winner ? Number(g.winner === seat + 1) : .5;
  const history = { riptide: [], fathom: [], deepwater: [] };
  function record(id, game, distribution) {
    const { elo, interval: [low, high] } = estimate(distribution);
    history[id].push({ at: game.played, elo, low, high });
  }
  function calibrated(id) {
    let weights = prior;
    for (const game of [...opening, ...next]) {
      const seat = game.seats.findIndex(s => s.id === id);
      if (seat === -1) continue;
      const opponent = ratings.get(game.seats[1 - seat].id);
      if (opponent == null) continue;
      weights = againstBot(weights, opponent, points(game, seat));
      record(id, game, weights);
    }
    return weights;
  }
  const riptide = calibrated("riptide");
  ratings.set("riptide", estimate(riptide).elo);
  const weights = { riptide, deepwater: calibrated("deepwater"), fathom: calibrated("fathom") };
  for (const game of next) {
    const [a, b] = game.seats.map(p => p.id);
    if (!ratings.has(a) && !ratings.has(b)) {
      [weights[a], weights[b]] = againstHuman(weights[a], weights[b], points(game, 0));
      record(a, game, weights[a]);
      record(b, game, weights[b]);
    }
  }
  for (const p of code) {
    const t = timing.get(p.id);
    assert.ok(Math.abs(p.seconds - t.ms / t.turns / 1000) < 1e-6);
    const { elo, deviation, interval } = estimate(weights[p.id]);
    assert.deepEqual([p.rating, p.deviation, p.interval, p.provisional], [elo, deviation, interval, deviation > provisionalThreshold]);
    const profile = await get("bots/" + p.id + "?league=minute");
    assert.equal(profile.games.length, p.games);
    assert.deepEqual(profile.ratingHistory, history[p.id]);
    assert.deepEqual((await get("bots/" + p.id + "?league=fast")).ratingHistory, []);
    assert.equal((await get("bots/" + p.id + "?league=fast")).games.length, 0);
  }
});

test("Astra's 1 Minute rating history follows both seats against every opponent", async () => {
  // Replay the initial field and its timestamped D1 results in isolation,
  // so a future rating change to an opponent cannot affect this calibration.
  const env = { DB: localDatabase(15) };
  const files = readdirSync(new URL("./drizzle/", import.meta.url));
  for (const file of files.filter(n => /^\d{10}_minute_astra_\d{2}\.sql$/.test(n)).sort())
    env.DB.migrate(file);
  const request = path => worker.fetch(new Request("https://test" + path), env);
  const get = async path => (await request("/api/arena/" + path)).json();
  const { players } = await get("standings?league=minute");
  const astra = players.find(p => p.id === "agent-astra");
  assert.deepEqual([astra.name, astra.type], ["Astra", "agent"]);
  const opponents = players.filter(p => ["code", "reference"].includes(p.type));
  assert.equal(opponents.length, 10);
  const expected = new Set(opponents.flatMap(p => [p.id + "/1", p.id + "/2"]));
  const { games, total } = await get("games?league=minute&filter=agent&limit=50");
  assert.equal(total, expected.size);
  assert.equal((await get("games?league=minute&filter=code")).total, 108 + 6);
  const history = [];
  let weights = prior, ms = 0, turns = 0, wins = 0, draws = 0;
  for (const game of games.reverse()) {
    assert.equal(game.seed, 8411);
    const side = game.seats.findIndex(p => p.id === astra.id) + 1;
    assert.ok(side === 1 || side === 2);
    const opponent = opponents.find(p => p.id === game.seats[2 - side].id);
    assert.ok(expected.delete(opponent.id + "/" + side));
    for (const t of await publicTurns(request, game)) {
      if (t.player === side) { ms += t.used_ms; turns++; }
    }
    if (game.winner === side) wins++;
    if (!game.winner) draws++;
    weights = againstBot(weights, opponent.rating, game.winner ? Number(game.winner === side) : .5);
    const { elo, interval: [low, high] } = estimate(weights);
    history.push({ at: game.played, elo, low, high });
  }
  assert.equal(expected.size, 0);
  assert.deepEqual([astra.games, astra.wins, astra.draws, astra.losses], [total, wins, draws, total - wins - draws]);
  assert.ok(Math.abs(astra.seconds - ms / turns / 1000) < 1e-6);
  const { elo, deviation, interval } = estimate(weights);
  assert.deepEqual([astra.rating, astra.deviation, astra.interval, astra.provisional],
    [elo, deviation, interval, deviation > provisionalThreshold]);
  const profile = await get("bots/agent-astra?league=minute");
  assert.equal(profile.games.length, total);
  for (const row of profile.games) {
    const game = games.find(g => g.replay.endsWith("/" + row.name));
    assert.equal(row.startedAt, game.played);
    assert.ok(!("missingStart" in row));
  }
  // Direct SQL publications can omit the new column, and the upload time
  // alone is not the time at which the runner began playing.
  env.DB.prepare("UPDATE arena_games SET started_at=NULL, published_at=1 WHERE name=?")
    .bind(profile.games[0].name).run();
  assert.deepEqual((await get("bots/agent-astra?league=minute")).games, profile.games);
  const legacy = (await get("games?league=minute&filter=agent&limit=50")).games.find(g => g.played === 1);
  assert.equal(legacy.startedAt, profile.games[0].startedAt);
  assert.ok(!("missingStart" in legacy));
  assert.deepEqual(profile.ratingHistory, history);
  assert.equal((await get("bots/agent-astra?league=fast")).games.length, 0);
});

async function checkLuna(through, opponents) {
  const env = { DB: localDatabase(through), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const request = path => worker.fetch(new Request("https://test" + path), env);
  const get = async path => (await request("/api/arena/" + path)).json();
  const id = "gpt-6-luna-codex-hand", original = "gpt-6-luna-medium-codex-hand";
  const count = 2 * Object.keys(opponents).length;
  const { players } = await get("standings?league=minute");
  const luna = players.find(p => p.id === id);
  assert.deepEqual(players.filter(p => p.id.startsWith("gpt-6-luna-")).map(p => p.id), [id]);
  assert.deepEqual([luna.name, luna.type, luna.games, luna.provisional, leagues.locked(luna)],
    ["Luna", "reasoning-eval", count, true, false]);
  const profile = await get("bots/" + id + "?league=minute");
  assert.deepEqual(await get("bots/" + original + "?league=minute"), profile);
  assert.equal(leagues.profileId(original, "fast"), original);
  const { games } = await get("games?league=minute&filter=reasoning-eval&limit=50");
  const matches = games.filter(g => g.seats.some(p => p.id === id));
  assert.equal(matches.length, count);
  assert.equal(profile.games.length, count);
  assert.equal((await get("bots/" + id + "?league=fast")).games.length, 0);
  const seats = new Set(Object.keys(opponents).flatMap(bot => [bot + "/1", bot + "/2"]));
  let weights = prior, turns = 0, ms = 0, wins = 0, draws = 0;
  for (const game of matches) {
    const seat = game.seats.findIndex(p => p.id === id) + 1;
    const other = game.seats[2 - seat].id;
    assert.ok(seats.delete(other + "/" + seat));
    assert.equal(game.seed, 8411);
    const [rating, effort] = opponents[other];
    assert.equal(players.find(p => p.id === other).rating, rating);
    const entry = profile.games.find(g => game.replay.endsWith("/" + g.name));
    assert.equal(entry.effort, effort);
    const names = game.seats.map(p => p.id === id ? "GPT‑6 Luna · " + effort + " · Codex" : p.name);
    for (const t of await publicTurns(request, game, names)) {
      if (t.player === seat) { ms += t.used_ms; turns++; }
    }
    if (game.winner === seat) wins++;
    if (!game.winner) draws++;
    weights = againstBot(weights, rating, game.winner ? Number(game.winner === seat) : .5);
  }
  assert.ok(Math.abs(luna.seconds - ms / turns / 1000) < 1e-6);
  assert.deepEqual([luna.wins, luna.draws, luna.losses], [wins, draws, count - wins - draws]);
  const { elo, deviation, interval } = estimate(weights);
  assert.deepEqual([luna.rating, luna.deviation, luna.interval], [elo, deviation, interval]);
  const stale = await worker.fetch(new Request("https://test/api/runner/games", {
    method: "POST", headers: { Authorization: "Bearer runner-secret" },
    body: JSON.stringify({ league: "minute", players: [{ ...luna, id: original }], games: [] }),
  }), env);
  assert.equal(stale.status, 400);
}

test("grouping Luna preserves the original Supply games, rating and profile link", async () => {
  await checkLuna(1797888161, { supply: [138, "medium"] });
});

test("Luna has one rating for both medium Supply games and both xhigh Naval games", async () => {
  await checkLuna(1797892561, { supply: [138, "medium"], naval: [1000, "xhigh"] });
});

test("benchmark history reconstructs the published calibration games in runner order", async () => {
  const migration = "1797899600_benchmark_rating_history.sql";
  const env = { DB: localDatabase(parseInt(migration, 10) - 1) };
  const get = async path => (await worker.fetch(new Request("https://test/api/arena/" + path), env)).json();
  const profile = id => get("bots/" + id + "?league=minute");
  // Luna was seeded in migrations. Opus came from the live runner, with
  // delayed uploads and two games that predate the started_at column.
  const opus = "claude-opus-5-6-high-cc-hand";
  env.DB.prepare(`INSERT INTO league_players (league, bot, name, type, rating, deviation, rating_low, rating_high)
    VALUES ('minute', ?, 'Opus 5.6', 'reasoning-eval', 1750, 195, 1445, 2085)`).bind(opus).run();
  for (const [stamp, start, opponent, seat, seed] of [
    ["20261221-230947", 1797894588, "naval", 2, 8411],
    ["20261221-231553", 1797894953, "armada", 1, 8411],
    ["20261222-001528", 1797898528, "armada", 1, 8412],
    ["20261222-002238", 1797898958, "breakwater", 2, 8411],
  ]) {
    const name = `${stamp}-${opus}-vs-${opponent}-p${seat}-s${seed}-minute`;
    const replay = gzipSync(JSON.stringify({ started: start }) + "\n").toString("base64");
    env.DB.prepare(`INSERT INTO arena_games (season, name, p1, p2, seed, winner, round, reason, replay, published_at, started_at)
      VALUES ('islets-minute', ?, ?, ?, ?, ?, 20, 'elimination', ?, ?, ?)`)
      .bind(name, seat === 1 ? opus : opponent, seat === 2 ? opus : opponent, seed, seat,
        replay, start * 1000 + 450000, stamp.startsWith("20261221") ? null : start * 1000).run();
  }
  const before = await get("standings?league=minute");
  const astra = await profile("agent-astra");
  env.DB.migrate(migration);
  assert.deepEqual(await get("standings?league=minute"), before);
  assert.deepEqual(await profile("agent-astra"), astra);
  for (const id of [leagues.luna, opus]) {
    const { games, ratingHistory } = await profile(id);
    assert.equal(games.length, 4);
    let weights = prior;
    const expected = games.sort((a, b) => a.name.localeCompare(b.name)).map(g => {
      const seat = g.p1 === id ? 1 : 2;
      const opponent = before.players.find(p => p.id === (seat === 1 ? g.p2 : g.p1));
      weights = againstBot(weights, opponent.rating, Number(g.winner === seat));
      const { elo, interval: [low, high] } = estimate(weights);
      return { at: g.startedAt, elo, low, high };
    });
    assert.deepEqual(ratingHistory, expected);
    const { rating, interval } = before.players.find(p => p.id === id);
    assert.deepEqual([rating, ...interval], [expected.at(-1).elo, expected.at(-1).low, expected.at(-1).high]);
  }
  assert.deepEqual((await profile("gpt-6-luna-medium-codex-hand")).ratingHistory, (await profile(leagues.luna)).ratingHistory);
});

test("existing 1 Minute results use GPT 6.3 Astra without renaming the separate Astra agent", async () => {
  const env = { DB: localDatabase() };
  const id = "gpt-6-3-astra-high-codex-hand";
  env.DB.prepare(`INSERT INTO league_players (league, bot, name, type, rating)
    VALUES ('minute', ?, 'GPT‑6.3 Astra · high · Codex', 'reasoning-eval', 1637)`).bind(id).run();
  const board = await worker.fetch(new Request("https://test/api/arena/standings?league=minute"), env);
  const { players } = await board.json();
  assert.equal(players.find(p => p.id === id).name, "GPT 6.3 Astra");
  assert.equal(players.find(p => p.id === "agent-astra").name, "Astra");
});

test("AGY autoplay settings preserve the original links, standings, efforts and history", async () => {
  const migration = "0018_autoplay_settings.sql";
  const env = { DB: localDatabase(Infinity, migration), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const oldNeon = "gemini-4-neon-high-agy-hand", oldCarbon = "gemini-4-carbon-high-agy-hand";
  const neon = "gemini-4-neon-agy-hand", carbon = "gemini-4-carbon-agy-hand";
  for (const [id, name, rating] of [[oldNeon, "Neon", 749], [oldCarbon, "Carbon", 574]]) {
    env.DB.prepare(`INSERT INTO league_players (league, bot, name, type, rating)
      VALUES ('minute', ?, ?, 'reasoning-eval', ?)`).bind(id, name, rating).run();
  }
  const add = (game, a, b) => env.DB.prepare(`INSERT INTO arena_games
    (season, name, p1, p2, seed, winner, round, reason, replay, published_at, started_at)
    VALUES ('islets-minute', ?, ?, ?, 8411, 1, 7, 'elimination', 'saved', 1, 1)`).bind(game, a, b).run();
  const original = "auto-8411-" + oldNeon + "-vs-" + oldCarbon;
  add(original, oldNeon, oldCarbon);
  env.DB.migrate(migration);
  const get = async path => (await worker.fetch(new Request("https://test/api/arena/" + path + "?league=minute"), env)).json();
  const board = async () => (await get("standings")).players.filter(p => p.id.startsWith("gemini-4-"));
  assert.deepEqual((await board()).map(p => [p.id, p.rating, p.games, p.disabled, p.autoplayEffort]),
    [[neon, 749, 1, false, "medium"], [carbon, 574, 1, true, "high"]]);
  for (const [id, old, rating] of [[neon, oldNeon, 749], [carbon, oldCarbon, 574]]) {
    const profile = await get("bots/" + old);
    assert.deepEqual(profile, await get("bots/" + id));
    assert.deepEqual(profile.ratingHistory.map(p => p.elo), [rating]);
    assert.deepEqual(profile.games.map(g => [g.name, g.p1, g.p2, g.effort]), [[original, neon, carbon, "high"]]);
    assert.equal(leagues.profileId(old, "fast"), old);
  }
  add("auto-8412-naval-vs-gemini-4-neon-medium-agy-hand", "naval", neon);
  assert.deepEqual((await get("bots/" + neon)).games.map(g => g.effort), ["high", "medium"]);
  const submit = id => worker.fetch(new Request("https://test/api/runner/games", {
    method: "POST", headers: { Authorization: "Bearer runner-secret" },
    body: JSON.stringify({ league: "minute", players: [{ id, name: "Neon", type: "reasoning-eval",
      disabled: true, autoplayEffort: "low", rating: 800 }], games: [] }),
  }), env);
  assert.equal((await submit(oldNeon)).status, 400);
  assert.equal((await submit("gemini-4-neon-medium-agy-hand")).status, 400);
  assert.equal((await submit(neon)).status, 200);
  const updated = (await board()).find(p => p.id === neon);
  assert.deepEqual([updated.rating, updated.games, updated.disabled, updated.autoplayEffort], [800, 2, false, "medium"]);
});

test("older runner uploads keep the short Opus 5.6 profile name while updating its rating", async () => {
  const env = { DB: localDatabase(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  const id = "claude-opus-5-6-high-cc-hand";
  for (const [name, rating] of [["Opus 5.6", 1213], ["Claude Opus 5.6 · high · Claude Code", 1300]]) {
    const p = { id, name, type: "reasoning-eval", rating, deviation: 200, interval: [800, 1700] };
    const response = await worker.fetch(new Request("https://test/api/runner/games", {
      method: "POST", headers: { Authorization: "Bearer runner-secret" },
      body: JSON.stringify({ league: "minute", players: [p], games: [] }),
    }), env);
    assert.equal(response.status, 200);
  }
  const board = await worker.fetch(new Request("https://test/api/arena/standings?league=minute"), env);
  const opus = (await board.json()).players.filter(p => p.id === id);
  assert.deepEqual(opus.map(p => [p.name, p.rating]), [["Opus 5.6", 1300]]);
  assert.equal(env.DB.prepare("SELECT name FROM league_players WHERE league='minute' AND bot=?").bind(id).first().name, "Opus 5.6");
  const profile = await worker.fetch(new Request("https://test/api/arena/bots/" + id + "?league=minute"), env);
  assert.deepEqual((await profile.json()).ratingHistory.map(p => p.elo), [1213, 1300]);
});

test("only references lock, and eval ratings keep updating at or below 75 Elo deviation", async () => {
  const env = { DB: localDatabase(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  for (const league of ["minute", "fast"]) {
    const board = async () => (await (await worker.fetch(
      new Request("https://test/api/arena/standings?league=" + league), env)).json()).players;
    const save = async (type, rating, deviation, id = "trial-" + type) => {
      // Deliberately send the wrong marker. The site derives it from the estimate.
      const p = { type, id, name: "Trial", rating, provisional: deviation <= 75 };
      if (deviation != null) Object.assign(p, { deviation, interval: [rating - 200, rating + 200] });
      const response = await worker.fetch(new Request("https://test/api/runner/games", {
        method: "POST", headers: { Authorization: "Bearer runner-secret" },
        body: JSON.stringify({ league, players: [p], games: [] }),
      }), env);
      return response.status;
    };
    for (const type of ["coding-eval", "reasoning-eval"]) {
      const id = "trial-" + type;
      for (const [rating, deviation, provisional] of [[800, 76, true], [825, 75, false], [825, 75, false],
        [840, 74, false], [850, 76, true]]) {
        assert.equal(await save(type, rating, deviation), 200);
        const p = (await board()).find(row => row.id === id);
        assert.deepEqual([p.rating, p.provisional, leagues.locked(p)], [rating, provisional, false]);
      }
      assert.equal(await save(type, 860, null), 400);
      assert.equal(await save("code", 860, 72, id), 400);
      const profile = await worker.fetch(new Request("https://test/api/arena/bots/" + id + "?league=" + league), env);
      assert.deepEqual((await profile.json()).ratingHistory.map(p => [p.elo, p.low, p.high]),
        [[800, 600, 1000], [825, 625, 1025], [840, 640, 1040], [850, 650, 1050]]);
    }
    assert.equal(await save("reference", 900, 240), 200);
    assert.equal(await save("reference", 900, 240), 200);
    assert.equal(await save("reference", 940, 230), 400);
    assert.equal(await save("reference", 940, 70, "naval"), 400);
    const ref = (await board()).find(p => p.id === "trial-reference");
    assert.deepEqual([ref.rating, ref.provisional, leagues.locked(ref)], [900, false, true]);
    for (const type of ["code", "agent"]) {
      for (const deviation of [151, 150]) {
        assert.equal(await save(type, 1000, deviation), 200);
        const p = (await board()).find(row => row.id === "trial-" + type);
        assert.deepEqual([p.provisional, leagues.locked(p)], [deviation > 150, false]);
      }
    }
    if (league === "fast") {
      const original = (await board()).find(p => p.kind === "entry");
      assert.equal(await save(original.type, 1811, 76, original.id), 200);
      assert.equal(await save(original.type, 1820, 75, original.id), 200);
      const rows = (await board()).filter(p => p.id === original.id);
      assert.deepEqual(rows.map(p => [p.rating, p.games, p.provisional, p.kind]), [[1820, original.games, false, "entry"]]);
      assert.equal(leagues.field("islets", "fast").find(p => p.id === original.id).rating, original.rating);
    }
  }
});

test("league publications have independent ratings, records, replays, and paged two-seat filters", async () => {
  const env = { DB: localDatabase(), BITBATH_RUNNER_TOKEN: "runner-secret" };
  // Exercise first publication on an empty board in this in-memory fixture.
  env.DB.prepare("DELETE FROM arena_games WHERE season='islets-minute'").run();
  env.DB.prepare("DELETE FROM bot_rating_changes WHERE league='minute'").run();
  env.DB.prepare("DELETE FROM league_players WHERE league='minute'").run();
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
  Object.assign(players[0], { deviation: 171, interval: [1500, 2060] });
  const game = (name, p1, p2, winner) => ({ name, p1, p2, winner, seed: 123, round: 50, reason: "elimination",
    replay: gzipSync(Buffer.from("replay " + name)).toString("base64") });
  const games = [game("a", "naval", "agent", 2), game("b", "agent", "code", 0), game("c", "reasoning-eval", "coding-eval", 1)];
  const save = data => request("runner/games", { league: "minute", ...data });
  assert.equal((await request("runner/games", { league: "minute", players, games }, "bad")).status, 401);
  assert.equal((await save({ games })).status, 400);
  assert.equal((await request("runner/games", { season: "islets-3", players, games })).status, 400);
  assert.equal((await save({ players: [{ ...players[0], type: ["agent"] }], games: [] })).status, 400);
  assert.equal((await save({ players: [player("human", 1111)], games: [] })).status, 400);
  assert.equal((await save({ players: [{ ...players[0], interval: [1900, 1300] }], games: [] })).status, 400);
  for (let n = 0; n < 2; n++) assert.equal((await save({ players, games })).status, 200);
  assert.equal((await board("minute")).find(p => p.id === "agent").provisional, true);
  assert.deepEqual((await get("runner/games?league=minute")).names.sort(), ["a","b","c"]);
  assert.equal((await save({ players: [player("reasoning-eval", 1000)], games: [] })).status, 200);
  assert.equal((await save({ players: [player("agent", 1810)], games: [] })).status, 200);
  assert.deepEqual(await board("fast"), before);
  const after = await board("minute"), agent = after.find(p => p.id === "agent");
  assert.equal(agent.interval, undefined);
  const history = async id => (await get("arena/bots/" + id + "?league=minute")).ratingHistory;
  const updates = await history("agent");
  assert.deepEqual(updates.map(({ at, ...point }) => point), [
    { elo: 1789, low: 1500, high: 2060 }, { elo: 1810, low: null, high: null },
  ]);
  assert.ok(updates.every(p => Number.isSafeInteger(p.at) && p.at > 0));
  assert.equal((await history("code")).length, 1);
  // Updates without a reported deviation are allowed too. Retries don't add points.
  assert.deepEqual((await history("reasoning-eval")).map(p => p.elo), [1012, 1000]);
  assert.deepEqual((await history("coding-eval")).map(p => p.elo), [1070]);
  assert.deepEqual((await get("arena/bots/agent?league=fast")).ratingHistory, []);
  assert.deepEqual((await get("arena/bots/agent?season=islets-minute")).ratingHistory, []);
  assert.equal((await save({ players: [{ ...players[0], rating: 1810 }], games: [] })).status, 200);
  assert.equal((await history("agent")).length, 3); // Same Elo, newly reported range.
  assert.deepEqual([agent.rating, agent.games, agent.wins, agent.draws, agent.losses], [1810, 2, 1, 1, 0]);
  assert.equal(after.find(p => p.id === "naval").losses, 1);
  const feed = "arena/games?league=minute&filter=";
  const page = await get(feed + "agent&limit=1&offset=1");
  assert.equal(page.total, 2);
  assert.equal(page.games.length, 1);
  assert.equal(page.games[0].seats[0].name, "AGENT");
  assert.deepEqual(page.games[0].seats.map(p => p.rating), [1810, 1330]);
  assert.equal(page.games[0].startedAt, null);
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
function localDatabase(through = Infinity, skip = "") {
  const db = new DatabaseSync(":memory:");
  const migrations = new URL("./drizzle/", import.meta.url);
  const migrate = file => db.exec(readFileSync(new URL(file, migrations), "utf8"));
  // Historical fixture cutoffs restrict the published games, not the columns
  // that the current bot profile queries.
  for (const file of readdirSync(migrations).filter(n => n !== skip && n.endsWith(".sql") &&
    (parseInt(n, 10) <= through || n.endsWith("_arena_start_times.sql") || n.endsWith("_upload_leagues.sql")
      || n.endsWith("_autoplay_settings.sql"))).sort())
    migrate(file);
  return {
    migrate,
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

  const started = 1797894588;
  const games = [game("forager", "supply", 1001, 1, { replay: replay(`{"type":"header","started":${started}}\n{}\n`) }),
    game("supply", "forager", 1001, 2), game("naval", "supply", 1002, 0)];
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
  assert.deepEqual(forager.games.map(g => g.startedAt), [started * 1000, null]);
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
  const people = async () => (await (await call("arena/bots/naval?season=islets-3&name=Naval")).json()).people;
  assert.deepEqual((await people()).map(g => [g.id, g.player, g.playerId, g.outcome, g.round, g.playerType]),
    [["g1", "Ana", id, "win", 30, "human"]]);
  const feed = await (await call("arena/games?league=fast")).json();
  assert.equal(feed.total, 5);
  const tournament = feed.games.find(g => g.replay.endsWith("/" + games[0].name));
  assert.equal(tournament.startedAt, started * 1000);
  const personal = feed.games.find(g => g.replay === "/api/games/g1/replay");
  assert.equal(personal.startedAt, 1);
  assert.deepEqual(personal.seats.map(p => p.rating), [null, ranked.opponentElo("islets", "naval")]);
  assert.deepEqual(await (await call("arena/games?league=fast&preview=1&limit=1")).json(), { games: feed.games.slice(0, 1) });
  assert.equal((await (await call("arena/bots/naval?season=islets-minute&name=Naval")).json()).people.length, 0);
  // A hosted bot also uses the API, but its opponent is the person on the Play page.
  env.DB.prepare("UPDATE games SET api_revision = 1 WHERE id = 'g1'").run();
  assert.equal((await people())[0].playerType, "code");
  env.DB.prepare("UPDATE games SET hosted_bot = 'naval' WHERE id = 'g1'").run();
  assert.equal((await people())[0].playerType, "human");
});
