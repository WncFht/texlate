// @vitest-environment jsdom
// Phase 2 核心架构契约单测：
//   1. taskStore.patchCore 双槽同步（summaries + details）与 resetLive reconcile 清槽
//   2. overlayHost 三槽正交（lightbox 独立、activeCard 互斥）、closeHiddenOverlays 与完整 8 层 EscStack 塌陷序
//   3. AnyHandle 封闭判别联合与 el: null / bodyEl: null 无异常退化（capturePos / scrollTopFor / jumpTo）
//   4. 单轨 SentMapIndex 与 pdfSentOverlay.pointFromClient 帧级指针缓存命中与 scroll/scalechanging 失效

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot } from "solid-js";

import { api } from "../api/client";
import { ESC_ORDER } from "../reader/cmd/keymap";
import { capturePos, jumpTo, scrollTopFor } from "../reader/logic/sync";
import type { AnyHandle } from "../reader/panes/handles";
import {
    buildSentMapIndex,
    createPdfSentOverlay,
    type PdfOverlayEventBus,
} from "../reader/pdf/pdfSentOverlay";
import { createOverlayHost } from "../reader/state/overlayHost";
import { taskStore } from "../stores/tasks";
import { snap } from "./fakes";

const makeBus = () => {
    const handlers = new Map<
        string,
        Set<(e: { pageNumber?: number }) => void>
    >();
    const bus: PdfOverlayEventBus = {
        on(ev, fn) {
            let s = handlers.get(ev);
            if (!s) {
                s = new Set();
                handlers.set(ev, s);
            }
            s.add(fn);
        },
        off(ev, fn) {
            handlers.get(ev)?.delete(fn);
        },
    };
    return {
        bus,
        dispatch(ev: string, payload: { pageNumber?: number } = {}) {
            for (const fn of handlers.get(ev) ?? []) fn(payload);
        },
    };
};

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
});

describe("Phase 2: taskStore patchCore 双槽同步与 resetLive reconcile", () => {
    it("patchCore 同步更新 summaries 与 details，upsertDetail 将标量核心字段同步至已存在 summary", async () => {
        const s0 = snap("p2_sync", {
            status: "translating",
            progress: 10,
            message: "init",
            last_seq: 1,
            shareable: false,
        });
        vi.spyOn(api, "tasks").mockResolvedValueOnce([s0]);
        await taskStore.refresh();
        taskStore.upsertDetail(s0);

        taskStore.patchCore("p2_sync", {
            progress: 75,
            message: "compiling",
            status: "compiling",
            shareable: true,
        });

        expect(taskStore.summary("p2_sync")).toMatchObject({
            progress: 75,
            message: "compiling",
            status: "compiling",
            shareable: true,
        });
        expect(taskStore.detail("p2_sync")).toMatchObject({
            progress: 75,
            message: "compiling",
            status: "compiling",
            shareable: true,
        });

        // upsertDetail 回写更新摘要槽核心字段
        taskStore.upsertDetail(
            snap("p2_sync", {
                status: "done",
                progress: 100,
                last_seq: 5,
                readable: true,
                shareable: true,
            }),
        );
        expect(taskStore.summary("p2_sync")?.status).toBe("done");
        expect(taskStore.summary("p2_sync")?.readable).toBe(true);
        expect(taskStore.detail("p2_sync")?.status).toBe("done");
    });

    it("resetLive 使用 reconcile 清空上一轮 stage/chunk/done/error/fixloop/logfix", () => {
        vi.stubGlobal(
            "EventSource",
            class {
                close = vi.fn();
                addEventListener = vi.fn();
                removeEventListener = vi.fn();
            },
        );
        const id = "p2_live_reset";
        taskStore.upsertDetail(snap(id, { status: "done", last_seq: 3 }));
        taskStore.resetLive(id);
        expect(taskStore.state.live[id]).toMatchObject({
            stages: [],
            chunkItems: [],
            logs: [],
            warnings: [],
            transport: "connecting",
        });
        expect(taskStore.state.live[id]?.stage).toBeUndefined();
        expect(taskStore.state.live[id]?.chunk).toBeUndefined();
        expect(taskStore.state.live[id]?.done).toBeUndefined();
        expect(taskStore.state.live[id]?.error).toBeUndefined();
        expect(taskStore.state.live[id]?.fixloop).toBeUndefined();
        expect(taskStore.state.live[id]?.logfix).toBeUndefined();
        taskStore.unwatch(id);
        vi.unstubAllGlobals();
    });
});

describe("Phase 2: overlayHost 三槽正交分离与完整 8 层 Esc 塌陷序", () => {
    const dummyRect = { left: 0, right: 10, top: 0, bottom: 10 };

    it("lightbox 独立于 activeCard；activeCard 六态严格互斥", () => {
        createRoot((dispose) => {
            const ov = createOverlayHost();
            const fakePage = {
                getViewport: () => ({ width: 100, height: 100 }),
                render: () => ({ promise: Promise.resolve(), cancel: vi.fn() }),
            };
            ov.openLightbox({
                side: "original",
                pdfPage: fakePage,
                box: { x0: 0, y0: 0, x1: 1, y1: 1, kind: "figure", page: 1 },
                pageNum: 1,
                figLabel: "Fig. 1",
            });
            ov.setCard({
                kind: "cite",
                rect: dummyRect,
                onJump: vi.fn(),
            });
            // lightbox 与 activeCard 互不挤占
            expect(ov.lightbox()).not.toBeNull();
            expect(ov.activeCard()?.kind).toBe("cite");

            // activeCard 互斥切换
            ov.setCard({
                kind: "latex",
                rect: dummyRect,
                tex: { tex: "x", approx: false },
                inline: false,
            });
            expect(ov.activeCard()?.kind).toBe("latex");
            ov.setCard({ kind: "arxiv", rect: dummyRect, id: "2401.00001" });
            expect(ov.activeCard()?.kind).toBe("arxiv");
            ov.toggleShare();
            expect(ov.shareOpen()).toBe(true);
            expect(ov.statsOpen()).toBe(false);
            ov.toggleStats();
            expect(ov.statsOpen()).toBe(true);
            expect(ov.shareOpen()).toBe(false);
            // lightbox 始终稳居独立槽
            expect(ov.lightbox()).not.toBeNull();
            dispose();
        });
    });

    it("ESC_ORDER 全 8 层按 lightbox > card > find > refs > sidebar > help > sel > sent 逐层塌陷", () => {
        expect(ESC_ORDER).toEqual([
            "lightbox",
            "card",
            "find",
            "refs",
            "sidebar",
            "help",
            "sel",
            "sent",
        ]);
        createRoot((dispose) => {
            const ov = createOverlayHost();
            let selOpen = true;
            let sentOpen = true;
            ov.escStack.bind("sel", {
                isOpen: () => selOpen,
                close: () => {
                    selOpen = false;
                },
            });
            ov.escStack.bind("sent", {
                isOpen: () => sentOpen,
                close: () => {
                    sentOpen = false;
                },
            });
            ov.openLightbox({
                side: "original",
                pdfPage: {
                    getViewport: () => ({ width: 100, height: 100 }),
                    render: () => ({
                        promise: Promise.resolve(),
                        cancel: vi.fn(),
                    }),
                },
                box: { x0: 0, y0: 0, x1: 1, y1: 1, kind: "figure", page: 1 },
                pageNum: 1,
                figLabel: "Fig. 1",
            });
            ov.setCard({ kind: "share" });
            ov.setFindOpen(true);
            ov.setRefsOpen(true);
            ov.setSidebarOpen(true);
            ov.setHelpOpen(true);

            const closed: string[] = [];
            while (true) {
                const top = ov.escStack.collapseTop();
                if (!top) break;
                closed.push(top.layer);
            }
            expect(closed).toEqual([...ESC_ORDER]);
            dispose();
        });
    });

    it("closeHiddenOverlays 仅关闭将被隐藏侧的卡片，guide 模式同步收起 sidebar/find", () => {
        createRoot((dispose) => {
            const ov = createOverlayHost();
            ov.setCard({
                kind: "cite",
                side: "original",
                rect: dummyRect,
                onJump: vi.fn(),
            });
            ov.closeHiddenOverlays("original");
            expect(ov.activeCard()?.kind).toBe("cite");
            ov.closeHiddenOverlays("translated");
            expect(ov.activeCard()).toBeNull();

            ov.setCard({
                kind: "usages",
                side: "translated",
                rect: dummyRect,
                entry: {
                    target: { kind: "figure", el: null, id: "f1", label: "F1" },
                    sites: [],
                },
                onJump: vi.fn(),
                onJumpTarget: vi.fn(),
            });
            ov.setSidebarOpen(true);
            ov.setFindOpen(true);
            ov.closeHiddenOverlays("guide");
            expect(ov.activeCard()).toBeNull();
            expect(ov.sidebarOpen()).toBe(false);
            expect(ov.findOpen()).toBe(false);
            dispose();
        });
    });
});

describe("Phase 2: AnyHandle 封闭判别联合与 null 安全几何操作", () => {
    it("el/bodyEl 为 null 时 capturePos/scrollTopFor/jumpTo 永不抛错且判别分支完备", () => {
        const nullPdf: AnyHandle = {
            kind: "pdf",
            side: "original",
            el: null,
            pages: () => [],
            gotoPage: vi.fn(),
            capture: () => ({ page: 1, fraction: 0 }),
            jump: vi.fn(),
            scrollTopFor: () => 0,
            session: null,
            sentOverlay: null,
            numPages: () => 0,
            pageNumber: () => 1,
            setScaleValue: vi.fn(),
            setScale: vi.fn(),
        };
        const nullHtml: AnyHandle = {
            kind: "html",
            side: "translated",
            el: null,
            bodyEl: null,
            pages: () => [],
            gotoPage: vi.fn(),
            capture: () => ({ page: 1, fraction: 0 }),
            jump: vi.fn(),
            scrollTopFor: () => 0,
        };
        const labelOf = (h: AnyHandle): string => {
            if (h.kind === "pdf") return "pdf";
            if (h.kind === "dom") return "dom";
            return "html";
        };
        expect(labelOf(nullPdf)).toBe("pdf");
        expect(labelOf(nullHtml)).toBe("html");
        expect(capturePos(nullPdf)).toEqual({ page: 1, fraction: 0 });
        expect(scrollTopFor(nullHtml, { page: 1, fraction: 0 })).toBeNull();
        expect(() => jumpTo(nullHtml, { page: 1, fraction: 0 })).not.toThrow();
    });
});

describe("Phase 2: SentMapIndex 单轨与 pointFromClient 帧级指针缓存", () => {
    it("同一 (timeStamp, clientX, clientY) 命中缓存不重读 getBoundingClientRect，scroll/scalechanging 后失效", async () => {
        const container = document.createElement("div");
        const page = document.createElement("div");
        page.className = "page";
        page.setAttribute("data-page-number", "1");
        const rectSpy = vi.fn(
            () =>
                ({
                    left: 0,
                    top: 0,
                    width: 1000,
                    height: 1000,
                    right: 1000,
                    bottom: 1000,
                }) as DOMRect,
        );
        page.getBoundingClientRect = rectSpy;
        container.appendChild(page);
        document.body.appendChild(container);

        const { bus, dispatch } = makeBus();
        const ov = createPdfSentOverlay({
            eventBus: bus,
            viewer: { container },
            pageDiv: (p) => (p === 1 ? page : undefined),
        });
        const idx = buildSentMapIndex({
            v: 2,
            beads: [
                {
                    s: 0,
                    e: [[1, 1000, 1000, 9000, 3000]],
                    z: [[1, 1000, 1000, 9000, 3000]],
                },
            ],
            sents: [
                {
                    id: 1,
                    s: 0,
                    e: [[1, 1000, 1000, 9000, 3000]],
                    z: [[1, 1000, 1000, 9000, 3000]],
                },
            ],
        });
        expect(idx.rectsOf("en", 0)).toHaveLength(1);
        expect(idx.hitAt("en", 1, 5000, 2000)).toEqual({ beadId: 0, seq: 0 });
        expect(idx.hitSentAt("en", 1, 5000, 2000)?.id).toBe(1);

        const p1 = ov.pointFromClient(250, 200, page, 42);
        const p2 = ov.pointFromClient(250, 200, page, 42);
        expect(p1).toEqual(p2);
        expect(rectSpy).toHaveBeenCalledTimes(1);

        // 微任务结束后缓存自动清空（零失鲜、无需手动监听 scroll/resize/scalechanging）
        await Promise.resolve();
        ov.pointFromClient(250, 200, page, 42);
        expect(rectSpy).toHaveBeenCalledTimes(2);

        dispatch("scalechanging");
        await Promise.resolve();
        ov.pointFromClient(250, 200, page, 42);
        expect(rectSpy).toHaveBeenCalledTimes(3);
        ov.dispose();
    });
});

describe("Phase 2 Neon Review 回归：三槽失效 / 全局 token / onClose 语义 / sidebar 防双塌 / lightbox 生命周期", () => {
    const dummyRect = { left: 0, right: 10, top: 0, bottom: 10 };
    const fakePage = {
        getViewport: () => ({ width: 100, height: 100 }),
        render: () => ({ promise: Promise.resolve(), cancel: vi.fn() }),
    };

    it("P0-1 / P1-1: refreshList 驱逐 published_rev 或终态变更的过期 details、保留 last_read_at 单调增、resetLive 驱逐旧终态详情", async () => {
        vi.stubGlobal(
            "EventSource",
            class {
                close = vi.fn();
                addEventListener = vi.fn();
                removeEventListener = vi.fn();
            },
        );
        const id = "nr_evict";
        const base = snap(id, {
            status: "done",
            published_rev: 1,
            last_seq: 10,
            last_read_at: 500,
        });
        vi.spyOn(api, "tasks").mockResolvedValueOnce([base]);
        await taskStore.refresh();
        taskStore.upsertDetail(base);

        // upsertDetail 缺省/较旧 last_read_at 不得抹除已有时间戳
        taskStore.upsertDetail(
            snap(id, {
                status: "done",
                published_rev: 1,
                last_seq: 10,
                last_read_at: 100,
            }),
        );
        expect(taskStore.summary(id)?.last_read_at).toBe(500);
        expect(taskStore.detail(id)?.last_read_at).toBe(500);

        // 另一标签发布 rev 2 → refreshList 驱逐过期 details[id]
        vi.spyOn(api, "tasks").mockResolvedValueOnce([
            snap(id, {
                status: "done",
                published_rev: 2,
                last_seq: 20,
                last_read_at: 200,
            }),
        ]);
        await taskStore.refresh();
        expect(taskStore.detail(id)).toBeUndefined();
        expect(taskStore.summary(id)?.published_rev).toBe(2);
        expect(taskStore.summary(id)?.last_read_at).toBe(500);

        // resetLive 对已有 summary 的终态 detail 执行驱逐
        taskStore.upsertDetail(
            snap(id, { status: "done", published_rev: 2, last_seq: 20 }),
        );
        expect(taskStore.detail(id)).toBeDefined();
        taskStore.resetLive(id);
        expect(taskStore.detail(id)).toBeUndefined();
        taskStore.unwatch(id);

        // activeCount 补计未出现在 summaries 中的活跃 details
        const beforeActive = taskStore.activeCount();
        taskStore.upsertDetail(
            snap("nr_detail_only_active", { status: "translating" }),
        );
        expect(taskStore.activeCount()).toBe(beforeActive + 1);
        vi.unstubAllGlobals();
    });

    it("P0-4 / P0-5 / P1-2 / P1-3: 全局唯一 token、onClose(restoreFocus)、closeCardIf、lightbox 侧清理、resetAll、sidebar 防双塌与 hasBlockingLayer", async () => {
        let dispose!: () => void;
        let ov!: ReturnType<typeof createOverlayHost>;
        createRoot((d) => {
            dispose = d;
            ov = createOverlayHost();
        });
        try {
            const closedA: boolean[] = [];
            const closedB: boolean[] = [];

            const t1 = ov.setCard({
                kind: "cite",
                side: "original",
                rect: dummyRect,
                onJump: vi.fn(),
                onClose: (rf) => closedA.push(rf),
            });
            const t2 = ov.setCard({
                kind: "cite",
                side: "translated",
                rect: dummyRect,
                onJump: vi.fn(),
                onClose: (rf) => closedB.push(rf),
            });
            expect(t2).toBeGreaterThan(t1);
            // 旧卡被替换时 restoreFocus = false
            expect(closedA).toEqual([false]);
            // closeCardIf("latex") 不误关当前 cite 卡
            ov.closeCardIf("latex");
            expect(ov.activeCard()?.kind).toBe("cite");
            // 过期 token updateCiteCard 不会写穿新卡
            ov.updateCiteCard(t1, { notFound: true });
            const cur = ov.activeCard();
            expect(
                cur?.kind === "cite" ? cur.notFound : undefined,
            ).toBeUndefined();
            // Escape 关闭时 restoreFocus = true
            ov.escStack.collapseTop();
            expect(closedB).toEqual([true]);

            // lightbox 按 side 清理 & guide 清理侧栏/灯箱/无 side 卡片
            ov.openLightbox({
                side: "original",
                pdfPage: fakePage,
                box: { x0: 0, y0: 0, x1: 1, y1: 1, kind: "figure", page: 1 },
                pageNum: 1,
                figLabel: "Fig. 1",
            });
            ov.closeLightboxForSide("translated");
            expect(ov.lightbox()).not.toBeNull();
            ov.closeLightboxForSide("original");
            expect(ov.lightbox()).toBeNull();

            ov.openLightbox({
                side: "translated",
                pdfPage: fakePage,
                box: { x0: 0, y0: 0, x1: 1, y1: 1, kind: "figure", page: 1 },
                pageNum: 1,
                figLabel: "Fig. 2",
            });
            ov.setCard({ kind: "arxiv", rect: dummyRect, id: "2401.00001" });
            ov.closeHiddenOverlays("guide");
            expect(ov.lightbox()).toBeNull();
            expect(ov.activeCard()).toBeNull();

            // resetAll 一次性清空全部浮层
            ov.openLightbox({
                side: "original",
                pdfPage: fakePage,
                box: { x0: 0, y0: 0, x1: 1, y1: 1, kind: "figure", page: 1 },
                pageNum: 1,
                figLabel: "Fig. 3",
            });
            ov.setCard({ kind: "share" });
            ov.setFindOpen(true);
            ov.setRefsOpen(true);
            ov.setSidebarOpen(true);
            ov.setHelpOpen(true);
            ov.resetAll();
            expect(ov.lightbox()).toBeNull();
            expect(ov.activeCard()).toBeNull();
            expect(ov.findOpen()).toBe(false);
            expect(ov.refsOpen()).toBe(false);
            expect(ov.sidebarOpen()).toBe(false);
            expect(ov.helpOpen()).toBe(false);

            // hasBlockingLayer 覆盖 sidebar；markDismissed 防同一 pointerdown 双塌
            ov.setSidebarOpen(true);
            expect(ov.hasBlockingLayer()).toBe(true);
            const ev = new Event("pointerdown");
            expect(ov.shouldBlockSidebarDismiss(document.body, ev)).toBe(false);
            ov.markDismissed(ev);
            expect(ov.shouldBlockSidebarDismiss(document.body, ev)).toBe(true);
            await Promise.resolve();
            expect(ov.shouldBlockSidebarDismiss(document.body, ev)).toBe(false);

            // 非模态 .findbar 内点击阻止误关侧栏
            const fb = document.createElement("div");
            fb.className = "findbar";
            expect(ov.shouldBlockSidebarDismiss(fb)).toBe(true);
        } finally {
            dispose();
        }
    });
});
