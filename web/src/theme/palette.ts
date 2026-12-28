import { interfaceScheme, paperTheme } from "./preferences";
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

export function currentPdfTheme(): PaperSlot | null {
    return resolvePaper(paperTheme.get());
}

/** 预览与 PDF 渲染共用同一个解析规则，原色不启用图元改色。 */
export function resolvePaper(choice: PaperThemeChoice): PaperSlot | null {
    if (choice === "none") return null;
    if (choice === "auto")
        return interfaceScheme() === "dark" ? PAPER_THEMES.dark : null;
    return PAPER_THEMES[choice];
}

export function readerPalette(theme: PaperSlot | null) {
    const { background: bg, foreground: fg } = theme ?? ORIGINAL;
    const dark = relLum(bg) < 0.5;
    return {
        scheme: dark ? "dark" : "light",
        style: {
            "--page-bg-color": bg,
            "--page-fg": fg,
            "--page-fg-2": mixForContrast(fg, bg, dark ? 70 : 66),
            "--page-fg-3": mixForContrast(fg, bg, dark ? 57 : 56),
            "--page-line": mixHex(bg, fg, dark ? 82 : 88),
            "--page-chip": mixHex(bg, fg, dark ? 90 : 94),
            "--page-danger": dark ? "#f08c73" : "#9e2a16",
            "--gutter": theme
                ? (theme.gutter ?? mixHex(bg, "#000000", 92))
                : "var(--native-gutter)",
        },
    };
}
