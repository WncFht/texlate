// @vitest-environment jsdom
// Wave 2B 全套 P0 修复 + 生命周期/懒索引回归测试：
//   P0 #1: data-sid 冲突根治（cursor 用 data-csid，stripSentSpans 只剥 span.ens/zhs[data-sid]）+ 统一无空格中文分句
//   P0 #2: alignment.ts 双折线（colAware 2D 仅用于 pos.x != null；pos.x == null 走 1D PAVA 严格单调，消除 0.98→0.02 跳回）
//   P0 #3: citations.ts extractBibAtDest 原生 bottom-up Y 轴（拒绝 Y 轴倒置假命中）
//   P0 #4: published_rev 原子重载（preserveReading 保留用户阅读态）+ store 托管 retranslateChunk try/finally（零 pending 泄漏）
//   P0 #5: hjfy-pdflatex 多片段 /TLXC BDC 锚（pdfDestIndex 取 min(page)+完整 [begin,end]；sentalign 收集全部片段不提前 break）
//   P0 #6: Blender overlay save/restore 不泄 globalAlpha + sWidth=0 守卫 + ctx.fill() 路径 bbox 1×1 像素采样 + detach() 完整还原
//   额外：SyncEngine ignoreTop 250ms TTL 过期、DomPane 失败不触发 onReady、PdfDestIndex 3 级懒扫描 ≤5 页

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot } from "solid-js";
import { render } from "solid-js/web";

import { segmentBlock } from "../reader/cmd/cursor";
import { injectSentSpans, stripSentSpans } from "../reader/align/sentInject";
import { SentAlignSession } from "../reader/align/sentAlign";
import { createPositionMapper, type Alignment } from "../reader/logic/alignment";
import { extractBibAtDest, type PdfDocLike } from "../reader/cite/citations";
import { createPdfDestIndex } from "../reader/pdf/pdfDestIndex";
import { MCID_BASE } from "../reader/pdf/pdfSeq";
import { Blender } from "../reader/pdf/blender";
import { detachCanvasBlender, patchPdfPage } from "../reader/pdf/pdfTheme";
import { SyncEngine, type PaneLike } from "../reader/logic/sync";
import DomPane from "../reader/panes/DomPane";
import { createReaderStore, revKeyOf } from "../reader/state/readerStore";
import { api, type ReaderInfo } from "../api/client";
import { taskStore } from "../stores/tasks";
import { settingsStore } from "../stores/settings";
import { snap } from "./fakes";

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.useRealTimers();
});

// ================================================================ P0 #1

describe("P0 #1: data-sid 零冲突 + 统一 EN/ZH 无空格分句", () => {
    it("无空格中文按 align/sentseg 切句，哨兵写 data-csid，stripSentSpans 不误删游标哨兵", () => {
        const pane = document.createElement("div");
        pane.className = "pane";
        pane.dataset.side = "translated";
        const body = document.createElement("div");
        body.className = "pane-html-body";
        body.innerHTML = `<section data-chunk="0">第一句结束。第二句继续！第三句结尾？</section>`;
        pane.appendChild(body);
        document.body.appendChild(pane);

        const block = body.querySelector("[data-chunk]")!;
        const marks = segmentBlock(block, 0, "zh");
        expect(marks).toHaveLength(3);
        for (const m of marks) {
            expect(m.marker.dataset.csid).toMatch(/^0:\d+$/);
            expect(m.marker.getAttribute("data-sid")).toBeNull();
        }

        // 在同一块注入 sentalign 句 span（带 data-sid），再剥离
        injectSentSpans(block, "zh");
        expect(block.querySelectorAll("span.zhs[data-sid]").length).toBe(3);

        stripSentSpans(body);
        // sentalign span 全部清除，而 cursor 的 <i class="sb" data-csid="..."> 完好无损
        expect(block.querySelectorAll("span.zhs[data-sid]").length).toBe(0);
        expect(block.querySelectorAll("i.sb[data-csid]").length).toBe(3);
    });
});

// ================================================================ P0 #2

describe("P0 #2: alignment.ts 双栏垂直滚动严格单调（零 0.98→0.02 回弹）", () => {
    const twoColAlignment: Alignment = {
        kind: "landmarks",
        pairs: [
            // 第 1 页左栏（x=0.15）与右栏（x=0.65）交替覆盖 frac 0.05..0.95
            {
                id: "L1",
                original: { page: 1, fraction: 0.05, x: 0.15 },
                translated: { page: 1, fraction: 0.05, x: 0.15 },
            },
            {
                id: "L2",
                original: { page: 1, fraction: 0.95, x: 0.15 },
                translated: { page: 1, fraction: 0.95, x: 0.15 },
            },
            {
                id: "R1",
                original: { page: 1, fraction: 0.05, x: 0.65 },
                translated: { page: 2, fraction: 0.05, x: 0.15 },
            },
            {
                id: "R2",
                original: { page: 1, fraction: 0.95, x: 0.65 },
                translated: { page: 2, fraction: 0.95, x: 0.15 },
            },
            {
                id: "P2",
                original: { page: 2, fraction: 0.5, x: 0.15 },
                translated: { page: 3, fraction: 0.5, x: 0.15 },
            },
        ],
    };

    it("垂直滚动（pos.x == null）走 1D PAVA 等张单调折线，跨页内全程单调不降", () => {
        const map = createPositionMapper(twoColAlignment, {
            original: 3,
            translated: 4,
        });
        let prevLinear = -1;
        for (let page = 1; page <= 3; page++) {
            for (let step = 0; step <= 20; step++) {
                const pos = { page, fraction: step / 20 };
                const dst = map(pos, "original");
                const lin = dst.page - 1 + dst.fraction;
                expect(lin).toBeGreaterThanOrEqual(prevLinear - 1e-9);
                prevLinear = lin;
            }
        }
        // 端点精确钉住
        expect(map({ page: 1, fraction: 0 }, "original")).toEqual({
            page: 1,
            fraction: 0,
        });
    });

    it("定点点击（pos.x != null）保留 2D colAware 区分左右栏", () => {
        const map = createPositionMapper(twoColAlignment, {
            original: 3,
            translated: 4,
        });
        const leftHit = map({ page: 1, fraction: 0.5, x: 0.15 }, "original");
        const rightHit = map({ page: 1, fraction: 0.5, x: 0.65 }, "original");
        // 左栏落译文第 1 页，右栏落译文第 2 页
        expect(leftHit.page).toBe(1);
        expect(rightHit.page).toBe(2);
    });

    it("单地标（n=1）与极近重复 x（ε=1e-4）不产 NaN 且严格单调", () => {
        const dupAl: Alignment = {
            kind: "landmarks",
            pairs: [
                {
                    id: "d1",
                    original: { page: 1, fraction: 0.5 },
                    translated: { page: 1, fraction: 0.3 },
                },
                {
                    id: "d2",
                    original: { page: 1, fraction: 0.5 + 1e-5 },
                    translated: { page: 1, fraction: 0.7 },
                },
            ],
        };
        const mapDup = createPositionMapper(dupAl, {
            original: 2,
            translated: 2,
        });
        const mid = mapDup({ page: 1, fraction: 0.5 }, "original");
        expect(Number.isFinite(mid.fraction)).toBe(true);
        expect(mid.fraction).toBeGreaterThanOrEqual(0.3);
        expect(mid.fraction).toBeLessThanOrEqual(0.7);

        const singleAl: Alignment = {
            kind: "landmarks",
            pairs: [
                {
                    id: "only",
                    original: { page: 1, fraction: 0.4 },
                    translated: { page: 2, fraction: 0.2 },
                },
            ],
        };
        const mapOne = createPositionMapper(singleAl, {
            original: 2,
            translated: 3,
        });
        const r = mapOne({ page: 1, fraction: 0.4 }, "original");
        expect(r.page).toBe(2);
        expect(r.fraction).toBeCloseTo(0.2, 4);
    });
});

// ================================================================ P0 #3

describe("P0 #3: extractBibAtDest 原生 bottom-up Y 轴", () => {
    it("FitH 720 命中页面顶部条目，不误取底部 y=80 的倒置诱饵", async () => {
        const ref = { num: 3, gen: 0 };
        const doc = {
            getDestination: async () => [ref, { name: "FitH" }, 720],
            getPageIndex: async () => 0,
            getPage: async () => ({
                getViewport: () => ({ width: 600, height: 800 }),
                getTextContent: async () => ({
                    items: [
                        {
                            str: "[1] Vaswani et al. Attention Is All You Need.",
                            transform: [1, 0, 0, 1, 60, 720],
                        },
                        {
                            str: "NeurIPS 2017.",
                            transform: [1, 0, 0, 1, 75, 706],
                        },
                        {
                            str: "[99] Inverted decoy at bottom.",
                            transform: [1, 0, 0, 1, 60, 80],
                        },
                    ],
                }),
            }),
        } as unknown as PdfDocLike;

        const hit = await extractBibAtDest(doc, "cite.vaswani");
        expect(hit?.text).toContain("Vaswani");
        expect(hit?.text).toContain("NeurIPS 2017");
        expect(hit?.text).not.toContain("decoy");
    });
});

// ================================================================ P0 #4

describe("P0 #4: published_rev 原子重载与 store 托管 retranslateChunk", () => {
    it("revKeyOf 优先 published_rev，非终态返回 null", () => {
        expect(revKeyOf(null)).toBeNull();
        expect(
            revKeyOf(snap("t1", { status: "translating", published_rev: 1 })),
        ).toBeNull();
        const k1 = revKeyOf(snap("t1", { status: "done", published_rev: 1 }));
        const k2 = revKeyOf(snap("t1", { status: "done", published_rev: 2 }));
        expect(k1).toBe("rev:1:done");
        expect(k2).toBe("rev:2:done");
        expect(k1).not.toBe(k2);
    });

    it("published_rev 递增触发原子重载且 preserveReading 保留用户模式/缩放", async () => {
        const info1: ReaderInfo = {
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "split", zoom: "100%", sync: true },
        };
        const info2: ReaderInfo = {
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "original", zoom: "75%", sync: false },
        };
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_rev", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "tasks").mockResolvedValue([
            snap("t_rev", { status: "done", published_rev: 1 }),
        ]);
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        const readerSpy = vi
            .spyOn(api, "reader")
            .mockResolvedValueOnce(info1)
            .mockResolvedValueOnce(info2);
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        vi.spyOn(globalThis, "fetch").mockImplementation(
            async () =>
                new Response(
                    JSON.stringify({
                        chunks: [
                            { seq: 0, en: "hello", zh: "旧译", status: "ok" },
                        ],
                    }),
                    { status: 200 },
                ),
        );

        await taskStore.refresh();

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({
                taskId: () => "t_rev",
                nav: vi.fn(),
            });
        });

        // 首次装载（createEffect 响应 taskStore 自动完成）
        await vi.waitFor(() => {
            expect(store.mode()).toBe("split");
            expect(store.zoom()).toBe("100%");
        });

        // 用户修改阅读模式与缩放
        store.setMode("translated");
        store.setZoom("150%");

        // 服务端发布新修订版本（published_rev: 2）→ preserveReading=true
        taskStore.patch("t_rev", { status: "done", published_rev: 2 });
        await vi.waitFor(() => expect(readerSpy).toHaveBeenCalledTimes(2));

        // 保留用户当前阅读态，不被服务端旧 reading 覆写
        expect(store.mode()).toBe("translated");
        expect(store.zoom()).toBe("150%");

        dispose();
    });

    it("retranslateChunk 失败时 try/finally 清空 retxPending（零泄漏），成功时原子 patch dual", async () => {
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_retx", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
        });
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(globalThis, "fetch").mockImplementation(
            async () =>
                new Response(
                    JSON.stringify({
                        chunks: [
                            { seq: 5, en: "src", zh: "旧译文", status: "ok" },
                        ],
                    }),
                    { status: 200 },
                ),
        );

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({
                taskId: () => "t_retx",
                nav: vi.fn(),
            });
        });
        await store.loadReader({
            preserveReading: false,
            revKey: "rev:1:done",
        });

        // 1. 失败分支：retxPending 必须在 finally 中清理
        vi.spyOn(api, "retranslateChunk").mockRejectedValueOnce(
            new Error("server 500"),
        );
        await store.retranslateChunk(5);
        expect(store.retxPending.has(5)).toBe(false);

        // 2. 成功分支：轮询拿到新译文后原子 patch dual.chunks
        vi.useFakeTimers();
        vi.spyOn(api, "retranslateChunk").mockResolvedValueOnce({
            task_id: "t_retx",
            seq: 5,
            status: "queued",
        });
        vi.spyOn(api, "taskChunksSeqs").mockResolvedValueOnce({
            total: 1,
            chunks: [
                {
                    chunk_id: "c_5",
                    seq: 5,
                    kind: "paragraph",
                    en: "src",
                    zh: "新译文",
                    status: "ok",
                },
            ],
        });
        const p = store.retranslateChunk(5);
        expect(store.retxPending.has(5)).toBe(true);
        await vi.advanceTimersByTimeAsync(1600);
        await p;
        expect(store.retxPending.has(5)).toBe(false);
        expect(store.dual()?.chunks?.find((c) => c.seq === 5)?.zh).toBe(
            "新译文",
        );

        dispose();
    });
});

// ================================================================ P0 #5

describe("P0 #5: hjfy-pdflatex 多片段 /TLXC BDC 锚全收集", () => {
    it("PdfDestIndex.scanPage 乱序扫描仍记录最早页 min(page) 与完整 [begin, end]", async () => {
        const id = `p0_mc${MCID_BASE + 12}`;
        const makePage = (items: unknown[]) => ({
            getViewport: () => ({ width: 600, height: 800 }),
            getAnnotations: async () => [],
            getTextContent: async () => ({ items }),
        });
        const pages: Record<number, unknown> = {
            1: makePage([
                { type: "beginMarkedContentProps", tag: "TLXC", id },
                { str: "frag1", transform: [1, 0, 0, 1, 50, 700] },
                { type: "endMarkedContent" },
                { type: "beginMarkedContentProps", tag: "TLXC", id },
                { str: "frag2", transform: [1, 0, 0, 1, 50, 620] },
                { type: "endMarkedContent" },
            ]),
            2: makePage([
                { type: "beginMarkedContentProps", tag: "TLXC", id },
                { str: "frag3-page2", transform: [1, 0, 0, 1, 50, 740] },
                { type: "endMarkedContent" },
            ]),
        };
        const fakeDoc = {
            getPage: async (n: number) => pages[n],
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => fakeDoc,
            numPages: () => 2,
            currentPage: () => 2,
        });

        // 先扫第 2 页，再扫第 1 页（乱序）
        await idx.scanPage(2);
        expect(idx.seqPageMap.get(12)?.page).toBe(2);

        await idx.scanPage(1);
        const row = idx.seqPageMap.get(12)!;
        // 必须取最早页 1，且 [begin, end] 覆盖本页全部 /TLXC 片段（item 0..5，非首片段 0..2）
        expect(row.page).toBe(1);
        expect(row.begin).toBe(0);
        expect(row.end).toBe(5);
    });

    it("sentalign 跨多个 markedContent 片段与相邻页全收集，不在首宿主 break", async () => {
        const makeRect = (top: number, height: number, width = 600): DOMRect =>
            ({
                top,
                left: 0,
                width,
                height,
                right: width,
                bottom: top + height,
                x: 0,
                y: top,
                toJSON: () => ({}),
            }) as DOMRect;

        const makeMarked = (page: number, texts: string[]) => {
            const p = document.createElement("div");
            p.setAttribute("data-page-number", String(page));
            p.getBoundingClientRect = () => makeRect(0, 800, 600);
            const leaves: HTMLElement[] = [];
            texts.forEach((txt, i) => {
                const host = document.createElement("span");
                host.className = "markedContent";
                host.id = `p${page}_mc${MCID_BASE + 7}`;
                const leaf = document.createElement("span");
                leaf.textContent = txt;
                leaf.getBoundingClientRect = () => makeRect(100 + i * 24, 16, 200);
                host.appendChild(leaf);
                p.appendChild(host);
                leaves.push(leaf);
            });
            document.body.appendChild(p);
            return leaves;
        };

        // 同 seq=7 在第 1 页拆成 2 个独立 markedContent 片段 + 第 2 页延续 1 个片段
        const leavesP1 = makeMarked(1, ["First sentence here. ", "Second "]);
        const leavesP2 = makeMarked(2, ["sentence continues here."]);
        const allLeaves = [...leavesP1, ...leavesP2];

        const flashed: HTMLElement[][] = [];
        const session = new SentAlignSession({
            seqPos: () => ({ page: 1, fraction: 0.2 }),
            pdfSeqLeaves: () => allLeaves,
            pdfDest: async () => [{ num: 1, gen: 0 }, { name: "XYZ" }, 0, 700, null],
            pdfJump: async () => ({
                pre: { page: 1, fraction: 0 },
                post: { page: 1, fraction: 0.2 },
            }),
            pdfFlashEls: (_dst, els) => {
                flashed.push(els);
            },
            seqOfChunk: () => 7,
        });

        const enBody = document.createElement("div");
        enBody.innerHTML = `<div data-chunk="7">First sentence here. Second sentence continues here.</div>`;
        document.body.appendChild(enBody);

        await session.mountSide("en", enBody, { kind: "html" });
        session.mountPdfSide("zh");

        // 点击第 2 句（落在跨片段/跨页尾部）→ 必须命中 leavesP1[1] + leavesP2[0]
        const spans = [...enBody.querySelectorAll<HTMLElement>("span.ens[data-sid]")];
        expect(spans.length).toBe(2);
        spans[1]!.dispatchEvent(
            new MouseEvent("click", { bubbles: true, clientX: 10, clientY: 10 }),
        );
        await new Promise((r) => setTimeout(r, 20));
        expect(flashed.length).toBeGreaterThan(0);
        const flat = flashed.flat();
        // 必须能触达第 2 个 markedContent 片段与第 2 页叶节点（旧代码在首 host 就 break 了！）
        expect(flat.some((el) => el === leavesP2[0])).toBe(true);
        session.destroy();
    });
});

// ================================================================ P0 #6

describe("P0 #6: Blender 正确性 + 1×1 采样 + detach 还原", () => {
    function makeFakeCtx() {
        const getImageData = vi.fn(
            (_x: number, _y: number, w: number, h: number) => ({
                data: new Uint8ClampedArray(w * h * 4).fill(240),
                width: w,
                height: h,
            }),
        );
        let fillStyleVal = "#000000";
        let strokeStyleVal = "#000000";
        const stateStack: { globalAlpha: number; fillStyle: string }[] = [];
        const ctx: Record<string, unknown> = {
            canvas: { width: 1000, height: 1400 },
            globalAlpha: 1,
            globalCompositeOperation: "source-over",
            save: vi.fn(function (this: Record<string, unknown>) {
                stateStack.push({
                    globalAlpha: this.globalAlpha as number,
                    fillStyle: fillStyleVal,
                });
            }),
            restore: vi.fn(function (this: Record<string, unknown>) {
                const top = stateStack.pop();
                if (top) {
                    this.globalAlpha = top.globalAlpha;
                    fillStyleVal = top.fillStyle;
                }
            }),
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
            getTransform: vi.fn(() => ({
                a: 1,
                b: 0,
                c: 0,
                d: 1,
                e: 0,
                f: 0,
            })),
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
        };
    }

    it("overlay drawImage 包裹 save/restore 不泄漏 globalAlpha=0.8，且零尺寸安全返回", () => {
        const { ctx } = makeFakeCtx();
        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
            invertImages: false,
        });
        blender.pageWidth = 1000;
        blender.pageHeight = 1400;

        // 1. 退化尺寸 sWidth=0 / NaN 不抛错
        expect(() =>
            ctx.drawImage({ width: 0, height: 100 } as HTMLCanvasElement, 0, 0),
        ).not.toThrow();
        expect(() =>
            ctx.drawImage(
                { width: 100, height: 100 } as HTMLCanvasElement,
                0,
                0,
                Number.NaN,
                100,
            ),
        ).not.toThrow();

        // 2. 正常图走 overlay 分支：执行完毕 globalAlpha 还原为 1
        ctx.globalAlpha = 1;
        ctx.drawImage({ width: 200, height: 150 } as HTMLCanvasElement, 10, 20);
        expect(ctx.globalAlpha).toBe(1);

        blender.detach();
    });

    it("ctx.fill() 追踪路径 bbox 并仅在命中时做 1×1（4 字节）采样与 4px 缓存，detach 完整还原", () => {
        const { ctx, getImageData } = makeFakeCtx();
        const origFillText = ctx.fillText;
        const origFillDesc = Object.getOwnPropertyDescriptor(ctx, "fillStyle");

        const blender = new Blender(ctx, {
            background: "#17140f",
            foreground: "#e8e3d9",
        });
        blender.pageWidth = 1000;
        blender.pageHeight = 1400;

        // 在 (100, 100)..(300, 160) 用路径画 \colorbox 背景块
        ctx.fillStyle = "#e0e0e0";
        ctx.beginPath();
        ctx.moveTo(100, 100);
        ctx.lineTo(300, 100);
        ctx.lineTo(300, 160);
        ctx.lineTo(100, 160);
        ctx.fill();

        // 在背景块外写字：零 getImageData 调用！
        ctx.fillStyle = "#000000";
        ctx.fillText("outside", 500, 500);
        expect(getImageData).not.toHaveBeenCalled();

        // 在背景块内写字：触发 1×1 采样（绝对禁止 1000×1400 全页回读！）
        ctx.fillText("inside-1", 150, 130);
        expect(getImageData).toHaveBeenCalledTimes(1);
        const [, , w, h] = getImageData.mock.calls[0]!;
        expect(w).toBe(1);
        expect(h).toBe(1);

        // 同 4px 网格内第二次写字命中缓存，零新增回读
        ctx.fillText("inside-2", 151, 131);
        expect(getImageData).toHaveBeenCalledTimes(1);

        // 新绘制使 4px 缓存失效，再采样一次
        ctx.fillRect(100, 100, 200, 60);
        ctx.fillText("inside-3", 150, 130);
        expect(getImageData).toHaveBeenCalledTimes(2);

        // detach() 完整还原原始方法与 descriptor
        blender.detach();
        expect(ctx.fillText).toBe(origFillText);
        const afterDesc = Object.getOwnPropertyDescriptor(ctx, "fillStyle");
        expect(afterDesc?.get).toBe(origFillDesc?.get);
    });

    it("pdfTheme 切回 none 时自动调用 detachCanvasBlender 解绑", () => {
        const { ctx } = makeFakeCtx();
        const origFillText = ctx.fillText;
        const page = {
            render: vi.fn(),
        };
        patchPdfPage(page);

        // 1. 深色主题渲染 → 挂载 Blender
        settingsStore.setPaperTheme("dark");
        page.render({
            canvasContext: ctx,
            viewport: { width: 1000, height: 1400 },
        });
        expect(ctx.fillText).not.toBe(origFillText);

        // 2. 切回 none → 彻底解绑恢复原方法
        settingsStore.setPaperTheme("none");
        page.render({
            canvasContext: ctx,
            viewport: { width: 1000, height: 1400 },
        });
        expect(ctx.fillText).toBe(origFillText);
        detachCanvasBlender(ctx);
    });
});

// ================================================================ 生命周期与 3 级懒索引

describe("生命周期与 3 级懒加载回归", () => {
    it("SyncEngine: ignoreTop 在 250ms TTL 过期后自动解锁，不再永久卡死同步", async () => {
        vi.useFakeTimers();
        const mkPane = (side: "original" | "translated"): PaneLike => {
            const el = document.createElement("div");
            let top = 0;
            Object.defineProperty(el, "scrollTop", {
                get: () => top,
                set: (v: number) => {
                    top = v;
                },
            });
            Object.defineProperty(el, "clientHeight", {
                get: () => 500,
            });
            return {
                side,
                el,
                pages: () => [{ page: 1, top: 0, height: 1000 }],
            };
        };
        const a = mkPane("original");
        const b = mkPane("translated");
        const eng = new SyncEngine(a, b, (pos) => pos);

        // a 滚动 → 写 b.scrollTop 并设 b 的 ignoreTop
        a.el.scrollTop = 200;
        a.el.dispatchEvent(new Event("scroll"));
        await vi.advanceTimersByTimeAsync(20);
        expect(b.el.scrollTop).toBe(200);

        // 超过 250ms TTL（即使 b 没发回声 scroll）→ b 的后续主动滚动不得被吞
        await vi.advanceTimersByTimeAsync(300);
        b.el.scrollTop = 600;
        b.el.dispatchEvent(new Event("scroll"));
        await vi.advanceTimersByTimeAsync(20);
        expect(a.el.scrollTop).toBe(600);

        eng.dispose();
    });

    it("DomPane: fetch 失败时不触发 onReady", async () => {
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response("not found", { status: 404 }),
        );
        const onReady = vi.fn();
        const dispose = render(
            () =>
                DomPane({
                    side: "original",
                    url: "/api/files/t1/en.html",
                    onReady,
                }),
            document.body,
        );
        await new Promise((r) => setTimeout(r, 30));
        expect(onReady).not.toHaveBeenCalled();
        expect(document.querySelector(".pane-error")).not.toBeNull();
        dispose();
    });

    it("PdfDestIndex.scanWindow: 100 页文档仅扫 currentPage ± 2（≤5 页）", async () => {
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
            numPages: () => 100,
            currentPage: () => 10,
        });

        idx.scanWindow(10);
        await new Promise((r) => setTimeout(r, 20));
        expect(scanned.sort((a, b) => a - b)).toEqual([8, 9, 10, 11, 12]);
        expect(scanned.length).toBeLessThanOrEqual(5);
    });
});
