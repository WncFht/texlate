import { assert } from "chai";
import { config } from "../package.json";
import hooks from "../src/hooks";
import { registerMenus, unregisterMenus } from "../src/modules/menu";
import { CancelSource } from "../src/utils/misc";

describe("multi-window lifecycle & shutdown teardown", function () {
  const g = globalThis as unknown as Record<string, unknown>;
  let origAddon: unknown;
  let origZtoolkit: unknown;
  let origMenuManager: unknown;
  let origInstance: unknown;

  beforeEach(function () {
    origAddon = g.addon;
    origZtoolkit = g.ztoolkit;
    const z = Zotero as unknown as Record<string, unknown>;
    origMenuManager = z.MenuManager;
    origInstance = z[config.addonInstance];
  });

  afterEach(function () {
    unregisterMenus();
    g.addon = origAddon;
    g.ztoolkit = origZtoolkit;
    const z = Zotero as unknown as Record<string, unknown>;
    z.MenuManager = origMenuManager;
    if (origInstance === undefined) delete z[config.addonInstance];
    else z[config.addonInstance] = origInstance;
  });

  it("onMainWindowLoad preserves ztoolkit; onMainWindowUnload does NOT tear down; onShutdown unregisters menus & aborts cancel", async function () {
    const registeredMenus: string[] = [];
    const unregisteredMenus: string[] = [];
    let ztoolkitUnregisterCalls = 0;

    const fakeZtoolkit = {
      unregisterAll: () => {
        ztoolkitUnregisterCalls += 1;
      },
      log: () => {},
    };
    const cancel = new CancelSource();
    const fakeAddon = {
      data: {
        alive: true,
        cancel,
        config,
        env: "development" as const,
        initialized: true,
        ztoolkit: fakeZtoolkit,
      },
    };
    g.addon = fakeAddon;
    g.ztoolkit = fakeZtoolkit;

    const z = Zotero as unknown as Record<string, unknown>;
    z[config.addonInstance] = fakeAddon;
    z.MenuManager = {
      registerMenu: (opts: { menuID: string }) => {
        registeredMenus.push(opts.menuID);
        return true;
      },
      unregisterMenu: (id: string) => {
        unregisteredMenus.push(id);
        return true;
      },
    };

    const insertedFtl: string[] = [];
    const fakeWin = {
      MozXULElement: {
        insertFTLIfNeeded: (f: string) => insertedFtl.push(f),
      },
    } as unknown as _ZoteroTypes.MainWindow;

    registerMenus();
    await hooks.onMainWindowLoad(fakeWin);
    await hooks.onMainWindowLoad(fakeWin);

    // Single ztoolkit instance preserved across multiple windows; menu registered once.
    assert.strictEqual(fakeAddon.data.ztoolkit, fakeZtoolkit);
    assert.deepEqual(registeredMenus, [`${config.addonRef}-itemmenu`]);
    assert.strictEqual(insertedFtl.length, 2);

    // Closing one window MUST NOT unregister ztoolkit or menus or abort cancel.
    await hooks.onMainWindowUnload(fakeWin as unknown as Window);
    assert.strictEqual(ztoolkitUnregisterCalls, 0);
    assert.deepEqual(unregisteredMenus, []);
    assert.isFalse(cancel.aborted);

    // Full shutdown tears down everything cleanly.
    hooks.onShutdown();
    assert.isFalse(fakeAddon.data.alive);
    assert.isTrue(cancel.aborted);
    assert.deepEqual(unregisteredMenus, [`${config.addonRef}-itemmenu`]);
    assert.strictEqual(ztoolkitUnregisterCalls, 1);
    assert.isUndefined(z[config.addonInstance]);
  });

  it("menu onShowing falls back to Zotero.getActiveZoteroPane() when context.items is absent", function () {
    const z = Zotero as unknown as Record<string, unknown>;
    const origPane = z.getActiveZoteroPane;
    let capturedOnShowing:
      | ((ev: unknown, ctx: { setVisible(v: boolean): void }) => void)
      | undefined;

    z.MenuManager = {
      registerMenu: (opts: {
        menus: Array<{
          onShowing?: (
            ev: unknown,
            ctx: { setVisible(v: boolean): void },
          ) => void;
        }>;
      }) => {
        capturedOnShowing = opts.menus[0].onShowing;
        return true;
      },
      unregisterMenu: () => true,
    };
    try {
      registerMenus();
      assert.isFunction(capturedOnShowing);

      // Active pane with an arXiv item → submenu visible.
      z.getActiveZoteroPane = () => ({
        getSelectedItems: () => [
          {
            isRegularItem: () => true,
            getField: (f: string) =>
              f === "DOI" ? "10.48550/arXiv.2401.12345" : "",
          },
        ],
      });
      let visible: boolean | undefined;
      capturedOnShowing!(null, {
        setVisible: (v) => {
          visible = v;
        },
      });
      assert.isTrue(visible);

      // Null active pane → safely hidden without throwing.
      z.getActiveZoteroPane = () => null;
      capturedOnShowing!(null, {
        setVisible: (v) => {
          visible = v;
        },
      });
      assert.isFalse(visible);
    } finally {
      z.getActiveZoteroPane = origPane;
    }
  });
});
