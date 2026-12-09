import { build } from "esbuild";
import { copyFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

const root = fileURLToPath(new URL("../", import.meta.url));
const dest = resolve(root, "dist/server");
mkdirSync(dest, { recursive: true });
copyFileSync(resolve(root, "target/wasm32-unknown-unknown/release/bitbath_wasm.wasm"), resolve(dest, "engine.wasm"));
await build({ absWorkingDir: root, entryPoints: ["site/entry.mjs"], outfile: resolve(dest, "index.js"),
  bundle: true, format: "esm", platform: "browser", target: "es2022", external: ["./engine.wasm"],
  loader: { ".toml": "text" } });
