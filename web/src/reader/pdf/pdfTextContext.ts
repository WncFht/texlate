// pdfTextContext —— 共享 PDF 归一化坐标投影与轻量流序单句语境抽取。

import { normalizeWithHits, sentenceStarts } from "../cite/usagesIndex";
import { clamp01 } from "../logic/paneUtils";
import type { PdfPageLike } from "../cite/citations";

const MAX_CONTEXT_WALK = 120;
const MAX_CONTEXT_CHARS = 360;
const CJK_CHAR_RX = /[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]/;
const TOKEN_CHAR_RX = /[A-Za-z0-9]/;

export interface SiteContext {
    text: string;
    hits: [number, number][];
    anchorText: string;
}

export interface TextAtom {
    str: string;
    x0: number;
    y0: number;
    x1: number;
    y1: number;
    h: number;
    hasEOL: boolean;
}

interface RawTextItem {
    str?: unknown;
    transform?: unknown;
    width?: unknown;
    height?: unknown;
    hasEOL?: unknown;
}

/** PDF 用户空间点 → 归一化视口坐标 [0..1]（左上原点）；无 convertToViewportPoint 时回退未旋转 view 盒。 */
export function toNormPoint(
    vp: ReturnType<PdfPageLike["getViewport"]>,
    pview: number[] | undefined,
    x: number,
    y: number,
): [number, number] | null {
    if (
        typeof vp.convertToViewportPoint === "function" &&
        vp.width > 0 &&
        vp.height > 0
    ) {
        const [vx, vy] = vp.convertToViewportPoint(x, y);
        return [clamp01(vx / vp.width), clamp01(vy / vp.height)];
    }
    const h = pview && pview.length >= 4 ? pview[3]! - pview[1]! : vp.height;
    const w = pview && pview.length >= 4 ? pview[2]! - pview[0]! : vp.width;
    if (!(w > 0) || !(h > 0)) return null;
    const x0 = pview?.[0] ?? 0;
    const y0 = pview?.[1] ?? 0;
    return [clamp01((x - x0) / w), clamp01(1 - (y - y0) / h)];
}

export function buildTextAtoms(
    items: readonly unknown[] | undefined,
    vp: ReturnType<PdfPageLike["getViewport"]>,
    pview: number[] | undefined,
): TextAtom[] {
    const atoms: TextAtom[] = [];
    for (const raw of items ?? []) {
        const it = raw as RawTextItem;
        if (typeof it?.str !== "string") continue;
        if (!it.str) {
            if (it.hasEOL && atoms.length)
                atoms[atoms.length - 1]!.hasEOL = true;
            continue;
        }
        const tr = it.transform;
        if (!Array.isArray(tr) || tr.length < 6) continue;
        const a = Number(tr[0]) || 0;
        const b = Number(tr[1]) || 0;
        const c = Number(tr[2]) || 0;
        const d = Number(tr[3]) || 0;
        const e = Number(tr[4]) || 0;
        const f = Number(tr[5]) || 0;
        const lenA = Math.hypot(a, b);
        const lenD = Math.hypot(c, d);
        const hUser =
            typeof it.height === "number" && it.height > 0
                ? it.height
                : lenD || lenA || 10;
        const wUser =
            typeof it.width === "number" && it.width > 0 ? it.width : 0;
        const ux = lenA > 0 ? a / lenA : 1;
        const uy = lenA > 0 ? b / lenA : 0;
        const vx = lenD > 0 ? c / lenD : 0;
        const vy = lenD > 0 ? d / lenD : 1;
        const p1 = toNormPoint(vp, pview, e, f);
        const p2 = toNormPoint(
            vp,
            pview,
            e + ux * wUser + vx * hUser,
            f + uy * wUser + vy * hUser,
        );
        if (!p1 || !p2) continue;
        const y0 = Math.min(p1[1], p2[1]);
        const y1 = Math.max(p1[1], p2[1]);
        atoms.push({
            str: it.str,
            x0: Math.min(p1[0], p2[0]),
            y0,
            x1: Math.max(p1[0], p2[0]),
            y1,
            h: Math.max(y1 - y0, 0.002),
            hasEOL: it.hasEOL === true,
        });
    }
    return atoms;
}

function snapTokenBounds(
    str: string,
    rawS: number,
    rawE: number,
): [number, number] {
    let s = Math.max(0, Math.min(rawS, str.length));
    let e = Math.max(s, Math.min(rawE, str.length));
    while (s < e && /\s/.test(str[s]!)) s++;
    while (e > s && /\s/.test(str[e - 1]!)) e--;
    if (e <= s) return [s, e];

    // 仅在切口实际落入词/小数内部时向对应侧补齐（避免越过括号吞进邻词）
    if (TOKEN_CHAR_RX.test(str[s]!)) {
        let lim = 0;
        while (s > 0 && lim < 16) {
            const ch = str[s - 1]!;
            if (TOKEN_CHAR_RX.test(ch)) {
                s--;
                lim++;
            } else if (
                ch === "." &&
                s >= 2 &&
                TOKEN_CHAR_RX.test(str[s - 2]!) &&
                TOKEN_CHAR_RX.test(str[s]!)
            ) {
                s--;
                lim++;
            } else {
                break;
            }
        }
    }
    if (TOKEN_CHAR_RX.test(str[e - 1]!)) {
        let lim = 0;
        while (e < str.length && lim < 16) {
            const ch = str[e]!;
            if (TOKEN_CHAR_RX.test(ch)) {
                e++;
                lim++;
            } else if (
                ch === "." &&
                e + 1 < str.length &&
                TOKEN_CHAR_RX.test(str[e - 1]!) &&
                TOKEN_CHAR_RX.test(str[e + 1]!)
            ) {
                e++;
                lim++;
            } else {
                break;
            }
        }
    }

    // 吸附成对圆括号/方括号，避免切出 "(2" 或 "2)"
    for (const [open, close] of [
        ["(", ")"],
        ["[", "]"],
    ] as const) {
        const slice = str.slice(s, e);
        if (
            s > 0 &&
            str[s - 1] === open &&
            (slice.includes(close) || str[e] === close)
        )
            s--;
        if (
            e < str.length &&
            str[e] === close &&
            str.slice(s, e).includes(open)
        )
            e++;
    }
    return [s, e];
}

function findHitRange(
    atoms: readonly TextAtom[],
    rect: readonly [number, number, number, number],
): [number, number] | null {
    const [rx0, ry0, rx1, ry1] = rect;
    const rcx = (rx0 + rx1) / 2;
    const rcy = (ry0 + ry1) / 2;
    const rh = Math.max(ry1 - ry0, 0.004);

    const hitPos = new Map<number, number>();
    const hits: number[] = [];
    for (let i = 0; i < atoms.length; i++) {
        const a = atoms[i]!;
        const ovY = Math.min(a.y1, ry1) - Math.max(a.y0, ry0);
        if (ovY <= 0.2 * Math.min(a.h, rh)) continue;
        // 零宽数学字形按中心点是否落入 rect 判定
        const ovX =
            a.x1 > a.x0
                ? Math.min(a.x1, rx1) - Math.max(a.x0, rx0) > 0
                : a.x0 >= rx0 && a.x0 <= rx1;
        if (!ovX) continue;
        hitPos.set(i, hits.length);
        hits.push(i);
    }

    if (hits.length) {
        let seedIdx = hits[0]!;
        let bestD = Infinity;
        for (const i of hits) {
            const a = atoms[i]!;
            const d = Math.hypot(
                (a.x0 + a.x1) / 2 - rcx,
                (a.y0 + a.y1) / 2 - rcy,
            );
            if (d < bestD) {
                bestD = d;
                seedIdx = i;
            }
        }
        const pos = hitPos.get(seedIdx)!;
        let p0 = pos;
        let p1 = pos;
        while (p0 > 0 && hits[p0]! - hits[p0 - 1]! <= 2) p0--;
        while (p1 + 1 < hits.length && hits[p1 + 1]! - hits[p1]! <= 2) p1++;
        return [hits[p0]!, hits[p1]!];
    }

    let bestI = -1;
    let bestD = 0.06;
    for (let i = 0; i < atoms.length; i++) {
        const a = atoms[i]!;
        const d = Math.hypot((a.x0 + a.x1) / 2 - rcx, (a.y0 + a.y1) / 2 - rcy);
        if (d < bestD) {
            bestD = d;
            bestI = i;
        }
    }
    return bestI >= 0 ? [bestI, bestI] : null;
}

export function extractContextFromAtoms(
    atoms: readonly TextAtom[],
    rect: readonly [number, number, number, number],
): SiteContext | null {
    if (!atoms.length) return null;
    const range = findHitRange(atoms, rect);
    if (!range) return null;
    const [k0, k1] = range;
    const [rx0, , rx1] = rect;

    // refH 取命中附近正文中位高度，避免单个上下标扭曲行高阈值
    const hs: number[] = [];
    for (
        let i = Math.max(0, k0 - 6);
        i <= Math.min(atoms.length - 1, k1 + 6);
        i++
    ) {
        const a = atoms[i]!;
        if (a.str.trim()) hs.push(a.h);
    }
    hs.sort((x, y) => x - y);
    const refH = Math.max(hs[hs.length >> 1] ?? atoms[k0]!.h, 0.005);

    const isBreak = (prev: TextAtom, cur: TextAtom): boolean => {
        const dy = Math.abs(cur.y0 - prev.y0);
        if (dy > 1.8 * refH) return true;
        if (dy < 0.6 * refH) {
            const gapX = Math.max(0, cur.x0 - prev.x1, prev.x0 - cur.x1);
            if (gapX > 0.045) return true;
        }
        return false;
    };

    const walk = (start: number, step: -1 | 1): number => {
        let idx = start;
        let chars = 0;
        while (
            chars < MAX_CONTEXT_CHARS &&
            Math.abs(idx - start) < MAX_CONTEXT_WALK
        ) {
            const next = idx + step;
            if (next < 0 || next >= atoms.length) break;
            const prev = step === -1 ? atoms[next]! : atoms[idx]!;
            const cur = step === -1 ? atoms[idx]! : atoms[next]!;
            if (isBreak(prev, cur)) break;
            idx = next;
            chars += atoms[idx]!.str.length;
        }
        return idx;
    };

    const lo = walk(k0, -1);
    const hi = walk(k1, 1);
    const rWidth = Math.max(0, rx1 - rx0);

    let win = "";
    let hitStart = -1;
    let hitEnd = -1;
    for (let i = lo; i <= hi; i++) {
        const cur = atoms[i]!;
        if (i > lo) {
            const prev = atoms[i - 1]!;
            const sameLine =
                Math.abs(cur.y0 - prev.y0) < 0.6 * refH && !prev.hasEOL;
            if (!sameLine) {
                const prevIsHitEnd = i - 1 === k1 && hitEnd === win.length;
                if (
                    !prevIsHitEnd &&
                    /[A-Za-z]-$/.test(win) &&
                    /^[a-z]/.test(cur.str)
                ) {
                    win = win.slice(0, -1);
                    if (hitStart > win.length) hitStart = win.length;
                    if (hitEnd > win.length) hitEnd = win.length;
                } else if (
                    !/\s$/.test(win) &&
                    !/^\s/.test(cur.str) &&
                    !CJK_CHAR_RX.test(win.at(-1) ?? "") &&
                    !CJK_CHAR_RX.test(cur.str[0] ?? "")
                ) {
                    win += " ";
                }
            } else if (
                cur.x0 - prev.x1 > Math.max(0.0015, refH * 0.14) &&
                !/\s$/.test(win) &&
                !/^\s/.test(cur.str)
            ) {
                win += " ";
            }
        }
        const startOff = win.length;
        win += cur.str;
        if (i === k0 || i === k1) {
            const aw = cur.x1 - cur.x0;
            if (aw > rWidth * 1.35 && cur.str.length > 1) {
                const rawS = Math.floor(
                    clamp01((rx0 - cur.x0) / aw) * cur.str.length,
                );
                const rawE = Math.ceil(
                    clamp01((rx1 - cur.x0) / aw) * cur.str.length,
                );
                const [bs, be] = snapTokenBounds(cur.str, rawS, rawE);
                if (i === k0) hitStart = startOff + bs;
                if (i === k1) hitEnd = startOff + be;
            } else {
                if (i === k0) hitStart = startOff;
                if (i === k1) hitEnd = startOff + cur.str.length;
            }
        }
    }

    if (hitStart < 0 || hitEnd <= hitStart) return null;
    while (hitStart < hitEnd && /\s/.test(win[hitStart]!)) hitStart++;
    while (hitEnd > hitStart && /\s/.test(win[hitEnd - 1]!)) hitEnd--;
    if (hitEnd <= hitStart) return null;

    const starts = sentenceStarts(win);
    let si = 0;
    while (si + 1 < starts.length && starts[si + 1]! <= hitStart) si++;
    const sStart = starts[si]!;
    const sEnd = starts[si + 1] ?? win.length;
    const { text, hits: normHits } = normalizeWithHits(
        win.slice(sStart, sEnd),
        [[hitStart - sStart, hitEnd - sStart]],
    );
    if (!text) return null;
    const rawAnchor = win.slice(hitStart, hitEnd).replace(/\s+/g, " ").trim();
    const anchorText =
        rawAnchor ||
        (normHits.length ? text.slice(normHits[0]![0], normHits[0]![1]) : "");
    return { text, hits: normHits, anchorText };
}
