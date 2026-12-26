// cursor —— 键盘句游标模态 + 哨兵分句（合并原 sel/cursor.ts + sel/sentseg.ts）。
//
// P0 #1 根治：
//   - 统一消费 align/sentseg.ts（splitSentences）作为全站唯一 EN+ZH 分句器，
//     彻底修复旧 sel/sentseg.ts 要求中文标点后必须有空格的致命缺陷！
//   - 哨兵属性改用 data-csid="${seq}:${k}"（绝不再写 data-sid），与 sentinject.ts
//     的 span.ens/zhs[data-sid] 零冲突！

import { splitSentences, type SaSide } from "../align/sentSeg";
import { other, type DocId } from "../logic/alignment";
import { toast } from "../../stores/toastStore";
import { fmt, t } from "../../i18n";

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

/**
 * 在 block 内逐句钉哨兵 <i class="sb" data-csid="${seq}:${k}">。
 * 使用全站唯一分句器 align/sentseg.ts（中英文统一，无需中文句尾空格）。
 */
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
    const cur = () => sents[state.cur];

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

    const paintCursor = () => {
        for (const s of sents) s.marker.classList.remove("cur", "sel");
        const m = cur();
        if (!m) return;
        m.marker.classList.add("cur");
        if (state.selected === state.cur) m.marker.classList.add("sel");
        if (variant === "ad") {
            pane.setAttribute("aria-activedescendant", m.marker.id);
            m.marker.setAttribute("aria-selected", "true");
        }
    };

    const place = (idx: number, announce = true) => {
        if (!sents.length) return;
        state.cur = Math.max(0, Math.min(sents.length - 1, idx));
        const m = cur()!;
        paintCursor();
        const t0 = performance.now();
        if (variant === "roving") {
            m.marker.focus({ preventScroll: false });
        } else {
            m.marker.scrollIntoView({ block: "nearest" });
        }
        hooks?.timing?.(performance.now() - t0);
        if (announce)
            say(
                `S${state.cur + 1}/${sents.length}: ${textOf(state.cur).slice(0, 80)}`,
            );
        state.payload = {
            text: textOf(state.cur),
            side: pane.getAttribute("data-side"),
        };
    };

    const firstVisible = (): number => {
        const top = pane.getBoundingClientRect().top;
        for (let i = 0; i < sents.length; i++) {
            if (sents[i]!.marker.getBoundingClientRect().bottom >= top)
                return i;
        }
        return 0;
    };

    const enter = () => {
        if (state.mode !== "idle" || !sents.length) return;
        state.mode = "cursor";
        pane.classList.add("cursor-on");
        const at = state.cur >= 0 ? state.cur : firstVisible();
        place(at);
        hooks?.act?.("mode", { mode: "cursor", at: state.cur });
    };
    const exit = (refocus = true) => {
        state.mode = "idle";
        state.selected = -1;
        pane.classList.remove("cursor-on");
        for (const s of sents) s.marker.classList.remove("cur", "sel");
        doc.getSelection?.()?.removeAllRanges();
        if (variant === "ad") pane.removeAttribute("aria-activedescendant");
        if (refocus && variant === "roving") pane.focus();
        hooks?.act?.("mode", { mode: "idle" });
    };

    const chunkFirst = new Map<number, number>();
    sents.forEach((s, i) => {
        if (!chunkFirst.has(s.chunkIdx)) chunkFirst.set(s.chunkIdx, i);
    });
    const jumpChunk = (d: number) => {
        const ci = cur()?.chunkIdx ?? 0;
        const maxCi = sents.at(-1)?.chunkIdx ?? 0;
        for (let t = ci + d; t >= 0 && t <= 100000; t += d) {
            if (chunkFirst.has(t)) return place(chunkFirst.get(t)!);
            if (t > maxCi + 1) break;
        }
        return place(d > 0 ? sents.length - 1 : 0);
    };

    const select = () => {
        const sel = doc.getSelection?.();
        if (state.selected === state.cur) {
            sel?.removeAllRanges();
            state.selected = -1;
            state.mode = "cursor";
            paintCursor();
            say("deselected");
            return;
        }
        const r = rangeOf(state.cur);
        sel?.setBaseAndExtent(
            r.startContainer,
            r.startOffset,
            r.endContainer,
            r.endOffset,
        );
        r.detach();
        state.selected = state.cur;
        state.mode = "selected";
        paintCursor();
        state.payload = {
            text: textOf(state.cur),
            side: pane.getAttribute("data-side"),
        };
        say(`selected: ${state.payload.text.slice(0, 80)}`);
        hooks?.act?.("select", { idx: state.cur });
    };

    const translate = () => {
        const m = cur();
        if (!m) return;
        const oi = otherSents.findIndex((s) => s.sid === m.sid);
        if (oi < 0) {
            say("no aligned sentence");
            deps.onNotify?.("info", t.reader.cursorNoAligned);
            return;
        }
        const hit = otherSents[oi]!;
        const r = doc.createRange();
        r.setStartAfter(hit.marker);
        const nx = otherSents[oi + 1];
        if (nx && nx.chunkEl === hit.chunkEl) r.setEndBefore(nx.marker);
        else r.setEndAfter(hit.chunkEl.lastChild ?? hit.chunkEl);
        const alt = r.toString().replace(/^\s+|\s+$/g, "");
        r.detach();
        state.payload = {
            text: alt,
            side:
                hit.marker.closest(".pane")?.getAttribute("data-side") ?? null,
        };
        say(`translation: ${alt.slice(0, 80)}`);
        deps.onNotify?.(
            "info",
            alt.length > 140 ? `${alt.slice(0, 140)}…` : alt,
        );
        hooks?.act?.("translate", { sid: m.sid, len: alt.length });
    };

    const copy = async () => {
        const p = state.payload ?? {
            text: textOf(state.cur),
            side: pane.getAttribute("data-side"),
        };
        let ok = true;
        try {
            await navigator.clipboard.writeText(p.text);
        } catch {
            ok = false;
        }
        say(`copied ${p.side}: ${p.text.slice(0, 60)}`);
        if (ok) {
            deps.onNotify?.(
                "ok",
                fmt(t.reader.copyLatex.copiedChars, { n: p.text.length }),
            );
        } else {
            deps.onNotify?.("err", t.reader.copyLatex.failed);
        }
        hooks?.act?.("copy", { side: p.side, len: p.text.length, ok });
    };

    const onKey = (e: KeyboardEvent): string | null => {
        const t0 = performance.now();
        if (state.mode !== "idle" && deps.suppressed?.()) return null;
        const tgt = e.target as Element | null;
        const inInput =
            !!tgt &&
            (INPUT_RE.test(tgt.tagName) ||
                (tgt as HTMLElement).isContentEditable === true);
        if (state.mode === "idle") {
            if (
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
                    place(sents.length - 1);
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

    const cap = !!deps.capture;
    doc.addEventListener("keydown", onKey, cap);
    return {
        state,
        onKey,
        enter,
        exit,
        dispose: () => doc.removeEventListener("keydown", onKey, cap),
    };
}

// ---------------------------------------------------------------- 句游标宿主

export interface CursorHostDeps {
    bodyOf(side: DocId): HTMLElement | null;
    paneOf(side: DocId): HTMLElement | undefined;
    liveEl(): HTMLElement | null;
    suppressed(): boolean;
}

export interface CursorHost {
    wire(side: DocId): void;
    unwire(side: DocId): void;
    dispose(): void;
}

/** 管理双栏分句哨兵 + MutationObserver 防抖重切 + capture 句游标生命周期。 */
export function createCursorHost(deps: CursorHostDeps): CursorHost {
    const sents: Record<DocId, SentMark[]> = { original: [], translated: [] };
    const cursors: Partial<Record<DocId, Cursor>> = {};
    const segMOs = new Map<DocId, MutationObserver>();
    const segTimers = new Map<DocId, number>();

    const segSideOf = (side: DocId): SegSide =>
        side === "translated" ? "zh" : "en";

    const resegment = (side: DocId) => {
        const body = deps.bodyOf(side);
        if (!body) return;
        for (const el of body.querySelectorAll(".sb")) el.remove();
        const marks = segmentDoc(body, segSideOf(side));
        sents[side].length = 0;
        sents[side].push(...marks);
    };

    const ensureCursor = (side: DocId) => {
        if (cursors[side] || !sents[side].length) return;
        const pane = deps.paneOf(side);
        const body = deps.bodyOf(side);
        if (!pane || !body) return;
        cursors[side] = makeCursor({
            pane,
            body,
            sents: sents[side],
            otherSents: sents[other(side)],
            live: deps.liveEl(),
            variant: "roving",
            capture: true,
            suppressed: deps.suppressed,
            onNotify: (kind, msg) =>
                kind === "err"
                    ? toast.err(msg)
                    : toast.ok(msg, kind === "info" ? { key: "cursor-peek" } : undefined),
        });
    };

    const dropCursor = (side: DocId) => {
        cursors[side]?.dispose();
        delete cursors[side];
        sents[side].length = 0;
    };

    const rebuildCursor = (side: DocId) => {
        const cur = cursors[side];
        if (cur) {
            if (cur.state.mode !== "idle") cur.exit(false);
            cur.dispose();
            delete cursors[side];
        }
        ensureCursor(side);
    };

    const wire = (side: DocId) => {
        const body = deps.bodyOf(side);
        if (!body) return;
        resegment(side);
        segMOs.get(side)?.disconnect();
        const mo = new MutationObserver(() => {
            window.clearTimeout(segTimers.get(side));
            segTimers.set(
                side,
                window.setTimeout(() => {
                    resegment(side);
                    rebuildCursor(side);
                }, 120),
            );
        });
        mo.observe(body, { childList: true });
        segMOs.set(side, mo);
        ensureCursor(side);
    };

    const unwire = (side: DocId) => {
        segMOs.get(side)?.disconnect();
        segMOs.delete(side);
        window.clearTimeout(segTimers.get(side));
        segTimers.delete(side);
        dropCursor(side);
    };

    return {
        wire,
        unwire,
        dispose() {
            for (const s of ["original", "translated"] as const) unwire(s);
        },
    };
}
