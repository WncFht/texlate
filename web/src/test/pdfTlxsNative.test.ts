// @vitest-environment jsdom

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { createRoot } from "solid-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PdfDocLike } from "../reader/cite/citations";
import {
    createPdfDestIndex,
    isTlxsDest,
    parseTlxsId,
    type PdfDestIndex,
} from "../reader/pdf/pdfDestIndex";
import {
    buildSentMapIndex,
    createPdfSentOverlay,
    type PdfOverlayEventBus,
    type SentMap,
} from "../reader/pdf/pdfSentOverlay";
import { usePdfCards } from "../reader/pdf/pdfCards";
import { createCursorHost } from "../reader/cmd/cursor";
import type { createPdfSession } from "../reader/pdf/pdfSession";
import { createPdfAlignBinding } from "../reader/state/alignController";
import type { PaneHandle } from "../reader/pdf/pdfAnchors";
import type { Pos } from "../reader/logic/alignment";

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
    dispatch(name: string, payload?: Record<string, unknown>): void;
} {
    const map = new Map<string, Set<(evt: Record<string, unknown>) => void>>();
    return {
        on(name, fn) {
            let s = map.get(name);
            if (!s) {
                s = new Set();
                map.set(name, s);
            }
            s.add(fn as (evt: Record<string, unknown>) => void);
        },
        off(name, fn) {
            map.get(name)?.delete(fn as (evt: Record<string, unknown>) => void);
        },
        dispatch(name, payload = {}) {
            for (const fn of [...(map.get(name) ?? [])]) fn(payload);
        },
    };
}

function makePdfFixture(pages: number[]) {
    const container = document.createElement("div");
    container.className = "pdf-container";
    container.getBoundingClientRect = () => rectOf(0, 0, 600, 800);
    const pageMap = new Map<number, HTMLElement>();
    for (const p of pages) {
        const pg = document.createElement("div");
        pg.className = "page";
        pg.setAttribute("data-page-number", String(p));
        pg.getBoundingClientRect = () => rectOf(0, (p - 1) * 800, 600, 800);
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

type FakeAnnot = {
    subtype?: string;
    annotationFlags?: number;
    dest?: string;
    rect?: number[];
};

function makeFakeDoc(opts: {
    pages: Record<number, FakeAnnot[]>;
    dests?: Record<string, unknown[]>;
    width?: number;
    height?: number;
}) {
    const w = opts.width ?? 600;
    const h = opts.height ?? 800;
    const getAnnotations = vi.fn(
        async (pageNum: number, _o?: { intent: string }) =>
            opts.pages[pageNum] ?? [],
    );
    const getTextContent = vi.fn(async () => ({ items: [] }));
    const getDestination = vi.fn(
        async (name: string) => opts.dests?.[name] ?? null,
    );
    const getDestinations = vi.fn(
        async () => new Map(Object.entries(opts.dests ?? {})),
    );
    const doc = {
        getPage: async (n: number) => ({
            view: [0, 0, w, h],
            getViewport: () => ({
                width: w,
                height: h,
                // 标准未旋转 PDF 用户空间（左下原点）→ viewport（左上原点）
                convertToViewportPoint: (
                    x: number,
                    y: number,
                ): [number, number] => [x, h - y],
            }),
            getAnnotations: (o?: { intent: string }) => getAnnotations(n, o),
            getTextContent,
        }),
        getDestination,
        getDestinations,
        getPageIndex: async (ref: { num: number }) => ref.num - 1,
    } as unknown as PdfDocLike;
    return {
        doc,
        getAnnotations,
        getTextContent,
        getDestination,
        getDestinations,
    };
}

function makeFakeHandle(opts: {
    side: "original" | "translated";
    fx: ReturnType<typeof makePdfFixture>;
    destIndex: PdfDestIndex;
    onJump?: (pos: Pos, vf?: number) => void;
    onFlashAtPos?: (pos: Pos) => void;
}): PaneHandle {
    let cur: Pos = { page: 1, fraction: 0 };
    return {
        side: opts.side,
        el: opts.fx.container,
        pages: () =>
            [...opts.fx.pageMap.keys()].map((p) => ({
                page: p,
                top: (p - 1) * 800,
                height: 800,
            })),
        session: null,
        sentOverlay: opts.fx.overlay,
        destIndex: opts.destIndex,
        numPages: () => opts.fx.pageMap.size,
        pageNumber: () => cur.page,
        gotoPage: () => {},
        setScaleValue: () => {},
        setScale: () => {},
        capture: () => ({ ...cur }),
        jump(pos, vf) {
            cur = { page: pos.page, fraction: pos.fraction, x: pos.x };
            opts.fx.container.scrollTop =
                (pos.page - 1) * 800 + pos.fraction * 800;
            opts.onJump?.(pos, vf);
        },
        scrollTopFor: () => 0,
        openFind: () => {},
        posAtPoint: () => ({ page: 1, fraction: 0.42 }),
        flashAtPos: (pos) => {
            opts.onFlashAtPos?.(pos);
            return [];
        },
    };
}

beforeEach(() => {
    document.body.innerHTML = "";
});

afterEach(() => {
    vi.restoreAllMocks();
});

describe("pdfjs.css: 隐藏 tlxs.* Link 注解", () => {
    it('包含 .annotationLayer .linkAnnotation:has(> a[href^="#tlxs."]) { display: none; }', () => {
        const css = readFileSync(
            resolve(__dirname, "../styles/pdfjs.css"),
            "utf8",
        );
        expect(css).toMatch(
            /\.annotationLayer\s+\.linkAnnotation:has\(>\s*a\[href\^="#tlxs\."\]\)\s*\{[^}]*display:\s*none;/,
        );
    });
});

describe("pdfDestIndex: 原生 tlxs.* 懒加载索引与隔离", () => {
    it("isTlxsDest / parseTlxsId 校验精确格式", () => {
        expect(isTlxsDest("tlxs.12003")).toBe(true);
        expect(isTlxsDest("tlxs.0")).toBe(true);
        expect(isTlxsDest("tlxs.-1")).toBe(false);
        expect(isTlxsDest("tlxs.abc")).toBe(false);
        expect(isTlxsDest("cite.foo")).toBe(false);
        expect(parseTlxsId("tlxs.12003")).toBe(12003);
        expect(parseTlxsId("tlxs.12.3")).toBeNull();
    });

    it("使用 intent='any' 提取 Hidden Link tlxs.*、过滤 <2.01pt 退化框、排除 destSites/destNames/destPoint/destPos 并保留 resolveDest", async () => {
        const { doc, getAnnotations, getTextContent } = makeFakeDoc({
            pages: {
                1: [
                    // 正常隐藏 tlxs.12003（PDF 底向上 y ∈ [680, 700] → viewport y ∈ [100, 120]）
                    {
                        subtype: "Link",
                        annotationFlags: 3, // INVISIBLE | HIDDEN (/F 3)
                        dest: "tlxs.12003",
                        rect: [60, 680, 300, 700],
                    },
                    // 退化框（高度 2.00pt < 2.01pt）必须过滤
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.12004",
                        rect: [60, 650, 300, 652],
                    },
                    // 非 Hidden 的 tlxs.*：不入 tlxs 框，也不污染 destNames/destSites
                    {
                        subtype: "Link",
                        annotationFlags: 0,
                        dest: "tlxs.12005",
                        rect: [60, 600, 300, 620],
                    },
                    // 非 tlxs 的 Hidden 注解：不得污染 destNames/destSites
                    {
                        subtype: "Link",
                        annotationFlags: 2,
                        dest: "cite.hidden",
                        rect: [60, 560, 120, 580],
                    },
                    // 普通可见引用注解：照常进入 destNames/destSites
                    {
                        subtype: "Link",
                        annotationFlags: 0,
                        dest: "cite.alpha",
                        rect: [60, 520, 120, 540],
                    },
                    // NoView 非 tlxs 注解：不得污染 destNames/destSites
                    {
                        subtype: "Link",
                        annotationFlags: 32,
                        dest: "cite.noview",
                        rect: [60, 480, 120, 500],
                    },
                ],
                2: [
                    // 同句跨页延续框
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.12003",
                        rect: [60, 720, 240, 740],
                    },
                ],
            },
            dests: {
                "tlxs.12003": [{ num: 1 }, { name: "XYZ" }, 60, 700, null],
                "section.1": [{ num: 1 }, { name: "XYZ" }, 60, 760, null],
            },
        });

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 2,
            currentPage: () => 1,
        });

        await idx.ensureTlxsPage(1);
        expect(getAnnotations).toHaveBeenCalledTimes(1);
        expect(getAnnotations).toHaveBeenCalledWith(1, { intent: "any" });
        expect(getTextContent).not.toHaveBeenCalled();

        // tlxs.* 与 hidden/noview 均不得进入用户可见 destNames/destSites
        expect(idx.destNames.has("cite.alpha")).toBe(true);
        expect(idx.destNames.has("cite.hidden")).toBe(false);
        expect(idx.destNames.has("cite.noview")).toBe(false);
        expect(idx.destNames.has("tlxs.12003")).toBe(false);
        expect(idx.destNames.has("tlxs.12005")).toBe(false);
        expect(idx.destSites.has("tlxs.12003")).toBe(false);
        expect(idx.destSites.has("cite.hidden")).toBe(false);
        expect(idx.destSites.has("cite.noview")).toBe(false);

        // 几何归一化：x=[60,300]/600 → [1000,5000], y=[100,120]/800 → [1250,1500]
        expect(idx.hasTlxsOnPage(1)).toBe(true);
        expect(idx.tlxsRectsOf(12003)).toEqual([[1, 1000, 1250, 5000, 1500]]);
        expect(idx.tlxsRectsOf(12004)).toEqual([]);
        expect(idx.tlxsRectsOf(12005)).toEqual([]);
        expect(idx.hitTlxsAt(1, 2500, 1375)).toEqual({ id: 12003, seq: 12 });
        expect(idx.hitTlxsAt(1, 2500, 2000)).toBeNull();

        // 扫描第 2 页后跨页 rects 自动聚合
        await idx.ensureTlxsPage(2);
        expect(idx.tlxsRectsOf(12003)).toEqual([
            [1, 1000, 1250, 5000, 1500],
            [2, 1000, 750, 4000, 1000],
        ]);
        expect(idx.tlxsIdsOnPage(1)).toEqual([12003]);

        // Tier-2 resolveDest('tlxs.12003') 正常工作但不污染 destPoint/destPos
        const resolved = await idx.resolveDest("tlxs.12003");
        expect(resolved).toEqual({ page: 1, frac: 0.125, fx: 0.1 });
        expect(idx.destPoint.has("tlxs.12003")).toBe(false);
        expect(idx.destPos.get(1) ?? []).toEqual([]);

        // Tier-3b ensureAllDestPoints 跳过 tlxs.*，仅写入普通 dest
        await idx.ensureAllDestPoints();
        expect(idx.destPoint.has("section.1")).toBe(true);
        expect(idx.destPoint.has("tlxs.12003")).toBe(false);
    });

    it("pdfCards: annotationlayerrendered 不将 #tlxs.* 写入 destNames", () => {
        const container = document.createElement("div");
        container.innerHTML =
            '<section class="linkAnnotation"><a href="#tlxs.1001"></a></section>' +
            '<section class="linkAnnotation"><a href="#cite.beta">1</a></section>';
        document.body.appendChild(container);
        const bus = makeBus();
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
                destAtPoint: () => null,
            });
        });

        expect(destNames.has("tlxs.1001")).toBe(false);
        expect(destNames.has("cite.beta")).toBe(true);
        dispose();
    });
});

describe("alignController: 原生 tlxs.<id> 悬停、点击跳转与回退", () => {
    it("原生 tlxs.<id> 悬停联动 hot/peer；点击完成 resolveDest + 跨页预扫 + active/flash + landRects", async () => {
        const enFx = makePdfFixture([1, 2]);
        const zhFx = makePdfFixture([1, 2]);
        const enDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.5001",
                        rect: [60, 600, 300, 620], // y=[180,200]/800=[2250,2500]
                    },
                ],
            },
        });
        const zhDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.5001",
                        rect: [60, 140, 360, 160], // bottom frac=0.80 → 触发下一页预扫
                    },
                ],
                2: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.5001",
                        rect: [60, 720, 240, 740],
                    },
                ],
            },
            dests: {
                "tlxs.5001": [{ num: 1 }, { name: "XYZ" }, 60, 160, null],
            },
        });
        const enIdx = createPdfDestIndex({
            pdfDoc: () => enDoc.doc,
            numPages: () => 2,
            currentPage: () => 1,
        });
        const zhIdx = createPdfDestIndex({
            pdfDoc: () => zhDoc.doc,
            numPages: () => 2,
            currentPage: () => 1,
        });
        await enIdx.ensureTlxsPage(1);

        const jumps: Array<{ pos: Pos; vf?: number }> = [];
        const recordJump = vi.fn();
        const landRects = vi.fn();
        const enHandle = makeFakeHandle({
            side: "original",
            fx: enFx,
            destIndex: enIdx,
        });
        const zhHandle = makeFakeHandle({
            side: "translated",
            fx: zhFx,
            destIndex: zhIdx,
            onJump: (pos, vf) => jumps.push({ pos, vf }),
        });

        const binding = createPdfAlignBinding({
            sentmapIndex: () => null,
            handleOf: (s) => (s === "en" ? enHandle : zhHandle),
            ensureDstVisible: () => undefined,
            onNavBegin: () => {},
            onJumpSettled: () => {},
            recordJump,
            mapPos: (p) => p,
            landRects,
        });
        binding.attachSide("en", enFx.container);

        // 1) 悬停（对侧尚未扫描第 1 页）：源侧高亮 hot，对侧无 peer
        const p1 = enFx.pageMap.get(1)!;
        p1.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 150,
                clientY: 190,
            }),
        );
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="peer"]'),
        ).toHaveLength(0);

        // 2) 点击：源侧立现 active，对侧 resolveDest → jump → 预扫第 1 与第 2 页 → active + flash + landRects
        p1.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 150,
                clientY: 190,
            }),
        );
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);

        await vi.waitFor(() => {
            expect(
                zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
            ).toHaveLength(2);
        });
        expect(zhDoc.getDestination).toHaveBeenCalledWith("tlxs.5001");
        expect(jumps).toHaveLength(1);
        expect(jumps[0]!.pos.page).toBe(1);
        expect(jumps[0]!.pos.fraction).toBeCloseTo(0.8, 3);
        expect(recordJump).toHaveBeenCalledTimes(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="flash"]'),
        ).toHaveLength(2);
        expect(landRects).toHaveBeenCalledTimes(1);
        expect(landRects.mock.calls[0]![1]).toHaveLength(2);

        // 3) 对侧已完成扫描后再悬停：双侧同时高亮 hot + peer
        p1.dispatchEvent(new MouseEvent("pointerleave", { bubbles: true }));
        p1.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 150,
                clientY: 190,
            }),
        );
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="peer"]'),
        ).toHaveLength(2);

        binding.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("先扫 p+1 再扫 p，tlxsRectsOf(id) 仍按 (page, y0, x0) 稳定排序", async () => {
        const { doc } = makeFakeDoc({
            pages: {
                1: [
                    // 同一页两行故意倒序放入：第二行 y=[640,660] 在前，第一行 y=[680,700] 在后
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.7001",
                        rect: [180, 640, 420, 660], // viewport y=[140,160]
                    },
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.7001",
                        rect: [60, 680, 300, 700], // viewport y=[100,120]
                    },
                ],
                2: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.7001",
                        rect: [60, 720, 240, 740], // viewport y=[60,80]
                    },
                ],
            },
        });
        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 2,
            currentPage: () => 2,
        });
        await idx.ensureTlxsPage(2);
        await idx.ensureTlxsPage(1);
        expect(idx.tlxsRectsOf(7001)).toEqual([
            [1, 1000, 1250, 5000, 1500],
            [1, 3000, 1750, 7000, 2000],
            [2, 1000, 750, 4000, 1000],
        ]);
    });

    it("对侧缺失 tlxs.<id> 时优先回退 sentmapIndex 再兜底 mapPos；无原生框页回退 legacy sentmapIndex", async () => {
        const enFx = makePdfFixture([1]);
        const zhFx = makePdfFixture([1]);
        const enDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.9001",
                        rect: [60, 600, 300, 620],
                    },
                ],
            },
        });
        const zhDoc = makeFakeDoc({ pages: { 1: [] }, dests: {} });
        const enIdx = createPdfDestIndex({
            pdfDoc: () => enDoc.doc,
            numPages: () => 1,
            currentPage: () => 1,
        });
        const zhIdx = createPdfDestIndex({
            pdfDoc: () => zhDoc.doc,
            numPages: () => 1,
            currentPage: () => 1,
        });

        const jumps: Pos[] = [];
        const flashes: Pos[] = [];
        const enHandle = makeFakeHandle({
            side: "original",
            fx: enFx,
            destIndex: enIdx,
        });
        const zhHandle = makeFakeHandle({
            side: "translated",
            fx: zhFx,
            destIndex: zhIdx,
            onJump: (pos) => jumps.push(pos),
            onFlashAtPos: (pos) => flashes.push(pos),
        });

        const mapPos = vi.fn((p: Pos) => ({
            page: p.page,
            fraction: p.fraction + 0.1,
        }));
        const legacyMap: SentMap = {
            v: 1,
            beads: [
                {
                    s: 3,
                    e: [[1, 1000, 2000, 5000, 2500]],
                    z: [[1, 1000, 3000, 5000, 3500]],
                },
            ],
        };
        let sentmap = null as ReturnType<typeof buildSentMapIndex> | null;

        const binding = createPdfAlignBinding({
            sentmapIndex: () => sentmap,
            handleOf: (s) => (s === "en" ? enHandle : zhHandle),
            ensureDstVisible: () => undefined,
            onNavBegin: () => {},
            onJumpSettled: () => {},
            recordJump: () => {},
            mapPos,
        });
        binding.attachSide("en", enFx.container);

        // 1) 未预扫页面直接点击 → 自动 ensureTlxsPage → 命中 tlxs.9001 → 对侧缺失且 sentmap=null → 兜底 mapPos
        enFx.pageMap.get(1)!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 150,
                clientY: 190,
            }),
        );
        await vi.waitFor(() => {
            expect(jumps).toHaveLength(1);
        });
        expect(mapPos).toHaveBeenCalledTimes(1);
        expect(flashes).toHaveLength(1);
        expect(jumps[0]!.fraction).toBeCloseTo(0.42 + 0.1, 3);
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);

        // 1b) 对侧缺失 tlxs.9001 但 sentmap 命中时 → 优先走 sentmapIndex 而非粗粒度 mapPos
        sentmap = buildSentMapIndex(legacyMap);
        mapPos.mockClear();
        flashes.length = 0;
        enFx.pageMap.get(1)!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 150,
                clientY: 190, // ny=2375 命中 legacy bead e=[2000,2500] → zh=[3000,3500]
            }),
        );
        await vi.waitFor(() => {
            expect(jumps).toHaveLength(2);
        });
        expect(mapPos).not.toHaveBeenCalled();
        expect(jumps[1]!.fraction).toBeCloseTo(0.3, 3);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="flash"]'),
        ).toHaveLength(1);

        // 原生 tlxs 页悬停空白处（无 tlxs 命中）不回退到 legacy sentmapIndex
        const p1En = enFx.pageMap.get(1)!;
        p1En.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 150,
                clientY: 190,
            }),
        );
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(1);
        vi.useFakeTimers();
        p1En.dispatchEvent(
            new MouseEvent("pointermove", {
                bubbles: true,
                clientX: 150,
                clientY: 170, // ny=2125 落入 legacy bead e=[2000,2500]，但不在 tlxs.9001 [2250,2500] 内
            }),
        );
        vi.advanceTimersByTime(60);
        vi.useRealTimers();
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="hot"]'),
        ).toHaveLength(0);

        // 2) 无原生 tlxs.* 的旧 PDF（zh 侧无 tlxs 框）→ 点击无缝回退 sentmapIndex
        binding.attachSide("zh", zhFx.container);
        zhFx.pageMap.get(1)!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 150,
                clientY: 260, // ny=3250, 命中 legacy bead z=[3000,3500]
            }),
        );
        await vi.waitFor(() => {
            expect(
                enFx.container.querySelectorAll('[data-sa-slot="active"]'),
            ).toHaveLength(1);
            expect(
                zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
            ).toHaveLength(1);
        });
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);

        binding.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("Esc/clearActive 取消在途异步 tlxs 点击，过期 resolve 不再跳转或重绘", async () => {
        const enFx = makePdfFixture([1]);
        const zhFx = makePdfFixture([1]);
        const enDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.8001",
                        rect: [60, 600, 300, 620],
                    },
                ],
            },
        });
        let resolvePeerDest!: (val: unknown[] | null) => void;
        const zhDoc = {
            getPage: async () => ({
                view: [0, 0, 600, 800],
                getViewport: () => ({
                    width: 600,
                    height: 800,
                    convertToViewportPoint: (
                        x: number,
                        y: number,
                    ): [number, number] => [x, 800 - y],
                }),
                getAnnotations: async () => [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.8001",
                        rect: [60, 600, 300, 620],
                    },
                ],
                getTextContent: async () => ({ items: [] }),
            }),
            getDestination: () =>
                new Promise<unknown[] | null>((r) => {
                    resolvePeerDest = r;
                }),
            getPageIndex: async () => 0,
        } as unknown as PdfDocLike;

        const enIdx = createPdfDestIndex({
            pdfDoc: () => enDoc.doc,
            numPages: () => 1,
            currentPage: () => 1,
        });
        const zhIdx = createPdfDestIndex({
            pdfDoc: () => zhDoc,
            numPages: () => 1,
            currentPage: () => 1,
        });
        await enIdx.ensureTlxsPage(1);

        const jumps: Pos[] = [];
        const enHandle = makeFakeHandle({
            side: "original",
            fx: enFx,
            destIndex: enIdx,
        });
        const zhHandle = makeFakeHandle({
            side: "translated",
            fx: zhFx,
            destIndex: zhIdx,
            onJump: (pos) => jumps.push(pos),
        });
        const binding = createPdfAlignBinding({
            sentmapIndex: () => null,
            handleOf: (s) => (s === "en" ? enHandle : zhHandle),
            ensureDstVisible: () => undefined,
            onNavBegin: () => {},
            onJumpSettled: () => {},
            recordJump: () => {},
            mapPos: (p) => p,
        });
        binding.attachSide("en", enFx.container);

        enFx.pageMap.get(1)!.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                clientX: 150,
                clientY: 190,
            }),
        );
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);
        // 模拟在 resolveDest 未完成前按下 Esc
        binding.clearActive();
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(0);

        resolvePeerDest([{ num: 1 }, { name: "XYZ" }, 60, 620, null]);
        await new Promise((r) => setTimeout(r, 0));

        expect(jumps).toHaveLength(0);
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(0);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(0);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="flash"]'),
        ).toHaveLength(0);

        binding.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("sentmapIndex 为 null 时，PDF 键盘句游标回退到当前页原生 tlxs.*（v / j / k / t / Esc）", async () => {
        const enFx = makePdfFixture([1]);
        const zhFx = makePdfFixture([1]);
        const enDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.2001",
                        rect: [60, 500, 300, 520], // viewport y=[280,300]（第二句）
                    },
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.1001",
                        rect: [60, 660, 300, 680], // viewport y=[120,140]（第一句）
                    },
                ],
            },
        });
        const zhDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.1001",
                        rect: [60, 660, 300, 680],
                    },
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.2001",
                        rect: [60, 500, 300, 520],
                    },
                ],
            },
        });
        const enIdx = createPdfDestIndex({
            pdfDoc: () => enDoc.doc,
            numPages: () => 1,
            currentPage: () => 1,
        });
        const zhIdx = createPdfDestIndex({
            pdfDoc: () => zhDoc.doc,
            numPages: () => 1,
            currentPage: () => 1,
        });
        await Promise.all([enIdx.ensureTlxsPage(1), zhIdx.ensureTlxsPage(1)]);

        const host = createCursorHost({
            bodyOf: () => null,
            paneOf: (side) =>
                side === "original" ? enFx.container : zhFx.container,
            pdfOf: (side) =>
                side === "original"
                    ? {
                          pane: enFx.container,
                          overlay: enFx.overlay,
                          destIndex: enIdx,
                          pageOf: () => 1,
                      }
                    : {
                          pane: zhFx.container,
                          overlay: zhFx.overlay,
                          destIndex: zhIdx,
                          pageOf: () => 1,
                      },
            sentmapIndex: () => null,
            dualChunkOf: (seq) => ({
                seq,
                chunk_id: `c${seq}`,
                en: `EN chunk ${seq}`,
                zh: `ZH chunk ${seq}`,
            }),
            liveEl: () => null,
            suppressed: () => false,
        });
        host.wire("original");

        // 按 v 进入原生 tlxs 游标（首句为阅读序最靠上的 tlxs.1001）
        enFx.container.dispatchEvent(
            new KeyboardEvent("keydown", { key: "v", bubbles: true }),
        );
        expect(enFx.container.classList.contains("cursor-on")).toBe(true);
        const box1 = enFx.container.querySelector<HTMLElement>(
            '[data-sa-slot="active"]',
        )!;
        expect(box1.style.top).toBe("15%");

        // 按 j 移到 tlxs.2001
        enFx.container.dispatchEvent(
            new KeyboardEvent("keydown", { key: "j", bubbles: true }),
        );
        const box2 = enFx.container.querySelector<HTMLElement>(
            '[data-sa-slot="active"]',
        )!;
        expect(box2.style.top).toBe("35%");

        // 按 t 点亮对侧 peer 框
        enFx.container.dispatchEvent(
            new KeyboardEvent("keydown", { key: "t", bubbles: true }),
        );
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="peer"]'),
        ).toHaveLength(1);

        // 按 Esc 退出并清理双侧高亮
        enFx.container.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(enFx.container.classList.contains("cursor-on")).toBe(false);
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(0);
        expect(
            zhFx.container.querySelectorAll('[data-sa-slot="peer"]'),
        ).toHaveLength(0);

        host.dispose();
        enFx.overlay.dispose();
        zhFx.overlay.dispose();
    });

    it("按 v 时当前页尚未扫描则先 ensureTlxsPage，扫描完成后自动进入游标", async () => {
        const enFx = makePdfFixture([1]);
        const enDoc = makeFakeDoc({
            pages: {
                1: [
                    {
                        subtype: "Link",
                        annotationFlags: 3,
                        dest: "tlxs.1001",
                        rect: [60, 660, 300, 680],
                    },
                ],
            },
        });
        const enIdx = createPdfDestIndex({
            pdfDoc: () => enDoc.doc,
            numPages: () => 1,
            currentPage: () => 1,
        });
        const host = createCursorHost({
            bodyOf: () => null,
            paneOf: () => enFx.container,
            pdfOf: () => ({
                pane: enFx.container,
                overlay: enFx.overlay,
                destIndex: enIdx,
                pageOf: () => 1,
            }),
            sentmapIndex: () => null,
            liveEl: () => null,
            suppressed: () => false,
        });
        host.wire("original");

        enFx.container.dispatchEvent(
            new KeyboardEvent("keydown", { key: "v", bubbles: true }),
        );
        await vi.waitFor(() => {
            expect(enFx.container.classList.contains("cursor-on")).toBe(true);
        });
        expect(
            enFx.container.querySelectorAll('[data-sa-slot="active"]'),
        ).toHaveLength(1);

        host.dispose();
        enFx.overlay.dispose();
    });
});
