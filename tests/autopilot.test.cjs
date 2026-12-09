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
