/**
 * DOM/HTML 句级双语对位会话控制器：负责 DOM 句段注入、悬停联动高亮、
 * 点击跨栏跳转、单栏自动分栏与持久对位高亮。
 * （PDF↔PDF 纯几何对位已由 pdfSentOverlay.ts + alignController.ts 直接驱动。）
 */

import type { Pos } from "../logic/alignment";
import { clamp } from "../logic/paneUtils";
import { forEachSliced, trySmoothScrollTop } from "../logic/sync";
import { prefersReducedMotion, type LandOptions } from "./anim";
import { injectSentSpans, stripSentSpans, type SentInfo } from "./sentInject";
import type { SaSide } from "./sentSeg";
import {
    alignBeads,
    extractSentAnchors,
    otherSide,
    type Bead,
    type SentAnchor,
} from "./sentAlignCore";

export type { SaSide, SentSpan } from "./sentSeg";
export { sentLen, splitEn, splitZh } from "./sentSeg";
export type { SentInfo } from "./sentInject";
export { injectSentSpans, stripSentSpans } from "./sentInject";
export { alignBeads, type Bead } from "./sentAlignCore";

const attrSel = (name: string, value: string): string =>
    `[${name}="${value.replace(/(["\\])/g, "\\$1")}"]`;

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

interface ChunkState {
    el: Element;
    sents: SentInfo[];
    lens: number[];
    anchors: SentAnchor[];
    concatLen: number;
    beadList: Bead[] | null;
}

interface SideState {
    body: HTMLElement;
    scroller: HTMLElement;
    kind: string;
    capture?: (scrollTop?: number) => Pos;
    chunks: Map<string, ChunkState>;
    mo: MutationObserver | null;
    timer: number;
    dirty: Set<Element>;
    detach: (() => void)[];
}

export interface SentAlignDeps {
    navBegin?(): void;
    /** 句级跳转落定后通知同步引擎锁死反向同步，防止 1px 回弹 */
    onJumpSettled?(): void;
    /** 若目标侧当前隐藏（单栏原文/译文模式），自动切双栏并等待布局完成 */
    ensureDstVisible?(dst: SaSide): Promise<void> | void;
    recordJump?(dst: SaSide, pre: Pos | null, post: Pos | null): void;
    anim?: {
        press?(x: number, y: number): void;
        land?(
            from: { x: number; y: number } | null,
            els: Element[],
            opts?: LandOptions,
        ): void;
    };
    debounceMs?: number;
    flashMs?: number;
    /** 是否自行监听 document Escape 清除持久高亮（接入统一 EscStack 时置 false，默认 true） */
    handleEsc?: boolean;
}

const DEFAULT_FLASH_MS = 900;

export class SentAlignSession {
    private sides = new Map<SaSide, SideState>();
    private hotEls: Element[] = [];
    private peerEls: Element[] = [];
    private activeEls: Element[] = [];
    private lastKey = "";
    private flashEls: Element[] = [];
    private flashTimer = 0;
    private jumpGen = 0;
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
            capture?: (scrollTop?: number) => Pos;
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

    unmountSide(side: SaSide): void {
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
        if (this.sides.size === 0) this.detachKeyListener();
    }

    destroy(): void {
        for (const s of ["en", "zh"] as const) this.unmountSide(s);
        this.detachKeyListener();
        window.clearTimeout(this.flashTimer);
        this.clearFlash();
        this.clearActive();
        this.jumpGen++;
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
        }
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

    private scopeForBead(st: SideState, bead: string): Element {
        const ck = chunkKeyOfBead(bead);
        const el = ck != null ? st.chunks.get(ck)?.el : undefined;
        return el && st.body.contains(el) ? el : st.body;
    }

    private writeBeads(
        side: SaSide,
        cs: ChunkState,
        beads: Bead[] | null,
    ): void {
        const spans = cs.el.querySelectorAll(
            "span.ens[data-sid], span.zhs[data-sid]",
        );
        const bySid = beads ? new Map<string, Element[]>() : null;
        for (const sp of spans) {
            sp.removeAttribute("data-bead");
            if (!bySid) continue;
            const sid = sp.getAttribute("data-sid");
            if (!sid) continue;
            const list = bySid.get(sid);
            if (list) list.push(sp);
            else bySid.set(sid, [sp]);
        }
        if (!beads || !bySid) return;
        const ck = keyOf(cs);
        for (let b = 0; b < beads.length; b++) {
            const bd = beads[b]!;
            const k0 = side === "en" ? bd.en0 : bd.zh0;
            const k1 = side === "en" ? bd.en1 : bd.zh1;
            const bead = `${ck}.${b}`;
            for (let k = k0; k < k1; k++) {
                const sid = cs.sents[k]?.sid;
                const list = sid ? bySid.get(sid) : undefined;
                if (!list) continue;
                for (const sp of list) sp.setAttribute("data-bead", bead);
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

    // ---------------------------------------------------------- 交互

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
                    ...this.scopeForBead(os, bead).querySelectorAll(
                        attrSel("data-bead", bead),
                    ),
                ];
                for (const el of this.peerEls) el.classList.add("sa-peer");
            }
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
            const dst = otherSide(side);
            if (!this.sides.get(dst)?.body) return;
            const bead = sp.getAttribute("data-bead");
            if (!bead) return;
            const sid = sp.getAttribute("data-sid");
            const block = sp.closest("[data-chunk]") ?? st.body;
            const srcEls = sid
                ? [...block.querySelectorAll(attrSel("data-sid", sid))]
                : [sp];
            const spRect = sp.getBoundingClientRect();
            const srcY =
                spRect.height > 0 || spRect.width > 0 ? spRect.top : me.clientY;
            const viewportFrac = computeViewportFrac(srcY, st.scroller);
            const from = this.animPress(me.clientX, me.clientY);
            this.withDstVisible(dst, () => {
                this.deps.navBegin?.();
                this.jumpToBead(dst, bead, side, from, viewportFrac, srcEls);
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

    private clearHot(): void {
        for (const el of this.hotEls) el.classList.remove("sa-hot");
        for (const el of this.peerEls) el.classList.remove("sa-peer");
        this.hotEls = [];
        this.peerEls = [];
        this.lastKey = "";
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
        opts?: LandOptions,
    ): void {
        if (els?.length) this.deps.anim?.land?.(from, els, opts);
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
    ): number | null {
        const sr = scroller.getBoundingClientRect();
        const targetY =
            sr.height > 0
                ? sr.top + sr.height * (viewportFrac ?? 0.25)
                : sr.top + 12;
        const delta = target.getBoundingClientRect().top - targetY;
        const wanted = Math.max(0, scroller.scrollTop + delta);
        const smoothTop = trySmoothScrollTop(
            scroller,
            wanted,
            prefersReducedMotion(),
        );
        if (smoothTop === null) scroller.scrollTop = wanted;
        return smoothTop;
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
        const els = [
            ...this.scopeForBead(st, bead).querySelectorAll(
                attrSel("data-bead", bead),
            ),
        ];
        if (!els.length) return;
        const pre = st.capture?.() ?? null;
        const first = els[0] as HTMLElement;
        const smoothTop = this.scrollDomTo(st.scroller, first, viewportFrac);
        this.deps.onJumpSettled?.();
        const activeSrc =
            srcEls ??
            (() => {
                const srcSt = this.sides.get(src);
                return srcSt?.body
                    ? [
                          ...this.scopeForBead(srcSt, bead).querySelectorAll(
                              attrSel("data-bead", bead),
                          ),
                      ]
                    : undefined;
            })();
        this.setActive(activeSrc, els);
        this.flash(els);
        this.animLand(from ?? null, els, {
            scrollEl: st.scroller,
            smooth: smoothTop !== null,
            shiftY: smoothTop !== null ? st.scroller.scrollTop - smoothTop : 0,
        });
        const post =
            smoothTop !== null
                ? (st.capture?.(smoothTop) ?? null)
                : (st.capture?.() ?? null);
        this.deps.recordJump?.(dst, pre, post);
    }

    jumpToPeer(bead: string, src: SaSide): void {
        const dst = otherSide(src);
        this.withDstVisible(dst, () => {
            this.deps.navBegin?.();
            this.jumpToBead(dst, bead, src);
        });
    }
}

const keyOf = (cs: ChunkState): string =>
    cs.el.getAttribute("data-chunk") ?? "";

const chunkKeyOfBead = (bead: string): string | null => {
    const dot = bead.lastIndexOf(".");
    return dot > 0 ? bead.slice(0, dot) : null;
};
