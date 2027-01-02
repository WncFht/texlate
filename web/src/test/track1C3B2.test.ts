// @vitest-environment jsdom
// Track 1C + 3B-2 回归测试：
//  - Icon.tsx 统一线性 SVG 图标（currentColor / aria-hidden）
//  - Discover 接入 RefTaskChip 实时本地任务态、搜索标题可点外链、坏图占位、高密度 .dense 与本地化 aria-label
//  - TaskProgress 千分位 tokens、运行细节警告计数徽标、.warn-code 与 3 点棋盘图例
//  - ReaderShell 加载骨架、splitPct 持久化与 [25, 75] 钳位、分栏条键盘 a11y、done 警告默认折叠

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import fs from "node:fs";
import path from "node:path";
import { render } from "solid-js/web";

const mocks = vi.hoisted(() => ({
    discoverFeed: vi.fn(),
    discoverSearch: vi.fn(),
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
            discoverFeed: mocks.discoverFeed,
            discoverSearch: mocks.discoverSearch,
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

import Icon from "../components/Icon";
import ProgressGrid from "../components/ProgressGrid";
import Discover from "../pages/Discover";
import TaskProgress from "../reader/chrome/TaskProgress";
import { foldedBannerLabel, HelpOverlay } from "../reader/chrome/ResultViews";
import {
    resolveZoomPercent,
    stepZoomPercent,
} from "../reader/state/commandBus";
import ReaderShell from "../reader/ReaderShell";
import { taskStore } from "../stores/tasks";
import { t } from "../i18n";
import { snap } from "./fakes";

const flush = () => new Promise((r) => setTimeout(r, 15));

let dispose: (() => void) | undefined;

beforeEach(() => {
    document.body.innerHTML = "";
    localStorage.clear();
    sessionStorage.clear();
    mocks.discoverFeed.mockReset().mockResolvedValue({ papers: [] });
    mocks.discoverSearch.mockReset().mockResolvedValue([]);
    mocks.tasks.mockReset().mockResolvedValue([]);
    mocks.snapshot
        .mockReset()
        .mockResolvedValue(snap("t_load", { status: "done" }));
    mocks.reader.mockReset().mockImplementation(() => new Promise(() => {}));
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
});

describe("Icon 共享 SVG 图标", () => {
    it("输出 14px 线性 currentColor SVG 且 aria-hidden=true", () => {
        dispose = render(() => Icon({ name: "retry" }), document.body);
        const svg = document.body.querySelector("svg.tx-icon");
        expect(svg).not.toBeNull();
        expect(svg?.getAttribute("width")).toBe("14");
        expect(svg?.getAttribute("stroke")).toBe("currentColor");
        expect(svg?.getAttribute("fill")).toBe("none");
        expect(svg?.getAttribute("aria-hidden")).toBe("true");
    });
});

describe("Discover 实时任务态与布局", () => {
    it("卡片显示 RefTaskChip 实时态、坏图退回 arXiv ID 占位、高密度标记 dense、本地化 aria-label", async () => {
        mocks.tasks.mockResolvedValue([
            snap("t_done_1", {
                status: "done",
                arxiv_id: "2501.00001",
            }),
        ]);
        await taskStore.refresh();

        mocks.discoverFeed.mockResolvedValue({
            papers: [
                {
                    universal_paper_id: "2501.00001",
                    title: "Translated Paper",
                    image_url: "https://img.test/bad.png",
                    feed_description: "A paper description",
                },
                {
                    universal_paper_id: "2501.00002",
                    title: "Fresh Paper",
                },
            ],
        });

        dispose = render(() => Discover(), document.body);
        await vi.waitFor(() => {
            expect(document.body.querySelectorAll(".ax-card").length).toBe(2);
        });

        // 本地化控件 aria-label（无硬编码 "sort"/"interval"/"−"/"+"）
        const groups = [
            ...document.body.querySelectorAll(".disc-controls [role='group']"),
        ].map((el) => el.getAttribute("aria-label"));
        expect(groups).not.toContain("sort");
        expect(groups).not.toContain("interval");
        expect(groups[0]).toBe(t.discover.sort);
        expect(groups[1]).toBe(t.discover.interval);

        const denBtns = [
            ...document.body.querySelectorAll<HTMLButtonElement>(".ax-den-btn"),
        ];
        expect(denBtns[0]?.getAttribute("aria-label")).toBe(
            `${t.discover.density} −`,
        );
        expect(denBtns[1]?.getAttribute("aria-label")).toBe(
            `${t.discover.density} +`,
        );

        // 已译论文显示打开译文链接，未译论文显示翻译按钮
        const cards = [...document.body.querySelectorAll(".ax-card")];
        const doneChip = cards[0]?.querySelector("a.ref-task-chip.is-done");
        expect(doneChip?.textContent).toContain(t.cite.openZh);
        expect(doneChip?.getAttribute("href")).toContain("#/reader/t_done_1");

        const idleChip = cards[1]?.querySelector("button.ref-task-chip");
        expect(idleChip?.textContent).toContain(t.cite.translate);

        // 缩略图加载失败 → 切换 16:9 arXiv ID 占位框
        const img = cards[0]?.querySelector("img.ax-thumb");
        expect(img).not.toBeNull();
        img?.dispatchEvent(new Event("error"));
        await flush();
        expect(cards[0]?.querySelector("img.ax-thumb")).toBeNull();
        expect(cards[0]?.querySelector(".ax-thumb-ph")?.textContent).toBe(
            "2501.00001",
        );

        // 密度调到 5 → 网格写 data-cols="5"、保留 .dense 类且无死属性 data-dense
        denBtns[1]?.click(); // 3 -> 4
        denBtns[1]?.click(); // 4 -> 5
        await flush();
        const grid = document.body.querySelector(".ax-grid");
        expect(grid?.getAttribute("data-cols")).toBe("5");
        expect(grid?.hasAttribute("data-dense")).toBe(false);
        expect(grid?.classList.contains("dense")).toBe(true);
    });

    it("搜索结果标题为可点击 arXiv 外链并带 RefTaskChip", async () => {
        mocks.discoverSearch.mockResolvedValue([
            {
                paperId: "2501.00001",
                title: "Hit Paper",
                snippet: "A snippet",
            },
        ]);
        dispose = render(() => Discover(), document.body);
        const inp = document.body.querySelector(
            ".disc-search",
        ) as HTMLInputElement;
        inp.value = "Hit";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await vi.waitFor(
            () => {
                expect(document.body.querySelectorAll(".disc-hit").length).toBe(
                    1,
                );
            },
            { timeout: 1000 },
        );
        const link = document.body.querySelector(
            "a.disc-hit-title",
        ) as HTMLAnchorElement;
        expect(link.getAttribute("href")).toBe(
            "https://arxiv.org/abs/2501.00001",
        );
        expect(link.getAttribute("target")).toBe("_blank");
        expect(link.getAttribute("rel")).toBe("noopener");
        expect(
            document.body.querySelector(".disc-hit .ref-task-chip"),
        ).not.toBeNull();
    });

    it("24 条混入 2 条非 arXiv slug 时过滤卡片但不误判尾页", async () => {
        const valid = Array.from({ length: 22 }, (_, i) => ({
            universal_paper_id: `2612.${String(40000 + i)}`,
            title: `Paper ${i}`,
        }));
        mocks.discoverFeed.mockResolvedValue({
            papers: [
                {
                    universal_paper_id: "2612.waiter",
                    canonical_id: "2612.waiterv1",
                    title: "Waiter Blog",
                },
                ...valid,
                {
                    universal_paper_id:
                        "2612.weight-space-programming-compilation",
                    title: "Weight Space Blog",
                },
            ],
        });
        dispose = render(() => Discover(), document.body);
        const inp = document.body.querySelector(
            ".disc-search",
        ) as HTMLInputElement;
        inp.value = "";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        const viewsBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(".task-chip"),
        ].find((b) => b.textContent === t.discover.sorts.views);
        viewsBtn?.click();

        await vi.waitFor(() => {
            expect(document.body.querySelectorAll(".ax-card").length).toBe(22);
        });
        const text = document.body.textContent ?? "";
        expect(text).not.toContain("Waiter Blog");
        expect(text).not.toContain("Weight Space Blog");
        expect(
            document.body.querySelector(".disc-more button")?.textContent,
        ).toBe(t.discover.loadMore);
    });

    it("非 arXiv 搜索结果不生成 arxiv.org 链接与翻译按钮", async () => {
        mocks.discoverSearch.mockResolvedValue([
            {
                paperId: "2612.waiter",
                title: "Waiter Post",
                snippet: "Not on arXiv",
            },
            {
                paperId: "2612.weight-space-programming-compilation",
                link: "https://www.alphaxiv.org/abs/2612.weight-space-programming-compilation",
                title: "Weight Space Post",
            },
        ]);
        dispose = render(() => Discover(), document.body);
        const inp = document.body.querySelector(
            ".disc-search",
        ) as HTMLInputElement;
        inp.value = "waiter";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await vi.waitFor(
            () => {
                expect(document.body.querySelectorAll(".disc-hit").length).toBe(
                    2,
                );
            },
            { timeout: 1000 },
        );
        const links = [
            ...document.body.querySelectorAll<HTMLAnchorElement>(
                "a.disc-hit-title",
            ),
        ];
        expect(links[0]?.getAttribute("href")).toBe(
            "https://www.alphaxiv.org/abs/2612.waiter",
        );
        expect(links[1]?.getAttribute("href")).toBe(
            "https://www.alphaxiv.org/abs/2612.weight-space-programming-compilation",
        );
        expect(
            document.body.querySelectorAll(".disc-hit .ref-task-chip"),
        ).toHaveLength(0);
        // 清空搜索避免污染后续用例
        inp.value = "";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
    });
});

it("发现页优先呈现已有译文，外部搜索失败时仍能直接阅读", async () => {
    mocks.tasks.mockResolvedValue([
        snap("t_local", {
            title: "Local result",
            readable: true,
            last_read_at: 123,
        }),
    ]);
    await taskStore.refresh();
    mocks.discoverSearch.mockRejectedValue(new Error("offline"));
    dispose = render(() => Discover(), document.body);
    const input = document.querySelector<HTMLInputElement>(".disc-search")!;
    input.value = "local result";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    expect(
        document.querySelector(".disc-local")?.getAttribute("href"),
    ).toContain("#/reader/t_local");
    await vi.waitFor(() =>
        expect(document.querySelector(".disc-empty")?.textContent).toBe(
            t.discover.failed,
        ),
    );
    expect(document.querySelector(".disc-local")?.textContent).toContain(
        t.home.resume,
    );
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
});

describe("TaskProgress 细节与图例", () => {
    it("降级后显示快照计数，仍能从第 577 格定位最后的失败日志", () => {
        const chunkItems = Array.from({ length: 577 }, (_, seq) => ({
            seq,
            status: seq === 576 ? ("failed" as const) : ("pending" as const),
        }));
        dispose = render(
            () =>
                TaskProgress({
                    title: "Demo",
                    task: snap("t_poll", {
                        status: "translating",
                        counters: { done: 540, total: 577, failed: 1 },
                    }),
                    live: {
                        transport: "polling",
                        chunk: {
                            done: 501,
                            total: 577,
                            cached: 0,
                            failed: 1,
                            items: [],
                        },
                        chunkItems,
                        stages: [],
                        logs: [{ line: "seq=576 failed" }],
                        warnings: [],
                    },
                    onCancel: () => {},
                }),
            document.body,
        );
        expect(document.querySelector(".stat-strip")?.textContent).toContain(
            "540/577",
        );
        expect(document.querySelector(".progress-grid-meta")).toBeNull();
        const line = document.querySelector<HTMLElement>(".log-line")!;
        line.scrollIntoView = vi.fn();
        document
            .querySelector<HTMLElement>('.progress-grid [data-seq="576"]')!
            .click();
        expect(
            document.querySelector<HTMLDetailsElement>(".log-drawer")!.open,
        ).toBe(true);
        expect(line.classList.contains("hit")).toBe(true);
    });

    it("Tokens 千分位、运行细节警告徽标、.warn-code 与 3 点图例", () => {
        dispose = render(
            () =>
                TaskProgress({
                    title: "Demo",
                    task: snap("t_prog", {
                        status: "translating",
                        progress: 50,
                        counters: {
                            done: 4,
                            total: 10,
                            cached: 1,
                            failed: 1,
                            tokens: 123456,
                        },
                    }),
                    live: {
                        transport: "live",
                        chunk: {
                            done: 4,
                            total: 10,
                            cached: 1,
                            failed: 1,
                            items: [],
                        },
                        chunkItems: [],
                        stages: [],
                        logs: [],
                        warnings: [
                            { code: "latex_warn", message: "missing font" },
                            { code: "", message: "[fallback] used raw" },
                        ],
                    },
                    onCancel: () => {},
                }),
            document.body,
        );

        expect(document.body.textContent).toContain("123,456");
        expect(
            document.body.querySelector(".tp-details-warn-badge")?.textContent,
        ).toBe("2");
        const codes = [
            ...document.body.querySelectorAll(".warn-list .warn-code"),
        ].map((el) => el.textContent);
        expect(codes).toEqual(["latex_warn", "fallback"]);
        expect(
            document.body.querySelectorAll(".tp-grid-legend .lg-dot"),
        ).toHaveLength(3);
    });

    it("实时 In/Out 与前缀缓存统计，复用段为 0 时隐藏、>0 时显示，且回落至 task.usage", () => {
        const statsText = () =>
            [...document.body.querySelectorAll(".stat-strip .stat")].map(
                (el) =>
                    `${el.querySelector("dt")?.textContent}:${el.querySelector("dd")?.textContent}`,
            );

        // 实时 chunk 带 token 拆分且 cached === 0 → 隐藏复用段，显示输入/输出与前缀缓存
        dispose = render(
            () =>
                TaskProgress({
                    title: "Demo",
                    task: snap("t_live_tok", {
                        status: "translating",
                        counters: {
                            done: 4,
                            total: 10,
                            cached: 0,
                            failed: 0,
                            tokens: 12000,
                        },
                    }),
                    live: {
                        transport: "live",
                        chunk: {
                            done: 4,
                            total: 10,
                            cached: 0,
                            failed: 0,
                            items: [],
                            prompt_tokens: 10000,
                            completion_tokens: 2000,
                            cached_tokens: 6000,
                        },
                        chunkItems: [],
                        stages: [],
                        logs: [],
                        warnings: [],
                    },
                    onCancel: () => {},
                }),
            document.body,
        );
        const rows = statsText();
        expect(rows).not.toContainEqual(
            expect.stringContaining(`${t.progress.cached}:`),
        );
        expect(rows).toContain(`${t.progress.tokensIo}:10.0k / 2.00k`);
        expect(rows).toContain(`${t.progress.promptCache}:60%`);
        const titles = [
            ...document.body.querySelectorAll<HTMLElement>(".stat-strip dd"),
        ].map((el) => el.title);
        expect(titles).toContain(
            t.progress.tokensIoTitle
                .replace("{in}", "10,000")
                .replace("{out}", "2,000")
                .replace("{total}", "12,000"),
        );
        expect(titles).toContain(
            t.progress.promptCacheTitle
                .replace("{cached}", "6,000")
                .replace("{prompt}", "10,000"),
        );
        expect(document.querySelector(".progress-grid-meta")).toBeNull();
        dispose();

        // polling 降级：stale live.chunk 落后于 counters.tokens → 回退总 Tokens；
        // 更鲜的 task.usage 胜出；cached_tokens > prompt_tokens 钳位至 100%
        dispose = render(
            () =>
                TaskProgress({
                    title: "Demo",
                    task: snap("t_poll_stale", {
                        status: "translating",
                        counters: {
                            done: 8,
                            total: 10,
                            cached: 0,
                            failed: 0,
                            tokens: 25000,
                        },
                    }),
                    live: {
                        transport: "polling",
                        chunk: {
                            done: 4,
                            total: 10,
                            cached: 0,
                            failed: 0,
                            items: [],
                            prompt_tokens: 10000,
                            completion_tokens: 2000,
                            cached_tokens: 15000,
                        },
                        chunkItems: [],
                        stages: [],
                        logs: [],
                        warnings: [],
                    },
                    onCancel: () => {},
                }),
            document.body,
        );
        expect(statsText()).toContain(`${t.progress.tokens}:25,000`);
        expect(statsText()).not.toContainEqual(
            expect.stringContaining(`${t.progress.promptCache}:`),
        );
        dispose();

        dispose = render(
            () =>
                TaskProgress({
                    title: "Demo",
                    task: snap("t_poll_usage", {
                        status: "compiling",
                        counters: {
                            done: 10,
                            total: 10,
                            cached: 0,
                            failed: 0,
                            tokens: 25000,
                        },
                        usage: {
                            model: "m",
                            calls: 4,
                            prompt_tokens: 20000,
                            completion_tokens: 5000,
                            cached_tokens: 24000,
                            cache_write_tokens: 0,
                            reasoning_tokens: 0,
                            truncated_calls: 0,
                            latency_s: 2,
                            by_stage: {},
                        },
                    }),
                    live: {
                        transport: "polling",
                        chunk: {
                            done: 4,
                            total: 10,
                            cached: 0,
                            failed: 0,
                            items: [],
                            prompt_tokens: 10000,
                            completion_tokens: 2000,
                            cached_tokens: 3000,
                        },
                        chunkItems: [],
                        stages: [],
                        logs: [],
                        warnings: [],
                    },
                    onCancel: () => {},
                }),
            document.body,
        );
        expect(statsText()).toContain(`${t.progress.tokensIo}:20.0k / 5.00k`);
        expect(statsText()).toContain(`${t.progress.promptCache}:100%`);
        dispose();

        // chunk 无 token 拆分 → 回落 task.usage；cached > 0 → 显示复用段
        dispose = render(
            () =>
                TaskProgress({
                    title: "Demo",
                    task: snap("t_usage_fb", {
                        status: "translating",
                        counters: {
                            done: 5,
                            total: 10,
                            cached: 2,
                            failed: 0,
                        },
                        usage: {
                            model: "m",
                            calls: 2,
                            prompt_tokens: 4000,
                            completion_tokens: 1000,
                            cached_tokens: 1000,
                            cache_write_tokens: 0,
                            reasoning_tokens: 0,
                            truncated_calls: 0,
                            latency_s: 1,
                            by_stage: {},
                        },
                    }),
                    live: {
                        transport: "polling",
                        chunk: {
                            done: 5,
                            total: 10,
                            cached: 2,
                            failed: 0,
                            items: [],
                        },
                        chunkItems: [],
                        stages: [],
                        logs: [],
                        warnings: [],
                    },
                    onCancel: () => {},
                }),
            document.body,
        );
        const fbRows = statsText();
        expect(fbRows).toContain(`${t.progress.cached}:2`);
        expect(fbRows).toContain(`${t.progress.tokensIo}:4.00k / 1.00k`);
        expect(fbRows).toContain(`${t.progress.promptCache}:25%`);
    });

    it("独立 ProgressGrid 保留 meta 行且复用段为 0 时隐藏", () => {
        dispose = render(
            () => ProgressGrid({ total: 4, done: 2, cached: 0, failed: 0 }),
            document.body,
        );
        const metaZero = document.querySelector(".progress-grid-meta");
        expect(metaZero?.textContent).toContain(`${t.progress.doneChunks} 2/4`);
        expect(metaZero?.textContent).not.toContain(t.progress.cached);
        dispose();

        dispose = render(
            () => ProgressGrid({ total: 4, done: 2, cached: 1, failed: 0 }),
            document.body,
        );
        const metaHit = document.querySelector(".progress-grid-meta");
        expect(metaHit?.textContent).toContain(`${t.progress.cached} 1`);
    });
});

describe("ReaderShell 骨架、分栏持久化/键盘与 done 警告折叠", () => {
    it("foldedBannerLabel 在 done 含警告时附加条数", () => {
        expect(foldedBannerLabel("done", 3)).toBe(`${t.reader.resultDone} (3)`);
        expect(foldedBannerLabel("partial", 3)).toBe(t.reader.resultPartial);
    });

    it("loading 态渲染阅读器骨架（toolbar + 双栏 shimmer + spinner）", async () => {
        dispose = render(
            () => ReaderShell({ taskId: "t_load" }),
            document.body,
        );
        await vi.waitFor(() => {
            expect(document.body.querySelector(".reader-skel")).not.toBeNull();
        });
        expect(document.body.querySelector(".reader-skel-bar")).not.toBeNull();
        expect(
            document.body.querySelectorAll(".reader-skel-pane"),
        ).toHaveLength(2);
    });

    it("splitPct 读取 localStorage 钳位 [25, 75]，方向键与 Shift 调整并持久化，done 警告默认折叠", async () => {
        localStorage.setItem("texlate.reader.splitPct", "0.95");
        const warnTask = snap("t_done_w", {
            status: "done",
            warnings: ["[latex_warn] warn 1", "[latex_warn] warn 2"],
        });
        mocks.snapshot.mockResolvedValue(warnTask);
        mocks.reader.mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "split", sync: true },
        });
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(
                JSON.stringify({
                    chunks: [{ seq: 0, en: "a", zh: "甲", status: "ok" }],
                }),
                { status: 200 },
            ),
        );

        dispose = render(
            () => ReaderShell({ taskId: "t_done_w" }),
            document.body,
        );
        await vi.waitFor(() => {
            expect(document.body.querySelector(".pane-divider")).not.toBeNull();
        });

        // done 含警告默认折叠成单行摘要条，含条数
        const banner = document.body.querySelector(".result-banner");
        expect(banner?.classList.contains("folded")).toBe(true);
        expect(banner?.querySelector(".rb-fold-line")?.textContent).toContain(
            "(2)",
        );

        // 分栏条被钳位在 75%，支持 ArrowLeft / Shift+ArrowLeft
        const divider = document.body.querySelector(
            ".pane-divider",
        ) as HTMLDivElement;
        expect(divider.tabIndex).toBe(0);
        expect(divider.getAttribute("aria-valuemin")).toBe("25");
        expect(divider.getAttribute("aria-valuemax")).toBe("75");
        expect(divider.getAttribute("aria-valuenow")).toBe("75");

        divider.dispatchEvent(
            new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }),
        );
        await flush();
        expect(divider.getAttribute("aria-valuenow")).toBe("73");
        expect(
            Number(localStorage.getItem("texlate.reader.splitPct")),
        ).toBeCloseTo(0.73, 4);

        divider.dispatchEvent(
            new KeyboardEvent("keydown", {
                key: "ArrowLeft",
                shiftKey: true,
                bubbles: true,
            }),
        );
        await flush();
        expect(divider.getAttribute("aria-valuenow")).toBe("68");
    });

    it("partial 终态横幅维持默认展开", async () => {
        mocks.snapshot.mockResolvedValue(
            snap("t_part", {
                status: "partial",
                warnings: ["[chunk_fail] oops"],
            }),
        );
        mocks.reader.mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "split", sync: true },
        });
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(
                JSON.stringify({
                    chunks: [{ seq: 0, en: "a", zh: "甲", status: "ok" }],
                }),
                { status: 200 },
            ),
        );

        dispose = render(
            () => ReaderShell({ taskId: "t_part" }),
            document.body,
        );
        await vi.waitFor(() => {
            expect(
                document.body.querySelector(".result-banner"),
            ).not.toBeNull();
        });
        expect(
            document.body
                .querySelector(".result-banner")
                ?.classList.contains("folded"),
        ).toBe(false);
    });
});

describe("缩放步进、HelpOverlay 句游标按键与阅读器 CSS 契约", () => {
    it("resolveZoomPercent 读取活动 PDF 真实 scale，stepZoomPercent 不反向跳变", () => {
        const pdfHandle = { session: { viewer: { currentScale: 1.38 } } };
        expect(resolveZoomPercent("page-width", pdfHandle)).toBe(138);
        expect(resolveZoomPercent("page-fit", pdfHandle)).toBe(138);
        expect(resolveZoomPercent("auto", pdfHandle)).toBe(138);
        expect(resolveZoomPercent("125%", pdfHandle)).toBe(125);
        expect(resolveZoomPercent("page-width", {})).toBe(100);

        expect(stepZoomPercent(138, 1)).toBe(150);
        expect(stepZoomPercent(138, -1)).toBe(125);
        expect(stepZoomPercent(220, 1)).toBe(250);
        expect(stepZoomPercent(220, -1)).toBe(200);
        expect(stepZoomPercent(320, 1)).toBeNull();
        expect(stepZoomPercent(320, -1)).toBe(300);
        expect(stepZoomPercent(40, -1)).toBeNull();
        expect(stepZoomPercent(40, 1)).toBe(50);
    });

    it("HelpOverlay 列出句游标 V 导航按键", () => {
        dispose = render(
            () => HelpOverlay({ open: () => true, onClose: () => {} }),
            document.body,
        );
        const text = document.body.textContent ?? "";
        expect(text).toContain(t.reader.helpCursor);
        for (const k of ["j/k", "h/l", "Enter", "t", "c/y", "Esc"]) {
            expect(text).toContain(k);
        }
        expect(text).not.toContain("HTML/DOM");
    });

    it("浮层抬升统一 var(--bg-surface)+var(--shadow-pop)，分栏握把、横幅限高与窄屏等分生效", () => {
        const readCss = (name: string) =>
            fs.readFileSync(
                path.resolve(process.cwd(), "src/styles", name),
                "utf8",
            );
        const cite = readCss("cite.css");
        expect(cite).toMatch(
            /\.reader-pop\s*\{[^}]*background:\s*var\(--bg-surface\);[^}]*box-shadow:\s*var\(--shadow-pop\);/s,
        );
        expect(cite).toMatch(
            /\.nav-chip\s*\{[^}]*background:\s*var\(--bg-surface\);[^}]*box-shadow:\s*var\(--shadow-pop\);/s,
        );
        expect(cite).not.toContain("@media (max-width: 1200px)");
        expect(cite).toMatch(
            /\.panes:has\(\.nav-chip\) \.pane-slot \.jump-back\s*\{\s*bottom:\s*66px;\s*\}/s,
        );

        // .latex-card 公共卡片壳样式已收敛至 cite.css 的 .reader-pop
        const copyLatex = readCss("copylatex.css");
        expect(copyLatex).toContain(".latex-card");
        expect(copyLatex).not.toMatch(/\.latex-card\s*\{[^}]*box-shadow:/s);

        const reader = readCss("reader.css");
        expect(reader).toContain(".pane-divider::after");
        expect(reader).toContain(".pane-divider:focus-visible");
        expect(reader).toContain("flex-grow: var(--split-grow, 1)");
        const mobileTail = reader.slice(
            reader.indexOf("@media (max-width: 640px)"),
        );
        expect(mobileTail).toMatch(
            /\.panes:not\(\.single\) \.pane-slot\s*\{\s*flex-grow:\s*1;/s,
        );

        const obs = readCss("observability.css");
        expect(obs).toMatch(
            /\.result-banner\s*\{[^}]*max-height:\s*36vh;[^}]*overflow-y:\s*auto;/s,
        );
        expect(obs).toMatch(
            /\.result-banner \.rb-fold\s*\{[^}]*position:\s*sticky;/s,
        );
    });

    it("ReaderShell 通过 --split-grow 控制分栏比例", async () => {
        localStorage.setItem("texlate.reader.splitPct", "0.3");
        mocks.snapshot.mockResolvedValue(snap("t_split", { status: "done" }));
        mocks.reader.mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "split", sync: true },
        });
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(
                JSON.stringify({
                    chunks: [{ seq: 0, en: "a", zh: "甲", status: "ok" }],
                }),
                { status: 200 },
            ),
        );

        dispose = render(
            () => ReaderShell({ taskId: "t_split" }),
            document.body,
        );
        await vi.waitFor(() => {
            expect(document.body.querySelectorAll(".pane-slot")).toHaveLength(
                2,
            );
        });
        const slots = [
            ...document.body.querySelectorAll<HTMLElement>(".pane-slot"),
        ];
        expect(slots[0]!.style.getPropertyValue("--split-grow")).toBe("0.3");
        expect(
            Number(slots[1]!.style.getPropertyValue("--split-grow")),
        ).toBeCloseTo(0.7, 4);
        expect(slots[0]!.style.flexGrow).toBe("");
    });
});
