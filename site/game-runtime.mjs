// One engine instance per request. Only the private checkpoint and bot memory
// cross request boundaries. Replay records keep the browser's existing format.
const blankTurn = (round, player) => ({
  type: "turn", round, player, orders: [], rejected: 0, time_ms: 0, used_ms: 0, bank_ms: 0,
});
export const opponents = { greedy: "Greedy", random: "Random" };
export const maps = { islets: "Islets", micro: "Micro" };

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
    this.state = { bot, memory: bot === "random" ? seed : 0, seq: 0 };
    this.begin(1);
    return header;
  }
  restore(header, state) {
    this.engine.load(header.setup.join("\n"), "");
    this.engine.call("bb_restore", state.checkpoint);
    this.state = state;
  }
  begin(player) {
    this.engine.push("T " + player);
    this.steps++;
    this.state.seq++;
    const round = Number(this.engine.turnMessage()[0].split(" ")[1]);
    this.state.turn = blankTurn(round, player);
    this.turns.set(this.state.seq, this.state.turn);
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
  play(orders, endTurn) {
    const replies = [];
    for (const order of orders) {
      if (this.result) break;
      replies.push({ order, reply: this.order(order) });
    }
    if (!endTurn || this.result) return replies;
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
