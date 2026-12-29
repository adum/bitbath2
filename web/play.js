// @ts-check
// Playing Bitbath in the page: a human against one of the built-in bots
// (bots.js). The game runs in the viewer's engine and is shown by the viewer
// (viewer.js) as a replay that grows, through the human's fog of war. This
// file runs the turns, and turns clicks and keys into the human's orders.
/* global BitbathEngine, BitbathRules, BitbathKit, BitbathBots, BitbathPieces, BitbathSounds, BitbathTurnReport, BitbathRecap, GameRecording, PlayerAccount, ISLETS_STANDINGS, RankedMaps, BitbathLeagues, TypeTips */
"use strict";

(function () {
  /** @type {any} */ const V = /** @type {any} */ (window).bitbathViewer;
  /** @type {any} */ const Kit = BitbathKit;
  /** @type {any} */ const Bots = BitbathBots;
  const v = V.state;
  const $ = V.$;
  const el = V.el;

  const { strategic } = BitbathRules;

  /**
   * The maps a game can be played on, as config lines like those in configs/.
   * Small is configs/small.toml. The ones with `rules: "strategic"` play the
   * strategic ruleset, and need an opponent that knows it. Islets is
   * configs/islets.toml, with its sites growing and holding half as much,
   * its clock giving 1 second a turn, rations at 2 bread, captures at 250
   * points, cavalry at 150, and transports moving 5. Islands is
   * configs/islands.toml, and Strategic is configs/strategic.toml.
   */
  const MAPS = [
    {
      id: "islets", name: "Islets", label: "Islets · ships and food", rules: "strategic",
      about: "The strategic rules on 24 × 18 hexes: bread instead of gold, wagons, rations, and ships. Each side has a home island with a port to take, and the richest sites are on the island between. 300 rounds.",
      config: BitbathRules.islets,
    },
    { id: "micro", name: "Micro", about: "12 × 8 hexes, 2 neutral cities, 80 rounds: a quick skirmish.", config: "map_width = 12\nmap_height = 8\nneutral_cities = 2\nround_limit = 80" },
    { id: "small", name: "Small", about: "20 × 14 hexes, 4 neutral cities, 80 rounds.", config: "map_width = 20\nmap_height = 14\nneutral_cities = 4\nround_limit = 80" },
    { id: "medium", name: "Medium", about: "28 × 20 hexes, 6 neutral cities, 120 rounds.", config: "map_width = 28\nmap_height = 20\nneutral_cities = 6\nround_limit = 120" },
    { id: "standard", name: "Standard", about: "40 × 30 hexes, 10 neutral cities, 200 rounds: what bots play, and a lot to run by hand.", config: "" },
    {
      id: "islands", name: "Islands", label: "Islands · ships and food", rules: "strategic",
      about: "The same islands at 40 × 30 hexes, with longer coasts and more sea to cross. 500 rounds.",
      config: strategic('map_layout = "islands"\nmap_width = 40\nmap_height = 30\nneutral_cities = 2\nsites = 4\nround_limit = 500'),
    },
    {
      id: "seas", name: "Seas", label: "Seas · ships and food", rules: "strategic",
      about: "The strategic rules on 30 × 22 hexes of land and sea: 8 neutral cities and 8 sites, some of them across the water. 400 rounds.",
      config: strategic("map_width = 30\nmap_height = 22\nneutral_cities = 8\nsites = 8\nwater_pct = 45\nround_limit = 400"),
    },
    {
      id: "strategic", name: "Strategic", label: "Strategic · ships and food", rules: "strategic",
      about: "The strategic ruleset in full: 80 × 60 hexes, 46 neutral cities, 32 sites, and up to 5,000 rounds. A very long game by hand.",
      config: strategic("map_width = 80\nmap_height = 60\nneutral_cities = 46\nsites = 32\nwater_pct = 45\nround_limit = 5000"),
    },
  ];

  /**
   * How long a bot on disk may take over a turn, in ms. The page keeps no
   * clock (SPEC §7), so this is only there to end a game with a bot that hangs.
   */
  const BOT_TURN_MS = 30000;

  /** Why a bot on disk can't go on: `reason` is the forfeit's (SPEC §6.4), and the message says what happened. */
  class BotFailure extends Error {
    /** @param {string} reason @param {string} message */
    constructor(reason, message) {
      super(message);
      this.reason = reason;
    }
  }

  /**
   * A bot on disk, run by `bitbath serve` (SPEC §5). It is a player like the
   * built-in ones: the page hands it the init and turn messages, and it
   * sends back order lines. Here those lines go to a process, through the
   * server, one request for each line the bot sends.
   */
  class RemoteBot {
    /** @param {string} name @param {string} command */
    constructor(name, command) {
      this.name = name;
      this.command = command;
      this.session = "";
      /** What the bot wrote to stderr since it was last taken. */ this.stderr = "";
      /** Its turn messages carry a clock, since it may plan its time by it. */ this.clock = true;
      /** How long it has to answer the init message, in ms. */ this.initMs = 10000;
    }

    /** @param {string} path @param {string[]} lines @returns {Promise<any>} */
    async call(path, lines) {
      let res;
      try {
        res = await fetch("/api/" + path, { method: "POST", body: lines.join("\n") });
      } catch (e) {
        throw new BotFailure("crash", "bitbath serve stopped answering");
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new BotFailure("crash", data.error || "bitbath serve answered " + res.status);
      if (data.stderr) this.stderr += data.stderr;
      return data;
    }

    /** Starts the bot's process. */
    async connect() {
      this.session = (await this.call("start?bot=" + encodeURIComponent(this.name), [])).session;
    }

    /**
     * Writes lines to the bot, then reads its next line.
     * @param {string[]} lines @param {number} deadline when to stop waiting, as performance.now() counts
     * @param {string} late the forfeit's reason if the line doesn't come in time
     */
    async read(lines, deadline, late) {
      const wait = Math.max(0, Math.round(deadline - performance.now()));
      const data = await this.call("io?session=" + this.session + "&wait=" + wait, lines);
      if (data.eof) throw new BotFailure(data.reason || "crash", "the bot " + (data.note || "stopped"));
      if (data.timeout) throw new BotFailure(late, late === "init" ? "the bot sent no READY in time" : "the bot didn't end its turn within " + BOT_TURN_MS / 1000 + " seconds");
      return data;
    }

    /** @param {string[]} lines */
    async init(lines) {
      const deadline = performance.now() + this.initMs;
      let pending = lines;
      for (;;) {
        const data = await this.read(pending, deadline, "init");
        pending = [];
        if (data.line !== undefined && data.line.trim() === "READY") return;
      }
    }

    /** @param {string[]} lines @param {(line: string) => string[] | null} send */
    async turn(lines, send) {
      const deadline = performance.now() + BOT_TURN_MS;
      let pending = lines;
      for (;;) {
        const data = await this.read(pending, deadline, "hang");
        pending = [];
        if (data.long !== undefined) {
          // As the runner answers a line over the limit (SPEC §6.6).
          if (!data.long.startsWith("D")) pending = ["ERR limit lines may be at most 1024 bytes"];
          continue;
        }
        const line = data.line.trim();
        if (!line) continue;
        if (line.split(/\s+/)[0] === "END") return;
        const reply = send(line);
        if (!reply) return;
        pending = reply;
      }
    }

    takeStderr() {
      const text = this.stderr;
      this.stderr = "";
      return text;
    }

    /** Stops the bot's process, after sending it some last lines. @param {string[]} [lines] */
    async stop(lines) {
      const session = this.session;
      this.session = "";
      if (!session) return;
      remotes.delete(this);
      try {
        await this.call("stop?session=" + session, lines || []);
      } catch (e) {
        // The bot is gone either way.
      }
    }
  }

  /** The bots on disk now running, to stop them when the page goes away. @type {Set<RemoteBot>} */
  const remotes = new Set();
  window.addEventListener("pagehide", () => {
    for (const bot of remotes) if (bot.session) navigator.sendBeacon("/api/stop?session=" + bot.session);
  });

  /** How long the opponent's turn takes to play out on the map, in ms. */
  const TURN_MS = 700;

  /**
   * The least time the opponent's turn takes, in ms, from the human ending
   * theirs, so that its banner is seen even when the bot answers at once
   * and none of its moves are in sight: see Game.announce().
   */
  const HANDOVER_MS = 650;

  /**
   * With supply on, a unit is marked as short of rations when what it
   * carries wouldn't last this many turns of marching and fighting.
   */
  const HUNGRY_TURNS = 4;

  /** The brief lift and highlight on selection. CSS turns the rings after the board settles. */
  const SELECT_MS = 210;
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

  /* global BitbathAutopilot, BitbathRoutes */
  /** The autopilot, which can play the human's side (autopilot.js). */
  const Pilot = BitbathAutopilot;

  /**
   * The autopilot's speeds, by the values of the speed menu. `order` is how
   * long it waits after each order, in ms: at 0 it gives a turn's orders at
   * once, and they play out on the map as one slide of `slide` ms. `turn` is
   * how long the opponent's turn takes to play out while it runs, and `rest`
   * how long it waits before each turn of its own.
   * @type {Record<string, {order: number, slide: number, turn: number, rest: number}>}
   */
  const PILOT_SPEEDS = {
    slow: { order: 600, slide: 0, turn: TURN_MS, rest: 500 },
    normal: { order: 220, slide: 0, turn: TURN_MS, rest: 250 },
    fast: { order: 0, slide: 200, turn: 200, rest: 30 },
  };

  /** The speed chosen for the autopilot is kept in this browser. */
  let pilotSpeedName = "normal";

  /** The speed chosen for the autopilot. */
  const pilotSpeed = () => PILOT_SPEEDS[pilotSpeedName] || PILOT_SPEEDS.normal;

  /** Keeps a choice about the autopilot in this browser, as the pieces and the volume are kept. @param {string} key @param {string} value */
  function keepPilot(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch (e) {
      // A browser that keeps nothing: it lasts as long as the page.
    }
  }

  /** How often the autopilot plans a turn again, at most, after orders that showed it something new. */
  const PILOT_PLANS = 30;

  /** The color of the orders the autopilot suggests: one that no player, terrain or trail has. */
  const PILOT_COLOR = "#c05cf0";

  // Tasks (Pilot.MANIFEST): what the human tells the autopilot to have some
  // units do every turn, and the markers they put on the map for it. Each
  // game's are kept in this browser, under the game's id.
  const TASKS_KEY = "bitbath.tasks.";
  /** When units with tasks act in the human's turn: "start" or "end". It's kept in this browser. */
  let taskTiming = "start";
  try {
    if (localStorage.getItem("bitbath.tasks.timing") === "end") taskTiming = "end";
  } catch (e) {
    // A browser that keeps nothing: they act at the start.
  }

  /** A turn's planned orders in words, such as "5 moves, 2 attacks and 1 build". @param {{op: string}[]} steps */
  function planWords(steps) {
    const names = { M: "move", A: "attack", C: "capture", B: "build", L: "load", U: "unload" };
    const parts = [];
    for (const [op, name] of Object.entries(names)) {
      const n = steps.filter((s) => s.op === op).length;
      if (n) parts.push(n + " " + name + (n === 1 ? "" : "s"));
    }
    return parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts.join("");
  }

  /** What a load or unload moves, in words, such as "30 wheat". @param {{wheat: number, bread: number}} cargo */
  function cargoWords(cargo) {
    const parts = [];
    if (cargo.wheat) parts.push(cargo.wheat + " wheat");
    if (cargo.bread) parts.push(cargo.bread + " bread");
    return parts.join(" and ") || "nothing";
  }

  /** @param {number} ms */
  const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

  /** The stats a replay's result keeps for each player. */
  const newStats = () => ({ turns: 0, orders: 0, invalid: 0, late: 0, timeouts: 0, missed_turns: 0, think_ms: 0, max_think_ms: 0, debug_dropped: 0 });

  const OCCUPIED_CITY = { label: "Occupied", reason: "Clear the city of enemy units to build." };

  /** @type {Game | null} */
  let current = null;

  /** One game, from its first turn until it ends or something else is opened. The viewer calls it as `v.play`. */
  class Game {
    /** @param {number} human the human's player number @param {any} bot the opponent: a player as in kit.js @param {string} botName */
    constructor(human, bot, botName) {
      this.human = human;
      this.bot = bot;
      this.botName = botName;
      this.mapName = "";
      this.recording = null;
      this.turnNumber = 0;
      /** Set by the viewer when the game has ended. */ this.over = false;
      /** Set when a replay or another game takes this one's place. */ this.closed = false;
      /** Not taking orders: the opponent is moving. */ this.busy = true;
      /** What the human saw of the opponent's last turn, as the viewer's marks. @type {any[]} */ this.seen = [];
      this.recap = new BitbathRecap(this);
      /** @type {any} */ this.world = null;
      /** One entry per human action, even when it sends several orders.
       * @type {ReturnType<Game["undoPoint"]>[]} */ this.undoStack = [];
      /** @type {ReturnType<Game["undoPoint"]> | null} */ this.pendingUndo = null;
      this.undoing = false;
      this.undoReason = "";
      /** The human's view of the state shown, and the helpers on it. @type {any} */ this.kit = null;
      /** Our cities with an enemy on the city hex. @type {Set<number>} */ this.occupiedCities = new Set();
      /** The first unit anchors the selection when several are picked.
       * @type {{hex: number[], unit: number | null, group?: number[]} | null} */ this.sel = null;
      /** The selected transport, its passengers and their immediate landing orders.
       * @type {ReturnType<Game["transportSelection"]>} */ this.manifest = null;
      /** The spot that started a run of clicks, even after cycling off that token.
       * @type {{x: number, y: number, target: number | null} | null} */ this.stackClick = null;
      /** Destinations, never blind orders for later turns. @type {Map<number, {to: number[], after: number}>} */
      this.routes = new Map();
      /** Shortest paths for the current view only. @type {any} */ this.paths = null;
      /** A group order is in progress. */ this.marching = false;
      /** Treat the next tap as a move even when the destination has friendly units. */ this.touchMove = false;
      this.stopOrders = false;
      /** Where the picked unit can move, by hex index: see Kit.reachable. @type {Map<number, string>} */ this.reach = new Map();
      /** Selected units that can reach each hex this turn, including units already there.
       * @type {Map<number, Set<number>>} */ this.inRange = new Map();
      /** The enemy units the picked unit can attack. @type {any[]} */ this.targets = [];
      /** The enemy units it can attack this turn after a move, each with the hex to attack from. @type {{t: any, from: number[]}[]} */ this.chase = [];
      /** Selected tokens on the board. @type {Set<number>} */
      this.ringIds = new Set();
      this.selectionKey = "";
      this.selectionStart = 0;
      this.animatingSelection = false;
      this.lift = 0;
      /** Cached while the selection and view stay put. @type {ReturnType<Game["buildReachPaths"]> | null} */
      this.reachPaths = null;
      /** @type {Set<number>} */ this.zoc = new Set();
      /** The ids of the human's units with something left to do. @type {number[]} */ this.ready = [];
      /** Why the last order didn't do what was asked, if it didn't. */ this.problem = "";
      /** What went wrong with a bot on disk, if that ended the game. */ this.failNote = "";
      /** What the attack forecast on show was worked out from, so it is built once. */ this.forecastKey = "";
      /** The turn being played: its record in the replay. @type {any} */ this.turn = null;
      this.turnStart = 0;
      this.stats = [newStats(), newStats()];
      // The autopilot (autopilot.js).
      /** The orders it suggests for this turn, or still has to give: see Pilot.plan. Null with none on show. @type {any[] | null} */ this.plan = null;
      /** Whether it is playing: "turn" for the rest of this turn, "run" for every turn until it is paused, "" if not. */ this.auto = "";
      /** It is giving orders now, so the human can't. */ this.piloting = false;
      /** What an order of its was refused for this turn, as Pilot.subject names it. It leaves those alone. @type {Set<string>} */ this.balked = new Set();
      /** How many of this turn's orders it gave. */ this.piloted = 0;
      /** The order of the plan pointed at in the card's list: the map shows it alone. @type {any} */ this.planHover = null;
      /** The turn the banner last announced, as its number and player: see announce(). */ this.announced = "";
      // Tasks: see Pilot.MANIFEST.
      /** The human's tasks by unit id, their markers, and the id the next marker gets. @type {{assignments: Record<string, {task: string, slots?: any}>, markers: {id: number, kind: string, q: number, r: number}[], next: number}} */
      this.tasks = { assignments: {}, markers: [], next: 1 };
      /** The key they were last kept under in this browser: see tasksKey(). */ this.tasksFor = "";
      /** What each unit's task last said it was doing, by id. @type {Map<number, string>} */ this.taskStatus = new Map();
      /** The units whose tasks handed them back this turn, with why. @type {Map<number, string>} */ this.handedBack = new Map();
      /** The units the human gave orders to this turn: their tasks wait for the next. @type {Set<number>} */ this.handled = new Set();
      /** The units whose tasks have had their go this turn. @type {Set<number>} */ this.tasksDone = new Set();
      /** A route being edited is separate from the saved task until Save.
       * @type {{unit: number, slot: string, task: string, slots: Record<string, any>} | null} */
      this.picking = null;
      /** The kind of marker being put on the map, or "". */ this.marking = "";
    }

    // Turns.

    /**
     * Starts a player's turn and returns its turn message.
     * @param {number} player @param {boolean} [clock] whether the message carries a clock: the rules' time for a turn that uses none of the bank
     * @returns {string[]}
     */
    begin(player, clock) {
      this.clearUndo();
      this.turn = { type: "turn", round: 0, player, time_ms: 0, bank_ms: 0, used_ms: 0, orders: [], rejected: 0 };
      V.append("T " + player, this.turn);
      this.turnStart = performance.now();
      const c = this.world.c;
      const league = v.replay.header.league;
      const previous = clock && league && v.replay.turns.findLast(t => t.player === player && t.ended);
      const { bank, time } = clock && league ? RankedMaps.turnClock(league, c, previous) :
        { bank: clock ? c.time_bank_ms || 5000 : 0, time: clock ? (c.time_bank_ms || 5000) + (c.time_increment_ms || 1000) : 0 };
      this.turn.time_ms = time;
      this.turn.bank_ms = bank;
      const lines = v.engine.turnMessage(time, bank);
      this.turn.round = Number(lines[0].split(/\s+/)[1]);
      this.turnNumber++;
      this.recording?.turn(this.turnNumber, this.turn);
      return lines;
    }

    /** Runs an order of the current turn and returns its reply lines. @param {string} line @returns {string[]} */
    send(line) {
      const reply = V.append("O " + line);
      if (this.turn.player === this.human) this.trackReply(reply);
      const stats = this.stats[this.turn.player - 1];
      stats.orders++;
      if ((reply[reply.length - 1] || "").startsWith("ERR")) {
        this.turn.rejected++;
        stats.invalid++;
      }
      this.recording?.turn(this.turnNumber, this.turn);
      return reply;
    }

    /** Ends the current turn. Returns whether that ended the game. */
    end() {
      this.clearUndo();
      const turn = this.turn;
      const stats = this.stats[turn.player - 1];
      turn.used_ms = Math.round(performance.now() - this.turnStart);
      turn.ended = true;
      if (turn.player !== this.human) {
        if (this.bot.random?.state) turn.botMemory = this.bot.random.state();
        else if (Number.isInteger(this.bot.builds)) turn.botMemory = this.bot.builds;
      }
      stats.turns++;
      stats.think_ms += turn.used_ms;
      stats.max_think_ms = Math.max(stats.max_think_ms, turn.used_ms);
      this.recording?.turn(this.turnNumber, turn);
      return v.engine.end();
    }

    async botTurn(resuming = false) {
      const started = performance.now();
      this.busy = true;
      this.sel = null;
      this.problem = "";
      this.recap.stop();
      const lines = resuming ? v.engine.turnMessage(this.turn.time_ms, this.turn.bank_ms) : this.begin(3 - this.human, this.bot.clock);
      const turn = this.turn;
      // Clear any hover preview before waiting for the bot's moves.
      this.update();
      V.draw();
      let over = false;
      /** @type {any} */ let failure = null;
      const play = this.bot.turn(lines, (/** @type {string} */ line) => {
        // Another game has taken the engine.
        if (this.closed) return null;
        if (line.startsWith("D ")) {
          // Debug annotations, kept for the replay (SPEC §8).
          if (!turn.debug) turn.debug = [];
          if (turn.debug.length < 1000) turn.debug.push(line);
          else this.stats[turn.player - 1].debug_dropped++;
          return [];
        }
        if (over) return null;
        const reply = this.send(line);
        // Only taking the last city of a player ends the game mid-turn.
        if (reply[reply.length - 1] === "OK captured" && v.engine.seek(v.steps).outcome) over = true;
        return reply;
      }, v.replay.script, v.replay.header.league && turn.time_ms ? turn.time_ms : undefined);
      // A built-in bot has played by now. A bot on disk takes a while, and
      // may fail: then it forfeits, once its turn has been played out.
      try {
        await play;
      } catch (e) {
        failure = e instanceof BotFailure ? e : new BotFailure("crash", String(e));
      }
      if (this.closed) return;
      if (this.bot.takeStderr) {
        const text = this.bot.takeStderr();
        if (text) turn.stderr = text;
      }
      const ended = this.end();
      // Play the turn out on the map, as far as the human sees it. The
      // autopilot, while it runs, sets how long that takes.
      const ms = V.animateTo(v.steps, this.auto === "run" ? pilotSpeed().turn : TURN_MS);
      if (ms) await sleep(ms + 40);
      if (this.closed) return;
      if (ended || failure) return this.finish(failure);
      // The turn changes hands where the human can see it, unless the autopilot is playing every turn.
      const rest = HANDOVER_MS - (performance.now() - started);
      if (this.auto !== "run" && rest > 0) {
        await sleep(rest);
        if (this.closed) return;
      }
      // An attack shows where the attacker stood (SPEC §6.3); a move shows
      // only where the human watched all of the unit's way, and still sees it.
      this.seen = v.marks.filter((/** @type {any} */ m) => m.ok && ((m.op === "A" && m.hexes.length === 2) || (m.op === "M" && V.shown(m, this.human))));
      this.humanTurn();
    }

    humanTurn() {
      const lines = this.begin(this.human);
      this.readLocalReport(lines);
      this.busy = false;
      V.setPos(v.steps);
      this.freshTurn();
    }

    /** The autopilot starts a turn of the human's afresh, and plays it if it is running, or else the units with tasks, if they act at the start. */
    freshTurn() {
      // Use only this seat's visible report, whether local or from the server.
      if (!document.hidden) {
        const struck = this.recap.events.some(e => e.kind === "hit");
        if (struck) BitbathSounds.play("hit");
        BitbathSounds.play("turn", struck ? 0.3 : 0);
      }
      this.clearUndo();
      this.plan = null;
      $("inspector").scrollTop = 0;
      this.balked.clear();
      this.piloted = 0;
      this.handled.clear();
      this.handedBack.clear();
      this.tasksDone.clear();
      // Next unit and the tasks' words start afresh too.
      this.update();
      if (this.auto !== "run") this.recap.start("quick");
      if (this.auto === "run") sleep(pilotSpeed().rest).then(() => this.auto === "run" && this.autoTurn());
      else if (taskTiming === "start" && this.hasTasks()) sleep(pilotSpeed().rest).then(() => !this.auto && this.runTasks());
    }

    // Compare the two turn boundaries from this seat. Only the human's own
    // LOG lines may supply attacks, even when the whole replay is available.
    readLocalReport(lines = v.engine.turnMessage()) {
      const starts = v.replay.turnStart;
      if (starts.length < 2 || v.replay.turns.at(-1).player !== this.human) return;
      const observe = step => BitbathTurnReport.snapshot(this.world, this.human, v.engine.seek(step));
      this.recap.set(BitbathTurnReport.report(observe(starts.at(-2)), observe(starts.at(-1) + 1), lines));
    }

    endTurn() {
      if (!this.myTurn()) return;
      this.plan = null;
      this.notePilot();
      if (this.end()) return this.finish();
      // The turn's end may have captured with no order (SPEC §3.5): the map
      // shows it at once, and it sounds as an order's capture does.
      V.setPos(v.steps);
      const auto = v.state.auto || [];
      BitbathSounds.play(auto.some((/** @type {number[]} */ a) => a[3]) ? "captured" : auto.length ? "capture" : "end");
      this.botTurn();
    }

    /**
     * The game has ended: records the result, and hands the game to the viewer as a finished replay.
     * @param {any} [failure] what went wrong with a bot on disk: it forfeits, unless the game ended by itself
     */
    finish(failure) {
      const st = v.engine.seek(v.steps);
      const [winner, reason] = st.outcome || (failure ? [this.human, failure.reason] : [0, "draw"]);
      this.failNote = failure && !st.outcome ? V.capitalize(failure.message) + "." : "";
      const result = { type: "result" };
      if (this.bot.stop) {
        // The bot hears how it ended (SPEC §6.4), and what it says last goes into the replay.
        const seat = 2 - this.human;
        this.bot.stop(["GAMEOVER " + winner + " " + reason]).then(() => (/** @type {any} */ (result).stderr[seat] = this.bot.takeStderr()));
      }
      const count = (/** @type {(p: number) => number} */ f) => [f(1), f(2)];
      this.busy = true;
      this.sel = null;
      this.plan = null;
      this.auto = "";
      closeMenu();
      BitbathSounds.play(!winner ? "draw" : winner === this.human ? "win" : "lose", 0.25);
      V.finishLive(Object.assign(result, {
        winner,
        reason,
        round: st.round,
        cities: count((p) => st.cities.filter((/** @type {number[]} */ c) => c[0] === p).length),
        units: count((p) => st.units.filter((/** @type {any[]} */ u) => u[1] === p).length),
        stats: this.stats,
        stderr: ["", ""],
      }));
      this.recording?.finish(result);
      // A bot that fails before the first turn gives no game to celebrate.
      if (v.replay.turns.length) endShow(this.human, winner, reason, this);
    }

    /** The game as the text of a replay file (SPEC §8). */
    replayText() {
      const r = v.replay;
      const records = [r.header, { type: "init", notes: ["", ""], stderr: ["", ""] }].concat(r.turns, r.result ? [r.result] : []);
      return records.map((x) => JSON.stringify(x)).join("\n") + "\n";
    }

    // The human's orders.

    myTurn() {
      return !this.busy && !this.over && !this.closed && !this.piloting && !this.marching && !this.undoing;
    }

    // Undo history belongs to this page and this human turn. The engine
    // owns all game state. These snapshots cover the player's UI orders.
    /** @param {string} label */
    undoPoint(label) {
      return {
        label, count: 0, blocked: "", round: v.state.round, sel: this.sel,
        routes: new Map(this.routes), handled: new Set(this.handled),
        tasks: structuredClone(this.tasks), taskStatus: new Map(this.taskStatus),
        handedBack: new Map(this.handedBack), tasksDone: new Set(this.tasksDone),
      };
    }

    clearUndo(reason = "") {
      this.undoStack.length = 0;
      this.pendingUndo = null;
      this.undoReason = reason;
    }

    /** @param {string[]} reply */
    trackReply(reply) {
      const point = this.pendingUndo;
      if (!point) return this.clearUndo("Automated orders can’t be undone.");
      // Keep the action open until its last order. Even a later safe attack
      // belongs to the same click as a move that uncovered an enemy.
      if (reply.some(line => /^(SEE|PART)\b/.test(line))) point.blocked = "That action revealed new information.";
      else if (!reply.at(-1)?.startsWith("OK")) point.blocked = "The order was interrupted.";
      point.count++;
    }

    /** Compound actions may include a move and attack, or orders for a whole
     * group. Wait for all of them and the new board before testing sight.
     * @param {string} label @param {() => any} run */
    manual(label, run) {
      if (this.pendingUndo || this.auto || !this.myTurn()) return run();
      BitbathSounds.prepare();
      const point = this.pendingUndo = this.undoPoint(label);
      const sight = v.state.vis;
      const finish = () => {
        if (this.pendingUndo !== point) return;
        this.pendingUndo = null;
        if (!this.myTurn() || point.round !== v.state.round || v.state.player !== this.human) this.clearUndo();
        else if (point.blocked) this.clearUndo(point.blocked);
        else if (!BitbathEngine.sameSight(sight, v.state.vis, this.human)) this.clearUndo("That action revealed new terrain.");
        else if (point.count || point.routes.size !== this.routes.size ||
            [...point.routes].some(([id, route]) => route !== this.routes.get(id))) this.undoStack.push(point);
        if (!this.closed) this.renderUndo();
      };
      try {
        const result = run();
        if (result?.then) return result.finally(finish);
        finish();
        return result;
      } catch (error) {
        this.clearUndo();
        throw error;
      }
    }

    renderUndo() {
      const button = $("undo");
      button.hidden = this.over;
      const point = this.undoStack.at(-1);
      button.disabled = !point || !this.myTurn() || !!this.pendingUndo || !!this.picking || !!this.auto;
      button.title = point ? "Undo " + point.label + " (Ctrl+Z or ⌘Z)" :
        this.undoReason || "No actions to undo this turn.";
      button.setAttribute("aria-description", button.title);
    }

    /** @param {number} count @returns {boolean | Promise<boolean>} */
    rewind(count) {
      V.undoOrders(count);
      this.stats[this.human - 1].orders -= count;
      this.recording?.turn(this.turnNumber, this.turn);
      return true;
    }

    async undo() {
      const point = this.undoStack.at(-1);
      if (!this.myTurn() || this.auto || this.picking || this.pendingUndo || !point ||
          point.round !== v.state.round || v.state.player !== this.human) return;
      closeMenu();
      this.undoing = true;
      try {
        if (point.count) {
          const restored = this.rewind(point.count);
          if (restored !== true && !(await restored)) return this.clearUndo();
        }
        if (this.closed || this.over || this.undoStack.pop() !== point) return;
        this.sel = point.sel;
        this.stackClick = null;
        this.forecastKey = "";
        this.routes = point.routes;
        this.handled = point.handled;
        this.tasks = point.tasks;
        this.taskStatus = point.taskStatus;
        this.handedBack = point.handedBack;
        this.tasksDone = point.tasksDone;
        this.problem = "";
        this.plan = null;
        this.marking = "";
        this.saveTasks();
      } catch (error) {
        this.clearUndo();
        this.problem = error.message || "Could not undo that action.";
      } finally {
        this.undoing = false;
        if (!this.closed && !this.over) {
          $("inspector").scrollTop = 0;
          V.setPos(v.steps);
          $("canvas").focus({ preventScroll: true });
        }
      }
    }

    /** The unit picked, if it is still there. */
    unit() {
      return (this.sel && this.sel.unit !== null && this.kit && this.kit.view.units.get(this.sel.unit)) || null;
    }

    selectedIds() {
      return this.sel?.group || (this.sel?.unit != null ? [this.sel.unit] : []);
    }

    /** Passengers share their transport's token, even in a stack of ships.
     * @param {number} left @param {number} top @param {number} right @param {number} bottom */
    unitsInBox(left, top, right, bottom) {
      const inside = ([x, y]) => x >= left && x <= right && y >= top && y <= bottom;
      const ids = [];
      for (const u of this.kit.view.myUnits()) {
        const at = v.unitPos.get(u.carrier || u.id);
        if ((at && inside(at)) || inside(V.center(...u.hex))) ids.push(u.id);
      }
      return ids;
    }

    /** @param {number[]} ids @param {boolean} [add] */
    selectGroup(ids, add = false) {
      if (!this.kit || this.marching || this.piloting) return;
      const group = [...new Set(add ? this.selectedIds().concat(ids) : ids)];
      const first = this.kit.view.units.get(group[0]);
      this.select(first ? { hex: first.hex, unit: first.id, group: group.length > 1 ? group : undefined } : null);
    }

    /** Keep the same list while picking a ship, its passengers, or the units
     * just landed from it. Unrelated groups use the ordinary group inspector.
     * @param {number[]} ids @param {boolean} mine */
    transportSelection(ids, mine) {
      const kit = this.kit, view = kit.view;
      const first = view.units.get(ids[0]);
      if (!first) return null;
      const prev = this.manifest;
      const ship = view.units.get(first.carrier || (kit.unitType(first).transport ? first.id : prev?.ship.id));
      if (!ship || ship.owner !== this.human) return null;
      const aboard = view.passengers(ship).sort((a, b) => a.id - b.id);
      // Remember only the identities. Positions and movement always come from the current view.
      const round = v.state.round;
      /** @type {any[]} */
      const ashore = prev?.ship.id === ship.id && prev.round === round ? [...prev.ashore, ...prev.aboard]
        .map(u => view.units.get(u.id))
        .filter(u => u?.owner === this.human && !u.carrier && Kit.distance(ship.hex, u.hex) === 1)
        .sort((a, b) => a.id - b.id) : [];
      if (!aboard.length && !ashore.length) return null;
      const sailing = ids.includes(ship.id);
      const picked = aboard.filter(u => ids.includes(u.id));
      const landed = ashore.filter(u => ids.includes(u.id));
      if (picked.length + landed.length + Number(sailing) !== ids.length) return null;
      if (landed.length && landed.length !== ids.length && !this.marching) return null;

      // The ship's MP never limits its riders. Check each one's movement
      // first, then let the route planner reserve the remaining shore spaces.
      const candidates = new Map();
      const ready = [];
      if (mine) for (const u of aboard) {
        const reach = kit.reachable(u, this.zoc);
        if (reach.size) ready.push(u.id);
        if (landed.length || (picked.length && !ids.includes(u.id))) continue;
        for (const i of reach.keys()) {
          if (!candidates.has(i)) candidates.set(i, []);
          candidates.get(i).push(u);
        }
      }
      const sites = new Map();
      for (const [i, units] of candidates) {
        const moves = this.paths.group(units, this.world.hex(i), this.routes);
        if (moves.length) sites.set(i, moves);
      }
      return { ship, round, aboard, ashore, sailing, picked, landed, ready, sites };
    }

    /** @param {number[]} hex */
    blockedLanding(hex) {
      const m = this.manifest;
      if (!m?.aboard.length || m.landed.length || Kit.distance(m.ship.hex, hex) !== 1 ||
          !this.world.passable(hex) || this.kit.view.enemyAt(hex) || m.sites.has(this.world.index(hex))) return "";
      if (this.kit.view.friendsAt(hex) >= this.world.c.stack_limit) return "This shore is full.";
      const cost = this.world.terrain(hex).move_cost;
      const units = m.picked.length ? m.picked : m.aboard;
      if (!units.some(u => this.kit.canAct(u) && u.mp >= cost)) return "Landing here requires " + cost + " MP per passenger.";
      return "Other units have orders to fill this shore.";
    }

    /** @param {number} i */
    landAt(i) {
      const m = this.manifest;
      if (!m || !this.myTurn() || this.picking || this.marking) return;
      const moves = m.sites.get(i);
      if (!moves) return;
      // A shore order on the ship alone opens the choice without moving anyone.
      if (!m.picked.length) return this.selectGroup(m.ready);
      return this.manual("landing", () => {
        if (moves.length !== this.selectedIds().length) this.selectGroup(moves.map(move => move.id));
        return this.issue(moves);
      });
    }

    /**
     * Whether a unit of the human's has anything left to do this turn. A
     * capture is no reason where the turn's end makes it anyway (SPEC §3.5).
     * @param {any} u
     */
    canDo(u) {
      const kit = this.kit;
      return kit.canAct(u) && (kit.reachable(u, this.zoc).size > 0 || this.otherActions(u).length > 0);
    }

    /** Orders that make a unit worth revisiting even when it can't move. @param {any} u */
    otherActions(u) {
      const kit = this.kit;
      const actions = [];
      if (!this.world.autoCapture && kit.canCapture(u)) actions.push("capture");
      if (kit.canAttack(u) && kit.targetsInRange(u).length > 0) actions.push("attack");
      // A wagon that has stopped still has wheat to turn into bread, or a
      // site's wheat to take on. A city's bread is no reason: it can stay.
      if (u.wheat > 0 && kit.unloadable(u) > 0) actions.push("unload wheat");
      if (kit.view.siteAt(u.hex) && kit.loadable(u) > 0) actions.push("load wheat");
      return actions;
    }

    /** Gives one of the human's orders, and shows what it did. @param {string} line */
    order(line) {
      if (!this.myTurn()) return;
      closeMenu();
      // What the autopilot suggested was for the turn as it stood.
      this.plan = null;
      const labels = { M: "move", A: "attack", B: "build", C: "capture", L: "load", U: "unload" };
      return this.manual(labels[line[0]] || "order", () => {
        this.handle(line);
        return this.playOrder(line);
      });
    }

    /** @param {string} line @returns {void | Promise<any>} */
    playOrder(line) {
      this.show(line, this.send(line));
    }

    /**
     * Moves the picked unit into range and attacks from the hex shown in
     * the forecast. If a hidden enemy stops the move short, the attack is off.
     * @param {any} unit @param {{t: any, from: number[]}} plan
     */
    advance(unit, plan) {
      const dirs = this.reach.get(this.world.index(plan.from));
      if (!this.myTurn() || dirs === undefined) return;
      closeMenu();
      this.plan = null;
      const move = "M " + unit.id + " " + dirs;
      this.handle(move);
      const reply = this.send(move);
      const t = (reply[reply.length - 1] || "").split(/\s+/);
      if (t[0] !== "OK" || Number(t[1]) !== plan.from[0] || Number(t[2]) !== plan.from[1]) return this.show(move, reply);
      BitbathSounds.play(this.soundOf(move, t));
      // Shown from before the move, so the unit slides there and then strikes.
      const attack = "A " + unit.id + " " + plan.t.id;
      this.show(attack, this.send(attack), 0.1);
    }

    /** Choose the sound from the order and the final reply tokens (SPEC §6.4).
     * @param {string} line @param {string[]} reply */
    soundOf(line, reply) {
      if (reply[0] === "ERR") return "error";
      const op = line[0];
      if (op === "M" || op === "A") {
        const unit = this.kit.view.units.get(Number(line.split(" ")[1]));
        const type = unit && this.kit.unitType(unit);
        if (op === "A") {
          // OK <target's hp> <attacker's hp>.
          if (reply[1] === "0") return "kill";
          return type?.range_min > 1 ? "arrow" : "attack";
        }
        if (reply[0] === "PART" && reply[3] === "ambush") return "hit";
        if (type?.naval || this.world.navigable([Number(reply[1]), Number(reply[2])])) return "sail";
        if (type?.name === "cavalry") return "gallop";
        return type?.carry ? "wagon" : "move";
      }
      if (op === "C") return reply[1] === "captured" ? "captured" : "capture";
      if (op === "B") return "build";
      return op === "L" ? "carry" : op === "U" ? "unload" : "";
    }

    /**
     * Shows what an order of the human's did: plays its sound, slides the
     * units, and ends the game if it did.
     * @param {string} line @param {string[]} reply @param {number} [delay] how long the sound waits, in seconds
     */
    show(line, reply, delay) {
      const t = (reply[reply.length - 1] || "").split(/\s+/);
      this.problem = "";
      if (t[0] === "ERR") this.problem = V.capitalize(t.slice(2).join(" ")) + ".";
      else if (t[0] === "PART") this.problem = t[3] === "ambush" ? "Ambush! A hidden enemy blocked the way." : "Stopped next to a hidden enemy.";
      BitbathSounds.play(this.soundOf(line, t), delay);
      V.animateTo(v.steps, V.STEP_MS, true);
      if (v.state.outcome) {
        this.end();
        this.finish();
      }
    }

    /** @param {{hex: number[], unit: number | null, group?: number[]} | null} sel */
    select(sel) {
      if (this.marching) return;
      if (sel && !this.piloting) this.plan = null;
      this.picking = null;
      this.marking = "";
      $("inspector").scrollTop = 0;
      this.sel = sel;
      if (V.compact.matches) {
        this.touchMove = false;
        const city = sel && sel.unit === null && this.kit?.view.cityAt(sel.hex);
        setTray(city?.owner === this.human ? "units" : "");
      }
      this.problem = "";
      this.update();
      // The hover card marks the unit picked.
      V.refreshHover();
      V.draw();
    }

    /** Recenter only if a selection would be off the board.
     * @param {number[]} hex @param {number | null} id */
    inspect(hex, id) {
      const [x, y] = V.center(...hex);
      const { w, h, size } = v.geo;
      if (V.compact.matches && (size < 22 || x < size || x > w - size - 50 || y < size + 48 || y > h - size - 88)) {
        V.focusHex(hex);
      } else if (x < size || x > w - size || y < size || y > h - size) {
        v.pan[0] += w / 2 - x;
        v.pan[1] += h / 2 - y;
        V.redrawAll();
      }
      this.select({ hex, unit: id });
    }

    /** Picks the next unit with something left to do. */
    nextUnit() {
      if (!this.myTurn() || !this.ready.length) return;
      const now = this.sel?.unit ?? -1;
      const id = this.ready.find((x) => x > now) ?? this.ready[0];
      this.inspect(this.kit.view.units.get(id).hex, id);
    }

    capture() {
      const unit = this.unit();
      if (unit && this.myTurn() && this.kit.canCapture(unit)) this.order("C " + unit.id);
    }

    /**
     * A wagon's L or U order (STRATEGIC.md §4), for all it can move or at most `amount`.
     * @param {string} op "L" or "U" @param {number} [amount]
     */
    carry(op, amount) {
      const unit = this.unit();
      if (!unit || !this.myTurn()) return;
      if (!(op === "L" ? this.kit.loadable(unit) : this.kit.unloadable(unit))) return;
      // The amount typed is for this one order.
      carryAmount = "";
      this.order(op + " " + unit.id + (amount ? " " + amount : ""));
    }

    /**
     * A city-wide block applies to ships as well as land units. The
     * referee marks both captures and builds as used. Live matches
     * supply the seat's starting ownership since they have no local replay.
     * @param {any} city
     */
    cityUse(city) {
      if (this.occupiedCities.has(city.id)) return OCCUPIED_CITY;
      if (!city.built) return null;
      const start = v.base.state?.cities?.[city.id];
      const owned = start ? start[0] === this.human : v.state.ownedAtStart?.[city.id];
      if (owned == null) return { label: "Unavailable", reason: "You can build here next turn." };
      return owned
        ? { label: "Built", reason: "This city has built its unit for this turn." }
        : { label: "Captured", reason: "You just captured this city. You can build here next turn." };
    }

    /** Why a city of the human's can't build a unit type right now, or "" if it can. @param {any} city @param {any} type */
    cantBuild(city, type) {
      const view = this.kit.view;
      const use = this.cityUse(city);
      if (use) return use.reason;
      if (type.naval) {
        // A ship goes onto the water next to a port (STRATEGIC.md §6).
        if (!this.world.isPort(city.hex)) return "Only a port, a city next to water, builds ships.";
        if (!this.kit.launchHex(city)) return "The water next to this city has no room for a ship.";
      } else if (view.friendsAt(city.hex) >= this.world.c.stack_limit) return "The city is full: move a unit out to build.";
      // With supply on, each city pays from its own bread.
      if (this.world.supply) return city.bread < type.cost ? V.capitalize(type.name) + " costs " + type.cost + " bread, and this city has " + city.bread + "." : "";
      if (view.gold < type.cost) return V.capitalize(type.name) + " costs " + type.cost + " gold, and you have " + view.gold + ".";
      return "";
    }

    /** @param {any} city @param {string} code */
    build(city, code) {
      if (!this.myTurn()) return;
      const why = this.cantBuild(city, this.world.unitTypes[code]);
      if (!why) return this.order("B " + city.id + " " + code);
      this.problem = why;
      this.render();
    }

    /** What attacking a target would do, in words. @param {any} target */
    forecast(target) {
      const unit = this.unit();
      const [theirs, mine] = this.kit.predict(unit, target);
      const after = (/** @type {number} */ hp) => (hp ? hp + " hp" : "destroyed");
      return this.kit.unitType(target).name + " " + target.hp + " → " + after(theirs) + ", yours " + unit.hp + " → " + after(mine);
    }

    /**
     * What an enemy wagon carries, for the menu of targets on a hex: " ·
     * carrying 30 wheat", say, or " · empty". A visible enemy shows its
     * cargo (STRATEGIC.md). Nothing for a unit that carries nothing.
     * @param {any} target
     */
    cargoNote(target) {
      if (!this.kit.unitType(target).carry) return "";
      return " · " + (target.wheat || target.bread ? "carrying " + cargoWords(target) : "empty");
    }

    /**
     * A mouse click either selects or gives an order. A tap can do both:
     * it gives an available order unless there's a friendly unit to select.
     * @param {number[] | null} hex @param {number} x @param {number} y where on the board
     * @param {"select" | "order" | "tap" | "toggle"} input
     */
    click(hex, x, y, input) {
      if (menuWasOpen || !this.kit || this.marching) return;
      if (V.compact.matches) {
        setTray("");
        if (this.touchMove) {
          this.touchMove = false;
          if (input === "tap") input = "order";
          quickOrders(this);
        }
      }
      if (input === "order" || this.picking || this.marking) this.stackClick = null;
      if (input === "order" && (this.picking || this.marking)) return this.stopPointing();
      if (this.picking) return this.pickAt(hex);
      if (this.marking) return this.markAt(hex);
      const m = this.manifest;
      if (m && hex && !m.landed.length && input !== "toggle" && this.myTurn()) {
        const i = this.world.index(hex);
        // Keep occupied shores selectable. Their arrow is a separate target.
        const free = !this.kit.view.friendsAt(hex);
        const order = input === "order" || (input === "tap" && free);
        if (m.sites.has(i) && (order || (m.picked.length && free))) return this.landAt(i);
        const blocked = order && this.blockedLanding(hex);
        if (blocked) {
          this.problem = blocked;
          this.render();
          return;
        }
      }
      if (input === "select" || input === "toggle") return this.selectHex(hex, x, y, input === "toggle");
      const unit = this.unit();
      if (unit && hex && this.myTurn()) {
        if (input === "tap" && this.kit.view.friendsAt(hex)) return this.selectHex(hex, x, y);
        if (this.sel?.group && this.kit.view.enemyAt(hex)) {
          const targets = this.groupTargets(hex);
          const attack = t => this.issue(this.selectedIds().map(id => ({ id, target: t.id })));
          if (targets.length === 1) return attack(targets[0]);
          if (targets.length > 1) return openMenu(x, y, targets.map(t => ({
            label: "Attack " + this.unitName(t.id) + " · " + t.hp + " HP", run: () => attack(t),
          })));
          return;
        }
        const targets = this.targets.filter((t) => t.q === hex[0] && t.r === hex[1]);
        if (targets.length === 1) return this.order("A " + unit.id + " " + targets[0].id);
        if (targets.length > 1) {
          return openMenu(x, y, targets.map((t) => ({ label: "Attack " + this.forecast(t) + this.cargoNote(t), run: () => this.order("A " + unit.id + " " + t.id) })));
        }
        // An enemy it can attack after a move: it goes into range and attacks.
        const chase = this.chase.filter((p) => p.t.q === hex[0] && p.t.r === hex[1]);
        const advance = p => this.manual("move and attack", () => this.advance(unit, p));
        if (chase.length === 1) return advance(chase[0]);
        if (chase.length > 1) {
          return openMenu(x, y, chase.map((p) => ({ label: "Move and attack the " + this.kit.unitType(p.t).name + " · " + p.t.hp + " hp" + this.cargoNote(p.t), run: () => advance(p) })));
        }
        const dirs = this.reach.get(this.world.index(hex));
        if (!this.sel?.group && dirs !== undefined) return this.order("M " + unit.id + " " + dirs);
        const { movers, moves } = this.moveOptions(hex);
        // A member already at the rendezvous should not leave it later
        // under an old order when the rest of the group starts moving.
        if (this.sel?.group && moves.length) {
          for (const u of movers) {
            if (this.routes.has(u.id) && !Kit.distance(u.hex, hex)) moves.push({ id: u.id, to: hex });
          }
        }
        if (moves.length) return this.issue(moves, movers.length - moves.length);
        if (input === "order" && !this.kit.view.enemyAt(hex)) {
          this.problem = "No available route to that hex.";
          this.render();
        }
      }
      if (input === "tap") this.selectHex(hex, x, y);
    }

    /** @param {number[]} hex */
    groupTargets(hex) {
      const targets = new Set([...this.targets, ...this.chase.map(p => p.t)]);
      return [...targets].filter(t => t.q === hex[0] && t.r === hex[1]);
    }

    /** @param {number[]} hex */
    moveOptions(hex) {
      const movers = this.paths.movers(this.selectedIds(), hex);
      return { movers, moves: this.paths.group(movers, hex, this.routes) };
    }

    /** @param {number[]} ids */
    cancelRoutes(ids) {
      if (!this.myTurn() || !ids.some(id => this.routes.has(id))) return;
      this.undoStack.push(this.undoPoint("route cancellation"));
      for (const id of ids) if (this.routes.delete(id)) this.handled.add(id);
      this.plan = null;
      this.problem = "";
      this.saveTasks();
      this.update();
      V.refreshHover();
      V.draw();
    }

    /** The player can review or change a standing order before ending the turn.
     * @param {number[]} [ids] */
    async continueRoutes(ids = [...this.routes.keys()]) {
      const orders = [];
      for (const id of ids) {
        const r = this.routes.get(id);
        if (r && r.after < v.state.round) orders.push({ id, to: r.to });
      }
      return orders.length ? this.issue(orders) : true;
    }

    /**
     * Commit one legal leg per unit. Read the referee's new position between
     * orders: another piece may have filled a stack, revealed an enemy, or
     * finished off the target. Only destinations survive into later turns.
     * @param {{id:number, to?:number[], target?:number}[]} orders
     * @param {number} [skipped]
     */
    issue(orders, skipped = 0) {
      return this.manual(orders.length > 1 ? "group order" : "move", () => this.issueOrders(orders, skipped));
    }

    /** @param {{id:number, to?:number[], target?:number}[]} orders @param {number} skipped */
    async issueOrders(orders, skipped) {
      if (!this.myTurn() || !orders.length) return false;
      closeMenu();
      this.plan = null;
      this.marching = true;
      this.stopOrders = false;
      this.problem = "";
      this.render();
      const round = v.state.round;
      let sound = "";
      let ok = true;
      let blocked = "";
      const latest = () => new Kit.Kit(this.world, Kit.View.fromState(this.world, this.board(), this.human));
      const send = async (line) => {
        const reply = await this.give(line);
        if (this.closed || this.over || !reply) return false;
        const last = reply.at(-1) || "";
        const cue = this.soundOf(line, last.split(/\s+/));
        if (!last.startsWith("OK")) {
          sound = cue;
          this.problem = last.startsWith("PART") ? "A hidden enemy interrupted the route. Review your orders." : "Order stopped. " + last;
          return false;
        }
        // One sound for the group, with a finishing blow taking precedence.
        if (!sound || (line[0] === "A" && sound !== "kill")) sound = cue;
        return true;
      };
      try {
        for (const [index, { id, to, target }] of orders.entries()) {
          if (this.closed || this.over || this.stopOrders) { ok = false; break; }
          const kit = index ? latest() : this.kit;
          const unit = kit.view.units.get(id);
          if (unit?.owner !== this.human) continue;
          let dirs = "";
          let later = false;
          if (to) {
            if (this.world.index(unit.hex) === this.world.index(to)) {
              this.routes.delete(id);
              this.handled.add(id);
              continue;
            }
            const path = (index ? new BitbathRoutes.Planner(kit) : this.paths).path(unit, to);
            if (!path) {
              this.routes.delete(id);
              blocked = this.unitName(id) + " can’t reach (" + to.join(", ") + "). Its route was cancelled.";
              ok = false;
              continue;
            }
            if (path.legs[0].turn === 0) dirs = path.legs[0].dirs;
            later = path.turns > 1;
          } else if (target) {
            const enemy = kit.view.units.get(target);
            if (!enemy || enemy.owner === this.human || enemy.carrier) break;
            if (!kit.canAttack(unit) || !this.world.damage[unit.type]?.[enemy.type]) continue;
            const reach = kit.reachable(unit);
            const plan = this.attackFrom(unit, enemy, kit, reach);
            if (plan.when === "later") continue;
            if (plan.from) dirs = reach.get(this.world.index(plan.from));
          }
          this.handled.add(id);
          this.routes.delete(id);
          if (dirs && !(await send("M " + id + " " + dirs))) { ok = false; break; }
          if (later && to) this.routes.set(id, { to, after: round });
          if (target && !this.stopOrders) {
            if (dirs) {
              const now = latest();
              const moved = now.view.units.get(id);
              if (!moved || !now.canAttack(moved) || !now.targetsInRange(moved).some(t => t.id === target)) continue;
            }
            if (!(await send("A " + id + " " + target))) { ok = false; break; }
          }
          // Let Escape and the stop button interrupt a long batch.
          if (index + 1 < orders.length) await sleep(40);
        }
      } finally {
        this.marching = false;
        this.saveTasks();
        if (!this.closed && !this.over) {
          if (this.stopOrders) this.problem = "Stopped. Orders already given still stand.";
          else if (blocked && !this.problem) this.problem = blocked;
          else if (skipped && !this.problem) this.problem = "No new orders for " + skipped + (skipped === 1 ? " unit." : " units.");
          if (sound) BitbathSounds.play(sound);
          if (v.pos !== v.steps) V.animateTo(v.steps, V.STEP_MS, true);
          else {
            this.update();
            V.refreshHover();
            V.draw();
          }
        }
      }
      return ok && !this.stopOrders && !this.closed && !this.over;
    }

    /** @param {number[] | null} hex @param {number} x @param {number} y @param {boolean} [toggle] */
    selectHex(hex, x, y, toggle = false) {
      if (!hex) return this.select(null);
      const view = this.kit.view;
      const mine = view.unitsAt(hex).filter((/** @type {any} */ u) => u.owner === this.human);
      if (!mine.length) return this.select({ hex, unit: null });
      const city = view.cityAt(hex);
      // Use the drawn positions at the current zoom. Leave the city border
      // and gold + clickable. Shift always toggles the nearest visible unit.
      let target = null, nearest = Infinity;
      for (const u of mine) {
        const token = !u.carrier && v.unitPos.get(u.id);
        if (!token) continue;
        const [cx, cy, radius] = token;
        const distance = Math.hypot(x - cx, y - cy);
        if (city && !toggle && distance > radius + Math.max(0.5, radius * 0.07)) continue;
        if (distance < nearest) {
          nearest = distance;
          target = u.id;
        }
      }
      if (toggle && target !== null) {
        const ids = this.selectedIds();
        return this.selectGroup(ids.includes(target) ? ids.filter(id => id !== target) : ids.concat(target));
      }
      // A little pointer drift is fine, but clicking a different token always
      // picks it directly, even on a small map. Cycling also reaches passengers.
      const last = this.stackClick;
      const repeat = last && last.target === target && Math.hypot(x - last.x, y - last.y) <= 5 &&
        this.sel && !Kit.distance(this.sel.hex, hex);
      let unit = target;
      if (repeat) {
        const at = mine.findIndex((/** @type {any} */ u) => u.id === this.sel?.unit);
        unit = mine[at + 1]?.id ?? (city ? null : mine[0].id);
      }
      this.select({ hex, unit });
      this.stackClick = repeat ? last : { x, y, target };
    }

    /** @param {KeyboardEvent} e */
    key(e) {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (!e.repeat) this.undo();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const key = e.key.length === 1 ? e.key.toUpperCase() : e.key;
      const city = this.sel?.unit === null && this.kit ? this.kit.view.cityAt(this.sel.hex) : null;
      const unit = this.unit();
      if (key === "Escape" && !$("menu").hidden) closeMenu();
      else if (this.marching) {
        if (key === "Escape") this.stopOrders = true;
        else return;
      }
      else if (key === "Escape" && (this.picking || this.marking)) this.stopPointing();
      else if (this.picking) return;
      else if (key === "Backspace" && this.selectedIds().some(id => this.routes.has(id))) this.cancelRoutes(this.selectedIds());
      else if (key === "E" || key === "Enter") {
        if (!e.repeat) this.requestEnd();
      }
      else if (key === "N" || key === "Tab") this.nextUnit();
      else if (key === "H") this.suggest();
      else if (key === "Y" && this.plan) this.accept();
      else if (key === " " && this.auto) this.toggleAuto();
      else if (key === "Escape" && this.plan && !this.piloting) this.dismiss();
      else if (key === "Escape" && this.manifest?.picked.length) this.selectGroup([this.manifest.ship.id]);
      else if (key === "Escape") this.select(null);
      else if (this.sel?.group) return;
      else if (key === "C" && unit && this.kit.canCapture(unit)) this.capture();
      else if (key === "L" && unit && this.kit.loadable(unit)) this.carry("L", amountAsked());
      else if (key === "U" && unit && this.kit.unloadable(unit)) this.carry("U", amountAsked());
      else if (city?.owner === this.human && this.world.unitTypes[key] && !e.repeat && !e.isComposing) {
        // Only available builds have buttons.
        const button = $("selection").querySelector(`.sel-build button[aria-keyshortcuts="${key}"]`);
        if (!button) return;
        button.click();
      }
      else return;
      e.preventDefault();
    }

    // The autopilot (autopilot.js): it suggests a turn's orders for the human
    // to accept, plays one turn, or plays every turn until it is paused.

    /** The state the human gives orders in: this game's engine holds both sides, and a view of it shows only what the human sees. */
    board() {
      return v.engine.seek(v.steps);
    }

    /** The orders the autopilot would give for the rest of this turn, from what the human sees: the units with tasks do them, and it plays the rest. @returns {any[]} */
    foresee() {
      return this.planFor("all").steps;
    }

    /**
     * The autopilot's plan for the rest of this turn, from what the human
     * sees: for the whole turn, or for the units with tasks alone.
     * @param {"all" | "tasks"} mode @param {boolean} [report] whether to take in what the tasks say about their units: the orders are about to be given
     * @param {Iterable<number>} [paused] the units whose tasks wait: by default, those the human has given orders to this turn
     */
    planFor(mode, report, paused = this.handled) {
      const view = Kit.View.fromState(this.world, this.board(), this.human);
      const skip = new Set(this.balked);
      for (const id of this.routes.keys()) skip.add("U" + id);
      const planned = Pilot.plan(this.world, view, skip, { mode, assignments: this.tasks.assignments, markers: this.tasks.markers, paused });
      if (report) {
        for (const [id, text] of planned.status) this.taskStatus.set(id, text);
        for (const [id, why] of planned.handBack) {
          this.handedBack.set(id, why);
          this.taskStatus.delete(id);
        }
      }
      return planned;
    }

    /**
     * Gives one of the autopilot's orders, and returns its reply lines, or
     * null if it didn't get through.
     * @param {string} line @returns {Promise<string[] | null>}
     */
    async give(line) {
      return this.send(line);
    }

    /** Shows the orders the autopilot would give for the rest of this turn, or takes them off the map again. */
    suggest() {
      if (!this.myTurn()) return;
      if (this.plan) return this.dismiss();
      closeMenu();
      const steps = this.foresee();
      this.plan = steps.length ? steps : null;
      this.marking = "";
      this.picking = null;
      $("inspector").scrollTop = 0;
      this.sel = null;
      this.problem = steps.length ? "" : "The autopilot has nothing to suggest this turn.";
      this.update();
      V.refreshHover();
      V.draw();
    }

    /** Takes the autopilot's suggestion off the map. */
    dismiss() {
      this.plan = null;
      this.render();
      V.draw();
    }

    // Tasks: units the autopilot plays every turn, as the human told it (Pilot.MANIFEST).

    /** Whether any unit has a task. */
    hasTasks() {
      return Object.keys(this.tasks.assignments).length > 0;
    }

    /** Whether a unit is left to its task this turn: it has one, the task hasn't handed it back, and the human hasn't given it orders. @param {number} id */
    onTask(id) {
      return !!this.tasks.assignments[id] && !this.routes.has(id) && !this.handedBack.has(id) && !this.handled.has(id);
    }

    /** The units whose tasks are still to have their go this turn: not those the human has given orders to. */
    dueTasks() {
      return Object.keys(this.tasks.assignments).map(Number).filter((id) => !this.routes.has(id) && !this.tasksDone.has(id) && !this.handled.has(id));
    }

    /** An order of the human's own: a unit with a task is the human's for the rest of the turn. @param {string} line */
    handle(line) {
      const subject = Pilot.subject(line);
      if (subject[0] === "U") {
        const id = Number(subject.slice(1));
        this.handled.add(id);
        if (this.routes.delete(id)) this.saveTasks();
      }
    }

    /** Where this game's tasks are kept in this browser, once the game has an id. */
    tasksKey() {
      return this.recording && this.recording.id ? TASKS_KEY + this.recording.id : "";
    }

    /** Takes up the tasks kept for this game, once it has an id. Any given before then are kept under it. */
    loadTasks() {
      const key = this.tasksKey();
      if (!key || key === this.tasksFor) return;
      this.tasksFor = key;
      let saved = null;
      try {
        saved = JSON.parse(localStorage.getItem(key) || "null");
      } catch (e) {
        // Nothing kept, or nothing readable.
      }
      if (saved && saved.assignments && Array.isArray(saved.markers)) {
        this.tasks = { assignments: saved.assignments, markers: saved.markers, next: saved.next || 1 };
        if (saved.seat === this.human && Array.isArray(saved.routes)) {
          for (const r of saved.routes) {
            if (Number.isInteger(r?.id) && Number.isInteger(r.after) && Array.isArray(r.to) &&
                r.to.length === 2 && r.to.every(Number.isInteger) && this.world.index(r.to) >= 0)
              this.routes.set(r.id, { to: r.to, after: r.after });
          }
        }
      } else this.saveTasks();
    }

    /** Keeps this game's tasks and markers in this browser. */
    saveTasks() {
      const key = this.tasksKey();
      if (!key) return;
      const none = !this.hasTasks() && !this.tasks.markers.length && !this.routes.size;
      try {
        if (none) localStorage.removeItem(key);
        else localStorage.setItem(key, JSON.stringify({ ...this.tasks, seat: this.human,
          routes: Array.from(this.routes, ([id, route]) => ({ id, ...route })) }));
      } catch (e) {
        // A browser that keeps nothing: they last as long as the page.
      }
    }

    /** Lets go of the tasks of units that are gone. */
    pruneTasks() {
      const view = Kit.View.fromState(this.world, this.board(), this.human);
      let gone = false;
      for (const id of Object.keys(this.tasks.assignments)) {
        const u = view.units.get(Number(id));
        if (u && u.owner === this.human) continue;
        delete this.tasks.assignments[id];
        gone = true;
      }
      if (gone) this.saveTasks();
    }

    /**
     * The units whose tasks are due do them: the autopilot plans their
     * orders alone and gives them, planning again from where an order
     * showed something new. Each task has one go a turn: at its start or
     * end, as the human chose, or at the end of the turn it was given in.
     * The units it hands back are the human's, and it says so.
     * @returns {Promise<string>} how it went, as pilot() says, "handed back" if it handed a unit back, or "none" with nothing to do
     */
    async runTasks() {
      if (!this.myTurn()) return "none";
      this.pruneTasks();
      const due = this.dueTasks();
      if (!due.length) return "none";
      const paused = new Set([...this.handled, ...this.tasksDone]);
      for (const id of due) this.tasksDone.add(id);
      const before = new Set(this.handedBack.keys());
      let how = "none";
      for (let again = 0; again < PILOT_PLANS; again++) {
        const steps = this.planFor("tasks", true, paused).steps;
        if (!steps.length) break;
        how = await this.pilot(steps, false);
        if (how !== "changed") break;
      }
      if (how === "over" || how === "failed") return how;
      const back = Array.from(this.handedBack.keys()).filter((id) => !before.has(id));
      if (back.length === 1) this.problem = this.unitName(back[0]) + " is back from its task: " + this.handedBack.get(back[0]);
      else if (back.length) this.problem = back.length + " units are back from their tasks. Next unit (N) goes to them.";
      this.update();
      V.draw();
      return back.length ? "handed back" : how;
    }

    /**
     * The human ends the turn, after the tasks still due this turn have
     * their go. One that hands its unit back keeps the turn open, for the
     * human to see to; ending the turn again leaves it as it is.
     */
    async finishTurn() {
      if (!this.myTurn()) return;
      this.marking = "";
      if (!(await this.continueRoutes()) || !this.myTurn()) return;
      const due = this.dueTasks();
      if (due.length) {
        const how = await this.runTasks();
        if (how === "handed back") {
          const back = due.filter((id) => this.handedBack.has(id));
          this.problem = (back.length === 1 ? this.unitName(back[0]) + " is back from its task" : back.length + " units are back from their tasks") + ". End turn to go on.";
          return this.render();
        }
        if (how === "over" || how === "failed" || !this.myTurn()) return;
      }
      this.endTurn();
    }

    /** What a unit's task is doing, or will do, in words. @param {number} id */
    taskWords(id) {
      if (this.routes.has(id)) return "Task paused until the route ends.";
      const why = this.handedBack.get(id);
      if (why) return "Handed back to you: " + why;
      if (this.handled.has(id)) return "Manual orders given. Resumes next turn.";
      const last = this.taskStatus.get(id);
      if (this.tasksDone.has(id)) return last || (taskTiming === "end" ? "It acts when you end your next turn." : "It acts at the start of your next turn.");
      const when = taskTiming === "end" ? "Runs at turn end." : "Runs at turn end, then at each turn start.";
      return last ? last + " " + when : when;
    }

    /** @param {number} id @param {string} task */
    taskChoices(id, task) {
      const unit = this.kit.view.units.get(id);
      return unit && Pilot.MANIFEST.tasks[task]?.choices?.(this.kit, unit, this.tasks.markers);
    }

    /** Recheck both endpoints against the current board before replacing any orders.
     * @param {number} id @param {string} task @param {Record<string, any>} slots */
    assign(id, task, slots) {
      if (task) {
        const choices = this.taskChoices(id, task);
        if (choices && Object.keys(Pilot.MANIFEST.tasks[task].slots).some(name => choices[name](slots[name]).error)) return false;
      }
      if (this.myTurn()) this.undoStack.push(this.undoPoint("task change"));
      if (task) {
        this.routes.delete(id);
        this.tasks.assignments[id] = { task, slots };
      } else delete this.tasks.assignments[id];
      this.handedBack.delete(id);
      this.taskStatus.delete(id);
      this.problem = "";
      this.plan = null;
      this.saveTasks();
      this.update();
      V.draw();
      return true;
    }

    /** Starts putting markers of a kind on the map, or stops if that kind was being put. @param {string} kind */
    startMarking(kind) {
      this.marking = this.marking === kind ? "" : kind;
      if (!this.piloting) this.plan = null;
      this.picking = null;
      $("inspector").scrollTop = 0;
      this.problem = "";
      this.render();
      V.draw();
    }

    /** Stops picking a slot, or putting markers. */
    stopPointing() {
      const draft = this.picking;
      this.picking = null;
      this.marking = "";
      this.problem = "";
      this.render();
      V.draw();
      if (draft) this.editTask(draft.unit, draft.task, draft.slots);
    }

    /** The slot being picked belongs to the draft, even for a new task. */
    pickedSlot() {
      return this.picking && Pilot.MANIFEST.tasks[this.picking.task]?.slots[this.picking.slot];
    }

    /** @param {number[] | null} hex */
    pickAt(hex) {
      const slot = this.pickedSlot();
      if (!this.picking || !slot || !hex) return this.stopPointing();
      const ref = this.refAt(hex, slot.takes);
      if (!ref) {
        this.problem = "Choose " + this.takesWords(slot.takes) + " on the map.";
        return this.render();
      }
      const draft = this.picking;
      const choices = this.taskChoices(draft.unit, draft.task);
      const error = choices?.[draft.slot](ref).error;
      if (error) {
        const alternative = choices.suggest({ ...draft.slots, [draft.slot]: ref })[draft.slot];
        this.problem = error + (alternative ? " Try " + this.refName(alternative) + "." : "");
        return this.render();
      }
      draft.slots[draft.slot] = ref;
      this.stopPointing();
    }

    /** A click on the map while markers are being put: one goes on the hex, or the one there comes off. @param {number[] | null} hex */
    markAt(hex) {
      if (!hex) return this.stopPointing();
      if (this.myTurn()) this.undoStack.push(this.undoPoint("marker change"));
      const kind = this.marking;
      const markers = this.tasks.markers;
      const at = markers.findIndex((m) => m.kind === kind && m.q === hex[0] && m.r === hex[1]);
      if (at >= 0) markers.splice(at, 1);
      else markers.push({ id: this.tasks.next++, kind, q: hex[0], r: hex[1] });
      this.saveTasks();
      this.render();
      V.draw();
    }

    /** What a slot that takes `takes` would point at on a hex, trying them in order, or null. @param {number[]} hex @param {string[]} takes */
    refAt(hex, takes) {
      const view = this.kit.view;
      for (const kind of takes) {
        if (kind === "site") {
          const site = view.siteAt(hex);
          if (site) return { site: site.id };
        } else if (kind === "city") {
          const city = view.cityAt(hex);
          if (city && city.owner === this.human) return { city: city.id };
        } else if (kind === "hex") return { hex: [hex[0], hex[1]] };
        else if (kind.startsWith("marker:")) {
          const marker = this.tasks.markers.find((m) => m.kind === kind.slice(7) && m.q === hex[0] && m.r === hex[1]);
          if (marker) return { marker: marker.id };
        }
      }
      return null;
    }

    /** The hex a slot points at, or null if it's gone. @param {any} ref @returns {number[] | null} */
    refHex(ref) {
      const view = this.kit.view;
      if (ref.site !== undefined) return view.sites.find((/** @type {any} */ s) => s.id === ref.site)?.hex || null;
      if (ref.city !== undefined) return view.cities.find((/** @type {any} */ c) => c.id === ref.city)?.hex || null;
      if (ref.marker !== undefined) {
        const marker = this.tasks.markers.find((m) => m.id === ref.marker);
        return marker ? [marker.q, marker.r] : null;
      }
      return ref.hex || null;
    }

    /** What a slot points at, in words: "Site 3", "City 1", "Field marker 2" or "(4,7)". @param {any} ref */
    refName(ref) {
      if (ref.site !== undefined) return "Site " + ref.site;
      if (ref.city !== undefined) return "City " + ref.city;
      if (ref.marker !== undefined) {
        const marker = this.tasks.markers.find((m) => m.id === ref.marker);
        return marker ? (Pilot.MANIFEST.markers[marker.kind]?.label || marker.kind) + " marker " + marker.id : "a marker taken off the map";
      }
      return ref.hex ? "(" + ref.hex[0] + "," + ref.hex[1] + ")" : "?";
    }

    /** What a slot takes, in words, such as "a Field marker or a site". @param {string[]} takes */
    takesWords(takes) {
      const words = takes.map((k) => (k === "site" ? "a site" : k === "city" ? "one of your cities" : k === "hex" ? "a hex" : "a " + (Pilot.MANIFEST.markers[k.slice(7)]?.label || k.slice(7)) + " marker"));
      return words.length > 1 ? words.slice(0, -1).join(", ") + " or " + words[words.length - 1] : words[0] || "a place";
    }

    /** Named choices shared by the menus and the map picker. @param {string[]} takes */
    slotRefs(takes) {
      const view = this.kit.view;
      const refs = [];
      for (const kind of takes) {
        if (kind === "site") for (const s of view.sites) refs.push({ site: s.id });
        if (kind === "city") for (const c of view.myCities()) refs.push({ city: c.id });
        if (kind.startsWith("marker:")) for (const m of this.tasks.markers) if (m.kind === kind.slice(7)) refs.push({ marker: m.id });
      }
      return refs;
    }

    /** The hexes the slot being picked could point at, to ring on the map. @returns {number[][]} */
    pickable() {
      const slot = this.pickedSlot();
      const draft = this.picking;
      if (!slot || !draft || !this.kit) return [];
      const choices = this.taskChoices(draft.unit, draft.task);
      const hexes = [];
      for (const ref of this.slotRefs(slot.takes)) {
        if (choices?.[draft.slot](ref).error) continue;
        const hex = this.refHex(ref);
        if (hex) hexes.push(hex);
      }
      return hexes;
    }

    /** A unit by its type and id, as "Wagon 7". @param {number} id */
    unitName(id) {
      const u = this.kit && this.kit.view.units.get(id);
      return (u ? V.capitalize(this.kit.unitType(u).name) : "Unit") + " " + id;
    }

    /** What to do while a slot is being picked, for the status line. */
    pickingNote() {
      const slot = this.pickedSlot();
      if (!slot || !this.picking) return "";
      return (V.compact.matches ? "Tap " : "Click ") + this.takesWords(slot.takes) + " with a purple ring.";
    }

    /** Show assignments in settings as well as the unit roster. */
    renderTasks() {
      $("pilot-tasks").hidden = !this.world.supply && !this.hasTasks();
      $("task-timing").value = taskTiming;
      for (const b of $("marker-tools").querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.marker === this.marking));
      const list = $("task-list");
      list.replaceChildren();
      for (const [key, job] of Object.entries(this.tasks.assignments)) {
        const id = Number(key);
        const u = this.kit?.view.units.get(id);
        if (!u) continue;
        const row = el("button", "", "task-row" + (this.handedBack.has(id) ? " back" : ""));
        row.append(el("b", this.unitName(id)), el("span", Pilot.MANIFEST.tasks[job.task]?.label || job.task), el("small", this.taskWords(id)));
        row.onclick = () => {
          $("pilot-dialog").close();
          this.inspect(u.hex, id);
        };
        list.append(row);
      }
    }

    /** The dialog and the map edit the same draft. Only offer this seat's known locations.
     * @param {number} id @param {string} task @param {Record<string, any>} slots */
    editTask(id, task, slots) {
      const view = this.kit.view;
      const unit = view.units.get(id);
      if (!unit || unit.owner !== this.human || this.closed || this.over) return;
      const dialog = $("task-dialog");
      const editor = $("task-editor");
      editor.replaceChildren();
      $("task-heading").textContent = this.unitName(id);
      const select = (/** @type {string} */ label) => {
        const row = el("div", "", "task-field");
        const menu = /** @type {HTMLSelectElement} */ (el("select", ""));
        const field = el("label", "");
        field.append(el("b", label), menu);
        row.append(field);
        editor.append(row);
        return menu;
      };
      const type = this.kit.unitType(unit);
      const taskMenu = select("Task");
      taskMenu.append(new Option("None", ""));
      for (const [key, info] of Object.entries(Pilot.MANIFEST.tasks)) {
        if (type[info.units]) taskMenu.append(new Option(info.label, key));
      }
      taskMenu.value = task;
      taskMenu.onchange = () => this.editTask(id, taskMenu.value, {});
      const info = Pilot.MANIFEST.tasks[task];
      const save = el("button", info ? "Save route" : "Save", "primary");
      if (info) {
        const choices = this.taskChoices(id, task);
        const names = Object.keys(info.slots);
        const note = el("div", "", "task-preview");
        note.setAttribute("role", "status");
        const refresh = () => {
          if (!choices) return;
          const nearest = choices.suggest(slots);
          const route = names.map(name => slots[name] || nearest[name]);
          const errors = names.map(name => choices[name](slots[name]).error);
          const fixes = names.filter((name, i) => errors[i] && nearest[name]);
          save.disabled = errors.some(Boolean);
          note.classList.toggle("warn", save.disabled);
          note.replaceChildren();
          if (route.every(Boolean) && names.some(name => !slots[name])) {
            note.append(el("b", (save.disabled ? "" : "Nearest route · ") + route.map(ref => this.refName(ref)).join(" → ")));
          }
          if (save.disabled) note.append(el("div", [...new Set(errors.filter(Boolean))].join(" ")));
          if (fixes.length) {
            const fix = el("button", "Use " + fixes.map(name => this.refName(nearest[name])).join(" → "));
            fix.onclick = () => {
              for (const name of fixes) slots[name] = nearest[name];
              this.editTask(id, task, slots);
            };
            note.append(fix);
          }
        };
        editor.append(el("div", info.about, "muted"));
        for (const [name, slot] of Object.entries(info.slots)) {
          const menu = select(slot.label);
          const add = (/** @type {any} */ ref) => {
            const hint = choices?.[name](ref).hint;
            const label = ref ? this.refName(ref) : "Auto · " + slot.any;
            const option = new Option(label + (hint ? " · " + hint : ""), ref ? JSON.stringify(ref) : "");
            option.disabled = !!hint;
            menu.append(option);
          };
          add(undefined);
          for (const ref of this.slotRefs(slot.takes)) add(ref);
          if (slots[name]) {
            const value = JSON.stringify(slots[name]);
            if (!Array.from(menu.options).some(o => o.value === value)) add(slots[name]);
            menu.value = value;
          }
          menu.onchange = () => {
            if (menu.value) slots[name] = JSON.parse(menu.value);
            else delete slots[name];
            refresh();
          };
          const pick = el("button", "Pick");
          pick.disabled = !!choices?.[name]().error;
          pick.setAttribute("aria-label", "Pick " + slot.label + " on the map");
          pick.onclick = () => {
            this.picking = { unit: id, slot: name, task, slots };
            this.marking = "";
            this.problem = "";
            $("inspector").scrollTop = 0;
            dialog.close();
            this.render();
            V.draw();
            $("canvas").focus({ preventScroll: true });
          };
          menu.parentElement?.after(pick);
        }
        editor.append(note);
        refresh();
      }
      save.onclick = () => {
        if (this.kit.view.units.get(id)?.owner !== this.human || this.closed || this.over) return dialog.close();
        if (this.assign(id, task, slots)) dialog.close();
        else this.editTask(id, task, slots);
      };
      editor.append(save);
      if (!dialog.open) dialog.showModal();
      else taskMenu.focus();
    }

    /** @param {number} id */
    taskRoute(id) {
      const job = this.tasks.assignments[id];
      const info = Pilot.MANIFEST.tasks[job.task];
      if (!info) return "";
      return Object.entries(info.slots).map(([name, slot]) =>
        job.slots?.[name] ? this.refName(job.slots[name]) : V.capitalize(slot.any)).join(" → ");
    }

    /** @param {HTMLElement} box @param {any} unit */
    fillTask(box, unit) {
      const type = this.kit.unitType(unit);
      const offered = Object.keys(Pilot.MANIFEST.tasks).find(key => type[Pilot.MANIFEST.tasks[key].units]);
      const job = this.tasks.assignments[unit.id];
      if (!offered && !job) return;
      const info = job && Pilot.MANIFEST.tasks[job.task];
      const section = el("div", "", "sel-sec sel-task");
      const edit = el("button", job ? "Edit" : "Assign task", "sel-link");
      edit.setAttribute("aria-haspopup", "dialog");
      edit.onclick = () => this.editTask(unit.id, job?.task || offered || "", { ...job?.slots });
      const title = el("div", "", "sel-title");
      title.append(el("b", info?.label || "Autopilot"), edit);
      section.append(title);
      if (info) {
        const route = el("div", "", "sel-title route");
        route.append(el("span", this.taskRoute(unit.id)));
        if (!Object.keys(job.slots || {}).length) route.append(el("small", "Auto"));
        section.append(route, el("div", this.taskWords(unit.id), "sel-hint" + (this.handedBack.has(unit.id) ? " sel-warn" : "")));
      }
      box.append(section);
    }

    /** Markers, task badges, routes and places eligible for a map pick.
     * @param {CanvasRenderingContext2D} ctx */
    drawTasks(ctx) {
      if (this.over || !this.kit) return;
      const s = v.geo.size;
      const view = this.kit.view;
      ctx.save();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      // A marker is a pennant in its hex's upper left, with its kind's letter.
      for (const m of this.tasks.markers) {
        const kind = Pilot.MANIFEST.markers[m.kind];
        if (!kind) continue;
        const [x, y] = V.center(m.q, m.r);
        const [px, top, foot] = [x - s * 0.48, y - s * 0.78, y - s * 0.05];
        ctx.beginPath();
        ctx.moveTo(px, foot);
        ctx.lineTo(px, top);
        ctx.lineWidth = Math.max(1.5, s * 0.07);
        ctx.strokeStyle = "rgba(0,0,0,.75)";
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(px, top);
        ctx.lineTo(px + s * 0.52, top + s * 0.17);
        ctx.lineTo(px, top + s * 0.34);
        ctx.closePath();
        ctx.fillStyle = kind.color || PILOT_COLOR;
        ctx.fill();
        ctx.lineWidth = Math.max(1, s * 0.04);
        ctx.stroke();
        if (s >= 14) {
          ctx.fillStyle = "#fff";
          ctx.font = "700 " + Math.round(s * 0.22) + "px system-ui, sans-serif";
          ctx.fillText(kind.badge || "", px + s * 0.17, top + s * 0.17);
        }
      }
      // A badge at the upper right of each unit with a task, with the task's letter.
      for (const [key, job] of Object.entries(this.tasks.assignments)) {
        const id = Number(key);
        const u = view.units.get(id);
        const at = u && v.unitPos.get(u.carrier || u.id);
        if (!u || !at) continue;
        const [x, y, rad] = at;
        const r = Math.max(3.5, rad * 0.38);
        const [bx, by] = [x + rad * 0.8, y - rad * 0.55];
        const back = this.handedBack.has(id);
        ctx.globalAlpha = this.handled.has(id) ? 0.45 : 1;
        ctx.beginPath();
        ctx.arc(bx, by, r, 0, 2 * Math.PI);
        ctx.fillStyle = back ? "#fab005" : PILOT_COLOR;
        ctx.fill();
        ctx.lineWidth = Math.max(1, r * 0.22);
        ctx.strokeStyle = "rgba(0,0,0,.75)";
        ctx.stroke();
        ctx.fillStyle = back ? "rgba(0,0,0,.85)" : "#fff";
        ctx.font = "700 " + Math.round(r * 1.25) + "px system-ui, sans-serif";
        ctx.fillText(back ? "!" : Pilot.MANIFEST.tasks[job.task]?.badge || "?", bx, by + r * 0.06);
        ctx.globalAlpha = 1;
      }
      // Where the picked unit's task points: a dashed line from it through its slots, in order.
      const unit = this.unit();
      const job = unit && this.tasks.assignments[unit.id];
      const task = job && Pilot.MANIFEST.tasks[job.task];
      if (unit && task && !this.picking) {
        const at = v.unitPos.get(unit.carrier || unit.id);
        const points = [at ? [at[0], at[1]] : V.center(unit.q, unit.r)];
        for (const name of Object.keys(task.slots)) {
          const hex = job.slots && job.slots[name] ? this.refHex(job.slots[name]) : null;
          if (hex) points.push(V.center(hex[0], hex[1]));
        }
        if (points.length > 1) {
          ctx.strokeStyle = PILOT_COLOR;
          ctx.lineWidth = Math.max(1.5, s * 0.07);
          ctx.setLineDash([s * 0.25, s * 0.18]);
          ctx.beginPath();
          points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
          ctx.stroke();
          ctx.setLineDash([]);
          for (const [x, y] of points.slice(1)) {
            V.hexPath(ctx, x, y, s * 0.8);
            ctx.stroke();
          }
        }
      }
      // While a slot is being picked, a ring on each place it could take.
      if (this.picking) {
        const width = Math.max(2, s * 0.1);
        for (const hex of this.pickable()) {
          const [x, y] = V.center(hex[0], hex[1]);
          V.hexPath(ctx, x, y, s * 0.86);
          ctx.strokeStyle = "rgba(25, 10, 42, .75)";
          ctx.lineWidth = width + 2;
          ctx.stroke();
          ctx.strokeStyle = PILOT_COLOR;
          ctx.lineWidth = width;
          ctx.setLineDash([s * 0.3, s * 0.13]);
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }
      ctx.restore();
    }

    /** Gives the orders the autopilot suggested. The turn stays open. */
    async accept() {
      if (!this.myTurn() || !this.plan) return;
      const how = await this.pilot(this.plan, false);
      if (how === "over" || !this.myTurn()) return;
      // Autoplay was started while the orders were being given.
      if (this.auto) return void this.autoTurn();
      if (how !== "changed") return;
      // An order showed something the plan was made without, so the orders
      // not yet given are dropped, and what is left of the turn is suggested afresh.
      const steps = this.foresee();
      this.plan = steps.length ? steps : null;
      this.problem = "That showed something new. " + (steps.length ? "Here is a new suggestion for the rest." : "The autopilot suggests nothing more.");
      this.update();
      V.draw();
    }

    /**
     * Gives a list of the autopilot's orders one by one, at the speed
     * chosen. It stops after an order that didn't do what was foreseen, or
     * that showed an enemy: the rest was planned without knowing.
     * @param {any[]} steps @param {boolean} auto whether pausing the autopilot stops it: it is playing the turn, not giving orders the human accepted
     * @returns {Promise<string>} "done" if every order was given, "changed" or "paused" if it stopped for that, "failed" if an order didn't reach the server, "over" if the game ended or was closed
     */
    async pilot(steps, auto) {
      this.clearUndo("Autopilot orders can’t be undone.");
      const speed = pilotSpeed();
      this.piloting = true;
      this.sel = null;
      this.problem = "";
      this.plan = steps.slice();
      closeMenu();
      this.update();
      let how = "done";
      while (this.plan.length) {
        const step = this.plan.shift();
        const reply = await this.give(step.line);
        if (this.closed) {
          how = "over";
          break;
        }
        // The server didn't take the order: the autopilot stops, and the problem stays on show.
        if (!reply) {
          this.auto = "";
          how = "failed";
          break;
        }
        const last = reply[reply.length - 1] || "";
        this.piloted++;
        // An order that was refused isn't given again this turn.
        if (last.startsWith("ERR")) this.balked.add(Pilot.subject(step.line));
        // Only taking the last city of a player ends the game mid-turn. A
        // server ends its games itself, and the game is over by now.
        const ended = !this.over && last === "OK captured" && !!v.engine.seek(v.steps).outcome;
        if (speed.order || ended) {
          BitbathSounds.play(this.soundOf(step.line, last.split(/\s+/)));
          V.animateTo(v.steps, V.STEP_MS, true);
        }
        if (ended) {
          this.notePilot();
          this.end();
          this.finish();
        } else if (speed.order) await sleep(speed.order);
        if (this.over || this.closed) {
          how = "over";
          break;
        }
        if (!Pilot.asForeseen(step, last) || reply.length > 1) how = "changed";
        else if (auto && !this.auto) how = "paused";
        if (how !== "done") break;
      }
      // At full speed the orders play out on the map as one slide.
      if (how !== "over" && !speed.order) {
        const ms = V.animateTo(v.steps, speed.slide);
        if (ms) await sleep(ms + 40);
        if (this.closed) how = "over";
      }
      this.plan = null;
      this.piloting = false;
      if (how !== "over") {
        this.update();
        V.draw();
      }
      return how;
    }

    /**
     * The autopilot plays the rest of this turn and ends it. It plans the
     * turn and gives the orders, and plans again from wherever an order
     * showed it something new. Paused on the way, it leaves the turn open.
     */
    async autoTurn() {
      if (!this.myTurn() || !this.auto) return;
      if (!(await this.continueRoutes())) {
        this.auto = "";
        if (!this.closed) this.render();
        return;
      }
      if (!this.auto || !this.myTurn()) return;
      for (let again = 0; again < PILOT_PLANS; again++) {
        for (const id of this.dueTasks()) this.tasksDone.add(id);
        const steps = this.planFor("all", true).steps;
        if (!steps.length) break;
        const how = await this.pilot(steps, true);
        if (how === "over" || how === "failed") return;
        if (how === "done" || how === "paused") break;
      }
      if (!this.auto || !this.myTurn()) return;
      if (this.auto === "turn") this.auto = "";
      this.endTurn();
    }

    /** The autopilot plays the rest of this turn and ends it. After the opponent's turn the game is the human's again. */
    playTurn() {
      if (!this.myTurn()) return;
      this.auto = "turn";
      this.autoTurn();
    }

    /** Starts the autopilot playing every turn, or pauses it. Paused, it stops after the order it is giving. */
    toggleAuto() {
      if (this.over || this.closed) return;
      this.auto = this.auto ? "" : "run";
      if (this.auto && this.myTurn()) this.autoTurn();
      else this.render();
    }

    /** Says in the replay how many of the human's orders this turn were the autopilot's, as a debug line of the turn (SPEC §8). */
    notePilot() {
      if (!this.piloted || this.turn.player !== this.human) return;
      (this.turn.debug = this.turn.debug || []).push("D TEXT The autopilot gave " + this.piloted + " of this turn's " + this.turn.orders.length + " orders.");
      this.piloted = 0;
    }

    /**
     * Over the units: the orders the autopilot suggests, or has still to
     * give. Each unit that moves is drawn again, faded and ringed in the
     * autopilot's color, where it ends up, with a dashed arrow to it from
     * where it stands; so is a unit a city builds, with a + on it. Units on
     * the same route get lanes of their own. An attack is a line to a ring
     * around its target, and a capture, a load or an unload is a label over
     * its hex. While an order in the card's list is pointed at, the others fade.
     * @param {CanvasRenderingContext2D} ctx
     */
    drawPlan(ctx) {
      if (this.over || !this.plan || !this.plan.length || !this.kit) return;
      const s = v.geo.size;
      const view = this.kit.view;
      const plan = this.plan;
      const hover = this.planHover && plan.includes(this.planHover) ? this.planHover : null;
      const fade = (/** @type {any} */ step) => (hover && step !== hover ? 0.25 : 1);
      const index = (/** @type {number[]} */ h) => this.world.index(h);

      // Where each unit ends up: the end of its last move. Pieces that end
      // on one hex share it. A city's build goes small on the city's upper
      // right, so the units standing there still show.
      /** @type {Map<number, any>} */
      const last = new Map();
      for (const step of plan) if (step.op === "M" && step.hexes.length > 1) last.set(step.unit, step);
      /** @type {Map<number, any[]>} */
      const endsAt = new Map();
      for (const step of plan) {
        if (!(step.op === "M" && last.get(step.unit) === step)) continue;
        const i = index(step.hexes[step.hexes.length - 1]);
        endsAt.set(i, (endsAt.get(i) || []).concat([step]));
      }
      /** Each faded piece's place and radius. @type {Map<any, number[]>} */
      const ghosts = new Map();
      for (const step of plan) {
        if (step.op !== "B" || !step.hexes.length) continue;
        const [x, y] = V.center(...step.hexes[0]);
        ghosts.set(step, [x + s * 0.52, y - s * 0.5, s * 0.24]);
      }
      for (const [i, list] of endsAt) {
        const [x, y] = V.center(...this.world.hex(i));
        const n = list.length;
        const rad = n === 1 ? s * 0.4 : n <= 3 ? s * 0.3 : s * 0.24;
        const r = n === 1 ? 0 : n <= 4 ? s * 0.3 : s * 0.36;
        // Side by side for two, and round the hex's center for more.
        list.forEach((step, j) => {
          const a = Math.PI + (2 * Math.PI * j) / n;
          ghosts.set(step, [x + r * Math.cos(a), y + r * Math.sin(a), rad]);
        });
      }

      // Moves on the same route go in lanes side by side, so each shows.
      /** @type {Map<string, any[]>} */
      const routes = new Map();
      for (const step of plan) {
        if (step.op !== "M" || step.hexes.length < 2) continue;
        const key = step.hexes.join(" ");
        routes.set(key, (routes.get(key) || []).concat([step]));
      }
      /** How far each move's lane is from the middle of its route. @type {Map<any, number>} */
      const lanes = new Map();
      for (const list of routes.values()) list.forEach((step, k) => lanes.set(step, (k - (list.length - 1) / 2) * s * 0.4));

      // Where each unit is as the plan goes on: where it is drawn now, then
      // where its moves take it. A unit aboard is drawn as its transport.
      /** @type {Map<number, number[]>} */
      const at = new Map();
      const from = (/** @type {any} */ step) => {
        const known = at.get(step.unit);
        if (known) return known;
        const u = view.units.get(step.unit);
        const p = u && v.unitPos.get(u.carrier || u.id);
        return p ? [p[0], p[1]] : V.center(...step.hexes[0]);
      };

      /** What to draw for each move and attack, in the plan's order. @type {{step: any, pts: number[][], ring?: number[]}[]} */
      const shapes = [];
      for (const step of plan) {
        if (step.op === "M" && step.hexes.length > 1) {
          const base = V.centers(step.hexes).map((/** @type {number[]} */ p) => [p[0], p[1]]);
          const off = lanes.get(step) || 0;
          if (off && base.length === 2) base.splice(1, 0, [(base[0][0] + base[1][0]) / 2, (base[0][1] + base[1][1]) / 2]);
          const pts = base.map((p) => p.slice());
          if (off) {
            for (let i = 1; i < base.length - 1; i++) {
              const dx = base[i + 1][0] - base[i - 1][0];
              const dy = base[i + 1][1] - base[i - 1][1];
              const len = Math.hypot(dx, dy) || 1;
              pts[i] = [base[i][0] - (dy / len) * off, base[i][1] + (dx / len) * off];
            }
          }
          pts[0] = from(step);
          const ghost = ghosts.get(step);
          const end = ghost ? [ghost[0], ghost[1]] : pts[pts.length - 1];
          at.set(step.unit, end);
          pts[pts.length - 1] = end;
          // The arrow stops at the faded piece's edge.
          if (ghost) {
            const [x1, y1] = pts[pts.length - 2];
            const d = Math.hypot(end[0] - x1, end[1] - y1);
            if (d > ghost[2] * 1.5) pts[pts.length - 1] = [end[0] - ((end[0] - x1) / d) * ghost[2], end[1] - ((end[1] - y1) / d) * ghost[2]];
          }
          shapes.push({ step, pts });
        } else if (step.op === "A" && step.hexes.length === 2 && step.target) {
          const ring = V.center(...step.hexes[1]);
          const p = v.unitPos.get(step.target.id);
          shapes.push({ step, pts: [from(step), p ? [p[0], p[1]] : ring], ring });
        }
      }

      ctx.save();
      ctx.lineCap = ctx.lineJoin = "round";
      // Lines are drawn twice: dark and a little wider, then in the autopilot's color on top, so they show on any terrain.
      for (const [color, width] of [["rgba(0,0,0,.55)", Math.max(2.5, s * 0.1)], [PILOT_COLOR, Math.max(1.2, s * 0.055)]]) {
        ctx.strokeStyle = ctx.fillStyle = /** @type {string} */ (color);
        ctx.lineWidth = /** @type {number} */ (width);
        for (const { step, pts, ring } of shapes) {
          ctx.globalAlpha = fade(step);
          if (ring) {
            V.polyline(ctx, pts);
            V.hexPath(ctx, ring[0], ring[1], s * 0.84);
            ctx.stroke();
            continue;
          }
          ctx.setLineDash([s * 0.22, s * 0.26]);
          V.polyline(ctx, pts);
          ctx.setLineDash([]);
          // Only the head, so the line stays dashed to its end.
          const [x1, y1] = pts[pts.length - 2];
          const [x2, y2] = pts[pts.length - 1];
          const d = Math.hypot(x2 - x1, y2 - y1) || 1;
          V.arrow(ctx, [[x2 - (x2 - x1) / d, y2 - (y2 - y1) / d], [x2, y2]], s * 0.42);
        }
      }

      // The faded pieces: the unit's token, as on the board, ringed with a dashed line.
      for (const [step, [x, y, rad]] of ghosts) {
        const info = v.info.units[step.type];
        const shape = () => {
          ctx.beginPath();
          if (info && info.flags.split(",").includes("naval")) ctx.roundRect(x - rad, y - rad, 2 * rad, 2 * rad, rad * 0.45);
          else ctx.arc(x, y, rad, 0, 2 * Math.PI);
        };
        ctx.globalAlpha = 0.6 * fade(step);
        shape();
        ctx.fillStyle = V.playerColor(this.human);
        ctx.fill();
        if (rad >= 5) BitbathPieces.draw(ctx, step.type, info ? this.world.unitTypes[step.type].name : "", x, y, rad);
        ctx.globalAlpha = fade(step);
        shape();
        ctx.setLineDash([Math.max(2, rad * 0.3), Math.max(2, rad * 0.22)]);
        ctx.lineWidth = Math.max(1.5, rad * 0.16);
        ctx.strokeStyle = PILOT_COLOR;
        ctx.stroke();
        ctx.setLineDash([]);
        if (step.op === "B") {
          // A + on its corner: a unit the city builds.
          const br = Math.max(4, rad * 0.42);
          const bx = x + rad * 0.75;
          const by = y - rad * 0.75;
          ctx.beginPath();
          ctx.arc(bx, by, br, 0, 2 * Math.PI);
          ctx.fillStyle = PILOT_COLOR;
          ctx.fill();
          ctx.strokeStyle = "#fff";
          ctx.lineWidth = Math.max(1.2, br * 0.3);
          ctx.beginPath();
          ctx.moveTo(bx - br * 0.55, by);
          ctx.lineTo(bx + br * 0.55, by);
          ctx.moveTo(bx, by - br * 0.55);
          ctx.lineTo(bx, by + br * 0.55);
          ctx.stroke();
        }
      }

      // Labels over a hex, one above the other, for what isn't a move or an
      // attack. The units capturing a city share one, which says how far
      // they get between them.
      /** @type {Map<number, {steps: any[], text: string}[]>} */
      const labels = new Map();
      for (const step of plan) {
        const text = this.planLabel(step);
        if (!text || !step.hexes.length) continue;
        const i = index(step.hexes[0]);
        const list = labels.get(i) || [];
        const same = step.op === "C" ? list.find((l) => l.steps[0].op === "C") : null;
        if (same) {
          same.text = text;
          same.steps.push(step);
        } else list.push({ steps: [step], text });
        labels.set(i, list);
      }
      const px = Math.max(10, Math.round(s * 0.34));
      ctx.font = "600 " + px + "px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      const h = Math.round(px * 1.55);
      for (const [i, list] of labels) {
        const [cx, y] = V.center(...this.world.hex(i));
        list.forEach(({ steps, text }, j) => {
          const w = ctx.measureText(text).width + px;
          // Kept inside the board, so a label on an edge hex isn't cut off.
          const x = Math.min(Math.max(cx, w / 2 + 3), v.geo.w - w / 2 - 3);
          const ly = Math.max(y - s * 0.9 - j * (h + 2), h / 2 + 3 + (list.length - 1 - j) * (h + 2));
          ctx.globalAlpha = hover && !steps.includes(hover) ? 0.25 : 1;
          ctx.beginPath();
          ctx.roundRect(x - w / 2, ly - h / 2, w, h, h / 2);
          ctx.fillStyle = "rgba(22,24,28,.9)";
          ctx.fill();
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = PILOT_COLOR;
          ctx.stroke();
          ctx.fillStyle = "#fff";
          ctx.fillText(text, x, ly + px * 0.04);
        });
      }
      ctx.restore();
    }

    /** The label over a hex for an order that isn't a move or an attack, or "": a capture, a load or an unload. @param {any} step */
    planLabel(step) {
      if (step.op === "C") {
        const t = step.expect.split(" ");
        return t[1] === "captured" ? "Take city" : t.length === 3 ? "Capture " + t[1] + "/" + t[2] : "";
      }
      if (step.op === "L") return "Load " + cargoWords(step.cargo);
      if (step.op === "U") return "Unload " + cargoWords(step.cargo);
      return "";
    }

    /**
     * An order of the plan in words, for the card's list: what it does, and
     * what it is foreseen to come to, if anything is.
     * @param {any} step @returns {[string, string]}
     */
    planText(step) {
      const name = (/** @type {string} */ code) => (this.world.unitTypes[code] ? this.world.unitTypes[code].name : "unit");
      const who = V.capitalize(name(step.type)) + " " + step.unit;
      const t = step.expect.split(" ");
      if (step.op === "M") {
        const end = step.hexes[step.hexes.length - 1];
        const where = step.city !== null ? "city " + step.city : "(" + end[0] + "," + end[1] + ")";
        if (step.aboard !== null) return [who + " boards transport " + step.aboard, ""];
        return [who + (step.lands ? " lands at " : " moves to ") + where, ""];
      }
      if (step.op === "A" && step.target) {
        const them = name(step.target.type) + " " + step.target.id;
        const yours = t[2] === "0" ? "yours dies" : "yours ends at " + t[2] + " hp";
        return t[1] === "0" ? [who + " destroys " + them, V.capitalize(yours) + "."] : [who + " attacks " + them, "It ends at " + t[1] + " hp, " + yours + "."];
      }
      if (step.op === "C") return [who + " captures city " + step.city, t[1] === "captured" ? "Takes it." : t[1] + " of " + t[2] + " points."];
      if (step.op === "B") return ["City " + step.city + " builds " + name(step.type), ""];
      if (step.op === "L") return [who + " loads " + cargoWords(step.cargo), ""];
      if (step.op === "U") return [who + " unloads " + cargoWords(step.cargo) + (step.city !== null ? " into city " + step.city : ""), ""];
      return [step.line, ""];
    }

    /** The card's list of the plan's orders, while nothing is picked. Pointing at one shows it alone on the map. @param {HTMLElement} box */
    fillPlan(box) {
      const sec = el("div", "", "sel-sec sel-plan");
      const head = el("div", "", "sel-title");
      head.append(el("strong", this.piloting ? "Giving orders" : "Suggested orders"), el("span", String(this.plan.length), "muted"));
      const list = el("ol", "", "plan-list");
      for (const step of this.plan) {
        const [main, detail] = this.planText(step);
        const info = v.info.units[step.type];
        const row = el("li", "");
        const text = el("span", main);
        if (detail) text.append(el("small", detail));
        row.append(BitbathPieces.icon({ code: step.type, name: info ? this.world.unitTypes[step.type].name : "", naval: !!info && info.flags.split(",").includes("naval") }, V.playerColor(this.human), 18), text);
        row.onmouseenter = () => {
          this.planHover = step;
          V.draw();
        };
        row.onmouseleave = () => {
          if (this.planHover !== step) return;
          this.planHover = null;
          V.draw();
        };
        list.append(row);
      }
      sec.append(head, el("div", planWords(this.plan), "sel-hint"), list);
      box.append(sec);
    }

    // What the viewer asks for.

    /** Another game or a replay is taking this one's place. */
    close() {
      this.closed = true;
      this.recap.stop();
      this.auto = "";
      BitbathEndFx.stop(true);
      if (this.bot.stop) this.bot.stop();
      closeMenu();
      $("forecast").hidden = true;
      $("unit-ring").hidden = true;
      $("unit-ring-layer").replaceChildren($("unit-ring"));
      $("landing-layer").replaceChildren();
      if (current === this) { current = null; $("rating-result").textContent = ""; }
    }

    /** The state shown has changed: works out again what the human can do, and shows it. */
    update() {
      // A new position, keyboard pick, or inspector selection ends a click cycle.
      this.stackClick = null;
      this.loadTasks();
      if (!this.over) {
        const kit = (this.kit = new Kit.Kit(this.world, Kit.View.fromState(this.world, v.state, this.human)));
        // Check once per position so map redraws can reuse the result.
        // An adjacent enemy can stop bread production but still allows builds.
        this.occupiedCities.clear();
        for (const city of kit.view.myCities()) {
          if (kit.view.enemyAt(city.hex)) this.occupiedCities.add(city.id);
        }
        this.zoc = kit.zocHexes();
        this.paths = new BitbathRoutes.Planner(kit, this.zoc);
        const mine = this.myTurn() && v.state.player === this.human;
        if (mine) {
          let changed = false;
          for (const [id, route] of this.routes) {
            const u = kit.view.units.get(id);
            if (u?.owner === this.human && this.world.index(u.hex) !== this.world.index(route.to)) continue;
            this.routes.delete(id);
            changed = true;
          }
          if (changed) this.saveTasks();
        }
        const ids = this.selectedIds().filter(id => kit.view.units.get(id)?.owner === this.human);
        if (this.sel?.unit != null) this.sel = ids.length ? {
          hex: kit.view.units.get(ids[0]).hex, unit: ids[0], group: ids.length > 1 ? ids : undefined,
        } : null;
        this.manifest = this.transportSelection(ids, mine);
        const unit = this.unit();
        // Keep the paths for orders separate from the ranges for the map.
        this.reach = new Map();
        this.inRange = new Map();
        this.reachPaths = null;
        this.targets = [];
        this.chase = [];
        const include = (/** @type {number} */ i, /** @type {number} */ id) => {
          if (!this.inRange.has(i)) this.inRange.set(i, new Set());
          this.inRange.get(i)?.add(id);
        };
        const selected = new Set(ids);
        if (mine) for (const id of ids) {
          const u = kit.view.units.get(id);
          const reach = kit.reachable(u, this.zoc);
          include(this.world.index(u.hex), id);
          // Passengers can land on their own or sail with their selected ship.
          const riders = kit.unitType(u).transport ? kit.view.passengers(u).filter(p => selected.has(p.id)) : [];
          for (const [i, dirs] of reach) {
            this.reach.set(i, dirs);
            include(i, id);
            for (const p of riders) include(i, p.id);
          }
          if (!kit.canAttack(u)) continue;
          const targets = kit.targetsInRange(u);
          this.targets.push(...targets);
          if (!reach.size) continue;
          const hurts = this.world.damage[u.type] || {};
          for (const t of kit.view.enemyUnits()) {
            if (t.carrier || !(hurts[t.type] > 0) || targets.includes(t)) continue;
            const plan = this.attackFrom(u, t, kit, reach);
            if (plan.when === "move" && plan.from) this.chase.push({ t, from: plan.from });
          }
        }
        const key = unit ? ids.join(",") + "@" + unit.hex : "";
        if (key !== this.selectionKey) {
          this.selectionKey = key;
          this.selectionStart = performance.now();
          if (key && !reducedMotion.matches) this.animateSelection();
        }
        this.ready = mine ? kit.view.myUnits().filter((/** @type {any} */ u) => !this.routes.has(u.id) && !this.onTask(u.id) && this.canDo(u)).map((/** @type {any} */ u) => u.id).sort((/** @type {number} */ a, /** @type {number} */ b) => a - b) : [];
      }
      this.render();
    }

    /** Whether a unit is picked that can neither move to the hex this turn nor attack onto it. @param {number} q @param {number} r */
    outOfReach(q, r) {
      const unit = this.unit();
      if (!unit || this.over || !this.myTurn()) return false;
      const on = (/** @type {any} */ t) => t.q === q && t.r === r;
      const i = this.world.index([q, r]);
      if (this.blockedLanding([q, r])) return true;
      return !this.manifest?.sites.has(i) && !this.inRange.has(i) && !this.targets.some(on) && !this.chase.some((p) => on(p.t));
    }

    /** Movement hint and cost for the hex under the pointer. @param {number} q @param {number} r @returns {string[]} */
    hoverLines(q, r) {
      const unit = this.unit();
      if (!unit || !this.myTurn() || this.picking || this.marking) return [];
      const i = this.world.index([q, r]);
      const landing = this.manifest?.sites.get(i);
      if (landing) {
        if (!this.manifest.picked.length) return ["Right-click to select passengers for landing."];
        const names = landing.map(move => this.unitName(move.id)).join(" · ");
        return ["Click the arrow or right-click to land.", names, "Landing uses all remaining movement."];
      }
      const blocked = this.blockedLanding([q, r]);
      if (blocked) return [blocked];
      const dirs = this.reach.get(i);
      const group = this.sel?.group;
      if (this.kit.view.enemyAt([q, r])) {
        if (!group) return [];
        const targets = this.groupTargets([q, r]);
        if (!targets.length) return ["No one can attack here this turn."];
        if (targets.length > 1) return ["Right-click to choose a target."];
        const n = this.targets.filter(t => t === targets[0]).length + this.chase.filter(p => p.t === targets[0]).length;
        return ["Right-click to attack.", n + " of " + group.length + " can attack this turn."];
      }
      if (group || dirs === undefined) {
        const { movers, moves } = this.moveOptions([q, r]);
        const here = this.inRange.get(i);
        const range = group ? (here?.size || 0) + " of " + group.length + " in range this turn." : "";
        if (!moves.length) return group && here ? [range] : [];
        const rounds = moves.map(m => v.state.round + m.path.turns - 1);
        const first = Math.min(...rounds), last = Math.max(...rounds);
        const when = first !== last ? "Arrivals in rounds " + first + "–" + last :
          last > v.state.round ? "Arrival in round " + last : "This turn";
        const nearby = moves.filter(m => this.world.index(m.to) !== i).length;
        const board = moves.every(m => !this.kit.unitType(this.kit.view.units.get(m.id)).naval && !this.world.passable(m.to));
        const landing = movers.every(u => u.carrier && Kit.distance(u.hex, [q, r]) === 1);
        const action = board ? "Right-click to board the transport." :
          nearby ? "Right-click to move here and nearby." :
          landing ? "Right-click to land here." : "Right-click to move here.";
        const lines = [action];
        if (group) {
          lines.push(range);
          if (here && here.size < group.length && here.size <= 3) lines.push([...here].map(id => this.unitName(id)).join(" · "));
          if (nearby) lines.push((moves.length - nearby) + " here · " + nearby + " nearby");
          if (moves.length < movers.length) {
            const present = movers.filter(u => this.world.index(u.hex) === i).length;
            const skipped = movers.length - moves.length - present;
            if (present) lines.push(present + " already here.");
            if (skipped) lines.push(skipped + (skipped === 1 ? " unit will stay put." : " units will stay put."));
          }
          if (last > v.state.round) lines.push(when + ".");
        } else lines.push(moves[0].path.cost + " MP · " + when);
        if (last > v.state.round) {
          const now = moves.some(m => m.path.legs[0].turn === 0);
          lines.push((now ? "Purple" : "Starts next turn. Purple") + " shows future moves.");
        }
        return lines;
      }
      if (unit.carrier) return ["Right-click to land here.", "Landing ends movement. You keep your action."];
      const type = this.kit.unitType(unit);
      // A hex the unit couldn't otherwise enter is a transport to board, for 1 MP.
      const cost = Kit.walk(unit.hex, dirs).slice(1).reduce((/** @type {number} */ sum, /** @type {number[]} */ h) => sum + (this.world.cost(h, type.naval) || 1), 0);
      const points = cost + " of " + unit.mp + " MP";
      if (!type.naval && !this.world.passable([q, r])) return ["Right-click to board the transport.", points + " · Ends movement"];
      const stops = this.zoc.has(i) && !type.skirmish;
      return ["Right-click to move here.", points + (stops ? " · Stops in a zone of control" : "")];
    }

    /**
     * Where the picked unit would attack an enemy from, to forecast the fight.
     * `when` is "now" for an enemy in range, "move" for one it can attack
     * this turn after moving, and "later" for any other. For the last two,
     * `from` is the hex in range that leaves the unit the most hit points,
     * taken from those it can move to this turn if there are any. It is
     * undefined for "now", and for an enemy with no free hex in range.
     * @param {any} unit @param {any} target @returns {{when: string, from: number[] | undefined}}
     */
    attackFrom(unit, target, kit = this.kit, reach = this.reach) {
      const type = kit.unitType(unit);
      const inRange = (/** @type {number[]} */ h) => {
        const d = Kit.distance(h, target.hex);
        return type.range_min <= d && d <= type.range_max;
      };
      if (kit.canAttack(unit) && inRange(unit.hex)) return { when: "now", from: undefined };
      /** @type {number[][]} */
      let spots = [];
      if (kit.canAttack(unit) && !type.no_move_attack) {
        for (const i of reach.keys()) if (this.world.cost(this.world.hex(i), type.naval) && inRange(this.world.hex(i))) spots.push(this.world.hex(i));
      }
      const when = spots.length ? "move" : "later";
      if (!spots.length) {
        const n = type.range_max;
        for (let dq = -n; dq <= n; dq++) {
          for (let dr = -n; dr <= n; dr++) {
            const h = [target.hex[0] + dq, target.hex[1] + dr];
            if (!inRange(h) || this.world.index(h) < 0 || !this.world.cost(h, type.naval)) continue;
            if (!kit.view.unitsAt(h).some((/** @type {any} */ u) => u.owner !== this.human)) spots.push(h);
          }
        }
      }
      let from;
      let best = -1;
      for (const h of spots) {
        const mine = kit.predict(unit, target, h)[1];
        if (mine > best) [best, from] = [mine, h];
      }
      return { when, from };
    }

    /**
     * Shows, beside the enemy under the pointer, what an attack by the picked
     * unit would do to each side: hit points before and after, as bars and
     * as numbers. An enemy the unit can't attack from where it stands gets
     * the forecast too, as a help in deciding whether to go there.
     */
    showForecast() {
      const card = $("forecast");
      const unit = this.unit();
      const hex = v.hover;
      const can = unit && hex && this.myTurn() && !this.sel?.group && !this.picking && !this.marking && v.state.player === this.human && !v.anim && $("menu").hidden;
      // Not the units aboard a transport, which can't be attacked, nor the
      // ones this unit can't hurt, nor anything for a unit that is aboard.
      const hurts = can && !unit.carrier ? this.world.damage[unit.type] || {} : {};
      const foes = can ? this.kit.view.enemyUnits().filter((/** @type {any} */ t) => t.q === hex[0] && t.r === hex[1] && !t.carrier && hurts[t.type] > 0) : [];
      const plans = foes.map((/** @type {any} */ t) => ({ t, ...this.attackFrom(unit, t) }));
      const fights = plans.filter((p) => p.when === "now" || p.from);
      if (!unit || !hex || !fights.length) {
        card.hidden = true;
        this.forecastKey = "";
        return;
      }
      const g = v.geo;
      const key = [v.pos, unit.id, hex, g.size, g.ox, g.oy, g.w, g.h].join(" ");
      if (key === this.forecastKey) return;
      this.forecastKey = key;
      const row = (/** @type {any} */ u, /** @type {number} */ after) => {
        const max = this.kit.unitType(u).max_hp;
        const out = el("div", "", "fc-row");
        const who = el("span", (u.owner === this.human ? "Your " : "Enemy ") + this.kit.unitType(u).name, "fc-who");
        const dot = el("span", "", "fc-dot");
        dot.style.background = V.playerColor(u.owner);
        who.prepend(dot);
        const bar = el("span", "", "fc-bar");
        const keep = el("span", "");
        keep.style.background = V.playerColor(u.owner);
        keep.style.width = (100 * after) / max + "%";
        const lose = el("span", "", "fc-lose");
        lose.style.width = (100 * (u.hp - after)) / max + "%";
        bar.append(keep, lose);
        const num = el("span", u.hp + " → ", "fc-num");
        num.append(el("b", String(after)));
        const lost = u.hp - after;
        const delta = el("span", !after ? "destroyed" : lost ? "−" + lost : "no damage", "fc-delta" + (lost ? "" : " none"));
        out.append(who, bar, num, delta);
        return out;
      };
      card.replaceChildren(
        ...fights.map(({ t, from }) => {
          const [theirs, mine] = this.kit.predict(unit, t, from);
          const fight = el("div", "", "fc-fight");
          fight.append(row(t, theirs), row(unit, mine));
          return fight;
        }),
      );
      const when = fights[0].when;
      let hint = "Right-click to attack.";
      if (when === "move") hint = "Right-click to move into range and attack.";
      else if (when === "later") hint = "This unit can't attack here this turn.";
      else if (fights.length > 1) hint = "Right-click to choose a target.";
      card.append(el("div", hint, "fc-hint"));
      card.hidden = false;

      // Beside the target, and preferably beyond it as the attacker sees it.
      // Of the places that fit, it takes the one that covers the fewest
      // units, and never the two that are fighting.
      const s = g.size;
      const [w, h] = [card.offsetWidth, card.offsetHeight];
      const [tx, ty] = V.center(hex[0], hex[1]);
      const [ax, ay] = V.center(unit.hex[0], unit.hex[1]);
      const gap = s * 1.05 + 6;
      /** @type {Map<number, number>} */
      const weight = new Map();
      for (const u of this.kit.view.units.values()) weight.set(this.world.index(u.hex), 1);
      weight.set(this.world.index(hex), 100);
      weight.set(this.world.index(unit.hex), 100);
      let best = null;
      for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [1, -1], [-1, 1], [-1, -1]]) {
        const x = Math.max(4, Math.min(g.w - w - 4, dx > 0 ? tx + gap : dx < 0 ? tx - gap - w : tx - w / 2));
        const y = Math.max(4, Math.min(g.h - h - 4, dy > 0 ? ty + gap : dy < 0 ? ty - gap - h : ty - h / 2));
        let cost = 0;
        for (const [i, k] of weight) {
          const [ux, uy] = V.center(...this.world.hex(i));
          if (ux + s * 0.85 > x && ux - s * 0.85 < x + w && uy + s * 0.85 > y && uy - s * 0.85 < y + h) cost += k;
        }
        // Among equals, the side away from the attacker wins.
        const away = (dx * (tx - ax) + dy * (ty - ay)) / (Math.hypot(dx, dy) * (Math.hypot(tx - ax, ty - ay) || 1));
        const score = cost * 10 - away;
        if (!best || score < best.score) best = { x, y, score };
      }
      card.style.left = /** @type {any} */ (best).x + "px";
      card.style.top = /** @type {any} */ (best).y + "px";
    }

    /** Only the entrance needs canvas frames. A new pick restarts the same animation. */
    animateSelection() {
      if (this.animatingSelection) return;
      this.animatingSelection = true;
      const frame = (/** @type {number} */ now) => {
        if (this.closed) return;
        this.animatingSelection = !!this.selectionKey && !reducedMotion.matches && now - this.selectionStart < SELECT_MS;
        V.draw();
        if (this.animatingSelection) requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
    }

    /** Build the movement borders and shading once, in board coordinates. */
    buildReachPaths() {
      const { size: s, w, h } = v.geo;
      const world = this.world;
      const total = this.selectedIds().length;
      const dim = new Path2D(), partial = new Path2D();
      const all = new Path2D(), some = new Path2D();
      const lit = new Set(this.inRange.keys());
      for (const t of this.targets) lit.add(world.index(t.hex));
      for (const p of this.chase) lit.add(world.index(p.t.hex));

      const corner = (/** @type {number} */ x, /** @type {number} */ y, /** @type {number} */ c, k = s) => {
        const angle = Math.PI / 180 * (60 * c - 30);
        return [x + k * Math.cos(angle), y + k * Math.sin(angle)];
      };
      // Keep targets lit, leave fog alone and overlap the shaded hexes slightly to avoid seams.
      for (let i = 0; i < world.width * world.height; i++) {
        const count = this.inRange.get(i)?.size || 0;
        if (count === total || (!count && lit.has(i))) continue;
        const hex = world.hex(i);
        const [x, y] = V.center(...hex);
        if (x < -s || y < -s || x > w + s || y > h + s || !V.visibleTo(...hex, this.human)) continue;
        const path = count ? partial : dim;
        for (let c = 0; c < 6; c++) {
          const [px, py] = corner(x, y, c, s * 1.01);
          if (c) path.lineTo(px, py);
          else path.moveTo(px, py);
        }
        path.closePath();
      }

      // Keep the shared perimeter as directed edges (hex index, direction).
      // Each partial boundary belongs to the side more units can reach.
      const edges = new Set();
      for (const [i, units] of this.inRange) {
        const hex = world.hex(i);
        const [x, y] = V.center(...hex);
        for (let d = 0; d < 6; d++) {
          const neighbor = world.index(Kit.step(hex, d));
          if ((this.inRange.get(neighbor)?.size || 0) >= units.size) continue;
          if (units.size === total) {
            edges.add(6 * i + d);
          } else {
            const [ax, ay] = corner(x, y, (6 - d) % 6);
            const [bx, by] = corner(x, y, (7 - d) % 6);
            some.moveTo(ax, ay);
            some.lineTo(bx, by);
          }
        }
      }
      // Walk each loop clockwise around the reachable ground, including islands
      // and holes. At an inward turn the next edge belongs to the adjacent hex.
      for (let edge of edges) {
        const loop = [];
        while (edges.delete(edge)) {
          const i = Math.floor(edge / 6), d = edge % 6;
          const hex = world.hex(i);
          const [x, y] = V.center(...hex);
          loop.push(corner(x, y, (6 - d) % 6));
          const next = (d + 5) % 6;
          const j = world.index(Kit.step(hex, next));
          edge = this.inRange.get(j)?.size === total ? 6 * j + (d + 1) % 6 : 6 * i + next;
        }
        // Round just the first and last fifth of each side.
        for (let j = 0; j < loop.length; j++) {
          const [x, y] = loop[j];
          const [ax, ay] = loop[(j + loop.length - 1) % loop.length];
          const [bx, by] = loop[(j + 1) % loop.length];
          const px = x + (ax - x) * .2, py = y + (ay - y) * .2;
          if (j) all.lineTo(px, py);
          else all.moveTo(px, py);
          all.quadraticCurveTo(x, y, x + (bx - x) * .2, y + (by - y) * .2);
        }
        all.closePath();
      }
      const outside = new Path2D(all);
      outside.rect(0, 0, w, h);
      return { geo: v.geo, dim, partial, all, some, outside };
    }

    /** @param {CanvasRenderingContext2D} ctx @param {number} t */
    drawReach(ctx, t) {
      if (!this.reachPaths || this.reachPaths.geo !== v.geo) this.reachPaths = this.buildReachPaths();
      const { dim, partial, all, some, outside } = this.reachPaths;
      const s = v.geo.size;
      const amber = V.cssVar("--selection");
      const flash = Math.sin(Math.PI * Math.sqrt(t)) * (1 - t);
      const show = .32 + .68 * Math.min(1, t * 4.5);
      ctx.save();
      ctx.lineCap = ctx.lineJoin = "round";
      ctx.fillStyle = v.dark ? "rgba(0,0,0,.22)" : "rgba(49,32,16,.08)";
      ctx.globalAlpha = show;
      ctx.fill(dim);
      if (this.sel?.group) {
        ctx.globalAlpha = show * .42;
        ctx.fill(partial);
        ctx.globalAlpha = show;
        // Fit whole dashes to each hex edge, even when zoomed out.
        const step = s / (s < 15 ? 1 : s < 26 ? 2 : 3);
        ctx.setLineDash([step / 2, step / 2]);
        ctx.lineDashOffset = -step / 4;
        ctx.lineWidth = Math.max(1.75, s * .08) * 2;
        ctx.strokeStyle = v.dark ? "rgba(0,0,0,.7)" : "rgba(255,255,255,.9)";
        ctx.stroke(some);
        ctx.strokeStyle = V.cssVar("--partial-reach");
        ctx.lineWidth /= 2;
        ctx.stroke(some);
        ctx.setLineDash([]);
      }
      // Confine the soft highlight to the outside so terrain stays clear.
      ctx.save();
      ctx.clip(outside, "evenodd");
      ctx.strokeStyle = amber;
      for (let j = 1; j <= 7; j++) {
        ctx.globalAlpha = show * (8 - j) * (.028 + .03 * flash);
        ctx.lineWidth = s * (.92 + .43 * flash) * j / 7;
        ctx.stroke(all);
      }
      ctx.restore();
      const width = Math.max(1.9, s * (.075 + .019 * flash));
      ctx.strokeStyle = "rgba(115,44,5,.62)";
      ctx.lineWidth = width + 1.6;
      ctx.stroke(all);
      ctx.strokeStyle = amber;
      ctx.lineWidth = width;
      ctx.stroke(all);
      if (flash) {
        ctx.globalAlpha = show * flash;
        ctx.strokeStyle = "#ffdf8a";
        ctx.lineWidth = width * .5;
        ctx.stroke(all);
      }
      ctx.restore();
    }

    /** Where the picked unit can go and the route to the previewed hex.
     * @param {CanvasRenderingContext2D} ctx
     * @param {number[] | null} [destination] Defaults to the hex under the pointer.
     * @param {number} [inset] Fraction of the final step reserved for a destination marker.
     */
    drawUnder(ctx, destination = v.hover, inset = 0) {
      this.ringIds.clear();
      if (!this.over) for (const id of this.selectedIds()) {
        const u = this.kit.view.units.get(id);
        if (u && !(u.carrier && this.manifest)) this.ringIds.add(u.carrier || id);
      }
      const t = reducedMotion.matches ? 1 : Math.min(1, (performance.now() - this.selectionStart) / SELECT_MS);
      this.lift = t === 1 ? 1 : 1 - Math.exp(-6 * t) * Math.cos(8 * t);
      if (this.over || this.closed || !this.kit || this.picking) return;
      // Saved routes remain visible while waiting. Only preview new orders on our turn.
      if (!this.myTurn() || v.state.player !== this.human) return this.drawRoutes(ctx, [], false);
      const unit = this.unit();
      const s = v.geo.size;
      if (unit && this.reach.size && !(this.manifest?.picked.length && !this.manifest.sailing)) this.drawReach(ctx, t);
      if (this.manifest?.picked.length && !this.marking) {
        ctx.save();
        ctx.strokeStyle = V.cssVar("--selection");
        ctx.lineWidth = Math.max(2, s * .07);
        for (const i of this.manifest.sites.keys()) {
          const [x, y] = V.center(...this.world.hex(i));
          V.hexPath(ctx, x, y, s * .89);
          ctx.stroke();
        }
        ctx.restore();
      }
      const hover = unit && !this.marking && destination && !this.blockedLanding(destination) ? destination : null;
      const direct = hover && !this.sel?.group && this.reach.has(this.world.index(hover));
      const preview = hover && !direct && !this.kit.view.enemyAt(hover) ?
        this.manifest?.sites.get(this.world.index(hover)) || this.moveOptions(hover).moves : [];
      this.drawRoutes(ctx, preview, !!direct);
      if (!hover || this.sel?.group) return;
      ctx.save();
      // The way to the hex under the pointer, or to where the unit would attack the enemy there from.
      const plan = hover ? this.chase.find((p) => p.t.q === hover[0] && p.t.r === hover[1]) : undefined;
      const dirs = hover ? this.reach.get(this.world.index(plan ? plan.from : hover)) : undefined;
      if (dirs !== undefined) {
        // A move not yet made is dashed and in the text's color, so it can't
        // be taken for the trail of one already made, which is solid and in
        // the player's color.
        ctx.globalAlpha = 0.9;
        ctx.fillStyle = ctx.strokeStyle = V.cssVar("--text");
        ctx.lineWidth = Math.max(2, s * 0.11);
        ctx.lineCap = ctx.lineJoin = "round";
        ctx.setLineDash([s * 0.22, s * 0.24]);
        const path = V.centers(Kit.walk(unit.hex, dirs));
        if (inset && path.length > 1) {
          const [from, to] = path.slice(-2);
          to[0] += (from[0] - to[0]) * inset;
          to[1] += (from[1] - to[1]) * inset;
        }
        V.arrow(ctx, path);
        ctx.setLineDash([]);
      }
      ctx.restore();
    }

    /** @param {number} id */
    routePath(id) {
      const order = this.routes.get(id);
      const u = this.kit.view.units.get(id);
      if (!order || !u) return null;
      // Round numbers advance before player two gets their next movement allowance.
      const defer = v.state.player !== this.human || order.after >= v.state.round;
      return this.paths.path(u, order.to, defer);
    }

    /** Pending orders stay visible after deselecting. A preview temporarily
     * replaces the selected paths. Shared legs need just one arrow.
     * @param {CanvasRenderingContext2D} ctx @param {any[]} preview @param {boolean} direct */
    drawRoutes(ctx, preview, direct) {
      if (!this.routes.size && !preview.length) return;
      const s = v.geo.size;
      const selected = new Set(this.selectedIds());
      const lines = new Map();
      const points = new Map();
      const trace = (path, queued, focus) => {
        if (!path) return;
        for (const leg of path.legs) {
          const future = queued || leg.turn > 0;
          const key = future + ":" + leg.hexes.join(" ");
          if (!lines.get(key)?.focus) lines.set(key, { leg, future, focus });
          const end = leg.hexes.at(-1);
          if (focus && future && leg.turn && s >= 15 && !this.kit.view.unitsAt(end).length) {
            const i = this.world.index(end);
            points.set(i, Math.max(leg.turn, points.get(i) || 0));
          }
        }
      };
      for (const id of this.routes.keys()) {
        if (selected.has(id) && (direct || preview.some(m => m.id === id))) continue;
        trace(this.routePath(id), true, selected.has(id));
      }
      for (const m of preview) trace(m.path, false, true);
      ctx.save();
      ctx.lineCap = ctx.lineJoin = "round";
      ctx.setLineDash([s * 0.24, s * 0.21]);
      for (const { leg, future, focus } of lines.values()) {
        const pts = V.centers(leg.hexes);
        ctx.globalAlpha = focus || !selected.size ? 0.98 : 0.48;
        ctx.fillStyle = ctx.strokeStyle = future ? "#392249" : V.cssVar("--panel");
        ctx.lineWidth = Math.max(3, s * 0.18);
        V.arrow(ctx, pts, s * 0.47);
        ctx.fillStyle = ctx.strokeStyle = future ? PILOT_COLOR : V.cssVar("--text");
        ctx.lineWidth = Math.max(1.8, s * 0.095);
        V.arrow(ctx, pts, s * 0.38);
      }
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;
      const size = Math.max(10, Math.min(13, s * 0.44));
      ctx.font = "600 " + size + "px system-ui";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      for (const [i, turn] of points) {
        const hex = this.world.hex(i);
        let [x, y] = V.center(...hex);
        if (this.kit.view.cityAt(hex) || this.kit.view.siteAt(hex)) {
          x += s * 0.52;
          y -= s * 0.47;
        }
        const label = "+" + turn;
        const r = Math.max(size * 0.84, ctx.measureText(label).width / 2 + 2);
        ctx.fillStyle = "#692492";
        ctx.strokeStyle = "#efceff";
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(x, y, r, 0, 2 * Math.PI);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = "white";
        ctx.fillText(label, x, y);
      }
      ctx.restore();
    }

    /**
     * Marks each of the human's cities that can still build this turn with a
     * small gold "+" on its hex's corner, clear of the units on it. A city that has
     * built, is full, or has no gold for even the cheapest unit has none.
     * @param {CanvasRenderingContext2D} ctx
     */
    drawBuildBadges(ctx) {
      if (this.over || !this.kit || !this.myTurn() || v.state.player !== this.human) return;
      const types = /** @type {any[]} */ (Object.values(this.world.unitTypes));
      const s = v.geo.size;
      // Small and a little see-through: it's a reminder, not a call to act.
      const r = Math.max(3.5, s * 0.14);
      ctx.save();
      ctx.globalAlpha = 0.85;
      ctx.lineCap = "round";
      for (const city of this.kit.view.cities.values()) {
        if (city.owner !== this.human || types.every((t) => this.cantBuild(city, t))) continue;
        const [cx, cy] = V.center(city.hex[0], city.hex[1]);
        const [x, y] = [cx + s * 0.62, cy - s * 0.52];
        ctx.beginPath();
        ctx.arc(x, y, r, 0, 2 * Math.PI);
        ctx.fillStyle = "#fab005";
        ctx.fill();
        ctx.beginPath();
        ctx.moveTo(x - r * 0.5, y);
        ctx.lineTo(x + r * 0.5, y);
        ctx.moveTo(x, y - r * 0.5);
        ctx.lineTo(x, y + r * 0.5);
        ctx.lineWidth = Math.max(1, r * 0.25);
        ctx.strokeStyle = "rgba(0,0,0,.7)";
        ctx.stroke();
      }
      ctx.restore();
    }

    /**
     * With supply on: a mark on each of the human's units that is short of
     * rations. It is amber when the rations left wouldn't last
     * `HUNGRY_TURNS` turns of marching and fighting, and red when there are
     * none. The viewer draws the bread and wheat on the map.
     * @param {CanvasRenderingContext2D} ctx
     */
    drawSupply(ctx) {
      if (this.over || !this.kit || !this.world.supply) return;
      const view = this.kit.view;
      const c = this.world.c;
      ctx.save();
      const low = HUNGRY_TURNS * ((c.eat_base || 0) + (c.eat_move || 0) + (c.eat_attack || 0));
      for (const u of view.myUnits()) {
        const at = u.carrier ? null : v.unitPos.get(u.id);
        if (!at || u.rations >= low) continue;
        const [x, y, rad] = at;
        const r = Math.max(3, rad * 0.36);
        const [bx, by] = [x - rad * 0.8, y + rad * 0.45];
        ctx.beginPath();
        ctx.arc(bx, by, r, 0, 2 * Math.PI);
        ctx.fillStyle = u.rations ? "#fab005" : "#f03e3e";
        ctx.fill();
        ctx.lineWidth = Math.max(1, r * 0.25);
        ctx.strokeStyle = "rgba(0,0,0,.75)";
        ctx.stroke();
        // An exclamation mark.
        ctx.fillStyle = "rgba(0,0,0,.85)";
        ctx.fillRect(bx - r * 0.14, by - r * 0.6, r * 0.28, r * 0.72);
        ctx.fillRect(bx - r * 0.14, by + r * 0.3, r * 0.28, r * 0.28);
      }
      ctx.restore();
    }

    /** Build the label and landing controls once per selection. */
    renderLandings() {
      const layer = $("landing-layer");
      layer.replaceChildren();
      const m = this.manifest;
      if (!m || !this.sel || m.landed.length || this.picking || this.marking) return;
      const tag = el("div", "", "passenger-tag");
      const n = m.picked.length;
      if (m.sailing) {
        tag.textContent = this.unitName(m.ship.id) + (n ? " + " + n : "");
      } else {
        const portrait = el("span", "", "passenger-portrait");
        if (n === 1) portrait.append(this.token(m.picked[0], 22));
        else {
          portrait.style.setProperty("--owner", V.playerColor(m.ship.owner));
          portrait.append($("passenger-group").content.cloneNode(true));
        }
        tag.append(portrait, n === 1 ? this.unitName(m.picked[0].id) : n + " passengers");
      }
      layer.append(tag);
      if (n && this.myTurn()) for (const [i, moves] of m.sites) {
        const hex = this.world.hex(i);
        const marker = el("button", "", "landing-marker");
        marker.dataset.index = i;
        marker.classList.toggle("occupied", !!this.kit.view.friendsAt(hex));
        marker.title = "Land " + moves.map(move => this.unitName(move.id)).join(" and ") + " at " + hex.join(", ");
        marker.setAttribute("aria-label", marker.title);
        marker.append($("landing-arrow").content.cloneNode(true), el("span", "Land", "land-label"));
        if (moves.length < n) marker.append(String(moves.length));
        marker.onclick = e => { if (!e.shiftKey) this.landAt(i); };
        marker.oncontextmenu = e => { e.preventDefault(); this.landAt(i); };
        layer.append(marker);
      }
      this.positionLandings();
    }

    /** Follow the ship through zooming, panning and movement. Keep the name
     * clear of the highlighted shores. */
    positionLandings() {
      const layer = $("landing-layer");
      const tag = layer.firstElementChild;
      if (!tag) return;
      const at = this.manifest && v.unitPos.get(this.manifest.ship.id);
      layer.hidden = !at || this.over || !this.sel;
      if (layer.hidden) return;
      const [x, y, radius] = at;
      const { w, h, size } = v.geo;
      let above = radius * 1.6 + 8, below = above;
      layer.classList.toggle("compact", size < 38);
      layer.style.setProperty("--hex", size + "px");
      for (const marker of layer.querySelectorAll(".landing-marker")) {
        const [cx, cy] = V.center(...this.world.hex(Number(marker.dataset.index)));
        marker.style.left = cx + "px";
        marker.style.top = cy + "px";
        if (cy < y - size) above = Math.max(above, y - cy + size * .8 + 6);
        if (cy > y + size) below = Math.max(below, cy - y + size * .8 + 6);
      }
      const flip = y < above + 40 && y + below + 40 < h;
      tag.classList.toggle("below", flip);
      const shift = Math.max(68 - x, Math.min(0, w - 68 - x));
      tag.hidden = x < 0 || x > w || y < 0 || y > h;
      tag.style.setProperty("--shift", shift + "px");
      tag.style.left = x + shift + "px";
      tag.style.top = (flip ? y + below : y - above) + "px";
    }

    /** Over the units: a ring on the picked unit or hex, and on each enemy the unit can attack. @param {CanvasRenderingContext2D} ctx */
    drawOver(ctx) {
      this.showForecast();
      this.drawBuildBadges(ctx);
      this.drawSupply(ctx);
      this.drawTasks(ctx);
      this.drawPlan(ctx);
      this.positionLandings();
      const layer = $("unit-ring-layer");
      const shown = this.ringIds;
      while (layer.children.length > Math.max(1, shown.size)) layer.lastElementChild.remove();
      $("unit-ring").hidden = !shown.size;
      if (this.over || !this.sel) return;
      const s = v.geo.size;
      // Cut out the health bars, including those of neighbors in a stack.
      // The mask stays fixed while the segments turn underneath.
      if (shown.size) {
        let clip = "M0 0H" + v.geo.w + "V" + v.geo.h + "H0Z";
        for (const [id, at] of v.unitPos) {
          if (!shown.has(id) && at[2] >= s * .4) continue;
          const [x, y, w, h] = V.healthRect(at);
          clip += "M" + x + " " + y + "h" + w + "v" + h + "h-" + w + "Z";
        }
        layer.style.clipPath = 'path(evenodd, "' + clip + '")';
      }
      ctx.save();
      let index = 0;
      for (const id of shown) {
        if (index === layer.children.length) layer.append(el("div", ""));
        const ring = layer.children[index++];
        const at = v.unitPos.get(id);
        ring.hidden = !at;
        if (!at) continue;
        // Tuck each stack ring close to its token. Leave more space around
        // the corners of a ship and the cargo gauge on a wagon.
        const [x, y, radius] = at;
        const type = this.kit.unitType(this.kit.view.units.get(id));
        const stack = radius < s * .4;
        const width = Math.max(2.4, radius * (stack ? .23 : .3));
        const fit = type.naval || type.carry ? 1.53 : stack ? 1.22 : 1.33;
        const size = radius * (fit + (stack ? .19 : .34) * (1 - this.lift));
        ring.style.left = x + "px";
        ring.style.top = y + radius * .12 * this.lift + "px";
        ring.style.width = 2 * size + width + "px";
        ring.style.setProperty("--band", width + "px");
      }
      if (!shown.size && !this.manifest?.picked.length) {
        const [x, y] = V.center(this.sel.hex[0], this.sel.hex[1]);
        ctx.strokeStyle = V.cssVar("--text");
        ctx.lineWidth = Math.max(2, s * 0.1);
        V.hexPath(ctx, x, y, s * 0.9);
        ctx.stroke();
      }
      ctx.strokeStyle = "#f03e3e";
      ctx.lineWidth = Math.max(2, s * 0.14);
      ctx.setLineDash([s * 0.3, s * 0.2]);
      for (const key of new Set(this.targets.map((t) => this.world.index(t.hex)))) {
        const [x, y] = V.center(...this.world.hex(key));
        V.hexPath(ctx, x, y, s * 0.88);
        ctx.stroke();
      }
      // Fainter and thinner, the enemies it can attack after a move.
      ctx.globalAlpha = 0.5;
      ctx.lineWidth = Math.max(1.5, s * 0.08);
      for (const key of new Set(this.chase.map((p) => this.world.index(p.t.hex)))) {
        const [x, y] = V.center(...this.world.hex(key));
        V.hexPath(ctx, x, y, s * 0.88);
        ctx.stroke();
      }
      ctx.restore();
    }

    /**
     * Shows whose turn it is, over the board for a moment, each time the
     * turn changes hands, and lights up the status line as the turn comes
     * back to the human. While the autopilot plays every turn it stays
     * quiet: the turns go by too fast for it.
     */
    announce() {
      const turns = v.replay ? v.replay.turns : [];
      const last = turns[turns.length - 1];
      // Matches send a position directly. Against a local bot the turn starts
      // before the board catches up, and Autopilot still plays on your side.
      const active = this.over || this.closed ? 0 : v.play?.position?.player ?? last?.player;
      $("score-you").ariaCurrent = active === this.human ? "true" : null;
      $("score-foe").ariaCurrent = active === 3 - this.human ? "true" : null;

      const key = !last || this.over || this.closed ? "" : turns.length + ":" + last.player;
      if (key === this.announced) return;
      this.announced = key;
      if (!key || this.auto === "run") return;
      const mine = last.player === this.human;
      const banner = $("turn-banner");
      /** @type {HTMLElement} */ (banner.querySelector("b")).textContent = mine ? "Your turn" : this.botName + "'s turn";
      /** @type {HTMLElement} */ (banner.querySelector("span")).textContent = "Round " + (last.round || v.state.round) + " of " + this.world.c.round_limit;
      banner.className = "show p" + last.player + (mine ? " mine" : "");
      if (mine && this.recap.events.length) banner.classList.add("recapping");
      clearTimeout(bannerTimer);
      bannerTimer = setTimeout(() => banner.classList.remove("show"), mine ? 1400 : 1000);
      if (mine) {
        const status = $("play-status");
        status.classList.remove("flash");
        void status.offsetWidth;
        status.classList.add("flash");
      }
    }

    // In play, only the inspector between the turn and Autopilot sections scrolls.
    render() {
      const mine = this.myTurn();
      const result = v.replay.result;
      if (!this.mapName) {
        const { width, height, supply } = this.world;
        const map = MAPS.find(m => {
          const [w, h] = mapSize(m);
          return width === w && height === h && !!supply === (m.rules === "strategic");
        });
        this.mapName = map?.name || "Game";
      }
      $("map-name").textContent = this.mapName;
      if (v.replay.header.league === "minute" || V.compact.matches) {
        const league = BitbathLeagues.names[v.replay.header.league];
        if (league) $("map-name").append(el("small", league));
      }
      $("map-info").textContent = this.mapName + " · " + this.world.width + " × " + this.world.height + " · " + v.replay.header.map;
      let status = this.botName + " is moving…";
      if (this.over && result) status = !result.winner ? "Draw" : (result.winner === this.human ? "You won by " : "You lost by ") + result.reason;
      else if (this.undoing) status = "Undoing…";
      else if (this.marching) status = "Giving orders…";
      else if (this.piloting) status = this.auto ? "Autopilot playing" : "Giving orders…";
      else if (mine) status = "Your turn";
      $("play-status").textContent = status;
      $("play-round").textContent = this.over ? "" : "Round " + v.state.round + " / " + this.world.c.round_limit;
      this.announce();
      this.renderUndo();
      $("end-turn").hidden = $("next-unit").hidden = this.over;
      $("save-replay").hidden = $("play-again").hidden = !this.over;
      $("end-turn").disabled = !mine || !!this.picking;
      $("next-unit").disabled = !mine || !this.ready.length || !!this.picking;
      $("selection").hidden = $("pilot").hidden = $("history").hidden = this.over;
      const note = $("play-note");
      note.replaceChildren();
      note.classList.toggle("warn", !this.over && !!this.problem);
      if (this.over) {
        note.textContent = (this.failNote ? this.failNote + " " : "") + "Step through the game below, or save it as a replay.";
        return;
      }
      if (this.marching) {
        const stop = el("button", "Stop", "sel-link");
        stop.onclick = () => { this.stopOrders = true; };
        note.append(el("span", V.compact.matches ? "Giving orders…" : "Press Esc to stop after this order."), stop);
      } else if (this.picking || this.marking) {
        const done = el("button", this.marking ? "Done" : "Cancel", "sel-link");
        done.onclick = () => this.stopPointing();
        const guide = (V.compact.matches ? "Tap" : "Click") + " hexes to add or remove markers.";
        note.append(el("span", this.problem || (this.picking ? this.pickingNote() : guide)), done);
      } else if (this.problem) note.textContent = this.problem;
      if (this.problem) $("inspector").scrollTop = 0;

      const suggesting = mine && !!this.plan;
      $("pilot-suggest").hidden = $("pilot-turn").hidden = $("pilot-run").hidden = suggesting || !!this.auto;
      $("pilot-suggest").disabled = $("pilot-turn").disabled = !mine || !!this.picking;
      $("pilot-run").disabled = $("pilot-accept").disabled = !!this.picking || this.marching;
      $("pilot-accept").hidden = $("pilot-dismiss").hidden = !suggesting;
      $("pilot-pause").hidden = !this.auto;
      $("pilot-settings").disabled = !!this.picking || this.marching;
      this.renderTasks();
      this.recap.render();
      this.renderSelection(mine);
      if (V.compact.matches) quickOrders(this);
    }

    /** A live order points to its subject on the current board. It never rewinds the game.
     * @param {string[]} orders @param {HTMLButtonElement[]} rows */
    renderOrders(orders, rows) {
      const list = $("turn-orders");
      list.replaceChildren();
      orders.forEach((order, i) => {
        const subject = Pilot.subject(order);
        const row = rows[i];
        row.onclick = () => {
          const id = Number(subject.slice(1));
          const view = this.kit.view;
          const city = subject[0] === "C";
          const target = city ? view.cities[id] : view.units.get(id);
          if (!target || target.owner !== this.human) {
            row.append(el("small", "No longer under your control."));
            row.disabled = true;
            return;
          }
          $("turn-dialog").close();
          this.inspect(target.hex, city ? null : id);
        };
        list.append(row);
      });
    }

    /** @param {boolean} mine */
    renderSelection(mine) {
      const box = $("selection");
      const focused = box.contains(document.activeElement);
      box.inert = !!this.picking || this.marching;
      box.replaceChildren();
      this.renderLandings();
      if (!this.kit) return;
      if (!this.sel && this.plan?.length) {
        this.fillPlan(box);
      } else if (!this.sel) {
        this.fillRoster(box, mine);
      } else {
        if (this.manifest) this.fillManifest(box, mine);
        if (!this.sel.group) this.fillSelection(box, mine);
        else if (this.manifest) this.fillRoutes(box, this.sel.group);
        else this.fillGroup(box, this.sel.group);
      }
      if (focused) $("canvas").focus({ preventScroll: true });
    }

    /** @param {any} unit @param {number} [size] */
    token(unit, size = 23) {
      const type = this.kit.unitType(unit);
      return BitbathPieces.icon({ code: type.code, name: type.name, naval: type.naval }, V.playerColor(unit.owner), size);
    }

    /** @param {HTMLElement} box @param {boolean} mine */
    fillManifest(box, mine) {
      const { ship, aboard, ashore, sailing, picked, landed, ready, sites } = this.manifest;
      const selectShip = () => this.inspect(ship.hex, ship.id);
      const selectReady = () => this.selectGroup(ready);
      const selected = this.selectedIds();
      const row = (u, status, active, toggle = null) => {
        const line = el("div", "", "passenger-row" + (active ? " chosen" : ""));
        const name = el("button", "");
        name.setAttribute("aria-pressed", String(active));
        const text = el("span", this.unitName(u.id));
        if (this.kit.unitType(u).carry) {
          text.className = "unit-text";
          text.append(el("small", u.wheat || u.bread ? cargoWords(u) : "Empty"));
        }
        name.append(this.token(u), text, el("small", status));
        name.onclick = e => e.shiftKey && toggle ? toggle() : this.inspect(u.hex, u.id);
        line.append(name);
        return line;
      };
      const header = row(ship, ship.mp + " MP" + (ship.fresh ? " · New" : ship.mp ? "" : " · Moved"), sailing);
      header.classList.add("ship-row");
      const link = el("button", sailing && !picked.length ? "All units" : "Select ship", "sel-link");
      link.onclick = sailing && !picked.length ? () => this.showRoster() : selectShip;
      header.append(link);
      box.append(header);

      const title = el("div", "", "sel-title aboard-title");
      title.append(el("b", "Aboard · " + aboard.length));
      if (mine && !sailing && ready.length && !ready.every(id => selected.includes(id))) {
        const all = el("button", "Select ready (" + ready.length + ")", "sel-link");
        all.onclick = selectReady;
        title.append(all);
      }
      box.append(title);
      for (const u of aboard) {
        const active = selected.includes(u.id);
        const label = el("label", "");
        const check = document.createElement("input");
        check.type = "checkbox";
        check.setAttribute("aria-label", "Include " + this.unitName(u.id) + " in landing");
        check.disabled = !mine || !ready.includes(u.id);
        check.checked = active && !check.disabled;
        const toggle = () => {
          const ids = ready.filter(id => id === u.id ? !active : selected.includes(id));
          if (ids.length) this.selectGroup(ids);
          else selectShip();
        };
        check.onchange = toggle;
        const line = row(u, u.mp + " MP", active, check.disabled ? null : toggle);
        if (check.disabled) line.classList.add("waiting");
        label.append(check);
        line.append(label);
        box.append(line);
      }
      if (ashore.length) {
        box.append(el("b", "On shore", "ashore-title"));
        for (const u of ashore) {
          const active = selected.includes(u.id);
          box.append(row(u, active ? "Selected" : "Landed", active));
        }
      }
      if (!mine) return;
      const order = el("div", "", "landing-order");
      if (landed.length) {
        order.append(el("span", landed.length === 1 ? "Landed" : landed.length + " units landed"));
        // Landing spends the passenger's movement. A return trip is an
        // ordinary cancellable route, only offered if everyone can board.
        if (!this.routes.has(ship.id) && landed.every(u => !this.routes.has(u.id)) &&
            this.kit.transportWithRoom(ship.hex)?.id === ship.id && aboard.length + landed.length <= this.world.c.passengers_max) {
          const moves = this.paths.group(landed, ship.hex, this.routes);
          if (moves.length === landed.length) {
            const board = el("button", "Board next turn", "sel-link");
            board.title = "Queue a return to (" + ship.hex.join(", ") + "). Leave the transport here to board.";
            board.onclick = () => this.issue(moves);
            order.append(board);
          }
        }
      } else if (!picked.length && sites.size) {
        const land = el("button", "Land passengers (" + ready.length + ")", "primary");
        land.onclick = selectReady;
        order.append(land);
      } else if (aboard.length) {
        const remaining = (picked.length ? picked : aboard).some(u => u.mp && this.kit.canAct(u));
        const hint = sites.size ? "Choose a landing hex" : remaining ? "No available shore nearby" :
          picked.length ? "No MP left this turn" : "Passengers have no MP left this turn";
        order.append(el("span", hint));
        if (picked.length) {
          const cancel = el("button", "Cancel", "sel-link");
          cancel.onclick = selectShip;
          order.append(cancel);
        }
      }
      if (order.childElementCount) box.append(order);
      if (picked.length && sites.size) {
        const partial = [...sites.values()].some(moves => moves.length < picked.length);
        box.append(el("div", (partial ? "Numbers show how many can land. " : "") +
          (sailing && ship.mp ? "Right-click water to sail." : "Landing uses all remaining movement."), "sel-hint"));
      }
    }

    /** @param {any} u */
    hungry(u) {
      const c = this.world.c;
      return this.world.supply && u.rations < HUNGRY_TURNS * (c.eat_base + c.eat_move + c.eat_attack);
    }

    /** One compact row in a roster or stack. Show exceptional states even when unselected.
     * @param {any} u @param {boolean} [stack] */
    unitRow(u, stack = false) {
      const own = u.owner === this.human;
      const type = this.kit.unitType(u);
      const ready = own && this.ready.includes(u.id);
      const row = el(own ? "button" : "div", "", "sel-unit" + (u.carrier && stack ? " aboard" : ""));
      const text = el("span", "", "unit-text");
      text.append(el("span", this.unitName(u.id)));
      const extra = [];
      if (!own || u.hp < type.max_hp) extra.push(u.hp + " HP");
      if (u.fort) extra.push("dug in " + u.fort);
      if (u.carrier) extra.push("aboard " + u.carrier);
      if (this.world.supply && (!own || this.hungry(u))) extra.push(u.rations + " rations");
      if (type.carry && (u.wheat || u.bread)) extra.push(cargoWords(u));
      if (type.transport) extra.push(this.kit.view.passengers(u).length + " aboard");
      let status = !own ? "Enemy" : u.fresh ? "New" : u.acted ? "Done" : u.mp + " MP";
      if (own && this.onTask(u.id)) status = this.tasks.assignments[u.id].task === "gather" ? "Gathering" : "On task";
      if (own && this.handedBack.has(u.id)) status = "Needs orders";
      const route = own && this.routes.get(u.id);
      if (route) {
        status = "→ " + route.to.join(", ");
        row.classList.add("routed");
        if (this.myTurn()) {
          const path = this.routePath(u.id);
          extra.push(!path ? "Route blocked" : path.turns === 1 ? "Arrives this turn" : "Arrives in round " + (v.state.round + path.turns - 1));
        }
      }
      if (extra.length) text.append(el("small", extra.join(" · "), this.hungry(u) ? "hungry" : ""));
      row.append(this.token(u), text, el("span", status, ready ? "ready" : "muted"));
      if (own) {
        row.onclick = () => this.inspect(u.hex, u.id);
        if (this.tasks.assignments[u.id]) row.title = this.taskWords(u.id);
        else if (u.fresh) row.title = "Available next turn";
      }
      return row;
    }

    /** @param {HTMLElement} box @param {number[]} ids */
    fillGroup(box, ids) {
      const title = el("div", "", "sel-title");
      const clear = el("button", "Deselect", "sel-link");
      clear.onclick = () => this.select(null);
      title.append(el("strong", ids.length + " units selected"), clear);
      box.append(title, el("div", "Right-click to move or attack. Shift-click to change the group.", "sel-hint"));
      const ranges = [...this.inRange.values()];
      if (this.reach.size && ranges.some(units => units.size < ids.length)) {
        const shared = ranges.some(units => units.size === ids.length);
        const key = el("div", shared ? "In range this turn" : "", "range-key");
        if (shared) key.append(el("span", "All"));
        key.append(el("span", shared ? "Some" : "No shared destination this turn", "partial"));
        box.append(key);
      }
      this.fillRoutes(box, ids);
      const list = el("div", "", "sel-list");
      for (const id of ids) {
        const row = el("div", "", "group-member");
        const remove = el("button", "×");
        remove.title = "Remove " + this.unitName(id) + " from selection";
        remove.setAttribute("aria-label", remove.title);
        remove.onclick = () => this.selectGroup(ids.filter(other => other !== id));
        row.append(this.unitRow(this.kit.view.units.get(id)), remove);
        list.append(row);
      }
      box.append(list);
    }

    /** @param {HTMLElement} box @param {number[]} ids */
    fillRoutes(box, ids) {
      const active = ids.filter(id => this.routes.has(id));
      if (!active.length) return;
      const card = el("div", "", "route-card");
      const due = active.filter(id => this.routes.get(id).after < v.state.round);
      const one = active.length === 1;
      const title = one ? "Route to (" + this.routes.get(active[0]).to.join(", ") + ")" : active.length + " routes";
      const head = el("div", "", "sel-title");
      head.append(el("b", title));
      const cancel = el("button", one ? "Cancel route" : "Cancel routes", "sel-link");
      cancel.disabled = !this.myTurn();
      cancel.title = "Cancel pending moves" + (this.sel ? " (Backspace)" : "");
      cancel.onclick = () => this.cancelRoutes(active);
      head.append(cancel);
      card.append(head);
      if (this.myTurn()) {
        const paths = active.map(id => this.routePath(id));
        const blocked = paths.filter(p => !p).length;
        const round = v.state.round + Math.max(...paths.map(p => p?.turns || 1)) - 1;
        const info = blocked ? (one ? "Route blocked" : blocked + " blocked") :
          (one ? "Arrival" : "Last arrival") + " in round " + round;
        const when = due.length ? "Moves at turn end" : "Resumes next round";
        card.append(el("div", info + (blocked === active.length ? "" : " · " + when), "route-info"));
        if (due.length && blocked < active.length) {
          const now = el("button", "Move now");
          now.onclick = () => this.continueRoutes(due);
          card.append(now);
        }
      }
      box.append(card);
    }

    /** @param {HTMLElement} box @param {boolean} mine */
    fillRoster(box, mine) {
      const view = this.kit.view;
      const units = /** @type {any[]} */ (view.myUnits());
      const ready = new Set(this.ready);
      const rank = (/** @type {any} */ u) => ready.has(u.id) ? 0 : this.onTask(u.id) ? 1 : 2;
      units.sort((a, b) => rank(a) - rank(b) || a.id - b.id);
      const busy = units.filter(u => this.onTask(u.id)).length;
      const summary = mine ? ready.size + " ready" + (busy ? " · " + busy + (busy === 1 ? " on a task" : " on tasks") : "") : units.length + " total";
      const title = el("div", "", "sel-title");
      title.append(el("strong", "Units"), el("span", summary, "muted"));
      const cities = /** @type {any[]} */ (view.myCities());
      const list = el("div", "", "sel-list");
      for (const u of units) list.append(this.unitRow(u));
      if (!units.length && cities.some(city => !this.cityUse(city)))
        list.append(el("div", "Select a city to build a unit.", "sel-hint"));
      box.append(title);
      if (units.length > 1 && !this.routes.size && mine)
        box.append(el("div", V.compact.matches ? "Hold a unit on the map to add it to a group." : "Drag to select a group. Alt-drag to pan.", "sel-hint"));
      this.fillRoutes(box, [...this.routes.keys()]);
      box.append(list);
      // City shortcuts also work for a garrison hidden under a stack.
      if (!cities.length) return;
      const towns = el("div", "", "sel-sec sel-list");
      towns.append(el("b", "Cities"));
      for (const city of cities) {
        const row = el("button", "", "sel-unit");
        const label = "City " + city.id + (this.world.supply && this.world.isPort(city.hex) ? " · Port" : "");
        const name = el("span", label, "unit-text");
        const occupied = this.occupiedCities.has(city.id);
        if (occupied && this.world.supply) name.append(el("small", OCCUPIED_CITY.label, "hungry"));
        const stock = this.world.supply ? city.bread.toLocaleString() + " bread" : this.cityUse(city)?.label || "Inspect";
        row.append(this.cityIcon(this.human), name, el("span", stock, occupied && !this.world.supply ? "hungry" : "muted"));
        row.onclick = () => this.inspect(city.hex, null);
        towns.append(row);
      }
      box.append(towns);
    }

    /** @param {number} owner */
    cityIcon(owner) {
      const icon = el("span", "⌂", "city-icon");
      icon.style.background = owner ? V.playerColor(owner) : "var(--neutral)";
      icon.setAttribute("aria-hidden", "true");
      return icon;
    }

    /** Show one subject in detail. Everything else on the hex remains selectable.
     * @param {HTMLElement} box @param {boolean} mine */
    fillSelection(box, mine) {
      const kit = this.kit;
      const view = kit.view;
      const world = this.world;
      const c = world.c;
      const hex = this.sel.hex;
      const city = view.cityAt(hex);
      const site = view.siteAt(hex);
      const unit = this.unit();
      const supply = world.supply;
      const seen = V.visibleTo(hex[0], hex[1], this.human);
      const terrain = world.terrain(hex);
      const here = view.unitsAt(hex);
      const place = city ? "City " + city.id : site ? "Site " + site.id : V.capitalize(terrain.name);
      const num = (/** @type {number} */ n) => n.toLocaleString();
      const coords = "(" + hex.join(", ") + ")";
      const part = (/** @type {string} */ cls) => {
        const sec = el("div", "", "sel-sec " + cls);
        box.append(sec);
        return sec;
      };
      /** @param {string} text @param {string} key @param {() => void} run @param {string} cls */
      const action = (text, key, run, cls) => {
        const b = el("button", text, cls);
        b.setAttribute("aria-keyshortcuts", key);
        b.append(el("kbd", key));
        b.onclick = run;
        return b;
      };

      if (!this.manifest?.sailing) {
        const title = el("div", "", "sel-title");
        const name = el("strong", unit ? this.unitName(unit.id) : place);
        if (unit) title.append(this.token(unit, 25));
        else if (city) title.append(this.cityIcon(city.owner));
        const back = el("button", "All units", "sel-link");
        back.onclick = () => this.showRoster();
        title.append(name, back);
        box.append(title);
      }
      if (unit) this.fillRoutes(box, [unit.id]);

      const metrics = el("div", "", "sel-metrics");
      /** @param {string | number} n @param {string} label @param {boolean} [warn] */
      const metric = (n, label, warn) => {
        const item = el("div", "");
        item.append(el("b", typeof n === "number" ? num(n) : n, warn ? "hungry" : ""), el("span", label));
        metrics.append(item);
      };
      const facts = [];
      const own = city?.owner === this.human;
      const occupied = own && this.occupiedCities.has(city.id);
      if (unit) {
        const type = kit.unitType(unit);
        metric(unit.hp, "HP");
        if (supply) metric(unit.rations, "Rations", this.hungry(unit));
        if (type.carry) {
          if (unit.bread && unit.wheat) metric(unit.bread + unit.wheat, "Cargo");
          else if (unit.bread) metric(unit.bread, "Bread");
          else metric(unit.wheat, "Wheat");
        } else if (type.transport) metric(view.passengers(unit).length + " / " + c.passengers_max, "Aboard");
        else metric(unit.mp, "Movement");
        if (!supply) metric(type.range_min === type.range_max ? type.range_max : type.range_min + "–" + type.range_max, "Range");
        if (type.transport || type.carry) facts.push(unit.mp + " MP");
        if (unit.fresh) facts.push("Built this turn");
        else if (unit.acted) facts.push("Action finished");
        else if (this.ready.includes(unit.id)) facts.push("Ready");
        else if (!unit.mp) facts.push("Movement finished");
        if (unit.fort) facts.push("Dug in " + unit.fort);
        if (unit.carrier) facts.push("Aboard " + this.unitName(unit.carrier));
        if (type.carry && unit.bread && unit.wheat) facts.push(cargoWords(unit));
      } else if (city) {
        if (supply && seen) metric(city.bread, "Bread");
        else if (!supply && own) metric(view.gold, "Gold");
        if (seen) metric(here.length, "Units");
        if (occupied) metric(OCCUPIED_CITY.label, "Status", true);
        else if (own && mine) metric(city.built ? 0 : 1, "Build left");
        if (seen && city.progress) facts.push("Capture " + city.progress + " / " + c.capture_points);
      } else if (site && seen) {
        metric(site.wheat, "Wheat");
        metric(site.cap, "Capacity");
        metric("+" + site.output, "Per round");
      }
      if (metrics.childElementCount) box.append(metrics);
      if (facts.length) box.append(el("div", facts.join(" · "), "sel-hint"));
      if (occupied) box.append(el("div", OCCUPIED_CITY.reason, "city-occupied"));

      // What the unit picked can do here besides moving and attacking, which are clicks on the map.
      if (unit && mine) {
        const [load, unload] = [kit.loadable(unit), kit.unloadable(unit)];
        if (kit.canCapture(unit) || load || unload) {
          const acts = part("sel-acts");
          const row = el("div", "", "sel-row");
          acts.append(row);
          if (kit.canCapture(unit)) {
            const prize = kit.prize(unit);
            const progress = (prize.capturer === this.human ? prize.progress : 0) + unit.hp;
            const what = progress >= c.capture_points ? "takes the city" : progress + " of " + c.capture_points;
            // Where the turn's end captures anyway (SPEC §3.5), the order is for capturing sooner.
            row.append(action((world.autoCapture ? "Capture now · " : "Capture · ") + what, "C", () => this.capture(), "primary"));
            if (world.autoCapture) acts.append(el("div", "Left here, it captures by itself as your turn ends.", "sel-hint"));
          }
          // A wagon's goods: wheat from a site, bread from a city, and both into a city.
          if (load) row.append(action("Load " + num(load) + (city ? " bread" : " wheat"), "L", () => this.carry("L", amountAsked()), "primary"));
          if (unload) row.append(action("Unload " + num(unload), "U", () => this.carry("U", amountAsked()), load ? "" : "primary"));
          if (load || unload) {
            const amount = /** @type {HTMLInputElement} */ (el("input", "", ""));
            amount.id = "carry-amount";
            amount.type = "number";
            amount.min = "1";
            amount.placeholder = "all";
            amount.title = "The most to load or unload. Empty moves all of it.";
            amount.value = carryAmount;
            amount.oninput = () => (carryAmount = amount.value);
            const most = el("label", "at most ", "sel-amount");
            most.append(amount);
            row.append(most);
            if (unit.mp > 0) acts.append(el("div", "Loading or unloading ends the wagon's move.", "sel-hint"));
          }
        }
      }

      if (unit) this.fillTask(box, unit);

      const context = part("sel-place");
      const line = el("div", "", "sel-title");
      if (unit && city) {
        const inspect = el("button", place, "sel-link");
        inspect.onclick = () => this.select({ hex, unit: null });
        line.append(inspect);
      } else if (unit) line.append(el("b", place));
      else if (city) line.append(el("b", here.length ? "Garrison" : "City"));
      else line.append(el("b", coords));
      const owner = city && (!city.owner ? "Neutral" : own ? "Your city" : this.botName);
      const info = [];
      if (city) {
        line.append(el("span", owner + (supply && world.isPort(hex) ? " · Port" : ""), "muted"));
        info.push(coords);
        if (unit && seen && supply) info.push(num(city.bread) + " bread");
        if (unit && own && mine && Object.values(world.unitTypes).some(t => !this.cantBuild(city, t))) info.push("Select city to build");
      } else if (site) {
        if (unit && seen) line.append(el("span", num(site.wheat) + " / " + num(site.cap) + " wheat", "muted"));
        if (unit) info.push(coords);
        if (unit || !seen) info.push("+" + site.output + " per round");
      } else {
        line.append(el("span", "Defense " + terrain.defense + "%", "muted"));
        if (unit) info.push(coords);
        if (terrain.move_cost > 0) info.push("Move " + terrain.move_cost);
        if (supply && terrain.naval_move_cost > 0) info.push("Naval move " + terrain.naval_move_cost);
        if (terrain.vision_bonus > 0) info.push("Vision +" + terrain.vision_bonus);
      }
      if (!seen) info.push("Out of sight");
      context.append(line);
      if (info.length) context.append(el("div", info.join(" · "), "sel-hint"));
      // Keep passengers grouped with their ship, including when the ship itself is selected.
      for (const u of here) {
        if (u.carrier || u === this.manifest?.ship || this.manifest?.ashore.includes(u)) continue;
        if (u !== unit) context.append(this.unitRow(u, true));
        if (kit.unitType(u).transport) for (const passenger of view.passengers(u)) {
          if (passenger !== unit) context.append(this.unitRow(passenger, true));
        }
      }
      if (!unit && own && mine && !occupied) this.fillBuild(part("sel-build"), city);
    }

    /** Put affordable builds first and keep the rest available with their reasons.
     * @param {HTMLElement} section @param {any} city */
    fillBuild(section, city) {
      const types = /** @type {any[]} */ (Object.values(this.world.unitTypes));
      const available = el("div", "", "sel-grid");
      const other = el("details", "");
      const summary = el("summary", "");
      other.append(summary);
      const currency = this.world.supply ? "bread" : "gold";
      const balance = this.world.supply ? city.bread : this.kit.view.gold;
      for (const type of types) {
        const why = this.cantBuild(city, type);
        const name = V.capitalize(type.name);
        const cost = type.cost + " " + currency;
        if (why) {
          const row = el("div", "", "blocked");
          row.append(el("b", name + " · " + cost), el("div", why));
          other.append(row);
          continue;
        }
        const button = el("button", "", "sel-tile");
        button.setAttribute("aria-keyshortcuts", type.code);
        const range = type.range_min === type.range_max ? type.range_max : type.range_min + "–" + type.range_max;
        const specs = "Move " + type.move + " · Vision " + type.vision + " · Range " + range;
        button.title = cost + " · " + (balance - type.cost) + " left\n" + specs + " · Key " + type.code;
        button.append(el("span", name), el("span", String(type.cost)), el("kbd", type.code));
        button.onclick = () => {
          const live = this.kit.view.cityAt(city.hex);
          if (live?.owner === this.human && !this.cityUse(live)) this.build(live, type.code);
        };
        available.append(button);
      }
      const title = el("div", "", "sel-title");
      title.append(el("b", "Build"), el("span", "Cost in " + currency, "muted"));
      section.append(title);
      if (available.childElementCount) section.append(available);
      const blocked = types.length - available.childElementCount;
      if (!blocked) return;
      const cheapest = types.reduce((a, b) => b.cost < a.cost ? b : a);
      summary.textContent = available.childElementCount ? blocked + " unavailable" : this.cantBuild(city, cheapest);
      section.append(other);
    }

    showRoster() {
      if (!this.piloting) this.plan = null;
      this.select(null);
    }

    /** The referee resolves captures in unit id order, then fortifies units
     * that stayed put. Track progress locally so a stack only takes a city once.
     * @param {any} u @param {Map<number, number>} progress */
    endEffect(u, progress) {
      const { kit, world } = this;
      if (world.autoCapture && kit.canCapture(u)) {
        const city = kit.prize(u);
        const before = progress.get(city.id) ?? (city.capturer === this.human ? city.progress : 0);
        const goal = world.c.capture_points;
        if (before < goal) {
          const after = before + u.hp;
          progress.set(city.id, after);
          return after >= goal ? "Takes City " + city.id + " automatically" :
            "Auto-capture City " + city.id + " · " + after + " / " + goal;
        }
      }
      if (kit.canAct(u) && !u.moved && !u.carrier && kit.unitType(u).fortify && u.fort < world.c.fortify_max) {
        return "Digs in to level " + (u.fort + 1);
      }
      return "";
    }

    /** Preview only the orders due this turn. Inspecting a row returns to the
     * board with that unit or city picked, without giving an order. */
    endSummary() {
      const box = el("div", "", "end-summary");
      const { view } = this.kit;
      const ready = new Set(this.ready);
      const due = new Set(this.dueTasks());
      const progress = new Map();
      const unmoved = [], moved = [], routes = [], tasks = [], automatic = [], builds = [];
      /** @param {any} subject @param {string} status @param {string} [detail] */
      const row = (subject, status, detail = "") => {
        const city = !subject.type;
        const button = el("button", "", "sel-unit");
        const text = el("span", "", "unit-text");
        text.append(el("span", city ? "City " + subject.id : this.unitName(subject.id)));
        if (detail) text.append(el("small", detail));
        button.append(city ? this.cityIcon(this.human) : this.token(subject), text, el("span", status, "muted"));
        button.onclick = () => {
          $("action-dialog").close();
          if (this.myTurn()) this.inspect(subject.hex, city ? null : subject.id);
        };
        return button;
      };
      const units = /** @type {any[]} */ (view.myUnits());
      for (const u of units.sort((a, b) => a.id - b.id)) {
        const route = this.routes.get(u.id);
        if (route && route.after < v.state.round) {
          const path = this.routePath(u.id);
          const destination = " (" + route.to.join(", ") + ")";
          if (!path) {
            routes.push(row(u, "Blocked" + destination, "If still blocked, the route is cancelled and your turn stays open."));
            continue;
          }
          const leg = path.legs[0];
          const moves = leg.turn === 0;
          const stop = moves ? { ...u, hex: leg.hexes.at(-1), moved: true, carrier: 0 } : u;
          const status = !moves ? "Waiting to reach" : path.turns === 1 ? "To" : "Toward";
          routes.push(row(u, status + destination, this.endEffect(stop, progress)));
        } else if (due.has(u.id)) {
          const job = this.tasks.assignments[u.id];
          tasks.push(row(u, Pilot.MANIFEST.tasks[job.task]?.label || job.task, this.taskRoute(u.id)));
        } else {
          const effect = this.endEffect(u, progress);
          if (ready.has(u.id)) {
            const actions = this.otherActions(u);
            const detail = [actions.length ? "Can " + actions.join(" or ") : "", effect].filter(Boolean).join(" · ");
            const status = (u.moved ? "Moved" : "Unmoved") + (u.mp ? " · " + u.mp + " MP" : "");
            (u.moved ? moved : unmoved).push(row(u, status, detail));
          } else if (effect) automatic.push(row(u, effect));
        }
      }
      const types = Object.values(this.world.unitTypes);
      for (const city of view.myCities()) {
        if (types.some(t => !this.cantBuild(city, t))) {
          builds.push(row(city, this.world.supply ? city.bread + " bread" : view.gold + " gold"));
        }
      }
      /** @param {string} title @param {HTMLElement[]} rows */
      const section = (title, rows) => {
        if (!rows.length) return;
        const group = el("section", "");
        group.append(el("h3", title), ...rows);
        box.append(group);
      };
      if (this.plan) box.append(el("div", "Unaccepted suggestions won’t run.", "muted"));
      section(ready.size + (ready.size === 1 ? " unit can still act" : " units can still act"), unmoved.concat(moved));
      section("Queued moves at turn end", routes);
      section("Autopilot tasks at turn end", tasks);
      section("Automatic actions", automatic);
      section("Optional builds", builds);
      return box;
    }

    /** @param {string} title @param {string | HTMLElement} message
     * @param {string} label @param {() => void} run @param {boolean} [endTurn] */
    confirmAction(title, message, label, run, endTurn = false) {
      if (!this.myTurn()) return;
      const dialog = $("action-dialog");
      $("action-title").textContent = title;
      const info = $("action-info");
      info.replaceChildren(typeof message === "string" ? el("div", message) : message);
      info.scrollTop = 0;
      const button = $("action-confirm");
      button.textContent = label;
      button.ariaKeyShortcuts = endTurn ? "E" : null;
      if (endTurn) {
        const hint = el("kbd", "E");
        hint.setAttribute("aria-hidden", "true");
        button.append(" ", hint);
      }
      button.onclick = () => {
        dialog.close();
        if (this.myTurn()) run();
      };
      dialog.onkeydown = endTurn ? (/** @type {KeyboardEvent} */ e) => {
        if (e.key.toUpperCase() !== "E" || e.repeat || e.ctrlKey || e.altKey || e.metaKey || e.isComposing) return;
        e.preventDefault();
        // Closing the dialog would otherwise let the same E reach the board.
        e.stopPropagation();
        button.click();
      } : null;
      $("action-cancel").onclick = () => dialog.close();
      dialog.showModal();
    }

    requestEnd() {
      if (!this.ready.length) return this.finishTurn();
      this.confirmAction("End turn?", this.endSummary(), "End turn", () => this.finishTurn(), true);
    }
  }

  // The tokens in the side panel follow the style picked in the settings.
  BitbathPieces.onChange(() => current && current.render());

  /** What is typed in the wagon's amount field, kept while the side panel is redrawn. */
  let carryAmount = "";

  /** Takes the turn banner down: see Game.announce(). @type {any} */
  let bannerTimer = 0;

  /** The most a wagon should load or unload, as typed, or undefined for all of it. */
  function amountAsked() {
    const n = Math.floor(Number(carryAmount));
    return n > 0 ? n : undefined;
  }

  // The phone tray keeps the full inspector and its real controls in one
  // place. In its resting position it shows a row of shortcuts instead.
  const tray = $("game");
  function setTray(panel) {
    tray.dataset.panel = panel;
    for (const name of ["units", "pilot", "history"])
      $("tray-" + name).setAttribute("aria-expanded", String(name === panel));
    $("tray-toggle").setAttribute("aria-expanded", String(!!panel));
    $("tray-toggle").setAttribute("aria-label", panel ? "Collapse panel" : "Expand unit details");
  }
  for (const panel of ["units", "pilot", "history"]) {
    $("tray-" + panel).onclick = () => {
      if (panel === "units" && v.play.sel && !v.play.picking && !v.play.marking) {
        v.play.showRoster();
        return;
      }
      setTray(tray.dataset.panel === panel ? "" : panel);
    };
  }
  $("tray-toggle").onclick = () => setTray(tray.dataset.panel ? "" : "units");
  let swipeY = null;
  const tools = $("tray-tools");
  tools.addEventListener("pointerdown", e => { swipeY = e.clientY; });
  tools.addEventListener("pointercancel", () => { swipeY = null; });
  tools.addEventListener("pointerup", e => {
    if (swipeY != null && Math.abs(e.clientY - swipeY) > 24) {
      setTray(e.clientY > swipeY ? "" : "units");
      // Don't activate the button the swipe started on.
      const stop = event => event.stopPropagation();
      tools.addEventListener("click", stop, { capture: true, once: true });
      setTimeout(() => tools.removeEventListener("click", stop, true), 350);
    }
    swipeY = null;
  });
  let trayGame = null;
  function quickOrders(game) {
    if (!game.kit || game.over) return;
    const quick = $("quick-orders"), view = game.kit.view;
    if (trayGame !== game) {
      trayGame = game;
      setTray("");
    }
    if (game.picking || game.marking || game.marching) setTray("");
    if (game.auto || game.plan?.length) setTray("pilot");
    $("ready-count").textContent = game.ready.length;
    $("tray-history").classList.toggle("unread", !!game.recap.events.length);
    quick.replaceChildren();
    const unit = game.unit();
    if (!unit || !game.myTurn()) game.touchMove = false;
    if (!game.sel) {
      const shortcut = (icon, label, hex, id, ready) => {
        const b = el("button", "", "shortcut");
        b.classList.toggle("available", ready);
        b.append(icon, el("span", label));
        b.onclick = () => game.inspect(hex, id);
        quick.append(b);
      };
      for (const city of view.myCities()) {
        const label = "City " + city.id + (game.occupiedCities.has(city.id) ? " · " + OCCUPIED_CITY.label : "");
        shortcut(game.cityIcon(game.human), label, city.hex, null, !game.cityUse(city));
      }
      for (const u of view.myUnits())
        shortcut(game.token(u, 30), game.unitName(u.id), u.hex, u.id, game.ready.includes(u.id));
      return;
    }
    const { hex, group } = game.sel, city = view.cityAt(hex), site = view.siteAt(hex);
    const title = group ? group.length + " units" : unit ? game.unitName(unit.id) : city ? "City " + city.id :
      site ? "Site " + site.id : V.capitalize(game.world.terrain(hex).name);
    const detail = el("button", "", "quick-detail");
    if (unit) detail.append(game.token(unit, 34));
    else if (city) detail.append(game.cityIcon(city.owner));
    const text = el("span", "");
    const cityStatus = city?.owner === game.human && (game.occupiedCities.has(city.id) ? OCCUPIED_CITY.label : "Your city");
    const facts = group ? group.filter(id => game.ready.includes(id)).length + " ready" :
      unit ? unit.hp + " HP · " + unit.mp + " MP" + (game.world.supply ? " · " + unit.rations + " rations" : "") :
      "Hex " + hex.join(", ") + (cityStatus ? " · " + cityStatus : "");
    text.append(el("strong", title), el("small", game.touchMove ? "Tap a destination or friendly ship" : facts));
    detail.append(text);
    detail.onclick = () => setTray("units");
    quick.append(detail);
    if (unit && game.myTurn()) {
      const move = el("button", game.touchMove ? "Cancel" : "Move", "quick-move");
      move.setAttribute("aria-pressed", String(!!game.touchMove));
      move.onclick = () => { game.touchMove = !game.touchMove; quickOrders(game); };
      quick.append(move);
    }
    const clear = el("button", "×", "quick-clear");
    clear.setAttribute("aria-label", "Deselect");
    clear.onclick = () => game.showRoster();
    quick.append(clear);
  }
  V.compact.addEventListener("change", () => {
    setTray("");
    if (v.play && !v.play.over) {
      v.play.touchMove = false;
      v.play.render();
    }
  });
  // The menu for picking one of several targets on a hex.
  /** Whether the menu was open when pressed, so that click only closes it. */
  let menuWasOpen = false;

  function closeMenu() {
    $("menu").hidden = true;
  }

  /** @param {number} x @param {number} y @param {{label: string, run: () => void}[]} items */
  function openMenu(x, y, items) {
    const menu = $("menu");
    menu.replaceChildren();
    for (const item of items) {
      const b = el("button", item.label);
      b.onclick = () => {
        closeMenu();
        item.run();
      };
      menu.append(b);
    }
    menu.hidden = false;
    const board = $("board").getBoundingClientRect();
    menu.style.left = Math.max(4, Math.min(board.width - menu.offsetWidth - 4, x + 8)) + "px";
    menu.style.top = Math.max(4, Math.min(board.height - menu.offsetHeight - 4, y + 8)) + "px";
  }

  document.addEventListener(
    "pointerdown",
    (e) => {
      menuWasOpen = !$("menu").hidden;
      if (menuWasOpen && !$("menu").contains(/** @type {Node} */ (e.target))) closeMenu();
    },
    true,
  );

  // Starting a game.

  // The API remains the referee for its games. Apply only the steps the server
  // accepted, so a browser and an API client can alternate on the same board.
  class ServerGame extends Game {
    async rewind(count) {
      return !!await this.submit([], false, "undo", count);
    }
    async submit(orders, endTurn, action = "turns", count) {
      // The autopilot's orders come this way too, while it gives them.
      if (this.busy || this.over || this.closed) return;
      this.busy = true;
      this.update();
      if (endTurn) V.draw();
      try {
        const response = await fetch("/api/games/" + this.recording.id + "/" + action, {
          method: "POST", headers: { Authorization: "Bearer " + PlayerAccount.session.token, "Content-Type": "application/json" },
          body: JSON.stringify({ revision: this.revision, orders, endTurn, count, manual: !!this.pendingUndo }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error);
        if (this.closed) return;
        if (action === "undo") V.undoOrders(count);
        else for (const r of data.replies) this.trackReply(r.reply);
        for (const {seq, turn} of data.turns) {
          if (seq === v.replay.turns.length + 1) V.append("T " + turn.player, { ...turn, orders: [] });
          const local = v.replay.turns[seq - 1];
          for (const order of turn.orders.slice(local.orders.length)) V.append("O " + order);
          Object.assign(local, turn);
        }
        this.revision = data.game.revision;
        this.turn = v.replay.turns.at(-1);
        this.problem = data.replies.map(r => r.reply.at(-1)).filter(r => /^ERR|^PART/.test(r)).join(" ");
        if (data.game.result) {
          v.engine.end();
          V.finishLive(data.game.result);
          endShow(this.human, data.game.result.winner, data.game.result.reason, this, true);
          const change = data.game.ratingChange;
          if (change) $("rating-result").textContent = data.game.map + " Elo " + change.before + " → " + change.after;
        } else {
          this.busy = false;
          if (endTurn) this.readLocalReport();
          V.setPos(v.steps);
          // The reply to the end of a turn brings the opponent's turn with it.
          if (endTurn) this.freshTurn();
        }
        return data.replies;
      } catch (error) {
        if (this.closed) return;
        this.problem = (error.message || "Could not confirm the move.") + " Reload to continue from the saved board.";
        this.update();
      }
    }
    async playOrder(line) {
      const replies = await this.submit([line], false);
      const last = replies?.[0]?.reply.at(-1);
      if (last && !this.closed && !this.over) BitbathSounds.play(this.soundOf(line, last.split(/\s+/)));
      return replies;
    }
    endTurn() {
      if (!this.myTurn()) return;
      BitbathSounds.prepare();
      this.plan = null;
      this.clearUndo();
      return this.submit([], true);
    }
    async give(line) {
      const replies = await this.submit([line], false);
      return replies?.[0]?.reply || null;
    }
    async advance(unit, plan) {
      const dirs = this.reach.get(this.world.index(plan.from));
      if (dirs === undefined) return;
      const replies = await this.order("M " + unit.id + " " + dirs);
      const last = replies?.[0]?.reply.at(-1)?.split(/\s+/);
      if (last?.[0] === "OK" && +last[1] === plan.from[0] && +last[2] === plan.from[1])
        return this.order("A " + unit.id + " " + plan.t.id);
    }
  }

  // Turn notifications, in a match against another person: a browser
  // notification when the turn comes back while the page is out of sight.
  // The choice is kept in this browser, and a match polls for its turns in
  // the background while it is on.
  const NOTIFY_KEY = "bitbath.notifyTurns";
  const canNotify = () => "Notification" in window && window.isSecureContext;
  /** Whether a turn coming back gets a notification. */
  const notifying = () => canNotify() && Notification.permission === "granted" && /** @type {HTMLInputElement} */ ($("notify-turns")).checked;

  /** Shows the checkbox for a match, ticked if it was ticked last time and still may be. */
  function showNotifyChoice() {
    const box = /** @type {HTMLInputElement} */ ($("notify-turns"));
    $("notify-turns-label").hidden = false;
    if (!canNotify()) {
      box.checked = false;
      box.disabled = true;
      $("notify-note").textContent = "(this browser can't show them)";
      return;
    }
    let kept = null;
    try { kept = localStorage.getItem(NOTIFY_KEY); } catch (e) { /* a browser that keeps nothing */ }
    box.checked = kept === "1" && Notification.permission === "granted";
    $("notify-note").textContent = Notification.permission === "denied" ? "(blocked in this browser's settings for the site)" : "";
  }

  $("notify-turns").addEventListener("change", async () => {
    const box = /** @type {HTMLInputElement} */ ($("notify-turns"));
    $("notify-note").textContent = "";
    if (box.checked) {
      if (Notification.permission !== "granted") await Notification.requestPermission();
      if (Notification.permission !== "granted") {
        box.checked = false;
        $("notify-note").textContent = Notification.permission === "denied" ? "(blocked in this browser's settings for the site)" : "";
      } else {
        // One now, so it's plain that they show up, and how.
        try {
          new Notification("Bitbath", { body: "You'll get a notification like this when it's your turn.", icon: "mark.svg" });
        } catch (e) {
          // Some browsers, as on Android, show them only from an installed app.
          box.checked = false;
          $("notify-note").textContent = "(this browser can't show them)";
        }
      }
    }
    try { localStorage.setItem(NOTIFY_KEY, box.checked ? "1" : "0"); } catch (e) { /* it lasts as long as the page */ }
  });

  // A human match receives only this seat's visible position. Its full replay
  // becomes available when the game ends.
  class HumanGame extends ServerGame {
    setClock(game) {
      if (!game.clock) return;
      this.agentClock = game.clock;
      this.agentDeadline = game.yourTurn ? null : performance.now() + game.clock.leftMs;
      const c = game.clock;
      $("agent-clock").title = this.botName + " gets " + (c.turnMs - c.bankMs) / 1000 +
        " seconds each turn and banks " + c.keepPct + "% of unused time. You have no time limit.";
      $("agent-clock").hidden = false;
      this.tick();
    }
    tick() {
      const c = this.agentClock;
      const idle = this.agentDeadline === null;
      const left = idle ? c.turnMs : Math.max(0, this.agentDeadline - performance.now());
      const bank = Math.min(left, c.bankMs);
      const format = ms => {
        const seconds = Math.ceil(ms / 1000);
        return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
      };
      $("agent-time").textContent = this.botName + (idle ? " next " : " ") + format(left);
      $("agent-bank").textContent = "Bank " + format(bank) + " / " + format(c.capMs);
      $("bank-fill").style.width = (c.capMs ? 100 * bank / c.capMs : 0) + "%";
    }
    async request(suffix, body) {
      const response = await fetch("/api/matches/" + this.recording.id + suffix, {
        method:body === undefined ? "GET" : "POST", cache:"no-store",
        headers:{Authorization:"Bearer "+this.session.token,"Content-Type":"application/json"}, body:JSON.stringify(body),
      });
      if (response.status === 204) return null;
      const data = await response.json();
      if (response.status === 401) PlayerAccount.invalidate(this.session.token);
      if (!response.ok) throw new Error(data.error || "Could not load the match.");
      return data;
    }
    apply(data) {
      if (this.closed || PlayerAccount.session?.token !== this.session.token || data.game.revision < this.revision) return;
      if (data.game.result) {
        this.close();
        // The replay plays this seat's end-of-game show: see `ended` below.
        location.replace(matchReplay(data.game) + "&ended=" + this.human);
        return;
      }
      // The turn has come back to this seat.
      const back = data.game.yourTurn && (this.position?.player !== this.human || this.position.round !== data.board.round);
      this.revision = data.game.revision;
      this.drawOffer = data.game.drawOffer;
      this.position = data.board;
      this.busy = !data.game.yourTurn;
      this.setClock(data.game);
      if (back) this.recap.set(data.report);
      this.problem = (data.replies || []).map(r=>r.reply.at(-1)).filter(s=>/^ERR|^PART/.test(s)).join(" ");
      V.setPos(0);
      if (back) {
        this.freshTurn();
        this.notifyTurn();
      }
    }
    /** A notification that the turn has come back, when they're on, the page is out of sight, and the autopilot isn't playing the turn itself. */
    notifyTurn() {
      if (!notifying() || this.auto === "run" || (!document.hidden && document.hasFocus())) return;
      try {
        const note = new Notification("Your turn in Bitbath", {
          body: "Round " + this.position.round + " against " + this.botName + ".",
          tag: "bitbath-turn-" + this.recording.id,
          icon: "mark.svg",
        });
        note.onclick = () => { window.focus(); note.close(); };
      } catch (e) {
        // A browser that shows them only from an installed app shows none here.
      }
    }
    // The autopilot plans from what this seat sees, which is all the board holds.
    board() { return this.position; }
    async refresh() {
      // Out of sight, it polls only while a notification would tell of the turn coming back.
      if (this.closed || this.sending || this.polling || (document.hidden && !notifying())) return;
      this.polling = true;
      try {
        const data = await this.request("?since="+this.revision);
        if (!this.closed && !this.sending && data) {
          if (data.game.revision > this.revision) this.clearUndo();
          this.apply(data);
        }
        if (!this.closed && !this.sending && !data && this.recovering) {
          this.busy = this.position.player !== this.human; this.problem = ""; this.update();
        }
        this.recovering = false;
      } catch (e) {
        if (!this.closed) { this.problem=e.message+" Reconnecting…"; this.recovering=true; this.update(); }
      } finally { this.polling=false; }
    }
    async submit(orders, endTurn, action="turns", value) {
      // The autopilot's orders come this way too, while it gives them.
      if (this.closed || this.sending || (action === "turns" && (this.busy || this.over))) return;
      this.sending = this.busy = true;
      this.update();
      if (endTurn) V.draw();
      try {
        const body = action === "undo" ? {revision:this.revision,count:value} :
          {revision:this.revision,orders,endTurn,decision:value,manual:!!this.pendingUndo};
        const data = await this.request("/"+action,body);
        if (action === "turns") for (const r of data.replies || []) this.trackReply(r.reply);
        this.apply(data);
        if (endTurn && !this.closed && !data.game.yourTurn) BitbathSounds.play("end");
        return data.replies;
      } catch(e) {
        if (!this.closed) { this.problem=e.message; this.recovering=true; this.update(); }
      } finally {
        this.sending=false;
        if (!this.closed) this.update();
        if (this.recovering) this.refresh();
      }
    }
    render() {
      super.render();
      // A hosted bot can't offer or take a draw.
      $("draw-match").hidden = !!this.hosted || !!this.agentClock;
      $("decline-draw").hidden = !this.drawOffer || this.drawOffer === this.human;
      $("draw-alert").hidden = $("decline-draw").hidden;
      $("draw-match").textContent = !this.drawOffer ? "Offer draw" : this.drawOffer === this.human ? "Withdraw draw offer" : "Accept draw";
      $("draw-match").disabled = $("decline-draw").disabled = $("resign-match").disabled = !!this.sending;
      if (this.agentClock && this.busy) $("resign-match").disabled = true;
      if (!this.myTurn() && !this.piloting && !this.marching) $("play-status").textContent = this.sending ? "Saving…"
        : this.hosted && this.hostOnline === false ? this.botName + " is offline. The game will resume when it returns."
        : this.hosted && this.minuteHost ? "Waiting for " + this.botName + " · up to 60 seconds of thinking time"
        : "Waiting for " + this.botName;
    }
    close() {
      clearInterval(this.timer);
      clearInterval(this.hostTimer);
      clearInterval(this.clockTimer);
      if (this.agentClock) $("agent-clock").hidden = true;
      window.removeEventListener("focus",this.onFocus);
      document.removeEventListener("visibilitychange",this.onFocus);
      $("draw-alert").hidden = $("draw-match").hidden = $("decline-draw").hidden = $("resign-match").hidden = $("notify-turns-label").hidden = true;
      super.close();
    }
  }

  function matchReplay(game) {
    return "play.html?" + new URLSearchParams({ map: game.map?.toLowerCase() || "islets", league: game.league || "fast",
      position: "latest", replay: game.replayUrl });
  }

  function restoreLeague(map, league) {
    if (map === "Islets" || map === "Micro") pickMap(map.toLowerCase());
    $("league-choice").value = league === "minute" ? "minute" : "fast";
    offerOpponents();
  }

  async function openMatch(id) {
    const session = await PlayerAccount.requireUser();
    if (session.local && !/^[a-f0-9]{24}$/.test(id)) throw new Error("Open the game link from the local agent runner.");
    const game = new HumanGame(1, {}, "");
    game.session = session;
    game.recording = {id,owner:session.user.id};
    const data = await game.request("");
    if (PlayerAccount.session?.token !== session.token) throw new Error("Your account has changed.");
    if (data.game.result) {
      location.replace(matchReplay(data.game));
      return;
    }
    restoreLeague(data.game.map, data.game.league);
    game.world = new Kit.World(data.header.setup);
    game.human = data.game.seat; game.botName = data.game.opponent;
    // Each league's host can come and go independently.
    game.hosted = data.game.source === "hosted";
    game.minuteHost = game.hosted && data.game.league === "minute";
    game.position = data.board; game.revision=data.game.revision; game.busy=!data.game.yourTurn;
    game.drawOffer=data.game.drawOffer;
    game.setClock(data.game);
    game.recap.set(data.report);
    if (!await V.openLive(data.header,game)) throw new Error($("error").textContent);
    current=game;
    game.onFocus=()=>game.refresh();
    game.timer=setInterval(game.onFocus,game.agentClock ? 1000 : game.hosted ? 2000 : 4000);
    if (game.agentClock) game.clockTimer=setInterval(()=>{ if (game.agentDeadline !== null) game.tick(); },250);
    if (game.hosted) {
      const check=()=>fetch("/api/hosted?league="+(data.game.league || "fast"),{cache:"no-store"}).then(r=>r.ok ? r.json() : null).then(d=>{
        if (d && !game.closed) { game.hostOnline=d.online && d.bots.some(b=>b.id===data.game.bot); game.update(); }
      }).catch(()=>{});
      check();
      game.hostTimer=setInterval(check,30000);
    }
    window.addEventListener("focus",game.onFocus);
    document.addEventListener("visibilitychange",game.onFocus);
    $("resign-match").hidden=false;
    showNotifyChoice();
    $("resign-match").onclick=()=>{
      if (confirm("Resign this game against "+game.botName+"?"+(data.game.rated?" This counts as a rated loss.":"")))
        game.submit([],false,"resign");
    };
    $("draw-match").onclick=()=>game.submit([],false,"draw",!game.drawOffer ? "offer" : game.drawOffer === game.human ? "withdraw" : "accept");
    $("decline-draw").onclick=()=>game.submit([],false,"draw","decline");
  }

  async function resume(id) {
    await PlayerAccount.ready;
    const session = await PlayerAccount.requireUser();
    if (session.local) {
      // A page that plays without an account saves no games, so there is none to take up again.
      try {
        const url = new URL(location.href);
        url.searchParams.delete("resume");
        history.replaceState(null, "", url);
      } catch (e) {
        // A page opened as a file may not change its address.
      }
      return openNewGame();
    }
    await GameRecording.drain(id);
    const response = await fetch("/api/games/" + encodeURIComponent(id) + "/resume", {
      method: "POST", headers: { Authorization: "Bearer " + session.token },
    });
    const saved = await response.json();
    if (!response.ok) {
      if (saved.match) {
        location.replace("play.html?match=" + encodeURIComponent(saved.match));
        return;
      }
      if (saved.finished) {
        location.replace(matchReplay({ ...saved, replayUrl: "/api/games/" + id + "/replay" }));
        return;
      }
      throw new Error(saved.error || "Could not resume this game.");
    }
    const {header, seat, turns} = saved;
    restoreLeague(saved.map, header.league);
    const server = saved.revision != null;
    const opponent = opponents.find(b => b.name === saved.opponent);
    if (!server && !opponent) throw new Error("The opponent for this game is unavailable.");
    const lastBot = turns.findLast(t => t.player !== seat && t.botMemory != null);
    const seed = opponent?.id === "random" ? lastBot?.botMemory ?? header.seed : header.seed;
    const bot = server ? {} : await opponent.create(seed);
    const game = server ? new ServerGame(seat, bot, saved.opponent) : new Game(seat, bot, saved.opponent);
    try {
      if (PlayerAccount.session?.token !== session.token) throw new Error("Your account has changed.");
      game.world = new Kit.World(header.setup);
      game.recording = server ? { id, owner: session.user.id, map: saved.map } : await GameRecording.start(saved, session, saved);
      if (!await V.openLive(header, game, turns)) throw new Error($("error").textContent);
      current = game;
      game.turnNumber = saved.lastSeq;
      game.turn = v.replay.turns.at(-1);
      const last = game.turn;
      if (last?.player === seat && !last.ended) game.readLocalReport();
      game.turnStart = performance.now() - (last?.used_ms || 0);
      if (server) {
        game.revision = saved.revision;
        game.busy = false;
        game.update();
        return;
      }
      if (bot.initMs) bot.initMs = game.world.c.init_ms || bot.initMs;
      await bot.init(v.engine.initMessage(3 - seat), header.setup);
      if (game.closed) return;
      if (bot.restore) {
        await bot.restore(turns, seat, round => { $("recording-status").textContent = "Restoring opponent · round " + round; });
        if (game.closed) return;
      }
      if (opponent.id === "greedy") {
        bot.builds = lastBot ? lastBot.botMemory : v.replay.script.filter((line, i) =>
          line.startsWith("O B ") && turns[v.replay.stepTurn[i]].player !== seat && v.info.results[i]?.startsWith("OK")).length;
      } else if (opponent.id === "random" && !lastBot && turns.some(t => t.player !== seat)) {
        // Old recordings predate stored PRNG state. Replay completed bot turns
        // on a separate referee to advance the generator without touching play.
        const mirror = await BitbathEngine.create();
        mirror.load(header.setup.join("\n"), "");
        for (const [i, t] of turns.entries()) {
          mirror.push("T " + t.player);
          if (t.player === seat) { for (const order of t.orders) mirror.push("O " + order); continue; }
          if (i === turns.length - 1 && !t.orders.length && !t.ended && !t.used_ms) break;
          const proposed = [];
          bot.turn(mirror.turnMessage(t.time_ms, t.bank_ms), line => {
            proposed.push(line);
            return mirror.push("O " + line);
          });
          if (proposed.length !== t.orders.length || proposed.some((o, i) => o !== t.orders[i]))
            mirror.load(header.setup.join("\n"), v.replay.script.slice(0, v.replay.turnStart[i + 1] ?? v.steps).join("\n"), true);
        }
      }
      for (const [i, t] of turns.entries()) {
        const stats = game.stats[t.player - 1];
        stats.orders += t.orders.length;
        stats.invalid += t.rejected || 0;
        if (i + 1 < turns.length || t.ended || t.used_ms > 0) {
          stats.turns++;
          stats.think_ms += t.used_ms || 0;
          stats.max_think_ms = Math.max(stats.max_think_ms, t.used_ms || 0);
        }
      }
      if (!last) return seat === 1 ? game.humanTurn() : game.botTurn();
      if (v.state.outcome) return game.finish();
      const ended = last.ended || last.used_ms > 0 || (last.player !== seat && last.orders.length > 0);
      if (ended) {
        if (v.engine.end()) return game.finish();
        return last.player === seat ? game.botTurn() : game.humanTurn();
      }
      if (last.player !== seat) return game.botTurn(true);
      game.busy = false;
      game.update();
    } catch (error) {
      game.close();
      throw error;
    }
  }

  /**
   * Starts a game against a bot: one built into the page, or one on disk.
   * @param {{bot: string, map: string, human: number, seed: number, rated?: boolean, league?: string}} options
   */
  async function start(options) {
    const session = await PlayerAccount.requireUser();
    const requested = opponents.find((b) => b.id === options.bot);
    if (options.league) $("league-choice").value = options.league;
    const map = initialMap(options.map, requested);
    const kind = requested || defaultOpponent(map);
    const league = chosenLeague(map);
    if (kind.offline || (!requested && options.bot?.startsWith("hosted:")))
      throw new Error("This opponent is offline. Choose another opponent or try again later.");
    if (options.league && options.league !== league) throw new Error("Choose an available league for this map.");
    if (!canPlayMap(kind, map)) throw new Error(kind.name + " is unavailable for this map and league.");
    if (kind.hosted) return startHosted(kind, { ...options, league }, session);
    const official = Object.hasOwn(RankedMaps.names, map.id);
    // A page that plays without an account has no ratings, and records nothing.
    const rated = !session.local && (options.rated ?? official);
    if (rated && !official) throw new Error("Only Islets and Micro support rated games.");
    const human = options.human === 2 ? 2 : 1;
    const engine = await V.engine();
    const setup = engine.setup(map.config + "\nseed = " + options.seed);
    const name = session.user.name;
    const names = human === 1 ? [name, kind.name] : [kind.name, name];
    const header = Object.assign({ type: "header" }, engine.versions(), {
      map: "seed:" + options.seed,
      seed: options.seed,
      rated,
      ...(map.id === "islets" ? { league } : {}),
      players: names.map((name, index) => ({ name, command: index + 1 === human ? "a person in the browser" : kind.command })),
      setup,
    });
    if (session.local) delete (/** @type {any} */ (header)).rated;
    // A bot on disk that can't start stops the game before it opens.
    const bot = await kind.create(options.seed);
    const game = new Game(human, bot, kind.name);
    game.world = new Kit.World(setup);
    try {
      if (!session.local) game.recording = await GameRecording.start({ opponent: kind.name, map: map.name, league, seat: human, rated, header }, session);
    } catch (error) {
      if (bot.stop) bot.stop();
      throw error;
    }
    if (!(await V.openLive(header, game))) {
      if (bot.stop) bot.stop();
      throw new Error($("error").textContent);
    }
    current = game;
    // The address may still name the replay that was open. A refresh must
    // not bring that back in place of this game.
    try {
      const url = new URL(location.href);
      url.searchParams.set("league", league);
      url.searchParams.delete("replay");
      url.searchParams.delete("match");
      url.searchParams.delete("position");
      if (game.recording) url.searchParams.set("resume", game.recording.id);
      else url.searchParams.delete("resume");
      history.replaceState(null, "", url);
    } catch (e) {
      // A page opened as a file may not change its address.
    }
    try {
      if (bot.initMs) bot.initMs = game.world.c.init_ms || bot.initMs;
      await bot.init(engine.initMessage(3 - human), setup);
    } catch (e) {
      if (!game.closed) game.finish(e instanceof BotFailure ? e : new BotFailure("crash", String(e)));
      return game;
    }
    if (game.closed) return game;
    if (human === 1) game.humanTurn();
    else game.botTurn();
    return game;
  }

  /**
   * Starts a game against a bot the arena's PC hosts. The site keeps it and
   * referees it, and the page opens it as a match.
   * @param {any} kind @param {{map: string, human: number, seed: number, rated?: boolean, league: string}} options @param {any} session
   */
  async function startHosted(kind, options, session) {
    if (session.local) throw new Error("Hosted bots play on the hosted site.");
    if (options.map !== "islets") throw new Error(kind.name + " plays only Islets.");
    const response = await fetch("/api/hosted/games", {
      method: "POST", headers: { Authorization: "Bearer " + session.token, "Content-Type": "application/json" },
      body: JSON.stringify({ bot: kind.hostedId, league: options.league, seat: options.human === 2 ? 2 : 1,
        seed: options.seed, rated: !!options.rated && kind.elo != null }),
    });
    const data = await response.json();
    if (response.status === 401) PlayerAccount.invalidate(session.token);
    if (!response.ok) throw new Error(data.error || "Could not start the game.");
    location.assign("play.html?" + new URLSearchParams({ match: data.id, map: "islets", league: options.league }));
    // The page opens the match in its place.
    await new Promise(() => {});
  }

  // New game: a page in the board's place, for picking a map, an opponent and a side.

  /**
   * The bots to play against: the ones built into the page, then the ones
   * `bitbath serve` offers, if that is what serves the page. A bot's
   * `rules` are the rule sets it knows, and its `maps` the maps it's made
   * for, both from the bot index (bots/index.json). A bot on disk that the
   * index doesn't know may play any. `rated` is a bot's id among the
   * ratings (bots/ratings.json), if it has one. `guest` is a bot on disk's
   * guest rating on Islets: see guestFor().
   * @type {{id: string, name: string, label?: string, about: string, rules: string[] | "any", maps: string[] | "any", rated: string | null, guest?: any, command: string, create: (seed: number) => any}[]}
   */
  const opponents = Bots.list.map((/** @type {any} */ b) => Object.assign({ command: "built-in " + b.id + " bot", rated: b.id }, b));
  const fastEvalRatings = new Map();

  /**
   * The mark in the opponent list on a bot that knows the rules with ships
   * and food: an anchor, asked for as text so it is drawn in the text's own
   * color and not as a picture.
   */
  const NAVAL = "⚓︎";

  /** Whether a bot is known to know the rules with ships and food. One on disk that the index doesn't know isn't. @param {any} bot */
  const knowsNaval = (bot) => Array.isArray(bot.rules) && bot.rules.includes("strategic");

  /** The languages bots are written in, as the bot index spells them, in words. @type {Record<string, string>} */
  const LANGUAGES = { python: "Python", "c++": "C++", rust: "Rust", javascript: "JavaScript", typescript: "TypeScript", go: "Go", java: "Java", c: "C" };

  /** The player type shared with the league tables. @param {any} kind */
  function botSort(kind) {
    return kind.guest || kind.hostKind === "guest" ? "code" : BitbathLeagues.botType(kind.kind);
  }

  /** The language a bot is written in, if it's known. @param {any} kind */
  function botLanguage(kind) {
    return kind.language ? LANGUAGES[kind.language] || V.capitalize(kind.language) : "";
  }

  /** Language and where the opponent runs. @param {any} kind */
  function botDetails(kind) {
    const sort = botSort(kind);
    const disk = kind.id.startsWith("disk:") ? (sort ? "on disk" : "On disk") : "";
    const hosted = kind.hosted ? (sort ? "on the arena's PC" : "On the arena's PC") : "";
    return [botLanguage(kind), disk, hosted].filter(Boolean).join(" · ");
  }

  /**
   * A row of the opponents' table: a radio button, hidden, with the bot's
   * name, what sort of bot it is, its language, and its rating on the map
   * picked, which offerOpponents() fills in. Where it runs is the heading of
   * its group.
   * @param {any} kind
   */
  function opponentRow(kind) {
    const input = /** @type {HTMLInputElement} */ (document.createElement("input"));
    input.type = "radio";
    input.name = "opponent";
    input.value = kind.id;
    const row = el("div", "", "opp-row");
    row.dataset.id = kind.id;
    const name = el("label", kind.name, "opp-name");
    name.prepend(input);
    if (kind.offline) {
      row.classList.add("offline");
      name.append(el("span", "Offline", "opp-offline"));
    }
    if (knowsNaval(kind)) {
      const anchor = el("span", " " + NAVAL, "opp-naval");
      anchor.title = "Knows the rules with ships and food";
      name.append(anchor);
    }
    const type = botSort(kind);
    const field = el("span", "", "opp-type");
    if (type) field.append(TypeTips.button(type));
    name.title = kind.offline ? kind.name + " is offline. Its host must connect before you can play." : botDetails(kind);
    input.setAttribute("aria-description", [type && BitbathLeagues.types[type][0], name.title].filter(Boolean).join(" · "));
    const rating = el("label", "", "opp-rating");
    rating.htmlFor = input.id = "opp-" + kind.id;
    row.append(name, field, el("span", botLanguage(kind), "opp-lang"), rating);
    $("opponent").append(row);
  }
  for (const kind of opponents) opponentRow(kind);

  /** The id of the opponent picked on New game, or "" if none is. */
  function pickedOpponent() {
    const input = /** @type {HTMLInputElement | null} */ ($("opponent").querySelector("input:checked"));
    return input ? input.value : "";
  }

  /** @param {string} id */
  function pickOpponent(id) {
    for (const input of /** @type {NodeListOf<HTMLInputElement>} */ ($("opponent").querySelectorAll("input"))) input.checked = input.value === id;
  }

  /** Scrolls the opponent list, and only it, to show the one picked. */
  /** On a phone, where the maps are in a row that scrolls, brings the one picked into view. */
  function showPickedMap() {
    const list = $("map-size");
    const card = /** @type {HTMLElement | null} */ (list.querySelector(".map-card:has(input:checked)"));
    if (!card || list.scrollWidth <= list.clientWidth) return;
    const [inner, outer] = [card.getBoundingClientRect(), list.getBoundingClientRect()];
    if (inner.left < outer.left || inner.right > outer.right) list.scrollLeft += inner.left - outer.left - (outer.width - inner.width) / 2;
  }

  function showPickedOpponent() {
    const list = $("opponent");
    const row = /** @type {HTMLElement | null} */ (list.querySelector(".opp-row:has(input:checked)"));
    if (!row || !list.clientHeight) return;
    // Out of view, it goes to the middle, clear of the list's heading and in sight on a phone.
    const top = row.offsetTop - list.offsetTop;
    if (top < list.scrollTop || top + row.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = top - (list.clientHeight - row.offsetHeight) / 2;
  }

  /** A map's size in hexes, from its config: the default game's 40 × 30 unless it says otherwise. @param {any} map */
  function mapSize(map) {
    /** @param {string} key @param {number} otherwise */
    const get = (key, otherwise) => {
      const found = new RegExp("^" + key + " = (\\d+)$", "m").exec(map.config);
      return found ? Number(found[1]) : otherwise;
    };
    return [get("map_width", 40), get("map_height", 30)];
  }

  // The maps, each as a card with a picture of it: see drawPreviews().
  for (const map of MAPS) {
    const [w, h] = mapSize(map);
    const input = /** @type {HTMLInputElement} */ (document.createElement("input"));
    input.type = "radio";
    input.name = "map";
    input.value = map.id;
    const preview = /** @type {HTMLCanvasElement} */ (document.createElement("canvas"));
    preview.className = "map-preview";
    preview.width = 300;
    preview.height = 200;
    preview.setAttribute("aria-hidden", "true");
    const card = el("label", "", "map-card");
    card.append(input, preview, el("span", map.name, "map-name"), el("span", w + " × " + h + (map.rules === "strategic" ? " · ships and food" : ""), "map-dims"));
    if (Object.hasOwn(RankedMaps.names, map.id)) card.append(el("span", "Ranked", "map-ranked"));
    $("map-size").append(card);
  }

  /** The map picked on New game. */
  function pickedMap() {
    const input = /** @type {HTMLInputElement | null} */ ($("map-size").querySelector("input:checked"));
    return MAPS.find((m) => input && m.id === input.value) || MAPS[0];
  }

  /** @param {string} id */
  function pickMap(id) {
    for (const input of $("map-size").querySelectorAll("input")) input.checked = input.value === id;
  }

  /**
   * A show over the board for the end of a game played here (end-effects.js):
   * one of the win's or the loss's, picked at random. A draw has none. It
   * starts once the last move has been drawn, and runs from the hex where
   * the game was decided: the last city taken, if the last turn took one.
   * @param {number} human the seat that played here @param {number} winner 0 for a draw @param {string} reason
   * @param {any} [game] the game, if it is being played: closing it first calls the show off
   * @param {boolean} [sound] whether to play the end's sound too
   */
  function endShow(human, winner, reason, game, sound) {
    const kind = winner === human ? "win" : "lose";
    if (sound) BitbathSounds.play(winner ? kind : "draw", 0.25);
    if (!winner) return;
    setTimeout(() => {
      if (game && (game.closed || current !== game)) return;
      const st = v.engine.seek(v.steps);
      const orders = v.replay.turns.at(-1)?.orders || [];
      let focus;
      for (let i = orders.length - 1; i >= 0 && !focus; i--) {
        const m = /^C (\d+)/.exec(orders[i]);
        const u = m && st.units.find((/** @type {any[]} */ u) => u[0] === Number(m[1]));
        if (u) focus = [u[3], u[4]];
      }
      const styles = Object.keys(BitbathEndFx.names[kind]);
      const style = styles[Math.floor(Math.random() * styles.length)];
      BitbathEndFx.play(kind, style, { you: human, focus, sub: "By " + reason + " · round " + st.round, hold: 8 });
    }, 450);
  }

  const query = new URLSearchParams(location.search);
  $("league-choice").value = BitbathLeagues.pageLeague(query);
  function chosenLeague(map) {
    return map.id === "islets" && $("league-choice").value === "minute" ? "minute" : "fast";
  }
  // A match that ended while it was open here: once its replay has loaded,
  // the seat that played it sees its end-of-game show. Reloading doesn't
  // show it again.
  const endedSeat = Number(query.get("ended"));
  if (endedSeat === 1 || endedSeat === 2) {
    const url = new URL(location.href);
    url.searchParams.delete("ended");
    try {
      history.replaceState(history.state, "", url);
    } catch (e) {
      // A page opened as a file may not change its address.
    }
    let tries = 0;
    const loaded = () => {
      const result = v.replay?.result;
      if (result && v.geo && v.steps) endShow(endedSeat, result.winner, result.reason, null, true);
      else if (++tries < 150) setTimeout(loaded, 100);
    };
    loaded();
  }
  const requestedBot = opponents.find((b) => b.id === query.get("bot"));
  const initial = initialMap(query.get("map"), requestedBot);
  pickMap(initial.id);
  pickOpponent((requestedBot && canPlayMap(requestedBot, initial) ? requestedBot : defaultOpponent(initial)).id);

  /** A bot-only link opens the first compatible map. @param {string | null} id @param {any} bot */
  function initialMap(id, bot) {
    return MAPS.find((m) => m.id === id) || (!id && bot && MAPS.find((m) => canPlayMap(bot, m))) || MAPS[0];
  }

  /** @param {any} map */
  function defaultOpponent(map) {
    const preferred = map.id === "islets" ? "trident" : "greedy";
    return opponents.find((b) => b.id === preferred && canPlayMap(b, map)) || opponents.find((b) => canPlayMap(b, map)) || opponents[0];
  }

  /** Whether a bot is made for a map, and knows its rules. @param {any} bot @param {any} map */
  function canPlayMap(bot, map, league = chosenLeague(map)) {
    if (bot.hosted) return map.id === "islets" && bot.hostLeague === league;
    if (league === "minute" && !RankedMaps.board("islets", league).rows.some(r => r.bot === bot.id)) return false;
    const has = (/** @type {string[] | "any"} */ list, /** @type {string} */ name) => list === "any" || list.includes(name);
    return has(bot.maps, map.id) && has(bot.rules, map.rules || "classic");
  }

  /**
   * The ladder of ratings (bots/ratings.json) that New game shows for a
   * map, with the map it was played on: the map's own, or else the one of
   * the same rules whose map is nearest its size.
   * @param {any} map @returns {{ladder: any, map: any} | null}
   */
  function ladderFor(map) {
    const area = (/** @type {any} */ m) => mapSize(m)[0] * mapSize(m)[1];
    let found = null;
    let gap = Infinity;
    for (const ladder of Object.values(Bots.ladders)) {
      const home = MAPS.find((m) => m.id === ladder.map);
      if (!home || ladder.rules !== (map.rules || "classic")) continue;
      const d = home === map ? -1 : Math.abs(area(home) - area(map));
      if (d < gap) [found, gap] = [{ ladder, map: home }, d];
    }
    return found;
  }

  /**
   * A bot's rating for a map: the number for the opponent list, and a
   * sentence on where it comes from, each empty if there's nothing to say.
   * @param {any} kind @param {any} map @returns {[string, string]}
   */
  function rating(kind, map) {
    if (kind.hostLeague === "minute" && kind.elo != null) {
      return [String(kind.elo), "Its 1 Minute rating is " + kind.elo.toLocaleString() + " Elo."];
    }
    if (map.id === "islets" && kind.guest) {
      const g = kind.guest;
      const elo = String(Math.round(g.rating));
      const range = g.interval ? " (" + g.interval.map(Math.round).join("–") + ")" : "";
      const source = g.source ? " (" + g.source + ")" : "";
      const others = g.others.length ? " Other versions: " + g.others.map((/** @type {any} */ o) => o.version + " " + Math.round(o.rating)).join(", ") + "." : "";
      return [elo, "Guest rating in the Islets arena: " + elo + range + ", for version " + g.version + source + ", from " + g.games + " games against " + ISLETS_STANDINGS.season + "'s bots and the other guests. " +
        "Guests are rated in a table of their own, apart from the season's, so the two scales differ a little." + others];
    }
    if (map.id === "islets") {
      const league = chosenLeague(map);
      const row = RankedMaps.board(map.id, league).rows.find((/** @type {any} */ r) => r.bot === kind.rated);
      if (!row) return ["", "Unrated in the Islets arena."];
      const updated = league === "fast" ? fastEvalRatings.get(kind.rated) : null;
      const elo = String(updated ?? Math.round(row.rating));
      return [elo, "Islets arena rating: " + elo + "."];
    }
    const found = ladderFor(map);
    if (!found) return ["", ""];
    const r = kind.rated ? found.ladder.ratings[kind.rated] : null;
    const elsewhere = found.map === map ? "" : " " + map.name + " has no ratings of its own.";
    if (!r) return ["", "Not rated on " + found.map.name + "." + elsewhere];
    let text = "Rated " + r.rating + " on " + found.map.name;
    if (found.ladder.anchor === kind.rated) text += " (the scale's anchor)";
    else if (r.interval) text += " (" + r.interval[0] + "–" + r.interval[1] + ")";
    if (r.stale) text += ", before its latest changes";
    return [String(r.rating), text + "." + elsewhere];
  }

  // Practice links from Getting Started open an unrated game setup.
  let preferRated = query.get("rated") !== "0";
  function describeRating() {
    const map = pickedMap();
    // A page that plays without an account has no ratings: the choice goes, and the maps' Ranked marks with it.
    const local = PlayerAccount.local;
    $("rating-label").hidden = $("rating-hint").hidden = /** @type {HTMLElement} */ ($("rated-match").closest(".rating-choice")).hidden = local;
    $("new-game").classList.toggle("local", local);
    const official = !local && Object.hasOwn(RankedMaps.names, map.id);
    // A hosted bot with no rating yet plays only unrated games.
    const kind = opponents.find((b) => b.id === pickedOpponent());
    const unrated = !!kind?.hosted && kind.elo == null;
    const rated = $("rated-match");
    rated.disabled = !official || unrated;
    rated.checked = official && !unrated && preferRated;
    $("unrated-match").checked = !rated.checked;
    const minute = chosenLeague(map) === "minute";
    const ladder = map.id === "islets" ? (minute ? "1 Minute" : "Fast") : map.name;
    const summary = [map.name, map.id === "islets" ? ladder : "", local ? "" : rated.checked ? "Rated" : "Unrated"];
    if (kind) $("start-summary").replaceChildren(el("b", "vs " + kind.name), el("span", summary.filter(Boolean).join(" · ")));
    const mine = PlayerAccount.session?.ratings?.[minute ? "minute" : map.id];
    const hint = $("rating-hint");
    const personal = mine?.games ? "Your " + ladder + " Elo is " + mine.elo.toLocaleString() +
      (mine.provisional ? " (provisional)" : "") + "." : "";
    hint.textContent = !official ? "Unrated map. Rated play is available on Islets and Micro."
      : unrated ? kind.name + " has no rating yet, so games against it are unrated."
      : !rated.checked ? "This game won't change your rating."
      : personal || "The result counts toward your " + ladder + " rating.";
    if (!rated.checked || !mine) return;
    // Suggest a close match, but keep the player's selection until they opt in.
    let closest, gap = Infinity;
    for (const bot of opponents) {
      if (bot.offline || !canPlayMap(bot, map) || (bot.hosted && bot.elo == null)) continue;
      const [number] = rating(bot, map);
      if (!number) continue;
      const distance = Math.abs(Number(number) - mine.elo);
      if (distance < gap) { closest = bot; gap = distance; }
    }
    if (!closest) return;
    const suggestion = closest;
    const label = suggestion.name + " (" + rating(suggestion, map)[0] + ")";
    if (suggestion === kind) return hint.append(" " + label + " is the closest match.");
    const pick = document.createElement("button");
    pick.type = "button";
    pick.textContent = label;
    pick.onclick = () => { pickOpponent(suggestion.id); $("opponent").dispatchEvent(new Event("change")); showPickedOpponent(); };
    hint.append(" Try ", pick, " for the closest match.");
  }
  for (const id of ["unrated-match", "rated-match"]) $(id).addEventListener("change", () => {
    preferRated = $("rated-match").checked;
    describeRating();
  });
  /** Describe the selected map, match type and opponent. */
  function describe() {
    const map = pickedMap();
    const kind = opponents.find((b) => b.id === pickedOpponent()) || opponents[0];
    $("map-about").textContent = map.about;
    describeRating();
    const naval = knowsNaval(kind) ? NAVAL + " Knows the rules with ships and food." : "";
    const [number, said] = rating(kind, map);
    $("picked-name").replaceChildren(el("span", kind.name), el("span", number, "picked-rating"));
    const type = botSort(kind), details = botDetails(kind);
    $("picked-type").replaceChildren(...(type ? [TypeTips.button(type)] : []), (type && details ? " · " : "") + details);
    $("opponent-about").textContent = [kind.about, naval, said].filter(Boolean).join(" ");
  }

  /** The headings of the opponents' groups, by where they run. */
  const GROUPS = [
    ["In this page", "They play in your browser."],
    ["On disk", "bitbath serve runs them."],
    ["On the arena's PC", "Available while the host is online."],
  ];

  /**
   * Lists the opponents that can play the map picked, each with its rating
   * there, and picks one of them if the one picked can't. The bots built in
   * come first, then the ones on disk, then the ones the arena's PC hosts,
   * each weakest first, and the ones without a rating after those, in the
   * index's order.
   */
  function offerOpponents() {
    const map = pickedMap();
    const params = new URLSearchParams({ map: map.id === "micro" ? "micro" : "islets", league: chosenLeague(map) });
    for (const a of document.querySelectorAll("a[data-challenges]")) a.href = "challenges.html?" + params;
    document.querySelector("a.home-link.brand").href = "index.html?" + params;
    for (const id of ["league-choice", "league-label", "league-hint"]) $(id).hidden = map.id !== "islets";
    $("league-hint").textContent = chosenLeague(map) === "minute"
      ? "The bot gets 60 fresh seconds each turn. You’re untimed." : "The bot can bank time. You’re untimed.";
    const list = $("opponent");
    const previous = pickedOpponent();
    const fits = (/** @type {string} */ id) => {
      const kind = opponents.find((b) => b.id === id);
      return !!kind && canPlayMap(kind, map);
    };
    /** @type {[HTMLElement, number, number, number][]} */
    const order = [];
    for (const row of /** @type {HTMLElement[]} */ (Array.from(list.querySelectorAll(".opp-row")))) {
      const kind = opponents.find((b) => b.id === row.dataset.id);
      if (!kind) continue;
      const [number] = rating(kind, map);
      const shown = /** @type {HTMLElement} */ (row.querySelector(".opp-rating"));
      shown.textContent = number;
      const guest = !!kind.guest && map.id === "islets" && !!number;
      shown.classList.toggle("guest", guest);
      shown.title = guest ? "Guest rating, from the guests' own table" : "";
      const input = /** @type {HTMLInputElement} */ (row.querySelector("input"));
      row.hidden = !fits(kind.id);
      input.disabled = row.hidden || !!kind.offline;
      order.push([row, kind.hosted ? 2 : kind.id.startsWith("disk:") ? 1 : 0, number ? Number(number) : Infinity, opponents.indexOf(kind)]);
    }
    // Two without a rating compare as NaN, which falls through to their places in the list.
    order.sort((a, b) => a[1] - b[1] || a[2] - b[2] || a[3] - b[3]);
    for (const [row] of order) list.append(row);
    // Where they run, as a heading over each group, when there's more than one.
    for (const heading of Array.from(list.querySelectorAll(".opp-group"))) heading.remove();
    const shown = order.filter(([row]) => !row.hidden);
    const groups = new Set(shown.map((o) => o[1]));
    if (groups.size > 1) {
      for (const group of groups) {
        const [title, note] = GROUPS[group];
        const heading = el("div", title, "opp-group");
        heading.setAttribute("role", "presentation");
        if (note) heading.append(" ", el("small", note));
        /** @type {HTMLElement} */ (shown.find((o) => o[1] === group)?.[0]).before(heading);
      }
    }
    // On a map with ships and food, every bot listed knows them: the anchors go.
    list.classList.toggle("strategic", map.rules === "strategic");
    pickOpponent(fits(previous) ? previous : defaultOpponent(map).id);
    describe();
    showPickedOpponent();
  }
  $("map-size").addEventListener("change", offerOpponents);
  $("league-choice").addEventListener("change", offerOpponents);
  $("opponent").addEventListener("change", describe);
  offerOpponents();

  // The bots on disk. A page opened as a file, or served by anything but
  // `bitbath serve`, has none.
  if (location.protocol.startsWith("http")) {
    Promise.all([fetch("/api/bots").then((res) => (res.ok ? res.json() : { bots: [] })), isletsGuests()])
      .then((/** @type {[{bots: {name: string, command: string, index: any}[], redo?: boolean}, any[]]} */ [data, guests]) => {
        // A server that can play a replay's match again gets the Redo button: see redo().
        v.canRedo = data.redo === true;
        V.syncMode();
        for (const b of data.bots || []) {
          // The server sends the bot's record in the bot index, if it has one.
          const known = b.index;
          const name = known ? known.name : b.name;
          const item = {
            id: "disk:" + b.name,
            name,
            label: name + " (on disk)",
            about: (known ? known.about + " " : "") + "Runs on this machine: " + b.command + ".",
            rules: known ? known.rules : "any",
            maps: known ? known.maps : "any",
            rated: known ? b.name : null,
            // Its guest rating on Islets, if the bot index doesn't know it and it is a guest.
            guest: known ? null : guestFor(b.name, guests),
            command: b.command,
            create: async () => {
              const bot = new RemoteBot(b.name, b.command);
              await bot.connect();
              remotes.add(bot);
              return bot;
            },
          };
          // What sort of bot it is, if the bot index knows it.
          if (known) Object.assign(item, { kind: known.kind, language: known.language });
          opponents.push(item);
          opponentRow(item);
        }
        // Labels them with their ratings, and hides the ones that can't play the map picked.
        offerOpponents();
      })
      .catch(() => {});
    offerHosted();
  }

  /** Keep the 1 Minute Code bots visible while their host is offline. */
  function offerHosted() {
    const islets = MAPS.find((m) => m.id === "islets");
    if (!islets) return;
    // Don't silently start a rated game against the default opponent while
    // a profile link is resolving, or if the selected host goes offline.
    const linked = query.get("bot");
    let waiting = linked?.startsWith("hosted:") ? linked : "";
    const ready = () => {
      if (!waiting) return;
      waiting = "";
      $("start").disabled = false;
      $("new-game-error").textContent = "";
      updateStart();
    };
    if (waiting) {
      $("start").disabled = true;
      $("start").textContent = "Checking availability…";
    }
    for (const id of ["opponent", "map-size", "league-choice"]) $(id).addEventListener("change", ready);
    // Clicking the already selected fallback won't dispatch a change.
    $("opponent").addEventListener("click", event => { if (event.target instanceof HTMLInputElement) ready(); });
    BitbathLeagues.watchHosted(null, choosing, (/** @type {any} */ data) => {
      const requested = waiting || pickedOpponent();
      if (data) {
        const focused = document.activeElement?.id;
        const scroll = $("opponent").scrollTop;
        for (const [id, elo] of Object.entries(data.fastEvalRatings ?? {})) fastEvalRatings.set(id, elo);
        for (let i = opponents.length - 1; i >= 0; i--) {
          if (!opponents[i].hosted) continue;
          $("opp-" + opponents[i].id).closest(".opp-row")?.remove();
          opponents.splice(i, 1);
        }
        for (const b of [...data.bots, ...(data.offlineBots ?? [])]) {
          const league = b.league ?? "fast";
          if (opponents.some((o) => o.id === b.id && canPlayMap(o, islets, league))) continue;
          const season = league === "fast" && ISLETS_STANDINGS.rows.some((/** @type {any} */ r) => r.bot === b.id);
          const item = {
            id: "hosted:" + b.id,
            hosted: true,
            offline: !!data.offlineBots?.includes(b),
            hostedId: b.id,
            hostLeague: league,
            hostKind: b.kind,
            kind: b.kind,
            language: b.language || undefined,
            name: b.label,
            about: league === "minute" ? "You’ll face the same build that earned its league rating. You can leave and resume the match from Your games."
              : [b.about, "It plays on the arena's PC while that PC is online."].filter(Boolean).join(" "),
            rules: ["strategic"],
            maps: ["islets"],
            // The season's bots have their ratings in the standings, and a guest has the one from the guests' table.
            rated: season ? b.id : null,
            guest: league !== "fast" || season || b.elo == null ? null : { rating: b.elo, interval: b.interval, version: b.id, games: b.games ?? 0, others: [] },
            elo: b.elo,
            command: "hosted on the arena's PC",
            create: null,
          };
          opponents.push(item);
          opponentRow(item);
        }
        pickOpponent(requested);
        offerOpponents();
        if (focused?.startsWith("opp-")) document.getElementById(focused)?.focus({ preventScroll: true });
        if (!waiting) $("opponent").scrollTop = scroll;
      }
      if (!requested.startsWith("hosted:")) return;
      const asked = opponents.find(b => b.id === requested && canPlayMap(b, pickedMap()));
      if (asked && !asked.offline) return ready();
      waiting = requested;
      $("new-game-error").textContent = (asked ? asked.name + " is offline." : "This opponent is unavailable.") +
        " Choose another opponent or try again later.";
      $("start").disabled = true;
      $("start").textContent = "Choose an opponent";
    });
  }

  /**
   * The guests of the Islets season the standings are from, with their
   * ratings: bots that played the season's field apart from the season,
   * whose games and table are under arena/<season>/guests/ (see the
   * README's Guests section). `bitbath serve` serves those files from the
   * repository. Anywhere else, or with no guests, there are none.
   * @returns {Promise<{version: string, source: string, rating: number, interval: number[] | null, games: number}[]>}
   */
  async function isletsGuests() {
    try {
      const base = "/arena/" + encodeURIComponent(ISLETS_STANDINGS.season) + "/guests/";
      const [list, table] = await Promise.all(["guests.json", "ratings.json"].map((f) => fetch(base + f).then((res) => (res.ok ? res.json() : null))));
      if (!list || !table) return [];
      const out = [];
      for (const [version, record] of Object.entries(list.bots || {})) {
        const row = (table.ratings || []).find((/** @type {any} */ r) => r.bot === version);
        if (row) out.push({ version, source: record.source || "", rating: row.rating, interval: row.interval || null, games: row.games });
      }
      return out;
    } catch {
      return [];
    }
  }

  /**
   * A bot on disk's guest rating, if it is a guest: the versions named as
   * it is, or as it is with a "-" and more after it. The one with its own
   * name exactly is the one rated, or failing that the version added last,
   * and the rest are the others.
   * @param {string} name @param {any[]} guests
   */
  function guestFor(name, guests) {
    const versions = guests.filter((g) => g.version === name || g.version.startsWith(name + "-"));
    if (!versions.length) return null;
    const rated = versions.find((g) => g.version === name) || versions[versions.length - 1];
    return Object.assign({}, rated, { others: versions.filter((g) => g !== rated) });
  }

  /**
   * Redo: has `bitbath serve` play the match of the replay shown again from
   * scratch, with the same bots on the same map under the same rules, and
   * opens the new replay when the game ends. The button counts the rounds
   * meanwhile. The server runs only the bots it offers: it refuses a match
   * with any other, and the reason shows beside the button.
   */
  async function redo() {
    const button = /** @type {HTMLButtonElement} */ ($("redo-button"));
    const shown = v.replay;
    if (button.disabled || !shown) return;
    const h = shown.header;
    button.disabled = true;
    $("redo-status").textContent = "";
    try {
      const asked = await fetch("/api/redo", { method: "POST", body: JSON.stringify({ setup: h.setup, players: h.players, map: h.map, seed: h.seed }) });
      const job = await asked.json();
      if (!asked.ok) throw new Error(job.error || "HTTP " + asked.status);
      button.textContent = "Starting…";
      for (;;) {
        await sleep(400);
        const told = await fetch("/api/redo?job=" + job.job);
        const status = await told.json();
        if (status.error) throw new Error(status.error);
        if (status.done) break;
        button.textContent = "Round " + status.round + " of " + status.rounds;
      }
      // The new game takes the place of the one it was asked for, unless something else has been opened since.
      if (v.replay !== shown) return;
      const got = await fetch(job.replay);
      if (!got.ok) throw new Error(job.replay + ": HTTP " + got.status);
      await V.open(await got.text());
      const url = new URL(location.href);
      url.searchParams.set("replay", job.replay);
      url.searchParams.delete("position");
      history.replaceState(null, "", url);
    } catch (e) {
      $("redo-status").textContent = "Redo failed. " + String(e instanceof Error ? e.message : e);
    } finally {
      button.disabled = false;
      button.textContent = "Redo";
    }
  }
  $("redo-button").addEventListener("click", redo);

  // Starting a game drops the one being played, so New game says so.
  const abandonNote = el("div", "You can resume this game later from Your games.");
  abandonNote.id = "new-game-abandon";
  abandonNote.setAttribute("role", "status");
  $("start").before(abandonNote);

  /**
   * The seed of a new game's map when none is typed. New game picks it as
   * it opens, so that the maps it draws are the ones the game is played on.
   */
  let pickedSeed = 0;

  /** The seed the game will use: the one typed, or else the one picked. */
  function seedChosen() {
    const typed = $("seed").value.trim();
    return /^\d{1,15}$/.test(typed) ? Number(typed) : pickedSeed;
  }

  /** Counts the drawings of the map cards' pictures, so that a newer one stops an older one. */
  let drawing = 0;

  /** Draws each map card's picture, for the seed the game will use. */
  async function drawPreviews() {
    const turn = ++drawing;
    let engine;
    try {
      engine = await V.engine();
    } catch (e) {
      return; // With no engine there's no map to draw, and Start says why.
    }
    const seed = seedChosen();
    for (const card of Array.from($("map-size").children)) {
      if (turn !== drawing) return;
      const map = MAPS.find((m) => m.id === card.querySelector("input").value);
      const canvas = card.querySelector("canvas");
      try {
        V.drawPreview(canvas, engine.setup(map.config + "\nseed = " + seed));
        card.title = "";
      } catch (e) {
        V.drawPreview(canvas, []);
        card.title = String(e instanceof Error ? e.message : e);
      }
      // A pause after each map keeps typing a seed responsive.
      await new Promise((resolve) => setTimeout(resolve));
    }
  }

  /** @type {number | undefined} */
  let typing;
  $("seed").addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(drawPreviews, 200);
  });

  /** The page's title while New game is closed, for when it closes again. */
  let titleBefore = document.title;

  /** Whether New game is open. */
  function choosing() {
    return !$("new-game").hidden;
  }

  /** Opens New game, in place of the board. */
  function openNewGame() {
    // The end-of-game show gives way: its Escape mustn't take New game's.
    BitbathEndFx.stop(true);
    updateStart();
    describeRating();
    if (PlayerAccount.session) PlayerAccount.refresh().then(describeRating).catch(() => {});
    $("new-game-error").textContent = "";
    // A new game gets a new map, unless a seed is typed again. It's picked
    // now, so that New game can draw it.
    $("seed").value = "";
    pickedSeed = Math.floor(Math.random() * 1e6);
    $("seed").placeholder = String(pickedSeed);
    abandonNote.textContent = current?.agentClock ? "You can return to this game with its local link while the runner is open."
      : PlayerAccount.local ? "Starting a new game ends the one you are playing. It can't be resumed." : "You can resume this game later from Your games.";
    abandonNote.hidden = !(current && !current.over && !current.closed);
    if (!choosing()) titleBefore = document.title;
    $("new-game").hidden = false;
    $("arena").classList.add("choosing");
    V.syncGameMenu();
    document.title = "New game | Bitbath";
    $("new-game").scrollTop = 0;
    $("new-game-title").focus({ preventScroll: true });
    drawPreviews();
    showPickedMap();
    showPickedOpponent();
  }

  /** Closes New game, and shows the board again. */
  function closeNewGame() {
    if (!choosing()) return;
    $("new-game").hidden = true;
    $("arena").classList.remove("choosing");
    V.syncGameMenu();
    if (document.title === "New game | Bitbath") document.title = titleBefore;
    $("arena").focus({ preventScroll: true });
  }

  $("new-game-button").onclick = $("play-button").onclick = $("play-again").onclick = openNewGame;
  $("new-game-close").onclick = closeNewGame;
  // A replay opened from the header takes the board, so it's shown.
  $("file").addEventListener("change", closeNewGame);
  $("new-game").addEventListener("keydown", (/** @type {KeyboardEvent} */ e) => {
    // Esc closes it, unless a menu is open to close first.
    if (e.key === "Escape" && !e.defaultPrevented && !(/** @type {HTMLElement} */ (e.target)).matches("select")) closeNewGame();
  });
  function updateStart() {
    if (!$("start").disabled) $("start").textContent = PlayerAccount.session ? "Start" : "Log in to play";
  }
  window.addEventListener("bitbath-account", () => {
    if (current?.recording && current.recording.owner !== PlayerAccount.session?.user.id) {
      current.close();
      location.reload();
    }
    updateStart();
    describeRating();
    if (PlayerAccount.session && !PlayerAccount.session.ratings) PlayerAccount.refresh().then(describeRating).catch(() => {});
  });
  window.addEventListener("bitbath-rating-saved", event => {
    const { id, before, after } = /** @type {CustomEvent} */ (event).detail;
    if (current?.recording?.id === id) {
      const label = v.replay.header.league === "minute" ? "1 Minute" : current.recording.map === "Islets" ? "Fast" : current.recording.map;
      $("rating-result").textContent = label + " Elo " + before + " → " + after;
    }
    if (choosing()) PlayerAccount.refresh().then(describeRating).catch(() => {});
  });
  window.addEventListener("bitbath-game-superseded", event => {
    const record = event.detail;
    if (current?.recording?.id === record.id && current.recording.writer === record.writer) {
      const previous = current;
      previous.close();
      previous.problem = "This game was resumed in another tab. Reload to play here.";
      previous.update();
      $("recording-status").textContent = previous.problem;
    }
  });
  // Lessons run a local Game on this same board. Only load their maps
  // and guidance when requested, without opening New game or a recording.
  async function openTutorial() {
    $("arena").classList.add("tutorial");
    await Promise.all(["tutorial.css", "lessons.js", "tutorial.js"].map(file => new Promise((resolve, reject) => {
      const asset = file.endsWith(".css") ? document.createElement("link") : document.createElement("script");
      if (asset instanceof HTMLLinkElement) {
        asset.rel = "stylesheet";
        asset.href = file;
      } else asset.src = file;
      asset.onload = resolve;
      asset.onerror = () => reject(new Error("Could not load " + file));
      document.head.append(asset);
    })));
    await /** @type {any} */ (window).openTutorial({ Game, quickOrders, setTray,
      activate(/** @type {Game} */ game) { current = game; } });
  }
  if (query.has("lesson") && !query.has("replay") && !query.has("match") && !query.has("resume")) {
    openTutorial().catch(error => { $("error").textContent = "Could not start tutorial. " + error.message; });
  } else if (query.get("watch") === "autoplay" && location.hostname === "127.0.0.1" && !query.has("replay")) {
    const script = document.createElement("script");
    script.src = "watch.js";
    document.body.append(script);
  } else if (query.has("match") && !query.has("replay")) {
    $("new-game-button").disabled = $("play-button").disabled = true;
    openMatch(query.get("match")).catch(e=>{ $("error").textContent=e.message; }).finally(()=>{
      $("new-game-button").disabled = $("play-button").disabled = false;
    });
  } else if (query.has("resume") && !query.has("replay")) {
    $("new-game-button").disabled = $("play-button").disabled = true;
    $("recording-status").textContent = "Restoring game…";
    resume(query.get("resume")).then(() => { $("recording-status").textContent = ""; }).catch(error => {
      $("recording-status").textContent = error.message || "Could not resume the game.";
      $("error").textContent = $("recording-status").textContent;
    }).finally(() => { $("new-game-button").disabled = $("play-button").disabled = false; });
  } else if (!query.has("replay")) openNewGame();
  $("start").onclick = async () => {
    $("start").disabled = true;
    $("start").textContent = "Starting…";
    $("new-game-error").textContent = "";
    const seed = seedChosen();
    try {
      await start({ bot: pickedOpponent(), map: pickedMap().id, human: Number($("side-choice").value), seed, rated: $("rated-match").checked });
      closeNewGame();
      $("arena").scrollIntoView({ block: "start" });
      $("arena").focus({ preventScroll: true });
    } catch (e) {
      $("new-game-error").textContent = String(e instanceof Error ? e.message : e);
    } finally {
      $("start").disabled = false;
      updateStart();
    }
  };
  $("end-turn").onclick = () => current?.requestEnd();
  $("undo").onclick = () => current?.undo();
  $("next-unit").onclick = () => current && current.nextUnit();
  $("pilot-suggest").onclick = () => current && current.suggest();
  $("pilot-accept").onclick = () => current && current.accept();
  $("pilot-turn").onclick = () => current?.confirmAction("Play turn?", "Autopilot will give the remaining orders and end your turn.", "Play turn", () => current?.playTurn());
  $("pilot-run").onclick = $("pilot-pause").onclick = () => current && current.toggleAuto();
  $("pilot-dismiss").onclick = () => current && current.plan && current.dismiss();
  // An order of the autopilot's list stops being shown alone once the pointer leaves the card.
  $("selection").addEventListener("mouseleave", () => {
    if (!current || !current.planHover) return;
    current.planHover = null;
    V.draw();
  });
  /** Marks the speed chosen in the section's switch. @param {string} name */
  const pickPilotSpeed = (name) => {
    pilotSpeedName = name;
    $("pilot-speed-name").textContent = V.capitalize(name);
    for (const b of $("pilot-speed").querySelectorAll("button")) b.setAttribute("aria-checked", String(b.dataset.speed === name));
  };
  for (const b of $("pilot-speed").querySelectorAll("button")) {
    b.onclick = () => {
      pickPilotSpeed(b.dataset.speed);
      keepPilot("bitbath.autopilot", pilotSpeedName);
    };
  }
  try {
    const speed = localStorage.getItem("bitbath.autopilot");
    if (speed && PILOT_SPEEDS[speed]) pickPilotSpeed(speed);
  } catch (e) {
    // Without local storage the speed starts at normal.
  }
  // The section's tasks: when units with tasks act, and a button for each kind of marker.
  $("task-timing").onchange = () => {
    taskTiming = /** @type {HTMLSelectElement} */ ($("task-timing")).value === "end" ? "end" : "start";
    keepPilot("bitbath.tasks.timing", taskTiming);
    if (current) current.render();
  };
  for (const [kind, marker] of Object.entries(Pilot.MANIFEST.markers)) {
    const b = /** @type {HTMLButtonElement} */ (el("button", marker.label));
    b.type = "button";
    b.dataset.marker = kind;
    b.title = marker.about + " Click hexes to put them on the map, or one to take it off. Esc stops.";
    b.setAttribute("aria-pressed", "false");
    b.onclick = () => {
      $("pilot-dialog").close();
      if (current && !current.over) current.startMarking(kind);
    };
    $("marker-tools").append(b);
  }
  $("save-replay").onclick = () => {
    if (!current) return;
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([current.replayText()], { type: "application/x-ndjson" }));
    a.download = "bitbath-seed-" + v.replay.header.seed + ".bbr";
    a.click();
    URL.revokeObjectURL(a.href);
  };

  // For tests and embedding: window.bitbathPlay.start({bot, map, human, seed}).
  /** @type {any} */ (window).bitbathPlay = { start, MAPS, game: () => current };
})();
