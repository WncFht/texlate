/**
 * 句级双语对位会话控制器：负责 DOM 句段注入、悬停联动高亮、点击跨栏跳转、
 * 统一 DP 句组对位（DOM↔DOM / PDF↔PDF / DOM↔PDF / PDF↔DOM）、单栏自动分栏与持久对位高亮。
 * 纯对位与插值算法位于 ./sentAlignCore。
 */

import type { Pos } from "../logic/alignment";
import { forEachSliced } from "../logic/sync";
import type { SeqIndex } from "../pdf/pdfSeq";
import { injectSentSpans, stripSentSpans, type SentInfo } from "./sentInject";
import { sentLen, type SaSide } from "./sentSeg";
import {
    alignBeads,
    buildPdfSentEntry,
    clamp,
    computeFracInBlock,
    computeInterpDst,
    extractSentAnchors,
    groupSeqLeaves,
    lookupSeqLand,
    otherSide,
    selectPdfSentAt,
    type Bead,
    type PdfSentCacheEntry,
    type SentAnchor,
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

const computeViewportFrac = (
    srcY: number,
    container: Element | null,
): number | undefined => {
    if (!container) return undefined;
    const r = container.getBoundingClientRect();
    if (!(r.height > 0)) return undefined;
    return clamp((srcY - r.top) / r.height, 0.18, 0.72);
};

const domAnchorsForChunk = (
    el: Element,
    sents: readonly SentInfo[],
): SentAnchor[] => {
    const bySid = new Map<string, string>();
    for (const sp of el.querySelectorAll(
        "span.ens[data-sid], span.zhs[data-sid]",
    )) {
        const sid = sp.getAttribute("data-sid");
        if (!sid) continue;
        bySid.set(sid, (bySid.get(sid) ?? "") + (sp.textContent ?? ""));
    }
    return sents.map((s) => extractSentAnchors(bySid.get(s.sid) ?? ""));
};

const pdfSentRangeEls = (
    entry: PdfSentCacheEntry,
    k0: number,
    k1: number,
): HTMLElement[] => {
    if (k0 < 0 || k1 <= k0 || k0 >= entry.sents.length) return [];
    const s0 = entry.sents[k0]![0];
    const s1 = entry.sents[Math.min(k1, entry.sents.length) - 1]![1];
    return entry.leaves.filter(
        (el, i) =>
            entry.offs[i]! < s1 &&
            s0 < entry.offs[i]! + (el.textContent ?? "").length,
    );
};

const posOfPdfEls = (els: readonly HTMLElement[]): Pos | null => {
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
    return pos;
};

const sentIdxUnderEntry = (entry: PdfSentCacheEntry, t: Element): number => {
    const hitIdx = entry.leaves.findIndex((l) => l === t || l.contains(t));
    if (hitIdx < 0 || hitIdx >= entry.leaves.length) return -1;
    const lo = entry.offs[hitIdx]!;
    const hi = lo + (entry.leaves[hitIdx]!.textContent ?? "").length;
    const exact = entry.sents.findIndex(([s0, s1]) => s0 <= lo && hi <= s1);
    if (exact >= 0) return exact;
    return entry.sents.findIndex(([s0, s1]) => lo < s1 && s0 < hi);
};

const mapSentIdxViaBeads = (
    beads: readonly Bead[],
    srcSide: SaSide,
    srcIdx: number,
): [number, number] | null => {
    const bead = beads.find((b) =>
        srcSide === "en"
            ? srcIdx >= b.en0 && srcIdx < b.en1
            : srcIdx >= b.zh0 && srcIdx < b.zh1,
    );
    if (!bead) return null;
    const dst0 = srcSide === "en" ? bead.zh0 : bead.en0;
    const dst1 = srcSide === "en" ? bead.zh1 : bead.en1;
    return dst0 < dst1 ? [dst0, dst1] : null;
};

interface ChunkState {
    el: Element;
    sents: SentInfo[];
    lens: number[];
    anchors: SentAnchor[];
    concatLen: number;
    beadList: Bead[] | null;
}

interface CachedPdfSents {
    entry: PdfSentCacheEntry;
    lens: number[];
    anchors: SentAnchor[];
    hadRects: boolean;
}

interface PdfSentHit {
    cached: CachedPdfSents;
    idx: number;
    els: HTMLElement[];
}

interface SentPairRef {
    seq: number;
    u: number | null;
    srcSentIdx?: number;
    srcPdf?: CachedPdfSents;
    srcDom?: ChunkState;
    els?: HTMLElement[];
}

interface SeqBeadCacheEntry {
    enRef: object;
    zhRef: object;
    beads: Bead[];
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

type JumpSeqPlan =
    | {
          kind: "dom";
          src: SaSide;
          dst: SaSide;
          seq: number;
          srcSent: PdfSentHit | null;
          u: number | null;
      }
    | {
          kind: "pdf";
          src: SaSide;
          dst: SaSide;
          seq: number;
          pos: Pos;
          hadLeafPos: boolean;
          srcEls?: Element[];
          sentRef?: SentPairRef;
      };

export interface SentAlignDeps {
    navBegin?(): void;
    /** 句级跳转落定后通知同步引擎锁死反向同步，防止 1px 回弹 */
    onJumpSettled?(): void;
    /** 若目标侧当前隐藏（单栏原文/译文模式），自动切双栏并等待布局完成 */
    ensureDstVisible?(dst: SaSide): Promise<void> | void;
    recordJump?(dst: SaSide, pre: Pos | null, post: Pos | null): void;
    mapPos?(pos: Pos, from: SaSide): Pos;
    pdfDest?(
        dst: SaSide,
        pos: Pos,
        viewportFrac?: number,
    ): unknown[] | Promise<unknown[] | null>;
    pdfJump?(
        dst: SaSide,
        dest: unknown[],
    ): Promise<{ pre: Pos; post: Pos } | null>;
    pdfScroller?(dst: SaSide): HTMLElement | null;
    waitForPageTextLayer?(
        dst: SaSide,
        page: number,
        timeoutMs?: number,
    ): Promise<boolean>;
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
    /** 是否自行监听 document Escape 清除持久高亮（接入统一 EscStack 时置 false，默认 true） */
    handleEsc?: boolean;
}

const DEFAULT_FLASH_MS = 900;
const DRAG_GUARD_PX = 5;
const TEXTLAYER_WAIT_MS = 1500;
const FINE_ADJUST_PX = 12;

export class SentAlignSession {
    private sides = new Map<SaSide, SideState>();
    private pdfTargets = new Set<SaSide>();
    private pdfClickDetach = new Map<SaSide, () => void>();
    private pdfHoverDetach = new Map<SaSide, () => void>();
    private pdfHoverCur = new Map<SaSide, number | null>();
    private pdfHoverPos = new Map<SaSide, Pos | null>();
    private pdfPeerSentEls: HTMLElement[] | null = null;
    private pdfPeerSide: SaSide | null = null;
    private pdfSentCache = new Map<string, CachedPdfSents>();
    private seqBeadCache = new Map<number, SeqBeadCacheEntry>();
    private hotEls: Element[] = [];
    private peerEls: Element[] = [];
    private activeEls: Element[] = [];
    private lastKey = "";
    private flashEls: Element[] = [];
    private flashTimer = 0;
    private flashGen = 0;
    private jumpGen = 0;
    private retryTimers = new Set<number>();
    private keyBound = false;

    constructor(private deps: SentAlignDeps = {}) {}

    private onKeyDown = (e: KeyboardEvent): void => {
        if (e.key === "Escape" && this.activeEls.length) {
            this.clearActive();
        }
    };

    private ensureKeyListener(): void {
        if (
            this.deps.handleEsc === false ||
            this.keyBound ||
            typeof document === "undefined"
        )
            return;
        document.addEventListener("keydown", this.onKeyDown);
        this.keyBound = true;
    }

    private detachKeyListener(): void {
        if (!this.keyBound || typeof document === "undefined") return;
        document.removeEventListener("keydown", this.onKeyDown);
        this.keyBound = false;
    }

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
        this.ensureKeyListener();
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
        this.ensureKeyListener();
        this.pdfTargets.add(side);
    }

    mountPdfClickSource(
        side: SaSide,
        el: HTMLElement,
        posAtPoint: (x: number, y: number) => Pos | null,
        seqAtPoint?: (x: number, y: number) => number | null,
    ): void {
        this.ensureKeyListener();
        this.pdfClickDetach.get(side)?.();
        let downPt: { x: number; y: number } | null = null;
        const onPointerDown = (e: PointerEvent) => {
            downPt = { x: e.clientX, y: e.clientY };
        };
        const onPointerCancel = () => {
            downPt = null;
        };
        const onClick = (e: MouseEvent) => {
            if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
            const dp = downPt;
            downPt = null;
            if (
                dp &&
                Math.hypot(e.clientX - dp.x, e.clientY - dp.y) > DRAG_GUARD_PX
            )
                return;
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
            // 优先通过 e.target 命中源侧句子，与 hover 100% 同口径；仅当落空时退回 fracInBlock 分位
            const srcSent =
                seq != null && t != null
                    ? this.pdfSentUnderInfo(side, seq, t)
                    : null;
            const srcRect = srcSent?.els[0]?.getBoundingClientRect();
            const srcY =
                srcRect && (srcRect.height > 0 || srcRect.width > 0)
                    ? srcRect.top
                    : e.clientY;
            const viewportFrac = computeViewportFrac(srcY, el);
            const dst = otherSide(side);

            if (seq != null) {
                const plan = this.planJumpSeq(side, seq, posAt, srcSent);
                if (plan) {
                    const from = this.animPress(e.clientX, e.clientY);
                    this.withDstVisible(dst, () =>
                        this.execJumpSeq(plan, from, viewportFrac),
                    );
                    return;
                }
            }
            const pos = posAt();
            if (!pos) {
                this.clearActive();
                return;
            }
            if (!this.canJumpPosToPdf(dst)) {
                this.clearActive();
                return;
            }
            const from = this.animPress(e.clientX, e.clientY);
            this.withDstVisible(dst, () =>
                this.jumpPosToPdf(side, pos, from, viewportFrac, srcSent?.els),
            );
        };
        el.addEventListener("pointerdown", onPointerDown);
        el.addEventListener("pointercancel", onPointerCancel);
        el.addEventListener("click", onClick);
        this.pdfClickDetach.set(side, () => {
            el.removeEventListener("pointerdown", onPointerDown);
            el.removeEventListener("pointercancel", onPointerCancel);
            el.removeEventListener("click", onClick);
        });
    }

    mountPdfHoverSource(
        side: SaSide,
        el: HTMLElement,
        seqAtPoint: (
            x: number,
            y: number,
            target?: Element | null,
        ) => number | null,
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
                this.armPdfPeer(side, null, null, null);
                return;
            }
            const srcSent =
                t != null ? this.pdfSentUnderInfo(side, seq, t) : null;
            if (srcSent?.els.length && this.deps.pdfTintEls) {
                if (!sameEls(srcSent.els, lastHotEls, "sa-hot")) {
                    this.deps.pdfTintEls(side, srcSent.els, "sa-hot");
                    lastHotEls = srcSent.els;
                }
            } else {
                lastHotEls = null;
                this.deps.pdfHover?.(side, seq, pos, "sa-hot");
            }
            this.armPdfPeer(side, seq, pos, srcSent);
        };
        const resolve = (x: number, y: number, t: Element | null) => {
            last = Date.now();
            if (t?.closest?.("a, button, .cite-card, .usage-card")) {
                setSeq(null, null, null);
                return;
            }
            const seq = seqAtPoint(x, y, t);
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
        srcSent: PdfSentHit | null,
    ): void {
        const dst = otherSide(side);
        if (seq == null) {
            for (const e of this.peerEls) e.classList.remove("sa-peer");
            this.peerEls = [];
            this.clearPdfPeerTint(dst);
            return;
        }
        const u = srcSent
            ? this.sentFracOf(srcSent)
            : (this.fracInBlock(side, seq, pos ? () => pos : undefined)?.u ??
              null);
        if (this.pdfTargets.has(dst)) {
            const sent = this.resolveDstPdfSent(side, dst, seq, {
                seq,
                u,
                srcSentIdx: srcSent?.idx,
                srcPdf: srcSent?.cached,
            });
            if (sent?.els.length && this.deps.pdfTintEls) {
                if (!sameEls(sent.els, this.pdfPeerSentEls, "sa-peer")) {
                    this.deps.pdfTintEls(dst, sent.els, "sa-peer");
                    this.pdfPeerSentEls = sent.els;
                    this.pdfPeerSide = dst;
                }
            } else {
                this.pdfPeerSentEls = null;
                this.pdfPeerSide = null;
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
        let peerEls = this.resolveDstDomSent(side, st, chunks, seq, {
            srcSentIdx: srcSent?.idx,
            srcPdf: srcSent?.cached,
            u,
        });
        if (!peerEls.length) {
            peerEls = chunks.flatMap((e) => [
                ...e.querySelectorAll("span.ens[data-sid], span.zhs[data-sid]"),
            ]);
        }
        this.pdfPeerSentEls = null;
        this.pdfPeerSide = null;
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
        for (const k of [...this.pdfSentCache.keys()]) {
            if (k.startsWith(`${side}:`)) this.pdfSentCache.delete(k);
        }
        this.seqBeadCache.clear();
        this.clearActive();
        const st = this.sides.get(side);
        if (st) {
            for (const d of st.detach) d();
            st.mo?.disconnect();
            window.clearTimeout(st.timer);
            this.clearHot();
            for (const cs of st.chunks.values()) stripSentSpans(cs.el);
            this.sides.delete(side);
            const os = this.sides.get(otherSide(side));
            if (os)
                for (const cs of os.chunks.values())
                    this.writeBeads(otherSide(side), cs, null);
        }
        this.pdfTargets.delete(side);
        if (
            this.sides.size === 0 &&
            this.pdfTargets.size === 0 &&
            this.pdfClickDetach.size === 0 &&
            this.pdfHoverDetach.size === 0
        ) {
            this.detachKeyListener();
        }
    }

    destroy(): void {
        for (const s of ["en", "zh"] as const) this.unmountSide(s);
        this.detachKeyListener();
        window.clearTimeout(this.flashTimer);
        for (const id of this.retryTimers) window.clearTimeout(id);
        this.retryTimers.clear();
        this.clearFlash();
        this.clearActive();
        this.flashGen++;
        this.jumpGen++;
        this.pdfSentCache.clear();
        this.seqBeadCache.clear();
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
        const lens = sents.map((s) => s.len);
        const anchors = domAnchorsForChunk(el, sents);
        st.chunks.set(key, {
            el,
            sents,
            lens,
            anchors,
            concatLen,
            beadList: null,
        });
        const seq = this.deps.seqOfChunk?.(key);
        if (seq != null) {
            this.seqBeadCache.delete(seq);
            if (el instanceof HTMLElement) {
                const arr = st.seqToChunkEls.get(seq) ?? [];
                const next = arr.filter((e) => e.isConnected && e !== el);
                next.push(el);
                st.seqToChunkEls.set(seq, next);
            }
        }
        this.pruneDisconnectedActive();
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
                this.armPdfPeer(s, q, this.pdfHoverPos.get(s) ?? null, null);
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
            if (seq != null) {
                st.seqToChunkEls.delete(seq);
                this.seqBeadCache.delete(seq);
            }
            this.alignChunk(key);
        }
    }

    private alignChunk(key: string): void {
        const e = this.sides.get("en")?.chunks.get(key);
        const z = this.sides.get("zh")?.chunks.get(key);
        const beads =
            e && z && e.sents.length && z.sents.length
                ? alignBeads(e.lens, z.lens, undefined, {
                      enAnchors: e.anchors,
                      zhAnchors: z.anchors,
                  })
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
        const dst = otherSide(side);
        if (bead) {
            const os = this.sides.get(dst);
            if (os) {
                this.peerEls = [
                    ...os.body.querySelectorAll(attrSel("data-bead", bead)),
                ];
                for (const el of this.peerEls) el.classList.add("sa-peer");
            }
        }
        // DOM→PDF 悬停：优先按 DP alignBeads（或分位 u）精准高亮目标句叶，避免整段 25 行全亮
        if (this.pdfTargets.has(dst) && this.deps.seqOfChunk) {
            const ck = block.getAttribute("data-chunk");
            const seq = ck ? this.deps.seqOfChunk(ck) : null;
            if (seq != null) {
                const cs = ck != null ? (st.chunks.get(ck) ?? null) : null;
                const srcIdx = cs
                    ? cs.sents.findIndex((s) => s.sid === sid)
                    : -1;
                const sentInfo = srcIdx >= 0 ? cs!.sents[srcIdx]! : null;
                const u =
                    cs && sentInfo && cs.concatLen > 0
                        ? sentInfo.start / cs.concatLen
                        : null;
                const sent = this.resolveDstPdfSent(side, dst, seq, {
                    seq,
                    u,
                    srcSentIdx: srcIdx >= 0 ? srcIdx : undefined,
                    srcDom: cs ?? undefined,
                });
                if (sent?.els.length && this.deps.pdfTintEls) {
                    if (!sameEls(sent.els, this.pdfPeerSentEls, "sa-peer")) {
                        this.deps.pdfTintEls(dst, sent.els, "sa-peer");
                        this.pdfPeerSentEls = sent.els;
                        this.pdfPeerSide = dst;
                    }
                    return;
                }
            }
            this.pdfPeerSentEls = null;
            this.pdfPeerSide = null;
            this.deps.pdfHover?.(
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
            const me = e as MouseEvent;
            if (me.metaKey || me.ctrlKey || me.altKey || me.shiftKey) return;
            const t = e.target as Element | null;
            if (
                t?.closest?.(
                    "a, button, [data-ph], math, .katex, mjx-container",
                )
            )
                return;
            const sel = st.body.ownerDocument?.getSelection?.();
            if (sel && !sel.isCollapsed) return;
            const sp =
                t?.closest?.("span.ens[data-sid], span.zhs[data-sid]") ?? null;
            if (!sp) {
                this.clearActive();
                return;
            }
            const sid = sp.getAttribute("data-sid");
            const block = sp.closest("[data-chunk]") ?? st.body;
            const srcEls = sid
                ? [...block.querySelectorAll(attrSel("data-sid", sid))]
                : [sp];
            const spRect = sp.getBoundingClientRect();
            const srcY =
                spRect.height > 0 || spRect.width > 0
                    ? spRect.top
                    : me.clientY;
            const viewportFrac = computeViewportFrac(srcY, st.scroller);
            const dst = otherSide(side);
            if (this.sides.get(dst)?.body) {
                const bead = sp.getAttribute("data-bead");
                if (!bead) return;
                const from = this.animPress(me.clientX, me.clientY);
                this.withDstVisible(dst, () => {
                    this.deps.navBegin?.();
                    this.jumpToBead(dst, bead, side, from, viewportFrac, srcEls);
                });
                return;
            }
            if (!this.pdfTargets.has(dst) && !this.deps.pdfJump) return;
            const from = this.animPress(me.clientX, me.clientY);
            this.withDstVisible(dst, () => {
                this.deps.navBegin?.();
                this.jumpSidToPdf(side, sp, from, viewportFrac, srcEls);
            });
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

    private clearPdfPeerTint(dst: SaSide): void {
        const hadTint = this.pdfPeerSentEls != null;
        this.pdfPeerSentEls = null;
        this.pdfPeerSide = null;
        if (this.deps.pdfHover) {
            this.deps.pdfHover(dst, null, null, "sa-peer");
        } else if (hadTint) {
            this.deps.pdfTintEls?.(dst, [], "sa-peer");
        }
    }

    private clearHot(): void {
        for (const el of this.hotEls) el.classList.remove("sa-hot");
        for (const el of this.peerEls) el.classList.remove("sa-peer");
        this.hotEls = [];
        this.peerEls = [];
        const prevPdfSide = this.pdfPeerSide;
        const hadPdfTint = this.pdfPeerSentEls != null;
        this.pdfPeerSentEls = null;
        this.pdfPeerSide = null;
        this.lastKey = "";
        if (this.deps.pdfHover) {
            this.deps.pdfHover("en", null, null, "sa-peer");
            this.deps.pdfHover("zh", null, null, "sa-peer");
        } else if (hadPdfTint && prevPdfSide) {
            this.deps.pdfTintEls?.(prevPdfSide, [], "sa-peer");
        }
    }

    private clearFlash(): void {
        for (const el of this.flashEls) el.classList.remove("sa-flash");
        this.flashEls = [];
    }

    /** 当前是否存在持久化对位高亮（先剪枝断连元素，供统一 EscStack 判定） */
    hasActive(): boolean {
        this.pruneDisconnectedActive();
        return this.activeEls.length > 0;
    }

    /** 清除源/目标双侧持久化对位高亮（Esc / 点击空白 / 下一次跳转 / 销毁） */
    clearActive(): void {
        for (const el of this.activeEls) el.classList.remove("sa-active");
        this.activeEls = [];
    }

    private pruneDisconnectedActive(): void {
        if (!this.activeEls.length) return;
        this.activeEls = this.activeEls.filter((el) => el.isConnected);
    }

    private setActive(
        srcEls: readonly Element[] | null | undefined,
        dstEls: readonly Element[] | null | undefined,
    ): void {
        this.clearActive();
        const seen = new Set<Element>();
        for (const group of [srcEls, dstEls]) {
            if (!group) continue;
            for (const el of group) {
                if (seen.has(el)) continue;
                seen.add(el);
                el.classList.add("sa-active");
                this.activeEls.push(el);
            }
        }
    }

    private withDstVisible(dst: SaSide, fn: () => void): void {
        const gen = ++this.jumpGen;
        const wait = this.deps.ensureDstVisible?.(dst);
        if (wait && typeof (wait as Promise<void>).then === "function") {
            void (wait as Promise<void>).then(() => {
                if (gen !== this.jumpGen) return;
                fn();
            });
            return;
        }
        fn();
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
            this.deps.flashMs ?? DEFAULT_FLASH_MS,
        );
    }

    private scrollDomTo(
        scroller: HTMLElement,
        target: Element,
        viewportFrac?: number,
    ): void {
        const sr = scroller.getBoundingClientRect();
        const targetY =
            sr.height > 0
                ? sr.top + sr.height * (viewportFrac ?? 0.25)
                : sr.top + 12;
        const delta = target.getBoundingClientRect().top - targetY;
        scroller.scrollTop = Math.max(0, scroller.scrollTop + delta);
    }

    private adjustPdfScroll(
        dst: SaSide,
        els: readonly Element[],
        viewportFrac?: number,
    ): void {
        const scroller = this.deps.pdfScroller?.(dst);
        if (!scroller || !els.length) return;
        const sr = scroller.getBoundingClientRect();
        if (!(sr.height > 0)) return;
        const hr = els[0]!.getBoundingClientRect();
        if (!(hr.height > 0 || hr.width > 0)) return;
        const wantY = sr.top + sr.height * (viewportFrac ?? 0.25);
        const dy = hr.top - wantY;
        if (Math.abs(dy) > FINE_ADJUST_PX) {
            scroller.scrollTop = Math.max(0, scroller.scrollTop + dy);
        }
    }

    private pdfJumpFlash(
        src: SaSide,
        dst: SaSide,
        pos: Pos,
        seq?: number | null,
        from?: { x: number; y: number } | null,
        sent?: SentPairRef,
        viewportFrac?: number,
        srcEls?: Element[],
    ): void {
        const gen = ++this.flashGen;
        void (async () => {
            const dest = await Promise.resolve(
                this.deps.pdfDest!(dst, pos, viewportFrac),
            );
            if (!dest || gen !== this.flashGen) return;
            const r = await this.deps.pdfJump!(dst, dest);
            if (!r || gen !== this.flashGen) return;
            this.deps.onJumpSettled?.();
            this.deps.recordJump?.(dst, r.pre, r.post);

            const resolveHits = (): HTMLElement[] | undefined => {
                if (!sent) return undefined;
                const resolved = this.resolveDstPdfSent(src, dst, sent.seq, sent);
                if (resolved?.els.length) return resolved.els;
                if (sent.els?.length && sent.els[0]!.isConnected) {
                    return sent.els;
                }
                return undefined;
            };

            const finishSent = (hits: HTMLElement[]) => {
                this.adjustPdfScroll(dst, hits, viewportFrac);
                this.deps.onJumpSettled?.();
                this.deps.pdfFlashEls?.(dst, hits);
                this.setActive(srcEls, hits);
                this.animLand(from ?? null, hits);
            };

            if (sent) {
                let hits = resolveHits();
                // 目标页 textLayer 尚未渲染时，事件驱动等待 textlayerrendered（替代盲目定时重试）
                if (!hits?.length && this.deps.waitForPageTextLayer) {
                    const targetPage = pos.page || r.post.page;
                    await this.deps.waitForPageTextLayer(
                        dst,
                        targetPage,
                        TEXTLAYER_WAIT_MS,
                    );
                    if (gen !== this.flashGen) return;
                    hits = resolveHits();
                }
                if (hits?.length && this.deps.pdfFlashEls) {
                    finishSent(hits);
                    return;
                }
                let els = this.deps.pdfFlash?.(dst, pos);
                if (!els?.length && seq != null) {
                    els = this.deps.pdfFlashSeq?.(dst, seq, pos);
                }
                if (els?.length) {
                    this.setActive(srcEls, els);
                    this.animLand(from ?? null, els);
                    return;
                }
                if (srcEls?.length) this.setActive(srcEls, undefined);
                // 仅在测试桩未注入 waitForPageTextLayer 时保留一次短回退重试
                if (!this.deps.waitForPageTextLayer) {
                    const tid = window.setTimeout(() => {
                        this.retryTimers.delete(tid);
                        if (gen !== this.flashGen) return;
                        const late = resolveHits();
                        if (late?.length && this.deps.pdfFlashEls) {
                            this.flashGen++;
                            finishSent(late);
                        }
                    }, 160);
                    this.retryTimers.add(tid);
                }
                return;
            }

            let els: Element[] | undefined;
            if (this.deps.pdfFlashSeq && seq != null) {
                els = this.deps.pdfFlashSeq(dst, seq, pos);
            } else {
                els = this.deps.pdfFlash?.(dst, pos);
            }
            if (els?.length || srcEls?.length) {
                this.setActive(srcEls, els);
            }
            this.animLand(from ?? null, els ?? undefined);
        })().catch(() => {});
    }

    /** Per-chunk PDF 分句与锚点缓存；复用前校验 isConnected 防止 PDF.js 重绘后陈旧引用。 */
    private cachedPdfSents(side: SaSide, seq: number): CachedPdfSents | null {
        const all = this.deps.pdfSeqLeaves?.(side, seq);
        if (!all?.length) return null;
        const anchorPage = this.deps.seqPos?.(seq, side)?.page ?? null;
        const leaves = groupSeqLeaves(all, anchorPage);
        if (!leaves?.length) return null;
        const key = `${side}:${seq}`;
        const hit = this.pdfSentCache.get(key);
        const firstRect = (hit?.entry.leaves[0] ?? leaves[0])!.getBoundingClientRect();
        const nowHasRects = firstRect.width > 0 || firstRect.height > 0;
        if (
            hit &&
            hit.entry.first.isConnected &&
            hit.entry.last.isConnected &&
            hit.entry.len === leaves.length &&
            hit.entry.first === leaves[0] &&
            hit.entry.last === leaves[leaves.length - 1] &&
            (hit.hadRects || !nowHasRects)
        ) {
            return hit;
        }
        const entry = buildPdfSentEntry(side, leaves);
        if (!entry) return null;
        const lens = entry.sents.map(([s0, s1]) =>
            sentLen(entry.concat.slice(s0, s1)),
        );
        const anchors = entry.sents.map(([s0, s1]) =>
            extractSentAnchors(entry.concat.slice(s0, s1)),
        );
        const hadRects = entry.leaves.some((l) => {
            const r = l.getBoundingClientRect();
            return r.width > 0 || r.height > 0;
        });
        const cached: CachedPdfSents = { entry, lens, anchors, hadRects };
        if (this.pdfSentCache.size > 256) this.pdfSentCache.clear();
        this.pdfSentCache.set(key, cached);
        return cached;
    }

    private pairSeqBeads(
        seq: number,
        srcSide: SaSide,
        src: {
            ref: object;
            lens: readonly number[];
            anchors: readonly SentAnchor[];
        },
        dst: {
            ref: object;
            lens: readonly number[];
            anchors: readonly SentAnchor[];
        },
    ): Bead[] {
        const en = srcSide === "en" ? src : dst;
        const zh = srcSide === "en" ? dst : src;
        const hit = this.seqBeadCache.get(seq);
        if (hit && hit.enRef === en.ref && hit.zhRef === zh.ref) {
            return hit.beads;
        }
        const beads = alignBeads(en.lens, zh.lens, undefined, {
            enAnchors: en.anchors,
            zhAnchors: zh.anchors,
        });
        if (this.seqBeadCache.size > 256) this.seqBeadCache.clear();
        this.seqBeadCache.set(seq, { enRef: en.ref, zhRef: zh.ref, beads });
        return beads;
    }

    private pdfSentUnderInfo(
        side: SaSide,
        seq: number,
        t: Element,
    ): PdfSentHit | null {
        const cached = this.cachedPdfSents(side, seq);
        if (!cached) return null;
        const idx = sentIdxUnderEntry(cached.entry, t);
        if (idx < 0) return null;
        const els = pdfSentRangeEls(cached.entry, idx, idx + 1);
        if (!els.length) return null;
        return { cached, idx, els };
    }

    private sentFracOf(hit: PdfSentHit): number | null {
        const total = hit.cached.entry.concat.length;
        if (!(total > 0)) return null;
        const span = hit.cached.entry.sents[hit.idx];
        if (!span) return null;
        return clamp(span[0] / total, 0, 1);
    }

    private resolveDstPdfSent(
        src: SaSide,
        dst: SaSide,
        seq: number,
        ref: SentPairRef,
    ): { pos: Pos | null; els: HTMLElement[] } | null {
        const dstCached = this.cachedPdfSents(dst, seq);
        if (!dstCached) return null;

        // 优先走 DP alignBeads（双侧句子序列齐备时）
        if (ref.srcSentIdx != null && ref.srcSentIdx >= 0) {
            const srcDesc = ref.srcPdf
                ? {
                      ref: ref.srcPdf,
                      lens: ref.srcPdf.lens,
                      anchors: ref.srcPdf.anchors,
                  }
                : ref.srcDom
                  ? {
                        ref: ref.srcDom,
                        lens: ref.srcDom.lens,
                        anchors: ref.srcDom.anchors,
                    }
                  : null;
            if (srcDesc && srcDesc.lens.length && dstCached.lens.length) {
                const beads = this.pairSeqBeads(seq, src, srcDesc, {
                    ref: dstCached,
                    lens: dstCached.lens,
                    anchors: dstCached.anchors,
                });
                const range = mapSentIdxViaBeads(beads, src, ref.srcSentIdx);
                if (range) {
                    const els = pdfSentRangeEls(
                        dstCached.entry,
                        range[0],
                        range[1],
                    );
                    if (els.length) {
                        return { pos: posOfPdfEls(els), els };
                    }
                }
            }
        }

        // 回退分位 u 匹配（空白区点击或源叶缺席场景）
        if (ref.u != null) {
            const els = selectPdfSentAt(dstCached.entry, ref.u);
            if (els?.length) {
                return { pos: posOfPdfEls(els), els };
            }
        }
        return null;
    }

    private resolveDstDomSent(
        src: SaSide,
        st: SideState,
        chunks: readonly HTMLElement[],
        seq: number,
        ref: {
            srcSentIdx?: number;
            srcPdf?: CachedPdfSents;
            u: number | null;
        },
    ): Element[] {
        if (!chunks.length) return [];
        const firstChunk = chunks[0]!;
        const cs = st.chunks.get(firstChunk.getAttribute("data-chunk") ?? "");
        if (!cs?.sents.length) return [];

        if (
            ref.srcSentIdx != null &&
            ref.srcSentIdx >= 0 &&
            ref.srcPdf &&
            ref.srcPdf.lens.length
        ) {
            const beads = this.pairSeqBeads(
                seq,
                src,
                {
                    ref: ref.srcPdf,
                    lens: ref.srcPdf.lens,
                    anchors: ref.srcPdf.anchors,
                },
                { ref: cs, lens: cs.lens, anchors: cs.anchors },
            );
            const range = mapSentIdxViaBeads(beads, src, ref.srcSentIdx);
            if (range) {
                const spans: Element[] = [];
                for (let k = range[0]; k < range[1]; k++) {
                    const sid = cs.sents[k]?.sid;
                    if (!sid) continue;
                    for (const ch of chunks) {
                        spans.push(
                            ...ch.querySelectorAll(attrSel("data-sid", sid)),
                        );
                    }
                }
                if (spans.length) return spans;
            }
        }

        if (ref.u != null) {
            const sent =
                cs.sents.find((s) => s.end > ref.u! * cs.concatLen) ??
                cs.sents[cs.sents.length - 1];
            if (sent) {
                const spans = chunks.flatMap((e) => [
                    ...e.querySelectorAll(attrSel("data-sid", sent.sid)),
                ]);
                if (spans.length) return spans;
            }
        }
        return [];
    }

    private jumpToBead(
        dst: SaSide,
        bead: string,
        src: SaSide,
        from?: { x: number; y: number } | null,
        viewportFrac?: number,
        srcEls?: Element[],
    ): void {
        const st = this.sides.get(dst);
        if (!st?.body) return;
        const els = [...st.body.querySelectorAll(attrSel("data-bead", bead))];
        if (!els.length) return;
        const pre = st.capture?.() ?? null;
        const first = els[0] as HTMLElement;
        this.scrollDomTo(st.scroller, first, viewportFrac);
        this.deps.onJumpSettled?.();
        const activeSrc =
            srcEls ??
            (() => {
                const srcSt = this.sides.get(src);
                return srcSt?.body
                    ? [
                          ...srcSt.body.querySelectorAll(
                              attrSel("data-bead", bead),
                          ),
                      ]
                    : undefined;
            })();
        this.setActive(activeSrc, els);
        this.flash(els);
        this.animLand(from ?? null, els);
        const post = st.capture?.() ?? null;
        this.deps.recordJump?.(dst, pre, post);
    }

    private planJumpSeq(
        src: SaSide,
        seq: number,
        srcPosAt: (() => Pos | null) | undefined,
        srcSent: PdfSentHit | null,
    ): JumpSeqPlan | null {
        const dst = otherSide(src);
        const fb = srcSent ? null : this.fracInBlock(src, seq, srcPosAt);
        const u = srcSent ? this.sentFracOf(srcSent) : (fb?.u ?? null);
        const st = this.sides.get(dst);
        if (st?.body && this.deps.seqOfChunk) {
            const els = this.chunksForSeq(st, seq);
            if (els.length) {
                return { kind: "dom", src, dst, seq, srcSent, u };
            }
        }
        const sentRef: SentPairRef | undefined =
            srcSent || u != null
                ? {
                      seq,
                      u,
                      srcSentIdx: srcSent?.idx,
                      srcPdf: srcSent?.cached,
                  }
                : undefined;
        const sent = sentRef
            ? this.resolveDstPdfSent(src, dst, seq, sentRef)
            : null;
        if (sentRef && sent?.els.length) sentRef.els = sent.els;
        const pos =
            sent?.pos ??
            this.interpDst(dst, seq, u, fb?.span ?? null) ??
            this.deps.seqPos?.(seq, dst) ??
            null;
        if (!pos || !this.deps.pdfDest || !this.deps.pdfJump) return null;
        return {
            kind: "pdf",
            src,
            dst,
            seq,
            pos,
            hadLeafPos: sent?.pos != null,
            srcEls: srcSent?.els,
            sentRef,
        };
    }

    private execJumpSeq(
        plan: JumpSeqPlan,
        from: { x: number; y: number } | null,
        viewportFrac?: number,
    ): void {
        if (plan.kind === "dom") {
            const st = this.sides.get(plan.dst);
            if (!st?.body) return;
            const chunks = this.chunksForSeq(st, plan.seq);
            if (!chunks.length) return;
            this.deps.navBegin?.();
            const pre = st.capture?.() ?? null;
            const spans = this.resolveDstDomSent(
                plan.src,
                st,
                chunks,
                plan.seq,
                {
                    srcSentIdx: plan.srcSent?.idx,
                    srcPdf: plan.srcSent?.cached,
                    u: plan.u,
                },
            );
            const flashSet: Element[] = spans.length ? spans : chunks;
            const first = flashSet[0] as HTMLElement;
            this.scrollDomTo(st.scroller, first, viewportFrac);
            this.deps.onJumpSettled?.();
            this.setActive(plan.srcSent?.els, flashSet);
            this.flash(flashSet);
            this.animLand(from, flashSet);
            const post = st.capture?.() ?? null;
            this.deps.recordJump?.(plan.dst, pre, post);
            return;
        }
        // 若单栏自动分栏前目标侧隐藏导致叶矩形为 0，分栏布局完成后刷新一次精确叶坐标
        let targetPos = plan.pos;
        if (!plan.hadLeafPos && plan.sentRef) {
            const refreshed = this.resolveDstPdfSent(
                plan.src,
                plan.dst,
                plan.seq,
                plan.sentRef,
            );
            if (refreshed?.pos) targetPos = refreshed.pos;
            if (refreshed?.els.length) plan.sentRef.els = refreshed.els;
        }
        this.deps.navBegin?.();
        this.pdfJumpFlash(
            plan.src,
            plan.dst,
            targetPos,
            plan.seq,
            from,
            plan.sentRef,
            viewportFrac,
            plan.srcEls,
        );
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
        viewportFrac?: number,
        srcEls?: Element[],
    ): void {
        const dst = otherSide(src);
        if (!this.pdfTargets.has(dst) && !this.deps.pdfJump) return;
        const chunkEl = sp.closest("[data-chunk]");
        const key = chunkEl?.getAttribute("data-chunk");
        const seq = key != null ? (this.deps.seqOfChunk?.(key) ?? null) : null;
        const sidP = this.sidPos(src, sp);
        const u = sidP?.fraction ?? null;
        const cs = key != null ? (this.sides.get(src)?.chunks.get(key) ?? null) : null;
        const sid = sp.getAttribute("data-sid");
        const srcIdx =
            cs && sid ? cs.sents.findIndex((s) => s.sid === sid) : -1;
        const sentRef: SentPairRef | undefined =
            seq != null && (srcIdx >= 0 || u != null)
                ? {
                      seq,
                      u,
                      srcSentIdx: srcIdx >= 0 ? srcIdx : undefined,
                      srcDom: cs ?? undefined,
                  }
                : undefined;
        const sent =
            seq != null && sentRef
                ? this.resolveDstPdfSent(src, dst, seq, sentRef)
                : null;
        if (sentRef && sent?.els.length) sentRef.els = sent.els;
        const sPos =
            seq != null
                ? (sent?.pos ??
                  this.interpDst(dst, seq, u) ??
                  this.deps.seqPos?.(seq, dst) ??
                  null)
                : null;
        if (sPos && this.deps.pdfDest && this.deps.pdfJump) {
            this.pdfJumpFlash(
                src,
                dst,
                sPos,
                seq,
                from,
                sentRef,
                viewportFrac,
                srcEls,
            );
            return;
        }
        if (!this.deps.mapPos || !this.deps.pdfDest || !this.deps.pdfJump)
            return;
        if (!sidP) return;
        this.pdfJumpFlash(
            src,
            dst,
            this.deps.mapPos(sidP, src),
            null,
            from,
            undefined,
            viewportFrac,
            srcEls,
        );
    }

    private canJumpPosToPdf(dst: SaSide): boolean {
        return !!(
            (this.pdfTargets.has(dst) || this.deps.pdfJump) &&
            this.deps.mapPos &&
            this.deps.pdfDest &&
            this.deps.pdfJump
        );
    }

    private jumpPosToPdf(
        src: SaSide,
        pos: Pos,
        from?: { x: number; y: number } | null,
        viewportFrac?: number,
        srcEls?: Element[],
    ): void {
        const dst = otherSide(src);
        if (!this.canJumpPosToPdf(dst)) return;
        this.deps.navBegin?.();
        this.pdfJumpFlash(
            src,
            dst,
            this.deps.mapPos!(pos, src),
            null,
            from,
            undefined,
            viewportFrac,
            srcEls,
        );
    }

    jumpToPeer(bead: string, src: SaSide): void {
        const dst = otherSide(src);
        this.withDstVisible(dst, () => {
            this.deps.navBegin?.();
            this.jumpToBead(dst, bead, src);
        });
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
