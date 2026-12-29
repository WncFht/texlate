// @vitest-environment jsdom
// Batch 1 — Track 2A: PDF 运行时性能与内存生命周期回归测试
//   1. Blender: CTM 设备像素图片缩放与 2048 封顶、零缩放回退、renderToken/releaseScratchIf 竞态安全
//   2. Blender: 细线 stroke/strokeRect 不清 pixelCache，粗线/HiDPI 放大 >= 2px 正常清空
//   3. Blender: fillText 无底色块时零 save/restore；rectBBox/expandPathRect 单次读取 getTransform()
//   4. pdfTheme: pg.render 返回 undefined 时安全可选链；返回 { promise } 时结算后按令牌释放 scratch
//   5. pdfSession: getDownloadInfo 延后至 ensureDownloadInfo 按需获取并缓存
//   6. pdfCards: 使用 PDF.js annotationlayerrendered 事件而非全局 MutationObserver
//   7. pdfDestIndex: pageObjCache LRU 上限 12 页；needSeq: false 跳过 getTextContent，后续 needSeq: true 不重复拉 annots

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";

const mockEventBusState = vi.hoisted(() => {
    const handlers = new Map<string, Set<(...args: unknown[]) => void>>();
    const makeBus = () => ({
        handlers,
        on(name: string, fn: (...args: unknown[]) => void) {
            let s = handlers.get(name);
            if (!s) {
                s = new Set();
                handlers.set(name, s);
            }
            s.add(fn);
        },
        off(name: string, fn: (...args: unknown[]) => void) {
            handlers.get(name)?.delete(fn);
        },
        dispatch(name: string, payload?: unknown) {
            for (const fn of [...(handlers.get(name) ?? [])]) fn(payload);
        },
    });
    return {
        handlers,
        makeBus,
        fakeDoc: null as Record<string, unknown> | null,
    };
});

vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({
    default: "/mock-worker.js",
}));

vi.mock("pdfjs-dist", () => ({
    AnnotationEditorType: { NONE: 0 },
    GlobalWorkerOptions: { workerSrc: "" },
    PDFDateString: { toDateObject: () => null },
    PDFWorker: class {
        destroy() {}
    },
    getDocument: () => ({
        promise: Promise.resolve(mockEventBusState.fakeDoc),
        destroy: () => Promise.resolve(),
    }),
}));

vi.mock("pdfjs-dist/web/pdf_viewer.mjs", () => ({
    DownloadManager: class {
        openOrDownloadData() {}
        downloadData() {}
    },
    EventBus: class {
        private b = mockEventBusState.makeBus();
        on(name: string, fn: (...args: unknown[]) => void) {
            this.b.on(name, fn);
        }
        off(name: string, fn: (...args: unknown[]) => void) {
            this.b.off(name, fn);
        }
        dispatch(name: string, payload?: unknown) {
            this.b.dispatch(name, payload);
        }
    },
    PDFFindController: class {
        setDocument() {}
    },
    PDFLinkService: class {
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
        constructor(
            private opts: {
                container: HTMLElement;
                eventBus: { dispatch(name: string): void };
            },
        ) {
            this.container = opts.container;
        }
        setDocument(doc: unknown) {
            if (doc)
                queueMicrotask(() => this.opts.eventBus.dispatch("pagesinit"));
        }
        update() {}
    },
}));

import { Blender } from "../reader/pdf/blender";
import { detachCanvasBlender, patchPdfPage } from "../reader/pdf/pdfTheme";
import { createPdfSession } from "../reader/pdf/pdfSession";
import { createPdfDestIndex } from "../reader/pdf/pdfDestIndex";
import { usePdfCards } from "../reader/pdf/pdfCards";
import { MCID_BASE } from "../reader/pdf/pdfSeq";
import { paperTheme } from "../theme/preferences";
import type { PdfDocLike } from "../reader/cite/citations";
import PdfPane from "../reader/panes/PdfPane";

afterEach(() => {
    document.body.innerHTML = "";
    mockEventBusState.handlers.clear();
    mockEventBusState.fakeDoc = null;
    vi.restoreAllMocks();
});

function makeFakeCtx(opts?: {
    transform?: {
        a: number;
        b: number;
        c: number;
        d: number;
        e: number;
        f: number;
    };
    lineWidth?: number;
}) {
    let m = opts?.transform ?? { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 };
    const getImageData = vi.fn(
        (_x: number, _y: number, w: number, h: number) => ({
            data: new Uint8ClampedArray(w * h * 4).fill(240),
            width: w,
            height: h,
        }),
    );
    const getTransform = vi.fn(() => m);
    let fillStyleVal = "#000000";
    let strokeStyleVal = "#000000";
    const ctx: Record<string, unknown> = {
        canvas: { width: 1000, height: 1400 },
        globalAlpha: 1,
        globalCompositeOperation: "source-over",
        lineWidth: opts?.lineWidth ?? 1,
        save: vi.fn(),
        restore: vi.fn(),
        beginPath: vi.fn(),
        moveTo: vi.fn(),
        lineTo: vi.fn(),
        rect: vi.fn(),
        bezierCurveTo: vi.fn(),
        quadraticCurveTo: vi.fn(),
        arc: vi.fn(),
        fill: vi.fn(),
        fillRect: vi.fn(),
        fillText: vi.fn(),
        measureText: vi.fn(() => ({
            width: 40,
            actualBoundingBoxAscent: 10,
            actualBoundingBoxDescent: 2,
        })),
        stroke: vi.fn(),
        strokeRect: vi.fn(),
        strokeText: vi.fn(),
        drawImage: vi.fn(),
        putImageData: vi.fn(),
        getImageData,
        getTransform,
    };
    Object.defineProperty(ctx, "fillStyle", {
        configurable: true,
        get: () => fillStyleVal,
        set: (v: string) => {
            fillStyleVal = v;
        },
    });
    Object.defineProperty(ctx, "strokeStyle", {
        configurable: true,
        get: () => strokeStyleVal,
        set: (v: string) => {
            strokeStyleVal = v;
        },
    });
    return {
        ctx: ctx as unknown as CanvasRenderingContext2D,
        getImageData,
        getTransform,
        setTransform: (next: typeof m) => {
            m = next;
        },
    };
}

function stubScratchCanvas() {
    const scratchCtx = {
        clearRect: vi.fn(),
        drawImage: vi.fn(),
        getImageData: vi.fn((_x: number, _y: number, w: number, h: number) => ({
            data: new Uint8ClampedArray(w * h * 4).fill(240),
            width: w,
            height: h,
        })),
        putImageData: vi.fn(),
    };
    const origCreate = document.createElement.bind(document);
    let lastCanvas: HTMLCanvasElement | null = null;
    vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
        const el = origCreate(tag);
        if (tag === "canvas") {
            lastCanvas = el as HTMLCanvasElement;
            vi.spyOn(lastCanvas, "getContext").mockReturnValue(
                scratchCtx as unknown as CanvasRenderingContext2D,
            );
        }
        return el;
    });
    return {
        getLastCanvas: () => lastCanvas,
    };
}

describe("Track 2A: Blender 性能与 scratch 生命周期", () => {
    it("customDrawImage 按 CTM 列范数缩放 scratch（HiDPI/旋转/不放大/2048 封顶/零缩放回退）", () => {
        const { getLastCanvas } = stubScratchCanvas();
        const { ctx, setTransform } = makeFakeCtx();
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
            invertImages: false,
        });
        blender.pageWidth = 1000;
        blender.pageHeight = 1400;

        const bigImg = { width: 4000, height: 3000 } as HTMLCanvasElement;

        // 1. 1× CTM 绘制到 400×300 → scratch 为 400×300
        ctx.drawImage(bigImg, 0, 0, 400, 300);
        expect(getLastCanvas()?.width).toBe(400);
        expect(getLastCanvas()?.height).toBe(300);

        // 2. 90° 旋转 + 2× HiDPI CTM (0, 2, -2, 0) → scratch 为 800×600
        setTransform({ a: 0, b: 2, c: -2, d: 0, e: 100, f: 0 });
        ctx.drawImage(bigImg, 0, 0, 400, 300);
        expect(getLastCanvas()?.width).toBe(800);
        expect(getLastCanvas()?.height).toBe(600);

        // 3. 小图放大绘制不超源图尺寸 (100×80 → 1000×800)
        setTransform({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 });
        const smallImg = { width: 100, height: 80 } as HTMLCanvasElement;
        ctx.drawImage(smallImg, 0, 0, 1000, 800);
        expect(getLastCanvas()?.width).toBe(100);
        expect(getLastCanvas()?.height).toBe(80);

        // 4. 超大图 6000×3000 最长边封顶 2048 且保纵横比 (2048×1024)
        const hugeImg = { width: 6000, height: 3000 } as HTMLCanvasElement;
        ctx.drawImage(hugeImg, 0, 0, 6000, 3000);
        expect(getLastCanvas()?.width).toBe(2048);
        expect(getLastCanvas()?.height).toBe(1024);

        // 5. 退化零缩放 CTM 回退到源图尺寸并封顶 2048
        setTransform({ a: 0, b: 0, c: 0, d: 0, e: 0, f: 0 });
        ctx.drawImage(hugeImg, 0, 0, 400, 200);
        expect(getLastCanvas()?.width).toBe(2048);
        expect(getLastCanvas()?.height).toBe(1024);

        blender.detach();
    });

    it("renderToken / releaseScratchIf 竞态安全，且 pdfTheme 安全处理 undefined 与 promise", async () => {
        const { getLastCanvas } = stubScratchCanvas();
        const { ctx } = makeFakeCtx();
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });

        const tok1 = blender.resetRender();
        ctx.drawImage(
            { width: 200, height: 100 } as HTMLCanvasElement,
            0,
            0,
            200,
            100,
        );
        expect(getLastCanvas()?.width).toBe(200);

        // 新渲染开始后，旧令牌不得释放新渲染的 scratch
        const tok2 = blender.resetRender();
        ctx.drawImage(
            { width: 300, height: 150 } as HTMLCanvasElement,
            0,
            0,
            300,
            150,
        );
        expect(getLastCanvas()?.width).toBe(300);

        blender.releaseScratchIf(tok1);
        expect(getLastCanvas()?.width).toBe(300);

        blender.releaseScratchIf(tok2);
        expect(getLastCanvas()?.width).toBe(0);
        expect(getLastCanvas()?.height).toBe(0);
        blender.detach();

        // pdfTheme: 返回 undefined 不抛错；返回 { promise } 结束后释放 scratch
        paperTheme.set("dark");
        let resolveRender!: () => void;
        const pg = {
            render: vi
                .fn()
                .mockReturnValueOnce(undefined)
                .mockImplementationOnce(() => ({
                    promise: new Promise<void>((r) => {
                        resolveRender = r;
                    }),
                })),
        };
        patchPdfPage(pg);
        expect(() =>
            pg.render({
                canvasContext: ctx,
                viewport: { width: 800, height: 1000 },
            }),
        ).not.toThrow();

        pg.render({
            canvasContext: ctx,
            viewport: { width: 800, height: 1000 },
        });
        ctx.drawImage(
            { width: 240, height: 120 } as HTMLCanvasElement,
            0,
            0,
            240,
            120,
        );
        expect(getLastCanvas()?.width).toBe(240);

        resolveRender();
        await Promise.resolve();
        await Promise.resolve();
        expect(getLastCanvas()?.width).toBe(0);
        detachCanvasBlender(ctx);
        paperTheme.set("none");
    });

    it("pdfTheme 渲染 promise 被 reject 时仍释放 scratch 且不产生 unhandledRejection", async () => {
        const { getLastCanvas } = stubScratchCanvas();
        const { ctx } = makeFakeCtx();
        const unhandled: unknown[] = [];
        const onUnhandled = (reason: unknown) => unhandled.push(reason);
        process.on("unhandledRejection", onUnhandled);
        try {
            paperTheme.set("dark");
            let rejectRender!: (err: Error) => void;
            const pg = {
                render: vi.fn((_params: unknown) => ({
                    promise: new Promise<void>((_, rej) => {
                        rejectRender = rej;
                    }),
                })),
            };
            patchPdfPage(pg);

            const task = pg.render({
                canvasContext: ctx,
                viewport: { width: 800, height: 1000 },
            }) as { promise: Promise<void> };
            ctx.drawImage(
                { width: 220, height: 110 } as HTMLCanvasElement,
                0,
                0,
                220,
                110,
            );
            expect(getLastCanvas()?.width).toBe(220);

            const err = new Error("RenderingCancelledException");
            const callerHandled = task.promise.catch(() => "caught");
            rejectRender(err);
            expect(await callerHandled).toBe("caught");
            await new Promise((r) => setTimeout(r, 0));

            expect(getLastCanvas()?.width).toBe(0);
            expect(getLastCanvas()?.height).toBe(0);
            expect(unhandled).toEqual([]);
        } finally {
            process.off("unhandledRejection", onUnhandled);
            detachCanvasBlender(ctx);
            paperTheme.set("none");
        }
    });

    it("customDrawImage 在 dWidth/dHeight 为 0 时跳过 scratch，quadraticCurveTo 仅读取 1 次 getTransform()", () => {
        const { getLastCanvas } = stubScratchCanvas();
        const { ctx, getTransform, getImageData } = makeFakeCtx();
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });

        const img = { width: 200, height: 100 } as HTMLCanvasElement;
        ctx.drawImage(img, 0, 0, 0, 100);
        ctx.drawImage(img, 0, 0, 200, 0);
        expect(getLastCanvas()).toBeNull();
        expect(getImageData).not.toHaveBeenCalled();

        getTransform.mockClear();
        ctx.quadraticCurveTo(10, 20, 30, 40);
        expect(getTransform).toHaveBeenCalledTimes(1);

        blender.detach();
    });

    it("细线 stroke/strokeRect (<2px) 保留 pixelCache，粗线/HiDPI >=2px 清空缓存", () => {
        const { ctx, getImageData, setTransform } = makeFakeCtx({
            lineWidth: 1,
        });
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });

        ctx.fillStyle = "#e0e0e0";
        ctx.fillRect(0, 0, 400, 200);
        ctx.fillStyle = "#000000";
        ctx.fillText("a", 50, 50);
        expect(getImageData).toHaveBeenCalledTimes(1);

        // 细线 (1px @ 1×) 不清缓存
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.strokeRect(10, 10, 50, 50);
        ctx.fillText("b", 51, 51);
        expect(getImageData).toHaveBeenCalledTimes(1);

        // 粗线 (2px @ 1×) 清空缓存
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.fillText("c", 51, 51);
        expect(getImageData).toHaveBeenCalledTimes(2);

        // 1px @ 2× HiDPI (有效设备线宽 2px) 清空缓存
        ctx.lineWidth = 1;
        setTransform({ a: 2, b: 0, c: 0, d: 2, e: 0, f: 0 });
        ctx.strokeRect(0, 0, 10, 10);
        ctx.fillText("d", 25, 25);
        expect(getImageData).toHaveBeenCalledTimes(3);

        blender.detach();
    });

    it("fillText 无底色块跳过 save/restore，且 rectBBox/expandPathRect 仅调 1 次 getTransform()", () => {
        const { ctx, getTransform } = makeFakeCtx();
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });

        // 纯正文页（bgRects 为空）→ fillText 零 save/restore
        ctx.fillText("hello", 10, 20);
        expect(ctx.save).not.toHaveBeenCalled();
        expect(ctx.restore).not.toHaveBeenCalled();

        // rect() 调 expandPathRect → 只读 1 次 getTransform
        getTransform.mockClear();
        ctx.rect(10, 20, 100, 50);
        expect(getTransform).toHaveBeenCalledTimes(1);

        // 纯底色 fillRect 走 backgroundHex 快路径，不写入 bgRects
        ctx.fillStyle = "#FFFFFF"; // 映射为 #17140f
        getTransform.mockClear();
        ctx.fillRect(0, 0, 1000, 1400);
        expect(getTransform).toHaveBeenCalledTimes(1);
        ctx.fillText("after-bg", 10, 20);
        expect(ctx.save).not.toHaveBeenCalled();
        expect(ctx.restore).not.toHaveBeenCalled();

        blender.detach();
    });
});

describe("Track 2A: pdfSession 懒加载 downloadInfo", () => {
    it("getDownloadInfo 仅在 ensureDownloadInfo 时触发并缓存", async () => {
        const getDownloadInfo = vi.fn().mockResolvedValue({ length: 4242 });
        mockEventBusState.fakeDoc = {
            numPages: 3,
            annotationStorage: null,
            getOutline: () => Promise.resolve(null),
            getAttachments: () => Promise.resolve(null),
            getMetadata: () => Promise.resolve({ info: { Title: "Test" } }),
            getDownloadInfo,
            getPage: () =>
                Promise.resolve({
                    getViewport: () => ({ width: 595, height: 842 }),
                    render: () => undefined,
                }),
            saveDocument: () => Promise.resolve(new Uint8Array()),
        };

        const container = document.createElement("div");
        const viewerEl = document.createElement("div");
        document.body.appendChild(container);
        container.appendChild(viewerEl);

        const ready = vi.fn();
        const session = createPdfSession({
            url: "/api/test.pdf",
            container,
            viewerEl,
            onReady: ready,
        });
        await Promise.resolve();
        expect(ready).not.toHaveBeenCalled();
        await vi.waitFor(() => expect(session.loaded()).toBe(true));
        session.applyScale("125%");
        expect(session.viewer.currentScale).toBe(1.25);
        session.eventBus.dispatch("pagesinit", {});
        expect(ready).toHaveBeenCalledTimes(1);

        // 打开 PDF 时绝不急切拉取 getDownloadInfo
        await Promise.resolve();
        await Promise.resolve();
        expect(getDownloadInfo).not.toHaveBeenCalled();
        expect(session.meta().filesize).toBeUndefined();

        // 按需获取并缓存
        const size1 = await session.ensureDownloadInfo();
        const size2 = await session.ensureDownloadInfo();
        expect(size1).toBe(4242);
        expect(size2).toBe(4242);
        expect(session.meta().filesize).toBe(4242);
        expect(getDownloadInfo).toHaveBeenCalledTimes(1);

        session.dispose();
    });
});

describe("Track 2A: pdfCards 使用 annotationlayerrendered 替代全局 MutationObserver", () => {
    it("挂载时扫描既有链接注解，后续按事件标注并在清理时解绑", () => {
        const container = document.createElement("div");
        const existingPage = document.createElement("div");
        existingPage.innerHTML = `<section class="linkAnnotation"><a href="#cite.alpha">1</a></section>`;
        container.appendChild(existingPage);
        document.body.appendChild(container);

        const bus = mockEventBusState.makeBus();
        const destNames = new Set<string>();
        let dispose!: () => void;
        createRoot((d) => {
            dispose = d;
            usePdfCards({
                session: () =>
                    ({
                        loaded: () => true,
                        eventBus: bus,
                        viewer: { container },
                    }) as unknown as ReturnType<typeof createPdfSession>,
                paneEl: () => container,
                pdfDoc: () => null,
                destIndex: {
                    destNames,
                    destSites: new Map(),
                    destPos: new Map(),
                    destPoint: new Map(),
                    seqPageMap: new Map(),
                    scanWindow: () => {},
                    scanPage: async () => {},
                    resolveDest: async () => null,
                    ensureAllPages: async () => {},
                    ensureAllDestPoints: async () => {},
                    hitTlxsAt: () => null,
                    tlxsRectsOf: () => [],
                    hasTlxsOnPage: () => false,
                    tlxsIdsOnPage: () => [],
                    ensureTlxsPage: async () => {},
                    abort: () => {},
                },
                pageDiv: () => undefined,
                citeIndex: () => undefined,
                citeMeta: () => undefined,
            });
        });

        // 挂载前已存在的链接被立即标注
        expect(destNames.has("cite.alpha")).toBe(true);
        expect(
            existingPage.querySelector("a")?.hasAttribute("aria-label"),
        ).toBe(true);

        // 仅插入 textLayer span（不派发 annotationlayerrendered）不应触发任何扫描
        const page2 = document.createElement("div");
        page2.innerHTML = `<section class="linkAnnotation"><a href="#cite.beta">2</a></section>`;
        container.appendChild(page2);
        expect(destNames.has("cite.beta")).toBe(false);

        // 派发 PDF.js 原生 annotationlayerrendered → 立即标注
        bus.dispatch("annotationlayerrendered", {
            pageNumber: 2,
            source: { div: page2 },
        });
        expect(destNames.has("cite.beta")).toBe(true);
        expect(page2.querySelector("a")?.hasAttribute("aria-label")).toBe(true);

        // cleanup 注销事件监听
        dispose();
        const page3 = document.createElement("div");
        page3.innerHTML = `<section class="linkAnnotation"><a href="#cite.gamma">3</a></section>`;
        container.appendChild(page3);
        bus.dispatch("annotationlayerrendered", {
            pageNumber: 3,
            source: { div: page3 },
        });
        expect(destNames.has("cite.gamma")).toBe(false);
    });
});

describe("Track 2A: pdfDestIndex LRU(12) 与 needSeq 懒扫", () => {
    it("pageObjCache 上限 12 且按 LRU 淘汰（命中页保活，最久未用页淘汰）", async () => {
        const getPageCalls: number[] = [];
        const doc = {
            getPage: async (n: number) => {
                getPageCalls.push(n);
                return {
                    view: [0, 0, 600, 800],
                    getViewport: () => ({ width: 600, height: 800 }),
                    getAnnotations: async () => [],
                    getTextContent: async () => ({ items: [] }),
                };
            },
            getDestination: async (name: string) => [
                { num: Number(name), gen: 0 },
                { name: "FitH" },
                400,
            ],
            getPageIndex: async (ref: { num: number }) => ref.num - 1,
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 20,
            currentPage: () => 1,
        });

        // 填满 1..12
        for (let p = 1; p <= 12; p++) await idx.resolveDest(String(p));
        expect(getPageCalls).toHaveLength(12);

        // 命中第 1 页（经由 scanPage 走 getCachedPage）将其提升为 MRU
        await idx.scanPage(1, { needSeq: false });
        expect(getPageCalls).toHaveLength(12);

        // 载入第 13 页 → 淘汰最久未用的第 2 页（第 1 页保留）
        await idx.resolveDest("13");
        expect(getPageCalls).toHaveLength(13);

        // 访问第 1 页仍命中缓存；访问第 2 页重新调用 doc.getPage(2)
        await idx.scanPage(1, { needSeq: true });
        expect(getPageCalls).toHaveLength(13);

        await idx.scanPage(2, { needSeq: false });
        expect(getPageCalls).toHaveLength(14);
        expect(getPageCalls.at(-1)).toBe(2);
    });

    it("ensureAllPages({ needSeq: false }) 跳过 getTextContent，后续 needSeq: true 补扫 seq 且不重复写 destSites", async () => {
        const annotCalls = new Map<number, number>();
        const textCalls = new Map<number, number>();
        const id = `p0_mc${MCID_BASE + 9}`;
        const doc = {
            getPage: async (n: number) => ({
                view: [0, 0, 600, 800],
                getViewport: () => ({ width: 600, height: 800 }),
                getAnnotations: async () => {
                    annotCalls.set(n, (annotCalls.get(n) ?? 0) + 1);
                    return [{ dest: "cite.x", rect: [10, 700, 40, 720] }];
                },
                getTextContent: async () => {
                    textCalls.set(n, (textCalls.get(n) ?? 0) + 1);
                    return {
                        items:
                            n === 2
                                ? [
                                      {
                                          type: "beginMarkedContentProps",
                                          tag: "TLXC",
                                          id,
                                      },
                                      { type: "endMarkedContent" },
                                  ]
                                : [],
                    };
                },
            }),
            getDestination: async () => null,
            getPageIndex: async () => 0,
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 2,
            currentPage: () => 1,
        });

        await idx.ensureAllPages({ needSeq: false });
        expect(idx.destSites.get("cite.x")?.length).toBe(2);
        expect(textCalls.size).toBe(0);
        expect(idx.seqPageMap.get(9)).toBeUndefined();

        await idx.ensureAllPages({ needSeq: true });
        expect(textCalls.get(1)).toBe(1);
        expect(textCalls.get(2)).toBe(1);
        expect(idx.seqPageMap.get(9)?.page).toBe(2);
        // 绝不重复拉取 annotations 或重复写入 destSites
        expect(annotCalls.get(1)).toBe(1);
        expect(annotCalls.get(2)).toBe(1);
        expect(idx.destSites.get("cite.x")?.length).toBe(2);
    });
});

describe("PdfPane: ResizeObserver 相对缩放宽度重算", () => {
    it("宽度变化时防抖重算 page-width；0→>0 立即重算；忽略 width===0；不覆盖固定数值缩放", async () => {
        const origRO = globalThis.ResizeObserver;
        const roCallbacks: Array<() => void> = [];
        class MockRO {
            private cb: () => void;
            constructor(cb: ResizeObserverCallback) {
                this.cb = () => cb([], this as unknown as ResizeObserver);
                roCallbacks.push(this.cb);
            }
            observe() {}
            unobserve() {}
            disconnect() {
                const i = roCallbacks.indexOf(this.cb);
                if (i >= 0) roCallbacks.splice(i, 1);
            }
        }
        vi.stubGlobal("ResizeObserver", MockRO);

        mockEventBusState.fakeDoc = {
            numPages: 3,
            annotationStorage: null,
            getOutline: () => Promise.resolve(null),
            getAttachments: () => Promise.resolve(null),
            getMetadata: () => Promise.resolve({ info: {} }),
            getDownloadInfo: () => Promise.resolve({ length: 100 }),
            getPage: () =>
                Promise.resolve({
                    view: [0, 0, 600, 800],
                    getViewport: () => ({ width: 600, height: 800 }),
                    getAnnotations: async () => [],
                    getTextContent: async () => ({ items: [] }),
                    render: () => undefined,
                }),
            saveDocument: () => Promise.resolve(new Uint8Array()),
        };

        let width = 800;
        const origClientWidth = Object.getOwnPropertyDescriptor(
            HTMLElement.prototype,
            "clientWidth",
        );
        const origClientHeight = Object.getOwnPropertyDescriptor(
            HTMLElement.prototype,
            "clientHeight",
        );
        Object.defineProperty(HTMLElement.prototype, "clientWidth", {
            configurable: true,
            get() {
                return width;
            },
        });
        Object.defineProperty(HTMLElement.prototype, "clientHeight", {
            configurable: true,
            get() {
                return width > 0 ? 600 : 0;
            },
        });

        const [scaleVal, setScaleVal] = createSignal<string>("page-width");
        const [visible, setVisible] = createSignal(true);
        let dispose: (() => void) | undefined;
        try {
            let readyHandle:
                | { session: ReturnType<typeof createPdfSession> | null }
                | undefined;
            dispose = render(
                () =>
                    PdfPane({
                        side: "original",
                        url: "/api/resize.pdf",
                        get scaleValue() {
                            return scaleVal();
                        },
                        get visible() {
                            return visible();
                        },
                        onReady: (h) => {
                            readyHandle = h;
                        },
                    }),
                document.body,
            );
            await vi.waitFor(() =>
                expect(readyHandle?.session?.loaded()).toBe(true),
            );
            vi.useFakeTimers();
            const viewer = readyHandle!.session!.viewer as unknown as {
                currentScaleValue: string;
            };
            const scaleWrites: string[] = [];
            let cur = viewer.currentScaleValue;
            Object.defineProperty(viewer, "currentScaleValue", {
                configurable: true,
                get: () => cur,
                set: (v: string) => {
                    cur = v;
                    scaleWrites.push(v);
                },
            });

            const fireResize = (w: number) => {
                width = w;
                for (const cb of [...roCallbacks]) cb();
            };

            // 1. 宽度变化 800 → 640：防抖 80ms 后经 syncLayout 重算 page-width
            fireResize(640);
            expect(scaleWrites).toEqual([]);
            vi.advanceTimersByTime(80);
            expect(scaleWrites).toEqual(["page-width"]);

            // 2. 隐藏 width===0：忽略；RO 的 0→720 由 props.visible effect 接管，RO 不重复触发
            setVisible(false);
            fireResize(0);
            vi.advanceTimersByTime(100);
            expect(scaleWrites).toEqual(["page-width"]);
            fireResize(720);
            vi.advanceTimersByTime(100);
            expect(scaleWrites).toEqual(["page-width"]);

            // 3. props.visible false → true：0ms 立即同步调用 syncLayout，无需等 80ms
            setVisible(true);
            expect(scaleWrites).toEqual(["page-width", "page-width"]);

            // 4. 固定数值缩放 "1.25"：props.scaleValue 变化触发一次 syncLayout，后续宽度变化不覆盖
            setScaleVal("1.25");
            expect(scaleWrites).toEqual(["page-width", "page-width", "1.25"]);
            fireResize(900);
            vi.advanceTimersByTime(100);
            expect(scaleWrites).toEqual(["page-width", "page-width", "1.25"]);

            // 5. 切回 "page-fit"：恢复自适应重算
            setScaleVal("page-fit");
            expect(scaleWrites).toEqual([
                "page-width",
                "page-width",
                "1.25",
                "page-fit",
            ]);
            fireResize(1024);
            vi.advanceTimersByTime(80);
            expect(scaleWrites).toEqual([
                "page-width",
                "page-width",
                "1.25",
                "page-fit",
                "page-fit",
            ]);

            // 6. clientWidth <= 0 时 pages() 返回 [] 且不缓存；恢复可见后读取最新 offsetTop
            const handle = readyHandle as unknown as {
                pages(): { page: number; top: number; height: number }[];
            };
            const p1Div = document.createElement("div");
            let p1Top = 10;
            Object.defineProperty(p1Div, "offsetTop", {
                configurable: true,
                get: () => p1Top,
            });
            Object.defineProperty(p1Div, "offsetHeight", {
                configurable: true,
                get: () => 800,
            });
            (
                readyHandle!.session!.viewer as unknown as {
                    _pages: { div: HTMLElement }[];
                }
            )._pages = [{ div: p1Div }];
            readyHandle!.session!.eventBus.dispatch("pagesloaded", {});
            expect(handle.pages()[0]?.top).toBe(10);
            width = 0;
            expect(handle.pages()).toEqual([]);
            p1Top = 42;
            fireResize(720);
            expect(handle.pages()[0]?.top).toBe(42);
        } finally {
            dispose?.();
            vi.useRealTimers();
            if (origClientWidth) {
                Object.defineProperty(
                    HTMLElement.prototype,
                    "clientWidth",
                    origClientWidth,
                );
            }
            if (origClientHeight) {
                Object.defineProperty(
                    HTMLElement.prototype,
                    "clientHeight",
                    origClientHeight,
                );
            }
            globalThis.ResizeObserver = origRO;
        }
    });
});

describe("Track 1: pdfSession.applyScale 原始缩放设置", () => {
    it("applyScale 将百分比写入 currentScale，其余值写入 currentScaleValue", async () => {
        mockEventBusState.fakeDoc = {
            numPages: 2,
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
        };

        const container = document.createElement("div");
        const viewerEl = document.createElement("div");
        document.body.appendChild(container);
        container.appendChild(viewerEl);

        const session = createPdfSession({
            url: "/api/hidden.pdf",
            container,
            viewerEl,
        });
        await vi.waitFor(() => expect(session.loaded()).toBe(true));

        const viewer = session.viewer as unknown as {
            currentScaleValue: string;
            currentScale: number;
        };
        const writes: string[] = [];
        let sv = viewer.currentScaleValue;
        Object.defineProperty(viewer, "currentScaleValue", {
            configurable: true,
            get: () => sv,
            set: (v: string) => {
                sv = v;
                writes.push(v);
            },
        });

        session.applyScale("150%");
        expect(viewer.currentScale).toBe(1.5);
        session.applyScale("page-width");
        session.applyScale("page-fit");
        session.applyScale("bad%");
        expect(writes).toEqual(["page-width", "page-fit", "page-width"]);

        session.dispose();
    });
});

describe("PDF fast-scroll 根因修复回归", () => {
    it("patchPdfPage 传 { alpha: false, willReadFrequently: true } 并用设备像素 pageWidth/pageHeight（0 时回退 viewport）", () => {
        const scratchCtx = {
            clearRect: vi.fn(),
            drawImage: vi.fn(),
            getImageData: vi.fn(
                (_x: number, _y: number, w: number, h: number) => ({
                    data: new Uint8ClampedArray(w * h * 4).fill(240),
                    width: w,
                    height: h,
                }),
            ),
            putImageData: vi.fn(),
        };
        const origCreate = document.createElement.bind(document);
        vi.spyOn(document, "createElement").mockImplementation(
            (tag: string) => {
                const el = origCreate(tag);
                if (tag === "canvas") {
                    vi.spyOn(
                        el as HTMLCanvasElement,
                        "getContext",
                    ).mockReturnValue(
                        scratchCtx as unknown as CanvasRenderingContext2D,
                    );
                }
                return el;
            },
        );

        paperTheme.set("dark");
        try {
            const { ctx } = makeFakeCtx();
            (ctx.canvas as unknown as { width: number; height: number }).width =
                1600;
            (
                ctx.canvas as unknown as { width: number; height: number }
            ).height = 2000;
            const getContext = vi.fn(() => ctx);
            const canvas = { getContext } as unknown as HTMLCanvasElement;
            const pg = { render: vi.fn((_p: unknown) => undefined) };
            patchPdfPage(pg);

            // DPR=2：canvas 为 1600×2000，viewport 为 800×1000
            pg.render({ canvas, viewport: { width: 800, height: 1000 } });
            expect(getContext).toHaveBeenCalledWith("2d", {
                alpha: false,
                willReadFrequently: true,
            });

            // 1600×2000 浅色扫描页应命中 entirePage 并走 invert（putImageData）
            ctx.drawImage(
                { width: 1600, height: 2000 } as HTMLCanvasElement,
                0,
                0,
                1600,
                2000,
            );
            expect(scratchCtx.putImageData).toHaveBeenCalledTimes(1);

            // canvas 宽高为 0 时回退 viewport (800×1000)
            scratchCtx.putImageData.mockClear();
            const { ctx: zeroCtx } = makeFakeCtx();
            (
                zeroCtx.canvas as unknown as { width: number; height: number }
            ).width = 0;
            (
                zeroCtx.canvas as unknown as { width: number; height: number }
            ).height = 0;
            const pg2 = { render: vi.fn((_p: unknown) => undefined) };
            patchPdfPage(pg2);
            pg2.render({
                canvasContext: zeroCtx,
                viewport: { width: 800, height: 1000 },
            });
            zeroCtx.drawImage(
                { width: 800, height: 1000 } as HTMLCanvasElement,
                0,
                0,
                800,
                1000,
            );
            expect(scratchCtx.putImageData).toHaveBeenCalledTimes(1);

            // 切回 "none" 原纸模式后不再强制申请 willReadFrequently: true，保留 GPU 加速路径
            paperTheme.set("none");
            const noneGetContext = vi.fn(() => ctx);
            const noneCanvas = {
                getContext: noneGetContext,
            } as unknown as HTMLCanvasElement;
            const pgNone = { render: vi.fn((_p: unknown) => undefined) };
            patchPdfPage(pgNone);
            pgNone.render({
                canvas: noneCanvas,
                viewport: { width: 800, height: 1000 },
            });
            expect(noneGetContext).not.toHaveBeenCalled();

            detachCanvasBlender(ctx);
            detachCanvasBlender(zeroCtx);
        } finally {
            paperTheme.set("none");
        }
    });

    it("task.cancel() 在 origCancel() 之前 abort Blender，endDrawing→customDrawImage 立即短路且不误伤新渲染", () => {
        const { getLastCanvas } = stubScratchCanvas();
        const { ctx } = makeFakeCtx();
        const origDrawImage = ctx.drawImage as ReturnType<typeof vi.fn>;
        paperTheme.set("dark");
        try {
            let task1ScratchAtCancel = -1;
            let task1Cancelled = false;
            const pg = {
                render: vi
                    .fn()
                    .mockImplementationOnce(() => ({
                        promise: new Promise<void>(() => {}),
                        cancel: () => {
                            if (task1Cancelled) return;
                            task1Cancelled = true;
                            task1ScratchAtCancel = getLastCanvas()?.width ?? -1;
                            // 模拟 PDF.js cancel() 同步调用 gfx.endDrawing() -> drawImage
                            ctx.drawImage(
                                {
                                    width: 800,
                                    height: 1000,
                                } as HTMLCanvasElement,
                                0,
                                0,
                                800,
                                1000,
                            );
                        },
                    }))
                    .mockImplementationOnce(() => ({
                        promise: new Promise<void>(() => {}),
                        cancel: vi.fn(),
                    })),
            };
            patchPdfPage(pg);

            const task1 = pg.render({
                canvasContext: ctx,
                viewport: { width: 1000, height: 1400 },
            }) as { cancel(): void };
            // 先画一张图分配 scratch
            ctx.drawImage(
                { width: 200, height: 100 } as HTMLCanvasElement,
                0,
                0,
                200,
                100,
            );
            expect(getLastCanvas()?.width).toBe(200);
            origDrawImage.mockClear();

            // 取消 task1：在 origCancel() 运行前已释放 scratch，且 endDrawing 的 drawImage 直接短路
            task1.cancel();
            expect(task1ScratchAtCancel).toBe(0);
            expect(origDrawImage).not.toHaveBeenCalled();

            // 新渲染启动后再调用旧 task1.cancel() 不得 abort 新渲染
            pg.render({
                canvasContext: ctx,
                viewport: { width: 1000, height: 1400 },
            });
            ctx.drawImage(
                { width: 260, height: 130 } as HTMLCanvasElement,
                0,
                0,
                260,
                130,
            );
            expect(getLastCanvas()?.width).toBe(260);
            task1.cancel();
            expect(getLastCanvas()?.width).toBe(260);
            ctx.drawImage(
                { width: 300, height: 150 } as HTMLCanvasElement,
                0,
                0,
                300,
                150,
            );
            expect(getLastCanvas()?.width).toBe(300);
        } finally {
            detachCanvasBlender(ctx);
            paperTheme.set("none");
        }
    });

    it("Blender 守卫：NaN/零尺寸 samplePixel 与非有限 sx/sy 不抛错；overlay 保留非 source-over 混合模式；hook 异常不中断绘制", () => {
        const { getLastCanvas } = stubScratchCanvas();
        const { ctx, getImageData } = makeFakeCtx();
        const origDrawImage = ctx.drawImage as ReturnType<typeof vi.fn>;
        const origFillText = ctx.fillText as ReturnType<typeof vi.fn>;
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
            invertImages: false,
        });
        blender.pageWidth = 1000;
        blender.pageHeight = 1400;

        // 1. samplePixel 遇到 NaN / 零尺寸 canvas 安全返回 null 且不回读
        ctx.fillStyle = "#e0e0e0";
        ctx.fillRect(0, 0, 500, 500);
        ctx.fillStyle = "#000000";
        expect(() => ctx.fillText("nan", Number.NaN, 50)).not.toThrow();
        (ctx.canvas as unknown as { width: number; height: number }).width = 0;
        (ctx.canvas as unknown as { width: number; height: number }).height = 0;
        expect(() => ctx.fillText("zero", 50, 50)).not.toThrow();
        expect(getImageData).not.toHaveBeenCalled();

        // 恢复画布尺寸
        (ctx.canvas as unknown as { width: number; height: number }).width =
            1000;
        (ctx.canvas as unknown as { width: number; height: number }).height =
            1400;

        // 2. customDrawImage 遇到非有限 sx/sy 直接透传且不分配 scratch
        expect(() =>
            ctx.drawImage(
                { width: 200, height: 150 } as HTMLCanvasElement,
                Number.NaN,
                0,
                100,
                100,
                0,
                0,
                100,
                100,
            ),
        ).not.toThrow();
        expect(getLastCanvas()).toBeNull();

        // 3. overlay 分支保留非 source-over globalCompositeOperation 与原 globalAlpha
        let observedOp = "";
        let observedAlpha = -1;
        origDrawImage.mockImplementationOnce(() => {
            observedOp = ctx.globalCompositeOperation;
            observedAlpha = ctx.globalAlpha;
        });
        // 使用彩色像素确保走 overlay（而非 distinctColors <= 2 的 replace）
        const colorPixels = new Uint8ClampedArray(16 * 4);
        for (let i = 0; i < 16; i++) {
            colorPixels[i * 4] = (i * 37) % 255;
            colorPixels[i * 4 + 1] = (i * 71) % 255;
            colorPixels[i * 4 + 2] = (i * 113) % 255;
            colorPixels[i * 4 + 3] = 255;
        }
        const origCreate = document.createElement.bind(document);
        vi.spyOn(document, "createElement").mockImplementation(
            (tag: string) => {
                const el = origCreate(tag);
                if (tag === "canvas") {
                    vi.spyOn(
                        el as HTMLCanvasElement,
                        "getContext",
                    ).mockReturnValue({
                        clearRect: vi.fn(),
                        drawImage: vi.fn(),
                        getImageData: vi.fn(() => ({
                            data: colorPixels,
                            width: 4,
                            height: 4,
                        })),
                        putImageData: vi.fn(),
                    } as unknown as CanvasRenderingContext2D);
                }
                return el;
            },
        );
        ctx.globalCompositeOperation = "multiply";
        ctx.globalAlpha = 0.5;
        ctx.drawImage({ width: 4, height: 4 } as HTMLCanvasElement, 0, 0, 4, 4);
        expect(observedOp).toBe("multiply");
        expect(observedAlpha).toBe(0.5);

        // 4. Blender 内部 hook 异常不会抛入 PDF.js
        getImageData.mockImplementationOnce(() => {
            throw new Error("tainted canvas");
        });
        expect(() => ctx.fillText("safe", 50, 50)).not.toThrow();
        expect(origFillText).toHaveBeenCalledWith("safe", 50, 50, undefined);

        blender.detach();
    });

    it("Blender Path2D fill 不再触发全页 hasUnknownFill 逐字回读，同时保持高亮底框文字反转", () => {
        const { ctx, getImageData } = makeFakeCtx();
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });
        blender.pageWidth = 1000;
        blender.pageHeight = 1400;

        // 1. 纯白清屏 + 黑色分数线/标点 + 浅粉彩底纹（L > 85 → 压暗至 L ~ 15..27）均不触发逐字回读
        ctx.fillStyle = "#ffffff";
        ctx.fill({} as Path2D);
        ctx.fillStyle = "#000000";
        ctx.fill({} as Path2D);
        ctx.fillStyle = "#fff9db";
        ctx.fill({} as Path2D);
        ctx.fillStyle = "#000000";
        for (let i = 0; i < 150; i++) {
            ctx.fillText("a", i * 6, 100);
        }
        expect(getImageData).not.toHaveBeenCalled();

        // 2. 明亮彩色底纹（#ffcc00）后的盒内文字仍会被反转以保证可读性
        const boxHex = (() => {
            ctx.fillStyle = "#ffcc00";
            return ctx.fillStyle;
        })();
        const br = parseInt(boxHex.slice(1, 3), 16);
        const bg = parseInt(boxHex.slice(3, 5), 16);
        const bb = parseInt(boxHex.slice(5, 7), 16);
        ctx.fill({} as Path2D);
        blender.detach();

        // 直接检测传给内部 origFillText 时的 ctx.fillStyle
        const seenFills: string[] = [];
        const { ctx: ctx2, getImageData: getImageData2 } = makeFakeCtx();
        const innerFillText = ctx2.fillText as ReturnType<typeof vi.fn>;
        innerFillText.mockImplementation(() => {
            seenFills.push(ctx2.fillStyle as string);
        });
        const blender2 = new Blender(ctx2, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });
        blender2.pageWidth = 1000;
        blender2.pageHeight = 1400;
        ctx2.fillStyle = "#ffcc00";
        ctx2.fill({} as Path2D);
        getImageData2.mockImplementation((_x, _y, w, h) => ({
            data: new Uint8ClampedArray([br, bg, bb, 255]),
            width: w,
            height: h,
        }));
        ctx2.fillStyle = "#000000";
        ctx2.fillText("inside-box", 50, 50);
        expect(seenFills[0]).toBe("#17140f");

        // 3. 离开高亮底框落回背景纸面后，连续 miss 达到预算上限即停止回读
        getImageData2.mockClear();
        getImageData2.mockImplementation((_x, _y, w, h) => ({
            data: new Uint8ClampedArray([0x17, 0x14, 0x0f, 255]),
            width: w,
            height: h,
        }));
        for (let i = 0; i < 200; i++) {
            ctx2.fillText("b", i * 8, 300);
        }
        expect(getImageData2.mock.calls.length).toBeLessThanOrEqual(64);
        blender2.detach();
    });

    it("pdfDestIndex.scanWindow 防抖 120ms 合并快速滚动，abort() 清理待执行定时器，scanPage 保持即时", async () => {
        vi.useFakeTimers();
        try {
            const scanned: number[] = [];
            const fakeDoc = {
                getPage: vi.fn(async (n: number) => {
                    scanned.push(n);
                    return {
                        getViewport: () => ({ width: 600, height: 800 }),
                        getAnnotations: async () => [],
                        getTextContent: async () => ({ items: [] }),
                    };
                }),
            } as unknown as PdfDocLike;

            const idx = createPdfDestIndex({
                pdfDoc: () => fakeDoc,
                numPages: () => 50,
                currentPage: () => 1,
            });

            // 连续快滚 1 → 5 → 10 → 20：期间零 Worker RPC
            idx.scanWindow(1);
            await vi.advanceTimersByTimeAsync(40);
            idx.scanWindow(5);
            await vi.advanceTimersByTimeAsync(40);
            idx.scanWindow(10);
            await vi.advanceTimersByTimeAsync(40);
            idx.scanWindow(20);
            expect(scanned).toEqual([]);

            // 120ms 后仅扫描最终页 20 ± 2
            await vi.advanceTimersByTimeAsync(120);
            expect(scanned.sort((a, b) => a - b)).toEqual([18, 19, 20, 21, 22]);

            // 直接调用 scanPage 保持即时（不走防抖）
            scanned.length = 0;
            await idx.scanPage(3);
            expect(scanned).toEqual([3]);

            // abort() 取消待执行的 scanWindow 定时器
            scanned.length = 0;
            idx.scanWindow(40);
            idx.abort();
            await vi.advanceTimersByTimeAsync(500);
            expect(scanned).toEqual([]);
        } finally {
            vi.useRealTimers();
        }
    });
});
