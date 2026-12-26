import { assert } from "chai";
import {
  BootstrapError,
  CancelledError,
  type TexlatePrefs,
} from "../src/contracts";
import {
  ensureServer,
  extractArchive,
  isLoopbackUrl,
  serverArgs,
} from "../src/modules/bootstrap";
import { CancelSource } from "../src/utils/misc";

function prefs(over: Partial<TexlatePrefs> = {}): TexlatePrefs {
  return {
    serverUrl: "http://127.0.0.1:8765",
    apiKey: "",
    attachKinds: ["zh.pdf"],
    batchDelayMs: 0,
    pollIntervalMs: 10,
    pollTimeoutMs: 5000,
    autoStart: true,
    bootstrapDataDir: "",
    ...over,
  };
}

describe("bootstrap regressions", function () {
  const g = globalThis as unknown as Record<string, unknown>;
  let origChromeUtils: unknown;
  let origServices: unknown;
  let origCi: unknown;
  let origPathUtils: unknown;
  let origIOUtils: unknown;
  let origIsWin: boolean;
  let origUtilities: unknown;
  let origHttp: unknown;

  beforeEach(function () {
    const z = Zotero as unknown as Record<string, unknown>;
    origChromeUtils = g.ChromeUtils;
    origServices = g.Services;
    origCi = g.Ci;
    origPathUtils = g.PathUtils;
    origIOUtils = g.IOUtils;
    origIsWin = Zotero.isWin;
    origUtilities = z.Utilities;
    origHttp = z.HTTP;
  });

  afterEach(function () {
    const z = Zotero as unknown as Record<string, unknown>;
    g.ChromeUtils = origChromeUtils;
    g.Services = origServices;
    g.Ci = origCi;
    g.PathUtils = origPathUtils;
    g.IOUtils = origIOUtils;
    z.isWin = origIsWin;
    z.Utilities = origUtilities;
    z.HTTP = origHttp;
  });

  it("extractArchive uses -xf for Windows/.zip, -xzf for unix .tar.gz, and NEVER passes stderr: pipe", async function () {
    const calls: Array<Record<string, unknown>> = [];
    g.ChromeUtils = {
      importESModule: () => ({
        Subprocess: {
          call: async (opts: Record<string, unknown>) => {
            calls.push(opts);
            return { wait: async () => ({ exitCode: 0 }) };
          },
          pathSearch: async () => "/usr/bin/tar",
        },
      }),
    };

    const z = Zotero as unknown as Record<string, unknown>;
    z.isWin = true;
    await extractArchive(
      "C:\\Windows\\System32\\tar.exe",
      "C:\\tmp\\uv.zip",
      "C:\\bin",
    );
    assert.deepEqual(calls[0].arguments, [
      "-xf",
      "C:\\tmp\\uv.zip",
      "-C",
      "C:\\bin",
    ]);
    assert.isUndefined(calls[0].stderr);

    // Even on Unix, a .zip archive gets -xf without -z.
    z.isWin = false;
    await extractArchive("/usr/bin/tar", "/tmp/uv.zip", "/tmp/bin");
    assert.deepEqual(calls[1].arguments, [
      "-xf",
      "/tmp/uv.zip",
      "-C",
      "/tmp/bin",
    ]);
    assert.isUndefined(calls[1].stderr);

    // Unix .tar.gz gets -xzf and still no stderr: pipe.
    await extractArchive("/usr/bin/tar", "/tmp/uv.tar.gz", "/tmp/bin");
    assert.deepEqual(calls[2].arguments, [
      "-xzf",
      "/tmp/uv.tar.gz",
      "-C",
      "/tmp/bin",
    ]);
    assert.isUndefined(calls[2].stderr);
  });

  it("serverArgs maps implicit http→80, https→443, explicit port kept, malformed→8765", function () {
    assert.deepEqual(serverArgs("http://127.0.0.1", ""), {
      host: "127.0.0.1",
      port: "80",
      dataDir: "",
    });
    assert.deepEqual(serverArgs("https://localhost", "/data"), {
      host: "localhost",
      port: "443",
      dataDir: "/data",
    });
    assert.deepEqual(serverArgs("http://[::1]:9000", ""), {
      host: "::1",
      port: "9000",
      dataDir: "",
    });
    assert.deepEqual(serverArgs("not a url", ""), {
      host: "127.0.0.1",
      port: "8765",
      dataDir: "",
    });
  });

  it("ensureServer keys inflight by serverUrl+dataDir, broadcasts onPhase to all listeners, and aborts cleanly", async function () {
    this.timeout(5000);
    const z = Zotero as unknown as Record<string, unknown>;
    z.isWin = false;
    g.Ci = { nsIFile: {} };
    g.Services = {
      dirsvc: { get: () => ({ path: "/home/test" }) },
    };
    g.PathUtils = {
      join: (...p: string[]) => p.join("/"),
      parent: (p: string) => p.slice(0, p.lastIndexOf("/")),
    };
    g.IOUtils = {
      exists: async (p: string) => p.endsWith("/uvx"),
      makeDirectory: async () => {},
    };
    z.Utilities = {
      Internal: {
        exec: async () => true,
      },
    };

    let spawnCalls = 0;
    g.ChromeUtils = {
      importESModule: () => ({
        Subprocess: {
          call: async () => {
            spawnCalls += 1;
            return { wait: async () => ({ exitCode: 0 }) };
          },
          pathSearch: async () => "/usr/bin/uvx",
        },
      }),
    };

    let healthCalls = 0;
    z.HTTP = {
      request: async (_m: string, url: string) => {
        if (url.startsWith("http://127.0.0.1:18765")) {
          healthCalls += 1;
          // First two probes (one for p1, one for p2) return down so both enter
          // sleep(HEALTH_POLL_MS); third probe succeeds after p1 wakes up.
          if (healthCalls <= 2) {
            return { status: 0, responseText: "" };
          }
          return {
            status: 200,
            responseText: JSON.stringify({ ok: true, db: true }),
          };
        }
        return { status: 0, responseText: "" };
      },
    };

    const p1 = prefs({
      serverUrl: "http://127.0.0.1:18765",
      bootstrapDataDir: "/tmp/dirA",
    });
    const p2 = prefs({
      serverUrl: "http://127.0.0.1:18765",
      bootstrapDataDir: "/tmp/dirB",
    });

    const phasesA: string[] = [];
    const phasesB: string[] = [];
    const cancelOther = new CancelSource();

    // Two callers on p1 share one spawn; a third caller on p2 (different dataDir)
    // starts its own entry which we cancel immediately while sleeping.
    const w1 = ensureServer(p1, (msg) => phasesA.push(msg));
    const w2 = ensureServer(p1, (msg) => phasesB.push(msg));
    const wOther = ensureServer(p2, undefined, cancelOther.signal);
    setTimeout(() => cancelOther.abort(), 20);

    let otherErr: unknown;
    try {
      await wOther;
    } catch (e) {
      otherErr = e;
    }
    assert.instanceOf(otherErr, CancelledError);

    await Promise.all([w1, w2]);
    // 1 spawn for p1 (shared by w1 & w2) + 1 spawn for p2 (distinct dataDir) = 2
    assert.strictEqual(spawnCalls, 2);
    assert.isAtLeast(phasesA.length, 1);
    assert.deepEqual(
      phasesA,
      phasesB,
      "both concurrent callers must receive identical onPhase broadcasts",
    );
  });

  it("ensureServer deletes inflight entry synchronously before aborting when last waiter cancels", async function () {
    this.timeout(5000);
    const z = Zotero as unknown as Record<string, unknown>;
    z.isWin = false;
    g.Ci = { nsIFile: {} };
    g.Services = {
      dirsvc: { get: () => ({ path: "/home/test" }) },
    };
    g.PathUtils = {
      join: (...p: string[]) => p.join("/"),
      parent: (p: string) => p.slice(0, p.lastIndexOf("/")),
    };
    g.IOUtils = {
      exists: async (p: string) => p.endsWith("/uvx"),
      makeDirectory: async () => {},
    };
    z.Utilities = {
      Internal: {
        exec: async () => true,
      },
    };

    let spawnCalls = 0;
    g.ChromeUtils = {
      importESModule: () => ({
        Subprocess: {
          call: async () => {
            spawnCalls += 1;
            return { wait: async () => ({ exitCode: 0 }) };
          },
          pathSearch: async () => "/usr/bin/uvx",
        },
      }),
    };

    let healthCalls = 0;
    z.HTTP = {
      request: async () => {
        healthCalls += 1;
        // First attempt stays down so waiter 1 parks in sleep; second attempt succeeds immediately.
        if (healthCalls === 1) {
          return { status: 0, responseText: "" };
        }
        return {
          status: 200,
          responseText: JSON.stringify({ ok: true, db: true }),
        };
      },
    };

    const target = prefs({
      serverUrl: "http://127.0.0.1:18769",
      bootstrapDataDir: "/tmp/dir-sync-del",
    });

    const c1 = new CancelSource();
    const p1 = ensureServer(target, undefined, c1.signal);
    // Let first attempt enter health poll sleep
    await new Promise((r) => setTimeout(r, 30));

    // Abort last waiter, then IMMEDIATELY (synchronously, before microtasks flush) start a new caller.
    // Without synchronous inflight.delete(key), p2 would attach to the doomed aborted entry and reject!
    c1.abort();
    const p2 = ensureServer(target);

    let err1: unknown;
    try {
      await p1;
    } catch (e) {
      err1 = e;
    }
    assert.instanceOf(err1, CancelledError);

    await p2;
    assert.strictEqual(spawnCalls, 2);
  });

  it("fast-fails when spawnServer exits non-zero and includes bootstrap-server.log tail", async function () {
    const z = Zotero as unknown as Record<string, unknown>;
    z.isWin = false;
    g.Ci = { nsIFile: {} };
    g.Services = {
      dirsvc: { get: () => ({ path: "/home/test" }) },
    };
    g.PathUtils = {
      join: (...p: string[]) => p.join("/"),
      parent: (p: string) => p.slice(0, p.lastIndexOf("/")),
    };
    g.IOUtils = {
      exists: async (p: string) =>
        p.endsWith("/uvx") || p.endsWith("bootstrap-server.log"),
      makeDirectory: async () => {},
      readUTF8: async () => "line1\nAddress already in use\n",
    };
    z.Utilities = {
      Internal: {
        exec: async () => true,
      },
    };
    g.ChromeUtils = {
      importESModule: () => ({
        Subprocess: {
          call: async () => ({ wait: async () => ({ exitCode: 127 }) }),
          pathSearch: async () => "/usr/bin/uvx",
        },
      }),
    };
    let healthPolled = false;
    z.HTTP = {
      request: async () => {
        healthPolled = true;
        return { status: 0, responseText: "" };
      },
    };

    let caught: unknown;
    try {
      await ensureServer(
        prefs({
          serverUrl: "http://127.0.0.1:18771",
          bootstrapDataDir: "/tmp/dir-fast-fail",
        }),
      );
    } catch (e) {
      caught = e;
    }
    assert.instanceOf(caught, BootstrapError);
    assert.include((caught as BootstrapError).detail, "spawn exited 127");
    assert.include((caught as BootstrapError).detail, "Address already in use");
    assert.isFalse(
      healthPolled,
      "must not enter 300s health poll after non-zero spawn exit",
    );
  });

  it("isLoopbackUrl strictly validates IPv4 127.0.0.0/8 and rejects lookalikes", function () {
    assert.isTrue(isLoopbackUrl("http://127.0.0.1:8765"));
    assert.isTrue(isLoopbackUrl("http://127.255.255.254:8765"));
    assert.isTrue(isLoopbackUrl("http://localhost:8765"));
    assert.isTrue(isLoopbackUrl("http://[::1]:8765"));
    assert.isFalse(isLoopbackUrl("http://127.evil.com:8000"));
    assert.isFalse(isLoopbackUrl("http://127.999.0.1:8000"));
    assert.isFalse(isLoopbackUrl("https://example.com"));
    assert.isFalse(isLoopbackUrl("not a url"));
  });

  it("ensureServer fails fast for non-loopback URLs without spawning", async function () {
    let spawned = false;
    g.ChromeUtils = {
      importESModule: () => ({
        Subprocess: {
          call: async () => {
            spawned = true;
            return { wait: async () => ({ exitCode: 0 }) };
          },
          pathSearch: async () => "/usr/bin/uvx",
        },
      }),
    };
    let caught: unknown;
    try {
      await ensureServer(prefs({ serverUrl: "http://127.evil.com:8000" }));
    } catch (e) {
      caught = e;
    }
    assert.instanceOf(caught, BootstrapError);
    assert.include((caught as BootstrapError).detail, "non-loopback");
    assert.isFalse(spawned);
  });

  it("reports termination signal when exitCode is null and reads tail 64 KiB via IOUtils.stat+read", async function () {
    const z = Zotero as unknown as Record<string, unknown>;
    z.isWin = false;
    g.Ci = { nsIFile: {} };
    g.Services = {
      dirsvc: { get: () => ({ path: "/home/test" }) },
    };
    g.PathUtils = {
      join: (...p: string[]) => p.join("/"),
      parent: (p: string) => p.slice(0, p.lastIndexOf("/")),
    };
    let readOffset: number | undefined;
    g.IOUtils = {
      exists: async (p: string) =>
        p.endsWith("/uvx") || p.endsWith("bootstrap-server.log"),
      makeDirectory: async () => {},
      stat: async () => ({ size: 128 * 1024 }),
      read: async (
        _p: string,
        opts?: { offset?: number; maxBytes?: number },
      ) => {
        readOffset = opts?.offset;
        return new TextEncoder().encode("old\nkilled-by-oom\n");
      },
      readUTF8: async () => {
        throw new Error("should not read full large log");
      },
    };
    z.Utilities = {
      Internal: {
        exec: async () => true,
      },
    };
    g.ChromeUtils = {
      importESModule: () => ({
        Subprocess: {
          call: async () => ({
            wait: async () => ({ exitCode: null, signal: "SIGKILL" }),
          }),
          pathSearch: async () => "/usr/bin/uvx",
        },
      }),
    };

    let caught: unknown;
    try {
      await ensureServer(
        prefs({
          serverUrl: "http://127.0.0.1:18779",
          bootstrapDataDir: "/tmp/dir-sigkill",
        }),
      );
    } catch (e) {
      caught = e;
    }
    assert.instanceOf(caught, BootstrapError);
    assert.include((caught as BootstrapError).detail, "spawn exited SIGKILL");
    assert.include((caught as BootstrapError).detail, "killed-by-oom");
    assert.strictEqual(readOffset, 64 * 1024);
  });
});
