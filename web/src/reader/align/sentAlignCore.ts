/**
 * 句级双语对位纯算法核：跨语言锚点提取与单调 DP 句组对位（供 DOM/HTML 窗格复用）。
 */

import type { SaSide } from "./sentSeg";

export interface Bead {
    en0: number;
    en1: number;
    zh0: number;
    zh1: number;
}

export interface SentAnchor {
    /** 归一化图/表/式/节编号，如 fig:1, tab:2, eq:3, sec:2.1 */
    refs: Set<string>;
    /** 文献引用编号（如 [1,2] 拆解）与年份（如 2024a） */
    cites: Set<string>;
    /** 数字/小数/百分比（封顶权重） */
    nums: Set<string>;
    /** 公式/占位哨兵数 */
    mathCount: number;
}

const REF_NUM_ID = "(?:\\d+(?:\\.\\d+)*[a-z]?|[A-Z]\\d+(?:\\.\\d+)*)";
const REF_RULES: readonly (readonly [string, RegExp])[] = [
    [
        "fig",
        new RegExp(
            `(?:\\b(?:figures?|figs?)\\b\\.?|(?:附)?图)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "tab",
        new RegExp(
            `(?:\\b(?:tables?|tabs?)\\b\\.?|(?:附)?表)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "eq",
        new RegExp(
            `(?:\\b(?:equations?|eqns?|eqs?)\\b\\.?|公式|方程|式)\\s*[（(]?\\s*(${REF_NUM_ID})\\s*[）)]?`,
            "gi",
        ),
    ],
    [
        "sec",
        new RegExp(
            `(?:\\b(?:sections?|sect|secs?)\\b\\.?|节)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    ["sec", /第\s*(\d+(?:\.\d+)*)\s*节/g],
    ["sec", /(?:^|[^\d.])(\d+(?:\.\d+)+)\s*节/g],
    [
        "alg",
        new RegExp(
            `(?:\\b(?:algorithms?|algs?)\\b\\.?|算法)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "thm",
        new RegExp(
            `(?:\\b(?:theorems?|thms?)\\b\\.?|定理)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "lem",
        new RegExp(
            `(?:\\b(?:lemmas?|lemm?)\\b\\.?|引理)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "prop",
        new RegExp(
            `(?:\\b(?:propositions?|prop)\\b\\.?|命题)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "cor",
        new RegExp(
            `(?:\\b(?:corollaries|corollary|coro?)\\b\\.?|推论)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "def",
        new RegExp(
            `(?:\\b(?:definitions?|defn?)\\b\\.?|定义)\\s*(${REF_NUM_ID})`,
            "gi",
        ),
    ],
    [
        "app",
        /(?:\b(?:appendices|appendix|apps?)\b\.?\s+|附录\s*)([A-Z](?:\.\d+)?\b|\d+(?:\.\d+)*)/gi,
    ],
    ["ch", /(?:\b(?:chapters?|ch)\b\.?)\s*(\d+)|第\s*(\d+)\s*章/gi],
];

const CITE_BRACKET_RX = /\[(\d+(?:\s*[,，\-–—]\s*\d+)*)\]/g;
const CITE_YEAR_RX = /(?:^|[^\d])((?:19|20)\d{2}[a-z]?)(?![\dA-Za-z])/g;
const NUM_TOKEN_RX = /(?:^|[^\d.])(\d+(?:\.\d+)?%?)(?![\d.])/g;
const MATH_SENTINEL_RX =
    /\$\$[^$]+\$\$|\$[^$\n]+\$|\\\([^)]+\\\)|\\\[[^\]]+\\\]|\[\[[A-Z][A-Z_]*(?:_?\d+)?\]\]|⟪[A-Z]\d+⟫/g;

/** 提取句子中的跨语言锚点（图/表/式/节编号、引用与年份、数字、公式占位）。 */
export function extractSentAnchors(text: string): SentAnchor {
    const refs = new Set<string>();
    for (const [kind, rx] of REF_RULES) {
        rx.lastIndex = 0;
        for (let m = rx.exec(text); m; m = rx.exec(text)) {
            const id = (m[1] ?? m[2] ?? "").toLowerCase();
            if (id) refs.add(`${kind}:${id}`);
        }
    }

    const cites = new Set<string>();
    CITE_BRACKET_RX.lastIndex = 0;
    for (
        let m = CITE_BRACKET_RX.exec(text);
        m;
        m = CITE_BRACKET_RX.exec(text)
    ) {
        for (const part of m[1]!.split(/[,，]/)) {
            const range = /^\s*(\d+)\s*[-–—]\s*(\d+)\s*$/.exec(part);
            if (range) {
                const a = Number(range[1]);
                const b = Number(range[2]);
                if (b > a && b - a <= 20) {
                    for (let k = a; k <= b; k++) cites.add(`c:${k}`);
                } else {
                    cites.add(`c:${a}`);
                    cites.add(`c:${b}`);
                }
            } else {
                const num = part.trim();
                if (num) cites.add(`c:${num}`);
            }
        }
    }
    CITE_YEAR_RX.lastIndex = 0;
    for (let m = CITE_YEAR_RX.exec(text); m; m = CITE_YEAR_RX.exec(text)) {
        cites.add(`y:${m[1]!.toLowerCase()}`);
    }

    const nums = new Set<string>();
    NUM_TOKEN_RX.lastIndex = 0;
    for (let m = NUM_TOKEN_RX.exec(text); m; m = NUM_TOKEN_RX.exec(text)) {
        nums.add(m[1]!);
    }

    let mathCount = 0;
    MATH_SENTINEL_RX.lastIndex = 0;
    while (MATH_SENTINEL_RX.exec(text)) mathCount++;

    return { refs, cites, nums, mathCount };
}

const DP_TRANSITIONS: readonly (readonly [number, number])[] = [
    [1, 1],
    [1, 2],
    [2, 1],
    [1, 3],
    [3, 1],
    [2, 2],
    [1, 4],
    [4, 1],
];

const beadCost = (el: number, zl: number, rho: number): number =>
    el <= 0 || zl <= 0 || rho <= 0 ? 1e9 : Math.abs(Math.log(zl / (el * rho)));

/** 合并惩罚：1:1 为 0，1:k/k:1 轻量递增，2:2 需足够收益才触发以防正常 1:1 句长波动塌缩 */
const mergePenalty = (de: number, dz: number): number =>
    de === 2 && dz === 2 ? 0.85 : 0.12 * (de + dz - 2);

function unionSets(
    anchors: readonly SentAnchor[],
    lo: number,
    hi: number,
    pick: (a: SentAnchor) => ReadonlySet<string>,
): ReadonlySet<string> {
    if (hi - lo === 1) return pick(anchors[lo]!);
    const out = new Set<string>();
    for (let k = lo; k < hi; k++) {
        for (const v of pick(anchors[k]!)) out.add(v);
    }
    return out;
}

function overlapCount(
    a: ReadonlySet<string>,
    b: ReadonlySet<string>,
): number {
    if (!a.size || !b.size) return 0;
    const [small, big] = a.size <= b.size ? [a, b] : [b, a];
    let n = 0;
    for (const v of small) if (big.has(v)) n++;
    return n;
}

function anchorBonus(
    enAnchors: readonly SentAnchor[],
    en0: number,
    en1: number,
    zhAnchors: readonly SentAnchor[],
    zh0: number,
    zh1: number,
): number {
    const eRefs = unionSets(enAnchors, en0, en1, (a) => a.refs);
    const zRefs = unionSets(zhAnchors, zh0, zh1, (a) => a.refs);
    const sharedRefs = overlapCount(eRefs, zRefs);
    const unmatchedRefs = eRefs.size + zRefs.size - 2 * sharedRefs;
    const sharedCites = overlapCount(
        unionSets(enAnchors, en0, en1, (a) => a.cites),
        unionSets(zhAnchors, zh0, zh1, (a) => a.cites),
    );
    const sharedNums = overlapCount(
        unionSets(enAnchors, en0, en1, (a) => a.nums),
        unionSets(zhAnchors, zh0, zh1, (a) => a.nums),
    );
    let eMath = 0;
    for (let k = en0; k < en1; k++) eMath += enAnchors[k]!.mathCount;
    let zMath = 0;
    for (let k = zh0; k < zh1; k++) zMath += zhAnchors[k]!.mathCount;
    const posBonus =
        Math.min(sharedRefs * 0.85, 2.55) +
        Math.min(sharedCites * 0.45, 1.35) +
        Math.min(sharedNums * 0.15, 0.45) +
        (eMath > 0 && zMath > 0 ? 0.15 : 0);
    const mismatchPenalty = Math.min(unmatchedRefs * 0.2, 0.6);
    const scaled =
        en1 - en0 === 2 && zh1 - zh0 === 2 ? posBonus * 0.6 : posBonus;
    return scaled - mismatchPenalty;
}

/** 基于单调动态规划与跨语言锚点加成的句组对位（Gale-Church 变体，支持 1:1~4:1/1:4/2:2）。 */
export function alignBeads(
    enLens: readonly number[],
    zhLens: readonly number[],
    rho?: number,
    opts?: {
        enAnchors?: readonly SentAnchor[];
        zhAnchors?: readonly SentAnchor[];
    },
): Bead[] {
    const m = enLens.length;
    const n = zhLens.length;
    if (m === 0 && n === 0) return [];
    if (m === 0 || n === 0) return [{ en0: 0, en1: m, zh0: 0, zh1: n }];

    const r =
        rho ??
        (() => {
            const et = enLens.reduce((a, b) => a + b, 0);
            const zt = zhLens.reduce((a, b) => a + b, 0);
            return et > 0 ? zt / et : 1;
        })();

    const enPref = new Float64Array(m + 1);
    for (let i = 0; i < m; i++) enPref[i + 1] = enPref[i]! + enLens[i]!;
    const zhPref = new Float64Array(n + 1);
    for (let j = 0; j < n; j++) zhPref[j + 1] = zhPref[j]! + zhLens[j]!;

    const enAnchors =
        opts?.enAnchors?.length === m ? opts.enAnchors : undefined;
    const zhAnchors =
        opts?.zhAnchors?.length === n ? opts.zhAnchors : undefined;
    const useAnchors = !!(enAnchors && zhAnchors);

    const cols = n + 1;
    const dp = new Float64Array((m + 1) * cols).fill(Infinity);
    const prevTr = new Int8Array((m + 1) * cols).fill(-1);
    dp[0] = 0;

    for (let i = 1; i <= m; i++) {
        const row = i * cols;
        for (let j = 1; j <= n; j++) {
            let best = Infinity;
            let bestTr = -1;
            for (let t = 0; t < DP_TRANSITIONS.length; t++) {
                const [de, dz] = DP_TRANSITIONS[t]!;
                const pi = i - de;
                const pj = j - dz;
                if (pi < 0 || pj < 0) continue;
                const base = dp[pi * cols + pj]!;
                if (!Number.isFinite(base)) continue;
                const el = enPref[i]! - enPref[pi]!;
                const zl = zhPref[j]! - zhPref[pj]!;
                let cost = beadCost(el, zl, r) + mergePenalty(de, dz);
                if (useAnchors) {
                    cost -= anchorBonus(enAnchors, pi, i, zhAnchors, pj, j);
                }
                const cand = base + cost;
                if (cand < best - 1e-9) {
                    best = cand;
                    bestTr = t;
                }
            }
            dp[row + j] = best;
            prevTr[row + j] = bestTr;
        }
    }

    // 常规可达终态 (m, n)；若极端句数比超 MAXG 导致 (m, n) 不可达，则取边界最远可达态并吸收尾段
    let ci = m;
    let cj = n;
    if (!Number.isFinite(dp[m * cols + n]!)) {
        let bestSum = -1;
        let bestCost = Infinity;
        for (let i = 1; i <= m; i++) {
            const c = dp[i * cols + n]!;
            if (
                Number.isFinite(c) &&
                (i + n > bestSum || (i + n === bestSum && c < bestCost))
            ) {
                bestSum = i + n;
                bestCost = c;
                ci = i;
                cj = n;
            }
        }
        for (let j = 1; j <= n; j++) {
            const c = dp[m * cols + j]!;
            if (
                Number.isFinite(c) &&
                (m + j > bestSum || (m + j === bestSum && c < bestCost))
            ) {
                bestSum = m + j;
                bestCost = c;
                ci = m;
                cj = j;
            }
        }
        if (bestSum < 0) return [{ en0: 0, en1: m, zh0: 0, zh1: n }];
    }

    const beads: Bead[] = [];
    let i = ci;
    let j = cj;
    while (i > 0 && j > 0) {
        const trIdx = prevTr[i * cols + j]!;
        if (trIdx < 0) break;
        const [de, dz] = DP_TRANSITIONS[trIdx]!;
        beads.push({ en0: i - de, en1: i, zh0: j - dz, zh1: j });
        i -= de;
        j -= dz;
    }
    beads.reverse();
    if (!beads.length) return [{ en0: 0, en1: m, zh0: 0, zh1: n }];
    if (ci < m || cj < n) {
        const last = beads[beads.length - 1]!;
        last.en1 = m;
        last.zh1 = n;
    }
    return beads;
}

export const otherSide = (s: SaSide): SaSide => (s === "en" ? "zh" : "en");

export const clamp = (v: number, lo: number, hi: number): number =>
    Math.min(Math.max(v, lo), hi);
