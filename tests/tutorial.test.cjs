// Run after scripts/build_web.py. Use the same scripts and wasm as tutorial.html.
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
  const { lessons, trainer } = vm.runInContext("BitbathLessons", ctx);
  const begin = trainer(engine);
  return id => begin(lessons.find(lesson => lesson.id === id));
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
