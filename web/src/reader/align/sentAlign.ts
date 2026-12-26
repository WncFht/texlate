/**
 * 句级双语对位会话控制器：负责 DOM 句段注入、悬停联动高亮、点击跨栏跳转与闪烁反馈。
 * 纯对位与插值算法位于 ./sentAlignCore。
 */

import type { Pos } from "../logic/alignment";
import { forEachSliced } from "../logic/sync";
import type { SeqIndex } from "../pdf/pdfSeq";
import { injectSentSpans, stripSentSpans, type SentInfo } from "./sentInject";
import type { SaSide } from "./sentSeg";
import {
    alignBeads,
    buildPdfSentEntry,
    clamp,
    computeFracInBlock,
    computeInterpDst,
    groupSeqLeaves,
    lookupSeqLand,
    otherSide,
    selectPdfSentAt,
    selectPdfSentUnder,
    type Bead,
    type PdfSentCacheEntry,
} from "./sentAlignCore";

export type { SaSide, SentSpan } from "./sentSeg";
export { sentLen, splitEn, splitZh } from "./sentSeg";
export type { SentInfo } from "./sentInject";
export { injectSentSpans, stripSentSpans } from "./sentInject";
export { alignBeads, type Bead } from "./sentAlignCore";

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
    /** O(1) seq → DOM [data-chunk] 元素集，避免悬停或点击时全量扫描 DOM */
    seqToChunkEls: Map<number, HTMLElement[]>;
    mo: MutationObserver | null;
    timer: number;
    dirty: Set<Element>;
    detach: (() => void)[];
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
            const alive = cached.filter(
                (e) => e.isConnected && st.body.contains(e),
            );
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
        const dst = otherSide(side);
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
        const os = this.sides.get(otherSide(side));
        if (os)
            for (const cs of os.chunks.values())
                this.writeBeads(otherSide(side), cs, null);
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
                : otherSide(side)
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
            if (q != null && otherSide(s) === side)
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
            const os = this.sides.get(otherSide(side));
            if (os) {
                this.peerEls = [
                    ...os.body.querySelectorAll(attrSel("data-bead", bead)),
                ];
                for (const el of this.peerEls) el.classList.add("sa-peer");
            }
        }
        if (
            this.pdfTargets.has(otherSide(side)) &&
            this.deps.seqOfChunk &&
            this.deps.pdfHover
        ) {
            const ck = block.getAttribute("data-chunk");
            const seq = ck ? this.deps.seqOfChunk(ck) : null;
            const dst = otherSide(side);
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
                ? `${st.body.contains(to) ? side : otherSide(side)}|${to.getAttribute("data-sid")}|${to.getAttribute("data-bead") ?? ""}`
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
            const dst = otherSide(side);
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

    /** Per-chunk 分句缓存，避免高频悬停重复切句。 */
    private cachedPdfSents(
        side: SaSide,
        seq: number,
    ): PdfSentCacheEntry | null {
        const all = this.deps.pdfSeqLeaves?.(side, seq);
        if (!all?.length) return null;
        const anchorPage = this.deps.seqPos?.(seq, side)?.page ?? null;
        const leaves = groupSeqLeaves(all, anchorPage);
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
        const entry = buildPdfSentEntry(side, leaves);
        if (!entry) return null;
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
        const els = selectPdfSentAt(c, u);
        if (!els?.length) return null;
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
        return selectPdfSentUnder(c, hitIdx);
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
        const dst = otherSide(src);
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

    private fracInBlock(
        src: SaSide,
        seq: number,
        srcPosAt?: () => Pos | null,
    ): { u: number; span: number } | null {
        if (!srcPosAt) return null;
        const hit = lookupSeqLand(
            seq,
            this.deps.seqIndex?.(src),
            this.deps.seqLands?.(src),
        );
        if (!hit) return null;
        const p0 = srcPosAt();
        if (!p0) return null;
        return computeFracInBlock(hit, p0);
    }

    private interpDst(
        dst: SaSide,
        seq: number,
        u: number | null,
        srcSpan: number | null = null,
    ): Pos | null {
        if (u == null) return null;
        const hit = lookupSeqLand(
            seq,
            this.deps.seqIndex?.(dst),
            this.deps.seqLands?.(dst),
        );
        if (!hit) return null;
        const lenSrc = this.deps.chunkLen?.(seq, otherSide(dst)) ?? 0;
        const lenDst = this.deps.chunkLen?.(seq, dst) ?? 0;
        return computeInterpDst(hit, dst, u, srcSpan, lenSrc, lenDst);
    }

    private jumpSidToPdf(
        src: SaSide,
        sp: Element,
        from?: { x: number; y: number } | null,
    ): void {
        const dst = otherSide(src);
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
        const dst = otherSide(src);
        if (!this.pdfTargets.has(dst) && !this.deps.pdfJump) return;
        if (!this.deps.mapPos || !this.deps.pdfDest || !this.deps.pdfJump)
            return;
        this.deps.navBegin?.();
        this.pdfJumpFlash(dst, this.deps.mapPos(pos, src), null, from);
    }

    jumpToPeer(bead: string, src: SaSide): void {
        this.deps.navBegin?.();
        this.jumpToBead(otherSide(src), bead, src);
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
