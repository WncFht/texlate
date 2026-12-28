// state/alignController —— 句级对位控制器（Strict DAG 第 4 层，依赖 readerStore + navController + commandBus）。
// 双轨分离：
//   - DOM/HTML 窗格：委托 SentAlignSession（data-sid / data-bead / DP 句组对位）。
//   - PDF 窗格：纯几何 SentMapIndex + PdfSentOverlay（0ms 同步跨跳 + 四槽百分比渲染；无 sentmap 时极简坐标兜底）。

import { createEffect, onCleanup, untrack } from "solid-js";
import { settingsStore } from "../../stores/settings";
import { capturePos, raf } from "../logic/sync";
import { paneSide } from "../logic/paneUtils";
import {
    SentAlignSession,
    type SaSide,
    type SentAlignDeps,
} from "../align/sentAlign";
import { clamp, otherSide } from "../align/sentAlignCore";
import {
    cancelLand as saCancelLand,
    land as saLand,
    landRects as saLandRects,
    press as saPress,
} from "../align/anim";
import type {
    HitResult,
    PagePoint,
    PdfSentOverlay,
    SentMapIndex,
    SentRect,
} from "../pdf/pdfSentOverlay";
import type { PdfDestIndex } from "../pdf/pdfDestIndex";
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

/**
 * PDF↔PDF 对位接线器：原生 tlxs.<id> 优先，无原生句框时无缝回退 sentmapIndex / mapPos 兜底。
 */
export function createPdfAlignBinding(host: PdfAlignHost): PdfAlignBinding {
    const detachMap = new Map<SaSide, () => void>();
    let hoverSide: SaSide | null = null;
    let hoverKind: "tlxs" | "sentmap" | null = null;
    let hoverId = -1;
    let jumpGen = 0;

    const overlayOf = (side: SaSide): PdfSentOverlay | undefined =>
        host.handleOf(side)?.sentOverlay;

    const clearHover = () => {
        hoverSide = null;
        hoverKind = null;
        hoverId = -1;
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
        hoverKind = null;
        hoverId = -1;
        overlayOf("en")?.clearAll();
        overlayOf("zh")?.clearAll();
    };

    const hasActive = () =>
        !!overlayOf("en")?.hasActive() || !!overlayOf("zh")?.hasActive();

    const waitDstVisible = (dst: SaSide): Promise<void> | undefined => {
        const wait = host.ensureDstVisible(dst);
        return wait && typeof (wait as Promise<void>).then === "function"
            ? (wait as Promise<void>)
            : undefined;
    };

    const jumpPane = (
        dst: SaSide,
        dstHandle: PaneHandle,
        dstPos: Pos,
        viewportFrac: number,
    ) => {
        host.onNavBegin();
        const pre = capturePos(dstHandle);
        dstHandle.jump(dstPos, viewportFrac);
        const post = capturePos(dstHandle);
        host.onJumpSettled();
        host.recordJump(dst, pre, post);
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

    const performJump = (
        dst: SaSide,
        dstPos: Pos,
        viewportFrac: number,
        afterJump: (dstHandle: PaneHandle) => void,
        existingGen?: number,
    ) => {
        const gen = existingGen ?? ++jumpGen;
        const run = () => {
            const dstHandle = host.handleOf(dst);
            if (!dstHandle) return;
            host.clearDomActive?.();
            clearActiveSlots();
            jumpPane(dst, dstHandle, dstPos, viewportFrac);
            afterJump(dstHandle);
        };
        const wait = waitDstVisible(dst);
        if (wait) {
            void wait.then(() => {
                if (gen !== jumpGen) return;
                run();
            });
            return;
        }
        run();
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
            const srcHandle = host.handleOf(side);
            const srcOv = srcHandle?.sentOverlay;
            if (!srcHandle || !srcOv) {
                if (hoverId >= 0) clearHover();
                return;
            }
            const pt = srcOv.pointFromClient(x, y, target);
            if (!pt) {
                if (hoverId >= 0) clearHover();
                return;
            }
            const srcDestIdx = srcHandle.destIndex;
            if (srcDestIdx?.hasTlxsOnPage(pt.page)) {
                const tlxsHit = srcDestIdx.hitTlxsAt(pt.page, pt.nx, pt.ny);
                if (!tlxsHit) {
                    if (hoverId >= 0) clearHover();
                    return;
                }
                if (
                    hoverSide === side &&
                    hoverKind === "tlxs" &&
                    hoverId === tlxsHit.id
                ) {
                    return;
                }
                if (hoverSide && hoverSide !== side) clearHover();
                hoverSide = side;
                hoverKind = "tlxs";
                hoverId = tlxsHit.id;
                srcOv.setSlot("hot", srcDestIdx.tlxsRectsOf(tlxsHit.id));
                const dstRects =
                    host.handleOf(dst)?.destIndex?.tlxsRectsOf(tlxsHit.id) ??
                    [];
                overlayOf(dst)?.setSlot("peer", dstRects);
                return;
            }
            const idx = host.sentmapIndex();
            const hit = idx ? idx.hitAt(side, pt.page, pt.nx, pt.ny) : null;
            if (!hit || !idx) {
                if (hoverId >= 0) clearHover();
                return;
            }
            if (
                hoverSide === side &&
                hoverKind === "sentmap" &&
                hoverId === hit.beadId
            ) {
                return;
            }
            if (hoverSide && hoverSide !== side) clearHover();
            hoverSide = side;
            hoverKind = "sentmap";
            hoverId = hit.beadId;
            srcOv.setSlot("hot", idx.rectsOf(side, hit.beadId));
            overlayOf(dst)?.setSlot("peer", idx.rectsOf(dst, hit.beadId));
        };

        const runFallbackClick = (
            srcHandle: PaneHandle,
            srcOv: PdfSentOverlay | undefined,
            pt: PagePoint | null,
            from: { x: number; y: number },
            sr: DOMRect,
            opts?: {
                gen?: number;
                pressed?: boolean;
                fallbackToMapPos?: boolean;
                srcActiveRects?: readonly SentRect[];
            },
        ) => {
            const idx = host.sentmapIndex();
            // 兼容路径：sentmap 纯几何 0ms 同步跨跳 + 四槽高亮 + landRects 动效
            if (idx && srcOv) {
                const hit = pt ? idx.hitAt(side, pt.page, pt.nx, pt.ny) : null;
                if (hit) {
                    const srcRects = idx.rectsOf(side, hit.beadId);
                    const dstRects = idx.rectsOf(dst, hit.beadId);
                    const dstPos = idx.anchorPosOf(dst, hit.beadId);
                    if (dstPos) {
                        const viewportFrac = viewportFracOf(
                            srcOv,
                            srcRects,
                            sr,
                            from.y,
                        );
                        if (!opts?.pressed) host.press?.(from.x, from.y);
                        performJump(
                            dst,
                            dstPos,
                            viewportFrac,
                            (dstHandle) => {
                                // 异步分栏后重新读取源侧 sentOverlay，避免重挂后写回旧实例
                                const liveSrcOv = overlayOf(side);
                                const dstOv = dstHandle.sentOverlay;
                                liveSrcOv?.setSlot("active", srcRects);
                                dstOv?.setSlot("active", dstRects);
                                dstOv?.setSlot("flash", dstRects);
                                if (dstOv) {
                                    host.landRects?.(
                                        from,
                                        dstOv.clientRectsOf(dstRects),
                                    );
                                }
                            },
                            opts?.gen,
                        );
                        return;
                    }
                }
                if (!opts?.fallbackToMapPos) {
                    clearActive();
                    host.clearDomActive?.();
                    return;
                }
            }

            // 极简坐标兜底（无原生锚也无 sentmap 的 BabelDOC / 上传 PDF）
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
            if (!opts?.pressed) host.press?.(from.x, from.y);
            performJump(
                dst,
                dstPos,
                viewportFrac,
                (dstHandle) => {
                    if (opts?.srcActiveRects) {
                        overlayOf(side)?.setSlot("active", opts.srcActiveRects);
                    }
                    dstHandle.flashAtPos?.(dstPos);
                },
                opts?.gen,
            );
        };

        const runTlxsClick = async (
            gen: number,
            hit: HitResult,
            srcDestIdx: PdfDestIndex,
            srcOv: PdfSentOverlay | undefined,
            pt: PagePoint,
            from: { x: number; y: number },
            sr: DOMRect,
        ) => {
            const srcRects = srcDestIdx.tlxsRectsOf(hit.id);
            const viewportFrac = viewportFracOf(srcOv, srcRects, sr, from.y);
            host.clearDomActive?.();
            clearActiveSlots();
            srcOv?.setSlot("active", srcRects);
            host.press?.(from.x, from.y);

            const wait = waitDstVisible(dst);
            if (wait) {
                await wait;
                if (gen !== jumpGen) return;
            }
            const dstHandle = host.handleOf(dst);
            if (!dstHandle) {
                clearActiveSlots();
                return;
            }
            const dstDestIdx = dstHandle.destIndex;
            const dstDest = dstDestIdx
                ? await dstDestIdx.resolveDest(`tlxs.${hit.id}`)
                : null;
            if (gen !== jumpGen) return;
            const liveDstHandle = host.handleOf(dst);
            if (!liveDstHandle) {
                clearActiveSlots();
                return;
            }

            if (!dstDest || !liveDstHandle.destIndex) {
                const liveSrc = host.handleOf(side);
                if (!liveSrc) {
                    clearActiveSlots();
                    return;
                }
                runFallbackClick(liveSrc, overlayOf(side), pt, from, sr, {
                    gen,
                    pressed: true,
                    fallbackToMapPos: true,
                    srcActiveRects: srcRects,
                });
                return;
            }

            const dstPos: Pos = {
                page: dstDest.page,
                fraction: dstDest.frac,
                x: dstDest.fx ?? undefined,
            };
            jumpPane(dst, liveDstHandle, dstPos, viewportFrac);

            const liveDstIdx = liveDstHandle.destIndex;
            const scanTasks = [liveDstIdx.ensureTlxsPage(dstDest.page)];
            // 跨页句常从当前页下半部延伸至下一页，并行预扫下一页避免截断目标高亮
            if (dstDest.frac > 0.65) {
                scanTasks.push(liveDstIdx.ensureTlxsPage(dstDest.page + 1));
            }
            await Promise.all(scanTasks);
            if (gen !== jumpGen) return;

            const dstRects = liveDstIdx.tlxsRectsOf(hit.id);
            const liveSrcOv = overlayOf(side);
            const dstOv = liveDstHandle.sentOverlay;
            liveSrcOv?.setSlot("active", srcRects);
            dstOv?.setSlot("active", dstRects);
            dstOv?.setSlot("flash", dstRects);
            if (dstOv && dstRects.length > 0) {
                host.landRects?.(from, dstOv.clientRectsOf(dstRects));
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

        const tryTlxsClick = (
            gen: number,
            srcHandle: PaneHandle,
            srcDestIdx: PdfDestIndex,
            pt: PagePoint,
            from: { x: number; y: number },
            sr: DOMRect,
        ): "started" | "whitespace" | "absent" => {
            const hit = srcDestIdx.hitTlxsAt(pt.page, pt.nx, pt.ny);
            if (hit) {
                void runTlxsClick(
                    gen,
                    hit,
                    srcDestIdx,
                    srcHandle.sentOverlay,
                    pt,
                    from,
                    sr,
                );
                return "started";
            }
            if (srcDestIdx.hasTlxsOnPage(pt.page)) {
                clearActive();
                host.clearDomActive?.();
                return "whitespace";
            }
            return "absent";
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
            const srcOv = srcHandle.sentOverlay;
            const sr = el.getBoundingClientRect();
            const from = { x: e.clientX, y: e.clientY };
            const pt = srcOv?.pointFromClient(from.x, from.y, target) ?? null;
            const srcDestIdx = srcHandle.destIndex;

            if (srcDestIdx && pt) {
                const gen = ++jumpGen;
                if (
                    tryTlxsClick(gen, srcHandle, srcDestIdx, pt, from, sr) !==
                    "absent"
                ) {
                    return;
                }
                void (async () => {
                    await srcDestIdx.ensureTlxsPage(pt.page);
                    if (gen !== jumpGen) return;
                    const liveSrc = host.handleOf(side);
                    const liveIdx = liveSrc?.destIndex;
                    if (!liveSrc || !liveIdx) return;
                    if (
                        tryTlxsClick(gen, liveSrc, liveIdx, pt, from, sr) !==
                        "absent"
                    ) {
                        return;
                    }
                    runFallbackClick(
                        liveSrc,
                        liveSrc.sentOverlay,
                        pt,
                        from,
                        sr,
                    );
                })();
                return;
            }

            runFallbackClick(srcHandle, srcOv, pt, from, sr);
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
    capture?(): Pos;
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
            land: (from, els) => saLand(from, els),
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
        landRects: (from, rects) => saLandRects(from, rects),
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
                    capture: () => capturePos(h),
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
