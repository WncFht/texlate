/**
 * menu.ts — "TeXlate" submenu on the library-item context menu.
 *
 * Uses native Zotero 7 `Zotero.MenuManager.registerMenu` — MenuManager re-runs
 * `onShowing` with the live selection (`context.items`) on every popup, and
 * `unregisterMenus()` explicitly calls `Zotero.MenuManager.unregisterMenu` on
 * plugin shutdown because `ztoolkit.unregisterAll()` does not unregister native
 * MenuManager entries.
 */
import { config } from "../../package.json";
import type { MenuState } from "../contracts";
import { hasArxivId } from "./arxivId";
import { getTexlateMark } from "./attach";
import { openInReader, translateItems } from "./flow";

type ItemContext = _ZoteroTypes.MenuManager.LibraryMenuContext;

const MENU_ID = `${config.addonRef}-itemmenu`;

let registered = false;

const isTranslatable = (item: Zotero.Item): boolean =>
  hasArxivId(item) && getTexlateMark(item) === null;
const isMarked = (item: Zotero.Item): boolean => getTexlateMark(item) !== null;

/** Pure visibility decision — dev-verify asserts this without a real popup. */
export function computeMenuState(items: Zotero.Item[]): MenuState {
  const regular = items.filter((item) => item.isRegularItem());
  return {
    translate: regular.some(isTranslatable),
    reader: regular.some(isMarked),
  };
}

/** Raw selection — MenuManager supplies it; active ZoteroPane is the fallback. */
function selectedItems(context: ItemContext): Zotero.Item[] {
  if (context.items) return context.items;
  try {
    return Zotero.getActiveZoteroPane()?.getSelectedItems() ?? [];
  } catch {
    return [];
  }
}

export function registerMenus(): void {
  if (registered) return; // MenuManager is global; covers every main window.
  const ok = Zotero.MenuManager.registerMenu({
    menuID: MENU_ID,
    pluginID: config.addonID,
    target: "main/library/item",
    menus: [
      {
        menuType: "submenu",
        l10nID: `${config.addonRef}-menu`,
        // 16px SVG with context-fill adapts to hover and dark-mode menu text
        // colors, unlike a downscaled bitmap favicon (MenuManager convention).
        icon: `chrome://${config.addonRef}/content/icons/menu-icon.svg`,
        onShowing: (_event, context) => {
          const state = computeMenuState(selectedItems(context));
          context.setVisible(state.translate || state.reader);
        },
        onShown: (_event, context) => {
          // Zotero's group separator is shared chrome with no visibility
          // logic; with every plugin item hidden it would dangle at the menu
          // bottom — hide it too. Runs on popupshown so all plugins'
          // onShowing hooks have already settled their `hidden` state.
          const popup = context.menuElem?.parentElement;
          if (!popup) return;
          const customItems = Array.from(
            popup.querySelectorAll(":scope > .zotero-custom-menu-item"),
          ) as Element[];
          const anyVisible = customItems.some(
            (el) =>
              el.localName !== "menuseparator" &&
              el.getAttribute("hidden") !== "true",
          );
          (
            Array.from(
              popup.querySelectorAll(
                ":scope > menuseparator.zotero-custom-menu-group-separator",
              ),
            ) as Element[]
          ).forEach((sep) => {
            if (anyVisible) sep.removeAttribute("hidden");
            else sep.setAttribute("hidden", "true");
          });
        },
        menus: [
          {
            menuType: "menuitem",
            l10nID: `${config.addonRef}-translate`,
            onShowing: (_event, context) => {
              context.setVisible(
                computeMenuState(selectedItems(context)).translate,
              );
            },
            onCommand: (_event, context) => {
              const items = selectedItems(context).filter(
                (item) => item.isRegularItem() && isTranslatable(item),
              );
              if (!items.length) return;
              // Fire-and-forget — flow reports progress/failures itself.
              void translateItems(items).catch((e: unknown) => ztoolkit.log(e));
            },
          },
          {
            menuType: "menuitem",
            l10nID: `${config.addonRef}-open-reader`,
            onShowing: (_event, context) => {
              context.setVisible(
                computeMenuState(selectedItems(context)).reader,
              );
            },
            onCommand: (_event, context) => {
              const item = selectedItems(context).find(
                (it) => it.isRegularItem() && isMarked(it),
              );
              if (item) openInReader(item);
            },
          },
        ],
      },
    ],
  });
  if (ok) registered = true;
}

/** Explicit MenuManager teardown on plugin shutdown (`ztoolkit.unregisterAll` skips it). */
export function unregisterMenus(): void {
  if (!registered) return;
  try {
    Zotero.MenuManager.unregisterMenu(MENU_ID);
  } catch (e) {
    ztoolkit.log("menu: unregisterMenu failed", e);
  }
  registered = false;
}
