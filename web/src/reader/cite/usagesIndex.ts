/**
 * 引用反查（Find Usages）纯索引与语境句抽取模块：
 * 涵盖 DOM 锚点反向索引构建、双语配对补齐、dual.json 引用位点映射与掩码态句界抽取。
 */

import type { DualChunk, DualJson } from "../../api/client";
import { splitEn, splitZh } from "../align/sentSeg";
import { canonCiteKey } from "./citations";
import { classifyLtxEl, type CiteKind } from "../logic/paneUtils";
import {
    braceGroups,
    PH_TOKEN_RX,
    phText,
    stripLatexResidue,
} from "../logic/markdown";

// ================================================================ 语境句抽取

const SKIP_RX = "annotation,script,style,noscript,template";
const BLOCK_RX = "p, li, td, th, figcaption, .ltx_p, .ltx_note";
const CJK_RX = /[\u3400-\u9fff。！？]/;

interface CleanMap {
    text: string;
    anchorStart: number;
    anchorEnd: number;
}

function cleanTextWithAnchor(
    block: HTMLElement,
    anchor: Element,
): CleanMap | null {
    let text = "";
    let anchorStart = -1;
    let anchorEnd = -1;
    const visit = (node: Node, inAnchor: boolean) => {
        if (node.nodeType === 3) {
            const v = node.nodeValue ?? "";
            if (inAnchor && anchorStart < 0) anchorStart = text.length;
            text += v;
            if (inAnchor) anchorEnd = text.length;
            return;
        }
        if (node.nodeType !== 1) return;
        const el = node as Element;
        if (el.matches(SKIP_RX)) return;
        const nowAnchor = inAnchor || el === anchor;
        if (el === anchor && anchorStart < 0) anchorStart = text.length;
        for (const ch of el.childNodes) visit(ch, nowAnchor);
        if (el === anchor && anchorEnd < 0) anchorEnd = text.length;
    };
    for (const ch of block.childNodes) visit(ch, false);
    if (anchorStart < 0) return null;
    if (anchorEnd < 0) anchorEnd = text.length;
    return { text, anchorStart, anchorEnd };
}

/** 干净文本上的句界起点集合。 */
export function sentenceStarts(text: string): number[] {
    if (!text) return [0];
    const spans = CJK_RX.test(text) ? splitZh(text) : splitEn(text);
    if (!spans.length) return [0];
    const starts = [0];
    for (let i = 1; i < spans.length; i++) {
        const s = spans[i]![0];
        if (s > starts[starts.length - 1]!) starts.push(s);
    }
    return starts;
}

/** 归一化空白并同步映射命中区间，供 DOM/PDF 两条取句管线复用。 */
export function mergeHits(
    hits: readonly [number, number][],
    maxLen?: number,
): [number, number][] {
    const clean: [number, number][] = [];
    for (const [rawS, rawE] of hits) {
        const s = maxLen != null ? Math.max(0, Math.min(rawS, maxLen)) : rawS;
        const e = maxLen != null ? Math.max(0, Math.min(rawE, maxLen)) : rawE;
        if (e > s) clean.push([s, e]);
    }
    if (clean.length < 2) return clean;
    clean.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const out: [number, number][] = [clean[0]!];
    for (let i = 1; i < clean.length; i++) {
        const cur = clean[i]!;
        const last = out[out.length - 1]!;
        if (cur[0] <= last[1]) {
            if (cur[1] > last[1]) last[1] = cur[1];
        } else {
            out.push(cur);
        }
    }
    return out;
}

export function normalizeWithHits(
    raw: string,
    rawHits: readonly [number, number][] = [],
): { text: string; hits: [number, number][] } {
    let out = "";
    const map = new Int32Array(raw.length + 1);
    let inSpace = false;
    for (let i = 0; i < raw.length; i++) {
        map[i] = out.length;
        const ch = raw[i]!;
        if (/\s/.test(ch)) {
            if (out.length > 0 && !inSpace) {
                out += " ";
                inSpace = true;
            }
        } else {
            out += ch;
            inSpace = false;
        }
    }
    if (out.endsWith(" ")) out = out.slice(0, -1);
    const endLen = out.length;
    map[raw.length] = endLen;
    const mapped: [number, number][] = [];
    for (const [hs, he] of rawHits) {
        let s = Math.min(map[Math.max(0, Math.min(hs, raw.length))]!, endLen);
        let e = Math.min(map[Math.max(0, Math.min(he, raw.length))]!, endLen);
        while (s < e && /\s/.test(out[s]!)) s++;
        while (e > s && /\s/.test(out[e - 1]!)) e--;
        if (e > s) mapped.push([s, e]);
    }
    return { text: out, hits: mergeHits(mapped, endLen) };
}

const isLowSurrogate = (code: number) => code >= 0xdc00 && code <= 0xdfff;
const isHighSurrogate = (code: number) => code >= 0xd800 && code <= 0xdbff;

const snapCharStart = (s: string, i: number): number =>
    i > 0 &&
    i < s.length &&
    isLowSurrogate(s.charCodeAt(i)) &&
    isHighSurrogate(s.charCodeAt(i - 1))
        ? i - 1
        : i;

const snapCharEnd = (s: string, i: number): number =>
    i > 0 &&
    i < s.length &&
    isHighSurrogate(s.charCodeAt(i - 1)) &&
    isLowSurrogate(s.charCodeAt(i))
        ? i + 1
        : i;

/** 围绕首个命中区间做 KWIC 裁切并拆分为高亮/普通文本段，统一服务 PDF/DOM/HTML。 */
export function kwicParts(
    text: string,
    hits?: readonly [number, number][],
    maxLen = 140,
): { text: string; hit: boolean }[] {
    if (!text) return [];
    const merged = hits?.length ? mergeHits(hits, text.length) : [];
    let winStart = 0;
    let winEnd = text.length;
    if (text.length > maxLen) {
        if (!merged.length) {
            winEnd = maxLen;
            if (
                winEnd < text.length &&
                !/\s/.test(text[winEnd]!) &&
                !/\s/.test(text[winEnd - 1]!)
            ) {
                const sp = text.lastIndexOf(" ", winEnd - 1);
                if (sp > Math.max(0, winEnd - 16)) winEnd = sp;
            }
        } else {
            const first = merged[0]!;
            const center = Math.floor((first[0] + first[1]) / 2);
            winStart = Math.max(0, center - Math.floor(maxLen / 2));
            winEnd = winStart + maxLen;
            if (winEnd > text.length) {
                winEnd = text.length;
                winStart = Math.max(0, winEnd - maxLen);
            }
            if (
                winStart > 0 &&
                !/\s/.test(text[winStart]!) &&
                !/\s/.test(text[winStart - 1]!)
            ) {
                const limit = Math.min(winStart + 16, first[0]);
                const sp = text.indexOf(" ", winStart);
                if (sp >= 0 && sp < limit) winStart = sp + 1;
            }
            if (
                winEnd < text.length &&
                !/\s/.test(text[winEnd]!) &&
                !/\s/.test(text[winEnd - 1]!)
            ) {
                const limit = Math.max(winEnd - 16, first[1]);
                const sp = text.lastIndexOf(" ", winEnd - 1);
                if (sp > limit) winEnd = sp;
            }
        }
        winStart = snapCharStart(text, winStart);
        winEnd = snapCharEnd(text, winEnd);
        while (winStart < winEnd && /\s/.test(text[winStart]!)) winStart++;
        while (winEnd > winStart && /\s/.test(text[winEnd - 1]!)) winEnd--;
    }
    const parts: { text: string; hit: boolean }[] = [];
    const push = (seg: string, hit: boolean) => {
        if (!seg) return;
        const prev = parts[parts.length - 1];
        if (prev && prev.hit === hit) prev.text += seg;
        else parts.push({ text: seg, hit });
    };
    if (winStart > 0) push("…", false);
    let cursor = winStart;
    for (const [hs, he] of merged) {
        if (he <= winStart || hs >= winEnd) continue;
        const s = Math.max(hs, winStart);
        const e = Math.min(he, winEnd);
        if (s > cursor) push(text.slice(cursor, s), false);
        push(text.slice(s, e), true);
        cursor = e;
    }
    if (cursor < winEnd) push(text.slice(cursor, winEnd), false);
    if (winEnd < text.length) push("…", false);
    return parts;
}

const CAPTION_NOISE_RX = /\.caption\./i;
const NUM_CORE =
    "(?:[A-Z]\\.\\d+(?:\\.\\d+)*[a-z]?|S\\d+(?:\\.\\d+)*[a-z]?|\\d+(?:\\.\\d+)*[a-z]?)";
const EQ_PAREN_NUM_RX = new RegExp(`\\(\\s*(${NUM_CORE})\\s*\\)`, "gi");
const EQ_PREFIX_NUM_RX = new RegExp(
    `(?:^|[^A-Za-z0-9.-])(?:Eq(?:n|uation)?s?\\.?|式)\\s*(${NUM_CORE})(?=$|[^A-Za-z0-9-]|\\.(?:$|\\s|[^0-9]))`,
    "i",
);
const BARE_NUM_RX = new RegExp(`^${NUM_CORE}$`, "i");
const NUM_TOKEN_RX = new RegExp(
    `(?:^|[^A-Za-z0-9.-])(${NUM_CORE})(?=$|[^A-Za-z0-9-]|\\.(?:$|\\s|[^0-9]))`,
    "i",
);
const APPENDIX_NUM_RX =
    /(?:^|[^A-Za-z0-9.-])(?:Appendix|App\.?|附录)\s*([A-Z](?:\.\d+)*|\d+(?:\.\d+)*)(?=$|[^A-Za-z0-9-]|\.(?:$|\s|[^0-9]))/i;
const SAFE_DEST_NUM_RX =
    /^(section|subsection|subsubsection|appendix)\.([A-Z](?:\.\d+)*|\d+(?:\.\d+)*)$/i;
const THM_SUBTYPES: readonly [RegExp, string, string][] = [
    [/^(?:lemma|lem)[._-]/i, "引理", "Lemma"],
    [/^(?:prop|proposition)[._-]/i, "命题", "Prop."],
    [/^(?:cor|corollary)[._-]/i, "推论", "Cor."],
    [/^(?:def|definition)[._-]/i, "定义", "Def."],
    [/^(?:rem|remark)[._-]/i, "注", "Remark"],
];

/** 规范化目标语义标题：显式过滤 *.caption.* 噪声，仅对节/附录前缀做 destName 兜底。 */
export function formatTargetLabel(
    destName: string,
    kind: UsageKind,
    rawNum: string | null,
    isZh: boolean,
): string {
    if (kind === "bib") {
        const clean = rawNum?.trim();
        return clean || canonCiteKey(destName) || destName;
    }
    let num: string | null = null;
    let isAppendix = /^appendix\./i.test(destName);
    if (rawNum) {
        const s = rawNum.trim();
        if (s && !CAPTION_NOISE_RX.test(s)) {
            if (kind === "equation") {
                const parens = [...s.matchAll(EQ_PAREN_NUM_RX)];
                if (parens.length) {
                    num = parens[parens.length - 1]![1]!;
                } else if (BARE_NUM_RX.test(s)) {
                    num = s;
                } else {
                    const pm = EQ_PREFIX_NUM_RX.exec(s);
                    if (pm) num = pm[1]!;
                }
            } else {
                const am = kind === "section" ? APPENDIX_NUM_RX.exec(s) : null;
                if (am) {
                    isAppendix = true;
                    num = am[1]!;
                } else {
                    const m = NUM_TOKEN_RX.exec(s);
                    if (m) num = m[1]!;
                }
            }
        }
    }
    if (!num && destName && !CAPTION_NOISE_RX.test(destName)) {
        const dm = SAFE_DEST_NUM_RX.exec(destName);
        if (dm) {
            isAppendix = dm[1]!.toLowerCase() === "appendix";
            num = dm[2]!;
        }
    }
    switch (kind) {
        case "equation":
            return num
                ? isZh
                    ? `式 (${num})`
                    : `Eq. (${num})`
                : isZh
                  ? "公式"
                  : "Eq.";
        case "figure":
            return num
                ? isZh
                    ? `图 ${num}`
                    : `Fig. ${num}`
                : isZh
                  ? "图"
                  : "Fig.";
        case "table":
            return num
                ? isZh
                    ? `表 ${num}`
                    : `Table ${num}`
                : isZh
                  ? "表"
                  : "Table";
        case "theorem": {
            const sub = THM_SUBTYPES.find(([rx]) => rx.test(destName));
            const head = sub
                ? isZh
                    ? sub[1]
                    : sub[2]
                : isZh
                  ? "定理"
                  : "Theorem";
            return num ? `${head} ${num}` : head;
        }
        case "section":
            if (!num) return isZh ? "章节" : "Sec.";
            if (isAppendix) return isZh ? `附录 ${num}` : `App. ${num}`;
            return isZh ? `第 ${num} 节` : `Sec. ${num}`;
        default:
            return rawNum?.trim() || destName;
    }
}

export function sentenceAround(
    block: HTMLElement,
    anchor: Element,
): {
    text: string;
    start: number;
    end: number;
    anchorStart: number;
    hits: [number, number][];
} | null {
    const cm = cleanTextWithAnchor(block, anchor);
    if (!cm) return null;
    const starts = sentenceStarts(cm.text);
    let i = 0;
    while (i + 1 < starts.length && starts[i + 1]! <= cm.anchorStart) i++;
    const start = starts[i]!;
    const end = starts[i + 1] ?? cm.text.length;
    const { text, hits } = normalizeWithHits(cm.text.slice(start, end), [
        [cm.anchorStart - start, cm.anchorEnd - start],
    ]);
    return text
        ? { text, start, end, anchorStart: cm.anchorStart, hits }
        : null;
}

export function unmaskText(raw: string, ph: Record<string, string>): string {
    const replaced = raw.replace(PH_TOKEN_RX, (_m, kind: string, n: string) => {
        const body = ph[`[[${kind}_${n}]]`];
        return body != null ? (phText(kind, body) ?? "") : "";
    });
    return stripLatexResidue(replaced)
        .replace(/\s{2,}/g, " ")
        .trim();
}

const CITE_FAMILY_RX =
    /\\[a-zA-Z@]*cite[a-zA-Z@]*\*?\s*(?:\[[^\]\n]*\]\s*)*\{([^}]*)\}/;

export function citeKeys(body: string): string[] {
    const m = CITE_FAMILY_RX.exec(body);
    const keystr = m ? m[1]! : (braceGroups(body).pop() ?? "");
    return keystr
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
}

const SL_PL_RX = /\[\[\s*(?:SL|PL)\s*\]\]/g;
const HARD_BREAK_RX = /\[\[\s*PL\s*\]\]|\n\s*\n/g;

/** 掩码态句界切点：将 [[SL]]/[[PL]] 等长替换为空格后复用中文分句规则。 */
export function maskedSentenceStarts(text: string): number[] {
    if (!text) return [0];
    const norm = text.replace(SL_PL_RX, (m) => " ".repeat(m.length));
    const spans = splitZh(norm);
    if (!spans.length) return [0];
    const starts = [0];
    for (let i = 1; i < spans.length; i++) {
        const s = spans[i]![0];
        if (s > starts[starts.length - 1]!) starts.push(s);
    }
    return starts;
}

export function maskedSentenceAt(
    text: string,
    ph: Record<string, string> | undefined,
    start: number,
    end: number,
): { text: string; start: number; end: number } | null {
    const bounds = new Set<number>([0, text.length]);
    for (const s of maskedSentenceStarts(text)) bounds.add(s);
    HARD_BREAK_RX.lastIndex = 0;
    let hm: RegExpExecArray | null;
    while ((hm = HARD_BREAK_RX.exec(text))) {
        bounds.add(hm.index);
        bounds.add(hm.index + hm[0].length);
    }
    let left = 0;
    let right = text.length;
    for (const b of bounds) {
        if (b <= start && b > left) left = b;
        if (b >= end && b < right) right = b;
    }
    const raw = text.slice(left, right);
    const readable = unmaskText(raw, ph ?? {});
    return readable ? { text: readable, start: left, end: right } : null;
}

export function zhTokenSentence(
    zhText: string | undefined,
    ph: Record<string, string> | undefined,
    tokName: string,
): string | null {
    if (!zhText) return null;
    const km = /^\[\[\s*([A-Z]+)\s*_?(\d+)\s*\]\]$/.exec(tokName);
    if (!km) return null;
    const want = `${km[1]}_${km[2]}`;
    for (const m of zhText.matchAll(PH_TOKEN_RX)) {
        if (`${m[1]}_${m[2]}` !== want) continue;
        const s = maskedSentenceAt(
            zhText,
            ph ?? {},
            m.index,
            m.index + m[0].length,
        );
        return s?.text ?? null;
    }
    return null;
}

// ================================================================ 反向索引类型

export type UsageKind = Exclude<CiteKind, null>;

export interface UsageTarget {
    kind: UsageKind;
    el: HTMLElement | null;
    id: string;
    label: string;
}

export interface UsageAnchor {
    el?: Element;
    id: string;
    ord: number;
    chunkOrd: number;
    charOff: number;
    seq: number | null;
}

export interface UsageSite {
    text: string;
    zhText: string | null;
    anchors: UsageAnchor[];
    block: HTMLElement | null;
    order: number;
    seq: number | null;
    fraction?: number;
    hits?: [number, number][];
    page?: number;
}

export interface UsageEntry {
    target: UsageTarget;
    sites: UsageSite[];
    paired?: boolean;
}

export interface UsageIndex {
    forEl(el: Element | null): UsageEntry | undefined;
    forId(id: string): UsageEntry | undefined;
    entries: UsageEntry[];
    totalAnchors: number;
    totalSentences: number;
}

export interface UsageDest {
    u: 1;
    id: string;
    ord?: number;
    chunkOrd?: number;
}

export function totalUsageHits(entry: UsageEntry | undefined): number {
    if (!entry) return 0;
    let total = 0;
    for (const s of entry.sites) total += s.anchors.length;
    return total;
}

export function usageDestOf(site: UsageSite): UsageDest {
    const a = site.anchors[0];
    return {
        u: 1,
        id: a?.id ?? "",
        ord: a?.ord ?? 0,
        chunkOrd: a?.chunkOrd ?? -1,
    };
}

// ------------------------------------------------------------------ DOM 索引

function byId(scope: Element | Document, id: string): HTMLElement | null {
    const sel = `[id="${id.replace(/(["\\])/g, "\\$1")}"]`;
    try {
        const hit = scope.querySelector<HTMLElement>(sel);
        if (hit) return hit;
    } catch {
        /* 回退全量扫描 */
    }
    for (const e of scope.querySelectorAll<HTMLElement>("[id]"))
        if (e.id === id) return e;
    return null;
}

const CHROME_SEL =
    "nav, .ltx_toclist, .ltx_NAV, [role='navigation'], .ltx_tabs";
const HOST_SEL =
    "figure, .ltx_bibitem, .ltx_equation, .ltx_theorem, .ltx_float_algorithm";

export function usageHostOf(el: Element | null): HTMLElement | null {
    if (!el) return null;
    const host = el.matches(HOST_SEL)
        ? (el as HTMLElement)
        : el.closest<HTMLElement>(HOST_SEL);
    return host ?? (el as HTMLElement);
}

function targetLabel(host: HTMLElement, kind: UsageKind, id: string): string {
    const pick = (sel: string): string | null => {
        const el = host.querySelector<HTMLElement>(sel);
        const s = el?.textContent?.replace(/\s+/g, " ").trim();
        return s || null;
    };
    let label: string | null = null;
    switch (kind) {
        case "figure":
        case "table":
            label = pick(
                "figcaption .ltx_tag, .ltx_tag_figure, .ltx_tag_table",
            );
            break;
        case "bib":
            label = pick(".ltx_tag_bibitem");
            break;
        case "equation":
            label = pick(".ltx_tag_equation, .ltx_tag");
            break;
        case "theorem":
            label = pick(".ltx_title") ?? pick(".ltx_tag");
            break;
        case "section":
            label =
                pick(".ltx_title") ??
                (host
                    .querySelector("h1,h2,h3,h4,h5,h6")
                    ?.textContent?.replace(/\s+/g, " ")
                    .trim() ||
                    null);
            break;
    }
    if (label && label.length > 80) label = `${label.slice(0, 80)}…`;
    return label || id || kind;
}

export function classifyTarget(el: Element | null): UsageTarget | null {
    const host = usageHostOf(el);
    if (!host) return null;
    const kind = classifyLtxEl(host);
    if (kind === "other") return null;
    const id = host.id || (el as HTMLElement)?.id || "";
    if (!id) return null;
    return { kind, el: host, id, label: targetLabel(host, kind, id) };
}

export interface BuildOpts {
    seqOf?(chunkKey: string): number | null;
}

export function buildUsageIndex(
    root: HTMLElement,
    opts: BuildOpts = {},
): UsageIndex {
    const blockOrder = new Map<HTMLElement, number>();
    let ord = 0;
    for (const b of root.querySelectorAll<HTMLElement>(BLOCK_RX))
        blockOrder.set(b, ord++);

    const chunkEls = [...root.querySelectorAll<HTMLElement>("[data-chunk]")];
    const chunkOrd = new Map<HTMLElement, number>();
    chunkEls.forEach((c, i) => chunkOrd.set(c, i));

    const byHost = new Map<HTMLElement, UsageEntry>();
    const byIdMap = new Map<string, UsageEntry>();
    const mkEntry = (host: HTMLElement, kind: UsageKind, id: string) => {
        const entry: UsageEntry = {
            target: {
                kind,
                el: host,
                id,
                label: targetLabel(host, kind, id),
            },
            sites: [],
        };
        byHost.set(host, entry);
        if (!byIdMap.has(id)) byIdMap.set(id, entry);
        return entry;
    };

    for (const el of root.querySelectorAll<HTMLElement>("[id]")) {
        if (!el.id || byHost.has(el)) continue;
        if (usageHostOf(el) !== el) continue;
        const kind = classifyLtxEl(el);
        if (kind === "other") continue;
        mkEntry(el, kind, el.id);
    }

    const ordSeq = new Map<string, number>();
    let totalAnchors = 0;

    for (const a of root.querySelectorAll<HTMLAnchorElement>("a[href^='#']")) {
        if (a.closest(CHROME_SEL)) continue;
        const href = a.getAttribute("href") ?? "";
        if (href.length < 2) continue;
        let id = href.slice(1);
        try {
            id = decodeURIComponent(id);
        } catch {
            /* 保留原值 */
        }
        const target = byId(root, id);
        if (!target) continue;
        const host = usageHostOf(target);
        if (!host) continue;
        if (host.contains(a)) continue;
        const kind = classifyLtxEl(host);
        if (kind === "other") continue;
        totalAnchors++;
        const myOrd = ordSeq.get(id) ?? 0;
        ordSeq.set(id, myOrd + 1);

        let entry = byHost.get(host);
        if (!entry) entry = mkEntry(host, kind, host.id || id);
        if (!byIdMap.has(id)) byIdMap.set(id, entry);
        if (host.id && !byIdMap.has(host.id)) byIdMap.set(host.id, entry);

        const chunkEl = a.closest<HTMLElement>("[data-chunk]");
        const anchor: UsageAnchor = {
            el: a,
            id,
            ord: myOrd,
            chunkOrd: chunkEl ? (chunkOrd.get(chunkEl) ?? -1) : -1,
            charOff: -1,
            seq: chunkEl
                ? (opts.seqOf?.(chunkEl.getAttribute("data-chunk") ?? "") ??
                  null)
                : null,
        };

        const block = a.closest<HTMLElement>(BLOCK_RX);
        if (!block) continue;
        const sent = sentenceAround(block, a);
        if (!sent) continue;
        anchor.charOff = sent.anchorStart;
        const hit = entry.sites.find(
            (s) => s.block === block && s.text === sent.text,
        );
        if (hit) {
            hit.anchors.push(anchor);
            if (sent.hits.length) {
                hit.hits = mergeHits(
                    [...(hit.hits ?? []), ...sent.hits],
                    hit.text.length,
                );
            }
        } else {
            entry.sites.push({
                text: sent.text,
                zhText: null,
                anchors: [anchor],
                block,
                order: blockOrder.get(block) ?? Number.MAX_SAFE_INTEGER,
                seq: anchor.seq,
                hits: sent.hits.length ? sent.hits : undefined,
            });
        }
    }

    const entries = [...byHost.values()];
    let totalSentences = 0;
    for (const e of entries) {
        e.sites.sort((x, y) => x.order - y.order);
        totalSentences += e.sites.length;
    }
    return {
        entries,
        totalAnchors,
        totalSentences,
        forEl(el) {
            if (!el || !root.contains(el)) return undefined;
            for (let cur: Element | null = el; cur; cur = cur.parentElement) {
                const id = (cur as HTMLElement).id;
                if (id && byIdMap.has(id)) return byIdMap.get(id);
                if (cur === root) break;
            }
            return undefined;
        },
        forId(id) {
            return byIdMap.get(id);
        },
    };
}

export function fillPairZh(
    entry: UsageEntry,
    other: UsageIndex | undefined,
): void {
    if (!other || entry.paired) return;
    entry.paired = true;
    const oe = other.forId(entry.target.id);
    if (!oe) return;
    const zhByOrd = new Map<number, UsageSite>();
    for (const zs of oe.sites)
        for (const za of zs.anchors)
            if (!zhByOrd.has(za.ord)) zhByOrd.set(za.ord, zs);
    for (const s of entry.sites) {
        if (s.zhText != null) continue;
        for (const a of s.anchors) {
            const zs = zhByOrd.get(a.ord);
            if (zs) {
                s.zhText = zs.text;
                break;
            }
        }
    }
}

// ------------------------------------------------------ dual token 索引（HTML 模式）

export interface CiteOccurrence {
    seq: number;
    charOff: number;
    enLen: number;
    keys: string[];
    text: string | null;
    zhText: string | null;
    chunk: DualChunk;
}

export interface CiteUsageMap {
    byKey: Map<string, CiteOccurrence[]>;
    bibAt: Map<string, { seq: number; charOff: number; enLen: number }>;
    keyReliable: boolean;
    hasTokens: boolean;
}

const BIBITEM_VAL_RX = /^\\bibitem\b/;
const BIBITEM_KEY_RX = /\\bibitem\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}/;

interface ChunkCiteEntry {
    bucket: string;
    citeNums: number[];
    hasTokens: boolean;
    occs: CiteOccurrence[];
    bibs: Array<{
        key: string;
        at: { seq: number; charOff: number; enLen: number };
    }>;
}

const chunkCiteCache = new WeakMap<DualChunk, ChunkCiteEntry>();

function parseChunkCite(c: DualChunk): ChunkCiteEntry {
    const ph = c.ph ?? {};
    const en = c.en ?? "";
    const seq = Number(c.seq);
    const bucket = c.src_file ?? "";
    const citeNums: number[] = [];
    const occs: CiteOccurrence[] = [];
    const bibs: ChunkCiteEntry["bibs"] = [];
    let hasTokens = false;

    for (const m of en.matchAll(PH_TOKEN_RX)) {
        const tokName = `[[${m[1]}_${m[2]}]]`;
        const body = ph[tokName];
        if (m[1] === "CITE") {
            hasTokens = true;
            citeNums.push(Number(m[2]));
            const keys = body != null ? citeKeys(body) : [];
            const sent = maskedSentenceAt(
                en,
                ph,
                m.index,
                m.index + m[0].length,
            );
            occs.push({
                seq,
                charOff: m.index,
                enLen: en.length,
                keys,
                text: sent?.text ?? null,
                zhText: zhTokenSentence(c.zh, ph, tokName),
                chunk: c,
            });
        } else if (m[1] === "BIB" && body != null) {
            if (!BIBITEM_VAL_RX.test(body.trim())) continue;
            const km = BIBITEM_KEY_RX.exec(body.trim());
            if (km) {
                bibs.push({
                    key: km[1]!.trim(),
                    at: { seq, charOff: m.index, enLen: en.length },
                });
            }
        }
    }

    return { bucket, citeNums, hasTokens, occs, bibs };
}

/**
 * 基于 WeakMap<DualChunk, ChunkCiteEntry> 的引用位点索引构建：
 * 单段重译仅替换变动段对象引用，未变动段直接命中缓存，避免整本重复正则扫描。
 */
export function buildCiteUsageMap(
    dual: DualJson | { chunks?: readonly DualChunk[] } | null | undefined,
): CiteUsageMap {
    const byKey = new Map<string, CiteOccurrence[]>();
    const bibAt = new Map<
        string,
        { seq: number; charOff: number; enLen: number }
    >();
    const buckets = new Map<string, number[]>();
    let hasTokens = false;

    for (const c of dual?.chunks ?? []) {
        let entry = chunkCiteCache.get(c);
        if (!entry) {
            entry = parseChunkCite(c);
            chunkCiteCache.set(c, entry);
        }
        if (entry.hasTokens) hasTokens = true;
        if (entry.citeNums.length) {
            let ns = buckets.get(entry.bucket);
            if (!ns) {
                ns = [];
                buckets.set(entry.bucket, ns);
            }
            ns.push(...entry.citeNums);
        }
        for (const occ of entry.occs) {
            for (const k of occ.keys) {
                let arr = byKey.get(k);
                if (!arr) {
                    arr = [];
                    byKey.set(k, arr);
                }
                if (
                    !arr.some(
                        (o) => o.seq === occ.seq && o.charOff === occ.charOff,
                    )
                ) {
                    arr.push(occ);
                }
            }
        }
        for (const b of entry.bibs) {
            bibAt.set(b.key, b.at);
        }
    }

    let keyReliable = true;
    for (const ns of buckets.values()) {
        for (let i = 1; i < ns.length; i++) {
            if (ns[i]! <= ns[i - 1]!) {
                keyReliable = false;
                break;
            }
        }
        if (!keyReliable) break;
    }

    return { byKey, bibAt, keyReliable, hasTokens };
}

export function usageEntryFromCiteMap(
    map: CiteUsageMap,
    key: string,
    label: string,
): UsageEntry {
    const occs = map.byKey.get(key) ?? [];
    const sites: UsageSite[] = [];
    occs.forEach((o, i) => {
        const anchor: UsageAnchor = {
            id: key,
            ord: i,
            chunkOrd: -1,
            charOff: o.charOff,
            seq: o.seq,
        };
        const fraction = o.enLen > 0 ? o.charOff / o.enLen : 0;
        const hit = sites.find(
            (s) => s.seq === o.seq && s.text === (o.text ?? ""),
        );
        if (hit) hit.anchors.push(anchor);
        else
            sites.push({
                text: o.text ?? "",
                zhText: o.zhText,
                anchors: [anchor],
                block: null,
                order: i,
                seq: o.seq,
                fraction,
            });
    });
    return {
        target: {
            kind: "bib",
            el: null,
            id: key,
            label,
        },
        sites,
    };
}

export function pdfCiteDests(
    dests: ReadonlySet<string> | undefined,
    key: string,
): string[] {
    if (!dests) return [];
    const d = `cite.${key}`;
    return dests.has(d) ? [d] : [];
}
