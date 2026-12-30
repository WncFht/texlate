// @vitest-environment jsdom
// PDF 纯几何句级叠加层（SentMapIndex / PdfSentOverlay / createPdfAlignBinding）与暗色 Blender 红字回归测试。

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { createRoot, createSignal } from "solid-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    buildSentMapIndex,
    createPdfSentOverlay,
    type PdfOverlayEventBus,
    type SentMap,
    type SentMapIndex,
} from "../reader/pdf/pdfSentOverlay";
import {
    createAlignController,
    createPdfAlignBinding,
} from "../reader/state/alignController";
import { EscStack } from "../reader/cmd/keymap";
import { Registry } from "../reader/cmd/commands";
import type { ReaderStore } from "../reader/state/readerStore";
import type { NavController } from "../reader/state/navController";
import type { CommandBus } from "../reader/state/commandBus";
import type { PaneHandle } from "../reader/pdf/pdfAnchors";
import type { Pos } from "../reader/logic/alignment";
import { DarkBlender } from "../reader/pdf/blender";

const rectOf = (left: number, top: number, width: number, height: number) =>
    ({
        left,
        top,
        width,
        height,
        right: left + width,
        bottom: top + height,
        x: left,
        y: top,
        toJSON: () => ({}),
    }) as DOMRect;

function makeBus(): PdfOverlayEventBus & {
    dispatch(name: string, payload?: { pageNumber?: number }): void;
    listenerCount(name: string): number;
} {
    const map = new Map<string, Set<(evt: { pageNumber?: number }) => void>>();
    return {
        on(name, fn) {
            let s = map.get(name);
            if (!s) {
                s = new Set();
                map.set(name, s);
            }
            s.add(fn);
        },
        off(name, fn) {
            map.get(name)?.delete(fn);
        },
        dispatch(name, payload = {}) {
            for (const fn of [...(map.get(name) ?? [])]) fn(payload);
        },
        listenerCount(name) {
            return map.get(name)?.size ?? 0;
        },
    };
}

function makePdfFixture(pages: number[]) {
    const container = document.createElement("div");
    container.className = "pdf-container";
    container.getBoundingClientRect = () => rectOf(0, 0, 500, 1000);
    const pageMap = new Map<number, HTMLElement>();
    for (const p of pages) {
        const pg = document.createElement("div");
        pg.className = "page";
        pg.setAttribute("data-page-number", String(p));
        pg.getBoundingClientRect = () => rectOf(0, (p - 1) * 1000, 500, 1000);
        const canvas = document.createElement("canvas");
        const tl = document.createElement("div");
        tl.className = "textLayer";
        const ann = document.createElement("div");
        ann.className = "annotationLayer";
        pg.append(canvas, tl, ann);
        container.appendChild(pg);
        pageMap.set(p, pg);
    }
    document.body.appendChild(container);
    const bus = makeBus();
    const overlay = createPdfSentOverlay({
        eventBus: bus,
        viewer: { container },
        pageDiv: (page) => pageMap.get(page),
    });
    return { container, pageMap, bus, overlay };
}

const SAMPLE_MAP: SentMap = {
    v: 1,
    beads: [
        {
            s: 10,
            e: [
                [1, 1000, 1000, 4500, 1300],
                [1, 1000, 1320, 4500, 1620],
            ],
            z: [[1, 1000, 1100, 4500, 1450]],
        },
        {
            s: 10,
            e: [[1, 1000, 2000, 4500, 2300]],
            z: [[2, 500, 3000, 4800, 3350]],
        },
        {
            // 嵌套小框：Pass 1 必须优先返回面积更小的 beadId=2
            s: 11,
            e: [[1, 1500, 2050, 2500, 2250]],
            z: [[2, 500, 3400, 4800, 3700]],
        },
    ],
};

beforeEach(() => {
    document.body.innerHTML = "";
});

afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
});

// ================================================================ 1. SentMapIndex

describe("SentMapIndex 空间索引", () => {
    it("Pass 1 精确命中（含 ±20 横容差）且面积最小优先；Pass 2 ±25 纵容差命中行间缝", () => {
        const idx = buildSentMapIndex(SAMPLE_MAP);

        // 横容差 ±20：x=985 距 x0=1000 为 15 ≤ 20
        expect(idx.hitAt("en", 1, 985, 1150)).toEqual({ beadId: 0, seq: 10 });
        // 横超容差：x=975 距 x0=1000 为 25 > 20
        expect(idx.hitAt("en", 1, 975, 1150)).toBeNull();

        // 嵌套重叠：点 (2000, 2150) 同时落在 bead 1 与 bead 2 内 → 返回面积更小的 bead 2
        expect(idx.hitAt("en", 1, 2000, 2150)).toEqual({ beadId: 2, seq: 11 });

        // Pass 2 行间缝：y=1310 位于 [1000,1300] 与 [1320,1620] 中间，dy=10 ≤ 25
        expect(idx.hitAt("en", 1, 2000, 1310)).toEqual({ beadId: 0, seq: 10 });
        // y=1640 距 1620 为 20 ≤ 25 → 仍命中
        expect(idx.hitAt("en", 1, 2000, 1640)).toEqual({ beadId: 0, seq: 10 });
        // y=1650 距 1620 为 30 > 25 → 落空
        expect(idx.hitAt("en", 1, 2000, 1650)).toBeNull();

        // 锚点归一化
        expect(idx.anchorPosOf("zh", 1)).toEqual({
            page: 2,
            fraction: 0.3,
            x: 0.05,
        });
        expect(idx.rectsOf("en", 99)).toEqual([]);
        expect(idx.anchorPosOf("en", 99)).toBeNull();
    });

    it("性能预算：100 页 × 2,000 矩形平均 hitAt < 0.05ms", () => {
        const beads = [];
        for (let p = 1; p <= 100; p++) {
            for (let k = 0; k < 20; k++) {
                const y0 = 500 + k * 400;
                beads.push({
                    s: (p - 1) * 20 + k,
                    e: [[p, 800, y0, 4800, y0 + 260] as const],
                    z: [[p, 800, y0, 4800, y0 + 260] as const],
                });
            }
        }
        const idx = buildSentMapIndex({ v: 1, beads });
        const t0 = performance.now();
        const N = 1000;
        let hits = 0;
        for (let i = 0; i < N; i++) {
            const p = (i % 100) + 1;
            const y = 500 + (i % 20) * 400 + 100;
            if (idx.hitAt("en", p, 2000, y)) hits++;
        }
        const avgMs = (performance.now() - t0) / N;
        expect(hits).toBe(N);
        expect(avgMs).toBeLessThan(0.05);
    });
});

// ================================================================ 2. PdfSentOverlay

describe("PdfSentOverlay 四槽叠加层与生命周期", () => {
    it("sentalign.css：.sa-overlay 使用 z-index: 0; pointer-events: none 且无 mix-blend-mode: multiply", () => {
        const css = readFileSync(
            resolve(__dirname, "../styles/sentalign.css"),
            "utf8",
        );
        const block = /\.sa-overlay\s*\{[\s\S]*?\}/.exec(css)?.[0] ?? "";
        expect(block).toContain("z-index: 0");
        expect(block).toContain("pointer-events: none");
        expect(css).not.toContain("mix-blend-mode: multiply");
    });

    it("四槽渲染、位于 .textLayer 之前、百分比定位与 flash 自动回收", () => {
        vi.useFakeTimers();
        const { pageMap, overlay } = makePdfFixture([1, 2]);
        const p1 = pageMap.get(1)!;
        const r = SAMPLE_MAP.beads[0]!.e;

        overlay.setSlot("hot", r);
        overlay.setSlot("peer", [[1, 1000, 2000, 4500, 2300]]);
        overlay.setSlot("active", [[1, 1000, 1000, 4500, 1300]]);
        overlay.setSlot("flash", [[1, 1000, 1000, 4500, 1300]], { ttlMs: 300 });

        const ov = p1.querySelector<HTMLElement>(".sa-overlay")!;
        expect(ov).not.toBeNull();
        expect(ov.getAttribute("aria-hidden")).toBe("true");
        // 必须插在 canvas 之后、.textLayer 之前
        const tl = p1.querySelector(".textLayer")!;
        expect(
            ov.compareDocumentPosition(tl) & Node.DOCUMENT_POSITION_FOLLOWING,
        ).not.toBe(0);

        const hotBoxes = ov.querySelectorAll('[data-sa-slot="hot"]');
        expect(hotBoxes).toHaveLength(2);
        expect((hotBoxes[0] as HTMLElement).style.left).toBe("10%");
        expect((hotBoxes[0] as HTMLElement).style.top).toBe("10%");
        expect((hotBoxes[0] as HTMLElement).style.width).toBe("35%");
        expect((hotBoxes[0] as HTMLElement).style.height).toBe("3%");
        expect(ov.querySelectorAll('[data-sa-slot="peer"]')).toHaveLength(1);
        expect(ov.querySelectorAll('[data-sa-slot="active"]')).toHaveLength(1);
        expect(ov.querySelectorAll('[data-sa-slot="flash"]')).toHaveLength(1);
        expect(overlay.hasActive()).toBe(true);

        // flash TTL 到期自动清空，active 保留
        vi.advanceTimersByTime(310);
        expect(ov.querySelectorAll('[data-sa-slot="flash"]')).toHaveLength(0);
        expect(overlay.hasActive()).toBe(true);

        // clientRectsOf 转换为视口坐标 DOMRect
        const crs = overlay.clientRectsOf([[2, 1000, 2000, 5000, 2500]]);
        expect(crs).toHaveLength(1);
        expect(crs[0]!.left).toBeCloseTo(50, 2);
        expect(crs[0]!.top).toBeCloseTo(1200, 2);
        expect(crs[0]!.width).toBeCloseTo(200, 2);
        expect(crs[0]!.height).toBeCloseTo(50, 2);

        // clearAll 移除空 .sa-overlay
        overlay.clearAll();
        expect(p1.querySelector(".sa-overlay")).toBeNull();
        expect(overlay.hasActive()).toBe(false);
        overlay.dispose();
    });

    it("抵抗 PDFPageView.reset()：pagerender/pagerendered/textlayerrendered/annotationlayerrendered/scalechanging 自动重挂并保持在最前层之前", () => {
        const { pageMap, bus, overlay } = makePdfFixture([1]);
        const p1 = pageMap.get(1)!;
        overlay.setSlot("active", [[1, 1000, 1000, 4500, 1300]]);
        expect(p1.querySelectorAll('[data-sa-slot="active"]')).toHaveLength(1);

        // 模拟 PDFPageView.reset() 清空 page div 子节点
        p1.innerHTML = "";
        expect(p1.querySelector(".sa-overlay")).toBeNull();

        bus.dispatch("pagerender", { pageNumber: 1 });
        expect(p1.querySelectorAll('[data-sa-slot="active"]')).toHaveLength(1);

        // 模拟 textLayer 稍后插入到 .sa-overlay 之前 → textlayerrendered 纠正顺序
        const tl = document.createElement("div");
        tl.className = "textLayer";
        p1.insertBefore(tl, p1.firstChild);
        bus.dispatch("textlayerrendered", { pageNumber: 1 });
        let ov = p1.querySelector(".sa-overlay")!;
        expect(
            ov.compareDocumentPosition(tl) & Node.DOCUMENT_POSITION_FOLLOWING,
        ).not.toBe(0);

        // 模拟无 .textLayer 时仅存在 .annotationLayer 且插在 .sa-overlay 之前 → annotationlayerrendered 纠正顺序
        tl.remove();
        const ann = document.createElement("div");
        ann.className = "annotationLayer";
        p1.insertBefore(ann, p1.firstChild);
        bus.dispatch("annotationlayerrendered", { pageNumber: 1 });
        ov = p1.querySelector(".sa-overlay")!;
        expect(
            ov.compareDocumentPosition(ann) & Node.DOCUMENT_POSITION_FOLLOWING,
        ).not.toBe(0);

        // 模拟 .annotationLayer 排在 .textLayer 之前 → 仍插在两者最前
        const tl2 = document.createElement("div");
        tl2.className = "textLayer";
        p1.appendChild(tl2);
        p1.insertBefore(ann, p1.firstChild);
        bus.dispatch("annotationlayerrendered", { pageNumber: 1 });
        expect(
            ov.compareDocumentPosition(ann) & Node.DOCUMENT_POSITION_FOLLOWING,
        ).not.toBe(0);

        // scalechanging 全量重挂
        p1.querySelector(".sa-overlay")?.remove();
        bus.dispatch("scalechanging", {});
        expect(p1.querySelectorAll('[data-sa-slot="active"]')).toHaveLength(1);

        // dispose 摘除全部监听并清空 DOM
        overlay.dispose();
        expect(p1.querySelector(".sa-overlay")).toBeNull();
        expect(bus.listenerCount("pagerender")).toBe(0);
        expect(bus.listenerCount("pagerendered")).toBe(0);
        expect(bus.listenerCount("textlayerrendered")).toBe(0);
        expect(bus.listenerCount("annotationlayerrendered")).toBe(0);
        expect(bus.listenerCount("scalechanging")).toBe(0);
        expect(bus.listenerCount("pagesdestroy")).toBe(0);
    });

    it("reattachPage：.sa-overlay 仍在 DOM 时不重建 .sa-flash 节点，避免动画重启", () => {
        const { pageMap, bus, overlay } = makePdfFixture([1]);
        const p1 = pageMap.get(1)!;
        overlay.setSlot("active", [[1, 1000, 1000, 4500, 1300]]);
        overlay.setSlot("flash", [[1, 1000, 1000, 4500, 1300]], { ttlMs: 900 });

        const ovBefore = p1.querySelector(".sa-overlay")!;
        const flashBefore = p1.querySelector('[data-sa-slot="flash"]')!;
        expect(flashBefore).not.toBeNull();

        bus.dispatch("pagerender", { pageNumber: 1 });
        bus.dispatch("textlayerrendered", { pageNumber: 1 });
        bus.dispatch("annotationlayerrendered", { pageNumber: 1 });
        bus.dispatch("pagerendered", { pageNumber: 1 });

        expect(p1.querySelector(".sa-overlay")).toBe(ovBefore);
        expect(p1.querySelector('[data-sa-slot="flash"]')).toBe(flashBefore);
        overlay.dispose();
    });
});

// ================================================================ 3. PDF↔PDF 纯几何跨跳接线

describe("createPdfAlignBinding 0ms 同步跨跳 / 自动分栏 / EscStack / 兜底", () => {
    const makeFakeHandle = (
        side: "original" | "translated",
        fx: ReturnType<typeof makePdfFixture>,
        onJump: (pos: Pos, vf?: number) => void,
        onFlashAtPos?: (pos: Pos) => void,
    ): PaneHandle => {
        let cur: Pos = { page: 1, fraction: 0 };
        return {
            kind: "pdf",
            side,
            el: fx.container,
            pages: () =>
                [...fx.pageMap.keys()].map((p) => ({
                    page: p,
                    top: (p - 1) * 1000,
                    height: 1000,
                })),
            session: null,
            sentOverlay: fx.overlay,
            numPages: () => fx.pageMap.size,
            pageNumber: () => cur.page,
            gotoPage: () => {},
            setScaleValue: () => {},
            setScale: () => {},
            capture: () => ({ ...cur }),
            jump(pos, vf) {
                cur = { page: pos.page, fraction: pos.fraction, x: pos.x };
                fx.container.scrollTop =
                    (pos.page - 1) * 1000 + pos.fraction * 1000;
                onJump(pos, vf);
            },
            scrollTopFor: () => 0,
            posAtPoint: () => ({ page: 1, fraction: 0.42 }),
            flashAtPos: (pos) => {
                onFlashAtPos?.(pos);
                return [];
            },
        };
    };

    it("悬停联动 hot/peer；点击 0ms 同步 jump + active + flash + holdAfterJump + recordJump + landRects", () => {
        const enFx = makePdfFixture([1, 2]);
        const zhFx = makePdfFixture([1, 2]);
        const idx = buildSentMapIndex(SAMPLE_MAP);
        const events: string[] = [];
        const landRects = vi.fn();
        const press = vi.fn();
        const recordJump = vi.fn();

        const enHandle = makeFakeHandle("original", enFx, () => {});
        const zhHandle = makeFakeHandle("translated", zhFx, (pos, vf) => {
            events.push(`jump:${pos.page}:${pos.fraction}:${vf?.toFixed(2)}`);
        });

        const binding = createPdfAlignBinding({
            sentmapIndex: () => idx,
            handleOf: (s) => (s === "en" ? enHandle : zhHandle),
            ensureDstVisible: () => undefined,
            onNavBegin: () => events.push("navBegin"),
            onJumpSettled: () => events.push("holdAfterJump"),
            recordJump: (dst, pre, post) => {
                events.push(`record:${dst}:${pre?.page}->${post?.page}`);
                recordJump(dst, pre, post);
            },
            mapPos: (p) => p,
            press,
            landRects: (from, rects) => {
                events.push(`land:${rects.length}`);
                landRects(from, rects);
            },
        });
        binding.attachSide("en", enFx.container);
        binding.attachSide("zh", zhFx.container);

        const p1 = enFx.pageMap.get(1)!;
        // 悬停 bead 1 (x=200px → 4000, y=215px → 2150; 避开嵌套小框 x=[1500,2500])
        p1.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="peer"]'),
        ).toHaveLength(1);

        // 拖拽 >5px 守卫
        p1.dispatchEvent(
            new MouseEvent("pointerdown", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 220,
                clientY: 215,
            }),
        );
        expect(events).toEqual([]);

        // 修饰键守卫
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
                metaKey: true,
            }),
        );
        expect(events).toEqual([]);

        // 正常轻点：同步 0ms 完成（无需 await！）
        p1.dispatchEvent(
            new MouseEvent("pointerdown", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        expect(press).toHaveBeenCalledWith(200, 215);
        expect(events).toEqual([
            "navBegin",
            "jump:2:0.3:0.20",
            "holdAfterJump",
            "record:zh:1->2",
            "land:1",
        ]);
        expect(binding.hasActive()).toBe(true);
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="flash"]'),
        ).toHaveLength(1);
        expect(landRects).toHaveBeenCalledTimes(1);

        // 接入 EscStack：sent 层清空双侧 active
        const esc = new EscStack();
        esc.bind("sent", {
            isOpen: () => binding.hasActive(),
            close: () => binding.clearActive(),
        });
        expect(esc.collapseTop()?.layer).toBe("sent");
        expect(binding.hasActive()).toBe(false);

        // 再次点击后点空白处也能清 active
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        expect(binding.hasActive()).toBe(true);
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 10,
                clientY: 10,
            }),
        );
        expect(binding.hasActive()).toBe(false);

        binding.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("单栏自动分栏（异步 ensureDstVisible）+ 无 sentmap 时极简坐标兜底", async () => {
        const enFx = makePdfFixture([1]);
        const zhFx = makePdfFixture([1]);
        const idx = buildSentMapIndex(SAMPLE_MAP);
        let curIdx: typeof idx | null = idx;
        const jumps: Pos[] = [];
        const flashes: Pos[] = [];
        let resolveSplit!: () => void;

        const enHandle = makeFakeHandle("original", enFx, () => {});
        const zhHandle = makeFakeHandle(
            "translated",
            zhFx,
            (pos) => jumps.push(pos),
            (pos) => flashes.push(pos),
        );

        let splitPending = true;
        const binding = createPdfAlignBinding({
            sentmapIndex: () => curIdx,
            handleOf: (s) => (s === "en" ? enHandle : zhHandle),
            ensureDstVisible: () =>
                splitPending
                    ? new Promise<void>((r) => {
                          resolveSplit = r;
                      })
                    : undefined,
            onNavBegin: () => {},
            onJumpSettled: () => {},
            recordJump: () => {},
            mapPos: (p) => ({ page: 1, fraction: p.fraction + 0.08 }),
        });
        binding.attachSide("en", enFx.container);

        // 1) 单栏模式下点击：等待 split 完成再同步落位
        enFx.pageMap.get(1)!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 115,
            }),
        );
        expect(jumps).toHaveLength(0);
        splitPending = false;
        resolveSplit();
        await Promise.resolve();
        expect(jumps).toHaveLength(1);
        expect(jumps[0]!.fraction).toBeCloseTo(0.11, 2);

        // 2) 无 sentmap 兜底：走 posAtPoint → mapPos → jump → flashAtPos
        curIdx = null;
        binding.clearActive();
        enFx.pageMap.get(1)!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 115,
            }),
        );
        expect(jumps).toHaveLength(2);
        expect(jumps[1]!.fraction).toBeCloseTo(0.5, 2);
        expect(flashes).toHaveLength(1);
        expect(flashes[0]!.fraction).toBeCloseTo(0.5, 2);

        binding.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("跨页句 viewportFrac 取视口内首个可见矩形；.annotationLayer 悬停抑制；异步分栏后重取源侧 sentOverlay", async () => {
        const enFx1 = makePdfFixture([1, 2]);
        const enFx2 = makePdfFixture([1, 2]);
        const zhFx = makePdfFixture([1, 2]);
        // 第 1 页滚出视口上方，第 2 页位于视口 [0, 1000]
        enFx1.pageMap.get(1)!.getBoundingClientRect = () =>
            rectOf(0, -1000, 500, 1000);
        enFx1.pageMap.get(2)!.getBoundingClientRect = () =>
            rectOf(0, 0, 500, 1000);
        enFx2.pageMap.get(1)!.getBoundingClientRect = () =>
            rectOf(0, -1000, 500, 1000);
        enFx2.pageMap.get(2)!.getBoundingClientRect = () =>
            rectOf(0, 0, 500, 1000);

        const multiMap: SentMap = {
            v: 1,
            beads: [
                {
                    s: 1,
                    e: [
                        [1, 1000, 8000, 4500, 8500],
                        [2, 1000, 4000, 4500, 4500],
                    ],
                    z: [[2, 1000, 4000, 4500, 4500]],
                },
            ],
        };
        const idx = buildSentMapIndex(multiMap);
        let curEnHandle = makeFakeHandle("original", enFx1, () => {});
        const nextEnHandle = makeFakeHandle("original", enFx2, () => {});
        let capturedVf = -1;
        const zhHandle = makeFakeHandle("translated", zhFx, (_p, vf) => {
            capturedVf = vf ?? -1;
        });

        let resolveSplit!: () => void;
        const binding = createPdfAlignBinding({
            sentmapIndex: () => idx,
            handleOf: (s) => (s === "en" ? curEnHandle : zhHandle),
            ensureDstVisible: () =>
                new Promise<void>((r) => {
                    resolveSplit = r;
                }),
            onNavBegin: () => {},
            onJumpSettled: () => {},
            recordJump: () => {},
            mapPos: (p) => p,
        });
        binding.attachSide("en", enFx1.container);

        // 1) 在第 2 页矩形内悬停，再悬停 .annotationLayer 链接 → 必须清空 hot/peer
        vi.useFakeTimers();
        const p2 = enFx1.pageMap.get(2)!;
        p2.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 200,
                clientY: 420,
            }),
        );
        expect(
            enFx1.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(2);
        const ann = p2.querySelector(".annotationLayer")!;
        const link = document.createElement("a");
        ann.appendChild(link);
        link.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 200,
                clientY: 420,
            }),
        );
        vi.advanceTimersByTime(60);
        vi.useRealTimers();
        expect(
            enFx1.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(0);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="peer"]'),
        ).toHaveLength(0);

        // 2) 点击跨页句，同时在异步分栏期间重挂源侧 paneHandle
        p2.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 420,
            }),
        );
        curEnHandle = nextEnHandle;
        resolveSplit();
        await Promise.resolve();

        // 第 2 页可见矩形 top=400 / 1000 = 0.40（而非已滚出上沿的第 1 页矩形）
        expect(capturedVf).toBeCloseTo(0.4, 2);
        // active 必须落在重挂后的 enFx2 上，而不是旧的 enFx1
        expect(
            enFx1.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(0);
        expect(
            enFx2.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(2);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);

        binding.dispose();
        enFx1.overlay.dispose();
        enFx2.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("近距离句跳使用平滑滚动并按目标 scrollTop 预测 shiftY 与 post，远距离与 reduced-motion 保持瞬时", () => {
        const enFx = makePdfFixture([1, 2]);
        const zhFx = makePdfFixture([1, 2]);
        const idx = buildSentMapIndex(SAMPLE_MAP);
        const scrollTo = vi.fn();
        Object.defineProperty(zhFx.container, "clientHeight", {
            value: 1000,
            configurable: true,
        });
        Object.defineProperty(zhFx.container, "scrollHeight", {
            value: 3000,
            configurable: true,
        });
        zhFx.container.scrollTo = scrollTo;

        const jumpCalls: Pos[] = [];
        const recordJump = vi.fn();
        const landRects = vi.fn();
        const enHandle = makeFakeHandle("original", enFx, () => {});
        const zhHandle = makeFakeHandle("translated", zhFx, (pos) =>
            jumpCalls.push(pos),
        );

        const binding = createPdfAlignBinding({
            sentmapIndex: () => idx,
            handleOf: (s) => (s === "en" ? enHandle : zhHandle),
            ensureDstVisible: () => undefined,
            onNavBegin: () => {},
            onJumpSettled: () => {},
            recordJump,
            mapPos: (p) => p,
            landRects,
        });
        binding.attachSide("en", enFx.container);

        // 目标位于 page 2, fraction 0.3, viewport 0.2 → wanted = 1100
        // 1) 当前 scrollTop=500 → delta=600 ≤ 1500 → 平滑滚动，shiftY = 500 - 1100 = -600
        zhFx.container.scrollTop = 500;
        const p1 = enFx.pageMap.get(1)!;
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        expect(scrollTo).toHaveBeenCalledWith({
            top: 1100,
            behavior: "smooth",
        });
        expect(jumpCalls).toHaveLength(0);
        expect(landRects.mock.calls[0]![2]).toMatchObject({
            scrollEl: zhFx.container,
            smooth: true,
            shiftY: -600,
        });
        // post 预测落点为 scrollTop=1100 → focus=1300 → page 2, fraction 0.3
        expect(recordJump.mock.calls[0]![2]).toMatchObject({
            page: 2,
            fraction: 0.3,
        });

        // 2) reduced-motion 开启时退回瞬时 jump
        vi.stubGlobal("matchMedia", () => ({ matches: true }));
        scrollTo.mockClear();
        zhFx.container.scrollTop = 500;
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        expect(scrollTo).not.toHaveBeenCalled();
        expect(jumpCalls).toHaveLength(1);
        vi.unstubAllGlobals();

        // 3) 远距离（scrollTop=0 → delta=1100? 设 clientHeight=600 → 1.5*600=900, wanted=1180 > 900）瞬时 jump
        Object.defineProperty(zhFx.container, "clientHeight", {
            value: 600,
            configurable: true,
        });
        zhFx.container.scrollTop = 0;
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 200,
                clientY: 215,
            }),
        );
        expect(scrollTo).not.toHaveBeenCalled();
        expect(jumpCalls).toHaveLength(2);
        expect(landRects.mock.calls[2]![2]).toMatchObject({
            scrollEl: zhFx.container,
            smooth: false,
            shiftY: 0,
        });

        binding.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("createAlignController：sentmapIndex 变化时清空双侧陈旧叠加框与悬停状态", () => {
        const enFx = makePdfFixture([1, 2]);
        const zhFx = makePdfFixture([1, 2]);
        const idx1 = buildSentMapIndex(SAMPLE_MAP);
        const idx2 = buildSentMapIndex({
            v: 1,
            beads: [
                {
                    s: 20,
                    e: [[1, 1000, 1000, 4500, 1300]],
                    z: [[1, 1000, 1000, 4500, 1300]],
                },
            ],
        });
        const enHandle = makeFakeHandle("original", enFx, () => {});
        const zhHandle = makeFakeHandle("translated", zhFx, () => {});

        const [sentmapIndex, setSentmapIndex] =
            createSignal<SentMapIndex | null>(idx1);
        const [handles] = createSignal({
            original: enHandle,
            translated: zhHandle,
        });
        const reg = new Registry();
        const escStack = new EscStack();
        const store = {
            handles,
            paneVisible: () => true,
            sentmapIndex,
            mapper: () => (p: Pos) => p,
            view: () => "pdf",
        } as unknown as ReaderStore;
        const nav = {
            planModeChange: () => {},
            samePos: () => false,
            recordJump: () => {},
            onNavBegin: () => {},
            holdAfterJump: () => {},
        } as unknown as NavController;
        const overlay = {
            escStack,
        } as unknown as import("../reader/state/overlayHost").OverlayHost;
        let dispose!: () => void;
        createRoot((d) => {
            dispose = d;
            createAlignController(store, nav, overlay);
        });

        enFx.overlay.setSlot("hot", SAMPLE_MAP.beads[0]!.e);
        enFx.overlay.setSlot("active", SAMPLE_MAP.beads[0]!.e);
        zhFx.overlay.setSlot("peer", SAMPLE_MAP.beads[0]!.z);
        zhFx.overlay.setSlot("active", SAMPLE_MAP.beads[0]!.z);
        zhFx.overlay.setSlot("flash", SAMPLE_MAP.beads[0]!.z);
        expect(
            enFx.container.querySelectorAll(".sa-box").length,
        ).toBeGreaterThan(0);
        expect(
            zhFx.container.querySelectorAll(".sa-box").length,
        ).toBeGreaterThan(0);

        // 模拟 preserveReading 重载带来新 SentMapIndex 实例
        setSentmapIndex(idx2);
        expect(enFx.container.querySelectorAll(".sa-box")).toHaveLength(0);
        expect(zhFx.container.querySelectorAll(".sa-box")).toHaveLength(0);
        expect(enFx.overlay.hasActive()).toBe(false);
        expect(zhFx.overlay.hasActive()).toBe(false);

        dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });
});

// ================================================================ 4. Blender 暗主题红字修复

describe("Blender 暗主题彩色文字亮度修复", () => {
    const relLum = (hex: string): number => {
        const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(hex);
        if (!m) throw new Error(`unexpected color: ${hex}`);
        const [r, g, b] = [m[1]!, m[2]!, m[3]!].map((s) => parseInt(s, 16));
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };

    it("深色纸面（#1e1e1e）上的暗红文字（#8b0000）经 Blender 转换后显著提亮而非压暗", () => {
        let appliedFill = "#000000";
        const ctx = {
            canvas: { width: 800, height: 1000 },
            globalAlpha: 1,
            get fillStyle() {
                return appliedFill;
            },
            set fillStyle(v: string) {
                appliedFill = v;
            },
            get strokeStyle() {
                return appliedFill;
            },
            set strokeStyle(_v: string) {},
            save() {},
            restore() {},
            beginPath() {},
            moveTo() {},
            lineTo() {},
            bezierCurveTo() {},
            quadraticCurveTo() {},
            arc() {},
            closePath() {},
            rect() {},
            fillRect() {},
            strokeRect() {},
            fill() {},
            stroke() {},
            fillText() {},
            strokeText() {},
            drawImage() {},
            getImageData: (_x: number, _y: number, w: number, h: number) => ({
                data: new Uint8ClampedArray(w * h * 4),
                width: w,
                height: h,
            }),
            putImageData() {},
            getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }),
        } as unknown as CanvasRenderingContext2D;

        const b = new DarkBlender(ctx, {
            background: "#1e1e1e",
            foreground: "#d4d4d4",
        });
        b.pageWidth = 800;
        b.pageHeight = 1000;

        ctx.fillStyle = "#8b0000";
        ctx.fillText("Red label", 100, 100);
        const origLum = relLum("#8b0000");
        const outLum = relLum(appliedFill);
        // 修复前 adjustColorForVisibility 参数传反，暗红会被压暗；修复后必须显著提亮以保证深色纸面可读
        expect(outLum).toBeGreaterThan(origLum + 40);
        expect(outLum).toBeGreaterThan(80);
        b.detach();
    });
});
