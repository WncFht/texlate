// sentalign —— 句级双语对位会话 + 贪心对位（合并原 align/sentbeads.ts）。
//
// P0 #5 修复（hjfy-pdflatex 多片段 /TLXC BDC 锚）：
//   seqLeafGroup 按页收集全部 BT..ET 字形叶，沿连续页段聚合（永不在首个
//   span.markedContent 宿主处提前 break），同时保持对远距 TOC 重放的过滤。
//
// 性能优化（60ms 悬停零排序 / 零全 DOM 扫描 / 零重复分句）：
//   - seqToChunkEls：每 DOM 侧维护 O(1) Map<number, HTMLElement[]>
//   - pdfSentCache：每 (side, seq) 缓存分句结果（首末叶与长度不变即命中）
//   - seqIndex：直接消费 readerStore 记忆化 SeqIndex（idxBySeq O(1) + colsByPage O(1)）

import { colOf, colShare, pageHasCol, type Pos } from "../logic/alignment";
import { forEachSliced } from "../logic/sync";
import { ROW_DOWN, ROW_EPSX, ROW_UP, type SeqIndex } from "../pdf/pdfSeq";
import { injectSentSpans, stripSentSpans, type SentInfo } from "./sentinject";
import { splitEn, splitZh, type SaSide, type SentSpan } from "./sentseg";

export type { SaSide, SentSpan } from "./sentseg";
export { sentLen, splitEn, splitZh } from "./sentseg";
export type { SentInfo } from "./sentinject";
export { injectSentSpans, stripSentSpans } from "./sentinject";

// ================================================================ 贪心对位

export interface Bead {
    en0: number;
    en1: number;
    zh0: number;
    zh1: number;
}

const MAXG = 4;

const beadCost = (el: number, zl: number, rho: number): number =>
    el <= 0 || zl <= 0 || rho <= 0 ? 1e9 : Math.abs(Math.log(zl / (el * rho)));

export function alignBeads(
    enLens: readonly number[],
    zhLens: readonly number[],
    rho?: number,
): Bead[] {
    const m = enLens.length;
    const n = zhLens.length;
    const r =
        rho ??
        (() => {
            const et = enLens.reduce((a, b) => a + b, 0);
            const zt = zhLens.reduce((a, b) => a + b, 0);
            return et > 0 ? zt / et : 1;
        })();
    const beads: Bead[] = [];
    let i = 0;
    let j = 0;
    while (i < m && j < n) {
        const en0 = i;
        const zh0 = j;
        i++;
        j++;
        let el = enLens[en0]!;
        let zl = zhLens[zh0]!;
        for (;;) {
            const cur = beadCost(el, zl, r);
            let best: [number, "en" | "zh"] | null = null;
            if (i < m && i - en0 < MAXG) {
                const c = beadCost(el + enLens[i]!, zl, r);
                if (c < cur - 1e-9 && (best === null || c < best[0]))
                    best = [c, "en"];
            }
            if (j < n && j - zh0 < MAXG) {
                const c = beadCost(el, zl + zhLens[j]!, r);
                if (c < cur - 1e-9 && (best === null || c < best[0]))
                    best = [c, "zh"];
            }
            if (best === null) break;
            if (best[1] === "en") {
                el += enLens[i]!;
                i++;
            } else {
                zl += zhLens[j]!;
                j++;
            }
        }
        beads.push({ en0, en1: i, zh0, zh1: j });
    }
    if (i < m || j < n) {
        if (beads.length) {
            const last = beads[beads.length - 1]!;
            last.en1 = m;
            last.zh1 = n;
        } else {
            beads.push({ en0: 0, en1: m, zh0: 0, zh1: n });
        }
    }
    return beads;
}

// ================================================================ 会话

const other = (s: SaSide): SaSide => (s === "en" ? "zh" : "en");
const clamp = (v: number, lo: number, hi: number) =>
    Math.min(Math.max(v, lo), hi);
const roLin = (p: Pos): number => p.page + colShare(p);

const attrSel = (name: string, value: string): string =>
    `[${name}="${value.replace(/(["\\])/g, "\\$1")}"]`;

const sameEls = (
    a: readonly Element[] | null,
    b: readonly Element[] | null,
    cls?: string,
): boolean =>
    a != null &&
    b != null &&
    a.length > 0 &&
    a.length === b.length &&
    a[0] === b[0] &&
    a[a.length - 1] === b[b.length - 1] &&
    (cls == null || a[0]!.classList.contains(cls));

interface ChunkState {
    el: Element;
    sents: SentInfo[];
    concatLen: number;
    beadList: Bead[] | null;
}

interface SideState {
    body: HTMLElement;
    scroller: HTMLElement;
    kind: string;
    capture?: () => Pos;
    chunks: Map<string, ChunkState>;
    /** O(1) seq → DOM [data-chunk] 元素集（避免悬停/点击全扫 querySelectorAll） */
    seqToChunkEls: Map<number, HTMLElement[]>;
    mo: MutationObserver | null;
    timer: number;
    dirty: Set<Element>;
    detach: (() => void)[];
}

interface PdfSentCacheEntry {
    first: HTMLElement;
    last: HTMLElement;
    len: number;
    leaves: HTMLElement[];
    offs: number[];
    concat: string;
    sents: SentSpan[];
}

export interface SentAlignDeps {
    navBegin?(): void;
    recordJump?(dst: SaSide, pre: Pos | null, post: Pos | null): void;
    mapPos?(pos: Pos, from: SaSide): Pos;
    pdfDest?(dst: SaSide, pos: Pos): unknown[] | Promise<unknown[] | null>;
    pdfJump?(
        dst: SaSide,
        dest: unknown[],
    ): Promise<{ pre: Pos; post: Pos } | null>;
    pdfFlash?(dst: SaSide, pos: Pos): Element[] | undefined;
    seqPos?(seq: number, side: SaSide): Pos | null;
    /** 优先消费记忆化 SeqIndex（idxBySeq O(1) + colsByPage O(1)） */
    seqIndex?(side: SaSide): SeqIndex | undefined;
    seqLands?(side: SaSide): readonly { seq: number; pos: Pos }[];
    seqOfChunk?(key: string): number | null;
    chunkLen?(seq: number, side: SaSide): number;
    pdfFlashSeq?(
        dst: SaSide,
        seq: number,
        pos: Pos | null,
    ): Element[] | undefined;
    pdfSeqLeaves?(dst: SaSide, seq: number): HTMLElement[] | undefined;
    pdfFlashEls?(dst: SaSide, els: HTMLElement[]): void;
    pdfHover?(
        side: SaSide,
        seq: number | null,
        pos: Pos | null,
        cls: string,
    ): void;
    pdfTintEls?(dst: SaSide, els: HTMLElement[], cls: string): void;
    anim?: {
        press?(x: number, y: number): void;
        land?(from: { x: number; y: number } | null, els: Element[]): void;
    };
    debounceMs?: number;
    flashMs?: number;
}

export class SentAlignSession {
    private sides = new Map<SaSide, SideState>();
    private pdfTargets = new Set<SaSide>();
    private pdfClickDetach = new Map<SaSide, () => void>();
    private pdfHoverDetach = new Map<SaSide, () => void>();
    private pdfHoverCur = new Map<SaSide, number | null>();
    private peerGen = 0;
    private pdfPeerGenArmed = new Map<SaSide, number>();
    private pdfPeerSentEls: HTMLElement[] | null = null;
    private pdfHoverPos = new Map<SaSide, Pos | null>();
    private pdfSentCache = new Map<string, PdfSentCacheEntry>();
    private hotEls: Element[] = [];
    private peerEls: Element[] = [];
    private lastKey = "";
    private flashEls: Element[] = [];
    private flashTimer = 0;
    private flashGen = 0;
    private retryTimers = new Set<number>();

    constructor(private deps: SentAlignDeps = {}) {}

    sideState(side: SaSide): ReadonlyMap<string, ChunkState> | null {
        return this.sides.get(side)?.chunks ?? null;
    }

    async mountSide(
        side: SaSide,
        body: HTMLElement,
        opts: {
            scroller?: HTMLElement;
            kind?: string;
            capture?: () => Pos;
        } = {},
    ): Promise<void> {
        this.unmountSide(side);
        const st: SideState = {
            body,
            scroller: opts.scroller ?? body,
            kind: opts.kind ?? "dom",
            capture: opts.capture,
            chunks: new Map(),
            seqToChunkEls: new Map(),
            mo: null,
            timer: 0,
            dirty: new Set(),
            detach: [],
        };
        this.sides.set(side, st);
        this.attachBody(side, st);
        this.watchBody(side, st);
        const els = [...st.body.querySelectorAll("[data-chunk]")];
        await forEachSliced(
            els,
            (el) => this.injectChunk(side, el),
            () => this.sides.get(side) !== st,
        );
        if (this.sides.get(side) === st) this.prune(side);
    }

    mountPdfSide(side: SaSide): void {
        this.pdfTargets.add(side);
    }

    mountPdfClickSource(
        side: SaSide,
        el: HTMLElement,
        posAtPoint: (x: number, y: number) => Pos | null,
        seqAtPoint?: (x: number, y: number) => number | null,
    ): void {
        this.pdfClickDetach.get(side)?.();
        const onClick = (e: MouseEvent) => {
            const t = e.target as Element | null;
            if (
                t?.closest?.(
                    "a, button, .annotationLayer, .cite-card, .usage-card",
                )
            )
                return;
            const sel = el.ownerDocument?.getSelection?.();
            if (sel && !sel.isCollapsed) return;
            const seq = seqAtPoint?.(e.clientX, e.clientY) ?? null;
            const posAt = () => posAtPoint(e.clientX, e.clientY);
            let from: { x: number; y: number } | null = null;
            if (seq != null) {
                from = this.animPress(e.clientX, e.clientY);
                if (this.jumpSeq(side, seq, posAt, from)) return;
            }
            const pos = posAt();
            if (!pos) return;
            if (from == null) from = this.animPress(e.clientX, e.clientY);
            this.jumpPosToPdf(side, pos, from);
        };
        el.addEventListener("click", onClick);
        this.pdfClickDetach.set(side, () =>
            el.removeEventListener("click", onClick),
        );
    }

    mountPdfHoverSource(
        side: SaSide,
        el: HTMLElement,
        seqAtPoint: (x: number, y: number) => number | null,
        posAtPoint: (x: number, y: number) => Pos | null,
    ): void {
        this.pdfHoverDetach.get(side)?.();
        let last = 0;
        let pend: { x: number; y: number; t: Element | null } | null = null;
        let pendT = 0;
        let lastHotEls: HTMLElement[] | null = null;
        const setSeq = (
            seq: number | null,
            pos: Pos | null,
            t: Element | null,
        ) => {
            this.pdfHoverCur.set(side, seq);
            this.pdfHoverPos.set(side, pos);
            if (seq == null) {
                lastHotEls = null;
                this.deps.pdfHover?.(side, null, null, "sa-hot");
                this.armPdfPeer(side, null, null);
                return;
            }
            const sentEls = t != null ? this.pdfSentUnder(side, seq, t) : null;
            if (sentEls?.length && this.deps.pdfTintEls) {
                if (!sameEls(sentEls, lastHotEls, "sa-hot")) {
                    this.deps.pdfTintEls(side, sentEls, "sa-hot");
                    lastHotEls = sentEls;
                }
            } else {
                lastHotEls = null;
                this.deps.pdfHover?.(side, seq, pos, "sa-hot");
            }
            this.armPdfPeer(side, seq, pos);
        };
        const resolve = (x: number, y: number, t: Element | null) => {
            last = Date.now();
            if (t?.closest?.("a, button, .cite-card, .usage-card")) {
                setSeq(null, null, null);
                return;
            }
            const seq = seqAtPoint(x, y);
            setSeq(seq, seq != null ? posAtPoint(x, y) : null, t);
        };
        const onMove = (e: PointerEvent) => {
            if (e.buttons !== 0) return;
            const wait = 60 - (Date.now() - last);
            if (wait <= 0) {
                pend = null;
                resolve(e.clientX, e.clientY, e.target as Element | null);
                return;
            }
            pend = {
                x: e.clientX,
                y: e.clientY,
                t: e.target as Element | null,
            };
            if (!pendT)
                pendT = window.setTimeout(() => {
                    pendT = 0;
                    const p = pend;
                    pend = null;
                    if (p) resolve(p.x, p.y, p.t);
                }, wait);
        };
        const onLeave = () => {
            pend = null;
            window.clearTimeout(pendT);
            pendT = 0;
            setSeq(null, null, null);
        };
        el.addEventListener("pointermove", onMove);
        el.addEventListener("pointerleave", onLeave);
        el.addEventListener("scroll", onLeave, {
            capture: true,
            passive: true,
        });
        this.pdfHoverDetach.set(side, () => {
            el.removeEventListener("pointermove", onMove);
            el.removeEventListener("pointerleave", onLeave);
            el.removeEventListener("scroll", onLeave, { capture: true });
            window.clearTimeout(pendT);
            setSeq(null, null, null);
        });
    }

    private chunksForSeq(st: SideState, seq: number): HTMLElement[] {
        const cached = st.seqToChunkEls.get(seq);
        if (cached?.length) {
            const alive = cached.filter((e) => e.isConnected && st.body.contains(e));
            if (alive.length) return alive;
        }
        if (!this.deps.seqOfChunk) return [];
        const found = [
            ...st.body.querySelectorAll<HTMLElement>("[data-chunk]"),
        ].filter(
            (e) =>
                this.deps.seqOfChunk!(e.getAttribute("data-chunk") ?? "") ===
                seq,
        );
        if (found.length) st.seqToChunkEls.set(seq, found);
        return found;
    }

    private armPdfPeer(
        side: SaSide,
        seq: number | null,
        pos: Pos | null,
    ): void {
        this.pdfPeerGenArmed.set(side, this.peerGen);
        const dst = other(side);
        if (seq == null) {
            for (const e of this.peerEls) e.classList.remove("sa-peer");
            this.peerEls = [];
            this.pdfPeerSentEls = null;
            this.deps.pdfHover?.(dst, null, null, "sa-peer");
            return;
        }
        const u =
            this.fracInBlock(side, seq, pos ? () => pos : undefined)?.u ?? null;
        if (this.pdfTargets.has(dst)) {
            const sent = u != null ? this.pdfSentAt(dst, seq, u) : null;
            if (sent?.els.length && this.deps.pdfTintEls) {
                if (!sameEls(sent.els, this.pdfPeerSentEls, "sa-peer")) {
                    this.deps.pdfTintEls(dst, sent.els, "sa-peer");
                    this.pdfPeerSentEls = sent.els;
                }
            } else {
                this.pdfPeerSentEls = null;
                this.deps.pdfHover?.(
                    dst,
                    seq,
                    this.deps.seqPos?.(seq, dst) ?? null,
                    "sa-peer",
                );
            }
            if (this.peerEls.length) {
                for (const e of this.peerEls) e.classList.remove("sa-peer");
                this.peerEls = [];
            }
            return;
        }
        const st = this.sides.get(dst);
        if (!st?.body || !this.deps.seqOfChunk) return;
        const chunks = this.chunksForSeq(st, seq);
        let peerEls: Element[] = chunks.flatMap((e) => [
            ...e.querySelectorAll("span.ens[data-sid], span.zhs[data-sid]"),
        ]);
        if (u != null && chunks.length) {
            const cs = st.chunks.get(
                chunks[0]!.getAttribute("data-chunk") ?? "",
            );
            const sent = cs?.sents.length
                ? (cs.sents.find((s) => s.end > u * cs.concatLen) ??
                  cs.sents[cs.sents.length - 1])
                : null;
            if (sent) {
                const spans = chunks.flatMap((e) => [
                    ...e.querySelectorAll(attrSel("data-sid", sent.sid)),
                ]);
                if (spans.length) peerEls = spans;
            }
        }
        this.pdfPeerSentEls = null;
        if (sameEls(peerEls, this.peerEls, "sa-peer")) return;
        for (const e of this.peerEls) e.classList.remove("sa-peer");
        this.peerEls = peerEls;
        for (const e of this.peerEls) e.classList.add("sa-peer");
    }

    unmountSide(side: SaSide): void {
        this.pdfClickDetach.get(side)?.();
        this.pdfClickDetach.delete(side);
        this.pdfHoverDetach.get(side)?.();
        this.pdfHoverDetach.delete(side);
        this.pdfHoverCur.delete(side);
        this.pdfHoverPos.delete(side);
        this.pdfPeerGenArmed.delete(side);
        for (const k of [...this.pdfSentCache.keys()]) {
            if (k.startsWith(`${side}:`)) this.pdfSentCache.delete(k);
        }
        const st = this.sides.get(side);
        if (!st) {
            this.pdfTargets.delete(side);
            return;
        }
        for (const d of st.detach) d();
        st.mo?.disconnect();
        window.clearTimeout(st.timer);
        this.clearHot();
        for (const cs of st.chunks.values()) stripSentSpans(cs.el);
        this.sides.delete(side);
        this.pdfTargets.delete(side);
        const os = this.sides.get(other(side));
        if (os)
            for (const cs of os.chunks.values())
                this.writeBeads(other(side), cs, null);
    }

    destroy(): void {
        for (const s of ["en", "zh"] as const) this.unmountSide(s);
        window.clearTimeout(this.flashTimer);
        for (const id of this.retryTimers) window.clearTimeout(id);
        this.retryTimers.clear();
        this.clearFlash();
        this.flashGen++;
        this.pdfSentCache.clear();
    }

    // ---------------------------------------------------------- 注入/对位

    injectChunk(side: SaSide, el: Element): void {
        const st = this.sides.get(side);
        if (!st || !st.body.contains(el)) return;
        const key = el.getAttribute("data-chunk");
        if (key == null) return;
        const hotSp = this.hotEls[0] ?? null;
        const hotSid = hotSp?.getAttribute("data-sid") ?? null;
        const hotSide = hotSp
            ? st.body.contains(hotSp)
                ? side
                : other(side)
            : null;
        const hoverHit =
            (hotSp != null && el.contains(hotSp)) ||
            this.peerEls.some((e) => el.contains(e));
        if (hoverHit) this.clearHot();
        stripSentSpans(el);
        const { sents, concatLen } = injectSentSpans(el, side);
        st.chunks.set(key, { el, sents, concatLen, beadList: null });
        const seq = this.deps.seqOfChunk?.(key);
        if (seq != null && el instanceof HTMLElement) {
            const arr = st.seqToChunkEls.get(seq) ?? [];
            const next = arr.filter((e) => e.isConnected && e !== el);
            next.push(el);
            st.seqToChunkEls.set(seq, next);
        }
        this.alignChunk(key);
        for (const inner of el.querySelectorAll("[data-chunk]")) {
            st.dirty.delete(inner);
            this.injectChunk(side, inner);
        }
        if (!hoverHit) return;
        if (hotSp != null && hotSid != null && hotSide != null) {
            const hst = this.sides.get(hotSide);
            const nsp =
                hst && hst.body.contains(hotSp)
                    ? hotSp
                    : (hst?.body.querySelector(attrSel("data-sid", hotSid)) ??
                      null);
            if (hst && nsp) this.armHover(hotSide, hst, nsp);
            return;
        }
        for (const [s, q] of this.pdfHoverCur)
            if (q != null && other(s) === side)
                this.armPdfPeer(s, q, this.pdfHoverPos.get(s) ?? null);
    }

    private flushDirty(side: SaSide): void {
        const st = this.sides.get(side);
        if (!st) return;
        const dirty = [...st.dirty];
        st.dirty.clear();
        for (const el of dirty)
            if (st.body.contains(el)) this.injectChunk(side, el);
        this.prune(side);
    }

    private prune(side: SaSide): void {
        const st = this.sides.get(side);
        if (!st) return;
        for (const [key, cs] of st.chunks) {
            if (st.body.contains(cs.el)) continue;
            st.chunks.delete(key);
            const seq = this.deps.seqOfChunk?.(key);
            if (seq != null) st.seqToChunkEls.delete(seq);
            this.alignChunk(key);
        }
    }

    private alignChunk(key: string): void {
        const e = this.sides.get("en")?.chunks.get(key);
        const z = this.sides.get("zh")?.chunks.get(key);
        const beads =
            e && z && e.sents.length && z.sents.length
                ? alignBeads(
                      e.sents.map((s) => s.len),
                      z.sents.map((s) => s.len),
                  )
                : null;
        if (e) {
            e.beadList = beads;
            this.writeBeads("en", e, beads);
        }
        if (z) {
            z.beadList = beads;
            this.writeBeads("zh", z, beads);
        }
    }

    private writeBeads(
        side: SaSide,
        cs: ChunkState,
        beads: Bead[] | null,
    ): void {
        const spans = [
            ...cs.el.querySelectorAll("span.ens[data-sid], span.zhs[data-sid]"),
        ];
        for (const sp of spans) sp.removeAttribute("data-bead");
        if (!beads) return;
        for (let b = 0; b < beads.length; b++) {
            const bd = beads[b]!;
            const k0 = side === "en" ? bd.en0 : bd.zh0;
            const k1 = side === "en" ? bd.en1 : bd.zh1;
            for (let k = k0; k < k1; k++) {
                const sid = cs.sents[k]?.sid;
                if (!sid) continue;
                for (const sp of cs.el.querySelectorAll(
                    attrSel("data-sid", sid),
                ))
                    sp.setAttribute("data-bead", `${keyOf(cs)}.${b}`);
            }
        }
    }

    private watchBody(side: SaSide, st: SideState): void {
        if (typeof MutationObserver !== "function") return;
        const ownNode = (n: Node): boolean =>
            n.nodeType !== 1 ||
            (n as Element).classList.contains("ens") ||
            (n as Element).classList.contains("zhs");
        const mo = new MutationObserver((records) => {
            for (const r of records) {
                if (r.type !== "childList") continue;
                if (
                    [...r.addedNodes].every(ownNode) &&
                    [...r.removedNodes].every(ownNode)
                )
                    continue;
                const tgt = r.target;
                if (tgt instanceof Element) {
                    const chunk = tgt.closest("[data-chunk]");
                    if (chunk) {
                        st.dirty.add(chunk);
                        continue;
                    }
                }
                for (const n of r.addedNodes) {
                    if (n.nodeType !== 1) continue;
                    const el = n as Element;
                    if (el.hasAttribute("data-chunk")) st.dirty.add(el);
                    for (const c of el.querySelectorAll("[data-chunk]"))
                        st.dirty.add(c);
                }
            }
            if (!st.dirty.size) return;
            window.clearTimeout(st.timer);
            st.timer = window.setTimeout(
                () => this.flushDirty(side),
                this.deps.debounceMs ?? 60,
            );
        });
        mo.observe(st.body, { childList: true, subtree: true });
        st.mo = mo;
    }

    private armHover(side: SaSide, st: SideState, sp: Element): void {
        const sid = sp.getAttribute("data-sid")!;
        const bead = sp.getAttribute("data-bead");
        this.lastKey = `${side}|${sid}|${bead ?? ""}`;
        const block = sp.closest("[data-chunk]") ?? st.body;
        this.hotEls = [...block.querySelectorAll(attrSel("data-sid", sid))];
        for (const el of this.hotEls) el.classList.add("sa-hot");
        if (bead) {
            const os = this.sides.get(other(side));
            if (os) {
                this.peerEls = [
                    ...os.body.querySelectorAll(attrSel("data-bead", bead)),
                ];
                for (const el of this.peerEls) el.classList.add("sa-peer");
            }
        }
        if (
            this.pdfTargets.has(other(side)) &&
            this.deps.seqOfChunk &&
            this.deps.pdfHover
        ) {
            const ck = block.getAttribute("data-chunk");
            const seq = ck ? this.deps.seqOfChunk(ck) : null;
            const dst = other(side);
            this.deps.pdfHover(
                dst,
                seq,
                seq != null ? (this.deps.seqPos?.(seq, dst) ?? null) : null,
                "sa-peer",
            );
        }
    }

    private attachBody(side: SaSide, st: SideState): void {
        const onOver = (e: Event) => {
            const t = e.target as Element | null;
            const sp =
                t?.closest?.("span.ens[data-sid], span.zhs[data-sid]") ?? null;
            const key = sp
                ? `${side}|${sp.getAttribute("data-sid")}|${sp.getAttribute("data-bead") ?? ""}`
                : "";
            if (key === this.lastKey) return;
            this.clearHot();
            if (!sp) return;
            this.armHover(side, st, sp);
        };
        const onOut = (e: Event) => {
            const rel = (e as PointerEvent).relatedTarget as Element | null;
            const to =
                rel?.closest?.("span.ens[data-sid], span.zhs[data-sid]") ??
                null;
            const key = to
                ? `${st.body.contains(to) ? side : other(side)}|${to.getAttribute("data-sid")}|${to.getAttribute("data-bead") ?? ""}`
                : "";
            if (key === this.lastKey) return;
            this.clearHot();
        };
        const onClick = (e: Event) => {
            const t = e.target as Element | null;
            if (t?.closest?.("a, button, [data-ph]")) return;
            const sel = st.body.ownerDocument?.getSelection?.();
            if (sel && !sel.isCollapsed) return;
            const sp =
                t?.closest?.("span.ens[data-sid], span.zhs[data-sid]") ?? null;
            if (!sp) return;
            const from = this.animPress(
                (e as PointerEvent).clientX,
                (e as PointerEvent).clientY,
            );
            const dst = other(side);
            this.deps.navBegin?.();
            if (this.sides.get(dst)?.body) {
                const bead = sp.getAttribute("data-bead");
                if (bead) this.jumpToBead(dst, bead, side, from);
                return;
            }
            this.jumpSidToPdf(side, sp, from);
        };
        const onScroll = () => this.clearHot();
        st.body.addEventListener("pointerover", onOver);
        st.body.addEventListener("pointerout", onOut);
        st.body.addEventListener("click", onClick);
        st.scroller.addEventListener("scroll", onScroll, {
            capture: true,
            passive: true,
        });
        st.detach.push(() => {
            st.body.removeEventListener("pointerover", onOver);
            st.body.removeEventListener("pointerout", onOut);
            st.body.removeEventListener("click", onClick);
            st.scroller.removeEventListener("scroll", onScroll, {
                capture: true,
            });
        });
    }

    private clearHot(): void {
        for (const el of this.hotEls) el.classList.remove("sa-hot");
        for (const el of this.peerEls) el.classList.remove("sa-peer");
        this.hotEls = [];
        this.peerEls = [];
        this.pdfPeerSentEls = null;
        this.lastKey = "";
        this.peerGen++;
        this.deps.pdfHover?.("en", null, null, "sa-peer");
        this.deps.pdfHover?.("zh", null, null, "sa-peer");
    }

    private clearFlash(): void {
        for (const el of this.flashEls) el.classList.remove("sa-flash");
        this.flashEls = [];
    }

    private animPress(x: number, y: number): { x: number; y: number } {
        this.deps.anim?.press?.(x, y);
        return { x, y };
    }

    private animLand(
        from: { x: number; y: number } | null,
        els: Element[] | undefined,
    ): void {
        if (els?.length) this.deps.anim?.land?.(from, els);
    }

    private flash(els: Element[]): void {
        this.clearFlash();
        window.clearTimeout(this.flashTimer);
        this.flashEls = els;
        for (const el of els) el.classList.add("sa-flash");
        this.flashTimer = window.setTimeout(
            () => this.clearFlash(),
            this.deps.flashMs ?? 1400,
        );
    }

    private pdfJumpFlash(
        dst: SaSide,
        pos: Pos,
        seq?: number | null,
        from?: { x: number; y: number } | null,
        sent?: { seq: number; u: number; els?: HTMLElement[] },
    ): void {
        const gen = ++this.flashGen;
        void Promise.resolve(this.deps.pdfDest!(dst, pos))
            .then((dest) => {
                if (!dest) return;
                return this.deps.pdfJump!(dst, dest).then((r) => {
                    if (!r) return;
                    this.deps.recordJump?.(dst, r.pre, r.post);
                    let els: Element[] | undefined;
                    if (sent) {
                        const trySent = (): Element[] | undefined => {
                            const hits = sent.els?.length
                                ? sent.els
                                : this.pdfSentAt(dst, sent.seq, sent.u)?.els;
                            if (hits?.length && this.deps.pdfFlashEls) {
                                this.deps.pdfFlashEls(dst, hits);
                                return hits;
                            }
                            return undefined;
                        };
                        els = trySent();
                        if (!els?.length) {
                            els = this.deps.pdfFlash?.(dst, r.post);
                            if (!els?.length && seq != null)
                                els = this.deps.pdfFlashSeq?.(dst, seq, r.post);
                            if (!els?.length) {
                                for (const ms of [160, 550]) {
                                    const tid = window.setTimeout(() => {
                                        this.retryTimers.delete(tid);
                                        if (gen !== this.flashGen) return;
                                        const late = trySent();
                                        if (late?.length) {
                                            this.flashGen++;
                                            this.animLand(from ?? null, late);
                                        }
                                    }, ms);
                                    this.retryTimers.add(tid);
                                }
                            }
                        }
                    } else {
                        els =
                            this.deps.pdfFlashSeq && seq != null
                                ? this.deps.pdfFlashSeq(dst, seq, r.post)
                                : this.deps.pdfFlash?.(dst, r.post);
                    }
                    this.animLand(from ?? null, els ?? undefined);
                });
            })
            .catch(() => {});
    }

    /**
     * P0 #5 修复：hjfy-pdflatex 单段会吐多枚同 MCID 的 /TLXC BDC 片段（每 BT..ET 一段），
     * 可能同页多片或跨连续页续段。按页聚合全部片段并切分为连续页段 run：
     *   - anchorPage 命中某连续页段 → 返回该连续页段内全部叶（绝不在首 span.markedContent 提前 break）；
     *   - 否则取字符总数最多的连续页段（自然剔除远距 TOC 短重放）。
     */
    private seqLeafGroup(side: SaSide, seq: number): HTMLElement[] | null {
        const all = this.deps.pdfSeqLeaves?.(side, seq);
        if (!all?.length) return null;
        const anchorPage = this.deps.seqPos?.(seq, side)?.page ?? null;

        const byPage = new Map<number, HTMLElement[]>();
        const unpaged: HTMLElement[] = [];
        for (const el of all) {
            const pAttr = el
                .closest("[data-page-number]")
                ?.getAttribute("data-page-number");
            const page = pAttr != null ? Number(pAttr) : NaN;
            if (Number.isFinite(page) && page >= 1) {
                let arr = byPage.get(page);
                if (!arr) {
                    arr = [];
                    byPage.set(page, arr);
                }
                arr.push(el);
            } else {
                unpaged.push(el);
            }
        }
        if (!byPage.size) return unpaged.length ? unpaged : null;

        // 按升序页号切分为连续页段 runs（[p, p+1, ...]）
        const pages = [...byPage.keys()].sort((a, b) => a - b);
        const runs: { pages: number[]; leaves: HTMLElement[]; len: number }[] =
            [];
        for (const p of pages) {
            const pLeaves = byPage.get(p)!;
            const pLen = pLeaves.reduce(
                (a, el) => a + (el.textContent ?? "").length,
                0,
            );
            const last = runs[runs.length - 1];
            if (last && p === last.pages[last.pages.length - 1]! + 1) {
                last.pages.push(p);
                last.leaves.push(...pLeaves);
                last.len += pLen;
            } else {
                runs.push({ pages: [p], leaves: [...pLeaves], len: pLen });
            }
        }

        if (anchorPage != null) {
            const hit = runs.find((r) => r.pages.includes(anchorPage));
            if (hit) return hit.leaves;
        }
        let best = runs[0]!;
        for (let i = 1; i < runs.length; i++) {
            if (runs[i]!.len > best.len) best = runs[i]!;
        }
        return best.leaves;
    }

    /** Per-chunk 分句缓存（首末叶 + 长度校验，60ms 悬停零重复 splitZh/splitEn） */
    private cachedPdfSents(
        side: SaSide,
        seq: number,
    ): PdfSentCacheEntry | null {
        const leaves = this.seqLeafGroup(side, seq);
        if (!leaves?.length) return null;
        const key = `${side}:${seq}`;
        const hit = this.pdfSentCache.get(key);
        if (
            hit &&
            hit.len === leaves.length &&
            hit.first === leaves[0] &&
            hit.last === leaves[leaves.length - 1]
        ) {
            return hit;
        }
        const offs: number[] = [];
        let concat = "";
        for (const el of leaves) {
            offs.push(concat.length);
            concat += el.textContent ?? "";
        }
        if (!concat.length) return null;
        const sents = (side === "zh" ? splitZh : splitEn)(concat);
        if (!sents.length) return null;
        const entry: PdfSentCacheEntry = {
            first: leaves[0]!,
            last: leaves[leaves.length - 1]!,
            len: leaves.length,
            leaves,
            offs,
            concat,
            sents,
        };
        if (this.pdfSentCache.size > 256) this.pdfSentCache.clear();
        this.pdfSentCache.set(key, entry);
        return entry;
    }

    private pdfSentAt(
        dst: SaSide,
        seq: number,
        u: number,
    ): { pos: Pos; els: HTMLElement[] } | null {
        const c = this.cachedPdfSents(dst, seq);
        if (!c) return null;
        const target = clamp(u, 0, 1) * c.concat.length;
        const [s0, s1] =
            c.sents.find(([, e]) => e > target) ?? c.sents[c.sents.length - 1]!;
        const els = c.leaves.filter(
            (el, i) =>
                c.offs[i]! < s1 &&
                s0 < c.offs[i]! + (el.textContent ?? "").length,
        );
        if (!els.length) return null;
        const pg = els[0]!.closest("[data-page-number]");
        const page = Number(pg?.getAttribute("data-page-number"));
        const pr = pg?.getBoundingClientRect();
        if (!pg || !Number.isFinite(page) || !pr?.height) return null;
        const r = els[0]!.getBoundingClientRect();
        const pos: Pos = {
            page,
            fraction: clamp((r.top - pr.top) / pr.height, 0, 1),
        };
        if (pr.width > 0) pos.x = clamp((r.left - pr.left) / pr.width, 0, 1);
        return { pos, els };
    }

    private pdfSentUnder(
        side: SaSide,
        seq: number,
        t: Element,
    ): HTMLElement[] | null {
        const c = this.cachedPdfSents(side, seq);
        if (!c) return null;
        const hitIdx = c.leaves.findIndex((l) => l === t || l.contains(t));
        if (hitIdx < 0) return null;
        const lo = c.offs[hitIdx]!;
        const hi = lo + (c.leaves[hitIdx]!.textContent ?? "").length;
        const sent =
            c.sents.find(([s0, s1]) => s0 <= lo && hi <= s1) ??
            c.sents.find(([s0, s1]) => lo < s1 && s0 < hi);
        if (!sent) return null;
        const els = c.leaves.filter(
            (el, i) =>
                c.offs[i]! < sent[1] &&
                sent[0] < c.offs[i]! + (el.textContent ?? "").length,
        );
        return els.length ? els : null;
    }

    private jumpToBead(
        dst: SaSide,
        bead: string,
        _src: SaSide,
        from?: { x: number; y: number } | null,
    ): void {
        const st = this.sides.get(dst);
        if (!st?.body) return;
        const els = [...st.body.querySelectorAll(attrSel("data-bead", bead))];
        if (!els.length) return;
        const pre = st.capture?.() ?? null;
        const first = els[0] as HTMLElement;
        const sr = st.scroller.getBoundingClientRect();
        st.scroller.scrollTop +=
            first.getBoundingClientRect().top - sr.top - 12;
        this.flash(els);
        this.animLand(from ?? null, els);
        const post = st.capture?.() ?? null;
        this.deps.recordJump?.(dst, pre, post);
    }

    private jumpSeq(
        src: SaSide,
        seq: number,
        srcPosAt?: () => Pos | null,
        from?: { x: number; y: number } | null,
    ): boolean {
        const dst = other(src);
        const fb = this.fracInBlock(src, seq, srcPosAt);
        const u = fb?.u ?? null;
        const st = this.sides.get(dst);
        if (st?.body && this.deps.seqOfChunk) {
            const els = this.chunksForSeq(st, seq);
            if (els.length) {
                this.deps.navBegin?.();
                const pre = st.capture?.() ?? null;
                let first = els[0]!;
                let flashSet: Element[] = els;
                if (u != null) {
                    const cs = st.chunks.get(
                        first.getAttribute("data-chunk") ?? "",
                    );
                    const sent = cs?.sents.length
                        ? (cs.sents.find((s) => s.end > u * cs.concatLen) ??
                          cs.sents[cs.sents.length - 1]!)
                        : null;
                    const spans = sent
                        ? [
                              ...first.querySelectorAll(
                                  attrSel("data-sid", sent.sid),
                              ),
                          ]
                        : [];
                    if (spans.length) {
                        first = spans[0] as HTMLElement;
                        flashSet = spans;
                    }
                }
                const sr = st.scroller.getBoundingClientRect();
                st.scroller.scrollTop +=
                    first.getBoundingClientRect().top - sr.top - 12;
                this.flash(flashSet);
                this.animLand(from ?? null, flashSet);
                const post = st.capture?.() ?? null;
                this.deps.recordJump?.(dst, pre, post);
                return true;
            }
        }
        const sent = u != null ? this.pdfSentAt(dst, seq, u) : null;
        const pos =
            sent?.pos ??
            this.interpDst(dst, seq, u, fb?.span ?? null) ??
            this.deps.seqPos?.(seq, dst) ??
            null;
        if (!pos || !this.deps.pdfDest || !this.deps.pdfJump) return false;
        this.deps.navBegin?.();
        this.pdfJumpFlash(
            dst,
            pos,
            seq,
            from,
            u != null ? { seq, u, els: sent?.els } : undefined,
        );
        return true;
    }

    private lookupLand(
        side: SaSide,
        seq: number,
    ): {
        lands: readonly { seq: number; pos: Pos }[];
        idx: number;
        hasCol(page: number): boolean;
    } | null {
        const si = this.deps.seqIndex?.(side);
        if (si) {
            const idx = si.idxBySeq.get(seq);
            if (idx === undefined) return null;
            return {
                lands: si.lands,
                idx,
                hasCol: (page) => si.colsByPage.has(page),
            };
        }
        const lands = this.deps.seqLands?.(side);
        if (!lands?.length) return null;
        const idx = lands.findIndex((l) => l.seq === seq);
        if (idx < 0) return null;
        return {
            lands,
            idx,
            hasCol: (page) => pageHasCol(lands, page),
        };
    }

    private fracInBlock(
        src: SaSide,
        seq: number,
        srcPosAt?: () => Pos | null,
    ): { u: number; span: number } | null {
        if (!srcPosAt) return null;
        const hit = this.lookupLand(src, seq);
        if (!hit || hit.idx + 1 >= hit.lands.length) return null;
        const p0 = srcPosAt();
        if (!p0) return null;
        const sp = hit.lands[hit.idx]!.pos;
        const onRow =
            p0.x != null &&
            sp.x != null &&
            sp.x1 != null &&
            p0.fraction - sp.fraction >= -ROW_UP &&
            p0.fraction - sp.fraction <= ROW_DOWN &&
            p0.x >= sp.x - ROW_EPSX &&
            p0.x <= sp.x1 + ROW_EPSX;
        const p = onRow
            ? { ...p0, x: sp.x }
            : colOf(p0) === 1 && !hit.hasCol(p0.page)
              ? { ...p0, x: 0 }
              : p0;
        const a = roLin(sp);
        const d = roLin(hit.lands[hit.idx + 1]!.pos) - a;
        if (d === 0) return null;
        return { u: clamp((roLin(p) - a) / d, 0, 1), span: d };
    }

    private interpDst(
        dst: SaSide,
        seq: number,
        u: number | null,
        srcSpan: number | null = null,
    ): Pos | null {
        if (u == null) return null;
        const hit = this.lookupLand(dst, seq);
        if (!hit || hit.idx + 1 >= hit.lands.length) return null;
        const pa = hit.lands[hit.idx]!.pos;
        const pb = hit.lands[hit.idx + 1]!.pos;
        let dDst = roLin(pb) - roLin(pa);
        if (srcSpan != null && srcSpan > 0) {
            const lenSrc = this.deps.chunkLen?.(seq, other(dst)) ?? 0;
            const lenDst = this.deps.chunkLen?.(seq, dst) ?? 0;
            if (lenSrc > 0 && lenDst > 0) {
                const r = (lenDst / lenSrc) * (dst === "zh" ? 2.0 : 0.5);
                const estDst = srcSpan * r;
                const estSrc = r > 0 ? dDst / r : dDst;
                u = clamp(
                    (u * srcSpan) / Math.max(1e-9, Math.min(srcSpan, estSrc)),
                    0,
                    1,
                );
                dDst = Math.min(dDst, estDst);
            }
        }
        const y = roLin(pa) + u * dDst;
        const page = Math.floor(y);
        const s = y - page;
        const col = s >= 0.5 ? 1 : 0;
        const out: Pos = {
            page,
            fraction: clamp((s - col * 0.5) * 2, 0, 0.999),
        };
        const x =
            pa.x != null && pb.x != null
                ? pa.x + u * (pb.x - pa.x)
                : (pa.x ?? pb.x);
        if (x != null) out.x = clamp(x, 0, 1);
        return out;
    }

    private jumpSidToPdf(
        src: SaSide,
        sp: Element,
        from?: { x: number; y: number } | null,
    ): void {
        const dst = other(src);
        if (!this.pdfTargets.has(dst) && !this.deps.pdfJump) return;
        const key = sp.closest("[data-chunk]")?.getAttribute("data-chunk");
        const seq = key != null ? (this.deps.seqOfChunk?.(key) ?? null) : null;
        const sidP = this.sidPos(src, sp);
        const u = sidP?.fraction ?? null;
        const sent =
            seq != null && u != null ? this.pdfSentAt(dst, seq, u) : null;
        const sPos =
            seq != null
                ? (sent?.pos ??
                  this.interpDst(dst, seq, u) ??
                  this.deps.seqPos?.(seq, dst) ??
                  null)
                : null;
        if (sPos && this.deps.pdfDest && this.deps.pdfJump) {
            this.pdfJumpFlash(
                dst,
                sPos,
                seq,
                from,
                seq != null && u != null
                    ? { seq, u, els: sent?.els }
                    : undefined,
            );
            return;
        }
        if (!this.deps.mapPos || !this.deps.pdfDest || !this.deps.pdfJump)
            return;
        if (!sidP) return;
        this.pdfJumpFlash(dst, this.deps.mapPos(sidP, src), null, from);
    }

    private jumpPosToPdf(
        src: SaSide,
        pos: Pos,
        from?: { x: number; y: number } | null,
    ): void {
        const dst = other(src);
        if (!this.pdfTargets.has(dst) && !this.deps.pdfJump) return;
        if (!this.deps.mapPos || !this.deps.pdfDest || !this.deps.pdfJump)
            return;
        this.deps.navBegin?.();
        this.pdfJumpFlash(dst, this.deps.mapPos(pos, src), null, from);
    }

    jumpToPeer(bead: string, src: SaSide): void {
        this.deps.navBegin?.();
        this.jumpToBead(other(src), bead, src);
    }

    private sidPos(side: SaSide, sp: Element): Pos | null {
        const st = this.sides.get(side);
        if (!st) return null;
        const sid = sp.getAttribute("data-sid");
        const chunk = sp.closest("[data-chunk]");
        const key = chunk?.getAttribute("data-chunk");
        const cs = key == null ? null : st.chunks.get(key);
        if (!sid || !cs) return null;
        const sent = cs.sents.find((s) => s.sid === sid);
        if (!sent) return null;
        const pages = st.body.querySelectorAll("[data-chunk]");
        let idx = 0;
        for (let p = 0; p < pages.length; p++)
            if (pages[p] === cs.el) {
                idx = p + 1;
                break;
            }
        if (!idx) return null;
        return {
            page: idx,
            fraction: cs.concatLen > 0 ? sent.start / cs.concatLen : 0,
        };
    }
}

const keyOf = (cs: ChunkState): string =>
    cs.el.getAttribute("data-chunk") ?? "";
