import { assert } from "chai";
import {
  CancelledError,
  type FileEntry,
  type TexlateClient,
} from "../src/contracts";
import { getTexlateMark } from "../src/modules/attach";
import { awaitFiles, translateItem, translateItems } from "../src/modules/flow";
import { CancelSource } from "../src/utils/misc";

function fakeItem(id: number, fields: Record<string, string>) {
  const store = { ...fields };
  return {
    id,
    libraryID: 1,
    isRegularItem: () => true,
    getField: (name: string) => store[name] ?? "",
    setField: (name: string, val: string) => {
      store[name] = val;
    },
    getAttachments: () => [],
    saveTx: async () => {},
  } as unknown as Zotero.Item;
}

describe("flow regressions", function () {
  const g = globalThis as unknown as Record<string, unknown>;
  let origHttp: unknown;
  let origPrefs: unknown;
  let origAttachments: unknown;
  let origFile: unknown;
  let origIOUtils: unknown;
  let origPathUtils: unknown;
  let origZtoolkit: unknown;
  let origAddon: unknown;
  let toastShownCount = 0;

  function installEnv(
    prefOverrides: Record<string, unknown>,
    httpHandler: (
      method: string,
      url: string,
      opts?: Record<string, unknown>,
    ) => Promise<unknown>,
  ) {
    toastShownCount = 0;
    const z = Zotero as unknown as Record<string, unknown>;
    z.Prefs = {
      get: (key: string) => {
        const short = key.replace(/^extensions\.zotero\.texlate\./, "");
        return prefOverrides[short];
      },
      set: () => {},
    };
    z.HTTP = { request: httpHandler };
    z.Attachments = {
      importFromFile: async () => ({ id: 9001 }),
    };
    z.File = {
      getValidFileName: (s: string) => s,
      getContentsFromURLAsync: (
        origFile as { getContentsFromURLAsync?: unknown }
      )?.getContentsFromURLAsync,
    };
    g.PathUtils = {
      tempDir: "/tmp",
      join: (...parts: string[]) => parts.join("/"),
    };
    g.IOUtils = {
      write: async () => {},
      remove: async () => {},
    };
    class FakeProgressWindow {
      createLine() {}
      show() {
        toastShownCount += 1;
      }
    }
    g.ztoolkit = {
      ProgressWindow: FakeProgressWindow,
      log: () => {},
    };
    g.addon = {
      data: {
        alive: true,
        cancel: new CancelSource(),
      },
    };
  }

  beforeEach(function () {
    const z = Zotero as unknown as Record<string, unknown>;
    origHttp = z.HTTP;
    origPrefs = z.Prefs;
    origAttachments = z.Attachments;
    origFile = z.File;
    origIOUtils = g.IOUtils;
    origPathUtils = g.PathUtils;
    origZtoolkit = g.ztoolkit;
    origAddon = g.addon;
  });

  afterEach(function () {
    const z = Zotero as unknown as Record<string, unknown>;
    z.HTTP = origHttp;
    z.Prefs = origPrefs;
    z.Attachments = origAttachments;
    z.File = origFile;
    g.IOUtils = origIOUtils;
    g.PathUtils = origPathUtils;
    g.ztoolkit = origZtoolkit;
    g.addon = origAddon;
  });

  it("awaitFiles aborts immediately when CancelSource triggers during grace sleep", async function () {
    const cancel = new CancelSource();
    const client = {
      listFiles: async (): Promise<Record<string, FileEntry>> => ({}),
    } as unknown as TexlateClient;
    const t0 = Date.now();
    const p = awaitFiles(client, "t_abort", ["zh.pdf"], cancel.signal);
    setTimeout(() => cancel.abort(), 10);
    let caught: unknown;
    try {
      await p;
    } catch (e) {
      caught = e;
    }
    assert.instanceOf(caught, CancelledError);
    assert.isBelow(Date.now() - t0, 1000);
  });

  it("withholds texlate Extra mark when one of two requested attachments fails to download", async function () {
    const pdfBytes = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31]);
    installEnv(
      {
        serverUrl: "http://127.0.0.1:8765",
        attachZhPdf: true,
        attachEnPdf: true,
        pollIntervalMs: 1,
        pollTimeoutMs: 5000,
        autoStart: false,
      },
      async (_method, url) => {
        if (url.endsWith("/api/health")) {
          return {
            status: 200,
            responseText: JSON.stringify({ ok: true, db: true }),
          };
        }
        if (url.includes("/translate")) {
          return {
            status: 202,
            responseText: JSON.stringify({
              task_id: "t_partial1",
              status: "queued",
              events_url: "/api/task/t_partial1",
            }),
          };
        }
        if (url.endsWith("/api/task/t_partial1")) {
          return {
            status: 200,
            responseText: JSON.stringify({
              task_id: "t_partial1",
              kind: "arxiv",
              status: "done",
              progress: 100,
              message: "done",
              created_at: 0,
              updated_at: 0,
              counters: {},
            }),
          };
        }
        if (url.endsWith("/api/files/t_partial1")) {
          return {
            status: 200,
            responseText: JSON.stringify({
              artifacts: {
                zh_pdf: {
                  bytes: pdfBytes.length,
                  sha256: null,
                  created_at: 0,
                  url: "/api/files/t_partial1/zh.pdf",
                },
                en_pdf: {
                  bytes: 100,
                  sha256: null,
                  created_at: 0,
                  url: "/api/files/t_partial1/en.pdf",
                },
              },
            }),
          };
        }
        if (url.endsWith("/zh.pdf")) {
          return { status: 200, response: pdfBytes.buffer };
        }
        if (url.endsWith("/en.pdf")) {
          return {
            status: 500,
            response: new TextEncoder().encode("boom").buffer,
          };
        }
        throw new Error(`unexpected URL ${url}`);
      },
    );

    const item = fakeItem(101, {
      title: "Partial Fail Paper",
      DOI: "10.48550/arXiv.2401.00001",
    });
    const res = await translateItem(item);
    assert.isTrue(res.ok);
    assert.strictEqual(res.attach?.attached.length, 1);
    assert.strictEqual(res.attach?.failed.length, 1);
    assert.isNull(
      getTexlateMark(item),
      "mark must be withheld when any kind failed so retry stays possible",
    );
  });

  it("narrows HTTP 400 invalid-arxiv-id attribution instead of misattributing other 400s", async function () {
    const make400Env = (body: Record<string, string>) =>
      installEnv(
        {
          serverUrl: "http://127.0.0.1:8765",
          pollIntervalMs: 1,
          pollTimeoutMs: 5000,
          autoStart: false,
        },
        async (_method, url) => {
          if (url.endsWith("/api/health")) {
            return {
              status: 200,
              responseText: JSON.stringify({ ok: true, db: true }),
            };
          }
          return { status: 400, responseText: JSON.stringify(body) };
        },
      );

    make400Env({ code: "invalid_arxiv_id", detail: "bad id" });
    const resInvalid = await translateItem(
      fakeItem(201, { DOI: "10.48550/arXiv.2401.00002" }),
    );
    assert.isFalse(resInvalid.ok);
    assert.strictEqual(resInvalid.error, "invalid-arxiv-id: bad id");

    make400Env({ code: "bad_option", detail: "unsupported engine" });
    const resOther = await translateItem(
      fakeItem(202, { DOI: "10.48550/arXiv.2401.00003" }),
    );
    assert.isFalse(resOther.ok);
    assert.strictEqual(resOther.error, "api-error-400: unsupported engine");
  });

  it("translateItem catches CancelledError cleanly without popping toast; translateItems breaks cleanly", async function () {
    const cancel = new CancelSource();
    let createCalls = 0;
    installEnv(
      {
        serverUrl: "http://127.0.0.1:8765",
        pollIntervalMs: 60_000,
        pollTimeoutMs: 10_800_000,
        batchDelayMs: 60_000,
        autoStart: false,
      },
      async (_method, url) => {
        if (url.endsWith("/api/health")) {
          return {
            status: 200,
            responseText: JSON.stringify({ ok: true, db: true }),
          };
        }
        if (url.includes("/translate")) {
          createCalls += 1;
          return {
            status: 202,
            responseText: JSON.stringify({
              task_id: "t_cancel1",
              status: "queued",
              events_url: "/api/task/t_cancel1",
            }),
          };
        }
        return {
          status: 200,
          responseText: JSON.stringify({
            task_id: "t_cancel1",
            kind: "arxiv",
            status: "translating",
            progress: 10,
            message: "working",
            created_at: 0,
            updated_at: 0,
            counters: {},
          }),
        };
      },
    );

    const items = [
      fakeItem(301, { DOI: "10.48550/arXiv.2401.00004" }),
      fakeItem(302, { DOI: "10.48550/arXiv.2401.00005" }),
    ];
    const t0 = Date.now();
    const p = translateItems(items, cancel.signal);
    setTimeout(() => cancel.abort(), 15);
    const results = await p;
    assert.isBelow(Date.now() - t0, 1000);
    assert.strictEqual(createCalls, 1);
    assert.strictEqual(results.length, 1);
    assert.strictEqual(results[0].error, "cancelled");
    assert.strictEqual(
      toastShownCount,
      0,
      "cancellation must not pop an error toast",
    );
  });
});
