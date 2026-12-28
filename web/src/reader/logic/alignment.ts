// 位置模型与映射 —— docs/spec/reader-alignment.md。
// 双折线架构（根治双栏 colAware 垂直滚动 0.98→0.02 回弹）：
//   - 2D 折线（colAware=true）：仅当 pairs 含 x 且调用方显式传 pos.x != null
//     （点击/点查）时启用，阅读序 (page, col, fraction) 严格不穿栏；
//   - 1D PAVA 保序单调折线（colAware=false）：pos.x == null（全部垂直滚动同步）
//     或无 x 数据时启用——含 x 时先按 2D 阅读序单次剔离群再在每页去交错
//     （有左栏地标的页仅取左栏作主纵轨，仅右栏页兜底），按 ε=1e-4 归并同 1D x 结、
//     跑加权 PAVA 保序回归并固定 (0,0) 与 (totalSrc,totalDst)，数学保证处处单调不回弹；
//   - regions 始终走 1D（AlignmentRegion 无 x 字段，绝不折栏）。

import type {
    Alignment,
    AlignmentPair,
    AlignmentRegion,
    Pos,
    RegionCoord,
} from "../../api/client";
import { clamp } from "./paneUtils";

export type { Alignment, AlignmentPair, AlignmentRegion, Pos, RegionCoord };

export type DocId = "original" | "translated";
export type Side = DocId;

export type PosMap = (pos: Pos, from: Side) => Pos;

/** 对侧名——ReaderShell / navController 与 mapper 共用 */
export const other = (s: Side): Side =>
    s === "original" ? "translated" : "original";

/** 双栏分界：x（页宽分位）≥ 此值 → 右栏。seqpos keyCmp、行带收窄、
    栏降级守卫共用口径——凭感觉改这值会让四处判定互相错位。 */
export const COL_X_SPLIT = 0.45;

/** 栏判定：x>=COL_X_SPLIT → 右栏；x 缺席（旧数据/滚动位无 x）→ 0 */
export const colOf = (p: Pos): number =>
    p.x != null && p.x >= COL_X_SPLIT ? 1 : 0;

/** 页内阅读序份额 (col+frac)/2——左栏压进 [0,.5)、右栏 [.5,1) */
export const colShare = (p: Pos): number => (colOf(p) + p.fraction) / 2;

/** 「本页存在 col 栏地标」守卫——单栏页右半点击退 col0 */
export const pageHasCol = (
    lands: readonly { pos: Pos }[],
    page: number,
    col = 1,
): boolean => lands.some((l) => l.pos.page === page && colOf(l.pos) === col);

interface SideGeom {
    pages: number;
    h: (page: number) => number; // 1-based
    off: number[]; // off[i] = Σh[0..i-1]，长度 pages+1
}

function geom(
    side: Side,
    heights: Alignment["heights"],
    pages: number,
): SideGeom {
    const hs = heights?.[side];
    const h = (p: number) => hs?.[p - 1] ?? 1;
    const off = new Array<number>(pages + 1).fill(0);
    for (let i = 1; i <= pages; i++) off[i] = off[i - 1] + h(i);
    return { pages, h, off };
}

function toLinear(g: SideGeom, pos: Pos, colAware: boolean): number {
    const rawPage = Math.round(pos.page);
    if (rawPage < 1) return 0;
    if (rawPage > g.pages) return g.off[g.pages]!;
    const share = colAware ? colShare(pos) : pos.fraction;
    return g.off[rawPage - 1]! + clamp(share, 0, 1) * g.h(rawPage);
}

function fromLinear(g: SideGeom, x: number, colAware: boolean): Pos {
    const total = g.off[g.pages]!;
    if (x <= 0) return { page: 1, fraction: 0 };
    if (x >= total) return { page: g.pages, fraction: 1 };
    let lo = 0,
        hi = g.pages;
    while (lo + 1 < hi) {
        const mid = (lo + hi) >> 1;
        if (g.off[mid]! <= x) lo = mid;
        else hi = mid;
    }
    const hh = g.h(lo + 1);
    const rem = hh > 0 ? clamp((x - g.off[lo]!) / hh, 0, 1) : 0;
    const fraction = colAware ? (rem <= 0.5 ? rem * 2 : (rem - 0.5) * 2) : rem;
    return { page: lo + 1, fraction };
}

/** 离群锚剔除：needle 误锚把分段插值拽出 V 形（实测单锚偏 ±20 页）。 */
function dropOutliers(
    pairs: AlignmentPair[],
    geoms: Record<Side, SideGeom>,
    colAware: boolean,
): AlignmentPair[] {
    if (pairs.length < 3) return pairs;
    const drop = new Set<number>();
    for (const [src, dst] of [
        ["original", "translated"],
        ["translated", "original"],
    ] as const) {
        const unit =
            geoms[dst].off[geoms[dst].pages]! / Math.max(geoms[dst].pages, 1);
        const order = pairs
            .map((_, i) => i)
            .sort(
                (a, b) =>
                    toLinear(geoms[src], pairs[a]![src], colAware) -
                    toLinear(geoms[src], pairs[b]![src], colAware),
            );
        const xs = order.map((i) =>
            toLinear(geoms[src], pairs[i]![src], colAware),
        );
        const ys = order.map((i) =>
            toLinear(geoms[dst], pairs[i]![dst], colAware),
        );
        for (let k = 1; k + 1 < order.length; k++) {
            const span = xs[k + 1]! - xs[k - 1]!;
            if (span <= 0) continue;
            const exp =
                ys[k - 1]! +
                (ys[k + 1]! - ys[k - 1]!) * ((xs[k]! - xs[k - 1]!) / span);
            if (Math.abs(ys[k]! - exp) > 2 * unit) drop.add(order[k]!);
        }
    }
    return drop.size ? pairs.filter((_, i) => !drop.has(i)) : pairs;
}

const KNOT_EPS = 1e-4;

/**
 * 1D 保序折线构建：
 * 1. 含 x 数据时按 src 页去交错：存在左栏（col=0）的页仅保留左栏作主纵轨，
 *    仅右栏（col=1）的页全留作兜底，消除左底↔右顶 1D 轴反转导致的大平台；
 * 2. 按 src 1D 坐标排序；
 * 3. 将间距 ≤ ε (1e-4) 的重复 1D x 结按权重均值归并；
 * 4. 加权 PAVA（Pool Adjacent Violators Algorithm）回归为非降序列；
 * 5. 固定首尾端点 (0, 0) 与 (totalSrc, totalDst)，保 n<=1 与边缘平滑单调。
 */
function buildMonotone1D(
    pairs: AlignmentPair[],
    srcGeom: SideGeom,
    dstGeom: SideGeom,
    srcSide: Side,
    dstSide: Side,
    hasColData: boolean,
): { xs: number[]; ys: number[] } {
    const totalSrc = srcGeom.off[srcGeom.pages]!;
    const totalDst = dstGeom.off[dstGeom.pages]!;
    if (pairs.length === 0) {
        return { xs: [0, totalSrc], ys: [0, totalDst] };
    }

    let track = pairs;
    if (hasColData) {
        const leftPages = new Set<number>();
        for (const p of pairs) {
            if (colOf(p[srcSide]) === 0) {
                leftPages.add(Math.round(p[srcSide].page));
            }
        }
        track = pairs.filter(
            (p) =>
                colOf(p[srcSide]) === 0 ||
                !leftPages.has(Math.round(p[srcSide].page)),
        );
    }

    const raw = track
        .map((p) => ({
            x: toLinear(srcGeom, p[srcSide], false),
            y: toLinear(dstGeom, p[dstSide], false),
        }))
        .sort((a, b) => a.x - b.x || a.y - b.y);

    // ε=1e-4 归并同 1D x 结
    const grouped: { x: number; ySum: number; w: number }[] = [];
    for (const pt of raw) {
        const last = grouped[grouped.length - 1];
        if (last && pt.x - last.x <= KNOT_EPS) {
            last.x = (last.x * last.w + pt.x) / (last.w + 1);
            last.ySum += pt.y;
            last.w += 1;
        } else {
            grouped.push({ x: pt.x, ySum: pt.y, w: 1 });
        }
    }

    // 加权 PAVA 保序回归：保证 y 处处非降
    interface Block {
        start: number;
        end: number;
        ySum: number;
        wSum: number;
    }
    const stack: Block[] = [];
    for (let i = 0; i < grouped.length; i++) {
        const g = grouped[i]!;
        stack.push({ start: i, end: i, ySum: g.ySum, wSum: g.w });
        while (stack.length >= 2) {
            const top = stack[stack.length - 1]!;
            const prev = stack[stack.length - 2]!;
            if (prev.ySum / prev.wSum > top.ySum / top.wSum) {
                prev.end = top.end;
                prev.ySum += top.ySum;
                prev.wSum += top.wSum;
                stack.pop();
            } else {
                break;
            }
        }
    }

    const xs: number[] = [];
    const ys: number[] = [];
    for (const b of stack) {
        const val = clamp(b.ySum / b.wSum, 0, totalDst);
        for (let i = b.start; i <= b.end; i++) {
            xs.push(grouped[i]!.x);
            ys.push(val);
        }
    }

    // 固定首尾端点 (0, 0) 与 (totalSrc, totalDst)
    if (xs[0]! > KNOT_EPS) {
        xs.unshift(0);
        ys.unshift(0);
    }
    if (xs[xs.length - 1]! < totalSrc - KNOT_EPS) {
        xs.push(totalSrc);
        ys.push(totalDst);
    }

    return { xs, ys };
}

function interp(x: number, xs: number[], ys: number[]): number {
    if (xs.length === 0) return x;
    if (x <= xs[0]!) return ys[0]!;
    if (x >= xs[xs.length - 1]!) return ys[xs.length - 1]!;
    let lo = 0,
        hi = xs.length - 1;
    while (lo + 1 < hi) {
        const mid = (lo + hi) >> 1;
        if (xs[mid]! <= x) lo = mid;
        else hi = mid;
    }
    const span = xs[lo + 1]! - xs[lo]!;
    const t = span > 0 ? (x - xs[lo]!) / span : 0;
    return ys[lo]! + t * (ys[lo + 1]! - ys[lo]!);
}

/**
 * 构造双栏位置映射。pages = 两侧页数（reader info / dual.json documents）。
 * 返回的映射保留 viewport 字段。
 */
export function createPositionMapper(
    alignment: Alignment | undefined,
    pages: { original: number; translated: number },
): PosMap {
    const geoms: Record<Side, SideGeom> = {
        original: geom(
            "original",
            alignment?.heights,
            Math.max(1, pages.original),
        ),
        translated: geom(
            "translated",
            alignment?.heights,
            Math.max(1, pages.translated),
        ),
    };

    const rawPairs = alignment?.pairs ?? [];
    const hasColData = rawPairs.some(
        (p) => p.original.x != null || p.translated.x != null,
    );

    // 含 x 数据时按 2D 阅读序单次剔离群并复用，避免 1D 交错序误杀双栏有效锚
    const cleanPairs = dropOutliers(rawPairs, geoms, hasColData);

    // 1D PAVA 保序折线（全部垂直滚动同步 pos.x == null）
    const monoO = buildMonotone1D(
        cleanPairs,
        geoms.original,
        geoms.translated,
        "original",
        "translated",
        hasColData,
    );
    const monoT = buildMonotone1D(
        cleanPairs,
        geoms.translated,
        geoms.original,
        "translated",
        "original",
        hasColData,
    );

    // 2D colAware 折线（仅点击/带 x 点查询）
    let xsO2d: number[] = [];
    let ysO2d: number[] = [];
    let xsT2d: number[] = [];
    let ysT2d: number[] = [];
    if (hasColData) {
        const byOrig = [...cleanPairs].sort(
            (a, b) =>
                toLinear(geoms.original, a.original, true) -
                toLinear(geoms.original, b.original, true),
        );
        const byTrans = [...cleanPairs].sort(
            (a, b) =>
                toLinear(geoms.translated, a.translated, true) -
                toLinear(geoms.translated, b.translated, true),
        );
        xsO2d = byOrig.map((p) => toLinear(geoms.original, p.original, true));
        ysO2d = byOrig.map((p) =>
            toLinear(geoms.translated, p.translated, true),
        );
        xsT2d = byTrans.map((p) =>
            toLinear(geoms.translated, p.translated, true),
        );
        ysT2d = byTrans.map((p) => toLinear(geoms.original, p.original, true));
    }

    // regions 始终 1D（colAware = false）
    const regions = (alignment?.regions ?? [])
        .map((r) => {
            const so = toLinear(
                geoms.original,
                { page: r.original.page, fraction: r.original.start },
                false,
            );
            const eo = toLinear(
                geoms.original,
                { page: r.original.page, fraction: r.original.end },
                false,
            );
            const st = toLinear(
                geoms.translated,
                { page: r.translated.page, fraction: r.translated.start },
                false,
            );
            const et = toLinear(
                geoms.translated,
                { page: r.translated.page, fraction: r.translated.end },
                false,
            );
            return {
                o: [Math.min(so, eo), Math.max(so, eo)] as const,
                t: [Math.min(st, et), Math.max(st, et)] as const,
            };
        })
        .sort((a, b) => a.o[0] - b.o[0]);

    const useLandmarks = alignment?.kind !== "pages" && rawPairs.length > 0;

    return (pos, from) => {
        const to = other(from);
        const src = geoms[from];
        const dst = geoms[to];

        if (!useLandmarks) {
            return {
                page: clamp(Math.round(pos.page), 1, dst.pages),
                fraction: pos.fraction,
                viewport: pos.viewport,
            };
        }

        // 带 x 的点查走 2D colAware；垂直滚动 (pos.x == null) 走 1D PAVA 单调线
        const use2d = hasColData && pos.x != null;
        if (use2d) {
            const x = toLinear(src, pos, true);
            const xs = from === "original" ? xsO2d : xsT2d;
            const ys = from === "original" ? ysO2d : ysT2d;
            const y = interp(x, xs, ys);
            const out = fromLinear(dst, y, true);
            return { ...out, viewport: pos.viewport };
        }

        const x1d = toLinear(src, pos, false);
        let y1d: number;
        let hit: (typeof regions)[number] | undefined;
        for (const r of regions) {
            const [s, e] = from === "original" ? r.o : r.t;
            if (x1d >= s && x1d <= e) {
                hit = r;
                break;
            }
        }
        if (hit) {
            const [s, e] = from === "original" ? hit.o : hit.t;
            const [ds, de] = from === "original" ? hit.t : hit.o;
            const t = e > s ? (x1d - s) / (e - s) : 0;
            y1d = ds + t * (de - ds);
        } else {
            const curve = from === "original" ? monoO : monoT;
            y1d = interp(x1d, curve.xs, curve.ys);
        }
        const out = fromLinear(dst, y1d, false);
        return { ...out, viewport: pos.viewport };
    };
}
