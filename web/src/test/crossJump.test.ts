// @vitest-environment jsdom
// Track 2 跨栏句级对位回归测试：
//   - DOM↔DOM / PDF↔PDF / DOM→PDF / PDF→DOM 统一 DP alignBeads（含锚点）
//   - PDF 悬停与点击 100% 同源 pdfSentUnder + 缓存断连重建
//   - DOM→PDF 悬停精准高亮目标句叶（不整段高亮）
//   - 单栏自动分栏 ensureDstVisible + navController skipAutoJump / 双 rAF 防竞态
//   - 统一 viewportFrac 纵轴对齐 + 事件驱动 waitForPageTextLayer + 精调滚位 + 竞态取消
//   - SyncEngine.holdAfterJump 防跳后 1px 回弹
//   - 持久化 .sa-active 生命周期（双侧落点 / 闪示后留存 / 再次点击替换 / Esc 清空 / 空白点击清空）
//   - PDF 拖拽 (>5px) 与修饰键点击守卫
//   - 暗色纸面 CSS 完整覆写校验

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal, untrack } from "solid-js";
import { SentAlignSession, type SaSide } from "../reader/align/sentAlign";
import { EscStack } from "../reader/cmd/keymap";
import type { DocId, Pos } from "../reader/logic/alignment";
import { SyncEngine, type PageGeom, type PaneLike } from "../reader/logic/sync";
import { createNavController } from "../reader/state/navController";
import type { ReaderStore } from "../reader/state/readerStore";
import type { Mode } from "../reader/chrome/Toolbar";

const tick = (ms = 10): Promise<void> => new Promise((r) => setTimeout(r, ms));

const rectOf = (top: number, left = 0, width = 100, height = 14): DOMRect =>
    ({
        top,
        left,
        width,
        height,
        right: left + width,
        bottom: top + height,
        x: left,
        y: top,
        toJSON: () => ({}),
    }) as DOMRect;

const paneBody = (inner: string): HTMLElement => {
    const b = document.createElement("div");
    b.className = "pane-body";
    b.innerHTML = inner;
    document.body.appendChild(b);
    return b;
};

/** 构造模拟 PDF 页面与 markedContent 句叶（带真实几何矩形以触发几何分词） */
const makePdfPageLeaves = (
    page: number,
    mcid: number,
    texts: string[],
    tops?: number[],
): { pageEl: HTMLElement; leaves: HTMLElement[] } => {
    const pg = document.createElement("div");
    pg.setAttribute("data-page-number", String(page));
    pg.className = "page";
    const tl = document.createElement("div");
    tl.className = "textLayer";
    const mc = document.createElement("span");
    mc.className = "markedContent";
    mc.id = `_mc${mcid}`;
    const leaves: HTMLElement[] = [];
    for (let i = 0; i < texts.length; i++) {
        const sp = document.createElement("span");
        sp.textContent = texts[i]!;
        const y = tops?.[i] ?? 100 + i * 30;
        sp.getBoundingClientRect = () => rectOf(y, 20, 240, 14);
        mc.appendChild(sp);
        leaves.push(sp);
    }
    tl.appendChild(mc);
    pg.appendChild(tl);
    pg.getBoundingClientRect = () => rectOf(0, 0, 500, 1000);
    document.body.appendChild(pg);
    return { pageEl: pg, leaves };
};

beforeEach(() => {
    document.body.innerHTML = "";
});

afterEach(() => {
    vi.restoreAllMocks();
});

// ================================================================ 1. 统一 DP alignBeads

describe("统一 DP alignBeads 句级对位（跨 DOM & PDF）", () => {
    it("DOM↔DOM 传入 extractSentAnchors：Fig. 2 / 图 2 锚点纠偏长度波动", async () => {
        // 刻意制造长度不对称但带有强编号锚点（Fig. 2 / [7]）的三句段落
        const en = paneBody(
            `<div data-chunk="c0"><p>` +
                `Short intro. ` +
                `As illustrated in Fig. 2 and [7], our model converges quickly. ` +
                `Final remark.` +
                `</p></div>`,
        );
        const zh = paneBody(
            `<div data-chunk="c0"><p>` +
                `这是一段相对展开较长的中文引言背景介绍内容。` +
                `如图 2 与 [7] 所示收敛。` +
                `结论。` +
                `</p></div>`,
        );
        const s = new SentAlignSession();
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);
        const enAnchor = en.querySelector('[data-sid="c0.1"]')!;
        const zhAnchor = zh.querySelector('[data-sid="c0.1"]')!;
        expect(enAnchor.getAttribute("data-bead")).toBeTruthy();
        expect(zhAnchor.getAttribute("data-bead")).toBe(
            enAnchor.getAttribute("data-bead"),
        );
        s.destroy();
    });

    it("PDF↔PDF 悬停与点击共用 pdfSentUnder + DP alignBeads（双侧精确句叶一致）", async () => {
        const enPdf = makePdfPageLeaves(
            2,
            1001,
            [
                "Background motivation sentence here. ",
                "See Fig. 3 for the ablation results. ",
                "Concluding remark.",
            ],
            [120, 260, 400],
        );
        const zhPdf = makePdfPageLeaves(
            3,
            2001,
            ["背景动机说明。", "消融结果见图 3。", "总结陈词。"],
            [150, 320, 480],
        );
        const tinted: { side: SaSide; texts: string[]; cls: string }[] = [];
        const flashed: string[][] = [];
        const dests: { page: number; frac: number; vf?: number }[] = [];

        const s = new SentAlignSession({
            seqPos: (_seq, side) => ({
                page: side === "en" ? 2 : 3,
                fraction: 0.1,
            }),
            pdfSeqLeaves: (side, seq) =>
                seq === 10
                    ? side === "en"
                        ? enPdf.leaves
                        : zhPdf.leaves
                    : [],
            pdfTintEls: (side, els, cls) =>
                tinted.push({
                    side,
                    texts: els.map((e) => e.textContent ?? ""),
                    cls,
                }),
            pdfFlashEls: (_dst, els) =>
                flashed.push(els.map((e) => e.textContent ?? "")),
            pdfDest: (_dst, pos, vf) => {
                dests.push({ page: pos.page, frac: pos.fraction, vf });
                return [pos.page - 1, { name: "XYZ" }, null, 0, null];
            },
            pdfJump: () =>
                Promise.resolve({
                    pre: { page: 1, fraction: 0 },
                    post: { page: 3, fraction: 0.32 },
                }),
        });
        s.mountPdfSide("en");
        s.mountPdfSide("zh");
        s.mountPdfHoverSource(
            "en",
            enPdf.pageEl,
            () => 10,
            () => ({ page: 2, fraction: 0.26 }),
        );
        s.mountPdfClickSource(
            "en",
            enPdf.pageEl,
            () => ({ page: 2, fraction: 0.26 }),
            () => 10,
        );

        // 悬停第二句（Fig. 3）
        enPdf.leaves[1]!.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 30,
                clientY: 265,
            }),
        );
        expect(tinted).toContainEqual({
            side: "en",
            texts: ["See Fig. 3 for the ablation results. "],
            cls: "sa-hot",
        });
        expect(tinted).toContainEqual({
            side: "zh",
            texts: ["消融结果见图 3。"],
            cls: "sa-peer",
        });

        // 点击同一叶：落点与悬停 100% 一致，且 viewportFrac 透传给 pdfDest
        enPdf.leaves[1]!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 30,
                clientY: 265,
            }),
        );
        await tick();
        expect(dests).toHaveLength(1);
        expect(dests[0]!.page).toBe(3);
        expect(dests[0]!.frac).toBeCloseTo(0.32, 2);
        // srcY=260 / pageH=1000 = 0.26（位于 [0.18, 0.72]）
        expect(dests[0]!.vf).toBeCloseTo(0.26, 2);
        expect(flashed).toEqual([["消融结果见图 3。"]]);
        // 双侧均带上持久化 .sa-active
        expect(enPdf.leaves[1]!.classList.contains("sa-active")).toBe(true);
        expect(zhPdf.leaves[1]!.classList.contains("sa-active")).toBe(true);
        expect(zhPdf.leaves[0]!.classList.contains("sa-active")).toBe(false);
        s.destroy();
    });

    it("pdfSentCache 断连校验：PDF.js 重绘移除旧叶后自动重建分句缓存", async () => {
        const enPdf = makePdfPageLeaves(1, 101, ["Alpha one. ", "Beta two."]);
        let zhPdf = makePdfPageLeaves(1, 201, ["甲一。", "乙二。"]);
        const flashed: HTMLElement[][] = [];

        const s = new SentAlignSession({
            seqPos: () => ({ page: 1, fraction: 0.1 }),
            pdfSeqLeaves: (side) =>
                side === "en" ? enPdf.leaves : zhPdf.leaves,
            pdfFlashEls: (_dst, els) => flashed.push(els),
            pdfDest: (_d, pos) => [pos.page - 1, { name: "XYZ" }, null, 0, null],
            pdfJump: () =>
                Promise.resolve({
                    pre: { page: 1, fraction: 0 },
                    post: { page: 1, fraction: 0.1 },
                }),
        });
        s.mountPdfSide("zh");
        s.mountPdfClickSource(
            "en",
            enPdf.pageEl,
            () => ({ page: 1, fraction: 0.1 }),
            () => 1,
        );

        enPdf.leaves[0]!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        await tick();
        const firstHit = flashed[0]![0]!;
        expect(firstHit).toBe(zhPdf.leaves[0]);

        // 模拟 PDF.js 重绘：移除旧页 DOM 并换上全新叶节点
        zhPdf.pageEl.remove();
        expect(firstHit.isConnected).toBe(false);
        zhPdf = makePdfPageLeaves(1, 201, ["甲一。", "乙二。"]);

        enPdf.leaves[0]!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        await tick();
        const secondHit = flashed[1]![0]!;
        expect(secondHit).toBe(zhPdf.leaves[0]);
        expect(secondHit).not.toBe(firstHit);
        expect(secondHit.isConnected).toBe(true);
        s.destroy();
    });

    it("DOM→PDF 悬停：目标叶存在时仅高亮对应句叶，绝不整段 pdfHover", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First sentence here. Second sentence with Fig. 4. Third sentence.</p></div>`,
        );
        const zhPdf = makePdfPageLeaves(2, 301, [
            "第一句。",
            "包含图 4 的第二句。",
            "第三句。",
        ]);
        const tinted: string[][] = [];
        const wholeChunkHover = vi.fn();

        const s = new SentAlignSession({
            seqOfChunk: (k) => (k === "c0" ? 88 : null),
            seqPos: () => ({ page: 2, fraction: 0.1 }),
            pdfSeqLeaves: (side, seq) =>
                side === "zh" && seq === 88 ? zhPdf.leaves : [],
            pdfTintEls: (_dst, els) =>
                tinted.push(els.map((e) => e.textContent ?? "")),
            pdfHover: wholeChunkHover,
        });
        await s.mountSide("en", en);
        s.mountPdfSide("zh");

        en.querySelector('[data-sid="c0.1"]')!.dispatchEvent(
            new MouseEvent("pointerover", { bubbles: true }),
        );
        expect(tinted).toEqual([["包含图 4 的第二句。"]]);
        // 不应再触发整段高亮（clearHot 的 null 清理除外）
        const nonNullHovers = wholeChunkHover.mock.calls.filter(
            (c) => c[1] != null,
        );
        expect(nonNullHovers).toHaveLength(0);
        s.destroy();
    });

    it("PDF→DOM 悬停与点击：走 DP alignBeads 精确落句 + 统一 viewportFrac 滚位", async () => {
        const enPdf = makePdfPageLeaves(
            1,
            401,
            ["Intro sentence. ", "See Table 2 for metrics. ", "Tail."],
            [200, 450, 700],
        );
        const zh = paneBody(
            `<div data-chunk="c0"><p>引言。指标见表 2。尾句。</p></div>`,
        );
        zh.getBoundingClientRect = () => rectOf(0, 0, 500, 1000);
        zh.scrollTop = 100;

        const s = new SentAlignSession({
            seqOfChunk: (k) => (k === "c0" ? 55 : null),
            seqPos: () => ({ page: 1, fraction: 0.2 }),
            pdfSeqLeaves: (side, seq) =>
                side === "en" && seq === 55 ? enPdf.leaves : [],
        });
        await s.mountSide("zh", zh);
        s.mountPdfHoverSource(
            "en",
            enPdf.pageEl,
            () => 55,
            () => ({ page: 1, fraction: 0.45 }),
        );
        s.mountPdfClickSource(
            "en",
            enPdf.pageEl,
            () => ({ page: 1, fraction: 0.45 }),
            () => 55,
        );

        const targetSpan = zh.querySelector<HTMLElement>('[data-sid="c0.1"]')!;
        targetSpan.getBoundingClientRect = () => rectOf(800, 20, 200, 18);

        // 悬停第二句 → DOM 仅 c0.1 挂 sa-peer
        enPdf.leaves[1]!.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 40,
                clientY: 455,
            }),
        );
        const peers = [...zh.querySelectorAll(".sa-peer")];
        expect(peers).toEqual([targetSpan]);

        // 点击第二句：srcY=450 / 1000 = 0.45 → 目标句对齐到 450px（800 - 450 = +350 → scrollTop=450）
        enPdf.leaves[1]!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 40,
                clientY: 455,
            }),
        );
        expect(zh.scrollTop).toBeCloseTo(450, 1);
        expect(targetSpan.classList.contains("sa-active")).toBe(true);
        expect(enPdf.leaves[1]!.classList.contains("sa-active")).toBe(true);
        s.destroy();
    });
});

// ================================================================ 2. 单栏自动分栏与双 rAF

describe("单栏自动分栏与 navController planModeChange 防竞态", () => {
    it("ensureDstVisible 异步分栏：等待布局完成后再执行跳转，且快速二次点击取消陈旧跳转", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First one. Second two.</p></div>`,
        );
        const zh = paneBody(`<div data-chunk="c0"><p>甲一。乙二。</p></div>`);
        const resolvers: (() => void)[] = [];
        const ensureDstVisible = vi.fn(
            () =>
                new Promise<void>((resolve) => {
                    resolvers.push(resolve);
                }),
        );
        const land = vi.fn();
        const s = new SentAlignSession({
            ensureDstVisible,
            anim: { land },
        });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        // 连续点第一句与第二句，均在分栏布局等待中
        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(ensureDstVisible).toHaveBeenCalledWith("zh");
        expect(land).not.toHaveBeenCalled();

        en.querySelector('[data-sid="c0.1"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        // 第一个 resolve 已被第二次点击的 jumpGen 取消
        resolvers[0]!();
        await tick();
        expect(land).not.toHaveBeenCalled();

        // 第二个 resolve 落地 c0.1
        resolvers[1]!();
        await tick();
        expect(land).toHaveBeenCalledTimes(1);
        const landedEls = land.mock.calls[0]![1] as Element[];
        expect(landedEls[0]!.getAttribute("data-sid")).toBe("c0.1");
        s.destroy();
    });

    it("同步点击立即递增 jumpGen，取消仍在飞行的异步 ensureDstVisible 跳转", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First one. Second two.</p></div>`,
        );
        const zh = paneBody(`<div data-chunk="c0"><p>甲一。乙二。</p></div>`);
        let resolveFirst!: () => void;
        let callCount = 0;
        const ensureDstVisible = vi.fn(() => {
            callCount++;
            if (callCount === 1) {
                return new Promise<void>((r) => {
                    resolveFirst = r;
                });
            }
            // 第二次点击目标侧已可见，同步返回 undefined
            return undefined;
        });
        const land = vi.fn();
        const s = new SentAlignSession({
            ensureDstVisible,
            anim: { land },
        });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        // 1) 第一次点击触发异步分栏等待
        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(land).not.toHaveBeenCalled();

        // 2) 第二次点击同步落地 c0.1
        en.querySelector('[data-sid="c0.1"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(land).toHaveBeenCalledTimes(1);
        expect((land.mock.calls[0]![1] as Element[])[0]!.getAttribute("data-sid")).toBe(
            "c0.1",
        );

        // 3) 第一次异步 Promise 晚到结算，不得覆盖 c0.1
        resolveFirst();
        await tick();
        expect(land).toHaveBeenCalledTimes(1);
        expect(zh.querySelector('[data-sid="c0.1"]')!.classList.contains("sa-active")).toBe(
            true,
        );
        expect(zh.querySelector('[data-sid="c0.0"]')!.classList.contains("sa-active")).toBe(
            false,
        );
        s.destroy();
    });

    it("navController planModeChange：skipAutoJump 跳过自动跳转，常规切换等待双 rAF 后跳转，gotoPage 解除跳后挂起", () => {
        const rafQueue: FrameRequestCallback[] = [];
        vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
            rafQueue.push(cb);
            return rafQueue.length;
        });
        vi.stubGlobal("cancelAnimationFrame", vi.fn());

        let dispose!: () => void;
        try {
            const ctx = createRoot((d) => {
                dispose = d;
                const [mode, setMode] = createSignal<Mode>("original");
                const [active, setActive] = createSignal<DocId>("original");
                const [syncing, setSyncing] = createSignal(true);
                const [zoom, setZoom] = createSignal("page-width");
                const [swapped] = createSignal(false);
                const jumpOriginal = vi.fn();
                const jumpTranslated = vi.fn();

                const makeHandle = (
                    side: DocId,
                    jump: ReturnType<typeof vi.fn>,
                ) => {
                    const el = document.createElement("div");
                    Object.defineProperty(el, "clientHeight", { value: 600 });
                    return {
                        side,
                        el,
                        pages: (): PageGeom[] => [
                            { page: 1, top: 0, height: 1000 },
                        ],
                        capture: () => ({ page: 1, fraction: 0.2 }),
                        jump,
                        gotoPage: vi.fn(),
                        scrollTopFor: () => 0,
                    };
                };
                const origH = makeHandle("original", jumpOriginal);
                const transH = makeHandle("translated", jumpTranslated);

                const fakeStore = {
                    taskId: () => "t1",
                    task: () => null,
                    info: () => null,
                    dual: () => null,
                    mode,
                    setMode,
                    active,
                    setActive,
                    syncing,
                    setSyncing,
                    zoom,
                    setZoom,
                    swapped,
                    view: () => "pdf" as const,
                    seqposMap: () => null,
                    pageCounts: () => ({ original: 5, translated: 5 }),
                    handles: () => ({ original: origH, translated: transH }),
                    mapper: () => (pos: Pos) => pos,
                    paneVisible: (side: DocId) =>
                        mode() === "split" || mode() === side,
                } as unknown as ReaderStore;

                const nav = createNavController(fakeStore);
                return { nav, mode, setMode, origH, jumpTranslated };
            });

            // 1) skipAutoJump: true → 切双栏前即激活 navMuteUntil、建引擎后 holdAfterJump 且不排 modeJumpRaf
            ctx.nav.planModeChange("split", { skipAutoJump: true });
            expect(untrack(ctx.mode)).toBe("split");
            expect(ctx.nav.navMuteUntil()).toBeGreaterThan(performance.now());
            expect(rafQueue).toHaveLength(0);
            expect(ctx.jumpTranslated).not.toHaveBeenCalled();

            // 2) gotoPage 调用 releaseJumpHold，使引擎立刻解除跳后挂起
            const eng = ctx.nav.engine();
            expect(eng).not.toBeNull();
            const releaseSpy = vi.spyOn(eng!, "releaseJumpHold");
            ctx.nav.gotoPage(3);
            expect(releaseSpy).toHaveBeenCalledTimes(1);
            expect(ctx.origH.gotoPage).toHaveBeenCalledWith(3);

            // 3) 切回单栏，再测常规切双栏（translated 曾隐藏 → 双 rAF 后才 jump）
            ctx.setMode("original");
            ctx.nav.planModeChange("split");
            expect(untrack(ctx.mode)).toBe("split");
            expect(rafQueue).toHaveLength(1);
            // 第一帧 rAF：仅排第二帧，尚未 jump（留给 ResizeObserver reapplyFit）
            rafQueue.shift()!(16);
            expect(ctx.jumpTranslated).not.toHaveBeenCalled();
            expect(rafQueue).toHaveLength(1);
            // 第二帧 rAF：执行 jump
            rafQueue.shift()!(32);
            expect(ctx.jumpTranslated).toHaveBeenCalledTimes(1);
        } finally {
            dispose?.();
            vi.unstubAllGlobals();
        }
    });
});

// ================================================================ 3. 事件驱动 textLayer 等待与精调

describe("事件驱动 waitForPageTextLayer、精调滚位与 holdAfterJump", () => {
    it("目标页 textLayer 未就绪时等待 waitForPageTextLayer，就绪后精调滚位 + 落句高亮", async () => {
        const enPdf = makePdfPageLeaves(
            1,
            501,
            ["Lead sentence. ", "Second sentence with Eq. (5)."],
            [100, 400],
        );
        const zhScroller = document.createElement("div");
        zhScroller.getBoundingClientRect = () => rectOf(0, 0, 500, 1000);
        zhScroller.scrollTop = 200;
        document.body.appendChild(zhScroller);

        let zhLeaves: HTMLElement[] = [];
        let resolveWait!: (ok: boolean) => void;
        const waitCalls: { dst: SaSide; page: number }[] = [];
        const flashed: string[][] = [];
        const land = vi.fn();

        const s = new SentAlignSession({
            seqPos: (_seq, side) => ({
                page: side === "en" ? 1 : 4,
                fraction: 0.2,
            }),
            pdfSeqLeaves: (side) => (side === "en" ? enPdf.leaves : zhLeaves),
            pdfScroller: () => zhScroller,
            waitForPageTextLayer: (dst, page) => {
                waitCalls.push({ dst, page });
                return new Promise<boolean>((r) => {
                    resolveWait = r;
                });
            },
            pdfFlashEls: (_dst, els) =>
                flashed.push(els.map((e) => e.textContent ?? "")),
            pdfDest: (_d, pos) => [pos.page - 1, { name: "XYZ" }, null, 0, null],
            pdfJump: () =>
                Promise.resolve({
                    pre: { page: 1, fraction: 0 },
                    post: { page: 4, fraction: 0.2 },
                }),
            anim: { land },
        });
        s.mountPdfSide("zh");
        s.mountPdfClickSource(
            "en",
            enPdf.pageEl,
            () => ({ page: 1, fraction: 0.4 }),
            () => 9,
        );

        // 点击第二句（srcY=400 / 1000 → viewportFrac=0.40）
        enPdf.leaves[1]!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 30,
                clientY: 405,
            }),
        );
        await tick();
        // 目标页尚未渲染 → 等待 waitForPageTextLayer(zh, 4)
        expect(waitCalls).toEqual([{ dst: "zh", page: 4 }]);
        expect(flashed).toEqual([]);
        expect(land).not.toHaveBeenCalled();

        // 目标页 textlayerrendered：叶 1 当前 top=650（偏离 0.40*1000=400 达 +250px > 12px）
        const zhPage = makePdfPageLeaves(
            4,
            601,
            ["首句。", "含式 (5) 的第二句。"],
            [500, 650],
        );
        zhLeaves = zhPage.leaves;
        resolveWait(true);
        await tick();

        // 精调滚位：scrollTop = 200 + (650 - 400) = 450
        expect(zhScroller.scrollTop).toBeCloseTo(450, 1);
        expect(flashed).toEqual([["含式 (5) 的第二句。"]]);
        expect(land).toHaveBeenCalledTimes(1);
        expect(zhLeaves[1]!.classList.contains("sa-active")).toBe(true);
        s.destroy();
    });

    it("快速连续点击取消前一次在飞 waitForPageTextLayer（flashGen 单调递增）", async () => {
        const enPdf = makePdfPageLeaves(1, 701, [
            "First sentence. ",
            "Second sentence.",
        ]);
        const zhPdf = makePdfPageLeaves(2, 801, ["句甲。", "句乙。"]);
        let zhReady = false;
        const waiters: ((ok: boolean) => void)[] = [];
        const flashed: string[][] = [];

        const s = new SentAlignSession({
            seqPos: (_seq, side) => ({
                page: side === "en" ? 1 : 2,
                fraction: 0.1,
            }),
            pdfSeqLeaves: (side) =>
                side === "en" ? enPdf.leaves : zhReady ? zhPdf.leaves : [],
            waitForPageTextLayer: () =>
                new Promise<boolean>((r) => {
                    waiters.push(r);
                }),
            pdfFlashEls: (_dst, els) =>
                flashed.push(els.map((e) => e.textContent ?? "")),
            pdfDest: (_d, pos) => [pos.page - 1, { name: "XYZ" }, null, 0, null],
            pdfJump: () =>
                Promise.resolve({
                    pre: { page: 1, fraction: 0 },
                    post: { page: 2, fraction: 0.1 },
                }),
        });
        s.mountPdfSide("zh");
        s.mountPdfClickSource(
            "en",
            enPdf.pageEl,
            () => ({ page: 1, fraction: 0.1 }),
            () => 3,
        );

        enPdf.leaves[0]!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        await tick();
        enPdf.leaves[1]!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        await tick();
        expect(waiters).toHaveLength(2);

        zhReady = true;
        waiters[0]!(true); // 过期等待返回应被忽略
        await tick();
        expect(flashed).toEqual([]);

        waiters[1]!(true); // 最新等待落定句乙
        await tick();
        expect(flashed).toEqual([["句乙。"]]);
        s.destroy();
    });

    it("onJumpSettled → SyncEngine.holdAfterJump：跳后 1px 残余滚动绝不反向拉回源栏，用户 wheel 后恢复同步", async () => {
        const makePane = (side: DocId, scrollTop: number): PaneLike => {
            const el = document.createElement("div");
            Object.defineProperty(el, "clientHeight", { value: 500 });
            el.scrollTop = scrollTop;
            document.body.appendChild(el);
            return {
                side,
                el,
                pages: () => [{ page: 1, top: 0, height: 2000 }],
            };
        };
        const paneA = makePane("original", 100);
        const paneB = makePane("translated", 800);
        const engine = new SyncEngine(paneA, paneB, (pos) => pos);

        const en = paneBody(`<div data-chunk="c0"><p>One. Two.</p></div>`);
        const zh = paneBody(`<div data-chunk="c0"><p>一。二。</p></div>`);
        const s = new SentAlignSession({
            onJumpSettled: () => engine.holdAfterJump(),
        });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );

        // 模拟目标栏跳后 1px 布局抖动触发 scroll → 不得把 paneA 拉到 paneB 的 801
        paneB.el.scrollTop = 801;
        paneB.el.dispatchEvent(new Event("scroll"));
        await tick(30);
        expect(paneA.el.scrollTop).toBe(100);

        // 用户主动滚动（wheel）解除 holdAfterJump 后，正常双向同步恢复
        paneB.el.dispatchEvent(new Event("wheel"));
        paneB.el.scrollTop = 900;
        paneB.el.dispatchEvent(new Event("scroll"));
        await tick(30);
        expect(paneA.el.scrollTop).toBe(900);

        engine.dispose();
        s.destroy();
    });
});

// ================================================================ 4. sa-active 与交互守卫

describe("持久化 .sa-active 生命周期、拖拽/修饰键守卫与暗色纸面样式", () => {
    it(".sa-active：跳后双侧持久留存（sa-flash 结束后仍在），下次点击替换，Esc/空白点击清空", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First. Second.</p></div><div class="empty-gap"></div>`,
        );
        const zh = paneBody(`<div data-chunk="c0"><p>一。二。</p></div>`);
        const s = new SentAlignSession({ flashMs: 20 });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        const en0 = en.querySelector('[data-sid="c0.0"]')!;
        const en1 = en.querySelector('[data-sid="c0.1"]')!;
        const zh0 = zh.querySelector('[data-sid="c0.0"]')!;
        const zh1 = zh.querySelector('[data-sid="c0.1"]')!;

        // 1) 点击第一句 → 双侧 sa-active，且 sa-flash 过期后 sa-active 仍存
        en0.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(en0.classList.contains("sa-active")).toBe(true);
        expect(zh0.classList.contains("sa-active")).toBe(true);
        expect(zh0.classList.contains("sa-flash")).toBe(true);
        await tick(40);
        expect(zh0.classList.contains("sa-flash")).toBe(false);
        expect(en0.classList.contains("sa-active")).toBe(true);
        expect(zh0.classList.contains("sa-active")).toBe(true);

        // 2) 点击第二句 → 旧 pair 清空，新 pair 激活
        en1.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(en0.classList.contains("sa-active")).toBe(false);
        expect(zh0.classList.contains("sa-active")).toBe(false);
        expect(en1.classList.contains("sa-active")).toBe(true);
        expect(zh1.classList.contains("sa-active")).toBe(true);

        // 3) 按 Escape → 全部清空
        document.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(document.querySelectorAll(".sa-active")).toHaveLength(0);

        // 4) 再次激活后点击空白背景 → 清空
        en0.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(document.querySelectorAll(".sa-active")).toHaveLength(2);
        en.querySelector(".empty-gap")!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(document.querySelectorAll(".sa-active")).toHaveLength(0);
        s.destroy();
    });

    it("PDF 点击守卫：拖拽 >5px 与修饰键不触发跨栏跳，轻点 ≤5px 正常跳", async () => {
        const pdf = paneBody(`<div class="textLayer"><span>line.</span></div>`);
        const jumped = vi.fn();
        const s = new SentAlignSession({
            seqPos: () => ({ page: 2, fraction: 0.2 }),
            pdfDest: (_d, pos) => [pos.page - 1, { name: "XYZ" }, null, 0, null],
            pdfJump: () => {
                jumped();
                return Promise.resolve({
                    pre: { page: 1, fraction: 0 },
                    post: { page: 2, fraction: 0.2 },
                });
            },
        });
        s.mountPdfSide("zh");
        s.mountPdfClickSource(
            "en",
            pdf,
            () => ({ page: 1, fraction: 0.2 }),
            () => 12,
        );
        const sp = pdf.querySelector("span")!;

        // 拖拽 10px（> 5px）→ 拦下
        sp.dispatchEvent(
            new MouseEvent("pointerdown", {
                bubbles: true,
                clientX: 10,
                clientY: 10,
            }),
        );
        sp.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 20,
                clientY: 10,
            }),
        );
        await tick();
        expect(jumped).not.toHaveBeenCalled();

        // 修饰键（Cmd / Ctrl / Alt / Shift）→ 全拦下
        for (const mod of ["metaKey", "ctrlKey", "altKey", "shiftKey"] as const) {
            sp.dispatchEvent(
                new MouseEvent("click", {
                    bubbles: true,
                    clientX: 10,
                    clientY: 10,
                    [mod]: true,
                }),
            );
        }
        await tick();
        expect(jumped).not.toHaveBeenCalled();

        // 轻微抖动 ≤5px → 正常跳转
        sp.dispatchEvent(
            new MouseEvent("pointerdown", {
                bubbles: true,
                clientX: 10,
                clientY: 10,
            }),
        );
        sp.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 12,
                clientY: 11,
            }),
        );
        await tick();
        expect(jumped).toHaveBeenCalledTimes(1);
        s.destroy();
    });

    it("统一 EscStack：handleEsc=false 时由 EscStack 以最低优先级（sent）收口，不与上层浮层双塌", async () => {
        const en = paneBody(`<div data-chunk="c0"><p>One. Two.</p></div>`);
        const zh = paneBody(`<div data-chunk="c0"><p>一。二。</p></div>`);
        const s = new SentAlignSession({ handleEsc: false });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        const stack = new EscStack();
        let citeOpen = true;
        let selOpen = true;
        stack.bind("cite", {
            isOpen: () => citeOpen,
            close: () => {
                citeOpen = false;
            },
        });
        stack.bind("sel", {
            isOpen: () => selOpen,
            close: () => {
                selOpen = false;
            },
        });
        stack.bind("sent", {
            isOpen: () => s.hasActive(),
            close: () => s.clearActive(),
        });

        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(s.hasActive()).toBe(true);

        // 直接派发裸 document Escape：handleEsc=false 不应私自清空
        document.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(s.hasActive()).toBe(true);

        // EscStack 按 cite > sel > sent 逐层塌陷，sent 优先级最低
        expect(stack.collapseTop()?.layer).toBe("cite");
        expect(s.hasActive()).toBe(true);
        expect(stack.collapseTop()?.layer).toBe("sel");
        expect(s.hasActive()).toBe(true);
        expect(stack.collapseTop()?.layer).toBe("sent");
        expect(s.hasActive()).toBe(false);
        expect(document.querySelectorAll(".sa-active")).toHaveLength(0);
        s.destroy();
    });

    it("pdfJumpFlash 兜底传入目标 pos（非 20% 焦点线 r.post），且 unmountSide 无条件清 active", async () => {
        const pdf = paneBody(`<div class="textLayer"><span>line.</span></div>`);
        const flashPos: Pos[] = [];
        const s = new SentAlignSession({
            mapPos: () => ({ page: 5, fraction: 0.72 }),
            pdfDest: (_d, pos) => [pos.page - 1, { name: "XYZ" }, 0, 0, null],
            pdfJump: () =>
                Promise.resolve({
                    pre: { page: 1, fraction: 0 },
                    post: { page: 5, fraction: 0.2 }, // 20% 焦点线，与目标 0.72 不同
                }),
            pdfFlash: (_d, pos) => {
                flashPos.push(pos);
                return [pdf.querySelector("span")!];
            },
        });
        s.mountPdfSide("zh");
        s.mountPdfClickSource(
            "en",
            pdf,
            () => ({ page: 1, fraction: 0.72 }),
        );
        pdf.querySelector("span")!.dispatchEvent(
            new MouseEvent("click", { bubbles: true, clientX: 5, clientY: 5 }),
        );
        await tick();
        expect(flashPos).toEqual([{ page: 5, fraction: 0.72 }]);
        expect(s.hasActive()).toBe(true);

        // 仅 PDF 侧 unmountSide 也必须无条件清掉 sa-active
        s.unmountSide("zh");
        expect(s.hasActive()).toBe(false);
        s.destroy();
    });

    it("sentalign.css 具备完整暗纸面覆写（sa-active/sa-flash/sa-wipe/sa-ripple/sa-arc-path）与 reduced-motion，且 flash 不向 transparent 闪白", () => {
        const css = readFileSync(
            resolve(__dirname, "../styles/sentalign.css"),
            "utf8",
        );
        expect(css).toContain('[data-page-theme="dark"] .sa-active');
        expect(css).toContain('[data-page-theme="dark"] .sa-flash');
        expect(css).toContain('[data-page-theme="dark"] .sa-wipe');
        expect(css).toContain('[data-page-theme="dark"] .sa-ripple');
        expect(css).toContain('[data-page-theme="dark"] .sa-arc-path');
        expect(css).toContain("prefers-reduced-motion: reduce");
        const flashBlock =
            /@keyframes sa-flash\s*\{[\s\S]*?\n\}/.exec(css)?.[0] ?? "";
        const flashDarkBlock =
            /@keyframes sa-flash-dark\s*\{[\s\S]*?\n\}/.exec(css)?.[0] ?? "";
        expect(flashBlock).toContain("26%");
        expect(flashBlock).not.toContain("100%");
        expect(flashDarkBlock).toContain("26%");
        expect(flashDarkBlock).not.toContain("100%");
    });
});
