// Multi-turn movement for the play page. Only the player's view goes into a
// search. Rebuild it whenever that view changes, including between group orders.
/* global BitbathKit */
"use strict";

const BitbathRoutes = (() => {
  const Kit = typeof BitbathKit !== "undefined" ? BitbathKit : require("./kit.js");

  // Earliest arrival first. Among routes arriving on the same turn, use
  // the least terrain MP, then the fewest steps, then make progress now.
  function cheaper(a, b) {
    return !b || a.cost < b.cost || (a.cost === b.cost &&
      (a.steps < b.steps || (a.steps === b.steps && a.delay < b.delay)));
  }

  function unpack(world, end) {
    const legs = [];
    for (let n = end; n.prev; n = n.prev) {
      if (!legs.length || legs[0].turn !== n.turn) legs.unshift({ turn: n.turn, dirs: "" });
      legs[0].dirs = n.dir + legs[0].dirs;
    }
    let at = world.hex(end.start);
    for (const leg of legs) {
      leg.hexes = Kit.walk(at, leg.dirs);
      at = leg.hexes.at(-1);
    }
    return { legs, cost: end.cost, turns: end.turn + 1 };
  }

  // A shortest-path search in layers of one turn. Each layer starts at
  // all legal stops of the last one. Within it, keep distinct MP budgets
  // at the same hex: a cheap route with little MP left can lose a turn.
  // The frontier is retained while the pointer moves across the map.
  class Search {
    constructor(planner, unit, defer) {
      this.planner = planner;
      this.type = planner.kit.unitType(unit);
      this.budget = !defer && planner.kit.canAct(unit) ? unit.mp : 0;
      this.turn = this.budget ? 0 : 1;
      this.aboard = !!unit.carrier;
      const start = planner.world.index(unit.hex);
      this.origin = { i: start, start, cost: 0, steps: 0, delay: 0 };
      this.frontier = [this.origin];
      this.arrival = new Map();
      this.best = new Map([[start, this.origin]]);
    }

    path(i) {
      while (!this.arrival.has(i) && this.frontier.length) this.extend();
      const end = this.arrival.get(i);
      return end ? unpack(this.planner.world, end) : null;
    }

    extend() {
      const { world, enemy, full, ships, zone } = this.planner;
      const { naval, skirmish, move } = this.type;
      const turn = this.turn++;
      const mp = turn ? move : this.budget;
      const layers = Array.from({ length: mp + 1 }, () => new Map());
      for (const n of this.frontier) layers[0].set(n.i, n);
      const stops = new Map();
      for (let used = 0; used < mp; used++) {
        for (const prev of layers[used].values()) {
          const h = world.hex(prev.i);
          const landing = this.aboard && prev === this.origin;
          for (let dir = 0; dir < 6; dir++) {
            const hex = Kit.step(h, dir);
            const i = world.index(hex);
            if (i < 0 || i === prev.start || enemy.has(i)) continue;
            const cost = world.cost(hex, naval);
            const board = !cost && !naval && !landing && ships.has(i);
            if (!cost && !board) continue;
            const spent = used + (board ? 1 : cost);
            if (spent > mp) continue;
            const next = { i, start: prev.start, prev, dir, turn, cost: prev.cost + (board ? 1 : cost),
              steps: prev.steps + 1, delay: prev.delay + turn };
            // A full friendly stack is passable but cannot end a leg.
            if (board || !full.has(i)) {
              // An earlier stop could start here with full MP. Within this
              // turn we visit in increasing MP spent, so a cheaper prefix
              // already found here can also afford every remaining step.
              if (!cheaper(next, this.best.get(i)) || !cheaper(next, stops.get(i))) continue;
              stops.set(i, next);
            }
            if (board || landing || (!skirmish && zone.has(i))) continue;
            if (cheaper(next, layers[spent].get(i))) layers[spent].set(i, next);
          }
        }
      }
      // A unit with part of its move left can wait for next turn if the
      // first step is too expensive, including a passenger stepping ashore.
      this.frontier = !turn && mp < move ? [this.origin] : [];
      for (const [i, end] of stops) {
        if (!this.arrival.has(i)) this.arrival.set(i, end);
        this.best.set(i, end);
        // Boarding ends the route. A land unit cannot route through a ship.
        if (naval || world.passable(world.hex(i))) this.frontier.push(end);
      }
    }
  }

  class Planner {
    constructor(kit, zone = kit.zocHexes()) {
      this.kit = kit;
      this.world = kit.world;
      this.zone = zone;
      this.enemy = new Set();
      this.full = new Set();
      this.ships = new Map();
      this.occupied = new Map();
      this.searches = new Map();
      for (const u of kit.view.units.values()) {
        if (u.carrier) continue;
        const i = this.world.index(u.hex);
        if (u.owner !== kit.player) {
          this.enemy.add(i);
          continue;
        }
        const n = (this.occupied.get(i) || 0) + 1;
        this.occupied.set(i, n);
        if (n >= this.world.c.stack_limit) this.full.add(i);
        if (kit.unitType(u).transport) {
          const room = this.world.c.passengers_max - kit.view.passengers(u).length;
          if (room > 0) this.ships.set(i, (this.ships.get(i) || 0) + room);
        }
      }
    }

    path(unit, to, defer = false) {
      const i = this.world.index(to);
      if (i < 0 || unit.owner !== this.kit.player || i === this.world.index(unit.hex) || this.enemy.has(i)) return null;
      const { naval, move } = this.kit.unitType(unit);
      if (!move || (this.world.cost(to, naval) ? this.full.has(i) : naval || !this.ships.has(i))) return null;
      // Identical movers in a stack share the same search.
      const mp = !defer && this.kit.canAct(unit) ? unit.mp : 0;
      const key = [unit.type, this.world.index(unit.hex), mp, !!unit.carrier].join("/");
      if (!this.searches.has(key)) this.searches.set(key, new Search(this, unit, defer));
      return this.searches.get(key).path(i);
    }

    // With a transport and its passengers selected together, a land order
    // is for the passengers. On water they ride along, even if another
    // transport at the destination would be reachable by going ashore.
    movers(ids, goal) {
      const units = ids.map(id => this.kit.view.units.get(id));
      if (!units.some(u => u.carrier)) return units;
      if (this.world.passable(goal)) {
        const carriers = new Set(units.map(u => u.carrier));
        return units.filter(u => !carriers.has(u.id));
      }
      const selected = new Set(ids);
      return units.filter(u => !selected.has(u.carrier));
    }

    // Reserve destinations for the group. Fill the requested hex first,
    // then the nearest legal adjacent spaces if the group is too large.
    // Never turn an order to board into a different land destination.
    group(units, goal, pending) {
      const selected = new Set(units.map(u => u.id));
      const reserved = new Map();
      const slot = (u, h) => this.world.index(h) + (this.kit.unitType(u).naval ? "s" : "l");
      const reserve = (u, h) => reserved.set(slot(u, h), (reserved.get(slot(u, h)) || 0) + 1);
      for (const [id, order] of pending) {
        const u = this.kit.view.units.get(id);
        if (u && !selected.has(id)) reserve(u, order.to);
      }
      const result = [];
      for (const u of units) {
        const { naval } = this.kit.unitType(u);
        const here = this.world.index(u.hex);
        const i = this.world.index(goal);
        if (i === here || this.enemy.has(i)) continue;
        const board = !naval && !this.world.passable(goal);
        const room = h => {
          const j = this.world.index(h);
          const spots = board ? this.ships.get(j) || 0 : this.world.c.stack_limit - (this.occupied.get(j) || 0);
          return spots > (reserved.get(slot(u, h)) || 0);
        };
        let to = goal;
        let path = room(to) && this.path(u, to);
        if (!path && units.length > 1 && !board && this.world.cost(goal, naval) && !room(goal)) {
          if (Kit.distance(u.hex, goal) === 1) continue;
          for (const h of Kit.neighbors(goal)) {
            if (!this.world.cost(h, naval) || !room(h)) continue;
            const p = this.path(u, h);
            if (p && (!path || p.turns < path.turns || (p.turns === path.turns && p.cost < path.cost))) {
              path = p;
              to = h;
            }
          }
        }
        if (!path) continue;
        reserve(u, to);
        result.push({ id: u.id, to, path });
      }
      return result;
    }
  }

  return { Planner };
})();

if (typeof module !== "undefined") module.exports = BitbathRoutes;
