import { createSignal } from "solid-js";

import { PALETTE_IDS, PAPER_THEME_IDS, type PaperSlot } from "./catalog";

export const UI_THEME_IDS = ["auto", "light", "dark"] as const;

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

/** 标签页之间只同步发生变化的偏好。浏览器从后退缓存唤醒时重新读取偏好。 */
export function watchAppearance() {
    const preferences = [uiTheme, uiPalette, paperTheme];
    const syncSystem = () => setSystemDark(!!system?.matches);
    const syncTabs = (event: StorageEvent) => {
        if (event.storageArea && event.storageArea !== localStorage) return;
        for (const pref of preferences) {
            if (event.key === null || event.key === pref.key) pref.refresh();
        }
    };
    const resume = (event: PageTransitionEvent) => {
        if (!event.persisted) return;
        syncSystem();
        for (const pref of preferences) pref.refresh();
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

// 根节点应用配色之后再发布实际色值，避免阅读器在同一轮更新读到旧 CSS。
const [interfacePaper, setInterfacePaper] = createSignal<PaperSlot | null>(
    null,
);
export { interfacePaper };

export function applyInterfaceTheme(el: HTMLElement) {
    const scheme = interfaceScheme();
    el.dataset.theme = scheme;
    el.dataset.palette = uiPalette.get();
    el.style.colorScheme = scheme;
    const css = getComputedStyle(el);
    const background = css.getPropertyValue("--bg-canvas").trim();
    const foreground = css.getPropertyValue("--fg").trim();
    setInterfacePaper(
        background && foreground ? { background, foreground } : null,
    );
    if (background) {
        el.ownerDocument
            .querySelector('meta[name="theme-color"]')
            ?.setAttribute("content", background);
    }
}
