// Run after scripts/build_web.py. Load each lesson as an open turn, like Play.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

async function tutorial() {
  const ctx = vm.createContext({ WebAssembly, TextEncoder, TextDecoder, atob });
  for (const file of ["bitbath_wasm.js", "engine.js", "kit.js", "map-rules.js", "lessons.js"]) {
    vm.runInContext(fs.readFileSync(path.resolve(__dirname, "../web", file), "utf8"), ctx, { filename: file });
  }
  const engine = await vm.runInContext("BitbathEngine.create()", ctx);
  const { lessons, trainer, objective } = vm.runInContext("BitbathLessons", ctx);
  const Kit = vm.runInContext("BitbathKit", ctx);
  const Engine = vm.runInContext("BitbathEngine", ctx);
  const begin = trainer(engine);
  return id => {
    const lesson = lessons.find(lesson => lesson.id === id);
    const { header, turns } = begin(lesson);
    const replay = Engine.parseReplay([header, ...turns].map(row => JSON.stringify(row)).join("\n"));
    const { steps } = engine.load(header.setup.join("\n"), replay.script.join("\n"), true);
    const world = new Kit.World(header.setup);
    const read = step => Kit.View.fromState(world, engine.seek(step), 1);
    const view = read(steps);
    const task = objective(lesson, new Kit.Kit(world, view));
    return {
      ...task, world, view,
      act() {
        assert.match(engine.push("O " + task.order).at(-1), /^OK/);
        this.view = read(steps + 1);
        return task.result(this.view);
      },
    };
  };
}

test("move and attack each take one order, and retry restores the initial position", async () => {
  const start = await tutorial();
  const move = start("move");
  assert.equal(move.view.units.size, 1);
  assert.notDeepEqual(move.target, move.origin);
  move.act();
  assert.deepEqual(move.view.myUnits()[0].hex, move.target);
  assert.deepEqual(start("move").origin, move.origin);

  const attack = start("attack");
  const before = attack.view.enemyUnits()[0];
  assert.deepEqual(attack.target, before.hex);
  attack.act();
  assert.ok(attack.view.enemyUnits()[0].hp < before.hp);
  assert.equal(start("attack").view.enemyUnits()[0].hp, before.hp);
});

test("capture finishes a partially captured neutral city under normal Islets rules", async () => {
  const game = (await tutorial())("capture");
  const city = game.view.cityAt(game.origin);
  assert.equal(city.owner, 0);
  assert.equal(city.progress, 200);
  assert.equal(game.world.c.capture_points, 250);
  assert.equal(game.world.autoCapture, true);
  game.act();
  assert.equal(game.view.cityAt(game.origin).owner, 1);
});

test("the wagon carries the field's wheat to the city, and building spends bread", async () => {
  const start = await tutorial();
  const load = start("load");
  const wheat = load.view.siteAt(load.origin).wheat;
  assert.ok(wheat > 0);
  assert.equal(load.view.myUnits()[0].wheat, 0);
  load.act();
  assert.equal(load.view.myUnits()[0].wheat, wheat);
  assert.equal(load.view.siteAt(load.origin).wheat, 0);

  const deliver = start("deliver");
  const bread = deliver.view.cityAt(deliver.origin).bread;
  assert.equal(deliver.view.myUnits()[0].wheat, wheat);
  deliver.act();
  assert.equal(deliver.view.myUnits()[0].wheat, 0);
  assert.equal(deliver.view.cityAt(deliver.origin).bread, bread + wheat);

  const build = start("build");
  const stock = build.view.myCities()[0].bread;
  assert.equal(build.view.myUnits().length, 0);
  build.act();
  assert.equal(build.view.myUnits()[0].type, "I");
  assert.equal(build.view.myCities()[0].bread, stock - build.world.unitTypes.I.cost);
});

test("board, sail and land are independent orders on the same crossing", async () => {
  const start = await tutorial();
  const ship = game => game.view.myUnits().find(u => u.type === "T");
  const infantry = game => game.view.myUnits().find(u => u.type === "I");
  const aboard = game => {
    assert.equal(infantry(game).carrier, ship(game).id);
    assert.deepEqual(infantry(game).hex, ship(game).hex);
    assert.equal(game.view.passengers(ship(game)).length, 1);
  };

  const board = start("board");
  assert.equal(board.unitId, infantry(board).id);
  assert.equal(infantry(board).carrier, 0);
  assert.deepEqual(board.target, ship(board).hex);
  board.act();
  aboard(board);
  assert.equal(infantry(board).mp, 0);

  const sail = start("sail");
  aboard(sail);
  assert.equal(sail.unitId, ship(sail).id);
  assert.deepEqual(sail.origin, board.target);
  assert.ok(sail.world.navigable(sail.target));
  assert.notDeepEqual(sail.origin, sail.target);
  sail.act();
  assert.deepEqual(ship(sail).hex, sail.target);
  aboard(sail);

  const land = start("land");
  aboard(land);
  assert.equal(land.unitId, ship(land).id);
  assert.deepEqual(land.origin, sail.target);
  assert.ok(infantry(land).mp > 0 && land.world.passable(land.target));
  assert.notDeepEqual(land.target, board.origin);
  land.act();
  assert.deepEqual(ship(land).hex, land.origin);
  assert.equal(infantry(land).carrier, 0);
  assert.deepEqual(infantry(land).hex, land.target);
  aboard(start("land"));
});

test("a galley bombards adjacent infantry and an archer fires at a ship two hexes away", async () => {
  const start = await tutorial();
  for (const [lesson, attacker, defender, distance] of [["galley", "G", "I", 1], ["archer", "A", "G", 2]]) {
    const game = start(lesson);
    const [unit] = game.view.myUnits(), [enemy] = game.view.enemyUnits();
    assert.equal(game.view.units.size, 2);
    assert.equal(unit.type, attacker);
    assert.equal(enemy.type, defender);
    assert.equal(game.world.navigable(unit.hex), attacker === "G");
    assert.equal(game.world.navigable(enemy.hex), defender === "G");
    assert.deepEqual(game.target, enemy.hex);
    assert.equal(enemy.hex[1], unit.hex[1]);
    assert.equal(enemy.hex[0] - unit.hex[0], distance);
    assert.equal(game.order, "A " + unit.id + " " + enemy.id);
    if (lesson === "archer") {
      const { unitTypes, damage } = game.world;
      const land = Object.values(unitTypes).filter(type => !type.naval);
      for (const ship of ["G", "T"]) {
        assert.deepEqual(land.filter(type => damage[type.code][ship] > 0).map(type => type.code), ["A"]);
      }
      assert.equal(unitTypes.A.range_min, 2);
      assert.equal(unitTypes.A.range_max, 2);
    }
    const result = game.act();
    const damage = enemy.hp - game.view.units.get(enemy.id).hp;
    assert.ok(damage > 0);
    assert.equal(result.label, "−" + damage + " HP");
    assert.equal(game.view.units.get(unit.id).hp, unit.hp);
  }
});
