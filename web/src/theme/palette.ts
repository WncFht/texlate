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
    /** 面板底色覆写——对齐 base.css 暖纸面板等手调值 */
    panel?: string;
    /** 语义色覆写——为低对比度色板（如 One Dark）提供高可读性高亮色 */
    semantic?: Partial<Record<string, string>>;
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
    onedark: {
        background: "#282c34",
        foreground: "#abb2bf",
        // One Dark Pro：常规暗色朱砂对比度不足，换提亮且与灰蓝底协调的语义色
        semantic: {
            "--cinnabar": "#ed828a",
            "--cinnabar-deep": "#f29c8a",
            "--on-accent": "#1b1e24",
            "--pine": "#7cc39d",
            "--ochre": "#cfa226",
            "--ochre-deep": "#e5c07b",
        },
    },
    black: {
        background: "#000000",
        foreground: "#ffffff",
        invertImages: true,
        gutter: "#0a0a0a",
    },
    snow: { background: "#eceff4", foreground: "#3b4252" },
    sepia: { background: "#f4ecd8", foreground: "#5b4636" },
    paper: {
        background: "#f5f1e8",
        foreground: "#211b12",
        panel: "#fdfbf5", // 对齐 base.css 暖白面板，避免混白偏冷
    },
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
    "--page-line",
    "--page-chip",
    "--page-danger",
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
    "--cinnabar": "#df6a50",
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

// none 逃生口下的默认白纸面基准色（暗 OS 下 chrome 变暗但纸面维持白纸）
const NONE_PAGE_THEME: PdfPageTheme = {
    background: "#ffffff",
    foreground: "#111111",
};

function parseHex(hex: string): [number, number, number] {
    const raw = hex.trim().replace(/^#/, "");
    const full =
        raw.length === 3
            ? raw[0]! + raw[0]! + raw[1]! + raw[1]! + raw[2]! + raw[2]!
            : raw;
    const n = parseInt(full, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function toHex(rgb: [number, number, number]): string {
    return (
        "#" +
        rgb
            .map((v) =>
                Math.round(Math.max(0, Math.min(255, v)))
                    .toString(16)
                    .padStart(2, "0"),
            )
            .join("")
    );
}

function mixHex(a: string, b: string, pct: number): string {
    const ra = parseHex(a);
    const rb = parseHex(b);
    const t = pct / 100;
    return toHex([
        ra[0] * t + rb[0] * (1 - t),
        ra[1] * t + rb[1] * (1 - t),
        ra[2] * t + rb[2] * (1 - t),
    ]);
}

function relLum(hex: string): number {
    const [r, g, b] = parseHex(hex);
    const lin = (v: number) => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrastRatio(a: string, b: string): number {
    const l1 = relLum(a);
    const l2 = relLum(b);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

/** 混色后若在任意目标底色上低于 minRatio，逐步向 fg 拉近直至达标 */
function mixForContrast(
    fg: string,
    bg: string,
    startPct: number,
    minRatio: number,
    against: string[],
): string {
    for (let pct = startPct; pct < 100; pct += 1) {
        const c = mixHex(fg, bg, pct);
        if (against.every((s) => contrastRatio(c, s) >= minRatio)) return c;
    }
    return fg;
}

function pageDerivedVars(page: PdfPageTheme): Record<string, string> {
    const pageDark = relLum(page.background) < 0.5;
    return {
        "--page-line": mixHex(
            page.background,
            page.foreground,
            pageDark ? 82 : 88,
        ),
        "--page-chip": mixHex(
            page.background,
            page.foreground,
            pageDark ? 90 : 94,
        ),
        "--page-danger": pageDark ? "#f08c73" : "#9e2a16",
    };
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
    const panel =
        th.panel ?? (dark ? mixHex(bg, fg, 93) : mixHex(bg, "#ffffff", 20));
    const ink2 = mixForContrast(fg, bg, dark ? 70 : 66, 4.8, [panel, bg]);
    const ink3 = mixForContrast(fg, bg, dark ? 57 : 56, 4.5, [panel, bg]);
    const surfaces: Record<string, string> = dark
        ? {
              "--paper": bg,
              "--paper-2": mixHex(bg, fg, 96),
              "--panel": panel,
              "--ink": fg,
              "--ink-2": ink2,
              "--ink-3": ink3,
              "--line": mixHex(bg, fg, 83),
              "--line-strong": mixHex(bg, fg, 74),
          }
        : {
              "--paper": bg,
              "--paper-2": mixHex(bg, fg, 95),
              "--panel": panel,
              "--ink": fg,
              "--ink-2": ink2,
              "--ink-3": ink3,
              "--line": mixHex(bg, fg, 89),
              "--line-strong": mixHex(bg, fg, 79),
          };
    const baseSemantic = dark ? DARK_SEMANTIC : LIGHT_SEMANTIC;
    return {
        ...surfaces,
        "--page-bg-color": bg,
        "--page-fg": fg,
        "--page-fg-2": ink2,
        "--page-fg-3": ink3,
        ...pageDerivedVars(th),
        "--gutter": th.gutter ?? mixHex(bg, "#000000", 92),
        ...baseSemantic,
        ...th.semantic,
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
    const pageIsDark = th ? relLum(th.background) < 0.5 : false;
    el.dataset.pageTheme = pageIsDark ? "dark" : "light";
    const vars = paletteChromeVars(th);
    if (!vars) {
        for (const name of CHROME_VAR_NAMES) el.style.removeProperty(name);
        // 显式落 inline colorScheme，避免懒加载 pdf_viewer.css 的 :root color-scheme: light dark 渗漏
        el.style.colorScheme = cls;
        // none / auto-light 模式下仍发射白纸面派生变量，避免暗 chrome 变量渗入文档面
        for (const [name, value] of Object.entries(
            pageDerivedVars(NONE_PAGE_THEME),
        )) {
            el.style.setProperty(name, value);
        }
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
