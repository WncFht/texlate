// state/alignController —— 句级对位控制器（Strict DAG：readerStore → overlayHost → navController → alignController）。
// DOM/HTML 窗格委托 SentAlignSession；PDF 窗格直连单一只读 SentMapIndex（已退役 tlxs.* 双轨）。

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
import type { PdfPaneHandle } from "../panes/handles";
import type { ReaderStore } from "./readerStore";
import type { NavController } from "./navController";
import type { OverlayHost } from "./overlayHost";
import type { DocId, Pos } from "../logic/alignment";

const DRAG_GUARD_PX = 5;
const HOVER_THROTTLE_MS = 50;
const INTERACTIVE_SEL = "a, button, .annotationLayer, .reader-pop";

const docIdOf = (side: SaSide): DocId =>
    side === "zh" ? "translated" : "original";

const waitDoubleRaf = (): Promise<void> =>
    new Promise<void>((resolve) => {
        raf(() => raf(() => resolve()));
    });

export interface PdfAlignHost {
    sentmapIndex(): SentMapIndex | null;
    handleOf(side: SaSide): PdfPaneHandle | null;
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
    isClickSuppressed?(): boolean;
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

/** PDF↔PDF 对位接线器：单轨消费 SentMapIndex，未命中回落 mapPos。 */
export function createPdfAlignBinding(host: PdfAlignHost): PdfAlignBinding {
    const detachMap = new Map<SaSide, () => void>();
    let hoverSide: SaSide | null = null;
    let hoverKey: number | null = null;
    let jumpGen = 0;

    const overlayOf = (side: SaSide): PdfSentOverlay | undefined =>
        host.handleOf(side)?.sentOverlay;

    const clearHover = () => {
        if (hoverSide === null && hoverKey === null) return;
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
        dstHandle: PdfPaneHandle,
        dstPos: Pos,
        viewportFrac: number,
    ): { scrollEl?: HTMLElement; targetTop: number | null } => {
        host.onNavBegin();
        const pre = capturePos(dstHandle);
        const scrollEl = dstHandle.el ?? undefined;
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
        let pend: {
            x: number;
            y: number;
            t: EventTarget | null;
            ts: number;
        } | null = null;
        let pendT = 0;

        const resolveHover = (
            x: number,
            y: number,
            target: EventTarget | null,
            timeStamp: number,
        ) => {
            lastMoveAt = Date.now();
            if (target instanceof Element && target.closest(INTERACTIVE_SEL)) {
                clearHover();
                return;
            }
            const srcOv = overlayOf(side);
            const sm = host.sentmapIndex();
            const pt = srcOv?.pointFromClient(x, y, target, timeStamp);
            if (!srcOv || !sm || !pt) {
                if (hoverKey !== null) clearHover();
                return;
            }
            if (
                sm.hitMathAt(side, pt.page, pt.nx, pt.ny, {
                    displayOnly: true,
                }) != null
            ) {
                clearHover();
                return;
            }
            const hit = sm.hitAt(side, pt.page, pt.nx, pt.ny);
            if (!hit) {
                if (hoverKey !== null) clearHover();
                return;
            }
            if (hoverSide === side && hoverKey === hit.beadId) return;
            if (hoverSide && hoverSide !== side) clearHover();
            hoverSide = side;
            hoverKey = hit.beadId;
            srcOv.setSlot("hot", sm.rectsOf(side, hit.beadId));
            overlayOf(dst)?.setSlot("peer", sm.rectsOf(dst, hit.beadId));
        };

        const runMapPosFallback = (
            srcHandle: PdfPaneHandle,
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
                srcHandle.posAtPoint(from.x, from.y) ??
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
                dstHandle.flashAtPos(dstPos);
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

        const onPointerMove = (e: PointerEvent) => {
            if (e.buttons !== 0) return;
            const wait = HOVER_THROTTLE_MS - (Date.now() - lastMoveAt);
            if (wait <= 0) {
                pend = null;
                resolveHover(e.clientX, e.clientY, e.target, e.timeStamp);
                return;
            }
            pend = { x: e.clientX, y: e.clientY, t: e.target, ts: e.timeStamp };
            if (!pendT) {
                pendT = window.setTimeout(() => {
                    pendT = 0;
                    const p = pend;
                    pend = null;
                    if (p) resolveHover(p.x, p.y, p.t, p.ts);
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
            const dp = downPt;
            downPt = null;
            if (host.isClickSuppressed?.()) return;
            if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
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
                    e.timeStamp,
                ) ?? null;
            const sm = host.sentmapIndex();
            const gen = ++jumpGen;

            if (!sm) {
                runMapPosFallback(srcHandle, pt, from, sr, { gen });
                return;
            }
            const hit = pt ? sm.hitAt(side, pt.page, pt.nx, pt.ny) : null;
            if (!hit) {
                clearActive();
                host.clearDomActive?.();
                return;
            }
            const srcRects = sm.rectsOf(side, hit.beadId);
            const dstRects = sm.rectsOf(dst, hit.beadId);
            const dstPos = sm.anchorPosOf(dst, hit.beadId);
            const viewportFrac = viewportFracOf(
                overlayOf(side),
                srcRects,
                sr,
                from.y,
            );
            host.press?.(from.x, from.y);

            const execute = () => {
                if (gen !== jumpGen) return;
                const liveDst = host.handleOf(dst);
                if (!liveDst) {
                    clearActiveSlots();
                    return;
                }
                if (!dstPos) {
                    const liveSrc = host.handleOf(side);
                    if (!liveSrc) {
                        clearActiveSlots();
                        return;
                    }
                    runMapPosFallback(liveSrc, pt, from, sr, {
                        gen,
                        pressed: true,
                        srcActiveRects: srcRects,
                    });
                    return;
                }
                host.clearDomActive?.();
                clearActiveSlots();
                const jumpMeta = jumpPane(dst, liveDst, dstPos, viewportFrac);
                const liveSrcOv = overlayOf(side);
                const dstOv = liveDst.sentOverlay;
                liveSrcOv?.setSlot("active", srcRects);
                dstOv?.setSlot("active", dstRects);
                dstOv?.setSlot("flash", dstRects);
                if (dstOv) {
                    const smooth = jumpMeta.targetTop !== null;
                    const shiftY =
                        smooth && jumpMeta.scrollEl
                            ? jumpMeta.scrollEl.scrollTop - jumpMeta.targetTop!
                            : 0;
                    host.landRects?.(from, dstOv.clientRectsOf(dstRects), {
                        scrollEl: jumpMeta.scrollEl,
                        smooth,
                        shiftY,
                    });
                }
            };

            const wait = waitDstVisible(dst);
            if (wait) {
                void wait.then(execute);
                return;
            }
            execute();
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
    bodyEl?: HTMLElement | null;
    scroller?: HTMLElement | null;
    capture?(scrollTop?: number): Pos;
    clickEl?: HTMLElement | null;
}

export function createAlignController(
    store: ReaderStore,
    nav: NavController,
    overlay: OverlayHost,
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

    const pdfHandleOf = (side: SaSide): PdfPaneHandle | null => {
        const h = store.handles()[docIdOf(side)];
        return h?.kind === "pdf" ? h : null;
    };

    const domDeps: SentAlignDeps = {
        navBegin: () => nav.onNavBegin(),
        onJumpSettled: () => nav.holdAfterJump(),
        ensureDstVisible,
        recordJump,
        isClickSuppressed: overlay.isClickSuppressed,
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
        isClickSuppressed: overlay.isClickSuppressed,
    });

    const unbindEsc = overlay.escStack.bind("sent", {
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
            if (h.kind !== "pdf") {
                out.push({
                    kind: store.view(),
                    side: saSide,
                    bodyEl: h.bodyEl,
                    scroller: h.el,
                    capture: (scrollTop?: number) => capturePos(h, scrollTop),
                });
            } else {
                out.push({ kind: "pdf", side: saSide, clickEl: h.el });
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
                    scroller: p.scroller ?? undefined,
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

    let prevSentmapIndex: SentMapIndex | null | undefined = undefined;
    createEffect(() => {
        const next = store.sentmapIndex();
        if (prevSentmapIndex !== undefined && next !== prevSentmapIndex) {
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
        saCancelLand();
    });

    return { session, pdfAlign, syncPanes };
}

export type AlignController = ReturnType<typeof createAlignController>;
