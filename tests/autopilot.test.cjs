// Run after scripts/build_web.py: node --test tests/autopilot.test.cjs
//
// Plays whole games with the play page's autopilot (web/autopilot.js) the
// way the page does: each turn is planned from the player's view without
// being played, then its orders are given to the engine one by one, and
// planned again from there if one didn't do what the plan foresaw.
//
// AUTOPILOT_LOG=1 prints how each game went.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const web = path.resolve(__dirname, "../web");
const Kit = require(path.join(web, "kit.js"));
const Bots = require(path.join(web, "bots.js"));
const Autopilot = require(path.join(web, "autopilot.js"));

/** The page's engine, loaded as the page loads it. */
async function newEngine() {
  const context = vm.createContext({ WebAssembly, TextEncoder, TextDecoder, atob, console });
  for (const name of ["bitbath_wasm.js", "engine.js"]) {
    vm.runInContext(fs.readFileSync(path.join(web, name), "utf8"), context, { filename: name });
  }
  return vm.runInContext("BitbathEngine.create()", context);
}

const config = (/** @type {string} */ name) => fs.readFileSync(path.resolve(__dirname, "../configs", name + ".toml"), "utf8");

/** A player that gives no orders. */
const idle = () => ({ init() {}, turn() {} });

/**
 * Plays a game to its end. A player is "autopilot", or a bot with the kit's
 * init and turn. Returns the outcome and what the autopilot's orders did.
 * @param {string} setupConfig @param {any[]} players
 */
async function play(setupConfig, players) {
  const engine = await newEngine();
  const setup = engine.setup(setupConfig);
  engine.load(setup.join("\n"), "");
  const world = new Kit.World(setup);
  let steps = 0;
  let over = false;
  const stats = { orders: 0, rejected: /** @type {string[]} */ ([]), surprises: 0, replans: 0, turns: 0 };
  const push = (/** @type {string} */ line) => {
    const reply = engine.push(line);
    steps++;
    return reply;
  };
  /** Whether an order just ended the game: only taking a player's last city does, mid-turn. @param {string[]} reply */
  const ended = (reply) => reply[reply.length - 1] === "OK captured" && !!engine.seek(steps).outcome;
  players.forEach((p, i) => p !== "autopilot" && p.init(engine.initMessage(i + 1)));
  for (let turn = 0; !over; turn++) {
    const player = (turn % 2) + 1;
    push("T " + player);
    const lines = engine.turnMessage(0, 0);
    const who = players[player - 1];
    if (who === "autopilot") {
      stats.turns++;
      const skip = new Set();
      for (let again = 0; again < 30 && !over; again++) {
        const view = Kit.View.fromState(world, engine.seek(steps), player);
        const { steps: planned } = Autopilot.plan(world, view, skip);
        if (!planned.length) break;
        let replan = false;
        for (const step of planned) {
          const reply = push("O " + step.line);
          const last = reply[reply.length - 1] || "";
          stats.orders++;
          if (ended(reply)) over = true;
          if (last.startsWith("ERR")) {
            stats.rejected.push(step.line + " -> " + last);
            skip.add(Autopilot.subject(step.line));
          }
          // A reply that shows more than the plan knew calls for a new plan.
          if (!Autopilot.asForeseen(step, last) || reply.length > 1) {
            if (!Autopilot.asForeseen(step, last)) stats.surprises++;
            replan = true;
            break;
          }
          if (over) break;
        }
        if (!replan) break;
        stats.replans++;
      }
    } else {
      who.turn(lines, (/** @type {string} */ line) => {
        if (line.startsWith("D ")) return [];
        if (over) return null;
        const reply = push("O " + line);
        if (ended(reply)) over = true;
        return reply;
      });
    }
    if (!over && engine.end()) over = true;
  }
  const state = engine.seek(steps);
  const [winner, reason] = state.outcome || [0, "none"];
  const result = { winner, reason, round: state.round, ...stats };
  if (process.env.AUTOPILOT_LOG) console.log(JSON.stringify({ ...result, rejected: result.rejected.slice(0, 5) }));
  return result;
}

// For trying a change to the autopilot against more games than the tests below play.
module.exports = { play, config, idle };

test("the autopilot takes the last city of an opponent that does nothing, across the water", async () => {
  for (const seed of [1001, 1002, 1003]) {
    const game = await play(config("islets") + "\nseed = " + seed, ["autopilot", idle()]);
    assert.deepEqual(game.rejected, [], "seed " + seed);
    assert.deepEqual([game.winner, game.reason], [1, "elimination"], "seed " + seed + " ended in round " + game.round);
  }
});

test("the autopilot plays either side", async () => {
  const game = await play(config("islets") + "\nseed = 1004", [idle(), "autopilot"]);
  assert.deepEqual(game.rejected, []);
  assert.deepEqual([game.winner, game.reason], [2, "elimination"]);
});

test("the autopilot beats random orders under the default rules", async () => {
  for (const seed of [7, 8, 9]) {
    const game = await play(config("small") + "\nseed = " + seed, ["autopilot", Bots.list.find((b) => b.id === "random").create(seed)]);
    assert.deepEqual(game.rejected, [], "seed " + seed);
    assert.equal(game.winner, 1, "seed " + seed + ": " + game.reason + " in round " + game.round);
  }
});

test("a turn's plan is what the engine then does, when nothing is hidden", async () => {
  // Against a player with no units in the way, every order goes as foreseen.
  const game = await play(config("micro") + "\nseed = 5", ["autopilot", idle()]);
  assert.deepEqual(game.rejected, []);
  assert.equal(game.winner, 1);
});

// Tasks (MANIFEST in autopilot.js): the units the player gave a task to,
// played on their own at the start or end of the player's turn.

/**
 * Plays some turns of a game in which player 1 gives orders only through
 * the autopilot's tasks, and player 2 none. Returns each of player 1's
 * orders with its reply's last line, the engine, and the step count.
 * @param {string} setupConfig @param {number} turns
 * @param {(world: any, view: any) => any} pilot player 1's tasks and markers, from its view at the start
 */
async function playTasks(setupConfig, turns, pilot) {
  const engine = await newEngine();
  const setup = engine.setup(setupConfig);
  engine.load(setup.join("\n"), "");
  const world = new Kit.World(setup);
  let steps = 0;
  const push = (/** @type {string} */ line) => {
    steps++;
    return engine.push(line);
  };
  /** @type {any} */
  let tasks = null;
  /** @type {{line: string, reply: string, turn: number, step: number}[]} */
  const orders = [];
  /** @type {Map<number, string>[]} */
  const handBacks = [];
  for (let turn = 0; turn < turns; turn++) {
    const player = (turn % 2) + 1;
    push("T " + player);
    engine.turnMessage(0, 0);
    if (player === 1) {
      const skip = new Set();
      for (let again = 0; again < 10; again++) {
        const view = Kit.View.fromState(world, engine.seek(steps), 1);
        tasks = tasks || pilot(world, view);
        const planned = Autopilot.plan(world, view, skip, { mode: "tasks", ...tasks });
        handBacks.push(planned.handBack);
        let replan = false;
        for (const step of planned.steps) {
          const reply = push("O " + step.line);
          const last = reply[reply.length - 1] || "";
          orders.push({ line: step.line, reply: last, turn, step: steps });
          if (last.startsWith("ERR")) skip.add(Autopilot.subject(step.line));
          if (!Autopilot.asForeseen(step, last) || reply.length > 1) {
            replan = true;
            break;
          }
        }
        if (!replan) break;
      }
    }
    engine.end();
  }
  return { orders, handBacks, engine, steps, world };
}

/** Player 1's wagon, and the site nearest it, from a view. @param {any} view */
function wagonAndSite(view) {
  const wagon = view.myUnits().find((/** @type {any} */ u) => u.type === "W");
  const site = view.sites.slice().sort((/** @type {any} */ a, /** @type {any} */ b) => Kit.distance(a.hex, wagon.hex) - Kit.distance(b.hex, wagon.hex))[0];
  return { wagon, site };
}

test("a wagon told to gather from a site brings its wheat to the city it was told, and no other unit moves", async () => {
  /** @type {any} */
  let picked = null;
  const game = await playTasks(config("islets") + "\nseed = 1001", 40, (world, view) => {
    const { wagon, site } = wagonAndSite(view);
    const home = view.cityAt(wagon.hex);
    picked = { wagon, site, home };
    return { assignments: { [wagon.id]: { task: "gather", slots: { from: { site: site.id }, to: { city: home.id } } } } };
  });
  const { wagon, site, home } = picked;
  assert.ok(game.orders.length > 0, "the wagon gave no orders");
  assert.deepEqual(game.orders.filter((o) => Autopilot.subject(o.line) !== "U" + wagon.id), [], "only the wagon gets orders");
  assert.deepEqual(game.orders.filter((o) => o.reply.startsWith("ERR")), [], "no order is refused");
  const loads = game.orders.filter((o) => o.line.startsWith("L "));
  const unloads = game.orders.filter((o) => o.line.startsWith("U "));
  assert.ok(loads.length >= 2 && unloads.length >= 2, loads.length + " loads and " + unloads.length + " unloads in 20 turns");
  // Where the wagon stood for each: every load on the site picked, and every unload into the city picked.
  const where = (/** @type {any} */ o) => {
    const unit = Kit.View.fromState(game.world, game.engine.seek(o.step), 1).units.get(wagon.id);
    return [unit.q, unit.r];
  };
  for (const o of loads) assert.deepEqual(where(o), [site.q, site.r], o.line + " in turn " + o.turn);
  for (const o of unloads) assert.deepEqual(where(o), [home.q, home.r], o.line + " in turn " + o.turn);
  // It takes each load straight to the city, instead of waiting on the site
  // for the wheat that grows there each round.
  const carrying = (/** @type {any} */ o) => {
    const unit = Kit.View.fromState(game.world, game.engine.seek(o.step - 1), 1).units.get(wagon.id);
    return unit.wheat + unit.bread;
  };
  for (const o of loads) assert.equal(carrying(o), 0, o.line + " in turn " + o.turn + " loads a wagon that already carries wheat");
  assert.ok(unloads[0].turn < 8, "the first wheat reaches the city in turn " + unloads[0].turn + ", not in the first 4 rounds");
  assert.deepEqual(game.handBacks.filter((h) => h.size), [], "the wagon is never handed back");
});

test("Islets 77905 offers Wagon 4 only sites and cities it can reach over land", async () => {
  const engine = await newEngine();
  const setup = engine.setup(config("islets") + "\nseed = 77905");
  engine.load(setup.join("\n"), "");
  const world = new Kit.World(setup);
  engine.push("T 1");
  const view = Kit.View.fromState(world, engine.seek(1), 1);
  const kit = new Kit.Kit(world, view);
  const wagon = view.units.get(4);
  const site = view.sites[0];
  const markers = [
    { id: 1, kind: "field", q: site.q + 2, r: site.r },
    { id: 2, kind: "field", q: view.sites[1].q, r: view.sites[1].r },
  ];
  const choices = () => Autopilot.MANIFEST.tasks.gather.choices(kit, wagon, markers);
  const plan = (/** @type {any} */ slots) => Autopilot.plan(world, view, [], {
    mode: "tasks", assignments: { 4: { task: "gather", slots } }, markers,
  });
  assert.ok(kit.distanceField([site.hex]).get(world.index(wagon.hex)) > wagon.mp);
  assert.deepEqual(choices().from().places.map(s => s.id), [0]);
  assert.deepEqual(choices().suggest({}), { from: { site: 0 }, to: { city: 0 } });
  assert.match(plan({}).status.get(4), /Site 0, for City 0/);
  for (const id of [1, 2, 3]) {
    const from = { site: id };
    assert.match(choices().from(from).error, /island/);
    assert.equal(choices().from(from).error, plan({ from }).handBack.get(4));
    assert.deepEqual(choices().suggest({ from }).from, { site: 0 });
  }
  assert.equal(choices().from({ marker: 1 }).error, "");
  assert.match(choices().from({ marker: 2 }).error, /within 2 hexes/);
  assert.match(choices().from({ marker: 3 }).error, /taken off/);
  assert.match(choices().to({ city: 1 }).error, /isn't yours/);
  view.cities[1].owner = 1;
  assert.match(choices().to({ city: 1 }).error, /island/);
  assert.equal(choices().to({ city: 1 }).error, plan({ to: { city: 1 } }).handBack.get(4));
  view.cities[0].owner = 2;
  assert.match(choices().to().error, /no city/);
  wagon.carrier = 5;
  assert.match(choices().from().error, /aboard/);
});

test("a wagon whose site an enemy stands on is handed back, with no orders", async () => {
  const engine = await newEngine();
  const setup = engine.setup(config("islets") + "\nseed = 1002");
  engine.load(setup.join("\n"), "");
  const world = new Kit.World(setup);
  engine.push("T 1");
  const view = Kit.View.fromState(world, engine.seek(1), 1);
  const { wagon, site } = wagonAndSite(view);
  view.units.set(999, new Kit.Unit(999, 2, "I", site.q, site.r, 100));
  const planned = Autopilot.plan(world, view, [], { mode: "tasks", assignments: { [wagon.id]: { task: "gather", slots: { from: { site: site.id } } } } });
  assert.deepEqual(planned.steps, []);
  assert.equal(planned.handBack.get(wagon.id), "An enemy is on Site " + site.id + ".");
});

test("a Field marker sends a wagon to the sites near it, and one with no site near is handed back", async () => {
  const engine = await newEngine();
  const setup = engine.setup(config("islets") + "\nseed = 1003");
  engine.load(setup.join("\n"), "");
  const world = new Kit.World(setup);
  engine.push("T 1");
  const view = Kit.View.fromState(world, engine.seek(1), 1);
  const { wagon, site } = wagonAndSite(view);
  const job = { [wagon.id]: { task: "gather", slots: { from: { marker: 7 } } } };
  const near = Autopilot.plan(world, view, [], { mode: "tasks", assignments: job, markers: [{ id: 7, kind: "field", q: site.q, r: site.r }] });
  assert.equal(near.handBack.size, 0);
  assert.match(near.status.get(wagon.id) || "", new RegExp("Site " + site.id + "\\b"));
  const far = Autopilot.plan(world, view, [], { mode: "tasks", assignments: job, markers: [{ id: 7, kind: "field", q: wagon.q, r: wagon.r + 40 }] });
  assert.match(far.handBack.get(wagon.id) || "", /within \d+ hexes of its Field marker/);
  const gone = Autopilot.plan(world, view, [], { mode: "tasks", assignments: job, markers: [] });
  assert.equal(gone.handBack.get(wagon.id), "Its Field marker has been taken off the map.");
});

test("with no tasks, playing the tasks gives no orders, and the whole turn leaves a unit with a task to it", async () => {
  const engine = await newEngine();
  const setup = engine.setup(config("islets") + "\nseed = 1004");
  engine.load(setup.join("\n"), "");
  const world = new Kit.World(setup);
  engine.push("T 1");
  const view = Kit.View.fromState(world, engine.seek(1), 1);
  assert.deepEqual(Autopilot.plan(world, view, [], { mode: "tasks" }).steps, []);
  const { wagon, site } = wagonAndSite(view);
  const assignments = { [wagon.id]: { task: "gather", slots: { from: { site: site.id } } } };
  const tasksOnly = Autopilot.plan(world, view, [], { mode: "tasks", assignments });
  const whole = Autopilot.plan(world, view, [], { mode: "all", assignments });
  const wagonOrders = (/** @type {any} */ p) => p.steps.filter((/** @type {any} */ s) => Autopilot.subject(s.line) === "U" + wagon.id).map((/** @type {any} */ s) => s.line);
  assert.ok(tasksOnly.steps.length > 0);
  assert.deepEqual(wagonOrders(whole), wagonOrders(tasksOnly));
  assert.ok(whole.steps.length > tasksOnly.steps.length, "the whole turn moves the other units too");
});
