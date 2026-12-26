// palette —— 全站外观色板与 Chrome Token 唯一事实源（零 PDF / Canvas / Reader 依赖）。
//
// 主题模型（ADR-0020 二次追加·全面合并）：8 档色板 = 唯一外观轴，
// 同时决定 PDF 纸面与整站 chrome。auto = OS 对（亮→原纸+亮 chrome，
// 暗→暖黑对）；none = 原纸+OS chrome（逃生口：暗 OS 下白纸+暗界面）；
// 命名槽 = 锁定 {纸面, chrome} 对，不随 OS 漂移。

import { createSignal } from "solid-js";
import { settingsStore } from "../stores/settings";
import { t } from "../i18n";

export interface PdfPageTheme {
    background: string;
    foreground: string;
    invertImages?: boolean;
}

export interface PaperSlot extends PdfPageTheme {
    /** 衬底覆写——默认派生 mix(bg,#000,92%)；近黑板压无可压，钉提亮值保页缘 */
    gutter?: string;
}

// OS 明暗是唯一外部信号源——auto/none 伪槽的 chrome 归类与 auto 档纸面都听它
const osDarkQuery = () =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;
const [osDark, setOsDark] = createSignal<boolean>(!!osDarkQuery()?.matches);
osDarkQuery()?.addEventListener?.("change", (e) => setOsDark(e.matches));
export { osDark };

export const PAPER_THEMES: Record<string, PaperSlot> = {
    dark: { background: "#17140f", foreground: "#e6ddcb" }, // 暖黑(=dark token)
    onedark: { background: "#282c34", foreground: "#abb2bf" }, // One Dark Pro
    black: {
        background: "#000000",
        foreground: "#ffffff",
        invertImages: true,
        gutter: "#0a0a0a",
    },
    snow: { background: "#eceff4", foreground: "#3b4252" },
    sepia: { background: "#f4ecd8", foreground: "#5b4636" },
    paper: { background: "#f5f1e8", foreground: "#211b12" }, // 暖纸(=light token)
};

/** 选板 ID 序列（auto/none 伪槽在前）——选择器选项序即此序 */
export const PAPER_THEME_IDS = [
    "auto",
    "none",
    "dark",
    "onedark",
    "black",
    "snow",
    "sepia",
    "paper",
] as const;

/** 槽位显示名——Toolbar/Settings 两处外观 select 共用 */
export const PAPER_LABEL: Record<string, string> = {
    auto: t.reader.paperAuto,
    none: t.reader.paperNone,
    dark: t.reader.paperDark,
    onedark: t.reader.paperOnedark,
    black: t.reader.paperBlack,
    snow: t.reader.paperSnow,
    sepia: t.reader.paperSepia,
    paper: t.reader.paperPaper,
};

const CHROME_VAR_NAMES = [
    "--paper",
    "--paper-2",
    "--panel",
    "--ink",
    "--ink-2",
    "--ink-3",
    "--line",
    "--line-strong",
    "--cinnabar",
    "--cinnabar-deep",
    "--on-accent",
    "--pine",
    "--ochre",
    "--ochre-deep",
    "--ring",
    "--shadow",
    "--shadow-sm",
    "--shadow-pop",
    "--shadow-modal",
    "--page-bg-color",
    "--page-fg",
    "--page-fg-2",
    "--page-fg-3",
    "--gutter",
] as const;

const LIGHT_SEMANTIC: Record<string, string> = {
    "--cinnabar": "#b23a1f",
    "--cinnabar-deep": "#8c2d17",
    "--on-accent": "#fff",
    "--pine": "#2f6f4f",
    "--ochre": "#a67c00",
    "--ochre-deep": "#7d5f00",
    "--ring": "color-mix(in srgb, var(--cinnabar) 12%, transparent)",
    "--shadow": "0 1px 2px rgb(33 27 18 / 8%), 0 4px 16px rgb(33 27 18 / 7%)",
    "--shadow-sm": "0 1px 2px rgb(33 27 18 / 12%)",
    "--shadow-pop": "0 8px 28px rgb(0 0 0 / 18%)",
    "--shadow-modal": "0 12px 40px rgb(0 0 0 / 25%)",
};

const DARK_SEMANTIC: Record<string, string> = {
    "--cinnabar": "#d45b41",
    "--cinnabar-deep": "#ec8468",
    "--on-accent": "#170f08",
    "--pine": "#63a884",
    "--ochre": "#cfa226",
    "--ochre-deep": "#e0bc4d",
    "--ring": "color-mix(in srgb, var(--cinnabar) 16%, transparent)",
    "--shadow": "0 1px 2px rgb(0 0 0 / 35%), 0 4px 16px rgb(0 0 0 / 30%)",
    "--shadow-sm": "0 1px 2px rgb(0 0 0 / 40%)",
    "--shadow-pop": "0 8px 28px rgb(0 0 0 / 55%)",
    "--shadow-modal": "0 12px 40px rgb(0 0 0 / 60%)",
};

const mix = (a: string, b: string, pct: number): string =>
    `color-mix(in srgb, ${a} ${pct}%, ${b} ${100 - pct}%)`;

function relLum(hex: string): number {
    const n = parseInt(hex.slice(1), 16);
    const lin = (v: number) => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return (
        0.2126 * lin((n >> 16) & 255) +
        0.7152 * lin((n >> 8) & 255) +
        0.0722 * lin(n & 255)
    );
}

const baseTokenCache: Partial<Record<"light" | "dark", PdfPageTheme>> = {};
function baseTokensFor(cls: "light" | "dark"): PdfPageTheme {
    const hit = baseTokenCache[cls];
    if (hit) return hit;
    const el = document.documentElement;
    const stashed = CHROME_VAR_NAMES.map((n) => el.style.getPropertyValue(n));
    const prevScheme = el.style.colorScheme;
    const prevTheme = el.dataset.theme;
    for (const n of CHROME_VAR_NAMES) el.style.removeProperty(n);
    el.style.colorScheme = "";
    el.dataset.theme = cls;
    const cs = getComputedStyle(el);
    const th: PdfPageTheme = {
        background: cs.getPropertyValue("--paper").trim() || "#ffffff",
        foreground: cs.getPropertyValue("--ink").trim() || "#000000",
    };
    el.dataset.theme = prevTheme ?? "light";
    el.style.colorScheme = prevScheme;
    CHROME_VAR_NAMES.forEach((n, i) => {
        if (stashed[i]) el.style.setProperty(n, stashed[i]);
    });
    baseTokenCache[cls] = th;
    return th;
}

export function currentPdfTheme(): PaperSlot | null {
    const choice = settingsStore.paperTheme();
    if (choice === "none") return null;
    if (choice !== "auto") return PAPER_THEMES[choice] ?? null;
    return osDark() ? baseTokensFor("dark") : null;
}

export function paletteChromeVars(
    th: PaperSlot | null,
): Record<string, string> | null {
    if (!th) return null;
    const { background: bg, foreground: fg } = th;
    const dark = relLum(bg) < 0.5;
    const surfaces: Record<string, string> = dark
        ? {
              "--paper": bg,
              "--paper-2": mix(bg, fg, 96),
              "--panel": mix(bg, fg, 93),
              "--ink": fg,
              "--ink-2": mix(fg, bg, 70),
              "--ink-3": mix(fg, bg, 57),
              "--line": mix(bg, fg, 83),
              "--line-strong": mix(bg, fg, 74),
          }
        : {
              "--paper": bg,
              "--paper-2": mix(bg, fg, 95),
              "--panel": mix(bg, "#ffffff", 20),
              "--ink": fg,
              "--ink-2": mix(fg, bg, 66),
              "--ink-3": mix(fg, bg, 56),
              "--line": mix(bg, fg, 89),
              "--line-strong": mix(bg, fg, 79),
          };
    return {
        ...surfaces,
        "--page-bg-color": bg,
        "--page-fg": fg,
        "--page-fg-2": mix(fg, bg, dark ? 70 : 66),
        "--page-fg-3": mix(fg, bg, dark ? 57 : 56),
        "--gutter": th.gutter ?? mix(bg, "#000000", 92),
        ...(dark ? DARK_SEMANTIC : LIGHT_SEMANTIC),
        "color-scheme": dark ? "dark" : "light",
    };
}

export function chromeClass(): "light" | "dark" {
    const p = settingsStore.paperTheme();
    const th = p === "auto" || p === "none" ? null : PAPER_THEMES[p];
    if (th) return relLum(th.background) < 0.5 ? "dark" : "light";
    return osDark() ? "dark" : "light";
}

let chromeBooted = false;
let chromeAnimTimer = 0;
let prevChromeKey = "";

export function applyPaletteChrome(el: HTMLElement): void {
    const cls = chromeClass();
    const th = currentPdfTheme();
    const key = `${cls}|${th?.background ?? ""}|${th?.foreground ?? ""}`;
    if (chromeBooted && key !== prevChromeKey) {
        el.classList.add("theme-anim");
        window.clearTimeout(chromeAnimTimer);
        chromeAnimTimer = window.setTimeout(
            () => el.classList.remove("theme-anim"),
            240,
        );
    }
    chromeBooted = true;
    prevChromeKey = key;
    el.dataset.theme = cls;
    const vars = paletteChromeVars(th);
    if (!vars) {
        for (const name of CHROME_VAR_NAMES) el.style.removeProperty(name);
        // 显式落 inline colorScheme，避免懒加载 pdf_viewer.css 的 :root color-scheme: light dark 渗漏
        el.style.colorScheme = cls;
    } else {
        for (const [name, value] of Object.entries(vars)) {
            if (name === "color-scheme") el.style.colorScheme = value;
            else el.style.setProperty(name, value);
        }
    }
    const metaColor =
        th?.background ?? (cls === "dark" ? "#17140f" : "#f5f1e8");
    document
        .querySelector('meta[name="theme-color"]')
        ?.setAttribute("content", metaColor);
}
