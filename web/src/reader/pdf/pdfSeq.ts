// pdfSeq —— 纯 TS / Node 安全：zh.pdf `/TLXC` 锚解码 + Memoized SeqIndex。
// 零 pdfjs-dist/web/pdf_viewer.mjs 依赖（Node 环境 vitest 直测）。
//
// 性能优化（替代每次 60ms hover 重新排序全量 seqLands）：
//   SeqIndex 一次构建：
//     - lands      按阅读序 (page, col, fraction) 升序排列
//     - idxBySeq   seq → lands 下标 O(1)
//     - byPage     page → 该页地标切片 O(1)（同行幅面 snap 仅扫本页，零全表扫描）
//     - colsByPage page → 是否存在 col1 右栏地标 O(1)
//     - projLands  按 1D 投影 (page, fraction) 升序（无 x 降级 O(log M) 二分）

import { colOf, type AlignmentPair, type Pos } from "../logic/alignment";

// ---------------------------------------------------------------- TLXC 锚解码

export const MCID_BASE = 50000;

/** markedContent 锚选择器（BDC+MCID 才有 id——BMC/无 MCID 的 BDC 缺席） */
export const MARKED_SEL = "span.markedContent[id]";

const TLXC_TAG_RX = /^TLXC/;
const MC_TAIL_RX = /_mc(\d+)$/;

const mcidOf = (id: string): number | null => {
    const m = MC_TAIL_RX.exec(id);
    if (!m) return null;
    const n = Number(m[1]);
    return n >= MCID_BASE ? n - MCID_BASE : null;
};

/** span.markedContent → seq（id 尾 _mc<N> 且 N≥50000+seq；否则 null） */
export function seqOfMarkedSpan(el: Element | null): number | null {
    return mcidOf(el?.getAttribute?.("id") ?? "");
}

/** getTextContent item → seq：beginMarkedContentProps 且 tag 为 TLXC 族 */
export function seqOfTextItem(item: unknown): number | null {
    const it = item as { id?: unknown; tag?: unknown; type?: unknown };
    if (typeof it?.id !== "string") return null;
    if (typeof it?.tag === "string" && !TLXC_TAG_RX.test(it.tag)) return null;
    return mcidOf(it.id);
}

/** markedContent 锚 spec——coveredChunks.makeChunkResolver 的 pdf 侧参数 */
export const MARKED_SPEC = {
    selector: MARKED_SEL,
    keyOf(el: Element): string | null {
        const s = seqOfMarkedSpan(el);
        return s == null ? null : String(s);
    },
};

// ---------------------------------------------------------------- SeqPos / SeqIndex

export type SeqPosMap = Record<string, { o?: Pos; t?: Pos }>;

type SaSide = "en" | "zh";

const sideKey = (side: SaSide): "o" | "t" => (side === "en" ? "o" : "t");

const linOf = (p: Pos): number => p.page + p.fraction;

const keyCmp = (a: Pos, b: Pos): number =>
    a.page - b.page || colOf(a) - colOf(b) || a.fraction - b.fraction;

const projCmp = (a: Pos, b: Pos): number =>
    a.page - b.page || a.fraction - b.fraction;

export const ROW_UP = 0.004;
export const ROW_DOWN = 0.017;
export const ROW_EPSX = 0.025;

export interface SeqLand {
    seq: number;
    pos: Pos;
}

export interface SeqIndex {
    readonly lands: readonly SeqLand[];
    readonly idxBySeq: ReadonlyMap<number, number>;
    readonly byPage: ReadonlyMap<number, readonly SeqLand[]>;
    readonly colsByPage: ReadonlySet<number>;
    readonly projLands: readonly SeqLand[];
}

const EMPTY_INDEX: SeqIndex = {
    lands: [],
    idxBySeq: new Map(),
    byPage: new Map(),
    colsByPage: new Set(),
    projLands: [],
};

const indexCache = new WeakMap<
    SeqPosMap,
    Partial<Record<SaSide, SeqIndex>>
>();

/** 构建（并按 WeakMap 记忆化）单侧 SeqIndex——60ms 悬停零排序、零全表扫描 */
export function buildSeqIndex(map: SeqPosMap, side: SaSide): SeqIndex {
    let rec = indexCache.get(map);
    if (rec?.[side]) return rec[side]!;
    const k = sideKey(side);
    const lands: SeqLand[] = [];
    for (const [key, v] of Object.entries(map)) {
        const p = v[k];
        if (p) lands.push({ seq: Number(key), pos: p });
    }
    let idx: SeqIndex;
    if (!lands.length) {
        idx = EMPTY_INDEX;
    } else {
        lands.sort((a, b) => keyCmp(a.pos, b.pos));
        const idxBySeq = new Map<number, number>();
        const byPage = new Map<number, SeqLand[]>();
        const colsByPage = new Set<number>();
        for (let i = 0; i < lands.length; i++) {
            const l = lands[i]!;
            idxBySeq.set(l.seq, i);
            let arr = byPage.get(l.pos.page);
            if (!arr) {
                arr = [];
                byPage.set(l.pos.page, arr);
            }
            arr.push(l);
            if (colOf(l.pos) === 1) colsByPage.add(l.pos.page);
        }
        const projLands = [...lands].sort((a, b) => projCmp(a.pos, b.pos));
        idx = { lands, idxBySeq, byPage, colsByPage, projLands };
    }
    if (!rec) {
        rec = {};
        indexCache.set(map, rec);
    }
    rec[side] = idx;
    return idx;
}

export function seqPos(map: SeqPosMap, seq: number, side: SaSide): Pos | null {
    return map[String(seq)]?.[sideKey(side)] ?? null;
}

export function seqPairs(map: SeqPosMap): AlignmentPair[] {
    const out: AlignmentPair[] = [];
    for (const [k, v] of Object.entries(map)) {
        if (v.o && v.t)
            out.push({ id: `s${k}`, original: v.o, translated: v.t });
    }
    return out;
}

export function seqLands(map: SeqPosMap, side: SaSide): readonly SeqLand[] {
    return buildSeqIndex(map, side).lands;
}

/** O(log M) 含点块 floor 查表（行幅面 snap 仅扫本页 byPage，零全表扫描） */
export function containingSeqIn(idx: SeqIndex, pos: Pos): number | null {
    const { lands, byPage, colsByPage, projLands } = idx;
    const first = lands[0];
    if (!first) return null;

    if (pos.x != null) {
        let rowSeq = -1;
        let rowKey: [number, number, number] | null = null;
        for (const l of byPage.get(pos.page) ?? []) {
            const p = l.pos;
            if (p.x == null || p.x1 == null) continue;
            const d = pos.fraction - p.fraction;
            if (d < -ROW_UP || d > ROW_DOWN) continue;
            if (pos.x < p.x - ROW_EPSX || pos.x > p.x1 + ROW_EPSX) continue;
            const key: [number, number, number] =
                p.x <= pos.x ? [0, -p.x, Math.abs(d)] : [1, p.x, Math.abs(d)];
            if (
                !rowKey ||
                key[0] < rowKey[0] ||
                (key[0] === rowKey[0] &&
                    (key[1] < rowKey[1] ||
                        (key[1] === rowKey[1] && key[2] < rowKey[2])))
            ) {
                rowKey = key;
                rowSeq = l.seq;
            }
        }
        if (rowSeq >= 0) return rowSeq;

        const eff =
            colOf(pos) === 1 && !colsByPage.has(pos.page)
                ? { ...pos, x: 0 }
                : pos;
        if (keyCmp(eff, first.pos) < 0)
            return linOf(first.pos) - linOf(eff) <= 1 ? first.seq : null;

        let lo = 0;
        let hi = lands.length - 1;
        let best = -1;
        while (lo <= hi) {
            const mid = (lo + hi) >> 1;
            if (keyCmp(lands[mid]!.pos, eff) <= 0) {
                best = mid;
                lo = mid + 1;
            } else hi = mid - 1;
        }
        if (best < 0) return null;

        const bk = lands[best]!.pos;
        let g0 = best;
        while (g0 > 0 && keyCmp(lands[g0 - 1]!.pos, bk) === 0) g0--;
        let pk: [number, number] | null = null;
        for (let i = g0; i <= best; i++) {
            const px = lands[i]!.pos.x;
            if (px == null) continue;
            const k: [number, number] = px <= pos.x ? [0, -px] : [1, px];
            if (!pk || k[0] < pk[0] || (k[0] === pk[0] && k[1] < pk[1])) {
                pk = k;
                best = i;
            }
        }
        return Math.abs(linOf(lands[best]!.pos) - linOf(eff)) <= 1.2
            ? lands[best]!.seq
            : null;
    }

    // 无 x 降级：O(log M) 投影 floor 二分
    const pFirst = projLands[0]!;
    if (projCmp(pos, pFirst.pos) < 0)
        return linOf(pFirst.pos) - linOf(pos) <= 1 ? pFirst.seq : null;
    let lo = 0;
    let hi = projLands.length - 1;
    let best = -1;
    while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if (projCmp(projLands[mid]!.pos, pos) <= 0) {
            best = mid;
            lo = mid + 1;
        } else hi = mid - 1;
    }
    if (best < 0) return null;
    return Math.abs(linOf(projLands[best]!.pos) - linOf(pos)) <= 1.2
        ? projLands[best]!.seq
        : null;
}

export function containingSeq(
    map: SeqPosMap,
    side: SaSide,
    pos: Pos,
): number | null {
    return containingSeqIn(buildSeqIndex(map, side), pos);
}
