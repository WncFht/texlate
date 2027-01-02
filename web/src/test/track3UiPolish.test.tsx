// @vitest-environment jsdom
// Track 3 前端像素级 UI 抛光回归测试：
// - formatStatsPill 紧凑格式（有 token 用量时省去引擎名，无用量时回退引擎名）
// - ReaderShell 统计弹层结构：.stats-pop-head > .pop-close 直接子级 + SVG 关闭图标
// - PopoverCard 视口顶边钳位 top >= 8 + ResizeObserver 撑高后自动重排与卸载断开
// - ChannelDrawer / ModelTable 统一 SVG 关闭图标与 .ch-mtable-scroll 横向滚动容器
// - 样式契约断言（reader / cite / panes / kbdhelp / settings / tasklist / progress / discover / select）

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "solid-js/web";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    snapshot: vi.fn(),
    reader: vi.fn(),
    files: vi.fn(),
    refsKept: vi.fn(),
    refsLookup: vi.fn(),
    putPosition: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const mod = await importOriginal<typeof import("../api/client")>();
    return {
        ...mod,
        api: {
            ...mod.api,
            tasks: mocks.tasks,
            snapshot: mocks.snapshot,
            reader: mocks.reader,
            files: mocks.files,
            refsKept: mocks.refsKept,
            refsLookup: mocks.refsLookup,
            putPosition: mocks.putPosition,
        },
    };
});

import ReaderShell, { formatStatsPill } from "../reader/ReaderShell";
import { cardPlacement, PopoverCard } from "../reader/cards/PopoverCard";
import ChannelDrawer from "../channels/ChannelDrawer";
import { blankDraft } from "../channels/model";
import { t } from "../i18n";
import { snap } from "./fakes";

let dispose: (() => void) | undefined;

const readCss = (name: string) =>
    readFileSync(resolve(process.cwd(), "src/styles", name), "utf8");

beforeEach(() => {
    document.body.innerHTML = "";
    localStorage.clear();
    sessionStorage.clear();
    mocks.tasks.mockReset().mockResolvedValue([]);
    mocks.snapshot.mockReset();
    mocks.reader.mockReset();
    mocks.files.mockReset().mockResolvedValue({ artifacts: {} });
    mocks.refsKept.mockReset().mockResolvedValue({ keys: [] });
    mocks.refsLookup.mockReset().mockResolvedValue({ meta: {} });
    mocks.putPosition.mockReset().mockResolvedValue(undefined);
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("Track 3: formatStatsPill 与 ReaderShell 统计弹层结构", () => {
    it("有 token 用量时输出紧凑用量与缓存命中率，省略引擎名；无用量时回退引擎名", () => {
        expect(
            formatStatsPill(
                {
                    tokens: 368_700,
                    prompt: 300_000,
                    completion: 68_700,
                    cacheHitRate: 0.612,
                },
                "hjfy-pdflatex",
            ),
        ).toBe("368.7k tok · 61%");

        expect(
            formatStatsPill(
                { tokens: 12_300, prompt: 0, completion: 12_300 },
                "xelatex",
            ),
        ).toBe("12.3k tok");

        expect(formatStatsPill({ tokens: 0 }, "hjfy-pdflatex")).toBe(
            "hjfy-pdflatex",
        );
        expect(formatStatsPill(null, null)).toBe("");
    });

    it("ReaderShell 顶栏统计按钮使用 .tb-stats-text，统计弹层关闭按钮直挂 .stats-pop-head 且为 SVG 图标", async () => {
        mocks.snapshot.mockResolvedValue(
            snap("t_stats", {
                status: "done",
                published_engine: "hjfy-pdflatex",
                model: "very-long-model-identifier-for-truncation-check",
                counters: { tokens: 368_700 },
                usage: {
                    prompt_tokens: 300_000,
                    completion_tokens: 68_700,
                    cached_tokens: 183_000,
                },
            }),
        );
        mocks.reader.mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "split", sync: true },
        });
        vi.spyOn(globalThis, "fetch").mockImplementation(() =>
            Promise.resolve(
                new Response(
                    JSON.stringify({
                        chunks: [{ seq: 0, en: "a", zh: "甲", status: "ok" }],
                    }),
                    { status: 200 },
                ),
            ),
        );

        dispose = render(
            () => ReaderShell({ taskId: "t_stats" }),
            document.body,
        );
        await vi.waitFor(() => {
            expect(
                document.querySelector(".tb-stats"),
                document.body.innerHTML,
            ).not.toBeNull();
        });

        const statsBtn =
            document.querySelector<HTMLButtonElement>(".tb-stats")!;
        expect(
            statsBtn.querySelector(".tb-stats-text")?.textContent?.trim(),
        ).toBe("368.7k tok · 61%");

        statsBtn.click();
        await vi.waitFor(() => {
            expect(document.querySelector(".stats-pop-head")).not.toBeNull();
        });

        const directClose = document.querySelector<HTMLButtonElement>(
            ".stats-pop-head > .pop-close",
        );
        expect(directClose).not.toBeNull();
        expect(document.querySelector(".stats-pop-meta .pop-close")).toBeNull();
        expect(directClose!.querySelector("svg.tx-icon")).not.toBeNull();
        expect(directClose!.textContent?.trim()).toBe("");

        // 截断的模型名 tooltip 包含完整模型 ID
        const modelEl =
            document.querySelector<HTMLSpanElement>(".stats-pop-model")!;
        expect(modelEl).not.toBeNull();
        expect(modelEl.getAttribute("title")).toBe(
            `${t.reader.statsModel}: very-long-model-identifier-for-truncation-check`,
        );
    });
});

describe("Track 3: PopoverCard 视口钳位与 ResizeObserver", () => {
    it("cardPlacement 在超高卡片与极矮视口下始终钳位 top >= 8", () => {
        const p = cardPlacement(
            { left: 40, right: 120, top: 200, bottom: 220 },
            600,
            1000,
            400,
        );
        expect(p.top).toBe(8);
        expect(p.left).toBeGreaterThanOrEqual(8);
    });

    it("PopoverCard 挂载后挂接 ResizeObserver，异步撑高时重算放置并钳位 top >= 8，卸载时断开", async () => {
        Object.defineProperty(window, "innerWidth", {
            configurable: true,
            value: 1000,
        });
        Object.defineProperty(window, "innerHeight", {
            configurable: true,
            value: 500,
        });

        const callbacks: ResizeObserverCallback[] = [];
        const observed: Element[] = [];
        const disconnect = vi.fn();
        class FakeResizeObserver {
            constructor(cb: ResizeObserverCallback) {
                callbacks.push(cb);
            }
            observe(target: Element) {
                observed.push(target);
            }
            unobserve() {}
            disconnect() {
                disconnect();
            }
        }
        vi.stubGlobal("ResizeObserver", FakeResizeObserver);

        let cardH = 120;
        let cardEl!: HTMLDivElement;

        dispose = render(
            () => (
                <PopoverCard
                    rect={{ left: 100, right: 180, top: 300, bottom: 320 }}
                    class="cite-card"
                    ariaLabel="test-popover"
                    ref={(el) => {
                        cardEl = el;
                        Object.defineProperty(el, "offsetHeight", {
                            configurable: true,
                            get: () => cardH,
                        });
                    }}
                >
                    <span>content</span>
                </PopoverCard>
            ),
            document.body,
        );

        await Promise.resolve();
        expect(observed).toContain(cardEl);
        expect(cardEl.dataset.placement).toBe("bottom");
        expect(cardEl.style.top).toBe("326px");

        // 异步元信息把卡片撑高到 600px（大于 500px 视口）→ 钳位 top = 8px
        cardH = 600;
        expect(callbacks.length).toBeGreaterThan(0);
        callbacks[callbacks.length - 1]!([], {} as ResizeObserver);
        expect(parseFloat(cardEl.style.top)).toBeGreaterThanOrEqual(8);
        expect(cardEl.style.top).toBe("8px");

        dispose();
        dispose = undefined;
        expect(disconnect).toHaveBeenCalledTimes(1);
    });
});

describe("Track 3: ChannelDrawer 与 ModelTable 关闭图标及横滚容器", () => {
    it("ChannelDrawer 关闭按钮与 ModelTable 行删除按钮均使用 SVG 图标，表格包裹 .ch-mtable-scroll", () => {
        const draft = {
            ...blankDraft(),
            models: [
                {
                    model: "gpt-4o",
                    redirect_model: "",
                    enabled: true,
                    max_concurrency: null,
                    reasoning_effort: "" as const,
                },
            ],
        };

        dispose = render(
            () => (
                <ChannelDrawer
                    draft={draft}
                    channels={[]}
                    presets={[]}
                    busy={false}
                    reportOf={() => null}
                    onUpdate={vi.fn()}
                    onSave={vi.fn()}
                    onClose={vi.fn()}
                    onMessage={vi.fn()}
                />
            ),
            document.body,
        );

        const drawerClose = document.querySelector<HTMLButtonElement>(".ch-x")!;
        expect(drawerClose).not.toBeNull();
        expect(drawerClose.getAttribute("title")).toBeTruthy();
        expect(drawerClose.querySelector("svg.tx-icon")).not.toBeNull();
        expect(drawerClose.textContent?.trim()).toBe("");

        // 切到「模型」分节
        const navBtns =
            document.querySelectorAll<HTMLButtonElement>(".ch-nav-item");
        navBtns[2]!.click();

        expect(
            document.querySelector(".ch-mtable-scroll > table.ch-mtable"),
        ).not.toBeNull();
        const ops =
            document.querySelectorAll<HTMLButtonElement>(".ch-rowops .ch-op");
        const delBtn = ops[ops.length - 1]!;
        expect(delBtn.querySelector("svg.tx-icon")).not.toBeNull();
        expect(delBtn.textContent?.trim()).toBe("");
    });
});

describe("Track 3: CSS 响应式与防裁切契约", () => {
    it("各样式表包含关键防溢出与窄屏适配规则", () => {
        const reader = readCss("reader.css");
        expect(reader).toContain(".tb-stats-text");
        expect(reader).toContain(".stats-pop-head > .pop-close");
        expect(reader).toContain(".reader-toolbar .tb-stats");
        expect(reader.indexOf(".reader-toolbar .tb-stats")).toBeGreaterThan(
            reader.indexOf(".reader-toolbar .tb-btn"),
        );
        expect(reader).toContain("max-width: 170px");
        expect(reader).toMatch(
            /@media \(max-width: 1399px\)\s*\{\s*\.reader-toolbar \.tb-stats\s*\{\s*max-width:\s*140px;/s,
        );

        const cite = readCss("cite.css");
        expect(cite).toMatch(/\.cite-card-foot\s*\{[^}]*flex-wrap:\s*wrap/s);

        const panes = readCss("panes.css");
        expect(panes).toContain("max-width: calc(100% - 24px)");
        expect(panes).toContain("flex: 1 1 110px");
        expect(panes).not.toContain("width: min(170px, 100%)");

        const kbdhelp = readCss("kbdhelp.css");
        expect(kbdhelp).toContain("min-width: min(280px, calc(100vw - 32px))");
        expect(kbdhelp).toContain("max-width: min(440px, calc(100vw - 32px))");
        expect(kbdhelp).toContain("max-height: calc(100dvh - 32px)");

        const settings = readCss("settings.css");
        expect(settings).toMatch(/\.ch-mtable-scroll\s*\{[^}]*flex:\s*none;/s);
        expect(settings).toMatch(/\.ch-mtools\s*\{[^}]*flex-wrap:\s*wrap;/s);
        expect(settings).toMatch(/\.ch-mbatch\s*\{[^}]*flex-wrap:\s*wrap;/s);
        expect(settings).toMatch(
            /\.ch-op\s*\{[^}]*min-width:\s*24px;[^}]*height:\s*24px;/s,
        );
        expect(settings).toMatch(/\.ch-x\s*\{[^}]*flex:\s*none;/s);
        expect(settings).toContain(".ch-x:hover:not(:disabled)");
        expect(settings).toContain(".ch-x:disabled");
        expect(settings).toContain("max-width: 48%");
        expect(settings).toMatch(/@media \(max-width: 640px\)/);

        const tasklist = readCss("tasklist.css");
        expect(tasklist).toContain(".task-maint .retry-menu");
        const tasklistMobile = tasklist.slice(
            tasklist.indexOf("@media (max-width: 640px)"),
        );
        expect(tasklistMobile).toMatch(
            /\.task-maint\s*\{\s*margin-left:\s*auto;/s,
        );
        expect(tasklistMobile).toMatch(
            /\.task-maint \.retry-menu\s*\{\s*max-width:\s*calc\(100vw - 32px\);/s,
        );
        expect(tasklist).not.toMatch(
            /\.task-maint \.retry-menu\s*\{[^}]*left:\s*0;/s,
        );
        expect(tasklist).toContain("flex-wrap: wrap");

        const progress = readCss("progress.css");
        expect(progress).toContain("@media (max-width: 640px)");

        const discover = readCss("discover.css");
        expect(discover).toMatch(
            /@media \(max-width: 640px\)\s*\{[^}]*\.disc-search/s,
        );

        const primitives = readCss("primitives.css");
        expect(primitives).toContain("gap: 4px");
    });
});
