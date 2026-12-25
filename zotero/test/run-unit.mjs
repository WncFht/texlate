import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const testDir = path.join(root, "test");
const outDir = path.join(root, ".scaffold", "test-unit");

fs.rmSync(outDir, { recursive: true, force: true });
fs.mkdirSync(outDir, { recursive: true });

const testFiles = fs
  .readdirSync(testDir)
  .filter((f) => f.endsWith(".test.ts") && f !== "startup.test.ts")
  .sort()
  .map((f) => path.join(testDir, f));

// Write a minimal Node-only Zotero fallback shim loaded before tests so specs
// like prefs.test.ts (which read addon/prefs.js via Zotero.Plugins/File) run
// identically in Node Mocha and inside real Zotero.
const setupPath = path.join(outDir, "setup.mjs");
fs.writeFileSync(
  setupPath,
  `import fs from "node:fs/promises";
import path from "node:path";

const addonDir = ${JSON.stringify(path.join(root, "addon"))};
const prefStore = new Map();

if (typeof globalThis.Zotero === "undefined") {
  globalThis.Zotero = {
    isWin: false,
    locale: "en-US",
    Prefs: {
      get: (key) => prefStore.get(key),
      set: (key, val) => {
        prefStore.set(key, val);
      },
    },
    Plugins: {
      resolveURI: async (_addonID, relPath) => path.join(addonDir, relPath),
    },
    File: {
      getContentsFromURLAsync: async (uri) => fs.readFile(uri, "utf8"),
    },
  };
}
`,
);

await build({
  entryPoints: testFiles,
  outdir: outDir,
  outExtension: { ".js": ".mjs" },
  bundle: true,
  format: "esm",
  platform: "node",
  target: "node22",
  packages: "external",
  define: {
    __env__: '"development"',
  },
});

const builtTests = fs
  .readdirSync(outDir)
  .filter((f) => f.endsWith(".test.mjs"))
  .sort()
  .map((f) => path.join(outDir, f));

const mochaBin = path.join(root, "node_modules", ".bin", "mocha");
execFileSync(mochaBin, ["--require", setupPath, ...builtTests], {
  cwd: root,
  stdio: "inherit",
});
