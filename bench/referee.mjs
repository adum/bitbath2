// The PC's copy of the game engine, for `python benchmark.py host` (bench/host.py).
// While a hosted bot plays its turn, this keeps the game as the site has it, so
// the bot gets each order's reply at once instead of over the network. The site
// plays the same orders again when the turn is sent, and what it keeps counts.
//
//   node bench/referee.mjs <engine.wasm>
//
// It reads one JSON command a line and answers each with one JSON line:
//   {"load": {"setup": [...], "checkpoint": "..."}}  the game, as the site sent it
//   {"init": <player>}                                that player's init message
//   {"turn": [<time ms>, <bank ms>]}                  the turn message, with that clock
//   {"order": "<line>"}                               an order's reply lines
// Answers are {"ok": true}, {"lines": [...]} or {"error": "..."}.
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import Engine from "../web/engine.js";

const compiled = new WebAssembly.Module(readFileSync(process.argv[2]));
let engine = null;
const answer = value => process.stdout.write(JSON.stringify(value) + "\n");

for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
  if (!line.trim()) continue;
  try {
    const command = JSON.parse(line);
    if (command.load) {
      engine = new Engine(new WebAssembly.Instance(compiled).exports);
      engine.load(command.load.setup.join("\n"), "");
      engine.call("bb_restore", command.load.checkpoint);
      answer({ ok: true });
    } else if (!engine) {
      answer({ error: "no game is loaded" });
    } else if (command.init !== undefined) {
      answer({ lines: engine.initMessage(command.init) });
    } else if (command.turn) {
      answer({ lines: engine.turnMessage(command.turn[0], command.turn[1]) });
    } else if (command.order !== undefined) {
      answer({ lines: engine.push("O " + command.order) });
    } else {
      answer({ error: "unknown command" });
    }
  } catch (error) {
    answer({ error: String(error?.message ?? error) });
  }
}
