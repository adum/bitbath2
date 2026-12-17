// @ts-check
// The autopilot: a simple bot that plays the human's side of a game in the
// play UI (play.js) when asked to, to finish a game that is already decided.
// It is written against the JavaScript kit (kit.js), like the bots in
// bots.js, and plays the default rules and the strategic ones
// (STRATEGIC.md).
//
// It keeps nothing from one turn to the next: every turn it looks at the
// view and decides afresh. So it can take over a game at any point, play
// one turn or many, and hand the game back.
//
// What it does each turn, in this order (Autopilot.onTurn):
//
//   0. tasks    the units the player gave a task to do it (MANIFEST below)
//   1. strike   capture the city a unit stands on, walk onto a city within
//               reach and capture it, or make the best attack on offer
//   2. haul     wagons carry wheat from the nearest site to the nearest city
//   3. march    land units go for the nearest city to take or enemy to
//               fight on their own land; one alone in a city stays to hold it
//   4. ferry    units with nothing left to do on their land gather at a
//               port, board a transport, and land by an enemy city
//   5. patrol   galleys go after enemy ships, or stay by the transports
//   6. build    a wagon or a transport where one is needed, else infantry
//
// To change how it plays, start with the numbers in TUNE.
//
// Tasks. The player can give a unit a task in the play page, such as a
// wagon gathering wheat for a city, and put markers on the map for tasks to
// use. The page builds those controls from MANIFEST, keeps each game's
// tasks and markers, and hands them to plan() every turn, so the autopilot
// still keeps nothing itself. plan() can play just the units with tasks,
// which the page does at the start or end of the player's turn, or the
// whole turn, tasks first. A task reports on its unit in words, for the
// page to show, or hands the unit back to the player when it can't go on.
/* global BitbathKit */
"use strict";

var BitbathAutopilot = (function () {
  /** @type {any} */
  const Kit = typeof BitbathKit !== "undefined" ? BitbathKit : require("./kit.js");

  /** The numbers that set how the autopilot plays. */
  const TUNE = {
    /**
     * How good an attack has to be. An attack is made when what the enemy
     * loses is worth more than this many times what the attacker loses. At
     * 1 it takes any trade better than even. Lower makes it bolder.
     */
    trade: 1,
    /** A kill is worth the unit's cost again, times this, on top of the hit points taken. */
    killBonus: 1,
    /** Of two attacks as good as each other, the one that takes fewer steps to make wins. This is what a step costs, in bread or gold. */
    stepCost: 1,
    /** Whether a unit alone on one of the player's cities stays there to hold it. */
    garrison: true,
    /** With supply on: a unit with fewer rations than this many turns of marching and fighting takes goes back to bread. */
    hungryTurns: 3,
    /** With supply on: a wagon on a site leaves for a city once it carries this much. */
    wagonLoad: 200,
    /**
     * With supply on: what a city keeps back when it builds soldiers. It is
     * `reserve` bread, and what feeds the units on it and next to it for
     * `feedTurns` turns of holding still. So a city stops building once it
     * has as many units around it as it can feed.
     */
    reserve: 40,
    feedTurns: 10,
    /** A transport with room waits for units that are within this much land movement of it. */
    waitFor: 8,
    /** Units get off a transport once the city they are after is within this much land movement of the shore. */
    landWithin: 6,
    /** Whether transports also carry units to neutral cities on other islands. Otherwise only to the enemy's. */
    neutralsAbroad: false,
    /** What a city builds when nothing else is needed: the first of these codes that the game has and the city can pay for. */
    soldiers: "IP",
    /** How near a site has to be to a Field marker, in hexes, for wagons gathering from the marker to use it. */
    fieldReach: 2,
  };

  /**
   * What the player can tell the autopilot, for the play page to offer:
   * the tasks it can give units, and the markers it can put on the map.
   *
   * A task is for the units whose type has the flag in `units`, such as
   * "carry" for wagons. Its slots are what the player points it at, each
   * taking the kinds of thing in `takes`, tried in that order when the
   * player clicks a hex: "site", "city", "hex", or "marker:" and a marker's
   * kind. A slot left empty is the autopilot's to choose, as `any` says.
   * `choices` checks each slot for the editor and the task itself.
   * `badge` is the letter on the units that have it.
   *
   * In plan(), a task is {task, slots}, each slot one of {site: id},
   * {city: id}, {hex: [q, r]} and {marker: id}, and a marker is
   * {id, kind, q, r}.
   */
  const MANIFEST = {
    name: "Built-in autopilot",
    tasks: {
      gather: {
        label: "Gather wheat",
        about: "Shuttle wheat from a site to a city on this island.",
        badge: "G",
        units: "carry",
        choices: gatherChoices,
        slots: {
          from: { label: "From", takes: ["marker:field", "site"], any: "nearest site" },
          to: { label: "To", takes: ["city"], any: "city nearest the sites" },
        },
      },
    },
    markers: {
      field: { label: "Field", about: "Wagons gathering from it use the sites within " + TUNE.fieldReach + " hexes of it.", badge: "F", color: "#2f9e44" },
    },
  };

  /**
   * The land and the seas of a map: for each hex index, the number of the
   * piece of land it is part of, or of the sea, or -1.
   * @param {any} world
   */
  function geography(world) {
    const cached = geographies.get(world);
    if (cached) return cached;
    const n = world.width * world.height;
    /** @param {(h: number[]) => boolean} ok */
    const pieces = (ok) => {
      const id = new Int32Array(n).fill(-1);
      let next = 0;
      for (let i = 0; i < n; i++) {
        if (id[i] >= 0 || !ok(world.hex(i))) continue;
        const stack = [i];
        id[i] = next;
        while (stack.length) {
          const h = world.hex(/** @type {number} */ (stack.pop()));
          for (const nb of Kit.neighbors(h)) {
            const ni = world.index(nb);
            if (ni >= 0 && id[ni] < 0 && ok(nb)) {
              id[ni] = next;
              stack.push(ni);
            }
          }
        }
        next++;
      }
      return id;
    };
    const geo = { land: pieces((h) => world.passable(h)), sea: pieces((h) => world.navigable(h)) };
    geographies.set(world, geo);
    return geo;
  }

  /** @type {WeakMap<object, {land: Int32Array, sea: Int32Array}>} */
  const geographies = new WeakMap();

  /**
   * Check the two ends independently so either end of an old route can be
   * repaired first. Terrain and ownership constrain the choices. Traffic
   * and enemies can change before the wagon moves, so check those on its turn.
   * @param {any} kit @param {any} wagon @param {any[]} markers
   */
  function gatherChoices(kit, wagon, markers) {
    const { world, view } = kit;
    const land = geography(world).land;
    const home = land[world.index(wagon.hex)];
    const local = (/** @type {any} */ place) => home >= 0 && land[world.index(place.hex)] === home;
    const sites = view.sites.filter(local);
    const cities = view.myCities().filter(local);
    const available = (/** @type {any[]} */ places) => ({ places, error: "", hint: "" });
    const unavailable = (/** @type {string} */ error, /** @type {string} */ hint) => ({ places: [], error, hint });
    const aboard = wagon.carrier ? unavailable("It's aboard a transport.", "wagon aboard") : null;
    /** @param {any} [ref] */
    function from(ref) {
      if (aboard) return aboard;
      if (ref?.site !== undefined) {
        const site = view.sites.find((/** @type {any} */ s) => s.id === ref.site);
        if (!site) return unavailable("Site " + ref.site + " isn't on the map.", "missing");
        if (!local(site)) return unavailable("Site " + site.id + " isn't on this wagon's island.", "another island");
        return available([site]);
      }
      if (ref?.marker !== undefined) {
        const marker = markers.find(m => m.id === ref.marker && m.kind === "field");
        if (!marker) return unavailable("Its Field marker has been taken off the map.", "removed");
        const nearby = sites.filter((/** @type {any} */ s) => Kit.distance(s.hex, [marker.q, marker.r]) <= TUNE.fieldReach);
        if (!nearby.length) return unavailable("No site on this island is within " + TUNE.fieldReach + " hexes of its Field marker.", "no local site nearby");
        return available(nearby);
      }
      return sites.length ? available(sites) : unavailable("There's no site on its island.", "no local site");
    }
    /** @param {any} [ref] */
    function to(ref) {
      if (aboard) return aboard;
      if (ref?.city !== undefined) {
        const city = view.cities.find((/** @type {any} */ c) => c.id === ref.city);
        if (!city || city.owner !== view.player) return unavailable("City " + ref.city + " isn't yours any more.", "no longer yours");
        if (!local(city)) return unavailable("City " + city.id + " isn't on this wagon's island.", "another island");
        return available([city]);
      }
      return cities.length ? available(cities) : unavailable("You have no city on its island.", "no local city");
    }
    // A suggestion for the editor only. Leave Auto free to adapt when the task runs.
    const suggest = (/** @type {any} */ slots) => {
      const source = from(slots.from);
      const open = (source.error ? from() : source).places.filter((/** @type {any} */ s) => !view.enemyAt(s.hex));
      const best = nearestSite(world.index(wagon.hex), open, s => kit.distanceField([s.hex]));
      const city = open.length ? nearestCity(cities, open) : null;
      return { from: best && { site: best.site.id }, to: city && { city: city.id } };
    };
    return { from, to, suggest };
  }

  /** @param {any[]} cities @param {any[]} sites */
  function nearestCity(cities, sites) {
    const gap = (/** @type {any} */ c) => Math.min(...sites.map(s => Kit.distance(s.hex, c.hex)));
    return cities.slice().sort((a, b) => gap(a) - gap(b) || a.id - b.id)[0];
  }

  /** Prefer sites no other wagon is heading to this turn.
   * @param {number} at @param {any[]} sites @param {(site: any) => Map<number, number>} fieldFor @param {Set<number>} [claimed] */
  function nearestSite(at, sites, fieldFor, claimed) {
    /** @type {null | {site: any, field: Map<number, number>, cost: number, busy: number}} */
    let best = null;
    for (const site of sites) {
      const field = fieldFor(site);
      const cost = field.get(at);
      const busy = claimed?.has(site.id) ? 1 : 0;
      if (cost !== undefined && (!best || busy < best.busy || (busy === best.busy && cost < best.cost))) best = { site, field, cost, busy };
    }
    return best;
  }

  class Autopilot extends Kit.Bot {
    constructor() {
      super();
      /** The units and cities to leave alone this turn, as subject() names them: see plan(). @type {Set<string>} */
      this.skip = new Set();
      /** @type {{land: Int32Array, sea: Int32Array}} */
      this.geo = { land: new Int32Array(0), sea: new Int32Array(0) };
      /** What a turn has worked out so far, by name, so each is worked out once. @type {Map<string, any>} */
      this.memo = new Map();
      /** "tasks" to give orders only to the units with tasks, or "all" for the whole turn. */
      this.mode = "all";
      /** The player's tasks, by unit id: see MANIFEST. @type {Map<number, {task: string, slots?: any}>} */
      this.assignments = new Map();
      /** The player's markers. @type {{id: number, kind: string, q: number, r: number}[]} */
      this.markers = [];
      /** The units whose tasks wait this turn: the player has given them orders. @type {Set<number>} */
      this.paused = new Set();
      /** What the tasks said about their units, and the units they handed back, with why. */
      this.reports = { status: /** @type {Map<number, string>} */ (new Map()), handBack: /** @type {Map<number, string>} */ (new Map()) };
      /** The sites wagons on tasks are going to this turn. @type {Set<number>} */
      this.gathering = new Set();
    }

    /** @param {any} view */
    onTurn(view) {
      this.geo = geography(this.world);
      this.memo = new Map();
      this.tasks();
      if (this.mode === "tasks") return;
      this.strike();
      if (this.world.supply) this.haul();
      this.march();
      if (this.code("transport")) this.ferry();
      this.patrol();
      this.buildUnits();
    }

    // What the steps share.

    /** The player's units the autopilot may give orders to, lowest id first. */
    mine() {
      return this.view.myUnits().filter((/** @type {any} */ u) => !this.skip.has("U" + u.id)).sort((/** @type {any} */ a, /** @type {any} */ b) => a.id - b.id);
    }

    /** Whether a unit is still there and may act. @param {any} u */
    ready(u) {
      return this.view.units.has(u.id) && this.canAct(u);
    }

    /** Whether a unit's type can hurt anything. @param {any} u */
    fights(u) {
      return Object.values(this.world.damage[u.type] || {}).some((d) => d > 0);
    }

    /** A land unit that fights or captures: not a wagon, and not a ship. @param {any} u */
    soldier(u) {
      const type = this.unitType(u);
      return !type.naval && !type.carry;
    }

    /** The number of the piece of land a hex is on, or -1. @param {number[]} h */
    landOf(h) {
      const i = this.world.index(h);
      return i < 0 ? -1 : this.geo.land[i];
    }

    /** The first unit type with a flag, as its code, or "". @param {string} flag */
    code(flag) {
      const type = /** @type {any[]} */ (Object.values(this.world.unitTypes)).find((t) => t[flag]);
      return type ? type.code : "";
    }

    /** Works something out once a turn. @template T @param {string} key @param {() => T} make @returns {T} */
    once(key, make) {
      if (!this.memo.has(key)) this.memo.set(key, make());
      return this.memo.get(key);
    }

    /**
     * Whether a unit stays where it is to hold a city: it is the player's
     * only unit on one of the player's cities.
     * @param {any} u
     */
    holds(u) {
      if (!TUNE.garrison || u.carrier || !this.soldier(u)) return false;
      const city = this.view.cityAt(u.hex);
      return !!city && city.owner === this.player && this.view.friendsAt(u.hex, u) === 0;
    }

    /** What losing `lost` hit points costs a unit's owner. @param {any} u @param {number} lost @param {boolean} dies */
    worth(u, lost, dies) {
      const type = this.unitType(u);
      return (type.cost * lost) / type.max_hp + (dies ? type.cost * TUNE.killBonus : 0);
    }

    // 0. Tasks.

    /**
     * Each unit with a task does it. The rest of the turn leaves those units
     * alone, unless a task handed its unit back, or the player gave it
     * orders this turn, which puts its task off to the next.
     */
    tasks() {
      for (const u of this.mine()) {
        const job = this.assignments.get(u.id);
        if (!job || this.paused.has(u.id)) continue;
        if (job.task === "gather" && this.unitType(u).carry) this.gather(u, job.slots || {});
        else this.handBack(u, "The autopilot has no task " + JSON.stringify(job.task) + " for a " + this.unitType(u).name + ".");
        if (!this.reports.handBack.has(u.id)) this.skip.add("U" + u.id);
      }
    }

    /** What a task says its unit is doing, for the page to show. @param {any} u @param {string} text */
    status(u, text) {
      this.reports.status.set(u.id, text);
    }

    /** Gives a unit back to the player, saying why its task can't go on. @param {any} u @param {string} reason */
    handBack(u, reason) {
      this.reports.handBack.set(u.id, reason);
      this.reports.status.delete(u.id);
    }

    /**
     * Gather resources: a wagon carries wheat from a site to a city, and goes
     * back for more. From is a site, or a Field marker for the sites near
     * it, or else any site on the wagon's island. To is one of the player's
     * cities, or else the one on the island nearest those sites. It takes
     * what it loads at a site straight to the city.
     *
     * It hands the wagon back when that can't go on: the site or city isn't
     * on its island or isn't there, the city isn't the player's, an enemy
     * stands on every site it may use, or it can't get there.
     * @param {any} w @param {any} slots
     */
    gather(w, slots) {
      const view = this.view;
      const choices = gatherChoices(this, w, this.markers);
      const on = (/** @type {any} */ place) => w.q === place.q && w.r === place.r;
      const near = (/** @type {any} */ s) => "Site " + s.id;
      const { places: sites, error } = choices.from(slots.from);
      if (error) return this.handBack(w, error);
      const open = sites.filter((/** @type {any} */ s) => !view.enemyAt(s.hex));
      if (!open.length) return this.handBack(w, "An enemy is on " + (sites.length === 1 ? near(sites[0]) : "every site it gathers from") + ".");
      const destination = choices.to(slots.to);
      if (destination.error) return this.handBack(w, destination.error);
      const city = nearestCity(destination.places, open);
      const at = this.world.index(w.hex);
      const goods = w.wheat + w.bread;
      const cargo = goods.toLocaleString() + (w.wheat ? " wheat" : " bread");
      // Whatever it carries goes to the city now. Loading takes a wagon's
      // turn, and a site keeps growing while the wagon is away, so waiting
      // there for a fuller load gains no wheat: it only holds back what it has.
      if (goods > 0) {
        if (!on(city)) {
          const field = this.once("to-city:" + city.id, () => this.distanceField([city.hex]));
          if (field.get(at) === undefined) return this.handBack(w, "It can't get to City " + city.id + ".");
          if (w.mp > 0) this.moveToward(w, field);
        }
        if (!on(city)) return this.status(w, "Taking " + cargo + " to City " + city.id + ".");
        if (!this.unloadable(w)) return this.status(w, "At City " + city.id + ": it unloads next turn.");
        this.unload(w);
        return this.status(w, "Unloaded " + cargo + " into City " + city.id + ".");
      }
      const best = nearestSite(at, open, s => this.once("site:" + s.id, () => this.distanceField([s.hex])), this.gathering);
      if (!best) return this.handBack(w, "It can't get to " + (open.length === 1 ? near(open[0]) : "any site it gathers from") + ".");
      const site = best.site;
      this.gathering.add(site.id);
      if (w.mp > 0 && !on(site)) this.moveToward(w, best.field);
      if (!on(site)) return this.status(w, "On its way to " + near(site) + ", for City " + city.id + ".");
      if (!this.loadable(w)) return this.status(w, "At " + near(site) + ", waiting for wheat to grow.");
      this.load(w);
      this.status(w, "Loaded " + w.wheat.toLocaleString() + " wheat at " + near(site) + ", for City " + city.id + ".");
    }

    // 1. Strike.

    strike() {
      // A unit that can't attack after moving goes first: its shot may open the way for the others.
      const late = (/** @type {any} */ u) => (this.unitType(u).no_move_attack ? 0 : 1);
      const units = this.mine().filter((/** @type {any} */ u) => !u.carrier && this.canAct(u)).sort((/** @type {any} */ a, /** @type {any} */ b) => late(a) - late(b));
      for (const u of units) {
        if (!this.ready(u)) continue;
        if (this.canCapture(u)) this.capture(u);
        else if (!this.seize(u)) this.attackBest(u, true);
      }
    }

    /**
     * Walks a unit onto a city it can reach this turn and capture, and
     * starts capturing. The enemy's cities come before neutral ones, and the
     * nearer before the farther. Returns whether it went.
     * @param {any} u
     */
    seize(u) {
      if (!this.unitType(u).capture || u.mp <= 0 || this.holds(u)) return false;
      /** @type {null | {rank: number, dirs: string}} */
      let best = null;
      for (const [i, dirs] of this.reachable(u)) {
        const city = this.view.cityAt(this.world.hex(i));
        if (!city || city.owner === this.player) continue;
        const rank = (city.owner ? 0 : 1000) + dirs.length;
        if (!best || rank < best.rank) best = { rank, dirs };
      }
      if (!best) return false;
      this.move(u, best.dirs);
      if (this.ready(u) && this.canCapture(u)) this.capture(u);
      return true;
    }

    /**
     * Makes the best attack a unit has, if any is good enough (TUNE.trade):
     * from where it stands, or, if it may move, from any hex it can reach.
     * Returns whether it attacked or moved.
     * @param {any} u @param {boolean} mayMove
     */
    attackBest(u, mayMove) {
      if (!this.ready(u) || u.carrier || !this.fights(u)) return false;
      const type = this.unitType(u);
      /** @type {null | {e: any, dirs: string, score: number}} */
      let best = null;
      const consider = (/** @type {number[]} */ from, /** @type {string} */ dirs) => {
        for (const e of this.targetsInRange(u, from)) {
          const [theirs, ours] = this.predict(u, e, from);
          const gain = this.worth(e, e.hp - theirs, theirs === 0);
          const loss = this.worth(u, u.hp - ours, ours === 0);
          if (gain <= loss * TUNE.trade) continue;
          const score = gain - loss - dirs.length * TUNE.stepCost;
          if (!best || score > best.score) best = { e, dirs, score };
        }
      };
      if (this.canAttack(u)) consider(u.hex, "");
      if (mayMove && u.mp > 0 && !type.no_move_attack && !this.holds(u)) {
        for (const [i, dirs] of this.reachable(u)) {
          const h = this.world.hex(i);
          // A land unit's reach includes the transports it could board. It can't attack from aboard.
          if (type.naval || this.world.passable(h)) consider(h, dirs);
        }
      }
      if (!best) return false;
      const { e, dirs } = /** @type {{e: any, dirs: string}} */ (best);
      if (dirs) {
        const went = Kit.walk(u.hex, dirs).pop();
        this.move(u, dirs);
        // A hidden enemy stopped it short.
        if (!this.ready(u) || u.q !== went[0] || u.r !== went[1]) return true;
      }
      if (this.canAttack(u) && this.view.units.has(e.id) && this.targetsInRange(u).includes(e)) this.attack(u, e);
      return true;
    }

    /** After a move: capture the city it stands on, or attack from where it stands. @param {any} u */
    finish(u) {
      if (!this.ready(u)) return;
      if (this.canCapture(u)) this.capture(u);
      else this.attackBest(u, false);
    }

    // 2. Haul (STRATEGIC.md §4).

    /** `L <wagon> [amount]`: takes on the wheat of the site, or bread of the city, all that fits or at most `amount`. @param {any} wagon @param {number} [amount] */
    load(wagon, amount) {
      const reply = this.order("L " + wagon.id + (amount ? " " + amount : ""));
      if (reply.ok) this.carried(wagon, reply);
      return reply;
    }

    /** `U <wagon>`: puts all it carries into the city it stands on. @param {any} wagon */
    unload(wagon) {
      const reply = this.order("U " + wagon.id);
      if (reply.ok) this.carried(wagon, reply);
      return reply;
    }

    /** Takes in the reply to an L or U order: what the wagon carries now, and what is left where it stands. @param {any} wagon @param {any} reply */
    carried(wagon, reply) {
      const [wheat, bread, left] = reply.values.map(Number);
      // A wagon that has loaded or unloaded can't move again this turn.
      Object.assign(wagon, { wheat, bread, mp: 0 });
      const city = this.view.cityAt(wagon.hex);
      const site = this.view.siteAt(wagon.hex);
      if (city) city.bread = left;
      else if (site) site.wheat = left;
    }

    haul() {
      const view = this.view;
      /** The sites wagons are already going to. @type {Set<number>} */
      const taken = new Set();
      const on = (/** @type {any} */ w, /** @type {any} */ place) => w.q === place.q && w.r === place.r;
      const toward = (/** @type {any} */ w, /** @type {any} */ city) => {
        if (w.mp > 0 && !on(w, city)) this.moveToward(w, this.once("to-city:" + city.id, () => this.distanceField([city.hex])));
      };
      /** Drives a wagon to a city and unloads it there, and not in a city it passes on the way. */
      const deliver = (/** @type {any} */ w, /** @type {any} */ city) => {
        toward(w, city);
        if (on(w, city) && this.unloadable(w)) this.unload(w);
      };
      for (const w of this.mine()) {
        if (!this.unitType(w).carry || !this.canCarry(w)) continue;
        const land = this.landOf(w.hex);
        const at = this.world.index(w.hex);
        const here = view.siteAt(w.hex);
        const cities = view.myCities().filter((/** @type {any} */ c) => this.landOf(c.hex) === land);
        // The city on this land that is saving up for something it needs.
        const saving = cities.find((/** @type {any} */ c) => this.short(c));
        if (w.bread && !w.wheat) {
          // A wagon of bread alone goes to the city that is saving up. With
          // none, it was loaded to feed an army in the field, and is left
          // where it is.
          if (saving) deliver(w, saving);
          continue;
        }
        if (w.wheat >= TUNE.wagonLoad || (w.wheat && !(here && here.wheat))) {
          // Wheat goes to the city that is saving up, or else to the one
          // with the least bread, so that each gets its share.
          const city = saving || cities.slice().sort((/** @type {any} */ a, /** @type {any} */ b) => a.bread - b.bread || a.id - b.id)[0];
          if (city) deliver(w, city);
          continue;
        }
        if (saving && !w.wheat) {
          // An empty wagon fetches what that city is short of from a city that can spare it.
          const lack = this.world.unitTypes[this.need(saving)].cost - saving.bread;
          const donor = cities.filter((/** @type {any} */ c) => c !== saving && c.bread - TUNE.reserve >= lack).sort((/** @type {any} */ a, /** @type {any} */ b) => b.bread - a.bread || a.id - b.id)[0];
          if (donor) {
            toward(w, donor);
            if (on(w, donor)) this.load(w, lack);
            continue;
          }
        }
        if (here && this.loadable(w)) {
          taken.add(here.id);
          this.load(w);
          continue;
        }
        // To the nearest site on this land that no other wagon is going to.
        /** @type {null | {site: any, field: Map<number, number>, cost: number}} */
        let best = null;
        for (const site of view.sites) {
          if (this.landOf(site.hex) !== land || view.enemyAt(site.hex) || taken.has(site.id)) continue;
          const field = this.once("site:" + site.id, () => this.distanceField([site.hex]));
          const cost = field.get(at);
          if (cost !== undefined && (!best || cost < best.cost)) best = { site, field, cost };
        }
        if (!best) continue;
        taken.add(best.site.id);
        if (w.mp > 0) this.moveToward(w, best.field);
        if (view.siteAt(w.hex) && this.loadable(w)) this.load(w);
      }
    }

    // 3. March.

    /**
     * Where a land unit has to go on its own land, as a distance field, or
     * null if there is nothing for it there. One that captures goes for the
     * cities that aren't the player's, and then for the enemy units. One that
     * doesn't goes for the enemy units and the enemy's cities.
     * @param {any} u @returns {Map<number, number> | null}
     */
    landGoals(u) {
      const land = this.landOf(u.hex);
      const captures = this.unitType(u).capture;
      const field = this.once("goals:" + land + ":" + captures, () => {
        const view = this.view;
        const here = (/** @type {any} */ x) => this.landOf(x.hex) === land;
        const enemies = view.enemyUnits().filter((/** @type {any} */ e) => !e.carrier && here(e));
        const cities = view.cities.filter((/** @type {any} */ c) => c.owner !== this.player && (captures || c.owner) && here(c));
        const goals = captures ? (cities.length ? cities : enemies) : enemies.concat(cities);
        return goals.length ? this.distanceField(goals.map((/** @type {any} */ g) => g.hex)) : null;
      });
      return field && field.has(this.world.index(u.hex)) ? field : null;
    }

    /**
     * With supply on: for a unit short of rations, the way to bread on its
     * own land, as a distance field. Null if it isn't short, has bread next
     * to it already, or there is none to go to.
     * @param {any} u @returns {Map<number, number> | null}
     */
    pantry(u) {
      const c = this.world.c;
      const low = TUNE.hungryTurns * ((c.eat_base || 0) + (c.eat_move || 0) + (c.eat_attack || 0));
      if (!this.world.supply || u.rations >= low) return null;
      const land = this.landOf(u.hex);
      const field = this.once("pantry:" + land, () => {
        const stocked = this.view.myCities().filter((/** @type {any} */ x) => x.bread >= (c.ration_cost || 1) && this.landOf(x.hex) === land);
        return stocked.length ? this.distanceField(stocked.map((/** @type {any} */ x) => x.hex)) : null;
      });
      const at = field ? field.get(this.world.index(u.hex)) : undefined;
      // A unit on a stocked city or next to one is fed where it stands.
      return field && at !== undefined && at > /** @type {any} */ (this.world.terrain(u.hex)).move_cost ? field : null;
    }

    /**
     * Whether a land unit has nothing to do on its own land, and so wants a
     * transport to somewhere else.
     * @param {any} u
     */
    stranded(u) {
      return this.soldier(u) && !u.carrier && !this.holds(u) && !this.landGoals(u);
    }

    march() {
      const zoc = this.zocHexes();
      for (const u of this.mine()) {
        if (!this.soldier(u) || u.carrier || !this.ready(u) || u.mp <= 0 || this.holds(u)) continue;
        const field = this.pantry(u) || this.landGoals(u);
        if (!field) continue;
        this.moveToward(u, field, zoc);
        this.finish(u);
      }
    }

    // 4. Ferry (STRATEGIC.md §6).

    /**
     * Sea movement from every water hex to the nearest of some water hexes,
     * each of which starts at a cost of its own, as a map from hex index to
     * cost. Hexes with a visible enemy can't be sailed through.
     * @param {Map<number, number>} seeds hex index to starting cost
     * @returns {Map<number, number>}
     */
    seaField(seeds) {
      const world = this.world;
      const blocked = new Set(this.view.enemyUnits().map((/** @type {any} */ e) => world.index(e.hex)));
      /** @type {Map<number, number>} */
      const dist = new Map();
      // Costs are small whole numbers, so the cheapest hex is found by scanning a list of lists.
      /** @type {number[][]} */
      const at = [];
      const put = (/** @type {number} */ i, /** @type {number} */ cost) => {
        dist.set(i, cost);
        (at[cost] = at[cost] || []).push(i);
      };
      for (const [i, cost] of Array.from(seeds).sort((a, b) => a[0] - b[0])) {
        const old = dist.get(i);
        if (!blocked.has(i) && (old === undefined || cost < old)) put(i, cost);
      }
      for (let cost = 0; cost < at.length; cost++) {
        for (let k = 0; at[cost] && k < at[cost].length; k++) {
          const i = at[cost][k];
          if (dist.get(i) !== cost) continue;
          for (const nb of Kit.neighbors(world.hex(i))) {
            const ni = world.index(nb);
            const enter = world.cost(nb, true);
            if (ni < 0 || !enter || blocked.has(ni)) continue;
            const old = dist.get(ni);
            if (old === undefined || cost + enter < old) put(ni, cost + enter);
          }
        }
      }
      return dist;
    }

    /**
     * The water next to a stretch of land, each hex at the cost of walking
     * on from the shore there: the seeds of a seaField that leads a ship to
     * the best place to put units ashore, or to take them aboard.
     * @param {Map<number, number>} land a distanceField over the land
     * @returns {Map<number, number>}
     */
    shore(land) {
      /** @type {Map<number, number>} */
      const seeds = new Map();
      for (const [i, d] of land) {
        for (const nb of Kit.neighbors(this.world.hex(i))) {
          const ni = this.world.index(nb);
          if (ni < 0 || !this.world.navigable(nb)) continue;
          const old = seeds.get(ni);
          if (old === undefined || d + 1 < old) seeds.set(ni, d + 1);
        }
      }
      return seeds;
    }

    /**
     * Where the stranded units of a piece of land gather to go aboard: one
     * of the player's ports there, or else the nearest shore to the first of
     * them. Null if the land has no shore.
     * @param {number} land @param {any[]} waiting the stranded units on it @returns {number[] | null}
     */
    meetingPoint(land, waiting) {
      return this.once("meet:" + land, () => {
        const world = this.world;
        const from = this.distanceField([waiting[0].hex], new Set());
        const ports = this.view.myCities().filter((/** @type {any} */ c) => this.landOf(c.hex) === land && world.isPort(c.hex)).map((/** @type {any} */ c) => c.hex);
        /** @type {number[][]} */
        let spots = ports;
        if (!spots.length) {
          spots = [];
          for (const i of from.keys()) if (world.isPort(world.hex(i))) spots.push(world.hex(i));
        }
        let best = null;
        let bestCost = Infinity;
        for (const h of spots) {
          const cost = from.get(world.index(h));
          if (cost !== undefined && cost < bestCost) [best, bestCost] = [h, cost];
        }
        return best;
      });
    }

    /**
     * The sea field that leads a loaded transport to the enemy city nearest
     * to it, with the land field of that city. Null if it can sail to none.
     * @param {any} t @returns {{sea: Map<number, number>, land: Map<number, number>} | null}
     */
    landing(t) {
      const at = this.world.index(t.hex);
      const cities = this.view.cities.filter((/** @type {any} */ c) => c.owner !== this.player && (c.owner || TUNE.neutralsAbroad));
      /** @type {null | {sea: Map<number, number>, land: Map<number, number>}} */
      let best = null;
      let bestCost = Infinity;
      for (const city of cities) {
        const fields = this.once("landing:" + city.id, () => {
          const land = this.distanceField([city.hex]);
          return { land, sea: this.seaField(this.shore(land)) };
        });
        const cost = fields.sea.get(at);
        if (cost !== undefined && cost < bestCost) [best, bestCost] = [fields, cost];
      }
      return best;
    }

    ferry() {
      const world = this.world;
      const view = this.view;
      const most = world.c.passengers_max || 0;
      const transports = this.mine().filter((/** @type {any} */ u) => this.unitType(u).transport);

      // The stranded units go aboard a transport they can reach, or else to where one will come for them.
      for (const u of this.mine()) {
        if (!this.stranded(u) || !this.ready(u) || u.mp <= 0) continue;
        const land = this.landOf(u.hex);
        /** @type {string | null} */
        let board = null;
        for (const [i, dirs] of this.reachable(u)) {
          if (!world.passable(world.hex(i)) && (board === null || dirs.length < board.length)) board = dirs;
        }
        if (board !== null) {
          this.move(u, board);
          continue;
        }
        const waiting = this.mine().filter((/** @type {any} */ x) => this.landOf(x.hex) === land && this.stranded(x));
        const meet = this.meetingPoint(land, waiting);
        if (!meet) continue;
        // They wait around it and not on it: a city full of waiting units has no room for a wagon to come in.
        this.moveToward(u, this.once("to-meet:" + land, () => {
          const ring = Kit.neighbors(meet).filter((/** @type {number[]} */ h) => world.passable(h) && !view.cityAt(h));
          return this.distanceField(ring.length ? ring : [meet]);
        }));
      }

      for (const t of transports) {
        if (!view.units.has(t.id)) continue;
        const aboard = view.passengers(t).filter((/** @type {any} */ p) => this.soldier(p));
        const stranded = this.mine().filter((/** @type {any} */ u) => this.stranded(u));
        if (aboard.length) {
          // With room left, it waits for the units that are on their way to it.
          const beach = Kit.neighbors(t.hex).filter((/** @type {number[]} */ h) => world.passable(h));
          const near = beach.length ? this.distanceField(beach) : new Map();
          const coming = stranded.some((/** @type {any} */ u) => (near.get(world.index(u.hex)) ?? Infinity) <= TUNE.waitFor);
          if (view.passengers(t).length < most && coming) continue;
          const fields = this.landing(t);
          if (!fields) continue;
          if (this.canAct(t) && t.mp > 0) this.moveToward(t, fields.sea);
          // They go ashore where the ship can get no closer, or once the city is a short march away.
          const here = fields.sea.get(world.index(t.hex));
          const closer = Kit.neighbors(t.hex).some((/** @type {number[]} */ h) => (fields.sea.get(world.index(h)) ?? Infinity) < (here ?? Infinity) && !view.enemyAt(h));
          const march = Math.min(...Kit.neighbors(t.hex).map((/** @type {number[]} */ h) => fields.land.get(world.index(h)) ?? Infinity));
          if (closer && march > TUNE.landWithin) continue;
          // The ones that capture go first, onto the hexes nearest the city.
          const order = aboard.slice().sort((/** @type {any} */ a, /** @type {any} */ b) => Number(this.unitType(b).capture) - Number(this.unitType(a).capture) || a.id - b.id);
          for (const p of order) {
            if (!this.ready(p) || p.mp <= 0) continue;
            /** @type {null | {d: number, dirs: string}} */
            let best = null;
            for (const [i, dirs] of this.reachable(p)) {
              const d = fields.land.get(i);
              if (d !== undefined && (!best || d < best.d)) best = { d, dirs };
            }
            if (!best) continue;
            this.move(p, best.dirs);
            this.finish(p);
          }
          continue;
        }
        // An empty transport goes to the nearest land with units waiting for one.
        // One with only wagons aboard is on an errand of the player's, and is left to it.
        if (view.passengers(t).length || !this.canAct(t) || t.mp <= 0 || !stranded.length) continue;
        /** @type {null | Map<number, number>} */
        let best = null;
        let bestCost = Infinity;
        for (const land of new Set(stranded.map((/** @type {any} */ u) => this.landOf(u.hex)))) {
          const waiting = stranded.filter((/** @type {any} */ u) => this.landOf(u.hex) === land);
          const meet = this.meetingPoint(land, waiting);
          if (!meet) continue;
          const field = this.once("pickup:" + land, () => this.seaField(this.shore(new Map([[world.index(meet), 0]]))));
          const cost = field.get(world.index(t.hex));
          if (cost !== undefined && cost < bestCost) [best, bestCost] = [field, cost];
        }
        if (best) this.moveToward(t, best);
      }
    }

    // 5. Patrol.

    patrol() {
      const world = this.world;
      const view = this.view;
      for (const g of this.mine()) {
        const type = this.unitType(g);
        if (!type.naval || type.transport || !this.ready(g) || g.mp <= 0) continue;
        // The water around what it goes to: enemy ships first, then the player's own transports with units aboard.
        const around = (/** @type {any[]} */ units) => {
          /** @type {Map<number, number>} */
          const seeds = new Map();
          for (const u of units) for (const h of Kit.neighbors(u.hex)) if (world.navigable(h)) seeds.set(world.index(h), 0);
          return seeds;
        };
        const ships = view.enemyUnits().filter((/** @type {any} */ e) => world.unitTypes[e.type].naval);
        const loaded = view.myUnits().filter((/** @type {any} */ u) => this.unitType(u).transport && view.passengers(u).length > 0);
        const goals = ships.length ? ships : loaded;
        if (!goals.length) continue;
        const field = this.once("patrol:" + (ships.length ? "ships" : "escort"), () => this.seaField(around(goals)));
        this.moveToward(g, field);
        this.attackBest(g, false);
      }
    }

    // 6. Build.

    /**
     * What a city has to build before anything else, as a unit type's code,
     * or "": a wagon, where its land has a site and no wagon of the player's,
     * or a transport, at a port whose land has more units waiting to cross
     * than the player's transports have room for.
     * @param {any} city
     */
    need(city) {
      const world = this.world;
      const view = this.view;
      const land = this.landOf(city.hex);
      const wagon = this.code("carry");
      if (wagon && world.supply) {
        const sites = view.sites.some((/** @type {any} */ s) => this.landOf(s.hex) === land);
        const wagons = view.myUnits().some((/** @type {any} */ u) => this.unitType(u).carry && this.landOf(u.hex) === land);
        if (sites && !wagons) return wagon;
      }
      const transport = this.code("transport");
      if (transport && world.isPort(city.hex)) {
        const waiting = this.mine().filter((/** @type {any} */ u) => this.landOf(u.hex) === land && this.stranded(u)).length;
        const ships = view.myUnits().filter((/** @type {any} */ u) => this.unitType(u).transport);
        const room = ships.length * (world.c.passengers_max || 0) - ships.reduce((/** @type {number} */ n, /** @type {any} */ s) => n + view.passengers(s).length, 0);
        if (waiting > room) return transport;
      }
      return "";
    }

    /** What a city has to spend: its own bread with supply on, and the player's gold without. @param {any} city */
    purse(city) {
      return this.world.supply ? city.bread : this.view.gold;
    }

    /** Whether a city needs something it can't pay for yet. @param {any} city */
    short(city) {
      const need = this.need(city);
      return !!need && this.purse(city) < this.world.unitTypes[need].cost;
    }

    buildUnits() {
      const world = this.world;
      const view = this.view;
      const c = world.c;
      for (const city of view.myCities()) {
        if (city.built || view.enemyAt(city.hex) || this.skip.has("C" + city.id)) continue;
        const land = this.landOf(city.hex);
        const room =(/** @type {string} */ code) => (world.unitTypes[code].naval ? !!this.launchHex(city) : view.friendsAt(city.hex) < c.stack_limit);
        const need = this.need(city);
        if (need) {
          // Nothing else is built here until it is.
          if (this.purse(city) >= world.unitTypes[need].cost && room(need)) this.build(city, need);
          continue;
        }
        // No soldiers while a city on this land is saving up: they would only add to the units waiting.
        if (view.myCities().some((/** @type {any} */ x) => this.landOf(x.hex) === land && this.short(x))) continue;
        // With supply on, a city keeps back the bread that feeds the units around it for a while.
        const fed = view.myUnits().filter((/** @type {any} */ u) => !u.carrier && Kit.distance(u.hex, city.hex) <= 1).length;
        const keep = world.supply ? TUNE.reserve + fed * TUNE.feedTurns * (c.eat_base || 0) * (c.ration_cost || 0) : 0;
        const code = Array.from(TUNE.soldiers).find((x) => world.unitTypes[x] && this.purse(city) - keep >= world.unitTypes[x].cost);
        if (code && room(code)) this.build(city, code);
      }
    }
  }

  // Planning a turn without playing it.

  /** A copy of a view, units and all, that can be changed without changing the view. @param {any} view */
  function copyView(view) {
    const copy = (/** @type {any} */ x) => Object.assign(Object.create(Object.getPrototypeOf(x)), x);
    const out = copy(view);
    out.cities = view.cities.map(copy);
    out.sites = view.sites.map(copy);
    out.units = new Map(Array.from(view.units, ([id, u]) => [id, copy(u)]));
    return out;
  }

  /**
   * What the engine would reply to an order, as far as the view shows: the
   * last line of the reply. Only an enemy the player can't see makes the
   * real reply differ. With the order's hexes, for drawing it: a move's
   * path, an attack's two ends, or the one hex of anything else.
   * @param {any} bot the bot giving the order, with its view as it is before the order @param {string} line @param {number} newId the id a unit built would get
   * @returns {{line: string, op: string, expect: string, hexes: number[][], type: string}}
   */
  function foresee(bot, line, newId) {
    const t = line.trim().split(/\s+/);
    const { view, world } = bot;
    const c = world.c;
    const unit = view.units.get(Number(t[1]));
    /**
     * An order, with what the page needs to show it: `unit` is the unit that
     * is given it, and `type` that unit's type, or for a build the city and
     * the type it builds. `city` is the city a move ends on, a capture is
     * of, or a wagon loads or unloads at. `aboard` is the transport a move
     * boards, and `lands` whether it takes a unit ashore. `target` is the
     * unit an attack is on, and `cargo` what a load or unload moves.
     */
    const step = {
      line, op: t[0], expect: "ERR", hexes: /** @type {number[][]} */ ([]), type: "",
      unit: /** @type {number | null} */ (null),
      city: /** @type {number | null} */ (null),
      aboard: /** @type {number | null} */ (null),
      lands: false,
      target: /** @type {{id: number, type: string} | null} */ (null),
      cargo: { wheat: 0, bread: 0 },
    };
    if (t[0] === "B") {
      const city = view.cities[Number(t[1])];
      Object.assign(step, { expect: "OK " + newId, hexes: city ? [city.hex] : [], type: t[2], city: city ? city.id : null });
      return step;
    }
    if (!unit) return step;
    Object.assign(step, { unit: unit.id, type: unit.type });
    if (t[0] === "M") {
      const path = Kit.walk(unit.hex, t[2] || "");
      const end = path[path.length - 1];
      const type = bot.unitType(unit);
      // Landing and boarding end the move. So does stopping in a zone of control.
      let mp = 0;
      if (!unit.carrier) {
        mp = unit.mp;
        for (const h of path.slice(1)) mp = world.cost(h, type.naval) ? mp - world.cost(h, type.naval) : 0;
        if (!type.skirmish && bot.zocHexes().has(world.index(end))) mp = 0;
      }
      Object.assign(step, { expect: "OK " + end[0] + " " + end[1] + " " + mp, hexes: path });
      const city = view.cityAt(end);
      if (city) step.city = city.id;
      if (unit.carrier) step.lands = true;
      else if (!type.naval) {
        const ship = view.myUnits().find((/** @type {any} */ u) => u.id !== unit.id && bot.unitType(u).transport && u.hex[0] === end[0] && u.hex[1] === end[1]);
        if (ship) step.aboard = ship.id;
      }
    } else if (t[0] === "A") {
      const target = view.units.get(Number(t[2]));
      if (!target) return step;
      const [theirs, ours] = bot.predict(unit, target);
      Object.assign(step, { expect: "OK " + theirs + " " + ours, hexes: [unit.hex, target.hex], target: { id: target.id, type: target.type } });
    } else if (t[0] === "C") {
      const city = view.cityAt(unit.hex);
      if (!city) return step;
      const progress = (city.capturer === bot.player ? city.progress : 0) + unit.hp;
      Object.assign(step, { expect: progress >= c.capture_points ? "OK captured" : "OK " + progress + " " + c.capture_points, hexes: [unit.hex], city: city.id });
    } else if (t[0] === "L" || t[0] === "U") {
      const limit = t[2] === undefined ? Infinity : Number(t[2]);
      const city = view.cityAt(unit.hex);
      const site = view.siteAt(unit.hex);
      step.hexes = [unit.hex];
      if (city) step.city = city.id;
      if (t[0] === "U" && city) {
        const wheat = Math.min(unit.wheat, limit);
        const bread = Math.min(unit.bread, limit - wheat);
        step.expect = "OK " + (unit.wheat - wheat) + " " + (unit.bread - bread) + " " + (city.bread + wheat + bread);
        step.cargo = { wheat, bread };
      } else if (t[0] === "L" && (city || site)) {
        const room = Math.max(0, (c.cargo_max || 0) - unit.wheat - unit.bread);
        const n = Math.min(city ? city.bread : site.wheat, room, limit);
        step.expect = city ? "OK " + unit.wheat + " " + (unit.bread + n) + " " + (city.bread - n) : "OK " + (unit.wheat + n) + " " + unit.bread + " " + (site.wheat - n);
        step.cargo = city ? { wheat: 0, bread: n } : { wheat: n, bread: 0 };
      }
    }
    return step;
  }

  /**
   * The orders the autopilot would give for the rest of a turn, without
   * giving them: it plays the turn against a copy of the view, on which each
   * order does what the view says it would.
   * @param {any} world @param {any} view the player's view now
   * @param {Iterable<string>} [skip] the units and cities to leave alone, as subject() names them:
   *   those an order was refused for earlier in the turn, so that it isn't given again
   * @param {{mode?: string, assignments?: Map<number, any> | Record<string, any>, markers?: any[], paused?: Iterable<number>}} [pilot]
   *   the player's tasks by unit id, and markers (see MANIFEST); the units whose tasks wait this turn;
   *   and "tasks" to plan only for the units with tasks, or "all", the default, for the whole turn
   * @returns {{steps: ReturnType<typeof foresee>[], notes: string[], status: Map<number, string>, handBack: Map<number, string>}}
   *   the orders, the bot's debug lines, and what the tasks said about their units and which they handed back
   */
  function plan(world, view, skip, pilot) {
    const bot = new Autopilot();
    bot.world = world;
    bot.view = copyView(view);
    bot.skip = new Set(skip || []);
    if (pilot) {
      bot.mode = pilot.mode === "tasks" ? "tasks" : "all";
      const jobs = pilot.assignments || new Map();
      bot.assignments = jobs instanceof Map ? jobs : new Map(Object.entries(jobs).map(([id, job]) => [Number(id), job]));
      bot.markers = pilot.markers || [];
      bot.paused = new Set(pilot.paused || []);
    }
    /** @type {ReturnType<typeof foresee>[]} */
    const steps = [];
    /** @type {string[]} */
    const notes = [];
    let newId = Math.max(0, ...view.units.keys()) + 1;
    bot.send = (/** @type {string} */ line) => {
      if (line.startsWith("D ")) {
        notes.push(line);
        return [];
      }
      const step = foresee(bot, line, newId);
      if (step.op === "B") newId++;
      steps.push(step);
      return [step.expect];
    };
    try {
      bot.onTurn(bot.view);
    } catch (e) {
      // A bug costs the autopilot the rest of its plan, not the game.
      console.error(e);
    }
    return { steps, notes, status: bot.reports.status, handBack: bot.reports.handBack };
  }

  /**
   * Whether an order did what the plan foresaw, from the reply's last line.
   * A unit built gets whatever id the engine gives it.
   * @param {{op: string, expect: string}} step @param {string} reply
   */
  function asForeseen(step, reply) {
    return step.op === "B" ? reply.startsWith("OK ") : reply === step.expect;
  }

  /** What an order is given to, as plan() takes it in `skip`: "U" and a unit's id, or "C" and a city's for a build. @param {string} line */
  function subject(line) {
    const t = line.trim().split(/\s+/);
    return (t[0] === "B" ? "C" : "U") + t[1];
  }

  return { TUNE, MANIFEST, Autopilot, plan, asForeseen, subject };
})();

if (typeof module !== "undefined") module.exports = BitbathAutopilot;
