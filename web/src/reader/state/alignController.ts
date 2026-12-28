// state/alignController —— 句级对位控制器（依赖 readerStore、navController、commandBus）。
// DOM/HTML 窗格委托 SentAlignSession；PDF 窗格经 PdfSentProvider + PdfSentOverlay 执行悬停、跨跳与坐标兜底。

import { createEffect, onCleanup, untrack } from "solid-js";
import { settingsStore } from "../../stores/settings";
import {
    capturePos,
    raf,
    scrollTopFor,
    trySmoothScrollTop,
} from "../logic/sync";
import { clamp, isPromise, paneSide } from "../logic/paneUtils";
import {
    SentAlignSession,
    type SaSide,
    type SentAlignDeps,
} from "../align/sentAlign";
import { otherSide } from "../align/sentAlignCore";
import {
    cancelLand as saCancelLand,
    land as saLand,
    landRects as saLandRects,
    prefersReducedMotion,
    press as saPress,
    type LandOptions,
} from "../align/anim";
import type {
    PagePoint,
    PdfSentOverlay,
    SentMapIndex,
    SentRect,
} from "../pdf/pdfSentOverlay";
import {
    createPdfSentProvider,
    type PdfSentClickLookup,
    type PdfSentHit,
    type PdfSentPeerTarget,
} from "../pdf/pdfSentProvider";
import type { PaneHandle } from "../pdf/pdfAnchors";
import type { ReaderStore } from "./readerStore";
import type { NavController } from "./navController";
import type { CommandBus } from "./commandBus";
import type { DocId, Pos } from "../logic/alignment";

const DRAG_GUARD_PX = 5;
const HOVER_THROTTLE_MS = 50;
const INTERACTIVE_SEL = "a, button, .annotationLayer, .cite-card, .usage-card";

const docIdOf = (side: SaSide): DocId =>
    side === "zh" ? "translated" : "original";

const waitDoubleRaf = (): Promise<void> =>
    new Promise<void>((resolve) => {
        raf(() => raf(() => resolve()));
    });

export interface PdfAlignHost {
    sentmapIndex(): SentMapIndex | null;
    handleOf(side: SaSide): PaneHandle | null;
    ensureDstVisible(dst: SaSide): Promise<void> | void;
    onNavBegin(): void;
    onJumpSettled(): void;
    recordJump(dst: SaSide, pre: Pos | null, post: Pos | null): void;
    mapPos(pos: Pos, from: SaSide): Pos;
    clearDomActive?(): void;
    press?(x: number, y: number): void;
    landRects?(
        from: { x: number; y: number } | null,
        rects: readonly DOMRect[],
        opts?: LandOptions,
    ): void;
}

export interface PdfAlignBinding {
    attachSide(side: SaSide, el: HTMLElement): void;
    detachSide(side: SaSide): void;
    hasActive(): boolean;
    clearActive(): void;
    clearHover(): void;
    clearAll(): void;
    dispose(): void;
}

/** PDF↔PDF 对位接线器：经 PdfSentProvider 统一调度原生句框、sentmap 与坐标兜底。 */
export function createPdfAlignBinding(host: PdfAlignHost): PdfAlignBinding {
    const provider = createPdfSentProvider({
        destIndexOf: (s) => host.handleOf(s)?.destIndex,
        sentmapIndex: () => host.sentmapIndex(),
    });
    const detachMap = new Map<SaSide, () => void>();
    let hoverSide: SaSide | null = null;
    let hoverKey: string | null = null;
    let jumpGen = 0;

    const overlayOf = (side: SaSide): PdfSentOverlay | undefined =>
        host.handleOf(side)?.sentOverlay;

    const clearHover = () => {
        hoverSide = null;
        hoverKey = null;
        overlayOf("en")?.clearHover();
        overlayOf("zh")?.clearHover();
    };

    const clearActiveSlots = () => {
        overlayOf("en")?.clearActive();
        overlayOf("zh")?.clearActive();
    };

    const clearActive = () => {
        jumpGen++;
        clearActiveSlots();
    };

    const clearAll = () => {
        jumpGen++;
        hoverSide = null;
        hoverKey = null;
        overlayOf("en")?.clearAll();
        overlayOf("zh")?.clearAll();
    };

    const hasActive = () =>
        !!overlayOf("en")?.hasActive() || !!overlayOf("zh")?.hasActive();

    const waitDstVisible = (dst: SaSide): Promise<void> | undefined => {
        const wait = host.ensureDstVisible(dst);
        return isPromise(wait) ? wait : undefined;
    };

    const jumpPane = (
        dst: SaSide,
        dstHandle: PaneHandle,
        dstPos: Pos,
        viewportFrac: number,
    ): { scrollEl?: HTMLElement; targetTop: number | null } => {
        host.onNavBegin();
        const pre = capturePos(dstHandle);
        let scrollEl: HTMLElement | undefined;
        try {
            scrollEl = dstHandle.el;
        } catch {
            scrollEl = undefined;
        }
        const wanted = scrollTopFor(dstHandle, {
            ...dstPos,
            viewport: clamp(viewportFrac, 0.12, 0.78),
        });
        const targetTop =
            scrollEl && wanted !== null
                ? trySmoothScrollTop(scrollEl, wanted, prefersReducedMotion())
                : null;
        if (targetTop === null) {
            dstHandle.jump(dstPos, viewportFrac);
        }
        const post =
            targetTop !== null
                ? capturePos(dstHandle, targetTop)
                : capturePos(dstHandle);
        host.onJumpSettled();
        host.recordJump(dst, pre, post);
        return { scrollEl, targetTop };
    };

    const clampViewportFrac = (y: number, sr: DOMRect): number =>
        sr.height > 0 ? clamp((y - sr.top) / sr.height, 0.18, 0.72) : 0.25;

    const viewportFracOf = (
        ov: PdfSentOverlay | undefined,
        rects: readonly SentRect[],
        sr: DOMRect,
        fallbackY: number,
    ): number => {
        const visible = ov
            ?.clientRectsOf(rects)
            .find((r) => r.bottom > sr.top && r.top < sr.bottom);
        return clampViewportFrac(visible?.top ?? fallbackY, sr);
    };

    const detachSide = (side: SaSide) => {
        detachMap.get(side)?.();
        detachMap.delete(side);
        if (hoverSide === side) clearHover();
        overlayOf(side)?.clearAll();
    };

    const attachSide = (side: SaSide, el: HTMLElement) => {
        detachSide(side);
        const dst = otherSide(side);
        let downPt: { x: number; y: number } | null = null;
        let lastMoveAt = 0;
        let pend: { x: number; y: number; t: EventTarget | null } | null = null;
        let pendT = 0;

        const resolveHover = (
            x: number,
            y: number,
            target: EventTarget | null,
        ) => {
            lastMoveAt = Date.now();
            if (target instanceof Element && target.closest(INTERACTIVE_SEL)) {
                clearHover();
                return;
            }
            const srcOv = overlayOf(side);
            const pt = srcOv?.pointFromClient(x, y, target);
            const match = srcOv && pt ? provider.hitHover(side, pt) : null;
            if (!srcOv || !match) {
                if (hoverKey !== null) clearHover();
                return;
            }
            if (hoverSide === side && hoverKey === match.key) return;
            if (hoverSide && hoverSide !== side) clearHover();
            hoverSide = side;
            hoverKey = match.key;
            srcOv.setSlot("hot", match.srcRects);
            overlayOf(dst)?.setSlot("peer", match.peerRects);
        };

        const runMapPosFallback = (
            srcHandle: PaneHandle,
            pt: PagePoint | null,
            from: { x: number; y: number },
            sr: DOMRect,
            opts?: {
                gen?: number;
                pressed?: boolean;
                srcActiveRects?: readonly SentRect[];
            },
        ) => {
            const srcPos =
                srcHandle.posAtPoint?.(from.x, from.y) ??
                (pt
                    ? {
                          page: pt.page,
                          fraction: pt.ny / 10000,
                          x: pt.nx / 10000,
                      }
                    : null);
            if (!srcPos) {
                clearActive();
                host.clearDomActive?.();
                return;
            }
            const dstPos = host.mapPos(srcPos, side);
            const viewportFrac = clampViewportFrac(from.y, sr);
            const gen = opts?.gen ?? ++jumpGen;
            if (!opts?.pressed) host.press?.(from.x, from.y);

            const execute = () => {
                const dstHandle = host.handleOf(dst);
                if (!dstHandle) return;
                host.clearDomActive?.();
                clearActiveSlots();
                jumpPane(dst, dstHandle, dstPos, viewportFrac);
                if (opts?.srcActiveRects) {
                    overlayOf(side)?.setSlot("active", opts.srcActiveRects);
                }
                dstHandle.flashAtPos?.(dstPos);
            };
            const wait = waitDstVisible(dst);
            if (wait) {
                void wait.then(() => {
                    if (gen === jumpGen) execute();
                });
                return;
            }
            execute();
        };

        const applyPeerJump = (
            gen: number,
            dstHandle: PaneHandle,
            peer: PdfSentPeerTarget,
            viewportFrac: number,
            from: { x: number; y: number },
        ) => {
            host.clearDomActive?.();
            if (peer.loadDstRects) {
                // Keep source active while destination rects load so Esc stays armed and avoids flicker.
                overlayOf(dst)?.clearActive();
                overlayOf(side)?.setSlot("active", peer.srcRects);
            } else {
                clearActiveSlots();
            }
            const jumpMeta = jumpPane(
                dst,
                dstHandle,
                peer.dstPos,
                viewportFrac,
            );

            const paint = (
                liveDstHandle: PaneHandle,
                dstRects: readonly SentRect[],
                requireNonEmpty: boolean,
            ) => {
                // 异步分栏或补扫后重新读取源侧 overlay，避免写回重挂前的旧实例
                const liveSrcOv = overlayOf(side);
                const dstOv = liveDstHandle.sentOverlay;
                liveSrcOv?.setSlot("active", peer.srcRects);
                dstOv?.setSlot("active", dstRects);
                dstOv?.setSlot("flash", dstRects);
                if (dstOv && (!requireNonEmpty || dstRects.length > 0)) {
                    const smooth = jumpMeta.targetTop !== null;
                    const shiftY =
                        smooth &&
                        jumpMeta.scrollEl &&
                        liveDstHandle === dstHandle
                            ? jumpMeta.scrollEl.scrollTop - jumpMeta.targetTop!
                            : 0;
                    host.landRects?.(from, dstOv.clientRectsOf(dstRects), {
                        scrollEl: jumpMeta.scrollEl,
                        smooth,
                        shiftY,
                    });
                }
            };

            if (!peer.loadDstRects) {
                paint(dstHandle, peer.dstRects, false);
                return;
            }
            void peer.loadDstRects().then((dstRects) => {
                if (gen !== jumpGen) return;
                const liveDst = host.handleOf(dst);
                if (liveDst) paint(liveDst, dstRects, true);
            });
        };

        const runHit = (
            gen: number,
            hit: PdfSentHit,
            pt: PagePoint | null,
            from: { x: number; y: number },
            sr: DOMRect,
        ) => {
            const viewportFrac = viewportFracOf(
                overlayOf(side),
                hit.srcRects,
                sr,
                from.y,
            );
            let syncPeer: PdfSentPeerTarget | null | undefined;
            if (hit.asyncPeer) {
                host.clearDomActive?.();
                clearActiveSlots();
                overlayOf(side)?.setSlot("active", hit.srcRects);
            } else {
                const resolved = provider.resolvePeer(side, hit, pt);
                syncPeer = isPromise(resolved) ? null : resolved;
                if (!syncPeer) {
                    clearActive();
                    host.clearDomActive?.();
                    return;
                }
            }
            host.press?.(from.x, from.y);

            const finishWithPeer = (peer: PdfSentPeerTarget | null) => {
                if (gen !== jumpGen) return;
                const liveDst = host.handleOf(dst);
                if (!liveDst) {
                    clearActiveSlots();
                    return;
                }
                if (!peer) {
                    const liveSrc = host.handleOf(side);
                    if (!liveSrc) {
                        clearActiveSlots();
                        return;
                    }
                    runMapPosFallback(liveSrc, pt, from, sr, {
                        gen,
                        pressed: true,
                        srcActiveRects: hit.srcRects,
                    });
                    return;
                }
                applyPeerJump(gen, liveDst, peer, viewportFrac, from);
            };

            const afterVisible = () => {
                if (gen !== jumpGen) return;
                if (!host.handleOf(dst)) {
                    clearActiveSlots();
                    return;
                }
                if (syncPeer !== undefined) {
                    finishWithPeer(syncPeer);
                    return;
                }
                const resolved = provider.resolvePeer(side, hit, pt);
                if (isPromise(resolved)) void resolved.then(finishWithPeer);
                else finishWithPeer(resolved);
            };

            const wait = waitDstVisible(dst);
            if (wait) {
                void wait.then(afterVisible);
                return;
            }
            afterVisible();
        };

        const handleLookup = (
            gen: number,
            lookup: PdfSentClickLookup,
            srcHandle: PaneHandle,
            pt: PagePoint | null,
            from: { x: number; y: number },
            sr: DOMRect,
        ) => {
            if (lookup.kind === "hit") {
                runHit(gen, lookup.hit, pt, from, sr);
            } else if (lookup.kind === "fallback") {
                runMapPosFallback(srcHandle, pt, from, sr, { gen });
            } else {
                clearActive();
                host.clearDomActive?.();
            }
        };

        const onPointerMove = (e: PointerEvent) => {
            if (e.buttons !== 0) return;
            const wait = HOVER_THROTTLE_MS - (Date.now() - lastMoveAt);
            if (wait <= 0) {
                pend = null;
                resolveHover(e.clientX, e.clientY, e.target);
                return;
            }
            pend = { x: e.clientX, y: e.clientY, t: e.target };
            if (!pendT) {
                pendT = window.setTimeout(() => {
                    pendT = 0;
                    const p = pend;
                    pend = null;
                    if (p) resolveHover(p.x, p.y, p.t);
                }, wait);
            }
        };

        const onLeave = () => {
            pend = null;
            window.clearTimeout(pendT);
            pendT = 0;
            clearHover();
        };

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
            const target = e.target;
            if (target instanceof Element && target.closest(INTERACTIVE_SEL))
                return;
            const sel = el.ownerDocument?.getSelection?.();
            if (sel && !sel.isCollapsed) return;

            const srcHandle = host.handleOf(side);
            if (!srcHandle) return;
            const sr = el.getBoundingClientRect();
            const from = { x: e.clientX, y: e.clientY };
            const pt =
                srcHandle.sentOverlay?.pointFromClient(
                    from.x,
                    from.y,
                    target,
                ) ?? null;
            const gen = ++jumpGen;
            const lookup = provider.lookupClick(side, pt);
            if (isPromise(lookup)) {
                void lookup.then((res) => {
                    if (gen !== jumpGen) return;
                    const liveSrc = host.handleOf(side);
                    if (liveSrc) handleLookup(gen, res, liveSrc, pt, from, sr);
                });
                return;
            }
            handleLookup(gen, lookup, srcHandle, pt, from, sr);
        };

        el.addEventListener("pointermove", onPointerMove);
        el.addEventListener("pointerleave", onLeave);
        el.addEventListener("scroll", onLeave, {
            capture: true,
            passive: true,
        });
        el.addEventListener("pointerdown", onPointerDown);
        el.addEventListener("pointercancel", onPointerCancel);
        el.addEventListener("click", onClick);

        detachMap.set(side, () => {
            el.removeEventListener("pointermove", onPointerMove);
            el.removeEventListener("pointerleave", onLeave);
            el.removeEventListener("scroll", onLeave, { capture: true });
            el.removeEventListener("pointerdown", onPointerDown);
            el.removeEventListener("pointercancel", onPointerCancel);
            el.removeEventListener("click", onClick);
            pend = null;
            window.clearTimeout(pendT);
            pendT = 0;
        });
    };

    const dispose = () => {
        jumpGen++;
        for (const side of [...detachMap.keys()]) detachSide(side);
        clearHover();
        clearActive();
    };

    return {
        attachSide,
        detachSide,
        hasActive,
        clearActive,
        clearHover,
        clearAll,
        dispose,
    };
}

interface AlignPaneDesc {
    kind: string;
    side: SaSide;
    bodyEl?: HTMLElement;
    scroller?: HTMLElement;
    capture?(scrollTop?: number): Pos;
    clickEl?: HTMLElement;
}

export function createAlignController(
    store: ReaderStore,
    nav: NavController,
    cmd: CommandBus,
) {
    const ensureDstVisible = (dst: SaSide) => {
        if (store.paneVisible(docIdOf(dst))) return;
        nav.planModeChange("split", { skipAutoJump: true });
        return waitDoubleRaf();
    };

    const recordJump = (dst: SaSide, pre: Pos | null, post: Pos | null) => {
        if (!pre || !post || nav.samePos(pre, post)) return;
        nav.recordJump(docIdOf(dst), pre, post, "sentence");
    };

    const pdfHandleOf = (side: SaSide): PaneHandle | null => {
        const h = store.handles()[docIdOf(side)];
        if (!h || ("bodyEl" in h && typeof h.bodyEl === "function")) {
            return null;
        }
        return h as PaneHandle;
    };

    const domDeps: SentAlignDeps = {
        handleEsc: false,
        navBegin: () => nav.onNavBegin(),
        onJumpSettled: () => nav.holdAfterJump(),
        ensureDstVisible,
        recordJump,
        anim: {
            press: (x, y) => saPress(x, y),
            land: (from, els, opts) => saLand(from, els, opts),
        },
    };
    const session = new SentAlignSession(domDeps);

    const pdfAlign = createPdfAlignBinding({
        sentmapIndex: () => store.sentmapIndex(),
        handleOf: pdfHandleOf,
        ensureDstVisible,
        onNavBegin: () => nav.onNavBegin(),
        onJumpSettled: () => nav.holdAfterJump(),
        recordJump,
        mapPos: (pos, from) => store.mapper()(pos, docIdOf(from)),
        clearDomActive: () => session.clearActive(),
        press: (x, y) => saPress(x, y),
        landRects: (from, rects, opts) => saLandRects(from, rects, opts),
    });

    const unbindEsc = cmd.escStack.bind("sent", {
        isOpen: () => session.hasActive() || pdfAlign.hasActive(),
        close: () => {
            session.clearActive();
            pdfAlign.clearActive();
        },
    });
    const mountedDom = new Map<SaSide, HTMLElement>();
    const mountedPdf = new Map<SaSide, HTMLElement>();

    const collectPanes = (): AlignPaneDesc[] => {
        const out: AlignPaneDesc[] = [];
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (!h) continue;
            const saSide: SaSide = side === "translated" ? "zh" : "en";
            if ("bodyEl" in h && typeof h.bodyEl === "function") {
                out.push({
                    kind: store.view(),
                    side: saSide,
                    bodyEl: h.bodyEl(),
                    scroller: h.el,
                    capture: (scrollTop?: number) => capturePos(h, scrollTop),
                });
            } else {
                let clickEl: HTMLElement | undefined;
                try {
                    clickEl = h.el;
                } catch {
                    clickEl = undefined;
                }
                out.push({ kind: "pdf", side: saSide, clickEl });
            }
        }
        return out;
    };

    const syncPanes = (): void => {
        const enabled = settingsStore.sentAlign();
        const want = new Map<SaSide, AlignPaneDesc>();
        for (const p of collectPanes()) want.set(paneSide(p), p);

        for (const side of ["en", "zh"] as const) {
            const p = want.get(side);
            const body = p?.bodyEl ?? null;
            if (!enabled || !p) {
                session.unmountSide(side);
                pdfAlign.detachSide(side);
                mountedDom.delete(side);
                mountedPdf.delete(side);
                continue;
            }
            if (body) {
                pdfAlign.detachSide(side);
                mountedPdf.delete(side);
                if (mountedDom.get(side) === body) continue;
                mountedDom.set(side, body);
                void session.mountSide(side, body, {
                    scroller: p.scroller,
                    kind: p.kind,
                    capture: p.capture,
                });
            } else {
                session.unmountSide(side);
                mountedDom.delete(side);
                if (p.clickEl && mountedPdf.get(side) === p.clickEl) continue;
                pdfAlign.detachSide(side);
                mountedPdf.delete(side);
                if (p.clickEl) {
                    pdfAlign.attachSide(side, p.clickEl);
                    mountedPdf.set(side, p.clickEl);
                }
            }
        }
    };

    if (cmd.reg.get("sent.gotoPeer")) cmd.reg.unregister("sent.gotoPeer");
    cmd.reg.register({
        id: "sent.gotoPeer",
        title: "menu.sent.gotoPeer",
        sec: "sent",
        bar: true,
        when: "sent.bead",
        run: (c) => {
            const bead = c["sent.bead"];
            const side: SaSide = c.hit.paneSide === "zh" ? "zh" : "en";
            if (typeof bead === "string" && bead)
                session.jumpToPeer(bead, side);
        },
    });

    let prevSentmapIndex: SentMapIndex | null | undefined = undefined;
    createEffect(() => {
        const next = store.sentmapIndex();
        if (prevSentmapIndex !== undefined && next !== prevSentmapIndex) {
            // 仅追踪 sentmapIndex 变化；preserveReading 重载更新索引时清空陈旧叠加框与悬停状态
            untrack(() => pdfAlign.clearAll());
        }
        prevSentmapIndex = next;
    });

    createEffect(() => {
        settingsStore.sentAlign();
        syncPanes();
    });

    onCleanup(() => {
        unbindEsc();
        session.destroy();
        pdfAlign.dispose();
        mountedDom.clear();
        mountedPdf.clear();
        cmd.reg.unregister("sent.gotoPeer");
        saCancelLand();
    });

    return { session, pdfAlign, syncPanes };
}

export type AlignController = ReturnType<typeof createAlignController>;
