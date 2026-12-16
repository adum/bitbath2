// Run with node --test tests/bot-names.test.cjs.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// The script as a page loads it: it leaves BitbathBots behind.
const page = {};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "web", "bot-names.js"), "utf8"), page);
const { name, handName } = page.BitbathBots;
// The hyphen of GPT‑6, which doesn't break across lines.
const GPT = "GPT" + String.fromCharCode(0x2011);

test("a bot's id reads as a name", () => {
  assert.equal(name("gpt-6-3-astra-4h"), GPT + "6.3 Astra 4h");
  assert.equal(name("claude-opus-5-5"), "Claude Opus 5.5");
  assert.equal(name("trident"), "Trident");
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
