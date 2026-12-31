import { assert } from "chai";
import { config } from "../package.json";
import type { TexlatePrefs } from "../src/contracts";
import {
  formatHealthStatus,
  initPrefsPane,
  loadPrefs,
  panePrefs,
} from "../src/modules/prefs";

/**
 * addon/prefs.js ⇆ prefs.ts prefsFrom fallback parity.
 * Zotero loads prefs.js pre-bundle so the defaults are duplicated by hand
 * (SYNC comments in both files); this spec is the drift gate.
 * The TS side is exercised for real: stubbing Zotero.Prefs.get to return
 * undefined makes loadPrefs() take every fallback, equivalent to
 * prefsFrom({}) — which is not exported.
 */

// pref("key", <literal>) — literals are string/number/boolean, all valid JSON.
// The build rewrites keys to `pref("prefsPrefix.key", …)`, and resolveURI in
// the test runner lands on the BUILT prefs.js — so accept the dotted form and
// strip the prefix back off (bare source form also matches).
const PREF_RX = /pref\("([\w.]+)",\s*([^;]+?)\s*\);/g;

/** Projection from a pref() key to where its default lands in TexlatePrefs. */
const PREF_TO_FIELD: Record<string, (p: TexlatePrefs) => unknown> = {
  serverUrl: (p) => p.serverUrl,
  apiKey: (p) => p.apiKey,
  attachZhPdf: (p) => p.attachKinds.includes("zh.pdf"),
  attachEnPdf: (p) => p.attachKinds.includes("en.pdf"),
  batchDelayMs: (p) => p.batchDelayMs,
  pollIntervalMs: (p) => p.pollIntervalMs,
  pollTimeoutMs: (p) => p.pollTimeoutMs,
  autoStart: (p) => p.autoStart,
  bootstrapDataDir: (p) => p.bootstrapDataDir,
};

async function readPrefsJs(): Promise<Record<string, unknown>> {
  const uri = await Zotero.Plugins.resolveURI(config.addonID, "prefs.js");
  const text = await Zotero.File.getContentsFromURLAsync(uri);
  const out: Record<string, unknown> = {};
  const prefix = `${config.prefsPrefix}.`;
  for (const m of text.matchAll(PREF_RX))
    out[m[1].startsWith(prefix) ? m[1].slice(prefix.length) : m[1]] =
      JSON.parse(m[2]);
  return out;
}

/** loadPrefs() with the pref store blanked → prefsFrom sees only fallbacks. */
function loadPrefsBlank(): TexlatePrefs {
  // Zotero.Prefs.get is a namespace function — direct assignment trips
  // TS2630, so patch through a mutable view of the namespace object.
  const prefs = Zotero.Prefs as unknown as { get: unknown };
  const origGet = prefs.get;
  prefs.get = () => undefined;
  try {
    return loadPrefs();
  } finally {
    prefs.get = origGet;
  }
}

interface FakeEl {
  value: string;
  checked: boolean;
  disabled: boolean;
  textContent: string;
  listeners: Record<string, Array<() => void>>;
  addEventListener(ev: string, fn: () => void): void;
  click(): void;
}

function makeFakeDoc(opts: { closed?: boolean } = {}) {
  const els = new Map<string, FakeEl>();
  const make = (id: string, init: Partial<FakeEl> = {}): FakeEl => {
    const el: FakeEl = {
      value: "",
      checked: false,
      disabled: false,
      textContent: "",
      listeners: {},
      addEventListener(ev, fn) {
        (this.listeners[ev] ??= []).push(fn);
      },
      click() {
        for (const fn of this.listeners.click ?? []) fn();
      },
      ...init,
    };
    els.set(id, el);
    return el;
  };
  const win = { closed: opts.closed ?? false };
  const doc = {
    defaultView: win,
    getElementById: (id: string) => els.get(id) ?? null,
  } as unknown as Document;
  return { doc, win, els, make };
}

describe("prefs", function () {
  describe("defaults parity (addon/prefs.js vs prefs.ts fallbacks)", function () {
    it("pref() keys match the TS fallback field set", async function () {
      const jsDefaults = await readPrefsJs();
      assert.sameMembers(Object.keys(jsDefaults), Object.keys(PREF_TO_FIELD));
    });

    it("every pref() literal equals its TS fallback", async function () {
      const jsDefaults = await readPrefsJs();
      const tsDefaults = loadPrefsBlank();
      for (const [key, value] of Object.entries(jsDefaults)) {
        const project = PREF_TO_FIELD[key];
        if (!project) assert.fail(`unmapped pref key "${key}"`);
        assert.strictEqual(project(tsDefaults), value, key);
      }
    });
  });

  describe("pane regressions", function () {
    it("panePrefs preserves bootstrapDataDir from Zotero.Prefs", function () {
      const prefs = Zotero.Prefs as unknown as { get: unknown };
      const origGet = prefs.get;
      prefs.get = (k: string) =>
        k.endsWith(".bootstrapDataDir") ? "/tmp/custom-data-dir" : undefined;
      try {
        const { doc, make } = makeFakeDoc();
        make("texlate-serverUrl", { value: "http://127.0.0.1:9999/" });
        const out = panePrefs(doc);
        assert.strictEqual(out.serverUrl, "http://127.0.0.1:9999");
        assert.strictEqual(out.bootstrapDataDir, "/tmp/custom-data-dir");
      } finally {
        prefs.get = origGet;
      }
    });

    it("initPrefsPane locks all 3 buttons while async check is in flight and guards closed doc", async function () {
      const z = Zotero as unknown as {
        HTTP?: { request: unknown };
      };
      const origHttp = z.HTTP;
      let resolveReq!: (v: unknown) => void;
      let reqCount = 0;
      z.HTTP = {
        request: () => {
          reqCount += 1;
          return new Promise((r) => {
            resolveReq = r;
          });
        },
      };
      try {
        const { doc, win, make } = makeFakeDoc();
        const checkBtn = make("texlate-check");
        const endpointBtn = make("texlate-check-endpoint");
        const startBtn = make("texlate-start");
        const status = make("texlate-health-status");
        initPrefsPane(doc);

        checkBtn.click();
        // Second click while busy must be ignored.
        endpointBtn.click();
        assert.strictEqual(reqCount, 1);
        assert.isTrue(checkBtn.disabled);
        assert.isTrue(endpointBtn.disabled);
        assert.isTrue(startBtn.disabled);

        // Simulate user closing the preferences window before the request settles.
        win.closed = true;
        const beforeCloseText = status.textContent;
        resolveReq({
          status: 200,
          responseText: JSON.stringify({ ok: true, db: true }),
        });
        await new Promise((r) => setTimeout(r, 10));
        // Closed-doc guard prevents post-close DOM mutation.
        assert.strictEqual(status.textContent, beforeCloseText);
      } finally {
        z.HTTP = origHttp;
      }
    });

    it("disables start and autoStart for non-loopback URLs and blocks remote startServer", async function () {
      const g = globalThis as unknown as Record<string, unknown>;
      const origAddon = g.addon;
      const origChromeUtils = g.ChromeUtils;
      let spawnCalled = false;
      g.ChromeUtils = {
        importESModule: () => ({
          Subprocess: {
            call: async () => {
              spawnCalled = true;
              return { wait: async () => ({ exitCode: 0 }) };
            },
            pathSearch: async () => "/usr/bin/uvx",
          },
        }),
      };
      g.addon = {
        data: {
          locale: {
            current: {
              formatMessagesSync: (
                msgs: Array<{ id: string; args?: Record<string, unknown> }>,
              ) =>
                msgs.map((m) => ({
                  value: `${m.id}:${JSON.stringify(m.args ?? {})}`,
                })),
            },
          },
        },
      };
      const prefsStore = Zotero.Prefs as unknown as {
        get: unknown;
        set: unknown;
      };
      const origGet = prefsStore.get;
      const origSet = prefsStore.set;
      prefsStore.get = (k: string) =>
        k.endsWith(".serverUrl")
          ? "https://texlate.tail1234.ts.net"
          : undefined;
      prefsStore.set = () => {};
      try {
        const { doc, make } = makeFakeDoc();
        const urlInput = make("texlate-serverUrl");
        const autoStart = make("texlate-autoStart");
        const startBtn = make("texlate-start");
        const status = make("texlate-health-status");
        make("texlate-check");
        make("texlate-check-endpoint");

        initPrefsPane(doc);

        assert.isTrue(autoStart.disabled);
        assert.isTrue(startBtn.disabled);

        // Even if clicked programmatically, startServer must guard non-loopback URLs.
        startBtn.click();
        await new Promise((r) => setTimeout(r, 10));
        assert.isFalse(spawnCalled);
        assert.include(
          status.textContent,
          "texlate-prefs-start-remote-disabled",
        );

        // Switching back to localhost dynamically re-enables both controls.
        urlInput.value = "http://127.0.0.1:8765";
        for (const fn of urlInput.listeners.input ?? []) fn();
        assert.isFalse(autoStart.disabled);
        assert.isFalse(startBtn.disabled);

        // Switching back to a remote host disables them again.
        urlInput.value = "https://example.com:8765";
        for (const fn of urlInput.listeners.change ?? []) fn();
        assert.isTrue(autoStart.disabled);
        assert.isTrue(startBtn.disabled);
      } finally {
        prefsStore.get = origGet;
        prefsStore.set = origSet;
        g.addon = origAddon;
        g.ChromeUtils = origChromeUtils;
      }
    });

    it("formats remote ServerHealthResponse with queue_depth instead of unknown", function () {
      const g = globalThis as unknown as Record<string, unknown>;
      const origAddon = g.addon;
      g.addon = {
        data: {
          locale: {
            current: {
              formatMessagesSync: (
                msgs: Array<{ id: string; args?: Record<string, unknown> }>,
              ) =>
                msgs.map((m) => ({
                  value: `${m.id}:${JSON.stringify(m.args ?? {})}`,
                })),
            },
          },
        },
      };
      try {
        const remote = formatHealthStatus({
          ok: true,
          db: true,
          mode: "server",
          queue_depth: 3,
        });
        assert.strictEqual(
          remote,
          'texlate-prefs-health-ok-remote:{"queue":3}',
        );
        const local = formatHealthStatus({
          ok: true,
          db: true,
          version: "1.2.3",
          compilers: {},
        } as never);
        assert.strictEqual(
          local,
          'texlate-prefs-health-ok:{"version":"1.2.3"}',
        );
      } finally {
        g.addon = origAddon;
      }
    });
  });
});
