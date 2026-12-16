// Run with node --test tests/routes.test.cjs.
const test = require("node:test");
const assert = require("node:assert/strict");
const K = require("../web/kit.js");
const { Planner } = require("../web/routes.js");

function setup(rows, move = 3, limit = 2) {
  const world = new K.World([
    "MAP " + rows[0].length + " " + rows.length, ...rows.map(row => "ROW " + row),
    "TERRAIN . plains 1 0 0", "TERRAIN # peak 0 0 0", "TERRAIN ~ sea 0 0 0 0 1",
    "TERRAIN F forest 2 0 0", "TERRAIN H hill 3 0 0",
    "UNITTYPE I infantry 10 100 " + move + " 4 1 1 zoc",
    "UNITTYPE S scout 10 100 4 5 1 1 skirmish",
    "UNITTYPE T transport 10 100 2 4 0 0 naval,transport",
    "RULE stack_limit " + limit, "RULE passengers_max 2",
  ]);
  const view = new K.View(world, 1);
  const kit = new K.Kit(world, view);
  const add = (q, r = 0, type = "I", owner = 1) => {
    const u = new K.Unit(view.units.size + 1, owner, type, q, r, 100);
    u.mp = world.unitTypes[type].move;
    view.units.set(u.id, u);
    return u;
  };
  return { kit, add, paths: () => new Planner(kit) };
}

// Every leg must be legal according to the one-turn rules the play UI uses.
function checkLegs(kit, unit, path, dest) {
  const old = { ...unit };
  let last = -1;
  for (const { turn, dirs, hexes } of path.legs) {
    assert.ok(turn > last);
    last = turn;
    if (turn > 0) {
      unit.mp = kit.unitType(unit).move;
      unit.acted = unit.fresh = false;
    }
    assert.deepEqual(hexes, K.walk(unit.hex, dirs));
    const to = hexes.at(-1);
    assert.ok(kit.reachable(unit).has(kit.world.index(to)));
    [unit.q, unit.r] = to;
    unit.carrier = 0;
  }
  assert.deepEqual(unit.hex, dest);
  assert.equal(last + 1, path.turns);
  Object.assign(unit, old);
}

test("a cheaper detour beats the direct line, with the longest useful first move", () => {
  const { add, kit, paths } = setup([".HH..", "....."]);
  const u = add(0);
  const p = paths().path(u, [4, 0]);
  assert.equal(p.turns, 2);
  assert.equal(p.cost, 5);
  assert.equal(p.legs[0].dirs.length, 3);
  assert.ok(p.legs.every(l => l.hexes.every(h => kit.world.terrain(h).ch !== "H")));
  checkLegs(kit, u, p, [4, 0]);
});

test("wait if short on MP, already used, newly built or already routed this round", () => {
  const { add, kit, paths } = setup([".F..."]);
  const u = add(0);
  for (const flags of [{ mp: 1 }, { mp: 3, acted: true }, { acted: false, fresh: true }, { fresh: false, mp: 0 }]) {
    Object.assign(u, flags);
    const p = paths().path(u, [4, 0]);
    assert.deepEqual(p.legs.map(l => l.turn), [1, 2]);
    checkLegs(kit, u, p, [4, 0]);
  }
  u.mp = 3;
  const planner = paths();
  assert.equal(planner.path(u, [1, 0], true).turns, 2);
  assert.equal(planner.path(u, [1, 0]).turns, 1);
});

test("enemies block movement, zones end a leg, and skirmishers can pass", () => {
  const { add, kit, paths } = setup([".....", "##.##"], 4);
  const u = add(0);
  const enemy = add(2, 1, "I", 2);
  const scout = add(0, 0, "S");
  const planner = paths();
  assert.equal(planner.path(u, enemy.hex), null);
  assert.equal(planner.path(scout, [4, 0]).turns, 1);
  const p = planner.path(u, [4, 0]);
  assert.deepEqual(p.legs.map(l => l.dirs), ["00", "0", "0"]);
  checkLegs(kit, u, p, [4, 0]);
  add(3, 0, "I", 2);
  assert.equal(paths().path(u, [4, 0]), null);
});

test("a route crosses a full friendly stack but never ends a turn there", () => {
  const { add, kit, paths } = setup(["....."], 2, 1);
  const u = add(0);
  add(2);
  const planner = paths();
  assert.equal(planner.path(u, [2, 0]), null);
  const p = planner.path(u, [4, 0]);
  assert.deepEqual(p.legs.map(l => l.dirs), ["0", "00", "0"]);
  checkLegs(kit, u, p, [4, 0]);
  add(1);
  assert.equal(paths().path(u, [3, 0]), null);
});

test("sea, capacity, boarding and landing follow each unit's movement type", () => {
  const { add, kit, paths } = setup(["....~~~~...."]);
  const u = add(0);
  const t = add(4, 0, "T");
  const a = add(4); a.carrier = t.id;
  const planner = paths();
  assert.equal(planner.path(u, [8, 0]), null);
  assert.equal(planner.path(u, [5, 0]), null);
  assert.equal(planner.path(t, [8, 0]), null);
  assert.equal(planner.path(t, [7, 0]).turns, 2);
  checkLegs(kit, u, planner.path(u, t.hex), t.hex);
  const p = planner.path(a, [0, 0]);
  assert.deepEqual(p.legs.map(l => l.dirs), ["3", "333"]);
  checkLegs(kit, a, p, [0, 0]);
  const b = add(1);
  assert.equal(paths().group([u, b], t.hex, new Map()).length, 1);
  b.carrier = t.id; b.q = 4;
  assert.equal(paths().path(u, t.hex), null);
});

test("a selected transport sails with its passengers and can land them after using all its MP", () => {
  const { add, kit, paths } = setup(["~~~."]);
  const ship = add(0, 0, "T");
  const passengers = [add(0), add(0, 0, "S")];
  for (const u of passengers) u.carrier = ship.id;
  const ids = [ship.id, ...passengers.map(u => u.id)];
  const water = [2, 0], shore = [3, 0];
  const before = paths();
  const sail = before.group(before.movers(ids, water), water, new Map());
  assert.deepEqual(sail.map(m => m.id), [ship.id]);
  checkLegs(kit, ship, sail[0].path, water);

  // The new view moves everyone to the ship's hex. Only the ship spent MP.
  for (const u of [ship, ...passengers]) [u.q, u.r] = water;
  ship.mp = 0;
  ship.moved = true;
  const after = paths();
  const land = after.movers(ids, shore);
  assert.deepEqual(land, passengers);
  const moves = after.group(land, shore, new Map());
  assert.deepEqual(moves.map(m => m.id), passengers.map(u => u.id));
  for (const m of moves) {
    assert.equal(m.path.turns, 1);
    checkLegs(kit, kit.view.units.get(m.id), m.path, shore);
  }
  add(3);
  assert.equal(paths().group(land, shore, new Map()).length, 1);
});

test("sailing to another transport does not send passengers ashore to board it", () => {
  const { add, paths } = setup(["~~", ".."]);
  const ship = add(0, 0, "T"), other = add(1, 0, "T");
  const passenger = add(0);
  passenger.carrier = ship.id;
  const planner = paths();
  assert.ok(planner.path(passenger, other.hex));
  assert.deepEqual(planner.movers([passenger.id, ship.id], other.hex), [ship]);
  assert.deepEqual(planner.movers([passenger.id], other.hex), [passenger]);
});

test("groups reserve destinations and use nearby room without switching terrain types", () => {
  const { add, paths } = setup([".......", "......~"]);
  const units = [add(0), add(1), add(2), add(6, 1, "T")];
  const pending = new Map([[add(0, 1).id, { to: [5, 0] }]]);
  const moves = paths().group(units, [5, 0], pending);
  assert.equal(moves.length, 3);
  assert.deepEqual(moves[0].to, [5, 0]);
  assert.ok(moves.slice(1).every(m => K.distance(m.to, [5, 0]) === 1));
});

test("cached searches agree with one-turn reach and forget obstacles with the old view", () => {
  const { add, paths, kit } = setup(["..H#..", ".F..F.", "..#...", "..~..."]);
  const u = add(0);
  const enemy = add(2, 1, "I", 2);
  const planner = paths();
  const reach = kit.reachable(u);
  for (let i = 23; i >= 0; i--) {
    const h = kit.world.hex(i);
    const path = planner.path(u, h);
    assert.equal(path?.turns === 1, reach.has(i));
    if (path) checkLegs(kit, u, path, h);
  }
  kit.view.units.delete(enemy.id);
  assert.ok(paths().path(u, enemy.hex));
});
