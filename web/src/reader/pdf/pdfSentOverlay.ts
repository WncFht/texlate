/**
 * PDF 纯几何句级叠加层：提供 SentMapIndex 空间索引与每页百分比 .sa-overlay 四槽渲染器。
 * 位于 <canvas> 之上、.textLayer 之下（pointer-events: none; z-index: 0），订阅 PDF.js 事件以抵抗 reset / 缩放 / 虚拟化。
 */

import type { Pos } from "../logic/alignment";
import { clamp01 } from "../logic/paneUtils";

/** 归一化矩形：[1-based 页码, x0, y0, x1, y1]，坐标 ∈ [0, 10000]（左上原点）。 */
export type SentRect = readonly [
    page: number,
    x0: number,
    y0: number,
    x1: number,
    y1: number,
];

export interface SentBead {
    s: number;
    e: readonly SentRect[];
    z: readonly SentRect[];
    eo?: readonly [number, number];
    zo?: readonly [number, number];
}

export interface GeomapSent extends SentBead {
    id?: number;
}

export interface GeomapMath {
    id: number;
    s: number;
    tok: string;
    /** 1 = display math，0 = inline math。 */
    d: number;
    /** 编译期预展开的完整 LaTeX 源码；极旧未重编产物缺失时回退 chunk.ph[tok]。 */
    readonly t?: string;
    e: readonly SentRect[];
    z: readonly SentRect[];
}

export interface SentMapV1 {
    v: 1;
    beads: readonly SentBead[];
}

export interface SentMapV2 {
    v: 2;
    pdf_sha?: Readonly<Record<string, string>>;
    dual_sha?: string;
    sents: readonly GeomapSent[];
    maths: readonly GeomapMath[];
}

export interface SentMap {
    v: number;
    /** 归一化句表：v: 1 直读 beads；v: 2 由 sents 映射，保持既有消费者兼容。 */
    beads: readonly SentBead[];
    pdf_sha?: Readonly<Record<string, string>>;
    dual_sha?: string;
    sents?: readonly GeomapSent[];
    maths?: readonly GeomapMath[];
}

export type RawSentMap = SentMap | SentMapV1 | SentMapV2;

/** 解析并归一化 sentmap.json（兼容 v: 1 beads 与 v: 2 sents + maths）。 */
export function parseSentMap(raw: unknown): SentMap | null {
    if (!raw || typeof raw !== "object") return null;
    const obj = raw as Record<string, unknown>;
    if (obj.v === 2 && Array.isArray(obj.sents)) {
        const sents = obj.sents as readonly GeomapSent[];
        const maths = Array.isArray(obj.maths)
            ? (obj.maths as readonly GeomapMath[])
            : [];
        return {
            v: 2,
            beads: sents,
            sents,
            maths,
            pdf_sha:
                obj.pdf_sha && typeof obj.pdf_sha === "object"
                    ? (obj.pdf_sha as Readonly<Record<string, string>>)
                    : undefined,
            dual_sha:
                typeof obj.dual_sha === "string" ? obj.dual_sha : undefined,
        };
    }
    if (Array.isArray(obj.beads)) {
        const beads = obj.beads as readonly SentBead[];
        return {
            v: typeof obj.v === "number" ? obj.v : 1,
            beads,
            ...(Array.isArray(obj.sents)
                ? { sents: obj.sents as readonly GeomapSent[] }
                : {}),
            ...(Array.isArray(obj.maths)
                ? { maths: obj.maths as readonly GeomapMath[] }
                : {}),
            ...(obj.pdf_sha && typeof obj.pdf_sha === "object"
                ? { pdf_sha: obj.pdf_sha as Readonly<Record<string, string>> }
                : {}),
            ...(typeof obj.dual_sha === "string"
                ? { dual_sha: obj.dual_sha }
                : {}),
        };
    }
    return null;
}

export type OverlaySide = "en" | "zh";
export type OverlaySlot = "hot" | "peer" | "active" | "flash" | "math";

export interface HitBox {
    id: number;
    seq: number;
    x0: number;
    y0: number;
    x1: number;
    y1: number;
    area: number;
    rect?: SentRect;
}

export interface HitResult {
    id: number;
    seq: number;
    rect?: SentRect;
}

export interface MathHit {
    readonly math: GeomapMath;
    readonly rect: SentRect;
}

export interface PagePoint {
    page: number;
    nx: number;
    ny: number;
}

export interface SentHit {
    beadId: number;
    seq: number;
}

export interface SentMapIndex {
    readonly map: SentMap;
    hitAt(
        side: OverlaySide,
        page: number,
        nx: number,
        ny: number,
    ): SentHit | null;
    hitSentAt(
        side: OverlaySide,
        page: number,
        nx: number,
        ny: number,
    ): GeomapSent | null;
    hitMathAt(
        side: OverlaySide,
        page: number,
        nx: number,
        ny: number,
        opts?: { displayOnly?: boolean },
    ): MathHit | null;
    rectsOf(side: OverlaySide, beadId: number): readonly SentRect[];
    anchorPosOf(side: OverlaySide, beadId: number): Pos | null;
}

const HIT_X_PAD = 20;
const HIT_Y_GAP = 25;
const MATH_HIT_X_PAD = 12;
const DEFAULT_FLASH_MS = 900;
const ALL_SLOTS: readonly OverlaySlot[] = [
    "active",
    "peer",
    "hot",
    "flash",
    "math",
];
const SLOT_CLS: Record<OverlaySlot, string> = {
    hot: "sa-hot",
    peer: "sa-peer",
    active: "sa-active",
    flash: "sa-flash",
    math: "sa-math",
};

/** 统一二维矩形命中：Pass 1 精确最小面积优先，Pass 2 可配垂直容差（yGap <= 0 跳过）。 */
export function hitBoxesAt(
    boxes: readonly HitBox[],
    nx: number,
    ny: number,
    opts?: { xPad?: number; yGap?: number },
): HitResult | null {
    if (!boxes.length) return null;
    const xPad = opts?.xPad ?? HIT_X_PAD;
    const yGap = opts?.yGap ?? HIT_Y_GAP;

    let bestExact: HitBox | null = null;
    for (const b of boxes) {
        if (
            nx >= b.x0 - xPad &&
            nx <= b.x1 + xPad &&
            ny >= b.y0 &&
            ny <= b.y1
        ) {
            if (
                !bestExact ||
                b.area < bestExact.area ||
                (b.area === bestExact.area && b.id < bestExact.id)
            ) {
                bestExact = b;
            }
        }
    }
    if (bestExact) {
        return {
            id: bestExact.id,
            seq: bestExact.seq,
            ...(bestExact.rect ? { rect: bestExact.rect } : {}),
        };
    }
    if (yGap <= 0) return null;

    let bestGap: HitBox | null = null;
    let bestDy = Infinity;
    for (const b of boxes) {
        if (
            nx >= b.x0 - xPad &&
            nx <= b.x1 + xPad &&
            ny >= b.y0 - yGap &&
            ny <= b.y1 + yGap
        ) {
            const dy = ny < b.y0 ? b.y0 - ny : ny > b.y1 ? ny - b.y1 : 0;
            if (
                !bestGap ||
                dy < bestDy ||
                (dy === bestDy &&
                    (b.area < bestGap.area ||
                        (b.area === bestGap.area && b.id < bestGap.id)))
            ) {
                bestGap = b;
                bestDy = dy;
            }
        }
    }
    return bestGap
        ? {
              id: bestGap.id,
              seq: bestGap.seq,
              ...(bestGap.rect ? { rect: bestGap.rect } : {}),
          }
        : null;
}

/** 构建纯内存空间索引（无 DOM 依赖）：兼容 v: 1 beads 与 v: 2 sents + maths，hit* 复用 hitBoxesAt。 */
export function buildSentMapIndex(rawMap: RawSentMap): SentMapIndex {
    const map: SentMap = parseSentMap(rawMap) ?? { v: 1, beads: [] };
    const enPages = new Map<number, HitBox[]>();
    const zhPages = new Map<number, HitBox[]>();
    const enMathPages = new Map<number, HitBox[]>();
    const zhMathPages = new Map<number, HitBox[]>();
    const enDisplayMathPages = new Map<number, HitBox[]>();
    const zhDisplayMathPages = new Map<number, HitBox[]>();

    const pushBox = (
        buckets: Map<number, HitBox[]>,
        id: number,
        seq: number,
        rect: SentRect,
        keepRect = false,
    ) => {
        const [page, x0, y0, x1, y1] = rect;
        let list = buckets.get(page);
        if (!list) {
            list = [];
            buckets.set(page, list);
        }
        const area = Math.max(0, x1 - x0) * Math.max(0, y1 - y0);
        list.push(
            keepRect
                ? { id, seq, x0, y0, x1, y1, area, rect }
                : { id, seq, x0, y0, x1, y1, area },
        );
    };

    const beads = map.beads;
    for (let beadId = 0; beadId < beads.length; beadId++) {
        const bead = beads[beadId]!;
        for (const r of bead.e) pushBox(enPages, beadId, bead.s, r);
        for (const r of bead.z) pushBox(zhPages, beadId, bead.s, r);
    }

    const maths = map.maths ?? [];
    for (let mathIdx = 0; mathIdx < maths.length; mathIdx++) {
        const m = maths[mathIdx]!;
        for (const r of m.e) {
            pushBox(enMathPages, mathIdx, m.s, r, true);
            if (m.d === 1) pushBox(enDisplayMathPages, mathIdx, m.s, r, true);
        }
        for (const r of m.z) {
            pushBox(zhMathPages, mathIdx, m.s, r, true);
            if (m.d === 1) pushBox(zhDisplayMathPages, mathIdx, m.s, r, true);
        }
    }

    const rectsOf = (
        side: OverlaySide,
        beadId: number,
    ): readonly SentRect[] => {
        const bead = beads[beadId];
        if (!bead) return [];
        return side === "en" ? bead.e : bead.z;
    };

    const hitAt = (
        side: OverlaySide,
        page: number,
        nx: number,
        ny: number,
    ): SentHit | null => {
        const boxes = (side === "en" ? enPages : zhPages).get(page);
        if (!boxes) return null;
        const hit = hitBoxesAt(boxes, nx, ny);
        return hit ? { beadId: hit.id, seq: hit.seq } : null;
    };

    const hitSentAt = (
        side: OverlaySide,
        page: number,
        nx: number,
        ny: number,
    ): GeomapSent | null => {
        const hit = hitAt(side, page, nx, ny);
        if (!hit) return null;
        const row = (map.sents ?? beads)[hit.beadId];
        if (!row) return null;
        const explicitId = (row as GeomapSent).id;
        return explicitId !== undefined ? row : { ...row, id: hit.beadId };
    };

    const hitMathAt = (
        side: OverlaySide,
        page: number,
        nx: number,
        ny: number,
        opts?: { displayOnly?: boolean },
    ): MathHit | null => {
        const table = opts?.displayOnly
            ? side === "en"
                ? enDisplayMathPages
                : zhDisplayMathPages
            : side === "en"
              ? enMathPages
              : zhMathPages;
        const boxes = table.get(page);
        if (!boxes) return null;
        const hit = hitBoxesAt(boxes, nx, ny, {
            xPad: MATH_HIT_X_PAD,
            yGap: 0,
        });
        if (!hit || !hit.rect) return null;
        const math = maths[hit.id];
        return math ? { math, rect: hit.rect } : null;
    };

    const anchorPosOf = (side: OverlaySide, beadId: number): Pos | null => {
        const first = rectsOf(side, beadId)[0];
        if (!first) return null;
        return {
            page: first[0],
            fraction: clamp01(first[2] / 10000),
            x: clamp01(first[1] / 10000),
        };
    };

    return { map, hitAt, hitSentAt, hitMathAt, rectsOf, anchorPosOf };
}

export interface PdfOverlayEventBus {
    on(
        eventName: string,
        listener: (evt: { pageNumber?: number }) => void,
    ): void;
    off(
        eventName: string,
        listener: (evt: { pageNumber?: number }) => void,
    ): void;
}

export interface PdfOverlayHost {
    readonly eventBus: PdfOverlayEventBus;
    readonly viewer?: { container?: HTMLElement | null };
    pageDiv(page: number): HTMLElement | undefined;
}

export interface PdfSentOverlay {
    setSlot(
        slot: OverlaySlot,
        rects: readonly SentRect[],
        opts?: { ttlMs?: number },
    ): void;
    clearSlot(slot: OverlaySlot): void;
    clearHover(): void;
    clearActive(): void;
    clearAll(): void;
    hasActive(): boolean;
    clientRectsOf(rects: readonly SentRect[]): DOMRect[];
    pointFromClient(
        clientX: number,
        clientY: number,
        target?: EventTarget | null,
        timeStamp?: number,
    ): PagePoint | null;
    hitFromPoint(
        index: SentMapIndex,
        side: OverlaySide,
        clientX: number,
        clientY: number,
        target?: EventTarget | null,
    ): SentHit | null;
    dispose(): void;
}

const groupByPage = (rects: readonly SentRect[]): Map<number, SentRect[]> => {
    const out = new Map<number, SentRect[]>();
    for (const r of rects) {
        let list = out.get(r[0]);
        if (!list) {
            list = [];
            out.set(r[0], list);
        }
        list.push(r);
    }
    return out;
};

export function createPdfSentOverlay(host: PdfOverlayHost): PdfSentOverlay {
    const slotRects: Record<OverlaySlot, Map<number, SentRect[]>> = {
        hot: new Map(),
        peer: new Map(),
        active: new Map(),
        flash: new Map(),
        math: new Map(),
    };
    const overlays = new Map<number, HTMLDivElement>();
    let flashTimer = 0;
    let disposed = false;

    const placeBeforeTextLayer = (pageDiv: HTMLElement, ov: HTMLElement) => {
        // 确保 .sa-overlay 始终排在 .textLayer / .annotationLayer 之前（之上是选区与链接，之下是 canvas）
        const anchor = pageDiv.querySelector(
            ":scope > .textLayer, :scope > .annotationLayer",
        );
        if (!anchor) {
            if (ov.parentElement !== pageDiv) pageDiv.appendChild(ov);
            return;
        }
        if (
            ov.parentElement !== pageDiv ||
            (ov.compareDocumentPosition(anchor) &
                Node.DOCUMENT_POSITION_PRECEDING) !==
                0
        ) {
            pageDiv.insertBefore(ov, anchor);
        }
    };

    const mountOverlay = (
        page: number,
    ): { ov: HTMLDivElement; created: boolean } | null => {
        if (disposed) return null;
        const pageDiv = host.pageDiv(page);
        if (!pageDiv) return null;
        let ov = overlays.get(page);
        let created = false;
        if (!ov || !ov.isConnected || ov.parentElement !== pageDiv) {
            ov = pageDiv.ownerDocument.createElement("div");
            ov.className = "sa-overlay";
            ov.setAttribute("aria-hidden", "true");
            overlays.set(page, ov);
            created = true;
        }
        placeBeforeTextLayer(pageDiv, ov);
        return { ov, created };
    };

    const pageHasAnyRect = (page: number): boolean => {
        for (const s of ALL_SLOTS) {
            if (slotRects[s].get(page)?.length) return true;
        }
        return false;
    };

    const cleanupEmptyOverlay = (page: number) => {
        if (pageHasAnyRect(page)) return;
        const ov = overlays.get(page);
        if (ov) {
            ov.remove();
            overlays.delete(page);
        }
    };

    const renderPageSlot = (page: number, slot: OverlaySlot) => {
        const rects = slotRects[slot].get(page);
        if (!rects?.length) {
            const ov = overlays.get(page);
            if (ov) {
                for (const el of ov.querySelectorAll(
                    `[data-sa-slot="${slot}"]`,
                )) {
                    el.remove();
                }
            }
            cleanupEmptyOverlay(page);
            return;
        }
        const mounted = mountOverlay(page);
        if (!mounted) return;
        const { ov } = mounted;
        for (const el of ov.querySelectorAll(`[data-sa-slot="${slot}"]`)) {
            el.remove();
        }
        const doc = ov.ownerDocument;
        const cls = `sa-box ${SLOT_CLS[slot]}`;
        for (const [, x0, y0, x1, y1] of rects) {
            const box = doc.createElement("div");
            box.className = cls;
            box.setAttribute("data-sa-slot", slot);
            box.style.left = `${x0 / 100}%`;
            box.style.top = `${y0 / 100}%`;
            box.style.width = `${Math.max(0, x1 - x0) / 100}%`;
            box.style.height = `${Math.max(0, y1 - y0) / 100}%`;
            ov.appendChild(box);
        }
    };

    const reattachPage = (page: number) => {
        if (disposed || !pageHasAnyRect(page)) return;
        const mounted = mountOverlay(page);
        // 仅当叠加层被 PDFPageView.reset() 等移除重建时重绘槽位，避免无谓打断 .sa-flash 动画
        if (!mounted?.created) return;
        for (const slot of ALL_SLOTS) {
            if (slotRects[slot].has(page)) renderPageSlot(page, slot);
        }
    };

    const reattachAll = () => {
        if (disposed) return;
        const pages = new Set<number>();
        for (const slot of ALL_SLOTS) {
            for (const p of slotRects[slot].keys()) pages.add(p);
        }
        for (const p of pages) reattachPage(p);
    };

    const clearFlashTimer = () => {
        if (flashTimer) {
            window.clearTimeout(flashTimer);
            flashTimer = 0;
        }
    };

    const setSlot = (
        slot: OverlaySlot,
        rects: readonly SentRect[],
        opts?: { ttlMs?: number },
    ) => {
        if (disposed) return;
        const prev = slotRects[slot];
        const next = rects.length
            ? groupByPage(rects)
            : new Map<number, SentRect[]>();
        const affected = new Set<number>([...prev.keys(), ...next.keys()]);
        slotRects[slot] = next;

        if (slot === "flash") {
            clearFlashTimer();
            if (next.size > 0) {
                flashTimer = window.setTimeout(() => {
                    flashTimer = 0;
                    setSlot("flash", []);
                }, opts?.ttlMs ?? DEFAULT_FLASH_MS);
            }
        }
        for (const page of affected) renderPageSlot(page, slot);
    };

    const clearSlot = (slot: OverlaySlot) => setSlot(slot, []);
    const clearHover = () => {
        clearSlot("hot");
        clearSlot("peer");
    };
    const clearActive = () => clearSlot("active");
    const clearAll = () => {
        clearFlashTimer();
        for (const slot of ALL_SLOTS) clearSlot(slot);
    };
    const hasActive = () => slotRects.active.size > 0;

    // 坐标换算均假设页面未旋转（与后端 PyMuPDF page.rect 坐标系一致）
    const clientRectsOf = (rects: readonly SentRect[]): DOMRect[] => {
        const out: DOMRect[] = [];
        for (const [page, x0, y0, x1, y1] of rects) {
            const div = host.pageDiv(page);
            if (!div) continue;
            const pr = div.getBoundingClientRect();
            if (pr.width <= 0 || pr.height <= 0) continue;
            out.push(
                new DOMRect(
                    pr.left + (x0 / 10000) * pr.width,
                    pr.top + (y0 / 10000) * pr.height,
                    (Math.max(0, x1 - x0) / 10000) * pr.width,
                    (Math.max(0, y1 - y0) / 10000) * pr.height,
                ),
            );
        }
        return out;
    };

    // 单事件微任务作用域指针命中缓存：同一原生事件分发周期内 alignController 与 copyLatexHost
    // 同步查询 O(1) 复用，事件派发完毕即自动清空（零失鲜风险、零分离 DOM 滞留、无需手动监听 resize/scroll）。
    let ptCache: {
        x: number;
        y: number;
        target: EventTarget | null | undefined;
        pt: PagePoint | null;
    } | null = null;
    const clearPtCache = () => {
        ptCache = null;
    };

    // 坐标换算与命中测试均假设页面未旋转（与后端 PyMuPDF page.rect 坐标系一致）
    const pointFromClient = (
        clientX: number,
        clientY: number,
        target?: EventTarget | null,
        _timeStamp?: number,
    ): PagePoint | null => {
        if (
            ptCache &&
            ptCache.x === clientX &&
            ptCache.y === clientY &&
            ptCache.target === target
        ) {
            return ptCache.pt;
        }
        const container = host.viewer?.container ?? null;
        let pg: HTMLElement | null =
            target instanceof Element
                ? target.closest<HTMLElement>(".page[data-page-number]")
                : null;
        if (pg && container && !container.contains(pg)) pg = null;
        if (!pg && container) {
            const el = container.ownerDocument.elementFromPoint(
                clientX,
                clientY,
            );
            pg = el?.closest<HTMLElement>(".page[data-page-number]") ?? null;
            if (pg && !container.contains(pg)) pg = null;
        }
        let pt: PagePoint | null = null;
        if (pg) {
            const page = Number(pg.getAttribute("data-page-number"));
            if (Number.isFinite(page) && page >= 1) {
                const pr = pg.getBoundingClientRect();
                if (pr.width > 0 && pr.height > 0) {
                    const nx = ((clientX - pr.left) / pr.width) * 10000;
                    const ny = ((clientY - pr.top) / pr.height) * 10000;
                    if (nx >= 0 && nx <= 10000 && ny >= 0 && ny <= 10000) {
                        pt = { page, nx, ny };
                    }
                }
            }
        }
        ptCache = { x: clientX, y: clientY, target, pt };
        queueMicrotask(clearPtCache);
        return pt;
    };

    const hitFromPoint = (
        index: SentMapIndex,
        side: OverlaySide,
        clientX: number,
        clientY: number,
        target?: EventTarget | null,
    ): SentHit | null => {
        const pt = pointFromClient(clientX, clientY, target);
        return pt ? index.hitAt(side, pt.page, pt.nx, pt.ny) : null;
    };

    const onPageEvent = (e: { pageNumber?: number }) => {
        if (typeof e?.pageNumber === "number") reattachPage(e.pageNumber);
        else reattachAll();
    };
    const onScaleChanging = () => {
        reattachAll();
    };
    const onPagesDestroy = () => {
        for (const ov of overlays.values()) ov.remove();
        overlays.clear();
    };

    const bus = host.eventBus;
    bus.on("pagerender", onPageEvent);
    bus.on("pagerendered", onPageEvent);
    bus.on("textlayerrendered", onPageEvent);
    bus.on("annotationlayerrendered", onPageEvent);
    bus.on("scalechanging", onScaleChanging);
    bus.on("pagesdestroy", onPagesDestroy);

    const dispose = () => {
        if (disposed) return;
        disposed = true;
        clearPtCache();
        clearFlashTimer();
        bus.off("pagerender", onPageEvent);
        bus.off("pagerendered", onPageEvent);
        bus.off("textlayerrendered", onPageEvent);
        bus.off("annotationlayerrendered", onPageEvent);
        bus.off("scalechanging", onScaleChanging);
        bus.off("pagesdestroy", onPagesDestroy);
        for (const ov of overlays.values()) ov.remove();
        overlays.clear();
        for (const slot of ALL_SLOTS) slotRects[slot].clear();
    };

    return {
        setSlot,
        clearSlot,
        clearHover,
        clearActive,
        clearAll,
        hasActive,
        clientRectsOf,
        pointFromClient,
        hitFromPoint,
        dispose,
    };
}
