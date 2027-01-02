// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { paperName } from "../theme/catalog";
import { readerPalette } from "../theme/palette";
import {
    applyInterfaceTheme,
    paperTheme,
    uiPalette,
    uiTheme,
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

afterEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    uiPalette.set("studio");
    uiTheme.set("auto");
    paperTheme.set("auto");
    document.documentElement.removeAttribute("style");
    delete document.documentElement.dataset.palette;
    delete document.documentElement.dataset.theme;
    document.head.querySelector('meta[name="theme-color"]')?.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("themeTokens: meta theme-color 与偏好同步边界", () => {
    it("applyInterfaceTheme 同步 meta[name=theme-color] 为当前色板的 --bg-canvas", () => {
        const meta = document.createElement("meta");
        meta.setAttribute("name", "theme-color");
        meta.setAttribute("content", "#000000");
        document.head.append(meta);

        const cases = [
            ["studio", "light", "#f9fafb"],
            ["studio", "dark", "#121418"],
            ["classic", "light", "#f5f1e8"],
            ["onedark", "dark", "#282c34"],
        ] as const;
        for (const [palette, scheme, expected] of cases) {
            uiPalette.set(palette);
            uiTheme.set(scheme);
            applyInterfaceTheme(document.documentElement);
            expect(meta.getAttribute("content"), `${palette}/${scheme}`).toBe(
                expected,
            );
        }
    });

    it("无效的 localStorage 存储值经 refresh 回退到默认偏好", () => {
        localStorage.setItem("texlate-ui-palette", "nonexistent");
        localStorage.setItem("texlate-ui-theme", "sepia");
        localStorage.setItem("texlate-paper-theme", "legacy-paper");

        uiPalette.refresh();
        uiTheme.refresh();
        paperTheme.refresh();

        expect(uiPalette.get()).toBe("studio");
        expect(uiTheme.get()).toBe("auto");
        expect(paperTheme.get()).toBe("auto");
    });

    it("watchAppearance 忽略非 localStorage storage 事件与非 persisted pageshow，支持 key=null 与 bfcache 恢复", async () => {
        vi.resetModules();
        const media = Object.assign(new EventTarget(), { matches: false });
        vi.stubGlobal("matchMedia", () => media);
        const pref = await import("../theme/preferences");
        const dispose = pref.watchAppearance();
        try {
            pref.uiPalette.set("classic");
            pref.uiTheme.set("light");
            pref.paperTheme.set("sepia");

            // 非 localStorage 的 storage 事件不应触发刷新
            localStorage.setItem("texlate-ui-palette", "onedark");
            window.dispatchEvent(
                new StorageEvent("storage", {
                    key: "texlate-ui-palette",
                    storageArea: sessionStorage,
                }),
            );
            expect(pref.uiPalette.get()).toBe("classic");

            // key === null（跨标签 clear）应刷新全部三项偏好
            localStorage.clear();
            window.dispatchEvent(
                new StorageEvent("storage", {
                    key: null,
                    storageArea: localStorage,
                }),
            );
            expect(pref.uiPalette.get()).toBe("studio");
            expect(pref.uiTheme.get()).toBe("auto");
            expect(pref.paperTheme.get()).toBe("auto");

            // persisted: false 的 pageshow 不应重读系统明暗或偏好
            localStorage.setItem("texlate-ui-palette", "primer");
            localStorage.setItem("texlate-paper-theme", "mocha");
            media.matches = true;
            window.dispatchEvent(
                new PageTransitionEvent("pageshow", { persisted: false }),
            );
            expect(pref.uiPalette.get()).toBe("studio");
            expect(pref.paperTheme.get()).toBe("auto");

            // persisted: true 的 pageshow（bfcache 恢复）应同步全部偏好与系统明暗
            window.dispatchEvent(
                new PageTransitionEvent("pageshow", { persisted: true }),
            );
            expect(pref.uiPalette.get()).toBe("primer");
            expect(pref.paperTheme.get()).toBe("mocha");
            expect(pref.interfaceScheme()).toBe("dark");
        } finally {
            dispose();
            vi.resetModules();
        }
    });

    it("paperName 与 readerPalette(null) 覆盖原色回退与命名主题标签", () => {
        expect(paperName("auto")).toBeTruthy();
        expect(paperName("none")).toBeTruthy();
        expect(paperName("sepia")).toBeTruthy();
        expect(paperName("onedark")).toBe("One Dark Pro");

        const orig = readerPalette(null);
        expect(orig.scheme).toBe("light");
        expect(orig.renderMode).toBe("none");
        expect(orig.style["--page-bg-color"]).toBe("#ffffff");
        expect(orig.style["--gutter"]).toBe("var(--gutter-native)");
    });

    it("primitives.css 对全局 select 默认启用 base-select 弹层皮肤，不依赖 opt-in 类名", () => {
        const css = readFileSync(
            resolve(process.cwd(), "src/styles/primitives.css"),
            "utf8",
        );
        expect(css).toContain("@supports (appearance: base-select)");
        expect(css).toMatch(
            /^\s*select,\s*\n\s*select::picker\(select\)\s*\{/m,
        );
        expect(css).not.toMatch(/select\.tx-select/);
    });
});
