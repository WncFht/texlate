// @vitest-environment jsdom
// Wave 2 回归与行为测试：
//   1. 共享 PDFWorker 引用计数（并发会话共享同一 worker，归零才 destroy）
//   2. derived active、readingCache LRU(20) + positions/navStack 跨论文往返恢复、align_pending 后台 patch
//   3. ReaderShell lazy-mount（单栏 translated 不挂 original，切 split 时挂载并 keep-alive）
//   4. sel.arxiv 命令（优先级不截断、动态 refViewOf 文案、自引用拦截）、onNeedAuth toast、外部 arXiv 链接悬浮卡 + EscStack

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";

const mockPdf = vi.hoisted(() => {
    const workerInstances: Array<{ destroy: ReturnType<typeof vi.fn> }> = [];
    const mountedSides: string[] = [];
    return {
        workerInstances,
        mountedSides,
        fakeDoc: {
            numPages: 3,
            annotationStorage: null,
            getOutline: () => Promise.resolve(null),
            getAttachments: () => Promise.resolve(null),
            getMetadata: () => Promise.resolve({ info: {} }),
            getDownloadInfo: () => Promise.resolve({ length: 100 }),
            getPage: () =>
                Promise.resolve({
                    getViewport: () => ({ width: 595, height: 842 }),
                    render: () => undefined,
                }),
            saveDocument: () => Promise.resolve(new Uint8Array()),
        },
        linkServiceOpts: [] as Array<Record<string, unknown>>,
    };
});

vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({
    default: "/mock-worker.js",
}));

vi.mock("pdfjs-dist", () => ({
    AnnotationEditorType: { NONE: 0 },
    GlobalWorkerOptions: { workerSrc: "" },
    PDFDateString: { toDateObject: () => null },
    normalizeUnicode: (s: string) => s,
    PDFWorker: class {
        destroy = vi.fn();
        constructor() {
            mockPdf.workerInstances.push(this);
        }
    },
    getDocument: () => ({
        promise: Promise.resolve(mockPdf.fakeDoc),
        destroy: () => Promise.resolve(),
    }),
}));

vi.mock("pdfjs-dist/web/pdf_viewer.mjs", () => ({
    DownloadManager: class {
        openOrDownloadData() {}
        downloadData() {}
    },
    EventBus: class {
        private m = new Map<string, Set<(...a: unknown[]) => void>>();
        on(k: string, fn: (...a: unknown[]) => void) {
            let s = this.m.get(k);
            if (!s) this.m.set(k, (s = new Set()));
            s.add(fn);
        }
        off(k: string, fn: (...a: unknown[]) => void) {
            this.m.get(k)?.delete(fn);
        }
        dispatch(k: string, p?: unknown) {
            for (const fn of [...(this.m.get(k) ?? [])]) fn(p);
        }
    },
    PDFFindController: class {
        setDocument() {}
    },
    PDFLinkService: class {
        constructor(opts: Record<string, unknown>) {
            mockPdf.linkServiceOpts.push(opts);
        }
        setViewer() {}
        setDocument() {}
        goToDestination() {}
    },
    PDFViewer: class {
        container: HTMLElement;
        _pages: unknown[] = [];
        currentScale = 1;
        currentScaleValue = "page-width";
        currentPageNumber = 1;
        defaultRenderingQueue = true;
        update = vi.fn();
        constructor(opts: {
            container: HTMLElement;
            eventBus: { dispatch(k: string): void };
        }) {
            this.container = opts.container;
            this.eventBus = opts.eventBus;
        }
        setDocument(doc: unknown) {
            if (doc) queueMicrotask(() => this.onDocReady());
        }
        private eventBus: { dispatch(k: string): void };
        onDocReady() {
            this.eventBus.dispatch("pagesinit");
        }
    },
}));

import { api, ApiError, type ReaderInfo } from "../api/client";
import PdfPane from "../reader/panes/PdfPane";
import {
    createPdfSession,
    resetPdfWorkersForTest,
} from "../reader/pdf/pdfSession";
import {
    clearReadingCacheForTest,
    createReaderStore,
    readReadingCache,
    writeReadingCache,
} from "../reader/state/readerStore";
import { createNavController } from "../reader/state/navController";
import { createCommandBus } from "../reader/state/commandBus";
import { createOverlayHost } from "../reader/state/overlayHost";
import { snapshotHit } from "../reader/cmd/hitContext";
import { HOVER_OPEN_DELAY } from "../reader/cards/PopoverCard";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";
import { toast } from "../stores/toastStore";
import { t } from "../i18n";
import { resetRouterForTest } from "../router";
import { snap } from "./fakes";

function deferred<T>() {
    let resolve!: (v: T) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

beforeEach(() => {
    clearReadingCacheForTest();
    resetPdfWorkersForTest();
    mockPdf.workerInstances.length = 0;
    mockPdf.linkServiceOpts.length = 0;
    mockPdf.mountedSides.length = 0;
    toast.clear();
    window.history.replaceState({ texlateIdx: 0 }, "", "#/");
    resetRouterForTest();
});

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("Wave 2 Part 1: 2-Slot 常驻懒初始化 PDFWorker 与外部链接 target", () => {
    it("按 original/translated 槽位懒创建常驻 Worker，切论文不销毁 Worker 线程，且外链配置 _blank", async () => {
        const makeSession = (side?: "original" | "translated") => {
            const c = document.createElement("div");
            const v = document.createElement("div");
            c.appendChild(v);
            document.body.appendChild(c);
            return createPdfSession({
                url: "/a.pdf",
                side,
                container: c,
                viewerEl: v,
            });
        };

        // 单栏仅创建 original 槽位 Worker，不预热对侧
        const s1 = makeSession("original");
        expect(mockPdf.workerInstances).toHaveLength(1);
        expect(mockPdf.linkServiceOpts[0]).toMatchObject({
            externalLinkTarget: 2,
            externalLinkRel: "noopener noreferrer",
        });

        // 同侧新会话复用同一常驻 Worker
        s1.dispose();
        const s1Next = makeSession("original");
        expect(mockPdf.workerInstances).toHaveLength(1);
        expect(mockPdf.workerInstances[0].destroy).not.toHaveBeenCalled();

        // 打开双栏对侧才懒创建第 2 个 Worker
        const s2 = makeSession("translated");
        expect(mockPdf.workerInstances).toHaveLength(2);

        s1Next.dispose();
        s2.dispose();
        await Promise.resolve();
        await Promise.resolve();
        expect(mockPdf.workerInstances[0].destroy).not.toHaveBeenCalled();
        expect(mockPdf.workerInstances[1].destroy).not.toHaveBeenCalled();
    });

    it("PdfPane.syncLayout 原子执行 scale+jump、暂停并恢复 defaultRenderingQueue、仅调一次 update()，隐藏/零尺寸返回 false", async () => {
        const origCW = Object.getOwnPropertyDescriptor(
            HTMLElement.prototype,
            "clientWidth",
        );
        const origCH = Object.getOwnPropertyDescriptor(
            HTMLElement.prototype,
            "clientHeight",
        );
        let cw = 800;
        let ch = 600;
        Object.defineProperty(HTMLElement.prototype, "clientWidth", {
            configurable: true,
            get: () => cw,
        });
        Object.defineProperty(HTMLElement.prototype, "clientHeight", {
            configurable: true,
            get: () => ch,
        });
        let dispose: (() => void) | undefined;
        try {
            let h!: Parameters<
                NonNullable<Parameters<typeof PdfPane>[0]["onReady"]>
            >[0];
            const [visible, setVisible] = createSignal(true);
            dispose = render(
                () =>
                    PdfPane({
                        side: "original",
                        url: "/atomic.pdf",
                        scaleValue: "150%",
                        get visible() {
                            return visible();
                        },
                        onReady: (handle) => {
                            h = handle;
                        },
                    }),
                document.body,
            );
            await vi.waitFor(() => expect(h?.session?.loaded()).toBe(true));
            const viewer = h.session!.viewer as unknown as {
                currentScale: number;
                defaultRenderingQueue: boolean;
                update: ReturnType<typeof vi.fn>;
                _pages: Array<{ div: HTMLElement }>;
            };
            const p1 = document.createElement("div");
            Object.defineProperty(p1, "offsetTop", { get: () => 0 });
            Object.defineProperty(p1, "offsetHeight", { get: () => 1000 });
            const p2 = document.createElement("div");
            Object.defineProperty(p2, "offsetTop", { get: () => 1000 });
            Object.defineProperty(p2, "offsetHeight", { get: () => 1000 });
            viewer._pages = [{ div: p1 }, { div: p2 }];

            const observedQueue: boolean[] = [];
            viewer.update.mockClear();
            const scaleDesc = Object.getOwnPropertyDescriptor(
                viewer,
                "currentScale",
            );
            let curScale = viewer.currentScale;
            Object.defineProperty(viewer, "currentScale", {
                configurable: true,
                get: () => curScale,
                set: (v: number) => {
                    observedQueue.push(viewer.defaultRenderingQueue);
                    curScale = v;
                },
            });

            expect(h.syncLayout?.({ page: 2, fraction: 0.5 })).toBe(true);
            expect(observedQueue).toEqual([false]);
            expect(viewer.defaultRenderingQueue).toBe(true);
            expect(viewer.currentScale).toBe(1.5);
            expect(viewer.update).toHaveBeenCalledTimes(1);
            expect(h.el?.scrollTop).toBe(1500);

            // 隐藏态返回 false
            setVisible(false);
            expect(h.syncLayout?.({ page: 1, fraction: 0 })).toBe(false);
            setVisible(true);
            // 零尺寸返回 false 且 pages() 不缓存
            cw = 0;
            ch = 0;
            expect(h.syncLayout?.({ page: 1, fraction: 0 })).toBe(false);
            expect(h.pages()).toEqual([]);

            if (scaleDesc)
                Object.defineProperty(viewer, "currentScale", scaleDesc);
        } finally {
            dispose?.();
            if (origCW)
                Object.defineProperty(
                    HTMLElement.prototype,
                    "clientWidth",
                    origCW,
                );
            if (origCH)
                Object.defineProperty(
                    HTMLElement.prototype,
                    "clientHeight",
                    origCH,
                );
        }
    });
});

describe("Wave 2 Part 2: derived active / readingCache / align_pending", () => {
    it("active 在单栏模式下恒派生自 mode，在 split 模式下遵循 activePref", () => {
        createRoot((dispose) => {
            const store = createReaderStore({ taskId: () => "t_act" });
            store.setMode("translated");
            expect(store.active()).toBe("translated");
            store.setActive("original");
            expect(store.active()).toBe("translated");

            store.setMode("original");
            expect(store.active()).toBe("original");
            store.setActive("translated");
            expect(store.active()).toBe("original");

            store.setMode("split");
            expect(store.active()).toBe("translated");
            dispose();
        });
    });

    it("readingCache LRU(20) 保留 positions + navStack 并按 document_version 校验失效", async () => {
        for (let i = 0; i < 22; i++) {
            writeReadingCache(`lru_${i}`, {
                reading: { document_version: "v1", mode: "split" },
            });
        }
        expect(readReadingCache("lru_0")).toBeUndefined();
        expect(readReadingCache("lru_1")).toBeUndefined();
        expect(readReadingCache("lru_2")).toBeDefined();

        // 模拟 A → saveNow(positions + navStack) → 重挂 A 恢复
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_cache", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(api, "putPosition").mockResolvedValue(undefined);
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        vi.stubGlobal(
            "fetch",
            vi.fn().mockResolvedValue(new Response(null, { status: 404 })),
        );

        const serverInfo: ReaderInfo = {
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {
                translated: { url: "/z.pdf", version: "v1", pages: 10 },
            },
            reading: {
                mode: "split",
                document_version: "v1",
                positions: { translated: { page: 1, fraction: 0 } },
            },
        };
        vi.spyOn(api, "reader").mockResolvedValue(serverInfo);

        const el = document.createElement("div");
        Object.defineProperty(el, "scrollTop", {
            configurable: true,
            value: 400,
        });
        Object.defineProperty(el, "clientHeight", {
            configurable: true,
            value: 0,
        });
        await createRoot(async (dispose) => {
            const store = createReaderStore({ taskId: () => "t_cache" });
            await store.loadReader({
                preserveReading: false,
                revKey: "rev:1:done",
                skipSnapshot: true,
            });
            store.setHandles({
                translated: {
                    side: "translated",
                    el,
                    pages: () => [{ page: 5, top: 0, height: 1000 }],
                    capture: () => ({ page: 5, fraction: 0.4 }),
                    jump: vi.fn(),
                    scrollTopFor: () => 0,
                } as never,
            });
            const nav = createNavController(store, createOverlayHost());
            nav.recordJump(
                "translated",
                { page: 1, fraction: 0 },
                { page: 5, fraction: 0.4 },
                "link",
            );
            nav.saveNow();
            dispose();
        });

        // 重新挂载同一任务，版本匹配 → 优先 readingCache（含 positions 与 navStack）
        await createRoot(async (dispose) => {
            const store = createReaderStore({ taskId: () => "t_cache" });
            await store.loadReader({
                preserveReading: false,
                revKey: "rev:1:done",
                skipSnapshot: true,
            });
            const nav = createNavController(store, createOverlayHost());
            expect(store.info()?.reading?.positions?.translated).toMatchObject({
                page: 5,
                fraction: 0.4,
            });
            expect(nav.navStack.canBack()).toBe(true);
            dispose();
        });

        // 译文版本变更 → 丢弃过期缓存，回退服务端 reading
        vi.spyOn(api, "reader").mockResolvedValue({
            ...serverInfo,
            documents: {
                translated: { url: "/z2.pdf", version: "v2", pages: 10 },
            },
            reading: {
                mode: "original",
                document_version: "v2",
                positions: { translated: { page: 2, fraction: 0 } },
            },
        });
        await createRoot(async (dispose) => {
            const store = createReaderStore({ taskId: () => "t_cache" });
            await store.loadReader({
                preserveReading: false,
                revKey: "rev:2:done",
                skipSnapshot: true,
            });
            expect(store.info()?.reading?.positions?.translated).toEqual({
                page: 2,
                fraction: 0,
            });
            expect(store.mode()).toBe("original");
            dispose();
        });
    });

    it("align_pending: true 时立即提交 info（不等 /align），后台 api.align 回包后 patch seqpos 并拉 sentmap", async () => {
        const alignDef = deferred<{
            seqpos?: Record<string, { o?: { page: number; fraction: number } }>;
            sentmap_url?: string;
        }>();
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_align", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "pdf",
            align_pending: true,
            alignment: { kind: "pages" },
            documents: {
                translated: { url: "/z.pdf", version: "v1", pages: 4 },
            },
        });
        const alignSpy = vi
            .spyOn(api, "align")
            .mockReturnValue(alignDef.promise as never);
        const fetchSpy = vi
            .spyOn(globalThis, "fetch")
            .mockImplementation(async (url) => {
                if (String(url).includes("sentmap.json")) {
                    return new Response(
                        JSON.stringify({ version: 1, sents: [] }),
                        { status: 200 },
                    );
                }
                return new Response(null, { status: 404 });
            });

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_align" });
        });

        await vi.waitFor(() => {
            expect(store.info()?.documents.translated?.url).toBe("/z.pdf");
        });
        // PDF 首屏未落地前不抢发 /align
        expect(alignSpy).not.toHaveBeenCalled();
        store.setPdfSettled(true);
        await vi.waitFor(() => {
            expect(alignSpy).toHaveBeenCalledWith("t_align");
        });
        // align 尚未返回时 info 已可用，alignPending 为独立细粒度信号
        expect(store.alignPending()).toBe(true);

        alignDef.resolve({
            seqpos: { "1": { o: { page: 2, fraction: 0.3 } } },
            sentmap_url: "/api/files/t_align/sentmap.json",
        });
        await vi.waitFor(() => {
            expect(store.alignPending()).toBe(false);
            expect(store.seqposMap()["1"]?.o).toEqual({
                page: 2,
                fraction: 0.3,
            });
            expect(
                fetchSpy.mock.calls.some(([u]) =>
                    String(u).includes("sentmap.json"),
                ),
            ).toBe(true);
        });
        dispose();
    });
});

describe("Wave 2 Part 3: arXiv 选区动作、onNeedAuth toast 与外部链接悬浮卡", () => {
    it("sel.arxiv 提取与自引用拦截、FloatBar 优先置顶动态文案、onNeedAuth 弹设置页 toast、外链悬浮卡与 EscStack", async () => {
        // 1. snapshotHit sel.arxivId 提取与自引用守卫
        const pane = document.createElement("div");
        pane.className = "pane pane-html";
        pane.setAttribute("data-side", "translated");
        const p = document.createElement("p");
        p.textContent = "See 2401.12345v2 for proof.";
        pane.appendChild(p);
        const link = document.createElement("a");
        link.href = "https://arxiv.org/abs/2402.00001";
        link.textContent = "arXiv:2402.00001";
        pane.appendChild(link);
        const selfLink = document.createElement("a");
        selfLink.href = "https://arxiv.org/abs/2401.12345v1";
        selfLink.textContent = "self";
        pane.appendChild(selfLink);
        document.body.appendChild(pane);

        const sel = window.getSelection()!;
        const r = document.createRange();
        r.setStart(p.firstChild!, 4);
        r.setEnd(p.firstChild!, 16);
        sel.removeAllRanges();
        sel.addRange(r);

        const otherHit = snapshotHit(p, sel, { currentArxivId: "2301.00001" });
        expect(otherHit.sel.arxivId).toBe("2401.12345v2");
        const selfHit = snapshotHit(p, sel, { currentArxivId: "2401.12345v1" });
        expect(selfHit.sel.arxivId).toBeNull();

        // 2. commandBus: sel.arxiv 优先置顶 + 动态文案 + onNeedAuth toast + 外部链接悬浮卡
        vi.spyOn(settingsStore, "hasCredential").mockReturnValue(true);
        vi.spyOn(api, "translate").mockRejectedValue(
            new ApiError(401, "auth required", "auth_required"),
        );

        const [panesEl, setPanesEl] = createSignal<HTMLDivElement | undefined>(
            pane,
        );
        let dispose!: () => void;
        let cmd!: ReturnType<typeof createCommandBus>;
        let store!: ReturnType<typeof createReaderStore>;
        let overlay!: ReturnType<typeof createOverlayHost>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_cmd_ax" });
            store.setMode("translated");
            overlay = createOverlayHost();
            const nav = createNavController(store, overlay);
            cmd = createCommandBus(store, nav, overlay, {
                panesEl,
                liveEl: () => undefined,
            });
        });

        // 置顶且动态文案为 idle 态 "翻译此文 2401.12345v2"
        const barIdle = cmd.barItemsFor(r);
        expect(barIdle[0]?.id).toBe("sel.arxiv");
        expect(barIdle[0]?.label).toBe(`${t.cite.translate} 2401.12345v2`);

        // 标记任务 done → 动态文案切换为 "打开译文 2401.12345v2"
        taskStore.upsertDetail(
            snap("t_ax_done", {
                status: "done",
                arxiv_id: "2401.12345",
                readable: true,
            }),
        );
        const barDone = cmd.barItemsFor(r);
        expect(barDone[0]?.label).toBe(`${t.cite.openZh} 2401.12345v2`);

        // 非 RefsPanel 提交遇 401 → 弹带 #/settings 链接的 toast，而不强开 RefsPanel
        await cmd.ct.submit("2409.99999");
        expect(overlay.refsOpen()).toBe(false);
        expect(toast.toasts().at(-1)?.action?.href).toBe("#/settings");

        // 悬停自引用 arXiv 链接 → 不开卡（设定当前任务 arxiv_id）
        taskStore.upsertDetail(
            snap("t_cmd_ax", { status: "done", arxiv_id: "2401.12345v1" }),
        );
        vi.useFakeTimers();
        store.setMode("translated");
        selfLink.dispatchEvent(new Event("pointerover", { bubbles: true }));
        await vi.advanceTimersByTimeAsync(HOVER_OPEN_DELAY + 10);
        expect(overlay.activeCard()).toBeNull();

        // 悬停外部 arXiv 链接 → 打开 arxivCard，EscStack card 层可关
        link.dispatchEvent(new Event("pointerover", { bubbles: true }));
        await vi.advanceTimersByTimeAsync(HOVER_OPEN_DELAY + 10);
        const axCard = overlay.activeCard();
        expect(axCard?.kind === "arxiv" ? axCard.id : undefined).toBe(
            "2402.00001",
        );
        expect(overlay.escStack.isOpen("card")).toBe(true);
        overlay.escStack.collapseTop();
        expect(overlay.activeCard()).toBeNull();

        setPanesEl(undefined);
        dispose();
    });
});
