import { interfacePaper, paperTheme } from "./preferences";
import {
    PAPER_THEMES,
    type PaperThemeChoice,
    type PaperSlot,
    type PdfPageTheme,
} from "./catalog";

const ORIGINAL: PdfPageTheme = { background: "#ffffff", foreground: "#1a1a1a" };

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

/** 混色后若在纸面上低于 minRatio，逐步向 fg 拉近直至达标 */
function mixForContrast(fg: string, bg: string, startPct: number) {
    for (let pct = startPct; pct < 100; pct++) {
        const c = mixHex(fg, bg, pct);
        if (contrastRatio(c, bg) >= 4.5) return c;
    }
    return fg;
}

/** 若候选色在纸面上低于 minRatio，逐步向白/黑拉近直至达标，避免偏离纸面色相。 */
function ensureContrast(color: string, bg: string, minRatio = 4.5): string {
    if (contrastRatio(color, bg) >= minRatio) return color;
    const target = relLum(bg) < 0.5 ? "#ffffff" : "#000000";
    for (let pct = 98; pct >= 0; pct -= 2) {
        const c = mixHex(color, target, pct);
        if (contrastRatio(c, bg) >= minRatio) return c;
    }
    return target;
}

function readCssColor(cs: CSSStyleDeclaration, name: string): string | null {
    let cur = cs.getPropertyValue(name).trim();
    for (let i = 0; i < 4 && cur; i++) {
        if (/^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(cur)) return cur;
        const m = /^var\(\s*(--[\w-]+)\s*\)$/.exec(cur);
        if (!m) return null;
        cur = cs.getPropertyValue(m[1]!).trim();
    }
    return null;
}

function activeUiAccents(): { accent: string; warn: string } {
    // 仅订阅 interfacePaper（在 applyInterfaceTheme 更新 data-theme/data-palette 后发布），
    // 确保切换 UI 色板或明暗模式时即使纸色固定也能重算文档语义色且无双订阅。
    interfacePaper();
    const uiDark =
        typeof document !== "undefined" &&
        document.documentElement.dataset.theme === "dark";
    const fallbackAccent = uiDark ? "#df6a50" : "#b23a1f";
    const fallbackWarn = uiDark ? "#cfa226" : "#a67c00";
    if (typeof document === "undefined") {
        return { accent: fallbackAccent, warn: fallbackWarn };
    }
    const cs = getComputedStyle(document.documentElement);
    const accent = readCssColor(cs, "--cinnabar") ?? fallbackAccent;
    const ochre = readCssColor(cs, "--ochre") ?? fallbackWarn;
    const uiInk = readCssColor(cs, "--ink");
    const swatch3 = readCssColor(cs, "--swatch-3");
    // Rosé Pine Dawn / Catppuccin Latte 的 --ochre 与 --ink 同色，改取 --swatch-3 避免碰撞正文色。
    const warn =
        uiInk && swatch3 && contrastRatio(ochre, uiInk) < 1.05
            ? swatch3
            : ochre;
    return { accent, warn };
}

export function currentPdfTheme(): PaperSlot | null {
    return resolvePaper(paperTheme.get());
}

/** 预览与 PDF 渲染共用同一个解析规则，原色不启用图元改色。 */
export function resolvePaper(choice: PaperThemeChoice): PaperSlot | null {
    if (choice === "none") return null;
    if (choice === "auto") return interfacePaper();
    return PAPER_THEMES[choice];
}

export type PaperRenderMode =
    "none" | "css-multiply" | "css-invert" | "dark-blend";

export function paperRenderMode(theme: PaperSlot | null): PaperRenderMode {
    if (!theme) return "none";
    if (theme.invertImages) return "css-invert";
    return relLum(theme.background) < 0.5 ? "dark-blend" : "css-multiply";
}

export function readerPalette(theme: PaperSlot | null) {
    const { background: bg, foreground: fg } = theme ?? ORIGINAL;
    const renderMode = paperRenderMode(theme);
    const dark = relLum(bg) < 0.5;
    const chip = mixHex(bg, fg, dark ? 90 : 94);
    const { accent, warn } = activeUiAccents();
    const pageAccent = ensureContrast(accent, bg);
    const pageWarn = ensureContrast(warn, bg);
    const [ar, ag, ab] = parseHex(pageAccent);
    return {
        scheme: dark ? "dark" : "light",
        renderMode,
        style: {
            "--page-bg-color": bg,
            "--page-fg": fg,
            // --page-fg-2 基于 --page-chip 校核对比度，保证卡片/代码块/表格头均 ≥4.5:1
            "--page-fg-2": mixForContrast(fg, chip, dark ? 70 : 66),
            "--page-fg-3": mixForContrast(fg, bg, dark ? 57 : 56),
            "--page-line": mixHex(bg, fg, dark ? 82 : 88),
            "--page-chip": chip,
            "--page-accent": pageAccent,
            "--page-warn": pageWarn,
            "--page-sel-bg": `rgba(${ar}, ${ag}, ${ab}, ${dark ? 0.26 : 0.22})`,
            "--page-danger": dark ? "#f08c73" : "#9e2a16",
            "--gutter": theme
                ? (theme.gutter ??
                  (dark ? mixHex(bg, fg, 92) : mixHex(bg, "#000000", 92)))
                : "var(--native-gutter)",
        },
    };
}
