import { createSignal } from "solid-js";

export const PALETTE_IDS = [
    "classic",
    "primer",
    "radix",
    "flexoki",
    "cat",
    "rose",
] as const;
export const UI_THEME_IDS = ["auto", "light", "dark"] as const;
export const PAPER_THEME_IDS = [
    "auto",
    "none",
    "dark",
    "onedark",
    "black",
    "snow",
    "sepia",
    "paper",
    "flexoki",
    "dawn",
    "jade",
    "github",
    "mocha",
    "rose",
] as const;
export type UiThemeChoice = (typeof UI_THEME_IDS)[number];
export type PaperThemeChoice = (typeof PAPER_THEME_IDS)[number];

function preference<T extends string>(key: string, values: readonly T[]) {
    const read = (): T => {
        try {
            const saved = localStorage.getItem(key);
            return values.find((v) => v === saved) ?? values[0];
        } catch {
            return values[0];
        }
    };
    const [get, update] = createSignal<T>(read());
    const set = (next: T) => {
        update(() => next);
        try {
            localStorage.setItem(key, next);
        } catch {
            // 隐私模式下仅在当前页面生效。
        }
    };
    return { key, get, set, refresh: () => update(read) };
}

export const uiPalette = preference("texlate-ui-palette", PALETTE_IDS);
export const uiTheme = preference("texlate-ui-theme", UI_THEME_IDS);
export const paperTheme = preference("texlate-paper-theme", PAPER_THEME_IDS);
const system =
    typeof window !== "undefined"
        ? window.matchMedia?.("(prefers-color-scheme: dark)")
        : undefined;
const [systemDark, setSystemDark] = createSignal(!!system?.matches);

export function interfaceScheme(): "light" | "dark" {
    const choice = uiTheme.get();
    return choice === "auto" ? (systemDark() ? "dark" : "light") : choice;
}

/** 标签页之间只同步发生变化的偏好。浏览器从后退缓存唤醒时重新读取两项。 */
export function watchAppearance() {
    const syncSystem = () => setSystemDark(!!system?.matches);
    const syncTabs = (event: StorageEvent) => {
        if (event.storageArea && event.storageArea !== localStorage) return;
        for (const pref of [uiTheme, uiPalette, paperTheme]) {
            if (event.key === null || event.key === pref.key) pref.refresh();
        }
    };
    const resume = (event: PageTransitionEvent) => {
        if (!event.persisted) return;
        syncSystem();
        uiTheme.refresh();
        uiPalette.refresh();
        paperTheme.refresh();
    };
    syncSystem();
    system?.addEventListener?.("change", syncSystem);
    window.addEventListener("storage", syncTabs);
    window.addEventListener("pageshow", resume);
    return () => {
        system?.removeEventListener?.("change", syncSystem);
        window.removeEventListener("storage", syncTabs);
        window.removeEventListener("pageshow", resume);
    };
}

export function applyInterfaceTheme(el: HTMLElement) {
    const scheme = interfaceScheme();
    el.dataset.theme = scheme;
    el.dataset.palette = uiPalette.get();
    el.style.colorScheme = scheme;
    el.ownerDocument
        .querySelector('meta[name="theme-color"]')
        ?.setAttribute(
            "content",
            getComputedStyle(el).getPropertyValue("--paper").trim(),
        );
}
