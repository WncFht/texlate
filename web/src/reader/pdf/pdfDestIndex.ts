// pdfDestIndex —— 3 级懒加载 PDF dest/seqPage/tlxs 索引。
// Tier 1 (scanWindow)：翻页仅扫 [currentPage-2, currentPage+2]；Tier 2 (resolveDest)：单 dest 按需解析并缓存；
// Tier 3 (ensureAllPages / ensureAllDestPoints)：仅在 UsagesCard、seqPage 缺失或 Inspect 武装时触发。

import {
    destPointOf,
    type PdfDocLike,
    type PdfPageLike,
} from "../cite/citations";
import { seqOfTextItem } from "./pdfSeq";
import {
    buildTextAtoms,
    extractContextFromAtoms,
    toNormPoint,
    type SiteContext,
    type TextAtom,
} from "./pdfTextContext";
import {
    hitBoxesAt,
    type HitBox,
    type HitResult,
    type SentRect,
} from "./pdfSentOverlay";

export type { SiteContext };

const TLXS_DEST_RE = /^tlxs\.(\d+)$/;
export const TLXS_SEQ_STRIDE = 1000;
const ANNOT_FLAG_HIDDEN = 2;
const ANNOT_FLAG_NOVIEW = 32;
const TLXS_MIN_SIDE_PT = 2.01;
const CONTEXT_CONCURRENCY = 6;

export function isTlxsDest(dest: unknown): boolean {
    return typeof dest === "string" && TLXS_DEST_RE.test(dest);
}

export function parseTlxsId(dest: unknown): number | null {
    if (typeof dest !== "string") return null;
    const m = TLXS_DEST_RE.exec(dest);
    if (!m) return null;
    const id = Number(m[1]);
    return Number.isSafeInteger(id) && id >= 0 ? id : null;
}

const clampNorm = (v: number): number => (v < 0 ? 0 : v > 10000 ? 10000 : v);

type RawAnnot = {
    subtype?: unknown;
    annotationFlags?: unknown;
    dest?: unknown;
    rect?: number[];
};

export interface DestSite {
    page: number;
    y: number;
    frac?: number;
    fx?: number;
    /** 归一化视口框 [x0, y0, x1, y1]（[0..1]，左上原点） */
    rect?: [number, number, number, number];
}

export interface DestPosRow {
    name: string;
    frac: number;
    fx: number | null;
}

export interface DestPointRow {
    page: number;
    frac: number;
    fx: number | null;
}

export interface SeqPageRow {
    page: number;
    begin: number;
    end: number;
}

export interface PdfDestIndex {
    readonly destNames: Set<string>;
    readonly destSites: Map<string, DestSite[]>;
    readonly destPos: Map<number, DestPosRow[]>;
    readonly destPoint: Map<string, DestPointRow>;
    readonly seqPageMap: Map<number, SeqPageRow>;
    /** Tier 1：扫描 [centerPage - 2, centerPage + 2] 视口窗的引用站点（默认跳过 getTextContent） */
    scanWindow(centerPage: number): void;
    /** 扫描单页（已扫/在扫去重；默认 needSeq=false 跳过 getTextContent） */
    scanPage(page: number, opts?: { needSeq?: boolean }): Promise<void>;
    /** Tier 2：单 dest 按需解析落点（缓存进 destPoint/destPos） */
    resolveDest(name: string): Promise<DestPointRow | null>;
    /** Tier 3a：按需触发全文档剩余页扫描（默认 needSeq=false 仅扫引用站点） */
    ensureAllPages(opts?: { needSeq?: boolean }): Promise<void>;
    /** Tier 3b：按需触发 getDestinations() 全词表落点解析（⌘-Inspect 本体） */
    ensureAllDestPoints(): Promise<void>;
    /** 命中指定页的原生 tlxs.<id> 行框（[0, 10000] 左上归一化坐标） */
    hitTlxsAt(page: number, nx: number, ny: number): HitResult | null;
    /** 获取已扫描页上某个 tlxs.<id> 的全部归一化行框 */
    tlxsRectsOf(id: number): readonly SentRect[];
    /** 指定页是否包含原生 tlxs.* 句框 */
    hasTlxsOnPage(page: number): boolean;
    /** 指定页已扫描的原生 tlxs.<id> 列表（按 y0, x0 阅读序去重） */
    tlxsIdsOnPage(page: number): readonly number[];
    /** 按需扫描单页注释（跳过 getTextContent）以提取 tlxs.* 行框 */
    ensureTlxsPage(page: number): Promise<void>;
    /** 按需从命中页的 PDF 文本流提取单句语境与命中区间（单页缓存，随 abort 清理） */
    extractSiteContexts(
        sites: readonly DestSite[],
    ): Promise<(SiteContext | null)[]>;
    /** 卸载置旗即止 */
    abort(): void;
}

export function createPdfDestIndex(deps: {
    pdfDoc(): PdfDocLike | null;
    numPages(): number;
    currentPage(): number;
    skipTlxs?(): boolean;
}): PdfDestIndex {
    const destNames = new Set<string>();
    const destSites = new Map<string, DestSite[]>();
    const destPos = new Map<number, DestPosRow[]>();
    const destPoint = new Map<string, DestPointRow>();
    const seqPageMap = new Map<number, SeqPageRow>();
    const tlxsBoxesByPage = new Map<number, HitBox[]>();
    const tlxsRectsById = new Map<number, SentRect[]>();

    const annotScannedPages = new Set<number>();
    const seqScannedPages = new Set<number>();
    const inflightPages = new Map<
        number,
        { needSeq: boolean; promise: Promise<void> }
    >();
    const resolvedSingle = new Map<string, Promise<DestPointRow | null>>();
    const pageTextCache = new Map<number, Promise<TextAtom[] | null>>();

    let aborted = false;
    let allAnnotPromise: Promise<void> | null = null;
    let allSeqPromise: Promise<void> | null = null;
    let allDestPointsPromise: Promise<void> | null = null;

    const recordDestPoint = async (
        doc: PdfDocLike,
        name: string,
        raw: unknown,
    ): Promise<DestPointRow | null> => {
        const hit = destPoint.get(name);
        if (hit) return hit;
        const pt = destPointOf(
            Array.isArray(raw) ? raw : (raw as { D?: unknown } | null)?.D,
        );
        if (!pt) return null;
        try {
            const pnum = (await doc.getPageIndex(pt.ref)) + 1;
            const pg = await doc.getPage(pnum);
            const view = (pg as unknown as { view?: number[] }).view;
            const vp = pg.getViewport({ scale: 1 });
            const rx = pt.x ?? view?.[0] ?? 0;
            const ry = pt.y ?? view?.[3] ?? vp.height;
            const np = toNormPoint(vp, view, rx, ry);
            if (!np) return null;
            const frac = pt.y == null ? 0.5 : np[1];
            const fx = pt.x == null ? null : np[0];
            const row: DestPointRow = { page: pnum, frac, fx };
            if (!isTlxsDest(name) && !destPoint.has(name)) {
                destPoint.set(name, row);
                const arr =
                    destPos.get(pnum) ?? destPos.set(pnum, []).get(pnum)!;
                arr.push({ name, frac, fx });
            }
            return row;
        } catch {
            return null;
        }
    };

    const tryRecordTlxsAnnot = (
        page: number,
        annot: RawAnnot,
        getVp: () => ReturnType<PdfPageLike["getViewport"]>,
        dirtyIds: Set<number>,
    ) => {
        const id = parseTlxsId(annot.dest);
        if (id === null || !Array.isArray(annot.rect) || annot.rect.length < 4)
            return;
        const vp = getVp();
        if (
            !(vp.width > 0) ||
            !(vp.height > 0) ||
            typeof vp.convertToViewportPoint !== "function"
        ) {
            return;
        }
        const [x, y] = vp.convertToViewportPoint(
            annot.rect[0]!,
            annot.rect[1]!,
        );
        const [r, b] = vp.convertToViewportPoint(
            annot.rect[2]!,
            annot.rect[3]!,
        );
        if (Math.min(Math.abs(x - r), Math.abs(y - b)) < TLXS_MIN_SIDE_PT)
            return;

        const x0 = clampNorm((Math.min(x, r) / vp.width) * 10000);
        const y0 = clampNorm((Math.min(y, b) / vp.height) * 10000);
        const x1 = clampNorm((Math.max(x, r) / vp.width) * 10000);
        const y1 = clampNorm((Math.max(y, b) / vp.height) * 10000);
        const rect: SentRect = [page, x0, y0, x1, y1];
        const boxes =
            tlxsBoxesByPage.get(page) ??
            tlxsBoxesByPage.set(page, []).get(page)!;
        boxes.push({
            id,
            seq: Math.floor(id / TLXS_SEQ_STRIDE),
            x0,
            y0,
            x1,
            y1,
            area: (x1 - x0) * (y1 - y0),
        });
        const rects =
            tlxsRectsById.get(id) ?? tlxsRectsById.set(id, []).get(id)!;
        rects.push(rect);
        dirtyIds.add(id);
    };

    const commitAnnots = (
        page: number,
        pg: PdfPageLike,
        annots: RawAnnot[] | undefined,
    ) => {
        const pview = (pg as unknown as { view?: number[] }).view;
        const skipTlxs = !!deps.skipTlxs?.();
        let vp: ReturnType<PdfPageLike["getViewport"]> | null = null;
        const getVp = () => (vp ??= pg.getViewport({ scale: 1 }));
        const dirtyTlxsIds = new Set<number>();
        for (const a of annots ?? []) {
            const flags =
                typeof a?.annotationFlags === "number" ? a.annotationFlags : 0;
            if (a?.subtype === "Link" && (flags & ANNOT_FLAG_HIDDEN) !== 0) {
                if (!skipTlxs) tryRecordTlxsAnnot(page, a, getVp, dirtyTlxsIds);
                continue;
            }
            if ((flags & (ANNOT_FLAG_HIDDEN | ANNOT_FLAG_NOVIEW)) !== 0) {
                continue;
            }
            if (typeof a?.dest !== "string" || isTlxsDest(a.dest)) continue;
            destNames.add(a.dest);
            const arr =
                destSites.get(a.dest) ?? destSites.set(a.dest, []).get(a.dest)!;
            let frac: number | undefined;
            let fx: number | undefined;
            let rect: [number, number, number, number] | undefined;
            if (Array.isArray(a.rect) && a.rect.length >= 4) {
                const pvp = getVp();
                const p1 = toNormPoint(pvp, pview, a.rect[0]!, a.rect[1]!);
                const p2 = toNormPoint(pvp, pview, a.rect[2]!, a.rect[3]!);
                if (p1 && p2) {
                    const x0 = Math.min(p1[0], p2[0]);
                    const y0 = Math.min(p1[1], p2[1]);
                    const x1 = Math.max(p1[0], p2[0]);
                    const y1 = Math.max(p1[1], p2[1]);
                    rect = [x0, y0, x1, y1];
                    frac = (y0 + y1) / 2;
                    fx = (x0 + x1) / 2;
                }
            }
            arr.push({
                page,
                y: Array.isArray(a.rect) ? (a.rect[3] ?? 0) : 0,
                frac,
                fx,
                rect,
            });
        }
        for (const id of dirtyTlxsIds) {
            const rects = tlxsRectsById.get(id);
            if (rects && rects.length > 1) {
                rects.sort(
                    (r1, r2) => r1[0] - r2[0] || r1[2] - r2[2] || r1[1] - r2[1],
                );
            }
        }
    };

    const commitSeq = (page: number, items: unknown[] | undefined) => {
        // 多片段 /TLXC BDC 锚聚合：先收集本页每个 seq 的完整 [min(begin), max(end)]，
        // 再与全局 seqPageMap 按 min(page) 合并，防止晚页覆盖或首片段截断
        const pageSpans = new Map<number, { begin: number; end: number }>();
        const mcStack: (number | null)[] = [];
        (items ?? []).forEach((it, i) => {
            const ty = (it as { type?: unknown }).type;
            if (
                ty === "beginMarkedContent" ||
                ty === "beginMarkedContentProps"
            ) {
                const s = seqOfTextItem(it);
                if (s != null) {
                    const cur = pageSpans.get(s);
                    if (!cur) pageSpans.set(s, { begin: i, end: i });
                    else if (i > cur.end) cur.end = i;
                }
                mcStack.push(s);
            } else if (ty === "endMarkedContent") {
                const s = mcStack.pop();
                if (s != null) {
                    const cur = pageSpans.get(s);
                    if (cur && i > cur.end) cur.end = i;
                }
            }
        });
        for (const [s, span] of pageSpans) {
            const prev = seqPageMap.get(s);
            if (!prev || page < prev.page) {
                seqPageMap.set(s, {
                    page,
                    begin: span.begin,
                    end: span.end,
                });
            } else if (page === prev.page) {
                prev.begin = Math.min(prev.begin, span.begin);
                prev.end = Math.max(prev.end, span.end);
            }
        }
    };

    const scanPage = (
        page: number,
        opts?: { needSeq?: boolean },
    ): Promise<void> => {
        if (aborted) return Promise.resolve();
        const total = deps.numPages();
        if (page < 1 || (total > 0 && page > total)) return Promise.resolve();
        const needSeq = opts?.needSeq ?? false;
        const needAnnot = !annotScannedPages.has(page);
        const wantSeq = needSeq && !seqScannedPages.has(page);
        if (!needAnnot && !wantSeq) return Promise.resolve();

        const pending = inflightPages.get(page);
        if (pending) {
            if (!wantSeq || pending.needSeq) return pending.promise;
            // 在途仅扫了 annot，等其结束后再补扫 seq
            return pending.promise.then(() =>
                scanPage(page, { needSeq: true }),
            );
        }

        const doc = deps.pdfDoc();
        if (!doc) return Promise.resolve();

        const run = (async () => {
            try {
                const pg = await doc.getPage(page);
                if (aborted) return;

                let annots: RawAnnot[] | undefined;
                if (needAnnot) {
                    annots = await (
                        pg as PdfPageLike & {
                            getAnnotations?(o: {
                                intent: string;
                            }): Promise<RawAnnot[]>;
                        }
                    ).getAnnotations?.({ intent: "any" });
                    if (aborted) return;
                }

                let tc: { items?: unknown[] } | undefined;
                if (wantSeq) {
                    tc = await (
                        pg as PdfPageLike & {
                            getTextContent?(o: {
                                includeMarkedContent: boolean;
                            }): Promise<{ items?: unknown[] }>;
                        }
                    ).getTextContent?.({ includeMarkedContent: true });
                    if (aborted) return;
                }

                // 原子提交：本次请求的 annots / seq 与对应已扫集合同帧落盘，
                // 避免 getTextContent 抛错或中途 abort 后留半提交重复 destSites
                if (needAnnot) {
                    commitAnnots(page, pg, annots);
                    annotScannedPages.add(page);
                }
                if (wantSeq) {
                    commitSeq(page, tc?.items);
                    seqScannedPages.add(page);
                }
            } catch {
                /* 单页拉取失败不阻塞后续页 */
            } finally {
                inflightPages.delete(page);
            }
        })();
        inflightPages.set(page, { needSeq: wantSeq, promise: run });
        return run;
    };

    const SCAN_WINDOW_DEBOUNCE_MS = 180;
    let scanWindowTimer: ReturnType<typeof setTimeout> | null = null;
    let scanWindowIdleId: number | null = null;
    let pendingWindowPage: number | null = null;

    const clearScanWindowTimer = () => {
        if (scanWindowTimer !== null) {
            clearTimeout(scanWindowTimer);
            scanWindowTimer = null;
        }
        if (
            scanWindowIdleId !== null &&
            typeof window !== "undefined" &&
            typeof window.cancelIdleCallback === "function"
        ) {
            window.cancelIdleCallback(scanWindowIdleId);
            scanWindowIdleId = null;
        }
        pendingWindowPage = null;
    };

    const flushScanWindow = (centerPage: number) => {
        if (aborted) return;
        const total = deps.numPages();
        if (!total) return;
        const lo = Math.max(1, centerPage - 2);
        const hi = Math.min(total, centerPage + 2);
        for (let p = lo; p <= hi; p++) {
            void scanPage(p);
        }
    };

    const scanWindow = (centerPage: number) => {
        if (aborted) return;
        const total = deps.numPages();
        if (!total) return;
        pendingWindowPage = centerPage;
        if (scanWindowTimer !== null) clearTimeout(scanWindowTimer);
        if (
            scanWindowIdleId !== null &&
            typeof window !== "undefined" &&
            typeof window.cancelIdleCallback === "function"
        ) {
            window.cancelIdleCallback(scanWindowIdleId);
            scanWindowIdleId = null;
        }
        scanWindowTimer = setTimeout(() => {
            scanWindowTimer = null;
            const run = () => {
                scanWindowIdleId = null;
                const target = pendingWindowPage;
                pendingWindowPage = null;
                if (target !== null) flushScanWindow(target);
            };
            if (
                typeof window !== "undefined" &&
                typeof window.requestIdleCallback === "function"
            ) {
                scanWindowIdleId = window.requestIdleCallback(run);
            } else {
                run();
            }
        }, SCAN_WINDOW_DEBOUNCE_MS);
    };

    const resolveDest = (name: string): Promise<DestPointRow | null> => {
        const hit = destPoint.get(name);
        if (hit) return Promise.resolve(hit);
        const pending = resolvedSingle.get(name);
        if (pending) return pending;
        const doc = deps.pdfDoc();
        if (!doc) return Promise.resolve(null);
        const p = (async () => {
            try {
                const raw = await doc.getDestination(name);
                if (!raw || aborted) return null;
                return await recordDestPoint(doc, name, raw);
            } catch {
                return null;
            }
        })();
        resolvedSingle.set(name, p);
        return p;
    };

    const ensureAllPages = (opts?: { needSeq?: boolean }): Promise<void> => {
        if (aborted) return Promise.resolve();
        const needSeq = opts?.needSeq ?? false;
        if (allSeqPromise) return allSeqPromise;
        if (!needSeq && allAnnotPromise) return allAnnotPromise;
        const total = deps.numPages();
        if (!total) return Promise.resolve();
        const cur = Math.min(Math.max(deps.currentPage() || 1, 1), total);
        const order: number[] = [];
        for (let d = 0; d < total; d++) {
            if (cur + d <= total) order.push(cur + d);
            if (d > 0 && cur - d >= 1) order.push(cur - d);
        }
        const idle =
            typeof window !== "undefined" &&
            typeof window.requestIdleCallback === "function"
                ? (f: () => void) => window.requestIdleCallback(f)
                : (f: () => void) => window.setTimeout(f, 16);

        const doneSet = needSeq ? seqScannedPages : annotScannedPages;
        const p = new Promise<void>((resolve) => {
            let oi = 0;
            const step = async () => {
                while (oi < order.length && doneSet.has(order[oi]!)) oi++;
                if (aborted || oi >= order.length) {
                    resolve();
                    return;
                }
                const page = order[oi++]!;
                await scanPage(page, { needSeq });
                if (!aborted && oi < order.length) idle(() => void step());
                else resolve();
            };
            void step();
        });
        if (needSeq) allSeqPromise = p;
        else allAnnotPromise = p;
        return p;
    };

    const ensureAllDestPoints = (): Promise<void> => {
        if (aborted) return Promise.resolve();
        if (allDestPointsPromise) return allDestPointsPromise;
        const doc = deps.pdfDoc();
        if (!doc?.getDestinations) return Promise.resolve();

        allDestPointsPromise = (async () => {
            let all: Map<string, unknown[]>;
            try {
                all = (await doc.getDestinations!()) ?? new Map();
            } catch {
                return;
            }
            if (aborted) return;
            const entries = [...all.entries()];
            const idle =
                typeof window !== "undefined" &&
                typeof window.requestIdleCallback === "function"
                    ? (f: () => void) => window.requestIdleCallback(f)
                    : (f: () => void) => window.setTimeout(f, 16);

            await new Promise<void>((resolve) => {
                let i = 0;
                const step = async () => {
                    if (aborted || i >= entries.length) {
                        resolve();
                        return;
                    }
                    const slice = entries.slice(i, i + 24);
                    i += 24;
                    for (const [name, raw] of slice) {
                        if (aborted) break;
                        if (isTlxsDest(name)) continue;
                        await recordDestPoint(doc, name, raw);
                    }
                    if (!aborted && i < entries.length) idle(() => void step());
                    else resolve();
                };
                void step();
            });
        })();
        return allDestPointsPromise;
    };

    const hitTlxsAt = (
        page: number,
        nx: number,
        ny: number,
    ): HitResult | null => {
        const boxes = tlxsBoxesByPage.get(page);
        return boxes ? hitBoxesAt(boxes, nx, ny) : null;
    };

    const tlxsRectsOf = (id: number): readonly SentRect[] =>
        tlxsRectsById.get(id) ?? [];

    const hasTlxsOnPage = (page: number): boolean =>
        (tlxsBoxesByPage.get(page)?.length ?? 0) > 0;

    const tlxsIdsOnPage = (page: number): readonly number[] => {
        const boxes = tlxsBoxesByPage.get(page);
        if (!boxes?.length) return [];
        const sorted = [...boxes].sort(
            (a, b) => a.y0 - b.y0 || a.x0 - b.x0 || a.id - b.id,
        );
        const seen = new Set<number>();
        const out: number[] = [];
        for (const b of sorted) {
            if (!seen.has(b.id)) {
                seen.add(b.id);
                out.push(b.id);
            }
        }
        return out;
    };

    const ensureTlxsPage = (page: number): Promise<void> =>
        scanPage(page, { needSeq: false });

    const loadPageAtoms = (page: number): Promise<TextAtom[] | null> => {
        const hit = pageTextCache.get(page);
        if (hit) return hit;
        const doc = deps.pdfDoc();
        if (!doc || aborted) return Promise.resolve(null);
        const p = (async () => {
            try {
                const pg = await doc.getPage(page);
                if (aborted || typeof pg.getTextContent !== "function")
                    return null;
                const tc = await pg.getTextContent();
                if (aborted) return null;
                const pview = (pg as unknown as { view?: number[] }).view;
                return buildTextAtoms(
                    tc?.items,
                    pg.getViewport({ scale: 1 }),
                    pview,
                );
            } catch {
                pageTextCache.delete(page);
                return null;
            }
        })();
        pageTextCache.set(page, p);
        return p;
    };

    const extractSiteContexts = async (
        sites: readonly DestSite[],
    ): Promise<(SiteContext | null)[]> => {
        if (aborted || !sites.length) return sites.map(() => null);
        const uniquePages = [
            ...new Set(sites.filter((s) => s.rect).map((s) => s.page)),
        ];
        const loaded = new Map<number, TextAtom[] | null>();
        let cursor = 0;
        const worker = async () => {
            while (!aborted && cursor < uniquePages.length) {
                const page = uniquePages[cursor++]!;
                loaded.set(page, await loadPageAtoms(page));
            }
        };
        await Promise.all(
            Array.from(
                { length: Math.min(CONTEXT_CONCURRENCY, uniquePages.length) },
                worker,
            ),
        );
        if (aborted) return sites.map(() => null);
        return sites.map((s) => {
            if (!s.rect) return null;
            const atoms = loaded.get(s.page);
            return atoms ? extractContextFromAtoms(atoms, s.rect) : null;
        });
    };

    const abort = () => {
        aborted = true;
        clearScanWindowTimer();
        resolvedSingle.clear();
        pageTextCache.clear();
    };

    return {
        destNames,
        destSites,
        destPos,
        destPoint,
        seqPageMap,
        scanWindow,
        scanPage,
        resolveDest,
        ensureAllPages,
        ensureAllDestPoints,
        hitTlxsAt,
        tlxsRectsOf,
        hasTlxsOnPage,
        tlxsIdsOnPage,
        ensureTlxsPage,
        extractSiteContexts,
        abort,
    };
}
