// Run with node --test tests/bot-names.test.cjs.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// The script as a page loads it: it leaves BitbathBots behind.
const page = {};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "web", "bot-names.js"), "utf8"), page);
const { name, handName, description } = page.BitbathBots;
// The hyphen of GPT‑6, which doesn't break across lines.
const GPT = "GPT" + String.fromCharCode(0x2011);

test("agents get a distinct name, season and turn limits on the active Islets board", () => {
  const field = { season: "islets-3" };
  const row = { model: "gpt-6.3-astra", effort: "xhigh", provider: "codex", wins: 4, losses: 1, draws: 2 };
  const hand = { against: field.season, season: "islets-3-hand", rows: [{ ...row, player: "astra-hand" }] };
  const agent = { against: field.season, season: "islets-3-agent", limits: { seconds: 1800 },
    rows: [{ ...row, player: "agent-iris", agent: "iris" }] };
  const [manual, iris] = page.BitbathBots.modelPlayers(field, hand, agent);
  assert.equal(manual.kind, "hand");
  assert.equal(iris.name, "Iris · " + GPT + "6.3 Astra · xhigh · Codex");
  assert.equal(iris.id, "agent-iris");
  assert.equal(iris.kind, "agent");
  assert.equal(iris.games, 7);
  assert.equal(iris.season, "islets-3-agent");
  assert.equal(iris.limits.seconds, 1800);
  assert.equal(page.BitbathBots.modelPlayers({ season: "islets-4" }, hand, agent).length, 0);
  assert.equal(page.BitbathBots.modelPlayers(field, hand, null).length, 1);
});

test("a bot's id reads as a name", () => {
  assert.equal(name("gpt-6-3-astra-4h"), GPT + "6.3 Astra 4h");
  assert.equal(name("claude-opus-5-5"), "Claude Opus 5.5");
  assert.equal(name("trident"), "Trident");
});

test("the 1 Minute Code profiles credit their builders without attributing other bots", () => {
  const minute = require("../web/ranked-maps.js").board("islets", "minute").season;
  const profile = (id, kind = "code") => description({ id, kind }, minute);
  assert.match(profile("undertow"), /Claude Opus 5\.6.*neural network/);
  assert.equal(profile("undertow", "agent"), undefined);
  assert.match(profile("underflow"), /Undertow limited to 3 seconds/);
  assert.match(profile("ripple"), /Riptide limited to 3 seconds/);
  assert.equal(profile("ripple", "guest"), undefined);
  assert.match(profile("riptide"), /Riptide was made by Astra 6\.3/);
  assert.match(profile("deepwater"), /Neon/);
  assert.match(profile("fathom"), /Claude Opus 5\.5/);
  assert.equal(profile("riptide", "guest"), undefined);
  assert.equal(profile("unknown"), undefined);
  assert.equal(description({ id: "riptide", kind: "code" }, "islets-3"), undefined);
});

test("profiles distinguish same-named submissions and retain the bot's playing style", () => {
  const astra = { id: "gpt-6-astra", kind: "entry" };
  assert.match(description(astra, "islets-3"), /1 hour .*Codex/);
  assert.match(description(astra, "micro-5", {}, "Searches ahead."), /4 hours .*Codex\. Searches ahead\./);
  assert.equal(description(astra, "another-season"), undefined);
  const profiles = { trident: "Trident’s strategy and authors." };
  assert.equal(description({ id: "trident", kind: "reference" }, "islets-minute", profiles), profiles.trident);
});

test("a model that plays by hand is named for its model and its effort", () => {
  assert.equal(handName({ model: "gpt-6-luna", effort: "medium", provider: "openai" }), GPT + "6 Luna · medium");
  assert.equal(handName({ model: "openai/gpt-6-sol", effort: "low", provider: "openai" }), GPT + "6 Sol · low");
  assert.equal(handName({ model: "scripted", effort: null, provider: "scripted" }), "Scripted");
  // A row that doesn't say how the model is reached is one behind an API.
  assert.equal(handName({ model: "gpt-6-luna", effort: "medium" }), GPT + "6 Luna · medium");
});

test("one reached through a program on an account is another player, and its name says so", () => {
  assert.equal(handName({ model: "gpt-6-luna", effort: "high", provider: "codex", codex: ["0.177.4"] }),
    GPT + "6 Luna · high · Codex");
  assert.equal(handName({ model: "gpt-6.3-astra", effort: "xhigh", provider: "codex" }), GPT + "6.3 Astra · xhigh · Codex");
  assert.equal(handName({ model: "claude-opus-5-5", effort: "high", provider: "claude-code", "claude-code": ["2.1.325"] }),
    "Claude Opus 5.5 · high · Claude Code");
});
