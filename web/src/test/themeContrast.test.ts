// @vitest-environment jsdom
// Wave 3A 回归测试：
//  1. 全部 6 套命名色板（paper/sepia/snow/dark/onedark/black）与 none（亮/暗 OS）
//     的 WCAG 2.1 对比度达标（ink-2 ≥ 4.8、ink-3 ≥ 4.5、语义色 ≥ 4.5、on-accent ≥ 4.5）
//  2. paper 面板与 base.css 暖白 #fdfbf5 对齐
//  3. data-page-theme 与 data-theme 解耦（none + 暗 OS → data-theme=dark, data-page-theme=light）
//     且文档面派生变量 --page-line / --page-chip / --page-danger 正确写入
//  4. CSS 解耦/复用契约与 favicon 配色同步

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
    PAPER_THEMES,
    applyPaletteChrome,
    paletteChromeVars,
} from "../theme/palette";
import { settingsStore } from "../stores/settings";

function parseHex(hex: string): [number, number, number] {
    const raw = hex.trim().replace(/^#/, "");
    const full =
        raw.length === 3
            ? raw[0]! + raw[0]! + raw[1]! + raw[1]! + raw[2]! + raw[2]!
            : raw;
    const n = parseInt(full, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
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

function parseCssVars(block: string): Record<string, string> {
    const out: Record<string, string> = {};
    for (const m of block.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
        out[m[1]!] = m[2]!.trim();
    }
    return out;
}

function readBaseCssTokens() {
    const css = readFileSync(
        resolve(process.cwd(), "src/styles/base.css"),
        "utf8",
    );
    const rootBlock = css.match(/:root\s*\{([\s\S]*?)\}/)?.[1] ?? "";
    const darkBlock =
        css.match(/html\[data-theme="dark"\]\s*\{([\s\S]*?)\}/)?.[1] ?? "";
    const light = parseCssVars(rootBlock);
    const dark = { ...light, ...parseCssVars(darkBlock) };
    return { light, dark };
}

function expectWcagAA(label: string, v: Record<string, string>) {
    const panel = v["--panel"]!;
    const paper = v["--paper"]!;
    expect(
        contrastRatio(v["--ink-2"]!, panel),
        `${label} ink-2 on panel`,
    ).toBeGreaterThanOrEqual(4.8);
    expect(
        contrastRatio(v["--ink-2"]!, paper),
        `${label} ink-2 on paper`,
    ).toBeGreaterThanOrEqual(4.8);
    expect(
        contrastRatio(v["--ink-3"]!, panel),
        `${label} ink-3 on panel`,
    ).toBeGreaterThanOrEqual(4.5);
    expect(
        contrastRatio(v["--ink-3"]!, paper),
        `${label} ink-3 on paper`,
    ).toBeGreaterThanOrEqual(4.5);
    for (const key of ["--cinnabar", "--cinnabar-deep", "--pine"] as const) {
        expect(
            contrastRatio(v[key]!, panel),
            `${label} ${key} on panel`,
        ).toBeGreaterThanOrEqual(4.5);
    }
    expect(
        contrastRatio(v["--on-accent"]!, v["--cinnabar"]!),
        `${label} on-accent on cinnabar`,
    ).toBeGreaterThanOrEqual(4.5);
    expect(
        contrastRatio(v["--page-danger"]!, v["--page-bg-color"]!),
        `${label} page-danger on page-bg-color`,
    ).toBeGreaterThanOrEqual(4.5);
}

afterEach(() => {
    settingsStore.setPaperTheme("auto");
    document.documentElement.removeAttribute("style");
    delete document.documentElement.dataset.theme;
    delete document.documentElement.dataset.pageTheme;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.resetModules();
});

describe("Wave 3A: WCAG AA 对比度（全部 6 套命名色板 + none 亮/暗）", () => {
    for (const id of [
        "paper",
        "sepia",
        "snow",
        "dark",
        "onedark",
        "black",
    ] as const) {
        it(`色板 ${id} 满足 WCAG AA 且输出文档面派生变量`, () => {
            const vars = paletteChromeVars(PAPER_THEMES[id]!)!;
            expect(vars).not.toBeNull();
            expectWcagAA(id, vars);
            expect(vars["--page-line"]).toMatch(/^#[0-9a-f]{6}$/i);
            expect(vars["--page-chip"]).toMatch(/^#[0-9a-f]{6}$/i);
            expect(vars["--page-danger"]).toMatch(/^#[0-9a-f]{6}$/i);
        });
    }

    it("none 模式（base.css 亮/暗基准）满足 WCAG AA", () => {
        const { light, dark } = readBaseCssTokens();
        expectWcagAA("none-light", light);
        expectWcagAA("none-dark", dark);
    });

    it("paper 色板 --panel 与 base.css 暖白 #fdfbf5 对齐", () => {
        const { light } = readBaseCssTokens();
        const vars = paletteChromeVars(PAPER_THEMES.paper!)!;
        expect(vars["--panel"]).toBe("#fdfbf5");
        expect(vars["--panel"]).toBe(light["--panel"]);
    });
});

describe("Wave 3A: data-page-theme 与 data-theme 解耦", () => {
    it("palette=none 且 OS 暗色时：data-theme=dark、data-page-theme=light 且发射白纸派生变量", async () => {
        vi.resetModules();
        vi.stubGlobal("matchMedia", (q: string) => ({
            matches: q.includes("prefers-color-scheme: dark"),
            media: q,
            onchange: null,
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
            addListener: vi.fn(),
            removeListener: vi.fn(),
            dispatchEvent: vi.fn(),
        }));
        const mod = await import("../theme/palette");
        const settingsMod = await import("../stores/settings");
        settingsMod.settingsStore.setPaperTheme("none");

        const el = document.documentElement;
        mod.applyPaletteChrome(el);

        expect(el.dataset.theme).toBe("dark");
        expect(el.dataset.pageTheme).toBe("light");
        expect(el.style.colorScheme).toBe("dark");
        // 白纸派生色必须偏亮（不得渗入暗 chrome token）
        expect(
            relLum(el.style.getPropertyValue("--page-chip")),
        ).toBeGreaterThan(0.8);
        expect(
            relLum(el.style.getPropertyValue("--page-line")),
        ).toBeGreaterThan(0.7);
        expect(el.style.getPropertyValue("--page-danger")).toBe("#9e2a16");
    });

    it("命名暗色/亮色色板同步落 data-page-theme", () => {
        const el = document.documentElement;
        settingsStore.setPaperTheme("onedark");
        applyPaletteChrome(el);
        expect(el.dataset.theme).toBe("dark");
        expect(el.dataset.pageTheme).toBe("dark");

        settingsStore.setPaperTheme("sepia");
        applyPaletteChrome(el);
        expect(el.dataset.theme).toBe("light");
        expect(el.dataset.pageTheme).toBe("light");
    });
});

describe("Wave 3A: CSS 与静态资源卫生契约", () => {
    const read = (p: string) => readFileSync(resolve(process.cwd(), p), "utf8");

    it("sentalign.css 与 inspect.css 暗底覆写切到 data-page-theme", () => {
        const sa = read("src/styles/sentalign.css");
        const insp = read("src/styles/inspect.css");
        expect(sa).toContain('[data-page-theme="dark"]');
        expect(sa).not.toContain('[data-theme="dark"]');
        expect(insp).toContain('[data-page-theme="dark"]');
        expect(insp).not.toContain('[data-theme="dark"]');
    });

    it("panes.css 抽离零权重共享正文排版并使用 --page-*；guide.css 复用 skel-sweep", () => {
        const panes = read("src/styles/panes.css");
        const guide = read("src/styles/guide.css");
        expect(panes).toContain(":where(.pane-html-body, .guide-body)");
        expect(panes).toContain("var(--page-line)");
        expect(panes).toContain("var(--page-chip)");
        expect(panes).toContain("var(--page-danger)");
        expect(guide).toContain("animation: skel-sweep");
        expect(guide).not.toContain("@keyframes guide-sweep");
    });

    it("index.html favicon 配色同步为 #b23a1f", () => {
        const html = read("index.html");
        expect(html).toContain("%23b23a1f");
        expect(html).not.toContain("%23a63d2f");
    });
});
