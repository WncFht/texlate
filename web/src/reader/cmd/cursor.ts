// cursor —— 键盘句游标模态、DOM 哨兵分句与 PDF 句游标宿主。
// DOM/HTML 复用 align/sentSeg.ts（哨兵属性为 data-csid，避免与 sentAlign 的 data-sid 冲突）；
// PDF 经 PdfSentProvider 共享叠加层几何并复用同一套键盘模态。

import type { DualChunk } from "../../api/client";
import { splitSentences, type SaSide } from "../align/sentSeg";
import { other, type DocId, type Pos } from "../logic/alignment";
import { isPromise } from "../logic/paneUtils";
import type {
    OverlaySide,
    PdfSentOverlay,
    SentMapIndex,
} from "../pdf/pdfSentOverlay";
import type { PdfDestIndex } from "../pdf/pdfDestIndex";
import {
    beadTextOf,
    createPdfSentProvider,
    createSentmapCursorSource,
    createTlxsCursorSource,
    type PdfSentCursorSource,
} from "../pdf/pdfSentProvider";
import { toast } from "../../stores/toastStore";
import { fmt, t } from "../../i18n";

export { beadTextOf };

export type SegSide = SaSide;

const SKIP_TAGS = new Set([
    "MATH",
    "ANNOTATION",
    "SCRIPT",
    "STYLE",
    "NOSCRIPT",
    "TEMPLATE",
    "TEXTAREA",
    "SELECT",
    "IFRAME",
    "OBJECT",
    "SVG",
    "HEAD",
]);
const SKIP_SEL = [...SKIP_TAGS].join(",").toLowerCase();
const INPUT_RE = /^(INPUT|TEXTAREA|SELECT)$/;

export interface SentMark {
    /** `${seq}:${k}`（DOM 属性为 data-csid，避免与 sentinject 的 data-sid 冲突） */
    sid: string;
    marker: HTMLElement;
    block: Element;
    chunkEl: Element;
    chunkIdx: number;
}

function textNodes(block: Element): Text[] {
    const out: Text[] = [];
    const walk = (el: Element) => {
        for (const n of el.childNodes) {
            if (n.nodeType === 3) {
                if (n.nodeValue && n.nodeValue.trim()) out.push(n as Text);
            } else if (n.nodeType === 1) {
                const e = n as Element;
                if (!SKIP_TAGS.has(e.tagName.toUpperCase())) walk(e);
            }
        }
    };
    walk(block);
    return out;
}

/** 在 block 内逐句插入 <i class="sb" data-csid="${seq}:${k}">（统一走 align/sentSeg.ts 分句）。 */
export function segmentBlock(
    block: Element,
    seq: string | number,
    side: SegSide = "en",
): SentMark[] {
    const doc = block.ownerDocument!;
    const nodes = textNodes(block);
    if (!nodes.length) return [];

    let stream = "";
    const spans: { node: Text; g0: number; g1: number }[] = [];
    for (const n of nodes) {
        spans.push({
            node: n,
            g0: stream.length,
            g1: stream.length + n.nodeValue!.length,
        });
        stream += n.nodeValue;
    }

    const sentSpans = splitSentences(stream, side);
    if (!sentSpans.length) return [];

    const cutSet = new Set<number>();
    for (const [s] of sentSpans) cutSet.add(s);
    const locate = (g: number) => {
        for (const s of spans)
            if (g >= s.g0 && g <= s.g1) return { node: s.node, off: g - s.g0 };
        return null;
    };

    const sideName = block.closest(".pane")?.getAttribute("data-side") ?? "d";
    const sorted = [...cutSet].sort((a, b) => b - a);
    const marks: SentMark[] = [];
    let k = sorted.length;
    for (const g of sorted) {
        k--;
        const at = locate(g);
        if (!at) continue;
        const m = doc.createElement("i");
        m.className = "sb";
        const csid = `${seq}:${k}`;
        m.dataset.csid = csid;
        m.id = `sb-${sideName}-${seq}-${k}`;
        m.tabIndex = -1;
        m.setAttribute("role", "mark");
        m.setAttribute("aria-label", `sentence ${k + 1}`);
        const parent = at.node.parentNode!;
        if (at.off === 0) {
            parent.insertBefore(m, at.node);
        } else if (at.off >= at.node.nodeValue!.length) {
            parent.insertBefore(m, at.node.nextSibling);
        } else {
            at.node.splitText(at.off);
            parent.insertBefore(m, at.node.nextSibling);
        }
        marks.push({
            sid: csid,
            marker: m,
            block,
            chunkEl: block,
            chunkIdx: -1,
        });
    }
    marks.reverse();
    return marks;
}

export function segmentDoc(
    root: Element | Document,
    side: SegSide = "en",
): SentMark[] {
    const blocks = [
        ...(root as Element).querySelectorAll<Element>("[data-chunk]"),
    ];
    const out: SentMark[] = [];
    let ci = 0;
    for (const b of blocks) {
        const seq = b.getAttribute("data-chunk") ?? String(ci);
        for (const m of segmentBlock(b, seq, side)) {
            m.chunkEl = b;
            m.chunkIdx = ci;
            out.push(m);
        }
        ci++;
    }
    return out;
}

export function sentenceRange(
    doc: Document,
    all: SentMark[],
    idx: number,
): Range {
    const m = all[idx]!;
    const range = doc.createRange();
    range.setStartAfter(m.marker);
    const next = idx + 1 < all.length ? all[idx + 1]! : null;
    if (next && next.chunkEl === m.chunkEl) {
        range.setEndBefore(next.marker);
    } else {
        range.setEndAfter(m.chunkEl.lastChild ?? m.chunkEl);
    }
    return range;
}

export function sentenceText(
    doc: Document,
    all: SentMark[],
    idx: number,
): string {
    const r = sentenceRange(doc, all, idx);
    const frag = r.cloneContents();
    for (const el of frag.querySelectorAll(SKIP_SEL)) el.remove();
    const txt = frag.textContent ?? "";
    r.detach();
    return txt.replace(/^\s+/, "").replace(/\s+$/, "");
}

// ---------------------------------------------------------------- 游标模态

export interface CursorHooks {
    act?(kind: string, detail?: unknown): void;
    timing?(ms: number): void;
}

export interface CursorDeps {
    pane: HTMLElement;
    body: Element;
    sents: SentMark[];
    otherSents?: SentMark[];
    live?: HTMLElement | null;
    hooks?: CursorHooks;
    variant?: "roving" | "ad";
    doc?: Document;
    /** 捕获期挂点与浮层让路判定（缺省自动挂 document bubble） */
    capture?: boolean;
    suppressed?(): boolean;
    /** 视觉反馈回调（未传时仅走 aria-live say） */
    onNotify?(kind: "info" | "ok" | "err", msg: string): void;
}

export interface CursorState {
    mode: "idle" | "cursor" | "selected";
    cur: number;
    payload: { text: string; side: string | null } | null;
    selected: number;
}

export interface Cursor {
    state: CursorState;
    onKey(e: KeyboardEvent): string | null;
    enter(): void;
    exit(refocus?: boolean): void;
    dispose(): void;
}

interface CursorBackend {
    readonly count: number;
    readonly pane: HTMLElement;
    readonly body: Element;
    readonly doc: Document;
    readonly side: string | null;
    readonly variant: "roving" | "ad";
    readonly capture: boolean;
    readonly live: HTMLElement | null;
    readonly hooks?: CursorHooks;
    suppressed?(): boolean;
    onNotify?(kind: "info" | "ok" | "err", msg: string): void;
    chunkKeyOf(idx: number): number;
    textOf(idx: number): string;
    otherTextOf(idx: number): { text: string; side: string | null } | null;
    firstVisible(): number;
    paint(idx: number, selected: boolean): void;
    scrollTo(idx: number): void;
    /** 切换选定态；返回 true 表示进入 selected，false 表示退出 selected */
    toggleSelect(idx: number): boolean;
    clearHighlight(): void;
}

const paneSideAttr = (el: HTMLElement): string | null =>
    el.getAttribute("data-side") ??
    el.closest(".pane")?.getAttribute("data-side") ??
    null;

function createCursorModal(backend: CursorBackend): Cursor {
    const { count, pane, body, doc, side, variant, capture, live, hooks } =
        backend;

    const state: CursorState = {
        mode: "idle",
        cur: -1,
        payload: null,
        selected: -1,
    };

    const say = (msg: string) => {
        if (live) {
            live.textContent = "";
            live.textContent = msg;
        }
        hooks?.act?.("say", { msg });
    };

    // 惰性按块收集首句索引，仅首次按 h/l/[/] 时构建（支持稀疏 seq 且 O(1) 跳转）
    let chunkStarts: number[] | null = null;
    let chunkPos: Map<number, number> | null = null;
    const ensureChunkIndex = () => {
        if (chunkStarts && chunkPos) return;
        chunkStarts = [];
        chunkPos = new Map<number, number>();
        for (let i = 0; i < count; i++) {
            const ck = backend.chunkKeyOf(i);
            if (!chunkPos.has(ck)) {
                chunkPos.set(ck, chunkStarts.length);
                chunkStarts.push(i);
            }
        }
    };

    const place = (idx: number, announce = true) => {
        if (!count) return;
        state.cur = Math.max(0, Math.min(count - 1, idx));
        backend.paint(state.cur, state.selected === state.cur);
        const t0 = performance.now();
        backend.scrollTo(state.cur);
        hooks?.timing?.(performance.now() - t0);
        const text = backend.textOf(state.cur);
        if (announce) {
            say(
                text
                    ? `S${state.cur + 1}/${count}: ${text.slice(0, 80)}`
                    : `S${state.cur + 1}/${count}`,
            );
        }
        state.payload = { text, side };
    };

    const enter = () => {
        if (state.mode !== "idle" || !count) return;
        state.mode = "cursor";
        pane.classList.add("cursor-on");
        const at = state.cur >= 0 ? state.cur : backend.firstVisible();
        place(at);
        hooks?.act?.("mode", { mode: "cursor", at: state.cur });
    };

    const exit = (refocus = true) => {
        state.mode = "idle";
        state.selected = -1;
        pane.classList.remove("cursor-on");
        backend.clearHighlight();
        if (refocus && variant === "roving") pane.focus();
        hooks?.act?.("mode", { mode: "idle" });
    };

    const jumpChunk = (d: number) => {
        if (!count) return;
        ensureChunkIndex();
        const ci = chunkPos!.get(backend.chunkKeyOf(state.cur)) ?? 0;
        const nextCi = ci + d;
        if (nextCi < 0) return place(0);
        if (nextCi >= chunkStarts!.length) return place(count - 1);
        return place(chunkStarts![nextCi]!);
    };

    const select = () => {
        if (state.selected === state.cur) {
            backend.toggleSelect(state.cur);
            state.selected = -1;
            state.mode = "cursor";
            backend.paint(state.cur, false);
            say("deselected");
            return;
        }
        backend.toggleSelect(state.cur);
        state.selected = state.cur;
        state.mode = "selected";
        backend.paint(state.cur, true);
        const text = backend.textOf(state.cur);
        state.payload = { text, side };
        say(`selected: ${text.slice(0, 80)}`);
        hooks?.act?.("select", { idx: state.cur });
    };

    const translate = () => {
        const hit = backend.otherTextOf(state.cur);
        if (!hit) {
            say("no aligned sentence");
            backend.onNotify?.("info", t.reader.cursorNoAligned);
            return;
        }
        state.payload = hit;
        say(`translation: ${hit.text.slice(0, 80)}`);
        backend.onNotify?.(
            "info",
            hit.text.length > 140 ? `${hit.text.slice(0, 140)}…` : hit.text,
        );
        hooks?.act?.("translate", { idx: state.cur, len: hit.text.length });
    };

    const copy = async () => {
        const p = state.payload ?? {
            text: backend.textOf(state.cur),
            side,
        };
        let ok = true;
        try {
            await navigator.clipboard.writeText(p.text);
        } catch {
            ok = false;
        }
        say(`copied ${p.side}: ${p.text.slice(0, 60)}`);
        if (ok) {
            backend.onNotify?.(
                "ok",
                fmt(t.reader.copyLatex.copiedChars, { n: p.text.length }),
            );
        } else {
            backend.onNotify?.("err", t.reader.copyLatex.failed);
        }
        hooks?.act?.("copy", { side: p.side, len: p.text.length, ok });
    };

    const onKey = (e: KeyboardEvent): string | null => {
        const t0 = performance.now();
        if (state.mode !== "idle" && backend.suppressed?.()) return null;
        const tgt = e.target as Element | null;
        const inInput =
            !!tgt &&
            (INPUT_RE.test(tgt.tagName) ||
                (tgt as HTMLElement).isContentEditable === true);
        if (state.mode === "idle") {
            if (
                !inInput &&
                (e.key === "v" || e.key === "V") &&
                !e.ctrlKey &&
                !e.metaKey &&
                !e.altKey &&
                (tgt === pane || body.contains(tgt))
            ) {
                e.preventDefault();
                enter();
                hooks?.timing?.(performance.now() - t0);
                return "handled";
            }
            return null;
        }
        if (e.key === "Tab") {
            exit(false);
            return "exit-tab";
        }
        if (inInput) {
            exit(false);
            return null;
        }
        const k = e.key;
        let acted = true;
        if ((e.ctrlKey || e.metaKey) && k.toLowerCase() === "c") {
            void copy();
        } else if (e.ctrlKey || e.metaKey || e.altKey) {
            return null;
        } else {
            switch (k) {
                case "j":
                case "ArrowDown":
                    place(state.cur + 1);
                    break;
                case "k":
                case "ArrowUp":
                    place(state.cur - 1);
                    break;
                case "]":
                case "l":
                    jumpChunk(+1);
                    break;
                case "[":
                case "h":
                    jumpChunk(-1);
                    break;
                case "Home":
                    place(0);
                    break;
                case "End":
                    place(count - 1);
                    break;
                case "Enter":
                    select();
                    break;
                case "t":
                    translate();
                    break;
                case "c":
                case "y":
                    void copy();
                    break;
                case "Escape":
                    exit(true);
                    say("cursor off");
                    break;
                default:
                    acted = false;
            }
        }
        if (acted) {
            e.preventDefault();
            e.stopImmediatePropagation();
        }
        hooks?.timing?.(performance.now() - t0);
        return acted ? "handled" : null;
    };

    doc.addEventListener("keydown", onKey, capture);
    return {
        state,
        onKey,
        enter,
        exit,
        dispose: () => doc.removeEventListener("keydown", onKey, capture),
    };
}

export function makeCursor(deps: CursorDeps): Cursor {
    const {
        pane,
        body,
        otherSents = [],
        sents,
        live = null,
        hooks,
        variant = "roving",
    } = deps;
    const doc = deps.doc ?? pane.ownerDocument!;

    const rangeOf = (idx: number): Range => {
        const m = sents[idx]!;
        const r = doc.createRange();
        r.setStartAfter(m.marker);
        const nx = sents[idx + 1];
        if (nx && nx.chunkEl === m.chunkEl) r.setEndBefore(nx.marker);
        else r.setEndAfter(m.chunkEl.lastChild ?? m.chunkEl);
        return r;
    };
    const textOf = (idx: number): string =>
        rangeOf(idx)
            .toString()
            .replace(/^\s+|\s+$/g, "");

    let selectedIdx = -1;
    let prevCurIdx = -1;
    let prevSelIdx = -1;

    const clearPainted = () => {
        if (prevCurIdx >= 0) {
            const prev = sents[prevCurIdx]?.marker;
            if (prev) {
                prev.classList.remove("cur", "sel");
                if (variant === "ad") prev.removeAttribute("aria-selected");
            }
        }
        if (prevSelIdx >= 0 && prevSelIdx !== prevCurIdx) {
            sents[prevSelIdx]?.marker.classList.remove("sel");
        }
        prevCurIdx = -1;
        prevSelIdx = -1;
    };

    return createCursorModal({
        count: sents.length,
        pane,
        body,
        doc,
        side: paneSideAttr(pane),
        variant,
        capture: !!deps.capture,
        live,
        hooks,
        suppressed: deps.suppressed,
        onNotify: deps.onNotify,
        chunkKeyOf: (idx) => sents[idx]!.chunkIdx,
        textOf,
        otherTextOf: (idx) => {
            const m = sents[idx];
            if (!m) return null;
            const oi = otherSents.findIndex((s) => s.sid === m.sid);
            if (oi < 0) return null;
            const hit = otherSents[oi]!;
            const r = doc.createRange();
            r.setStartAfter(hit.marker);
            const nx = otherSents[oi + 1];
            if (nx && nx.chunkEl === hit.chunkEl) r.setEndBefore(nx.marker);
            else r.setEndAfter(hit.chunkEl.lastChild ?? hit.chunkEl);
            const alt = r.toString().replace(/^\s+|\s+$/g, "");
            r.detach();
            return {
                text: alt,
                side:
                    hit.marker.closest(".pane")?.getAttribute("data-side") ??
                    null,
            };
        },
        firstVisible: () => {
            const top = pane.getBoundingClientRect().top;
            for (let i = 0; i < sents.length; i++) {
                if (sents[i]!.marker.getBoundingClientRect().bottom >= top)
                    return i;
            }
            return 0;
        },
        paint: (idx, selected) => {
            clearPainted();
            const m = sents[idx];
            if (!m) return;
            m.marker.classList.add("cur");
            if (selected) m.marker.classList.add("sel");
            prevCurIdx = idx;
            prevSelIdx = selected ? idx : -1;
            if (variant === "ad") {
                pane.setAttribute("aria-activedescendant", m.marker.id);
                m.marker.setAttribute("aria-selected", "true");
            }
        },
        scrollTo: (idx) => {
            const m = sents[idx]!;
            if (variant === "roving") {
                m.marker.focus({ preventScroll: false });
            } else {
                m.marker.scrollIntoView({ block: "nearest" });
            }
        },
        toggleSelect: (idx) => {
            const sel = doc.getSelection?.();
            if (selectedIdx === idx) {
                sel?.removeAllRanges();
                selectedIdx = -1;
                return false;
            }
            const r = rangeOf(idx);
            sel?.setBaseAndExtent(
                r.startContainer,
                r.startOffset,
                r.endContainer,
                r.endOffset,
            );
            r.detach();
            selectedIdx = idx;
            return true;
        },
        clearHighlight: () => {
            selectedIdx = -1;
            clearPainted();
            doc.getSelection?.()?.removeAllRanges();
            if (variant === "ad") pane.removeAttribute("aria-activedescendant");
        },
    });
}

// ---------------------------------------------------------------- PDF 句游标

export interface PdfCursorDeps {
    pane: HTMLElement;
    side: DocId;
    index: SentMapIndex;
    overlay: PdfSentOverlay;
    otherOverlay?: () => PdfSentOverlay | undefined;
    dualChunkOf?(seq: number): DualChunk | undefined;
    pageOf?(): number;
    jumpPos?(pos: Pos, viewportFrac?: number): void;
    live?: HTMLElement | null;
    hooks?: CursorHooks;
    doc?: Document;
    capture?: boolean;
    suppressed?(): boolean;
    onNotify?(kind: "info" | "ok" | "err", msg: string): void;
}

const overlaySideOf = (side: DocId): OverlaySide =>
    side === "translated" ? "zh" : "en";

const createPdfCursorFromSource = (
    deps: Omit<PdfCursorDeps, "index">,
    src: PdfSentCursorSource,
): Cursor => {
    const {
        pane,
        side,
        overlay,
        otherOverlay,
        pageOf,
        jumpPos,
        live = null,
        hooks,
    } = deps;
    const doc = deps.doc ?? pane.ownerDocument!;
    const peerDocSide: DocId = other(side);

    let selectedIdx = -1;
    let paintedHot = false;
    let paintedPeerOv: PdfSentOverlay | null = null;

    const clearOwnHot = () => {
        if (!paintedHot) return;
        paintedHot = false;
        overlay.clearSlot("hot");
    };
    const clearOwnPeer = () => {
        if (!paintedPeerOv) return;
        paintedPeerOv.clearSlot("peer");
        paintedPeerOv = null;
    };

    return createCursorModal({
        count: src.count,
        pane,
        body: pane,
        doc,
        side,
        variant: "roving",
        capture: !!deps.capture,
        live,
        hooks,
        suppressed: deps.suppressed,
        onNotify: deps.onNotify,
        chunkKeyOf: (idx) => src.seqOf(idx),
        textOf: (idx) => src.textOf(idx),
        otherTextOf: (idx) => {
            const alt = src.peerTextOf(idx);
            const peerRects = src.peerRectsOf(idx);
            if (!alt && !peerRects.length) return null;
            // 在对侧 PDF 窗格同步点亮伴显槽（仅清理自己写入的 peer）
            clearOwnPeer();
            const peerOv = otherOverlay?.();
            if (peerOv && peerRects.length > 0) {
                peerOv.setSlot("peer", peerRects);
                paintedPeerOv = peerOv;
            }
            return alt ? { text: alt, side: peerDocSide } : null;
        },
        firstVisible: () => {
            const paneTop = pane.getBoundingClientRect().top;
            const curPage = pageOf?.() ?? 0;
            let sawMounted = false;
            for (let i = 0; i < src.count; i++) {
                const rects = src.ownRectsOf(i);
                const firstPage = rects[0]?.[0] ?? 0;
                if (curPage > 0 && firstPage < curPage) continue;
                const crs = overlay.clientRectsOf(rects);
                if (crs.length > 0) {
                    sawMounted = true;
                    if (crs.some((r) => r.bottom >= paneTop)) return i;
                } else if (!sawMounted && curPage > 0 && firstPage >= curPage) {
                    return i;
                }
            }
            return 0;
        },
        paint: (idx, selected) => {
            clearOwnPeer();
            const rects = src.ownRectsOf(idx);
            overlay.setSlot("active", rects);
            if (selected) {
                overlay.setSlot("hot", rects);
                paintedHot = true;
            } else {
                clearOwnHot();
            }
        },
        scrollTo: (idx) => {
            if (!jumpPos) return;
            const rects = src.ownRectsOf(idx);
            const pr = pane.getBoundingClientRect();
            const crs = overlay.clientRectsOf(rects);
            const inView =
                crs.length > 0 &&
                pr.height > 0 &&
                crs.some((r) => r.top >= pr.top && r.bottom <= pr.bottom);
            if (!inView) {
                const pos = src.anchorPosOf(idx);
                if (pos) jumpPos(pos, 0.25);
            }
        },
        toggleSelect: (idx) => {
            if (selectedIdx === idx) {
                selectedIdx = -1;
                return false;
            }
            selectedIdx = idx;
            overlay.setSlot("flash", src.ownRectsOf(idx));
            return true;
        },
        clearHighlight: () => {
            selectedIdx = -1;
            clearOwnHot();
            clearOwnPeer();
            overlay.clearActive();
        },
    });
};

/** 基于 SentMapIndex 创建 PDF 句游标（与 .sa-overlay 共享同一组几何矩形，不注入 DOM）。 */
export function makePdfCursor(deps: PdfCursorDeps): Cursor {
    return createPdfCursorFromSource(
        deps,
        createSentmapCursorSource(
            overlaySideOf(deps.side),
            deps.index,
            deps.dualChunkOf,
        ),
    );
}

export interface PdfTlxsCursorDeps extends Omit<PdfCursorDeps, "index"> {
    destIndex: PdfDestIndex;
    ids: readonly number[];
    otherDestIndex?: () => PdfDestIndex | undefined;
}

/** 基于原生 tlxs.<id> 行框创建 PDF 句游标（仅提供 chunk 级文本，不注入 DOM）。 */
export function makePdfTlxsCursor(deps: PdfTlxsCursorDeps): Cursor {
    return createPdfCursorFromSource(
        deps,
        createTlxsCursorSource(
            overlaySideOf(deps.side),
            deps.destIndex,
            deps.ids,
            deps.otherDestIndex,
            deps.dualChunkOf,
        ),
    );
}

// ---------------------------------------------------------------- 句游标宿主

export interface PdfCursorTarget {
    pane: HTMLElement;
    overlay: PdfSentOverlay;
    destIndex?: PdfDestIndex;
    pageOf?(): number;
    jumpPos?(pos: Pos, viewportFrac?: number): void;
}

export interface CursorHostDeps {
    bodyOf(side: DocId): HTMLElement | null;
    paneOf(side: DocId): HTMLElement | undefined;
    pdfOf?(side: DocId): PdfCursorTarget | null;
    sentmapIndex?(): SentMapIndex | null;
    dualChunkOf?(seq: number): DualChunk | undefined;
    liveEl(): HTMLElement | null;
    suppressed(): boolean;
}

export interface CursorHost {
    wire(side: DocId): void;
    unwire(side: DocId): void;
    /** sentmapIndex 到达或更新时刷新已挂载的 PDF 侧游标，不触碰 DOM 侧 */
    syncSentmap(): void;
    /** 当前是否存在已按 v 键构建的游标实例 */
    isActive(): boolean;
    dispose(): void;
}

const isVKeyTrigger = (
    e: KeyboardEvent,
    pane: HTMLElement,
    scope: Element,
    suppressed: () => boolean,
): boolean => {
    if (
        e.ctrlKey ||
        e.metaKey ||
        e.altKey ||
        (e.key !== "v" && e.key !== "V") ||
        suppressed()
    ) {
        return false;
    }
    const tgt = e.target as Element | null;
    return (
        !!tgt &&
        !INPUT_RE.test(tgt.tagName) &&
        (tgt as HTMLElement).isContentEditable !== true &&
        (tgt === pane || scope.contains(tgt))
    );
};

const notifyToast = (kind: "info" | "ok" | "err", msg: string) =>
    kind === "err"
        ? toast.err(msg)
        : toast.ok(msg, kind === "info" ? { key: "cursor-peek" } : undefined);

/** 管理双栏句游标生命周期：DOM 与 PDF（sentmap/tlxs）统一按 v 键惰性构建。 */
export function createCursorHost(deps: CursorHostDeps): CursorHost {
    const provider = createPdfSentProvider({
        destIndexOf: (s) =>
            deps.pdfOf?.(s === "zh" ? "translated" : "original")?.destIndex,
        sentmapIndex: () => deps.sentmapIndex?.() ?? null,
    });
    const sents: Record<DocId, SentMark[]> = { original: [], translated: [] };
    const cursors: Partial<Record<DocId, Cursor>> = {};
    const pdfWired = new Set<DocId>();
    const pdfBoundToken = new Map<DocId, object>();
    const pdfBoundOv = new Map<DocId, PdfSentOverlay>();
    const triggers = new Map<DocId, () => void>();
    const segMOs = new Map<DocId, MutationObserver>();
    const segTimers = new Map<DocId, number>();

    const resegment = (side: DocId) => {
        const body = deps.bodyOf(side);
        if (!body) return;
        for (const el of body.querySelectorAll(".sb")) el.remove();
        const marks = segmentDoc(body, overlaySideOf(side));
        sents[side].length = 0;
        sents[side].push(...marks);
    };

    const ensureDomCursor = (side: DocId): Cursor | undefined => {
        if (cursors[side]) return cursors[side];
        if (!sents[side].length) return undefined;
        const pane = deps.paneOf(side);
        const body = deps.bodyOf(side);
        if (!pane || !body) return undefined;
        const cur = makeCursor({
            pane,
            body,
            sents: sents[side],
            otherSents: sents[other(side)],
            live: deps.liveEl(),
            variant: "roving",
            capture: true,
            suppressed: deps.suppressed,
            onNotify: notifyToast,
        });
        cursors[side] = cur;
        return cur;
    };

    const dropTrigger = (side: DocId) => {
        triggers.get(side)?.();
        triggers.delete(side);
    };

    const clearDomWatch = (side: DocId) => {
        segMOs.get(side)?.disconnect();
        segMOs.delete(side);
        window.clearTimeout(segTimers.get(side));
        segTimers.delete(side);
    };

    const dropCursor = (side: DocId) => {
        const cur = cursors[side];
        delete cursors[side];
        if (cur) {
            // 仅在游标处于激活态时执行 exit，避免误清鼠标点击留下的 .sa-active
            if (cur.state.mode !== "idle") cur.exit(false);
            cur.dispose();
        }
        sents[side].length = 0;
        pdfBoundToken.delete(side);
        pdfBoundOv.delete(side);
    };

    const watchDomBody = (side: DocId, body: HTMLElement) => {
        if (segMOs.has(side)) return;
        const mo = new MutationObserver(() => {
            window.clearTimeout(segTimers.get(side));
            segTimers.set(
                side,
                window.setTimeout(() => {
                    const wasActive =
                        cursors[side] != null &&
                        cursors[side]!.state.mode !== "idle";
                    dropCursor(side);
                    if (wasActive) {
                        resegment(side);
                        ensureDomCursor(side);
                    }
                }, 120),
            );
        });
        mo.observe(body, { childList: true });
        segMOs.set(side, mo);
    };

    const ensureDomTrigger = (
        side: DocId,
        pane: HTMLElement,
        body: HTMLElement,
    ) => {
        dropTrigger(side);
        const doc = pane.ownerDocument!;
        const onKeyDown = (e: KeyboardEvent) => {
            if (cursors[side] || !isVKeyTrigger(e, pane, body, deps.suppressed))
                return;
            resegment(side);
            const peer = other(side);
            if (!sents[peer].length && deps.bodyOf(peer)) resegment(peer);
            watchDomBody(side, body);
            const cur = ensureDomCursor(side);
            if (!cur) return;
            e.preventDefault();
            cur.enter();
        };
        doc.addEventListener("keydown", onKeyDown, true);
        triggers.set(side, () => {
            doc.removeEventListener("keydown", onKeyDown, true);
        });
    };

    const pdfCursorDeps = (side: DocId, target: PdfCursorTarget) => ({
        pane: target.pane,
        side,
        overlay: target.overlay,
        otherOverlay: () => deps.pdfOf?.(other(side))?.overlay,
        pageOf: target.pageOf,
        jumpPos: target.jumpPos,
        live: deps.liveEl(),
        capture: true,
        suppressed: deps.suppressed,
        onNotify: notifyToast,
    });

    const ensurePdfTrigger = (side: DocId, doc: Document) => {
        if (triggers.has(side)) return;
        let disposed = false;
        let pendingSeq = 0;

        const enterPageSource = (
            target: PdfCursorTarget,
            src: PdfSentCursorSource,
        ) => {
            const cur = createPdfCursorFromSource(
                {
                    ...pdfCursorDeps(side, target),
                    hooks: {
                        act(kind, detail) {
                            if (
                                kind === "mode" &&
                                (detail as { mode?: string } | undefined)
                                    ?.mode === "idle"
                            ) {
                                dropCursor(side);
                            }
                        },
                    },
                },
                src,
            );
            cursors[side] = cur;
            cur.enter();
        };

        const onKeyDown = (e: KeyboardEvent) => {
            if (cursors[side]) return;
            const target = deps.pdfOf?.(side) ?? null;
            if (
                !target ||
                !isVKeyTrigger(e, target.pane, target.pane, deps.suppressed)
            )
                return;
            const mode = provider.cursorMode(overlaySideOf(side));
            if (!mode) return;
            if (mode.kind === "doc") {
                pendingSeq++;
                e.preventDefault();
                const cur = createPdfCursorFromSource(
                    pdfCursorDeps(side, target),
                    mode.build(deps.dualChunkOf),
                );
                cursors[side] = cur;
                pdfBoundToken.set(side, mode.token);
                pdfBoundOv.set(side, target.overlay);
                cur.enter();
                return;
            }
            const curPage = target.pageOf?.() ?? 1;
            const loaded = mode.load(curPage, deps.dualChunkOf);
            if (!isPromise(loaded)) {
                if (!loaded) return;
                pendingSeq++;
                e.preventDefault();
                enterPageSource(target, loaded);
                return;
            }
            const mySeq = ++pendingSeq;
            void loaded.then((src) => {
                if (
                    disposed ||
                    mySeq !== pendingSeq ||
                    cursors[side] ||
                    deps.suppressed() ||
                    (target.pageOf?.() ?? 1) !== curPage ||
                    !src
                ) {
                    return;
                }
                enterPageSource(target, src);
            });
        };
        doc.addEventListener("keydown", onKeyDown, true);
        triggers.set(side, () => {
            disposed = true;
            pendingSeq++;
            doc.removeEventListener("keydown", onKeyDown, true);
        });
    };

    const syncPdfSide = (side: DocId) => {
        const target = deps.pdfOf?.(side) ?? null;
        if (!target) {
            dropTrigger(side);
            if (
                cursors[side] ||
                pdfBoundToken.has(side) ||
                pdfBoundOv.has(side)
            )
                dropCursor(side);
            return;
        }
        const mode = provider.cursorMode(overlaySideOf(side));
        if (!mode) {
            if (
                cursors[side] ||
                pdfBoundToken.has(side) ||
                pdfBoundOv.has(side)
            )
                dropCursor(side);
            return;
        }
        if (
            cursors[side] &&
            mode.kind === "doc" &&
            pdfBoundToken.get(side) === mode.token &&
            pdfBoundOv.get(side) === target.overlay
        ) {
            return;
        }
        if (cursors[side] || pdfBoundToken.has(side) || pdfBoundOv.has(side)) {
            dropCursor(side);
        }
        ensurePdfTrigger(side, target.pane.ownerDocument!);
    };

    const wire = (side: DocId) => {
        const body = deps.bodyOf(side);
        if (body) {
            pdfWired.delete(side);
            dropTrigger(side);
            clearDomWatch(side);
            dropCursor(side);
            const pane = deps.paneOf(side);
            if (pane) ensureDomTrigger(side, pane, body);
            return;
        }
        clearDomWatch(side);
        const target = deps.pdfOf?.(side) ?? null;
        if (target) {
            pdfWired.add(side);
            ensurePdfTrigger(side, target.pane.ownerDocument!);
            if (cursors[side]) syncPdfSide(side);
        }
    };

    const syncSentmap = () => {
        for (const side of pdfWired) syncPdfSide(side);
    };

    const unwire = (side: DocId) => {
        pdfWired.delete(side);
        dropTrigger(side);
        clearDomWatch(side);
        dropCursor(side);
    };

    return {
        wire,
        unwire,
        syncSentmap,
        isActive: () => cursors.original != null || cursors.translated != null,
        dispose() {
            for (const s of ["original", "translated"] as const) unwire(s);
        },
    };
}
