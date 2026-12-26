// pdfDestIndex —— 3 级懒加载 PDF dest/seqPage 索引（取代原全量急切扫描 pdfDestScan.ts）。
//
// 3 级懒加载策略（打开 100 页对开仅扫 ≤5 页/栏，零主线程/worker 拥塞）：
//   Tier 1 (scanWindow)：渲染/翻页时仅扫 [currentPage - 2, currentPage + 2] 视口窗；
//   Tier 2 (resolveDest)：单 dest 按需 getDestination + getPageIndex + 缓存；
//   Tier 3 (ensureAllPages / ensureAllDestPoints)：全文档页扫与 getDestinations()
//           仅在真正需要时触发（打开 UsagesCard、seqPage 缺失、或 ⌘-Inspect 武装）。
//
// P0 #5 修复（hjfy-pdflatex 多片段 /TLXC BDC 锚）：
//   scanPage 对同一 seq 记录最早页 min(page)，并在该页内记录跨所有片段的完整
//   [min(begin), max(end)] 区间——无论扫描顺序如何，绝不被晚页覆盖或首片段截断。

import {
    destPointOf,
    type PdfDocLike,
    type PdfPageLike,
} from "../cite/citations";
import { seqOfTextItem } from "./pdfSeq";

export interface DestSite {
    page: number;
    y: number;
    frac?: number;
    fx?: number;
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
    /** Tier 1：扫描 [centerPage - 2, centerPage + 2] 视口窗（已扫页 O(1) 跳过） */
    scanWindow(centerPage: number): void;
    /** 扫描单页（已扫/在扫去重；needSeq=false 时跳过 getTextContent） */
    scanPage(page: number, opts?: { needSeq?: boolean }): Promise<void>;
    /** Tier 2：单 dest 按需解析落点（缓存进 destPoint/destPos） */
    resolveDest(name: string): Promise<DestPointRow | null>;
    /** Tier 3a：按需触发全文档剩余页扫描（needSeq=false 仅扫引用站点） */
    ensureAllPages(opts?: { needSeq?: boolean }): Promise<void>;
    /** Tier 3b：按需触发 getDestinations() 全词表落点解析（⌘-Inspect / 右键本体） */
    ensureAllDestPoints(): Promise<void>;
    /** 卸载置旗即止 */
    abort(): void;
}

export function createPdfDestIndex(deps: {
    pdfDoc(): PdfDocLike | null;
    numPages(): number;
    currentPage(): number;
}): PdfDestIndex {
    const destNames = new Set<string>();
    const destSites = new Map<string, DestSite[]>();
    const destPos = new Map<number, DestPosRow[]>();
    const destPoint = new Map<string, DestPointRow>();
    const seqPageMap = new Map<number, SeqPageRow>();

    const PAGE_OBJ_CACHE_LIMIT = 12;
    const annotScannedPages = new Set<number>();
    const seqScannedPages = new Set<number>();
    const inflightPages = new Map<
        number,
        { needSeq: boolean; promise: Promise<void> }
    >();
    const resolvedSingle = new Map<string, Promise<DestPointRow | null>>();
    const pageObjCache = new Map<number, Promise<PdfPageLike>>();

    let aborted = false;
    let allAnnotPromise: Promise<void> | null = null;
    let allSeqPromise: Promise<void> | null = null;
    let allDestPointsPromise: Promise<void> | null = null;

    const getCachedPage = (doc: PdfDocLike, n: number) => {
        const hit = pageObjCache.get(n);
        if (hit) {
            pageObjCache.delete(n);
            pageObjCache.set(n, hit);
            return hit;
        }
        const p = doc.getPage(n);
        pageObjCache.set(n, p);
        while (pageObjCache.size > PAGE_OBJ_CACHE_LIMIT) {
            const oldest = pageObjCache.keys().next().value;
            if (oldest === undefined) break;
            pageObjCache.delete(oldest);
        }
        return p;
    };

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
            const pg = await getCachedPage(doc, pnum);
            const view = (pg as unknown as { view?: number[] }).view;
            const vp = pg.getViewport({ scale: 1 });
            const h =
                view && view.length >= 4 ? view[3]! - view[1]! : vp.height;
            const w =
                view && view.length >= 4 ? view[2]! - view[0]! : vp.width;
            if (!(h > 0)) return null;
            const x0 = view?.[0] ?? 0;
            const y0 = view?.[1] ?? 0;
            const frac =
                pt.y == null
                    ? 0.5
                    : Math.min(Math.max(1 - (pt.y - y0) / h, 0), 1);
            const fx =
                pt.x == null || !(w > 0)
                    ? null
                    : Math.min(Math.max((pt.x - x0) / w, 0), 1);
            const row: DestPointRow = { page: pnum, frac, fx };
            if (!destPoint.has(name)) {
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

    const commitAnnots = (
        page: number,
        pg: PdfPageLike,
        annots: { dest?: unknown; rect?: number[] }[] | undefined,
    ) => {
        const pview = (pg as unknown as { view?: number[] }).view;
        const vw = pview && pview.length >= 4 ? pview[2]! - pview[0]! : 0;
        const vh = pview && pview.length >= 4 ? pview[3]! - pview[1]! : 0;
        for (const a of annots ?? []) {
            if (typeof a?.dest !== "string") continue;
            destNames.add(a.dest);
            const arr =
                destSites.get(a.dest) ?? destSites.set(a.dest, []).get(a.dest)!;
            arr.push({
                page,
                y: Array.isArray(a.rect) ? (a.rect[3] ?? 0) : 0,
                frac:
                    vh > 0 && Array.isArray(a.rect)
                        ? Math.min(
                              Math.max(1 - (a.rect[3]! - pview![1]!) / vh, 0),
                              1,
                          )
                        : undefined,
                fx:
                    vw > 0 && Array.isArray(a.rect)
                        ? Math.min(
                              Math.max((a.rect[0]! - pview![0]!) / vw, 0),
                              1,
                          )
                        : undefined,
            });
        }
    };

    const commitSeq = (page: number, items: unknown[] | undefined) => {
        // P0 #5：单页多片段 /TLXC BDC 锚聚合——先收集本页每个 seq 的完整
        // [min(begin), max(end)]，再与全局 seqPageMap 按 min(page) 合并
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
        const needSeq = opts?.needSeq ?? true;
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
                const pg = await getCachedPage(doc, page);
                if (aborted) return;

                let annots: { dest?: unknown; rect?: number[] }[] | undefined;
                if (needAnnot) {
                    annots = await (
                        pg as PdfPageLike & {
                            getAnnotations?(o: {
                                intent: string;
                            }): Promise<{ dest?: unknown; rect?: number[] }[]>;
                        }
                    ).getAnnotations?.({ intent: "display" });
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

    /** Tier 1：仅扫当前页 ±2 窗口（最多 5 页） */
    const scanWindow = (centerPage: number) => {
        if (aborted) return;
        const total = deps.numPages();
        if (!total) return;
        const lo = Math.max(1, centerPage - 2);
        const hi = Math.min(total, centerPage + 2);
        for (let p = lo; p <= hi; p++) {
            void scanPage(p);
        }
    };

    /** Tier 2：按需解析单个 named dest */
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

    /** Tier 3a：按需扫描全部剩余页（螺旋外扫 + idle 切片） */
    const ensureAllPages = (opts?: { needSeq?: boolean }): Promise<void> => {
        if (aborted) return Promise.resolve();
        const needSeq = opts?.needSeq ?? true;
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

    /** Tier 3b：按需拉取 getDestinations() 全词表落点（idle 24 名/帧） */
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

    const abort = () => {
        aborted = true;
        pageObjCache.clear();
        resolvedSingle.clear();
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
        abort,
    };
}
