"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { snapshot, report, summarize, highlights } = require("../web/turn-report.js");

const world = {
  index: ([q, r]) => 6 * r + q,
  unitTypes: { I: {name:"infantry"}, T: {name:"transport"}, S: {name:"scout"} },
  cities: [{q:2, r:1}, {q:4, r:3}],
};
const unit = (id, seat, code, q, hp = 100, carrier = 0, food = 2) =>
  [id, seat, code, q, 0, hp, 2, 0, 0, 0, 0, food, carrier];

test("only the seat's own units, visible contacts and turn notices enter a report", () => {
  const own = unit(1, 2, "S", 1), boat = unit(2, 1, "T", 2);
  const board = {units:[own, boat, unit(3, 1, "I", 2, 90, 2), unit(4, 1, "I", 3)], vis:"023100"};
  const before = snapshot(world, 2, board);
  assert.deepEqual(before, {own:[own], visible:[[2,1,"T",2,0]]});
  const after = snapshot(world, 2, {...board, vis:"021100"});
  const data = report(before, after, ["TURN 1", "LOG CITY 0 2 1", "UNIT 1", "END"]);
  assert.deepEqual(data.logs, [["CITY","0","2","1"]]);
  const {events, tally} = summarize(world, 2, data);
  assert.deepEqual(events.map(e => [e.result, e.at]), [["Lost",[2,1]], ["Out of sight",[2,0]]]);
  assert.deepEqual(tally.filter(t => t[1]), [["city lost",1,true]]);
  assert.deepEqual(summarize(world, 2, report(before, before, [])).events, []);
});

test("combat separates damage, retaliation, transport casualties and start-of-turn hunger", () => {
  const before = {own: [unit(1,1,"I",2), unit(2,1,"T",3), unit(3,1,"S",3,75,2)], visible:[[4,2,"S",1,0]]};
  const after = {own: [unit(1,1,"I",2,50,0,0)], visible:[]};
  const data = report(before, after, [
    "LOG HIT 4 S 1 0 1 80 0", "LOG HIT 5 I 1 1 1 60 20", "LOG HIT 6 I 2 1 2 0 35",
  ]);
  const {events, tally} = summarize({...world, supply:true}, 1, data);
  assert.deepEqual(events.map(e => e.result), ["−20 HP", "−20 HP", "Destroyed", "−10 HP", "Lost at sea"]);
  assert.ok(events[0].retaliation);
  assert.deepEqual(events[0].from, [1,0]);
  assert.deepEqual(events[0].at, [2,0]);
  assert.deepEqual(tally.filter(t => t[1]), [
    ["units lost",2,true], ["enemy lost",1,false], ["attacks",3,true], ["damage",140,true],
  ]);
  assert.ok(!events.some(e => e.kind === "gone"));
});

test("movement marks only visible positions, and never invents a route through fog", () => {
  const before = {own:[], visible:[[3,2,"S",0,0], [4,2,"I",1,0], [5,2,"I",2,0]]};
  const after = {own:[], visible:[[3,2,"S",5,0], [4,2,"I",1,0], [6,2,"I",3,0]]};
  const {events} = summarize(world, 1, report(before, after, ["LOG CITY 1 0 2"]));
  assert.deepEqual(events.map(e => [e.result, e.at]), [
    ["Captured",[4,3]], ["Moved",[5,0]], ["Spotted",[3,0]], ["Out of sight",[2,0]],
  ]);
  assert.ok(events.every(e => !e.from));
  assert.deepEqual(summarize(world, 1, report(undefined, after, [])).events, []);
});

test("automatic highlights prioritize combat and captures without shortening the full report", () => {
  const sightings = Array.from({length:18}, (_,i) => ({kind:"sight", at:[i,0]}));
  const important = [{kind:"hit",at:[0,0]}, {kind:"hit",lost:true,at:[1,0]}, {kind:"capture",at:[21,0]}];
  const full = [...sightings, ...important, ...sightings], quick = highlights(full);
  assert.equal(quick.length,10);
  assert.deepEqual(quick.slice(0,3), [important[1], important[2], important[0]]);
  assert.equal(full.length,39);
});
