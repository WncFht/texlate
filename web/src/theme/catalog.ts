// 标识也是浏览器偏好的存储值。定义顺序决定界面中的预览顺序。
import { t } from "../i18n";

export const UI_PALETTES = {
    studio: t.settings.studio,
    classic: t.settings.classic,
    primer: "GitHub Primer",
    radix: "Radix Grass",
    flexoki: "Flexoki",
    cat: "Catppuccin",
    rose: "Rosé Pine",
    onedark: "One Dark Pro",
};

export interface PdfPageTheme {
    background: string;
    foreground: string;
    invertImages?: boolean;
}

export interface PaperSlot extends PdfPageTheme {
    gutter?: string;
}

export const PAPER_THEMES = {
    paper: {
        label: t.reader.paperPaper,
        background: "#f5f1e8",
        foreground: "#211b12",
    },
    sepia: {
        label: t.reader.paperSepia,
        background: "#f4ecd8",
        foreground: "#5b4636",
    },
    flexoki: {
        label: "Flexoki Light",
        background: "#fffcf0",
        foreground: "#100f0f",
    },
    dawn: {
        label: "Rosé Pine Dawn",
        background: "#faf4ed",
        foreground: "#464261",
    },
    jade: { label: "Radix Jade", background: "#f4fbf7", foreground: "#1d3b31" },
    snow: {
        label: t.reader.paperSnow,
        background: "#eceff4",
        foreground: "#3b4252",
    },
    dark: {
        label: t.reader.paperDark,
        background: "#17140f",
        foreground: "#e6ddcb",
    },
    onedark: {
        label: t.reader.paperOnedark,
        background: "#282c34",
        foreground: "#abb2bf",
    },
    github: {
        label: "GitHub Dark",
        background: "#0d1117",
        foreground: "#f0f6fc",
    },
    mocha: {
        label: "Catppuccin Mocha",
        background: "#1e1e2e",
        foreground: "#cdd6f4",
    },
    rose: { label: "Rosé Pine", background: "#191724", foreground: "#e0def4" },
    black: {
        label: t.reader.paperBlack,
        background: "#000000",
        foreground: "#ffffff",
        invertImages: true,
    },
} satisfies Record<string, PaperSlot & { label: string }>;

export const PALETTE_IDS = Object.keys(
    UI_PALETTES,
) as (keyof typeof UI_PALETTES)[];
export const PAPER_THEME_IDS = [
    "auto",
    "none",
    ...(Object.keys(PAPER_THEMES) as (keyof typeof PAPER_THEMES)[]),
] as const;
export type PaperThemeChoice = (typeof PAPER_THEME_IDS)[number];

export function paperName(id: PaperThemeChoice) {
    if (id === "auto") return t.reader.paperAuto;
    if (id === "none") return t.reader.paperNone;
    return PAPER_THEMES[id].label;
}
