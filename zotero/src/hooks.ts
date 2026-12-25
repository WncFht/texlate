import { initLocale } from "./utils/locale";
import { registerMenus, unregisterMenus } from "./modules/menu";
import { initPrefsPane, registerPrefsPane } from "./modules/prefs";
import { installSelftest } from "./modules/selftest";
import { installBootstrap } from "./modules/bootstrap";
import { registerTaskPane } from "./modules/taskpane";

async function onStartup() {
  await Promise.all([
    Zotero.initializationPromise,
    Zotero.unlockPromise,
    Zotero.uiReadyPromise,
  ]);

  initLocale();

  installSelftest();
  installBootstrap();
  registerPrefsPane();
  registerTaskPane();
  registerMenus();

  await Promise.all(
    Zotero.getMainWindows().map((win) => onMainWindowLoad(win)),
  );

  // Mark initialized as true to confirm plugin loading status
  // outside of the plugin (e.g. scaffold testing process)
  addon.data.initialized = true;
}

async function onMainWindowLoad(win: _ZoteroTypes.MainWindow): Promise<void> {
  win.MozXULElement.insertFTLIfNeeded(
    `${addon.data.config.addonRef}-mainWindow.ftl`,
  );

  registerMenus();
}

async function onMainWindowUnload(_win: Window): Promise<void> {
  // Closing one main window must NOT tear down shared ztoolkit or menus for
  // remaining windows; full teardown happens once in onShutdown().
}

function onShutdown(): void {
  addon.data.alive = false;
  addon.data.cancel.abort();
  unregisterMenus();
  ztoolkit.unregisterAll();
  // @ts-expect-error - Plugin instance is not typed
  delete Zotero[addon.data.config.addonInstance];
}

/**
 * Dispatcher for Preference UI events — called from preferences.xhtml's
 * groupbox onload. "load" wires the inline form (hydrate + auto-save
 * listeners + action buttons) via modules/prefs.ts.
 * @param type event type
 * @param data event data
 */
async function onPrefsEvent(type: string, data: { [key: string]: any }) {
  switch (type) {
    case "load":
      initPrefsPane(data.window.document);
      break;
    default:
      return;
  }
}

// Keep in mind hooks only do dispatch. Don't add code that does real jobs in hooks.
// Otherwise the code would be hard to read and maintain.

export default {
  onStartup,
  onShutdown,
  onMainWindowLoad,
  onMainWindowUnload,
  onPrefsEvent,
};
