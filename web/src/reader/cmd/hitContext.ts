// hitctx —— 命中语境快照 + 选区工具 + O(命中锚数) coveredChunks 解析器。
// 合并原 cmd/hitctx.ts + sel/coveredChunks.ts + sel/selection.ts。

import type { Ctx } from "./commands";
import { extractArxivId, isSameArxiv } from "../../arxivId";
import { extractRefIds } from "../cite/citations";
import {
    classifyDestName,
    classifyLtxEl,
    type CiteKind,
} from "../logic/paneUtils";
import {
    containingSeqIn,
    MARKED_SPEC,
    seqOfMarkedSpan,
    type SeqIndex,
} from "../pdf/pdfSeq";
import type { Pos } from "../logic/alignment";

// ================================================================ coveredChunks

const childEl = (
    node: Node,
    offset: number,
    side: "start" | "end",
): Element | null => {
    if (node.nodeType === 3) return node.parentElement;
    if (node.nodeType === 1) {
        const el = node as Element;
        const t =
            side === "start"
                ? el.childNodes[offset]
                : el.childNodes[offset - 1];
        if (!t) return el;
        return t.nodeType === 3
            ? t.parentElement
            : t.nodeType === 1
              ? (t as Element)
              : el;
    }
    return null;
};

const outermost = (el: Element | null, sel: string): Element | null => {
    let cur = el?.closest?.(sel) ?? null;
    while (cur?.parentElement?.closest?.(sel))
        cur = cur.parentElement.closest(sel);
    return cur;
};

const innermost = (el: Element | null, sel: string): Element | null =>
    el?.closest?.(sel) ?? null;

export type CoveredChunks = (range: Range) => string[];

export interface ChunkAnchorSpec {
    selector: string;
    keyOf(el: Element): string | null;
}

const DATA_SPEC: ChunkAnchorSpec = {
    selector: "[data-chunk]",
    keyOf: (el) => el.getAttribute("data-chunk"),
};

export function makeChunkResolver(
    bodyEl: Element,
    RangeCtor?: typeof Range,
    spec: ChunkAnchorSpec = DATA_SPEC,
): CoveredChunks {
    const R = RangeCtor ?? bodyEl.ownerDocument!.defaultView!.Range;
    const sel = spec.selector;
    const chunkEls = [...bodyEl.querySelectorAll<Element>(sel)] as Element[];
    const idxOf = new Map<Element, number>(chunkEls.map((e, i) => [e, i]));
    const er = bodyEl.ownerDocument!.createRange();
    const endsAfterStart = (el: Element, selR: Range): boolean => {
        er.selectNodeContents(el);
        return er.compareBoundaryPoints(R.START_TO_END, selR) > 0;
    };
    const startsBeforeEnd = (el: Element, selR: Range): boolean => {
        er.selectNodeContents(el);
        return er.compareBoundaryPoints(R.END_TO_START, selR) < 0;
    };

    return function coveredChunks(range: Range): string[] {
        const sEl = childEl(range.startContainer, range.startOffset, "start");
        const eEl = childEl(range.endContainer, range.endOffset, "end");
        const outS = outermost(sEl, sel);
        const outE = outermost(eEl, sel);
        const innerE = innermost(eEl, sel);
        let lo = outS ? idxOf.get(outS) : undefined;
        let hi = innerE ? idxOf.get(innerE) : undefined;
        if (lo === undefined)
            for (let i = 0; i < chunkEls.length && lo === undefined; i++)
                if (endsAfterStart(chunkEls[i]!, range)) lo = i;
        if (hi === undefined)
            for (let i = chunkEls.length - 1; i >= 0 && hi === undefined; i--)
                if (startsBeforeEnd(chunkEls[i]!, range)) hi = i;
        if (lo === undefined || hi === undefined || lo > hi) return [];
        const innerStartEl = innermost(sEl, sel);
        const innerStartIdx = innerStartEl
            ? idxOf.get(innerStartEl)
            : undefined;
        if (innerStartIdx !== undefined && innerStartIdx > hi)
            hi = innerStartIdx;
        if (outE)
            for (const d of outE.querySelectorAll(sel)) {
                const di = idxOf.get(d);
                if (di !== undefined && di > hi && startsBeforeEnd(d, range))
                    hi = di;
            }
        const dead = new Set<Element>();
        if (outS)
            for (const d of outS.querySelectorAll(sel))
                if (!endsAfterStart(d, range)) dead.add(d);
        const keys: string[] = [];
        for (let i = lo; i <= hi; i++)
            if (!dead.has(chunkEls[i]!)) {
                const k = spec.keyOf(chunkEls[i]!);
                if (k != null) keys.push(k);
            }
        return keys;
    };
}

// ================================================================ selection

type SelLike = Pick<Selection, "rangeCount" | "getRangeAt"> | null;

export function selectionCopyText(rangeOrSel: Range | SelLike): string {
    if (!rangeOrSel) return "";
    if ("getRangeAt" in rangeOrSel) {
        let out = "";
        for (let i = 0; i < rangeOrSel.rangeCount; i++)
            out += rangeOrSel.getRangeAt(i).cloneContents().textContent ?? "";
        return out;
    }
    return rangeOrSel.cloneContents().textContent ?? "";
}

export function anchorAfterFocus(
    sel: Pick<
        Selection,
        "anchorNode" | "anchorOffset" | "focusNode" | "focusOffset"
    >,
): boolean {
    const { anchorNode, anchorOffset, focusNode, focusOffset } = sel;
    if (!anchorNode || !focusNode) return false;
    if (anchorNode === focusNode) return anchorOffset > focusOffset;
    const pos = anchorNode.compareDocumentPosition(focusNode);
    if (pos & Node.DOCUMENT_POSITION_PRECEDING) return true;
    if (pos & Node.DOCUMENT_POSITION_FOLLOWING) return false;
    const doc = anchorNode.ownerDocument!;
    const r = doc.createRange();
    try {
        r.setStart(focusNode, focusOffset);
        r.setEnd(anchorNode, anchorOffset);
        return r.collapsed;
    } catch {
        return false;
    } finally {
        r.detach();
    }
}

export function coveredChunksAcross(
    sel: SelLike,
    bodies: readonly Element[],
): string[] {
    if (!sel || sel.rangeCount === 0) return [];
    const range = sel.getRangeAt(0);
    const seen = new Set<string>();
    const out: string[] = [];
    for (const b of bodies)
        for (const k of makeChunkResolver(b)(range))
            if (!seen.has(k)) {
                seen.add(k);
                out.push(k);
            }
    return out;
}

export function collapseSelection(doc?: Document | null): void {
    const d = doc ?? (typeof document !== "undefined" ? document : null);
    const sel = d?.getSelection?.() ?? d?.defaultView?.getSelection?.() ?? null;
    sel?.removeAllRanges();
}

export function hasLiveSelection(doc?: Document | null): boolean {
    const d = doc ?? (typeof document !== "undefined" ? document : null);
    const sel = d?.getSelection?.() ?? d?.defaultView?.getSelection?.() ?? null;
    return !!sel && !sel.isCollapsed && sel.toString().length > 0;
}

// ================================================================ hitctx

export type PaneView = "dom" | "html" | "pdf" | "unknown";
export type PaneSide = "en" | "zh";

export interface HitSel {
    text: string;
    trimmed: string;
    arxivId: string | null;
    inChunk: boolean;
    singleChunk: boolean;
    chunks: string[];
    range: Range | null;
}

export interface HitCite {
    targetKind: CiteKind;
    targetExists: boolean;
    bibkey: string | null;
    entryText: string | null;
    cardFillable: boolean;
    arxivId: string | null;
    doi: string | null;
    targetId: string | null;
    targetEl: Element | null;
    anchorEl: Element | null;
}

export interface HitMath {
    tex: string | null;
    mathml: string | null;
    el: Element | null;
}

export interface HitSent {
    sid: string | null;
    bead: string | null;
}

export interface HitChunk {
    key: string | null;
    intSeq: number | null;
    kind: CiteKind;
    el: Element | null;
    counterpartAvail: boolean;
    pending: boolean;
    hasText: boolean;
    hasEn: boolean;
    hasZh: boolean;
    zhUntranslated: boolean;
    hasNontext: boolean;
    hasPh: boolean;
}

export interface Caps {
    findInPane: boolean;
    assist: boolean;
    retx: boolean;
    discover: boolean;
    navBack: boolean;
    navFwd: boolean;
    linkScheme: boolean;
}

export interface HitCtx {
    sel: HitSel;
    cite: HitCite;
    math: HitMath;
    sent: HitSent;
    chunk: HitChunk;
    view: PaneView;
    paneSide: PaneSide | null;
    caps: Caps;
    target: Element | null;
}

export interface CiteLookup {
    lookup(
        keyOrDest: string,
    ): { text?: string; arxivId?: string; doi?: string } | undefined;
}

export interface HitDeps {
    view?: PaneView;
    bodies?: readonly Element[];
    seqOf?: ReadonlyMap<string, number> | ((key: string) => number | null);
    seqIndex?: SeqIndex;
    pdfPos?: Pos | null;
    pending?: ReadonlySet<number>;
    chunkText?(key: string, lang: PaneSide): string | null;
    zhUntranslated?(key: string): boolean;
    citeIndex?: CiteLookup;
    currentArxivId?: string | null;
    dests?: ReadonlySet<string>;
    normalizePdfText?(text: string): string;
    caps?: Partial<Caps>;
}

const normSide = (raw: string | null): PaneSide | null =>
    raw === "original" || raw === "en"
        ? "en"
        : raw === "translated" || raw === "zh"
          ? "zh"
          : null;

export const MATH_SEL = "math, .katex, mjx-container";
const CITE_SEL =
    "a.cite-ref, .ltx_cite, a.ltx_ref[href^='#'], a[href^='#bib.'], a[href^='#cite.'], section.linkAnnotation a[href^='#']";
const NONTEXT_SEL = "table, math, img, svg, figure, video, canvas, iframe";

function texOf(mathEl: Element): string | null {
    const alt = mathEl.getAttribute("alttext");
    if (alt) return alt;
    const ann = mathEl.querySelector(
        "annotation[encoding='application/x-tex']",
    );
    return ann?.textContent?.trim() || null;
}

function mathmlOf(mathEl: Element): string | null {
    const m =
        mathEl.tagName === "math" || mathEl.tagName === "MATH"
            ? mathEl
            : (mathEl.querySelector("math") ?? null);
    return m ? m.outerHTML : null;
}

interface CiteAnchor {
    a: Element;
    targetId: string | null;
    bibkey: string | null;
    keys: string[];
}

function citeAnchorOf(target: Element | null): CiteAnchor | null {
    if (!target) return null;
    const hit = target.closest(CITE_SEL);
    if (!hit) return null;
    if (hit.matches("a.cite-ref")) {
        const keys = (hit.getAttribute("data-key") ?? "")
            .split(",")
            .map((k) => k.trim())
            .filter(Boolean);
        return {
            a: hit,
            targetId: keys[0] ?? null,
            bibkey: keys[0] ?? null,
            keys,
        };
    }
    const a = hit.matches("a[href^='#']")
        ? hit
        : hit.querySelector("a[href^='#']");
    if (!a) return null;
    const href = a.getAttribute("href") ?? "";
    if (!href.startsWith("#")) return null;
    let frag = href.slice(1);
    try {
        frag = decodeURIComponent(frag);
    } catch {
        /* keep raw */
    }
    return {
        a,
        targetId: frag,
        bibkey: frag.startsWith("cite.") ? frag.slice(5) : frag,
        keys: [frag],
    };
}

function byId(scope: Element | Document, id: string): Element | null {
    const sel = `[id="${id.replace(/(["\\])/g, "\\$1")}"]`;
    try {
        const hit = scope.querySelector(sel);
        if (hit) return hit;
    } catch {
        /* fallback */
    }
    for (const e of scope.querySelectorAll("[id]")) if (e.id === id) return e;
    return null;
}

const endpointInChunk = (n: Node): boolean => {
    const el = n.nodeType === 3 ? n.parentElement : (n as Element);
    return (
        el?.closest?.("[data-chunk], span.markedContent[id]") != null ||
        (el?.querySelectorAll?.("[data-chunk]").length ?? 0) > 0
    );
};

/** 单页只访问当前文本层。跨页按文档顺序访问选区覆盖的已挂载层。 */
function selectedPdfLayers(pane: Element, range: Range): Element[] {
    const node = range.commonAncestorContainer;
    const el = node.nodeType === 1 ? (node as Element) : node.parentElement;
    const layer = el?.closest(".textLayer");
    if (layer) return [layer];
    return [...pane.querySelectorAll(".textLayer")].filter((layer) =>
        range.intersectsNode(layer),
    );
}

export function snapshotHit(
    target: Element | null,
    sel?: Pick<Selection, "rangeCount" | "getRangeAt"> | null,
    deps: HitDeps = {},
): HitCtx {
    const doc = target?.ownerDocument ?? deps.bodies?.[0]?.ownerDocument;
    const liveSel =
        sel === undefined
            ? ((doc?.defaultView ?? doc)?.getSelection?.() ?? null)
            : sel;

    const pane = target?.closest(".pane") ?? null;
    const paneSide = normSide(pane?.getAttribute("data-side") ?? null);
    const view: PaneView =
        deps.view ??
        (pane?.classList.contains("pane-dom")
            ? "dom"
            : pane?.classList.contains("pane-html")
              ? "html"
              : pane?.classList.contains("pane-pdf")
                ? "pdf"
                : "unknown");

    const bodies =
        deps.bodies ??
        ([
            target?.closest(".pane-html-body, .textLayer, .pane-body") ??
                pane ??
                null,
        ].filter(Boolean) as Element[]);
    const pdfPane = view === "pdf" ? pane : null;
    let range = liveSel?.rangeCount ? liveSel.getRangeAt(0) : null;
    if (
        pdfPane &&
        range &&
        (range.collapsed || !pdfPane.contains(range.commonAncestorContainer))
    ) {
        range = null;
    }
    const chunks: string[] = [];
    let selText = "";
    if (range) {
        const selectedBodies = pdfPane
            ? selectedPdfLayers(pdfPane, range)
            : bodies;
        // 浏览器从布局生成的换行在 cloneContents().textContent 中会丢失。
        const native =
            pdfPane && selectedBodies.length ? doc?.getSelection() : null;
        if (native && native === liveSel && native.rangeCount === 1) {
            const text = native.toString();
            selText = deps.normalizePdfText?.(text) ?? text;
        } else {
            selText = selectionCopyText(range);
        }
        const seen = new Set<string>();
        for (const b of selectedBodies) {
            const spec = b.classList.contains("textLayer")
                ? MARKED_SPEC
                : undefined;
            for (const k of makeChunkResolver(b, undefined, spec)(range)) {
                if (!seen.has(k)) {
                    seen.add(k);
                    chunks.push(k);
                }
            }
        }
    }
    const inChunk =
        chunks.length > 0 &&
        !!range &&
        endpointInChunk(range.startContainer) &&
        endpointInChunk(range.endContainer);

    const ca = citeAnchorOf(target);
    let targetEl: Element | null = null;
    let targetExists = false;
    if (ca?.targetId) {
        const scope =
            ca.a.closest(".pane")?.querySelector(".pane-html-body") ??
            ca.a.closest(".pane") ??
            ca.a.closest(".pane-html-body, .textLayer, .pane-body") ??
            bodies[0] ??
            ca.a.ownerDocument;
        targetEl = byId(scope, ca.targetId);
        if (!targetEl) {
            const q = ca.targetId.replace(/(["\\])/g, "\\$1");
            try {
                targetEl =
                    scope.querySelector?.(`[data-bib-key="${q}"]`) ?? null;
            } catch {
                targetEl = null;
            }
        }
        if (targetEl) targetExists = true;
        else if (deps.dests?.has(ca.targetId)) targetExists = true;
    }
    const targetKind: CiteKind = !ca
        ? null
        : targetEl
          ? targetEl.matches?.(".bib-anchor,[data-bib-key]")
              ? "bib"
              : classifyLtxEl(targetEl)
          : ca.targetId
            ? classifyDestName(ca.targetId)
            : "other";
    const citeIndexHit = (() => {
        if (!ca?.bibkey || !deps.citeIndex) return undefined;
        return (
            deps.citeIndex.lookup(ca.bibkey) ??
            deps.citeIndex.lookup(ca.bibkey.replace(/^bib\./, "")) ??
            deps.citeIndex.lookup(`cite.${ca.bibkey}`)
        );
    })();
    const bareAnchor = !!targetEl?.matches?.(".bib-anchor,[data-bib-key]");
    const entryText =
        targetEl && targetKind === "bib" && !bareAnchor
            ? targetEl.textContent?.replace(/\s+/g, " ").trim() || null
            : (citeIndexHit?.text ??
              (bareAnchor
                  ? targetEl?.textContent?.replace(/\s+/g, " ").trim() || null
                  : null));
    const ids = extractRefIds(entryText ?? "");
    const cite: HitCite = {
        targetKind,
        targetExists,
        bibkey: ca?.bibkey ?? null,
        entryText,
        cardFillable:
            targetKind === "bib" &&
            !!ca?.bibkey &&
            (entryText != null || citeIndexHit != null),
        arxivId: citeIndexHit?.arxivId ?? ids.arxivId ?? null,
        doi: citeIndexHit?.doi ?? ids.doi ?? null,
        targetId: ca?.targetId ?? null,
        targetEl,
        anchorEl: ca?.a ?? null,
    };

    const mathEl = target?.closest(MATH_SEL) ?? null;
    const math: HitMath = {
        tex: mathEl ? texOf(mathEl) : null,
        mathml: mathEl ? mathmlOf(mathEl) : null,
        el: mathEl,
    };

    const sentEl =
        target?.closest?.("span.ens[data-sid], span.zhs[data-sid]") ??
        target?.closest?.("[data-sid]") ??
        null;
    const sent: HitSent = {
        sid: sentEl?.getAttribute("data-sid") ?? null,
        bead: sentEl?.getAttribute("data-bead") ?? null,
    };

    const chunkEl =
        view === "pdf"
            ? (target?.closest(MARKED_SPEC.selector) ?? null)
            : (target?.closest("[data-chunk]") ?? null);
    const pdfPosAt = (
        node: Node | null | undefined,
        x?: number,
        y?: number,
    ): Pos | null => {
        const el = node
            ? node.nodeType === 1
                ? (node as Element)
                : node.parentElement
            : null;
        const pg = el?.closest<HTMLElement>("[data-page-number]");
        if (!pg) return null;
        const page = Number(pg.getAttribute("data-page-number"));
        if (!Number.isFinite(page) || page < 1) return null;
        const pr = pg.getBoundingClientRect();
        if (!(pr.height > 0)) return { page, fraction: 0 };
        let cx: number;
        let cy: number;
        if (x != null && y != null) {
            cx = x;
            cy = y;
        } else {
            const tr = el?.getBoundingClientRect();
            if (!tr) return { page, fraction: 0 };
            cx = tr.left + tr.width / 2;
            cy = tr.top + tr.height / 2;
        }
        return {
            page,
            fraction: Math.min(Math.max((cy - pr.top) / pr.height, 0), 1),
            x:
                pr.width > 0
                    ? Math.min(Math.max((cx - pr.left) / pr.width, 0), 1)
                    : 0,
        };
    };
    const pdfPosOfTarget = (): Pos | null => deps.pdfPos ?? pdfPosAt(target);
    const pdfSeq = (() => {
        if (view !== "pdf") return null;
        const marked = chunkEl ? seqOfMarkedSpan(chunkEl) : null;
        if (marked != null) return marked;
        if (!deps.seqIndex) return null;
        const pos = pdfPosOfTarget();
        return pos ? containingSeqIn(deps.seqIndex, pos) : null;
    })();
    const chunkKey =
        view === "pdf"
            ? pdfSeq != null
                ? String(pdfSeq)
                : null
            : (chunkEl?.getAttribute("data-chunk") ?? null);
    const intSeq = (() => {
        if (view === "pdf") return pdfSeq;
        if (chunkKey == null) return null;
        if (/^\d+$/.test(chunkKey)) return Number(chunkKey);
        const m = deps.seqOf;
        if (!m) return null;
        return typeof m === "function"
            ? m(chunkKey)
            : (m.get(chunkKey) ?? null);
    })();
    const hasText = !!chunkEl?.textContent?.trim();
    const ownText = hasText ? (chunkEl?.textContent ?? "") : null;
    const otherSide: PaneSide = paneSide === "zh" ? "en" : "zh";
    const enText =
        paneSide === "en"
            ? ownText
            : (chunkKey != null && deps.chunkText?.(chunkKey, "en")) || null;
    const zhText =
        paneSide === "zh"
            ? ownText
            : (chunkKey != null && deps.chunkText?.(chunkKey, "zh")) || null;
    const chunk: HitChunk = {
        key: chunkKey,
        intSeq,
        kind: chunkEl
            ? view === "html"
                ? "section"
                : classifyLtxEl(chunkEl)
            : null,
        el: chunkEl,
        counterpartAvail:
            chunkKey != null &&
            deps.chunkText != null &&
            deps.chunkText(chunkKey, otherSide) != null,
        pending: intSeq != null && (deps.pending?.has(intSeq) ?? false),
        hasText,
        hasEn: enText != null && enText.trim() !== "",
        hasZh: zhText != null && zhText.trim() !== "",
        zhUntranslated:
            (paneSide === "zh" && !!chunkEl?.querySelector(".chunk-badge")) ||
            (chunkKey != null && (deps.zhUntranslated?.(chunkKey) ?? false)),
        hasNontext: !!chunkEl?.querySelector(NONTEXT_SEL),
        hasPh: !!chunkEl?.querySelector("[data-ph]"),
    };

    const caps: Caps = {
        findInPane: false,
        assist: false,
        retx: false,
        discover: false,
        navBack: false,
        navFwd: false,
        linkScheme: false,
        ...deps.caps,
    };

    const selTrimmed = selText.trim();
    const rawSelArxiv = selTrimmed ? extractArxivId(selTrimmed) : null;
    const selArxivId =
        rawSelArxiv && !isSameArxiv(rawSelArxiv, deps.currentArxivId)
            ? rawSelArxiv
            : null;

    const isPdfSingleChunk = (): boolean => {
        if (view !== "pdf" || chunks.length !== 0 || intSeq == null) {
            return false;
        }
        if (
            !range ||
            !deps.seqIndex ||
            typeof range.getClientRects !== "function"
        ) {
            return true;
        }
        const rects = [...range.getClientRects()].filter(
            (r) => r.width > 0 && r.height > 0,
        );
        if (!rects.length) return true;
        const first = rects[0]!;
        const last = rects[rects.length - 1]!;
        const sPos = pdfPosAt(
            range.startContainer,
            first.left,
            first.top + first.height / 2,
        );
        const ePos = pdfPosAt(
            range.endContainer,
            last.right,
            last.top + last.height / 2,
        );
        const sSeq = sPos ? containingSeqIn(deps.seqIndex, sPos) : null;
        const eSeq = ePos ? containingSeqIn(deps.seqIndex, ePos) : null;
        if (sSeq != null && eSeq != null) return sSeq === eSeq;
        return (
            (sSeq == null || sSeq === intSeq) &&
            (eSeq == null || eSeq === intSeq)
        );
    };

    return {
        sel: {
            text: selText,
            trimmed: selTrimmed,
            arxivId: selArxivId,
            inChunk,
            singleChunk: chunks.length === 1 || isPdfSingleChunk(),
            chunks,
            range,
        },
        cite,
        math,
        sent,
        chunk,
        view,
        paneSide,
        caps,
        target,
    };
}

export function flattenCtx(hit: HitCtx): Ctx {
    return {
        "sel.text": hit.sel.trimmed,
        "sel.arxivId": hit.sel.arxivId,
        "sel.inChunk": hit.sel.inChunk,
        "sel.singleChunk": hit.sel.singleChunk,
        "sel.chunks": hit.sel.chunks.length > 0,
        "cite.targetKind": hit.cite.targetKind,
        "cite.targetExists": hit.cite.targetExists,
        "cite.bibkey": hit.cite.bibkey,
        "cite.entryText": hit.cite.entryText,
        "cite.cardFillable": hit.cite.cardFillable,
        "cite.arxivId": hit.cite.arxivId,
        "cite.doi": hit.cite.doi,
        "math.tex": hit.math.tex,
        "math.mathml": hit.math.mathml,
        "sent.sid": hit.sent?.sid ?? null,
        "sent.bead": hit.sent?.bead ?? null,
        "chunk.seq": hit.chunk.key,
        "chunk.intSeq": hit.chunk.intSeq !== null,
        "chunk.kind": hit.chunk.kind,
        "chunk.counterpartAvail": hit.chunk.counterpartAvail,
        "chunk.pending": hit.chunk.pending,
        "chunk.hasEn": hit.chunk.hasEn,
        "chunk.hasZh": hit.chunk.hasZh,
        "chunk.zhUntranslated": hit.chunk.zhUntranslated,
        "chunk.hasNontext": hit.chunk.hasNontext,
        "chunk.hasPh": hit.chunk.hasPh,
        view: hit.view,
        paneSide: hit.paneSide,
        "caps.findInPane": hit.caps.findInPane,
        "caps.assist": hit.caps.assist,
        "caps.retx": hit.caps.retx,
        "caps.discover": hit.caps.discover,
        "caps.navBack": hit.caps.navBack,
        "caps.navFwd": hit.caps.navFwd,
        "caps.linkScheme": hit.caps.linkScheme,
    };
}

export const CTX_KEYS: readonly string[] = [
    "sel.text",
    "sel.arxivId",
    "sel.inChunk",
    "sel.singleChunk",
    "sel.chunks",
    "cite.targetKind",
    "cite.targetExists",
    "cite.bibkey",
    "cite.entryText",
    "cite.cardFillable",
    "cite.arxivId",
    "cite.doi",
    "math.tex",
    "math.mathml",
    "sent.sid",
    "sent.bead",
    "chunk.seq",
    "chunk.intSeq",
    "chunk.kind",
    "chunk.counterpartAvail",
    "chunk.pending",
    "chunk.hasEn",
    "chunk.hasZh",
    "chunk.zhUntranslated",
    "chunk.hasNontext",
    "chunk.hasPh",
    "view",
    "paneSide",
    "caps.findInPane",
    "caps.assist",
    "caps.retx",
    "caps.discover",
    "caps.navBack",
    "caps.navFwd",
    "caps.linkScheme",
];
