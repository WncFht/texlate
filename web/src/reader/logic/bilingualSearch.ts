/**
 * 双语全文检索（纯 TS，零 pdfjs 依赖）：对 dual.json 的 en / zh 去掩码文本执行
 * 大小写不敏感、断行连字符与 CJK 空白容错匹配，并借助 seqpos 映射页码。
 */

import type { DualChunk } from "../../api/client";
import { unmaskText } from "../cite/usagesIndex";
import type { SeqPosMap } from "../pdf/pdfSeq";
import type { DocId } from "./alignment";

export type SearchSide = "en" | "zh";

export interface BilingualMatch {
    seq: number;
    side: SearchSide;
    snippet: string;
    matchStart: number;
    matchEnd: number;
    page?: number;
}

export interface BilingualSearchOpts {
    seqpos?: SeqPosMap | null;
    /** 当前阅读侧：用于优先映射该侧页码，及同 chunk 双侧命中时的去重倾向 */
    activeSide?: DocId;
    limit?: number;
    caseSensitive?: boolean;
}

interface NormalizedText {
    norm: string;
    /** norm[i] 对应的 orig 起始下标（含） */
    starts: number[];
    /** norm[i] 对应的 orig 结束下标（不含） */
    ends: number[];
}

interface PreparedSide {
    orig: string;
    ci: NormalizedText;
    cs: NormalizedText;
}

interface PreparedChunk {
    en: PreparedSide | null;
    zh: PreparedSide | null;
}

const SL_PL_RX = /\[\[\s*(?:SL|PL)\s*\]\]/g;
const LINE_HYPHEN_RX = /[-‐‑]/;

const preparedCache = new WeakMap<DualChunk, PreparedChunk>();

function isCjk(ch: string): boolean {
    const c = ch.codePointAt(0) ?? 0;
    return (
        (c >= 0x4e00 && c <= 0x9fff) ||
        (c >= 0x3400 && c <= 0x4dbf) ||
        (c >= 0xf900 && c <= 0xfaff) ||
        (c >= 0x3000 && c <= 0x303f) ||
        (c >= 0x3040 && c <= 0x30ff) ||
        (c >= 0xff00 && c <= 0xffef)
    );
}

function isIgnorableFormat(ch: string): boolean {
    return (
        ch === "\u00ad" ||
        ch === "\u200b" ||
        ch === "\u200c" ||
        ch === "\u200d" ||
        ch === "\ufeff"
    );
}

function isHorizSpace(ch: string): boolean {
    return ch === " " || ch === "\t" || ch === "\f" || ch === "\v";
}

function isWs(ch: string): boolean {
    return /\s/.test(ch);
}

/** 跳过可忽略格式符与空白后返回下一可见字符（用于判断 CJK 邻接空白） */
function peekNextVisible(s: string, from: number): string {
    let i = from;
    while (i < s.length) {
        const ch = s[i]!;
        if (isIgnorableFormat(ch) || isWs(ch)) {
            i++;
            continue;
        }
        return ch;
    }
    return "";
}

/**
 * 归一化字符串并保留回指原文的精确字符区间：
 * - 移除软连字符与零宽字符
 * - 吞掉断行连字符（`-\s*\n\s*`）
 * - 吞掉 CJK 字符相邻的空白；其余空白折叠为单个空格
 */
function normalizeWithMap(
    orig: string,
    caseSensitive: boolean,
): NormalizedText {
    let norm = "";
    const starts: number[] = [];
    const ends: number[] = [];
    let lastVisible = "";

    let i = 0;
    while (i < orig.length) {
        const ch = orig[i]!;

        if (isIgnorableFormat(ch)) {
            i++;
            continue;
        }

        // 断行连字符：`optimi-\nzation` / `re-\n formation` → 拼合
        if (LINE_HYPHEN_RX.test(ch)) {
            let j = i + 1;
            let sawNewline = false;
            while (j < orig.length) {
                const c = orig[j]!;
                if (c === "\r" || c === "\n") {
                    sawNewline = true;
                    j++;
                } else if (isHorizSpace(c) || isIgnorableFormat(c)) {
                    j++;
                } else {
                    break;
                }
            }
            if (sawNewline) {
                i = j;
                continue;
            }
        }

        // 空白折叠 / CJK 邻接去空
        if (isWs(ch)) {
            const wsStart = i;
            while (
                i < orig.length &&
                (isWs(orig[i]!) || isIgnorableFormat(orig[i]!))
            ) {
                i++;
            }
            const nextVis = peekNextVisible(orig, i);
            if (!lastVisible || !nextVis) continue;
            if (isCjk(lastVisible) || isCjk(nextVis)) continue;
            norm += " ";
            starts.push(wsStart);
            ends.push(i);
            lastVisible = " ";
            continue;
        }

        const out = caseSensitive ? ch : ch.toLowerCase();
        for (let k = 0; k < out.length; k++) {
            norm += out[k]!;
            starts.push(i);
            ends.push(i + 1);
        }
        lastVisible = ch;
        i++;
    }

    return { norm, starts, ends };
}

function cleanChunkText(
    raw: string | undefined,
    ph: Record<string, string> | undefined,
): string {
    if (!raw) return "";
    const noMarkers = raw.replace(SL_PL_RX, " ");
    const unmasked =
        noMarkers.includes("[[") ||
        noMarkers.includes("\\") ||
        noMarkers.includes("~") ||
        noMarkers.includes("{-}")
            ? unmaskText(noMarkers, ph ?? {})
            : noMarkers;
    return unmasked.trim();
}

function prepareSide(orig: string): PreparedSide | null {
    if (!orig) return null;
    return {
        orig,
        ci: normalizeWithMap(orig, false),
        cs: normalizeWithMap(orig, true),
    };
}

function prepareChunk(chunk: DualChunk): PreparedChunk {
    const cached = preparedCache.get(chunk);
    if (cached) return cached;
    const enOrig = cleanChunkText(chunk.en, chunk.ph);
    const zhRaw =
        chunk.status && chunk.status !== "ok" && !(chunk.zh ?? "").trim()
            ? ""
            : cleanChunkText(chunk.zh, chunk.ph);
    // 跳过与原文完全相同的未译回退段，避免同一 chunk 产生重复命中
    const zhOrig = zhRaw && zhRaw !== enOrig ? zhRaw : "";
    const prepared: PreparedChunk = {
        en: prepareSide(enOrig),
        zh: prepareSide(zhOrig),
    };
    preparedCache.set(chunk, prepared);
    return prepared;
}

function collapseInlineWs(s: string): string {
    return s.replace(/\s+/g, " ");
}

function buildSnippet(
    orig: string,
    origStart: number,
    origEnd: number,
    radiusBefore = 28,
    radiusAfter = 44,
): { snippet: string; matchStart: number; matchEnd: number } {
    let rawStart = Math.max(0, origStart - radiusBefore);
    if (rawStart > 0) {
        const lim = Math.min(origStart, rawStart + 8);
        for (let k = rawStart; k < lim; k++) {
            if (isWs(orig[k]!)) {
                rawStart = k + 1;
                break;
            }
        }
    }
    const rawEnd = Math.min(orig.length, origEnd + radiusAfter);
    const prefix = collapseInlineWs(
        orig.slice(rawStart, origStart),
    ).trimStart();
    const mid = collapseInlineWs(orig.slice(origStart, origEnd));
    const suffix = collapseInlineWs(orig.slice(origEnd, rawEnd)).trimEnd();
    const lead = rawStart > 0 ? "…" : "";
    const trail = rawEnd < orig.length ? "…" : "";
    const snippet = lead + prefix + mid + suffix + trail;
    const matchStart = lead.length + prefix.length;
    return {
        snippet,
        matchStart,
        matchEnd: matchStart + mid.length,
    };
}

function pageOfSeq(
    seqpos: SeqPosMap | null | undefined,
    seq: number,
    activeSide: DocId,
    matchSide: SearchSide,
): number | undefined {
    const rec = seqpos?.[String(seq)];
    if (!rec) return undefined;
    const preferred = activeSide === "translated" ? rec.t : rec.o;
    if (preferred?.page) return preferred.page;
    const matched = matchSide === "zh" ? rec.t : rec.o;
    if (matched?.page) return matched.page;
    return rec.o?.page ?? rec.t?.page;
}

function findInSide(
    prep: PreparedSide | null,
    normQuery: string,
    caseSensitive: boolean,
): { origStart: number; origEnd: number } | null {
    if (!prep) return null;
    const nt = caseSensitive ? prep.cs : prep.ci;
    const idx = nt.norm.indexOf(normQuery);
    if (idx < 0) return null;
    const origStart = nt.starts[idx]!;
    const origEnd = nt.ends[idx + normQuery.length - 1]!;
    return { origStart, origEnd };
}

/**
 * 在双语 dual.json chunks 中搜索 query。
 * 每个 chunk 最多产出一条最优匹配（双侧同时命中时优先 activeSide，其次 exact case），
 * 按 seq 升序输出，并尽可能附带 seqpos 页码。
 */
export function searchBilingualChunks(
    chunks: readonly DualChunk[] | null | undefined,
    query: string,
    opts: BilingualSearchOpts = {},
): BilingualMatch[] {
    if (!chunks?.length) return [];
    const caseSensitive = opts.caseSensitive ?? false;
    const normQuery = normalizeWithMap(query, caseSensitive).norm;
    if (!normQuery) return [];

    const activeSide: DocId = opts.activeSide ?? "original";
    const preferredSide: SearchSide = activeSide === "translated" ? "zh" : "en";
    const otherSide: SearchSide = preferredSide === "zh" ? "en" : "zh";
    const limit = opts.limit ?? 200;

    const results: BilingualMatch[] = [];
    const sorted = [...chunks].sort((a, b) => a.seq - b.seq);

    for (const chunk of sorted) {
        if (results.length >= limit) break;
        const prep = prepareChunk(chunk);
        const sideOrder: SearchSide[] = [preferredSide, otherSide];
        let picked: {
            side: SearchSide;
            orig: string;
            origStart: number;
            origEnd: number;
        } | null = null;

        for (const side of sideOrder) {
            const sp = side === "en" ? prep.en : prep.zh;
            const hit = findInSide(sp, normQuery, caseSensitive);
            if (hit && sp) {
                picked = {
                    side,
                    orig: sp.orig,
                    origStart: hit.origStart,
                    origEnd: hit.origEnd,
                };
                break;
            }
        }
        if (!picked) continue;

        const snip = buildSnippet(
            picked.orig,
            picked.origStart,
            picked.origEnd,
        );
        const page = pageOfSeq(opts.seqpos, chunk.seq, activeSide, picked.side);
        results.push({
            seq: chunk.seq,
            side: picked.side,
            snippet: snip.snippet,
            matchStart: snip.matchStart,
            matchEnd: snip.matchEnd,
            ...(page != null ? { page } : {}),
        });
    }

    return results;
}
