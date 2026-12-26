/**
 * 句级双语对位纯算法核：贪心/DP 句长对位、块内分位插值、多片段 PDF 连续页段聚合与句区间匹配。
 */

import { colOf, colShare, pageHasCol, type Pos } from "../logic/alignment";
import { ROW_DOWN, ROW_EPSX, ROW_UP, type SeqIndex } from "../pdf/pdfSeq";
import { splitEn, splitZh, type SaSide, type SentSpan } from "./sentSeg";

export interface Bead {
    en0: number;
    en1: number;
    zh0: number;
    zh1: number;
}

const MAXG = 4;

const beadCost = (el: number, zl: number, rho: number): number =>
    el <= 0 || zl <= 0 || rho <= 0 ? 1e9 : Math.abs(Math.log(zl / (el * rho)));

/** 基于双语句长的贪心句组对位，支持 1:k 与 k:1（上限 MAXG）。 */
export function alignBeads(
    enLens: readonly number[],
    zhLens: readonly number[],
    rho?: number,
): Bead[] {
    const m = enLens.length;
    const n = zhLens.length;
    const r =
        rho ??
        (() => {
            const et = enLens.reduce((a, b) => a + b, 0);
            const zt = zhLens.reduce((a, b) => a + b, 0);
            return et > 0 ? zt / et : 1;
        })();
    const beads: Bead[] = [];
    let i = 0;
    let j = 0;
    while (i < m && j < n) {
        const en0 = i;
        const zh0 = j;
        i++;
        j++;
        let el = enLens[en0]!;
        let zl = zhLens[zh0]!;
        for (;;) {
            const cur = beadCost(el, zl, r);
            let best: [number, "en" | "zh"] | null = null;
            if (i < m && i - en0 < MAXG) {
                const c = beadCost(el + enLens[i]!, zl, r);
                if (c < cur - 1e-9 && (best === null || c < best[0]))
                    best = [c, "en"];
            }
            if (j < n && j - zh0 < MAXG) {
                const c = beadCost(el, zl + zhLens[j]!, r);
                if (c < cur - 1e-9 && (best === null || c < best[0]))
                    best = [c, "zh"];
            }
            if (best === null) break;
            if (best[1] === "en") {
                el += enLens[i]!;
                i++;
            } else {
                zl += zhLens[j]!;
                j++;
            }
        }
        beads.push({ en0, en1: i, zh0, zh1: j });
    }
    if (i < m || j < n) {
        if (beads.length) {
            const last = beads[beads.length - 1]!;
            last.en1 = m;
            last.zh1 = n;
        } else {
            beads.push({ en0: 0, en1: m, zh0: 0, zh1: n });
        }
    }
    return beads;
}

export const otherSide = (s: SaSide): SaSide => (s === "en" ? "zh" : "en");

export const clamp = (v: number, lo: number, hi: number): number =>
    Math.min(Math.max(v, lo), hi);

export const roLin = (p: Pos): number => p.page + colShare(p);

export interface SeqLandHit {
    lands: readonly { seq: number; pos: Pos }[];
    idx: number;
    hasCol(page: number): boolean;
}

export function lookupSeqLand(
    seq: number,
    seqIndex?: SeqIndex,
    seqLands?: readonly { seq: number; pos: Pos }[],
): SeqLandHit | null {
    if (seqIndex) {
        const idx = seqIndex.idxBySeq.get(seq);
        if (idx === undefined) return null;
        return {
            lands: seqIndex.lands,
            idx,
            hasCol: (page) => seqIndex.colsByPage.has(page),
        };
    }
    if (!seqLands?.length) return null;
    const idx = seqLands.findIndex((l) => l.seq === seq);
    if (idx < 0) return null;
    return {
        lands: seqLands,
        idx,
        hasCol: (page) => pageHasCol(seqLands, page),
    };
}

/** 计算给定位置在段落区块内的相对分位 u ∈ [0, 1] 与区块阅读跨度。 */
export function computeFracInBlock(
    hit: SeqLandHit,
    p0: Pos,
): { u: number; span: number } | null {
    if (hit.idx + 1 >= hit.lands.length) return null;
    const sp = hit.lands[hit.idx]!.pos;
    const onRow =
        p0.x != null &&
        sp.x != null &&
        sp.x1 != null &&
        p0.fraction - sp.fraction >= -ROW_UP &&
        p0.fraction - sp.fraction <= ROW_DOWN &&
        p0.x >= sp.x - ROW_EPSX &&
        p0.x <= sp.x1 + ROW_EPSX;
    const p = onRow
        ? { ...p0, x: sp.x }
        : colOf(p0) === 1 && !hit.hasCol(p0.page)
          ? { ...p0, x: 0 }
          : p0;
    const a = roLin(sp);
    const d = roLin(hit.lands[hit.idx + 1]!.pos) - a;
    if (d === 0) return null;
    return { u: clamp((roLin(p) - a) / d, 0, 1), span: d };
}

/** 根据源侧块内分位与双语长度比，插值计算目标侧 PDF 坐标。 */
export function computeInterpDst(
    hit: SeqLandHit,
    dst: SaSide,
    u: number,
    srcSpan: number | null,
    lenSrc: number,
    lenDst: number,
): Pos | null {
    if (hit.idx + 1 >= hit.lands.length) return null;
    const pa = hit.lands[hit.idx]!.pos;
    const pb = hit.lands[hit.idx + 1]!.pos;
    let dDst = roLin(pb) - roLin(pa);
    let frac = u;
    if (srcSpan != null && srcSpan > 0 && lenSrc > 0 && lenDst > 0) {
        const r = (lenDst / lenSrc) * (dst === "zh" ? 2.0 : 0.5);
        const estDst = srcSpan * r;
        const estSrc = r > 0 ? dDst / r : dDst;
        frac = clamp(
            (frac * srcSpan) / Math.max(1e-9, Math.min(srcSpan, estSrc)),
            0,
            1,
        );
        dDst = Math.min(dDst, estDst);
    }
    const y = roLin(pa) + frac * dDst;
    const page = Math.floor(y);
    const s = y - page;
    const col = s >= 0.5 ? 1 : 0;
    const out: Pos = {
        page,
        fraction: clamp((s - col * 0.5) * 2, 0, 0.999),
    };
    const x =
        pa.x != null && pb.x != null
            ? pa.x + frac * (pb.x - pa.x)
            : (pa.x ?? pb.x);
    if (x != null) out.x = clamp(x, 0, 1);
    return out;
}

export interface PdfSentCacheEntry {
    first: HTMLElement;
    last: HTMLElement;
    len: number;
    leaves: HTMLElement[];
    offs: number[];
    concat: string;
    sents: SentSpan[];
}

/**
 * 将同一 seq 的多个 markedContent 字形叶按连续页段聚合：
 * 若锚点页命中某连续页段则取该段，否则取总字符数最多的页段以排除远距目录重放。
 */
export function groupSeqLeaves(
    all: HTMLElement[],
    anchorPage: number | null,
): HTMLElement[] | null {
    if (!all.length) return null;
    const byPage = new Map<number, HTMLElement[]>();
    const unpaged: HTMLElement[] = [];
    for (const el of all) {
        const pAttr = el
            .closest("[data-page-number]")
            ?.getAttribute("data-page-number");
        const page = pAttr != null ? Number(pAttr) : NaN;
        if (Number.isFinite(page) && page >= 1) {
            let arr = byPage.get(page);
            if (!arr) {
                arr = [];
                byPage.set(page, arr);
            }
            arr.push(el);
        } else {
            unpaged.push(el);
        }
    }
    if (!byPage.size) return unpaged.length ? unpaged : null;

    const pages = [...byPage.keys()].sort((a, b) => a - b);
    const runs: { pages: number[]; leaves: HTMLElement[]; len: number }[] = [];
    for (const p of pages) {
        const pLeaves = byPage.get(p)!;
        const pLen = pLeaves.reduce(
            (a, el) => a + (el.textContent ?? "").length,
            0,
        );
        const last = runs[runs.length - 1];
        if (last && p === last.pages[last.pages.length - 1]! + 1) {
            last.pages.push(p);
            last.leaves.push(...pLeaves);
            last.len += pLen;
        } else {
            runs.push({ pages: [p], leaves: [...pLeaves], len: pLen });
        }
    }

    if (anchorPage != null) {
        const hit = runs.find((r) => r.pages.includes(anchorPage));
        if (hit) return hit.leaves;
    }
    let best = runs[0]!;
    for (let i = 1; i < runs.length; i++) {
        if (runs[i]!.len > best.len) best = runs[i]!;
    }
    return best.leaves;
}

/** 将同一段落的字形叶拼接并切分为句区间缓存条目。 */
export function buildPdfSentEntry(
    side: SaSide,
    leaves: HTMLElement[],
): PdfSentCacheEntry | null {
    if (!leaves.length) return null;
    const offs: number[] = [];
    let concat = "";
    for (const el of leaves) {
        offs.push(concat.length);
        concat += el.textContent ?? "";
    }
    if (!concat.length) return null;
    const sents = (side === "zh" ? splitZh : splitEn)(concat);
    if (!sents.length) return null;
    return {
        first: leaves[0]!,
        last: leaves[leaves.length - 1]!,
        len: leaves.length,
        leaves,
        offs,
        concat,
        sents,
    };
}

/** 按相对分位 u 选择命中的句子对应的叶元素列表。 */
export function selectPdfSentAt(
    entry: PdfSentCacheEntry,
    u: number,
): HTMLElement[] | null {
    const target = clamp(u, 0, 1) * entry.concat.length;
    const [s0, s1] =
        entry.sents.find(([, e]) => e > target) ??
        entry.sents[entry.sents.length - 1]!;
    const els = entry.leaves.filter(
        (el, i) =>
            entry.offs[i]! < s1 &&
            s0 < entry.offs[i]! + (el.textContent ?? "").length,
    );
    return els.length ? els : null;
}

/** 根据命中叶索引选择所属句子的全部叶元素。 */
export function selectPdfSentUnder(
    entry: PdfSentCacheEntry,
    hitIdx: number,
): HTMLElement[] | null {
    if (hitIdx < 0 || hitIdx >= entry.leaves.length) return null;
    const lo = entry.offs[hitIdx]!;
    const hi = lo + (entry.leaves[hitIdx]!.textContent ?? "").length;
    const sent =
        entry.sents.find(([s0, s1]) => s0 <= lo && hi <= s1) ??
        entry.sents.find(([s0, s1]) => lo < s1 && s0 < hi);
    if (!sent) return null;
    const els = entry.leaves.filter(
        (el, i) =>
            entry.offs[i]! < sent[1] &&
            sent[0] < entry.offs[i]! + (el.textContent ?? "").length,
    );
    return els.length ? els : null;
}
