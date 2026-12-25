// usages —— find-usages 反向索引 + 引用语境句抽取 + 交互委托。
// 收拢原 cite/usages.ts + cite/uscontext.ts + features/findusages.ts：
//   - 句界切分统一委托给 align/sentseg.ts（唯一 EN+ZH 分句器，消除第三份副本）
//   - 删除全局 paneIndexes Map（改为 per-instance 存于 readerStore）
//   - 删除 usagesText 垫片（直接走 t.usages.*）
//   - 悬停/触屏/键盘/宽限关委托复用 cards/popover.tsx 的 attachHoverCard

import type { DualChunk, DualJson } from "../../api/client";
import { splitEn, splitZh } from "../align/sentseg";
import { classifyLtxEl, type CiteKind } from "../logic/paneUtils";
import { PH_TOKEN_RX, phText, RESIDUE_RULES } from "../logic/markdown";
import {
    attachHoverCard,
    cardPlacement,
    clampRectToViewport,
    type CardPlacement,
    type HoverCardCtl,
} from "../cards/popover";

export { cardPlacement, type CardPlacement };

// ================================================================ 语境句抽取

const SKIP_RX = "annotation,script,style,noscript,template";
export const BLOCK_RX = "p, li, td, th, figcaption, .ltx_p, .ltx_note";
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

/** 干净文本上的句界起点集合（统一委托 align/sentseg.ts）。 */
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

export function sentenceAround(
    block: HTMLElement,
    anchor: Element,
): { text: string; start: number; end: number; anchorStart: number } | null {
    const cm = cleanTextWithAnchor(block, anchor);
    if (!cm) return null;
    const starts = sentenceStarts(cm.text);
    let i = 0;
    while (i + 1 < starts.length && starts[i + 1]! <= cm.anchorStart) i++;
    const start = starts[i]!;
    const end = starts[i + 1] ?? cm.text.length;
    const text = cm.text.slice(start, end).replace(/\s+/g, " ").trim();
    return text ? { text, start, end, anchorStart: cm.anchorStart } : null;
}

function braceGroups(body: string): string[] {
    const out: string[] = [];
    let depth = 0;
    let cur = "";
    for (const ch of body) {
        if (ch === "{") {
            depth++;
            if (depth > 1) cur += ch;
        } else if (ch === "}") {
            depth--;
            if (depth === 0) {
                out.push(cur);
                cur = "";
            } else {
                cur += ch;
            }
        } else if (depth > 0) {
            cur += ch;
        }
    }
    return out;
}

export function unmaskText(raw: string, ph: Record<string, string>): string {
    let s = raw.replace(PH_TOKEN_RX, (_m, kind: string, n: string) => {
        const body = ph[`[[${kind}_${n}]]`];
        return body != null ? (phText(kind, body) ?? "") : "";
    });
    for (let i = 0; i < 3; i++) {
        const prev = s;
        for (const [rx, rep] of RESIDUE_RULES) s = s.replace(rx, rep);
        if (s === prev) break;
    }
    return s.replace(/\s{2,}/g, " ").trim();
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

/** 掩码态句界切点（复用 splitZh 的 {} 深度/\\ 转义/缩写护栏/CJK 规则，
    将 [[SL]]/[[PL]] 等长换空格使紧随句点可切） */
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
    el: HTMLElement;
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
        /* fallback */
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
            /* keep raw */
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
        } else {
            entry.sites.push({
                text: sent.text,
                zhText: null,
                anchors: [anchor],
                block,
                order: blockOrder.get(block) ?? Number.MAX_SAFE_INTEGER,
                seq: anchor.seq,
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

// ------------------------------------------------------ dual token 路（html 臂）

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

export function buildCiteUsageMap(
    dual: DualJson | { chunks?: DualChunk[] } | null | undefined,
): CiteUsageMap {
    const byKey = new Map<string, CiteOccurrence[]>();
    const bibAt = new Map<
        string,
        { seq: number; charOff: number; enLen: number }
    >();
    const buckets = new Map<string, number[]>();
    let hasTokens = false;

    for (const c of dual?.chunks ?? []) {
        const ph = c.ph ?? {};
        const en = c.en ?? "";
        const seq = Number(c.seq);
        const bucket = c.src_file ?? "";
        for (const m of en.matchAll(PH_TOKEN_RX)) {
            const tokName = `[[${m[1]}_${m[2]}]]`;
            const body = ph[tokName];
            if (m[1] === "CITE") {
                hasTokens = true;
                (
                    buckets.get(bucket) ?? buckets.set(bucket, []).get(bucket)!
                ).push(Number(m[2]));
                const keys = body != null ? citeKeys(body) : [];
                const sent = maskedSentenceAt(
                    en,
                    ph,
                    m.index,
                    m.index + m[0].length,
                );
                const occ: CiteOccurrence = {
                    seq,
                    charOff: m.index,
                    enLen: en.length,
                    keys,
                    text: sent?.text ?? null,
                    zhText: zhTokenSentence(c.zh, ph, tokName),
                    chunk: c,
                };
                for (const k of keys) {
                    const arr = byKey.get(k) ?? [];
                    if (
                        !arr.some((o) => o.seq === seq && o.charOff === m.index)
                    )
                        arr.push(occ);
                    byKey.set(k, arr);
                }
            } else if (m[1] === "BIB" && body != null) {
                if (!BIBITEM_VAL_RX.test(body.trim())) continue;
                const km = BIBITEM_KEY_RX.exec(body.trim());
                if (km)
                    bibAt.set(km[1]!.trim(), {
                        seq,
                        charOff: m.index,
                        enLen: en.length,
                    });
            }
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
            el: null as unknown as HTMLElement,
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

// ================================================================ 交互委托

export interface UsagesPaneLike {
    el: HTMLElement;
    bodyEl(): HTMLElement;
}

export interface UsagesSource {
    forEl(el: Element | null): UsageEntry | undefined;
    forId(id: string): UsageEntry | undefined;
}

export interface UsagesOpen {
    rect: { left: number; right: number; top: number; bottom: number };
    entry: UsageEntry;
    trigger: HTMLElement;
    via: "hover" | "tap" | "contextmenu" | "focus" | "command";
}

export interface UsagesDeps {
    source(): UsagesSource | undefined;
    open(p: UsagesOpen): void;
    close(): void;
    onWillOpen?(): void;
    pairIndex?(): UsageIndex | undefined;
}

export interface UsagesCtl {
    openFor(target: Element | string | null, anchor?: Element | null): boolean;
    close(refocus?: boolean): void;
    cardEnter(): void;
    cardLeave(): void;
    isOpen(): boolean;
    armTargets(root: HTMLElement): void;
    dispose(): void;
}

const HOVERABLE = new Set<UsageEntry["target"]["kind"]>([
    "figure",
    "table",
    "bib",
]);
const TAPABLE = new Set<UsageEntry["target"]["kind"]>([
    "figure",
    "table",
    "bib",
    "equation",
    "theorem",
]);

const onAnchor = (t: EventTarget | null): boolean =>
    (t as Element | null)?.closest?.("a") != null ||
    (t as Element | null)?.closest?.(".cite-ref, .ltx_cite") != null;

const anchorRect = (host: HTMLElement) => {
    const cap = host.querySelector("figcaption");
    return clampRectToViewport((cap ?? host).getBoundingClientRect());
};

export function attachUsages(
    pane: UsagesPaneLike,
    deps: UsagesDeps,
): UsagesCtl {
    let cardOpen = false;
    let hoverCtl: HoverCardCtl | null = null;

    const fire = (
        entry: UsageEntry,
        trigger: HTMLElement,
        rect: UsagesOpen["rect"],
        via: UsagesOpen["via"],
    ) => {
        deps.onWillOpen?.();
        hoverCtl?.markOpened(trigger, entry.target.el ?? trigger);
        cardOpen = true;
        fillPairZh(entry, deps.pairIndex?.());
        deps.open({ rect, entry, trigger, via });
    };

    hoverCtl = attachHoverCard<UsageEntry>({
        surfaceEl: pane.bodyEl(),
        hostEl: pane.el,
        cardSel: ".usage-card",
        focusableInCardSel: ".usage-card button, .usage-card a[href]",
        isOpen: () => cardOpen,
        handleContextMenu: true,
        resolve(target, via, isTouch) {
            if (onAnchor(target)) return null;
            const entry = deps.source()?.forEl(target as Element | null);
            const host = entry?.target.el ?? null;
            if (!entry || !host) return null;
            if (via === "contextmenu") return { key: host, payload: entry };
            if (via === "tap" && isTouch) {
                return TAPABLE.has(entry.target.kind)
                    ? { key: host, payload: entry }
                    : null;
            }
            return HOVERABLE.has(entry.target.kind)
                ? { key: host, payload: entry }
                : null;
        },
        onOpen(entry, trigger, via) {
            fire(
                entry,
                trigger as HTMLElement,
                anchorRect(entry.target.el),
                via,
            );
        },
        onClose() {
            if (!cardOpen) return;
            cardOpen = false;
            deps.close();
        },
        onClick(e, _isTouch, hit) {
            if (onAnchor(e.target)) {
                if (cardOpen) hoverCtl?.close(false);
                return true;
            }
            if (!hit) {
                if (cardOpen) hoverCtl?.close(false);
                return true;
            }
            fire(
                hit.payload,
                hit.key as HTMLElement,
                anchorRect(hit.payload.target.el),
                "tap",
            );
            return true;
        },
    });

    return {
        openFor(target, anchor) {
            const src = deps.source();
            if (!src) return false;
            const entry =
                typeof target === "string"
                    ? src.forId(target)
                    : src.forEl(target);
            if (!entry) return false;
            const host = entry.target.el;
            const a = anchor as HTMLElement | null;
            const rect = a?.isConnected
                ? clampRectToViewport(
                      a.getClientRects()[0] ?? a.getBoundingClientRect(),
                  )
                : host?.isConnected
                  ? anchorRect(host)
                  : null;
            if (!rect) return false;
            fire(entry, a?.isConnected ? a : (host ?? a)!, rect, "command");
            return true;
        },
        close: (refocus) => hoverCtl?.close(refocus),
        cardEnter: () => hoverCtl?.cardEnter(),
        cardLeave: () => hoverCtl?.cardLeave(),
        isOpen: () => cardOpen,
        armTargets(root) {
            for (const el of root.querySelectorAll<HTMLElement>(
                "figure, .ltx_bibitem",
            ))
                if (el.tabIndex < 0) el.tabIndex = 0;
            const src = deps.source() as { entries?: UsageEntry[] } | undefined;
            for (const e of src?.entries ?? []) {
                const el = e.target.el;
                if (el && root.contains(el)) el.classList.add("insp-t");
            }
        },
        dispose: () => hoverCtl?.dispose(),
    };
}
