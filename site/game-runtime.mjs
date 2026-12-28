import Engine from "../web/engine.js";
import Kit from "../web/kit.js";
import TurnReport from "../web/turn-report.js";

// One engine instance per request. Only private checkpoints and bot memory
// cross request boundaries. Replay records keep the browser's existing format.
const blankTurn = (round, player) => ({
  type: "turn", round, player, orders: [], rejected: 0, time_ms: 0, used_ms: 0, bank_ms: 0,
});
export const opponents = { greedy: "Greedy", random: "Random" };
export const maps = { islets: "Islets", micro: "Micro" };

// A saved match from before we kept the starting cities can be mid-turn.
// A used city with no build order must have been captured. If a build may
// have been rejected, leave the reason unknown until the next turn.
function restoreCityOwnership(board, turn) {
  const builds = new Set();
  for (const line of turn.orders) {
    const [op, id] = line.trim().split(/\s+/);
    if (op === "B") builds.add(Number(id));
  }
  return board.cities.map(([owner, , , used], id) => {
    if (!used) return owner === turn.player;
    if (!builds.has(id)) return false;
    return turn.rejected ? null : true;
  });
}

export class Match {
  constructor(runtime) {
    this.engine = runtime.engine();
    this.bots = runtime.bots;
    this.configs = runtime.configs;
    this.steps = 0;
    this.turns = new Map();
  }
  start(map, bot, seed, name, secondPlayer) {
    const setup = this.engine.setup(this.configs[map] + "\nseed = " + seed);
    const header = { type: "header", ...this.engine.versions(), map: "seed:" + seed, seed,
      players: secondPlayer === undefined ? [{ name, command: "Bitbath API" }, { name: opponents[bot], command: bot }] :
        [name, secondPlayer].map(name => ({ name, command: "a person in the browser" })), setup };
    this.engine.load(setup.join("\n"), "");
    this.world = new Kit.World(setup);
    this.state = { bot, memory: bot === "random" ? seed : 0, seq: 0 };
    this.begin(1);
    return header;
  }
  restore(header, state) {
    this.engine.load(header.setup.join("\n"), "");
    this.world = new Kit.World(header.setup);
    this.engine.call("bb_restore", state.checkpoint);
    this.state = state;
    if (state.bot === null && !state.ownedAtStart)
      state.ownedAtStart = restoreCityOwnership(this.engine.seek(0), state.turn);
    // A game saved before reports were introduced can still be at the
    // beginning of the opponent's turn, with a reliable starting position.
    if (state.bot === null && !state.waiting && !state.turn.orders.length)
      state.waiting = TurnReport.snapshot(this.world, 3 - state.turn.player, this.engine.seek(0));
  }
  begin(player) {
    this.engine.push("T " + player);
    this.steps++;
    this.state.seq++;
    const lines = this.engine.turnMessage();
    const round = Number(lines[0].split(" ")[1]);
    this.state.turn = blankTurn(round, player);
    this.turns.set(this.state.seq, this.state.turn);
    // Only a committed handoff can replace a player's private recap. Polls
    // and reversible orders during the turn leave both reports untouched.
    if (this.state.bot === null) {
      const board = this.engine.seek(this.steps);
      // Both a build and a capture set the same flag on the live city.
      // Keep the original ownership through orders, saves and undo.
      this.state.ownedAtStart = board.cities.map(([owner]) => owner === player);
      if (this.state.seq > 1) {
        const after = TurnReport.snapshot(this.world, player, board);
        (this.state.reports ??= {})[player] = TurnReport.report(this.state.waiting, after, lines);
      }
      this.state.waiting = TurnReport.snapshot(this.world, 3 - player, board);
    }
  }
  order(line) {
    const reply = this.engine.push("O " + line);
    this.steps++;
    this.state.turn.orders.push(line);
    if (reply.at(-1)?.startsWith("ERR")) this.state.turn.rejected++;
    this.turns.set(this.state.seq, this.state.turn);
    if (reply.at(-1) === "OK captured") this.checkResult();
    return reply;
  }
  checkResult() {
    const tip = this.engine.seek(this.steps);
    if (!tip.outcome) return;
    const [winner, reason] = tip.outcome;
    this.result = { type: "result", winner, reason, round: tip.round,
      cities: [1, 2].map(p => tip.cities.filter(c => c[0] === p).length),
      units: [1, 2].map(p => tip.units.filter(u => u[1] === p).length), stderr: ["", ""] };
  }
  endTurn() {
    if (this.engine.end()) this.checkResult();
  }
  // Only the authenticated Play page opts into undo. Keep one private
  // checkpoint for the reversible part of the turn, never one per order.
  play(orders, endTurn, manual = false) {
    const { turn, checkpoint } = this.state;
    const before = manual && !endTurn && checkpoint ? this.engine.seek(this.steps).vis : null;
    const start = this.state.undo || { checkpoint, offset: turn.orders.length };
    delete this.state.undo;
    const replies = [];
    for (const order of orders) {
      if (this.result) break;
      replies.push({ order, reply: this.order(order) });
    }
    if (!endTurn || this.result) {
      if (before && !this.result && replies.every(({reply}) => reply.length === 1 && reply[0].startsWith("OK")) &&
          Engine.sameSight(before, this.engine.seek(this.steps).vis, turn.player)) this.state.undo = start;
      return replies;
    }
    this.endTurn();
    if (this.result) return replies;
    if (this.state.bot === null) {
      this.begin(3 - this.state.turn.player);
      return replies;
    }
    this.begin(2);
    const greedy = this.state.bot === "greedy";
    const bot = greedy ? new this.bots.GreedyBot() : new this.bots.RandomBot(this.state.memory);
    bot.init(this.engine.initMessage(2));
    if (greedy) bot.builds = this.state.memory;
    bot.turn(this.engine.turnMessage(), line => {
      if (this.result) return null;
      if (line.startsWith("D ")) return [];
      return this.order(line);
    });
    this.state.memory = greedy ? bot.builds : bot.random.state();
    if (!this.result) this.endTurn();
    if (!this.result) this.begin(1);
    return replies;
  }
  // Called on a freshly restored match. Reapply the retained orders so the
  // referee, replay, next unit id and opponent's eventual report all agree.
  undo(count) {
    const { undo, turn, seq } = this.state;
    if (!undo || !Number.isSafeInteger(count) || count < 1 || count > turn.orders.length - undo.offset) return false;
    this.engine.call("bb_restore", undo.checkpoint);
    const keep = turn.orders.slice(undo.offset, -count);
    turn.orders.length = undo.offset;
    for (const line of keep) this.order(line);
    if (!keep.length) delete this.state.undo;
    this.turns.set(seq, turn);
    return true;
  }
  snapshot() {
    if (this.result) return null;
    this.engine.ex.bb_checkpoint();
    this.state.checkpoint = this.engine.out();
    if (this.state.bot === null) return JSON.stringify(this.state);
    const tip = this.engine.seek(this.steps);
    this.state.view = { observation: this.engine.turnMessage(),
      ownUnits: tip.units.filter(u => u[1] === 1).map(u => ({
        id: u[0], type: u[2], q: u[3], r: u[4], hp: u[5], mp: u[6],
        acted: !!(u[7] & 1), moved: !!(u[7] & 2), fresh: !!(u[7] & 4),
      })) };
    return JSON.stringify(this.state);
  }
}
