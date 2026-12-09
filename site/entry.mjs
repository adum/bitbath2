import compiledEngine from "./engine.wasm";
import Engine from "../web/engine.js";
import bots from "../web/bots.js";
import islets from "../configs/islets.toml";
import micro from "../configs/micro.toml";
import worker from "./worker.mjs";

const runtime = { engine: () => new Engine(new WebAssembly.Instance(compiledEngine).exports),
  configs: { islets, micro }, bots };
export default { fetch(request, env) { return worker.fetch(request, { ...env, runtime }); } };
