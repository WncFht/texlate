// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeAll, afterEach, describe, expect, it, vi } from "vitest";
import { PAPER_THEMES, PALETTE_IDS, PAPER_THEME_IDS } from "../theme/catalog";
import { readerPalette, currentPdfTheme } from "../theme/palette";
import {
    applyInterfaceTheme,
    interfaceScheme,
    watchAppearance,
    uiPalette,
    uiTheme,
    paperTheme,
} from "../theme/preferences";

beforeAll(() => {
    const style = document.createElement("style");
    style.textContent = ["tokens", "palettes"]
        .map((name) =>
            readFileSync(
                resolve(process.cwd(), `src/styles/${name}.css`),
                "utf8",
            ),
        )
        .join("\n");
    document.head.append(style);
    return () => style.remove();
});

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

function readStudioCssTokens() {
    const css = readFileSync(
        resolve(process.cwd(), "src/styles/tokens.css"),
        "utf8",
    );
    const rootBlock =
        css.match(
            /:root,\s*\[data-palette="studio"\]\[data-theme="light"\]\s*\{([\s\S]*?)\}/,
        )?.[1] ?? "";
    const darkBlock =
        css.match(
            /html\[data-theme="dark"\],\s*\[data-palette="studio"\]\[data-theme="dark"\]\s*\{([\s\S]*?)\}/,
        )?.[1] ?? "";
    const light = parseCssVars(rootBlock);
    const dark = { ...light, ...parseCssVars(darkBlock) };
    return { light, dark };
}

function rgbDist(a: string, b: string): number {
    const [r1, g1, b1] = parseHex(a);
    const [r2, g2, b2] = parseHex(b);
    return Math.hypot(r1 - r2, g1 - g2, b1 - b2);
}

function expectSurfaceMonotonic(
    label: string,
    _scheme: "light" | "dark",
    v: Record<string, string>,
) {
    const lSubtle = relLum(v["--bg-subtle"]!);
    const lCanvas = relLum(v["--bg-canvas"]!);
    const lSurface = relLum(v["--bg-surface"]!);
    expect(lSubtle, `${label} subtle < canvas`).toBeLessThan(lCanvas);
    expect(lCanvas, `${label} canvas < surface`).toBeLessThan(lSurface);
}

function mixHexColor(a: string, b: string, pct: number): string {
    const ra = parseHex(a);
    const rb = parseHex(b);
    const t = pct / 100;
    return (
        "#" +
        [0, 1, 2]
            .map((i) =>
                Math.round(ra[i]! * t + rb[i]! * (1 - t))
                    .toString(16)
                    .padStart(2, "0"),
            )
            .join("")
    );
}

function expectAccentDistinct(label: string, v: Record<string, string>) {
    expect(
        rgbDist(v["--accent"]!, v["--fg"]!),
        `${label} accent distinct from fg`,
    ).toBeGreaterThanOrEqual(40);
    expect(
        rgbDist(v["--warning"]!, v["--fg"]!),
        `${label} warning distinct from fg`,
    ).toBeGreaterThanOrEqual(40);
}

function expectWcagAA(
    label: string,
    scheme: "light" | "dark",
    v: Record<string, string>,
) {
    const surface = v["--bg-surface"]!;
    const canvas = v["--bg-canvas"]!;
    const subtle = v["--bg-subtle"]!;
    const surfaces = [
        ["bg-surface", surface],
        ["bg-canvas", canvas],
        ["bg-subtle", subtle],
    ] as const;
    for (const [name, bg] of surfaces) {
        expect(
            contrastRatio(v["--fg-muted"]!, bg),
            `${label} fg-muted on ${name}`,
        ).toBeGreaterThanOrEqual(4.8);
        for (const key of [
            "--fg",
            "--fg-subtle",
            "--accent",
            "--accent-hover",
            "--success",
            "--warning",
            "--danger",
        ] as const) {
            expect(
                contrastRatio(v[key]!, bg),
                `${label} ${key} on ${name}`,
            ).toBeGreaterThanOrEqual(4.5);
        }
    }
    const softPct = scheme === "light" ? 8 : 10;
    for (const key of [
        "--accent",
        "--success",
        "--warning",
        "--danger",
    ] as const) {
        const softBg = mixHexColor(v[key]!, surface, softPct);
        expect(
            contrastRatio(v[key]!, softBg),
            `${label} ${key} on ${key}-soft`,
        ).toBeGreaterThanOrEqual(4.5);
    }
    for (const key of ["--accent", "--accent-hover", "--danger"] as const) {
        expect(
            contrastRatio(v["--fg-on-accent"]!, v[key]!),
            `${label} fg-on-accent on ${key}`,
        ).toBeGreaterThanOrEqual(4.5);
    }
    if (scheme === "light") {
        expect(
            relLum(v["--accent-hover"]!),
            `${label} accent-hover darker than accent`,
        ).toBeLessThan(relLum(v["--accent"]!));
    } else {
        expect(
            relLum(v["--accent-hover"]!),
            `${label} accent-hover brighter than accent`,
        ).toBeGreaterThan(relLum(v["--accent"]!));
    }
}

afterEach(() => {
    paperTheme.set("auto");
    uiTheme.set("auto");
    uiPalette.set("studio");
    localStorage.clear();
    document.documentElement.removeAttribute("style");
    delete document.documentElement.dataset.palette;
    delete document.documentElement.dataset.theme;
    delete document.documentElement.dataset.pageTheme;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.resetModules();
});

describe("成套界面配色", () => {
    const css = readFileSync(
        resolve(process.cwd(), "src/styles/palettes.css"),
        "utf8",
    );
    const studioTokens = readStudioCssTokens();
    for (const id of PALETTE_IDS) {
        for (const scheme of ["light", "dark"] as const) {
            it(`${id} ${scheme} 表面单调、AA 对比度与强调色区分度达标`, () => {
                const vars =
                    id === "studio"
                        ? studioTokens[scheme]
                        : parseCssVars(
                              css
                                  .split(
                                      `[data-palette="${id}"][data-theme="${scheme}"]`,
                                  )[1]
                                  ?.split("}")[0] ?? "",
                          );
                expectWcagAA(`${id}/${scheme}`, scheme, vars);
                expectSurfaceMonotonic(`${id}/${scheme}`, scheme, vars);
                expectAccentDistinct(`${id}/${scheme}`, vars);
                if (id === "studio") {
                    expect(
                        contrastRatio(vars["--fg-on-cta"]!, vars["--bg-cta"]!),
                        `${id}/${scheme} fg-on-cta on bg-cta`,
                    ).toBeGreaterThanOrEqual(4.5);
                }
                uiPalette.set(id);
                uiTheme.set(scheme);
                paperTheme.set("sepia");
                applyInterfaceTheme(document.documentElement);
                expect(document.documentElement.dataset.palette).toBe(id);
                expect(currentPdfTheme()).toBe(PAPER_THEMES.sepia);
                paperTheme.set("auto");
                expect(currentPdfTheme()).toEqual({
                    background: vars["--bg-canvas"],
                    foreground: vars["--fg"],
                });
            });
        }
    }
});
describe("界面和阅读纸色相互独立", () => {
    it("classic 明/暗态标题字体保持衬线，studio 明/暗态保持 UI 无衬线，非 studio CTA 映射至强调色", () => {
        const root = document.documentElement;
        for (const scheme of ["light", "dark"] as const) {
            uiTheme.set(scheme);
            uiPalette.set("classic");
            applyInterfaceTheme(root);
            const classicStyle = getComputedStyle(root);
            expect(
                classicStyle.getPropertyValue("--font-heading").trim(),
                `classic/${scheme} --font-heading`,
            ).toBe("var(--font-serif)");
            expect(
                classicStyle.getPropertyValue("--tracking-heading").trim(),
                `classic/${scheme} --tracking-heading`,
            ).toBe("0.03em");
            expect(
                classicStyle.getPropertyValue("--bg-cta").trim(),
                `classic/${scheme} --bg-cta`,
            ).toBe("var(--accent)");

            uiPalette.set("studio");
            applyInterfaceTheme(root);
            const studioStyle = getComputedStyle(root);
            expect(
                studioStyle.getPropertyValue("--font-heading").trim(),
                `studio/${scheme} --font-heading`,
            ).toBe("var(--font-ui)");
            expect(
                studioStyle.getPropertyValue("--tracking-heading").trim(),
                `studio/${scheme} --tracking-heading`,
            ).toBe("-0.02em");
        }
    });
    for (const scheme of ["light", "dark"] as const) {
        it(`${scheme} 界面切换所有纸色不影响根节点或原生控件`, () => {
            uiTheme.set(scheme);
            const root = document.documentElement;
            applyInterfaceTheme(root);
            const css = root.style.cssText;
            for (const choice of PAPER_THEME_IDS) {
                paperTheme.set(choice);
                const p = readerPalette(currentPdfTheme());
                expect(root.dataset.theme).toBe(scheme);
                expect(root.style.colorScheme).toBe(scheme);
                expect(root.style.cssText).toBe(css);
                expect(root.dataset.pageTheme).toBeUndefined();
                expect(
                    Object.keys(p.style).every(
                        (k) => k.startsWith("--page-") || k === "--gutter",
                    ),
                ).toBe(true);
                for (const key of [
                    "--page-fg",
                    "--page-fg-2",
                    "--page-fg-3",
                    "--page-danger",
                ] as const)
                    expect(
                        contrastRatio(p.style[key], p.style["--page-bg-color"]),
                        choice + key,
                    ).toBeGreaterThanOrEqual(4.5);
                if (choice === "auto") expect(p.scheme).toBe(scheme);
                if (choice === "none") expect(currentPdfTheme()).toBeNull();
            }
        });
    }
    it("跨标签同步，不将命名纸色写入界面设置", () => {
        const dispose = watchAppearance();
        try {
            uiTheme.set("light");
            localStorage.setItem("texlate-paper-theme", "onedark");
            window.dispatchEvent(
                new StorageEvent("storage", { key: "texlate-paper-theme" }),
            );
            expect(currentPdfTheme()).toBe(PAPER_THEMES.onedark);
            expect(interfaceScheme()).toBe("light");
            localStorage.setItem("texlate-ui-theme", "dark");
            window.dispatchEvent(
                new StorageEvent("storage", { key: "texlate-ui-theme" }),
            );
            expect(interfaceScheme()).toBe("dark");
            expect(currentPdfTheme()).toBe(PAPER_THEMES.onedark);
        } finally {
            dispose();
        }
    });
    it("只在跟随系统时响应系统变化，固定纸色独立保留", async () => {
        vi.resetModules();
        const media = Object.assign(new EventTarget(), { matches: true });
        vi.stubGlobal("matchMedia", () => media);
        const pref = await import("../theme/preferences");
        const palette = await import("../theme/palette");
        const catalog = await import("../theme/catalog");
        const dispose = pref.watchAppearance();
        try {
            expect(pref.interfaceScheme()).toBe("dark");
            pref.applyInterfaceTheme(document.documentElement);
            expect(palette.currentPdfTheme()).toMatchObject({
                background: "#121418",
            });
            media.matches = false;
            media.dispatchEvent(new Event("change"));
            expect(pref.interfaceScheme()).toBe("light");
            pref.applyInterfaceTheme(document.documentElement);
            expect(palette.currentPdfTheme()).toMatchObject({
                background: "#f9fafb",
            });
            pref.uiTheme.set("light");
            pref.paperTheme.set("sepia");
            media.matches = true;
            media.dispatchEvent(new Event("change"));
            expect(pref.interfaceScheme()).toBe("light");
            expect(palette.currentPdfTheme()).toBe(catalog.PAPER_THEMES.sepia);
        } finally {
            dispose();
        }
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

    it("index.html BG 查表与 CSS --bg-canvas 严格一致，favicon 指向 /texlate.svg", () => {
        const html = read("index.html");
        expect(html).toContain('href="/texlate.svg"');
        const bgObj = html.match(/const BG = \{([\s\S]*?)\};/)?.[1] ?? "";
        const entries = [
            ...bgObj.matchAll(
                /(\w+):\s*\["(#[0-9a-fA-F]{6})",\s*"(#[0-9a-fA-F]{6})"\]/g,
            ),
        ];
        expect(entries).toHaveLength(PALETTE_IDS.length);
        const palettesCss = read("src/styles/palettes.css");
        const studio = readStudioCssTokens();
        for (const [, id, lightBg, darkBg] of entries) {
            const expectedLight =
                id === "studio"
                    ? studio.light["--bg-canvas"]
                    : parseCssVars(
                          palettesCss
                              .split(
                                  `[data-palette="${id}"][data-theme="light"]`,
                              )[1]
                              ?.split("}")[0] ?? "",
                      )["--bg-canvas"];
            const expectedDark =
                id === "studio"
                    ? studio.dark["--bg-canvas"]
                    : parseCssVars(
                          palettesCss
                              .split(
                                  `[data-palette="${id}"][data-theme="dark"]`,
                              )[1]
                              ?.split("}")[0] ?? "",
                      )["--bg-canvas"];
            expect(lightBg, `${id} light boot bg`).toBe(expectedLight);
            expect(darkBg, `${id} dark boot bg`).toBe(expectedDark);
        }
    });

    it("全部 UI×纸色组合（8×2×14=224）满足 --page-accent/--page-warn ≥4.5:1、暗纸 --gutter ≥1.12 与 onedark 闪动 ≥4.5:1", () => {
        const mixHex = (a: string, b: string, pct: number) => {
            const ra = parseHex(a);
            const rb = parseHex(b);
            const t = pct / 100;
            return (
                "#" +
                [0, 1, 2]
                    .map((i) =>
                        Math.round(ra[i]! * t + rb[i]! * (1 - t))
                            .toString(16)
                            .padStart(2, "0"),
                    )
                    .join("")
            );
        };
        const sa = read("src/styles/sentalign.css");
        const flashPct = Number(
            /\[data-page-theme="dark"\][\s\S]*?--sa-flash-a:\s*(\d+)%/.exec(
                sa,
            )?.[1] ?? NaN,
        );
        expect(flashPct).toBeGreaterThan(0);

        const pdfjs = read("src/styles/pdfjs.css");
        const guide = read("src/styles/guide.css");
        const hlPct = (theme: "light" | "dark", varName: string) =>
            Number(
                new RegExp(
                    `\\[data-page-theme="${theme}"\\][\\s\\S]*?${varName}:[\\s\\S]*?(\\d+)%`,
                ).exec(pdfjs)?.[1] ?? NaN,
            );
        const hlBgLight = hlPct("light", "--highlight-bg-color");
        const hlSelLight = hlPct("light", "--highlight-selected-bg-color");
        const hlBgDark = hlPct("dark", "--highlight-bg-color");
        const hlSelDark = hlPct("dark", "--highlight-selected-bg-color");
        const leadPct = Number(
            /\.guide-lead\s*\{[\s\S]*?var\(--page-warn\)\s*(\d+)%/.exec(
                guide,
            )?.[1] ?? NaN,
        );
        expect(hlBgLight).toBeGreaterThan(0);
        expect(hlSelLight).toBeGreaterThan(0);
        expect(hlBgDark).toBeGreaterThan(0);
        expect(hlSelDark).toBeGreaterThan(0);
        expect(leadPct).toBeGreaterThan(0);

        let combos = 0;
        for (const id of PALETTE_IDS) {
            uiPalette.set(id);
            for (const scheme of ["light", "dark"] as const) {
                uiTheme.set(scheme);
                applyInterfaceTheme(document.documentElement);
                for (const choice of PAPER_THEME_IDS) {
                    paperTheme.set(choice);
                    const p = readerPalette(currentPdfTheme());
                    const bg = p.style["--page-bg-color"];
                    const acc = p.style["--page-accent"];
                    const warn = p.style["--page-warn"];
                    const label = `${id}/${scheme} + ${choice}`;

                    expect(
                        contrastRatio(acc, bg),
                        `${label} --page-accent`,
                    ).toBeGreaterThanOrEqual(4.5);
                    expect(
                        contrastRatio(warn, bg),
                        `${label} --page-warn`,
                    ).toBeGreaterThanOrEqual(4.5);
                    expect(p.style["--page-sel-bg"]).toMatch(/^rgba\(/);

                    if ((id === "rose" || id === "cat") && scheme === "light") {
                        const [wr, wg, wb] = parseHex(warn);
                        const [fr, fg, fb] = parseHex(p.style["--page-fg"]);
                        expect(
                            Math.hypot(wr - fr, wg - fg, wb - fb),
                            `${label} warn distinct from fg`,
                        ).toBeGreaterThanOrEqual(40);
                        expect(
                            warn.toLowerCase(),
                            `${label} warn distinct from accent`,
                        ).not.toBe(acc.toLowerCase());
                    }

                    if (choice !== "none" && p.scheme === "dark") {
                        expect(
                            contrastRatio(p.style["--gutter"], bg),
                            `${label} dark --gutter`,
                        ).toBeGreaterThanOrEqual(1.12);
                    }

                    if (choice === "onedark") {
                        const flashBg = mixHex(acc, bg, flashPct);
                        expect(
                            contrastRatio(p.style["--page-fg"], flashBg),
                            `${label} sa-flash text`,
                        ).toBeGreaterThanOrEqual(4.5);
                    }

                    const fg = p.style["--page-fg"];
                    const chip = p.style["--page-chip"];
                    const isDark = p.scheme === "dark";
                    const hlBg = mixHex(
                        warn,
                        bg,
                        isDark ? hlBgDark : hlBgLight,
                    );
                    const hlSel = mixHex(
                        acc,
                        bg,
                        isDark ? hlSelDark : hlSelLight,
                    );
                    expect(
                        contrastRatio(fg, hlBg),
                        `${label} pdfjs .highlight`,
                    ).toBeGreaterThanOrEqual(4.5);
                    expect(
                        contrastRatio(fg, hlSel),
                        `${label} pdfjs .highlight.selected`,
                    ).toBeGreaterThanOrEqual(4.5);
                    expect(
                        contrastRatio(p.style["--page-fg-2"], chip),
                        `${label} .guide-card fg-2 on chip`,
                    ).toBeGreaterThanOrEqual(4.5);
                    expect(
                        contrastRatio(fg, mixHex(warn, bg, leadPct)),
                        `${label} .guide-lead`,
                    ).toBeGreaterThanOrEqual(4.5);
                    combos++;
                }
            }
        }
        expect(combos).toBe(PALETTE_IDS.length * 2 * PAPER_THEME_IDS.length);
        expect(combos).toBe(224);
    });

    it("文档面样式消除 UI 令牌泄漏并补齐纸色选区/查找/边框/导读契约", () => {
        const usages = read("src/styles/usages.css");
        const panes = read("src/styles/panes.css");
        const inspect = read("src/styles/inspect.css");
        const selsys = read("src/styles/selsys.css");
        const guide = read("src/styles/guide.css");
        const appearance = read("src/styles/appearance.css");
        const pdfjs = read("src/styles/pdfjs.css");
        const sa = read("src/styles/sentalign.css");

        const citeCss = read("src/styles/cite.css");
        expect(citeCss).toMatch(
            /\.reader-pop\s*\{[^}]*background:\s*var\(--bg-surface\)/,
        );
        expect(usages).toMatch(
            /\.cite-ref\s*\{[^}]*color:\s*var\(--page-accent\)/,
        );
        expect(panes).toMatch(
            /\.chunk-badge\s*\{[^}]*color:\s*var\(--page-warn\)/,
        );
        expect(panes.match(/\.katex-error\s*\{/g)).toHaveLength(1);
        expect(panes).toContain("var(--page-sel-bg)");
        expect(inspect).not.toContain("var(--accent");
        expect(inspect).toContain("var(--page-accent)");
        expect(selsys).toMatch(/\.sb\.cur\s*\{[^}]*var\(--page-accent\)/);
        expect(selsys).toMatch(/\.sb\.sel\s*\{[^}]*var\(--page-warn\)/);
        expect(guide).toMatch(
            /\.guide\s*\{[^}]*background:\s*var\(--page-bg-color\)/,
        );
        expect(guide).toMatch(
            /\.guide-empty\s+\.tb-btn:hover:not\(:disabled\)\s*\{[^}]*var\(--page-accent\)/,
        );
        expect(appearance).toMatch(
            /\.paper-dialog\s*\{[^}]*border:\s*1px solid var\(--border-strong\)/,
        );
        expect(pdfjs).toContain("var(--page-line)");
        expect(pdfjs).toContain("var(--page-sel-bg)");
        expect(pdfjs).toContain("--highlight-bg-color:");
        expect(pdfjs).toContain("--highlight-selected-bg-color:");
        expect(sa).toContain("--sa-accent: var(--page-accent);");
        expect(sa).toContain("--sa-peer: var(--page-warn);");
    });
});
