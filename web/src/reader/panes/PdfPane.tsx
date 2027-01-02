/**
 * PDF 阅读窗格：薄视口组件。
 * - 图表悬停/双击灯箱外提至 pdfFigureHover.ts
 * - 捏合缩放外提至 pdfPinchHost.ts
 * - 卡片与 Lightbox 统一经 overlayHost 渲染（零重复 JSX 与 7 个卡片透传 props）
 * - el 未挂载时返回 null，永不抛异常
 */

import "../../styles/pdfjs-bundle.css";

import {
    createEffect,
    createSignal,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";

import type { Pos } from "../logic/alignment";
import {
    capturePos,
    jumpTo,
    onPaneScroll,
    scrollTopFor,
    type PageGeom,
} from "../logic/sync";
import { currentPdfTheme } from "../pdf/pdfTheme";
import { createPdfSession, type PdfSession } from "../pdf/pdfSession";
import {
    createPdfSentOverlay,
    type PdfSentOverlay,
} from "../pdf/pdfSentOverlay";
import { createPdfArxivOverlay } from "../pdf/pdfArxivOverlay";
import {
    createPdfDestIndex,
    type PdfDocLike,
} from "../pdf/pdfDestIndex";
import {
    attachWheelForward,
    createDestFlash,
    createPdfInspect,
    createPdfNav,
    resolveExplicitDestPos,
    type PdfPaneProps,
} from "../pdf/pdfAnchors";
import { usePdfCards } from "../pdf/pdfCards";
import {
    attachPdfFigureHover,
    type HoverFigState,
} from "../pdf/pdfFigureHover";
import { attachPdfPinchHost } from "../pdf/pdfPinchHost";
import { cleanPdfCopyText } from "../logic/cleanCopyText";
import { t } from "../../i18n";
import type { PdfPaneHandle } from "./handles";

const clampViewportFrac = (v?: number): number =>
    v != null && Number.isFinite(v) ? Math.min(Math.max(v, 0.12), 0.78) : 0.18;

export default function PdfPane(props: PdfPaneProps) {
    let paneEl!: HTMLDivElement;
    let stageEl!: HTMLDivElement;
    let containerEl!: HTMLDivElement;
    let viewerEl!: HTMLDivElement;

    const [session, setSession] = createSignal<PdfSession | null>(null);
    const [hoverFig, setHoverFig] = createSignal<HoverFigState | null>(null);

    const side = untrack(() => props.side);
    const pdfDoc = (): PdfDocLike | null => session()?.document() ?? null;
    const pageDivOf = (page: number) => session()?.pageDiv(page);

    const destIndex = createPdfDestIndex({
        pdfDoc,
        numPages: () => session()?.numPages() ?? 0,
        currentPage: () => session()?.pageNumber() ?? 1,
    });

    const flash = createDestFlash({
        pageDiv: pageDivOf,
        destIndex,
        pdfDoc,
    });
    let sentOverlay: PdfSentOverlay | undefined;
    let arxivOverlay: { dispose(): void } | undefined;

    const cards = usePdfCards({
        side,
        session,
        paneEl: () => paneEl,
        destIndex,
        pageDiv: pageDivOf,
        bibIndex: () => props.bibIndex,
        bibSource: props.bibSource,
        overlay: props.overlay,
    });

    const inspect = createPdfInspect({
        container: () => session()?.viewer.container,
        destIndex,
        pageDiv: pageDivOf,
        openCard: (a) => cards.openCard(a),
        openUsagesFor: (tgt, a, at) => cards.openUsagesFor(tgt, a, at),
    });

    const nav = createPdfNav({
        session,
        pdfDoc,
        getHandle: () => handle,
        destNames: destIndex.destNames,
        closeAll: cards.closeAll,
        onNavBegin: () => props.onNavBegin?.(),
        onDestJump: (dest, pre, post, source) =>
            props.onDestJump?.(dest, pre, post, source),
        flashDest: flash.flashDest,
    });

    let geomCache: PageGeom[] | null = null;
    let hasLayout = false;
    const invalidateGeom = () => {
        geomCache = null;
    };

    const canSync = (): boolean => {
        const s = session();
        const c = s?.viewer.container;
        return (
            !!s &&
            !!c &&
            s.loaded() &&
            s.numPages() > 0 &&
            untrack(() => props.visible !== false) &&
            c.clientWidth > 0 &&
            c.clientHeight > 0
        );
    };

    let abortPinch = () => {};
    let prevScaleValue = untrack(() => props.scaleValue);

    const applyScaleWith = (
        nextZoom: string,
        afterScale: () => boolean | void,
    ): boolean => {
        const s = session()!;
        const viewer = s.viewer;
        const prevQueue = viewer.defaultRenderingQueue;
        viewer.defaultRenderingQueue = false;
        let shouldUpdate: boolean;
        try {
            s.applyScale(nextZoom);
            shouldUpdate = afterScale() !== false;
        } finally {
            if (prevQueue !== undefined)
                viewer.defaultRenderingQueue = prevQueue;
        }
        if (shouldUpdate) viewer.update();
        return shouldUpdate;
    };

    const syncLayout = (targetPos?: Pos, scaleOverride?: string): boolean => {
        abortPinch();
        if (!canSync()) return false;
        const s = session()!;
        const sv =
            scaleOverride ?? untrack(() => props.scaleValue) ?? "page-width";
        if (scaleOverride !== undefined) prevScaleValue = scaleOverride;
        const force = !hasLayout || targetPos !== undefined;
        const prevScale = Number(s.viewer.currentScale) || 0;
        const anchor =
            targetPos ?? (hasLayout ? capturePos(handle) : undefined);
        applyScaleWith(sv, () => {
            const nextScale = Number(s.viewer.currentScale) || 0;
            if (
                !force &&
                prevScale > 0 &&
                Math.abs(nextScale - prevScale) <= 1e-3
            ) {
                return false;
            }
            invalidateGeom();
            if (anchor) jumpTo(handle, anchor);
            hasLayout = true;
            return true;
        });
        return true;
    };

    const handle: PdfPaneHandle = {
        kind: "pdf",
        side,
        get el() {
            return session()?.viewer.container ?? null;
        },
        get session() {
            return session();
        },
        get sentOverlay() {
            return sentOverlay;
        },
        get destIndex() {
            return destIndex;
        },
        pages(): PageGeom[] {
            const s = session();
            const c = s?.viewer.container;
            if (!c || c.clientWidth <= 0) return [];
            if (geomCache) return geomCache;
            const views = s?.pageViews() ?? [];
            const out: PageGeom[] = [];
            views.forEach((v, i) => {
                if (v?.div)
                    out.push({
                        page: i + 1,
                        top: v.div.offsetTop,
                        height: v.div.offsetHeight,
                    });
            });
            geomCache = out;
            return out;
        },
        numPages: () => session()?.numPages() ?? 0,
        pageNumber: () => session()?.pageNumber() ?? 1,
        gotoPage: (n) => session()?.gotoPage(n),
        setScaleValue: (v) => session()?.setScaleValue(v),
        setScale: (v) => session()?.setScale(v),
        syncLayout,
        capture(scrollTop?: number) {
            return capturePos(this, scrollTop);
        },
        jump(pos, viewportFrac) {
            if (viewportFrac != null && Number.isFinite(viewportFrac)) {
                jumpTo(this, {
                    ...pos,
                    viewport: clampViewportFrac(viewportFrac),
                });
                return;
            }
            jumpTo(this, pos);
        },
        scrollTopFor(pos) {
            return scrollTopFor(this, pos);
        },
        goToDest: (dest, source) => {
            void nav.goToDest(dest, source);
        },
        seqPage: (seq) => {
            const hit = destIndex.seqPageMap.get(seq);
            if (hit) return hit.page;
            void destIndex.ensureAllPages({ needSeq: true });
            return null;
        },
        posAtPoint: (x, y) => {
            const c = session()?.viewer.container;
            if (!c) return null;
            const pg = c.ownerDocument
                .elementFromPoint(x, y)
                ?.closest<HTMLElement>("[data-page-number]");
            if (!pg || !c.contains(pg)) return null;
            const page = Number(pg.getAttribute("data-page-number"));
            if (!Number.isFinite(page) || page < 1) return null;
            const r = pg.getBoundingClientRect();
            return {
                page,
                fraction:
                    r.height > 0
                        ? Math.min(Math.max((y - r.top) / r.height, 0), 1)
                        : 0,
                x:
                    r.width > 0
                        ? Math.min(Math.max((x - r.left) / r.width, 0), 1)
                        : 0,
            };
        },
        flashAtPos: flash.flashAtPos,
        flashDest: flash.flashDest,
        ...inspect,
        openCiteCard: (a) => cards.openCard(a, "cmd"),
        openUsagesFor: cards.openUsagesFor,
        mirrorDest: nav.mirrorDest,
        resolveDestPos: async (dest) => {
            if (typeof dest === "string") {
                const pt = await destIndex.resolveDest(dest);
                return pt
                    ? {
                          page: pt.page,
                          fraction: pt.frac,
                          x: pt.fx ?? undefined,
                      }
                    : null;
            }
            if (Array.isArray(dest)) {
                const d = pdfDoc();
                return d ? resolveExplicitDestPos(d, dest, 0) : null;
            }
            return null;
        },
        dests: () => destIndex.destNames,
    };

    const paletteKeyOf = () => {
        const th = currentPdfTheme();
        return th
            ? `${th.background}|${th.foreground}|${!!th.invertImages}`
            : "";
    };
    let prevPaletteKey = "";

    onMount(() => {
        prevPaletteKey = paletteKeyOf();
        const s = createPdfSession({
            url: untrack(() => props.url),
            side,
            container: containerEl,
            viewerEl,
            onReady() {
                invalidateGeom();
                if (canSync()) {
                    syncLayout(props.takeTargetPos?.());
                }
                props.onReady?.(handle);
                void s.whenFirstPageRendered().then(
                    () => {
                        if (session() === s) {
                            destIndex.scanWindow(s.pageNumber());
                            if (props.visible !== false) props.onSettled?.();
                        }
                    },
                    () => {
                        if (session() === s && props.visible !== false) {
                            props.onSettled?.();
                        }
                    },
                );
            },
        });
        sentOverlay = createPdfSentOverlay(s);
        arxivOverlay = createPdfArxivOverlay(s, () => props.currentArxivId);
        setSession(s);

        const detachWheel = attachWheelForward(
            paneEl,
            () => s.viewer.container,
        );

        let shiftHeld = false;
        const onShiftKey = (e: KeyboardEvent) => {
            shiftHeld = e.shiftKey;
        };
        const onShiftBlur = () => {
            shiftHeld = false;
        };
        const win = containerEl.ownerDocument.defaultView;
        win?.addEventListener("keydown", onShiftKey, true);
        win?.addEventListener("keyup", onShiftKey, true);
        win?.addEventListener("blur", onShiftBlur);

        const onCopyCapture = (e: ClipboardEvent) => {
            if (shiftHeld) return;
            const active = containerEl.ownerDocument.activeElement;
            const rawTgt = e.target as Node | null;
            const tgt =
                rawTgt instanceof Element
                    ? rawTgt
                    : (rawTgt?.parentElement ?? null);
            const isEditable = (el: Element | null) =>
                !!el &&
                (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) ||
                    (el as HTMLElement).isContentEditable === true);
            if (isEditable(active) || isEditable(tgt)) return;
            const sel = containerEl.ownerDocument.getSelection();
            if (!sel || sel.isCollapsed || sel.rangeCount === 0) return;
            for (let i = 0; i < sel.rangeCount; i++) {
                if (
                    !containerEl.contains(
                        sel.getRangeAt(i).commonAncestorContainer,
                    )
                ) {
                    return;
                }
            }
            const raw = sel.toString();
            if (!raw || !e.clipboardData) return;
            e.clipboardData.setData(
                "text/plain",
                cleanPdfCopyText(s.normalizeSelectionText(raw)),
            );
            e.preventDefault();
            e.stopImmediatePropagation();
        };
        containerEl.addEventListener("copy", onCopyCapture, true);

        const figHover = attachPdfFigureHover({
            side,
            session: s,
            stageEl,
            containerEl,
            isBlocked: () => props.overlay?.hasOpenCard() ?? false,
            isLightboxOpen: () => props.overlay?.lightbox() != null,
            setHoverFig,
            openLightbox: (lb) => props.overlay?.openLightbox(lb),
        });

        const pinchHost = attachPdfPinchHost({
            session: s,
            stageEl,
            containerEl,
            viewerEl,
            canSync,
            applyScaleWith,
            invalidateGeom,
            markLayoutReady: () => {
                hasLayout = true;
            },
            onBeforeStart: () => {
                figHover.clearHover();
                cards.closeAll();
                props.onActivate?.();
            },
            onCommitZoom: (nextZoom) => {
                prevScaleValue = nextZoom;
                props.onZoom?.(nextZoom);
            },
        });
        abortPinch = pinchHost.abort;

        onCleanup(() => {
            abortPinch = () => {};
            pinchHost.dispose();
            figHover.dispose();
            win?.removeEventListener("keydown", onShiftKey, true);
            win?.removeEventListener("keyup", onShiftKey, true);
            win?.removeEventListener("blur", onShiftBlur);
            containerEl.removeEventListener("copy", onCopyCapture, true);
            detachWheel();
            destIndex.abort();
            cards.closeAll();
            props.overlay?.closeLightboxForSide(side);
            props.onDispose?.(handle);
            arxivOverlay?.dispose();
            arxivOverlay = undefined;
            sentOverlay?.dispose();
            sentOverlay = undefined;
            s.dispose();
            setSession(null);
        });
    });

    createEffect(() => {
        const s = session();
        if (!s || !s.loaded()) return;
        const key = paletteKeyOf();
        if (key === prevPaletteKey) return;
        prevPaletteKey = key;
        s.applyTheme();
    });

    let prevVisible = untrack(() => props.visible !== false);
    createEffect(() => {
        const vis = props.visible !== false;
        const turnedVisible = vis && !prevVisible;
        prevVisible = vis;
        if (!vis) abortPinch();
        if (turnedVisible && canSync()) {
            syncLayout(props.takeTargetPos?.());
        }
    });

    createEffect(() => {
        const next = props.scaleValue;
        if (next === prevScaleValue) return;
        prevScaleValue = next;
        if (untrack(() => props.visible !== false) && hasLayout) {
            syncLayout();
        }
    });

    createEffect(() => {
        const s = session();
        if (!s) return;
        const bus = s.eventBus;
        for (const ev of [
            "scalechanging",
            "rotationchanging",
            "pagesinit",
            "pagesloaded",
            "pagesdestroy",
        ]) {
            bus.on(ev, invalidateGeom);
        }
        const onPageChange = (e: { pageNumber?: number }) => {
            if (typeof e?.pageNumber === "number") {
                destIndex.scanWindow(e.pageNumber);
            }
        };
        bus.on("pagechanging", onPageChange);

        const isRelativeScale = (sv: string) =>
            sv === "page-width" || sv === "page-fit" || sv === "auto";
        const container = s.viewer.container;
        let lastWidth = container.clientWidth;
        let fitTimer: number | undefined;

        const ro =
            typeof ResizeObserver === "function"
                ? new ResizeObserver(() => {
                      if (untrack(() => props.dividerDragging)) return;
                      const nextW = container.clientWidth;
                      if (nextW <= 0) {
                          lastWidth = 0;
                          if (fitTimer !== undefined) {
                              window.clearTimeout(fitTimer);
                              fitTimer = undefined;
                          }
                          return;
                      }
                      const wasHidden = lastWidth <= 0;
                      if (wasHidden) {
                          lastWidth = nextW;
                          invalidateGeom();
                          if (
                              !hasLayout &&
                              untrack(() => props.visible !== false)
                          ) {
                              syncLayout(props.takeTargetPos?.());
                          }
                          return;
                      }
                      if (Math.abs(nextW - lastWidth) < 2) return;
                      invalidateGeom();
                      lastWidth = nextW;
                      if (fitTimer !== undefined) {
                          window.clearTimeout(fitTimer);
                          fitTimer = undefined;
                      }
                      fitTimer = window.setTimeout(() => {
                          fitTimer = undefined;
                          if (untrack(() => props.dividerDragging)) return;
                          const sv =
                              untrack(() => props.scaleValue) ?? "page-width";
                          if (isRelativeScale(sv)) syncLayout();
                      }, 80);
                  })
                : null;
        ro?.observe(container);

        onPaneScroll(container, () => props.onScroll?.());

        onCleanup(() => {
            for (const ev of [
                "scalechanging",
                "rotationchanging",
                "pagesinit",
                "pagesloaded",
                "pagesdestroy",
            ]) {
                bus.off(ev, invalidateGeom);
            }
            bus.off("pagechanging", onPageChange);
            if (fitTimer !== undefined) {
                window.clearTimeout(fitTimer);
                fitTimer = undefined;
            }
            ro?.disconnect();
        });
    });

    createEffect(() => {
        const title = session()?.meta().title;
        if (title) props.onDocTitle?.(title);
    });

    createEffect(() => {
        const s = session();
        if (!s) return;
        props.onPageChange?.(s.pageNumber(), s.numPages());
    });

    createEffect(() => {
        if (session()?.error() && props.visible !== false) {
            props.onSettled?.();
        }
    });

    return (
        <div
            ref={(el) => (paneEl = el)}
            class="pane pane-pdf"
            classList={{ active: !!props.active }}
            data-side={props.side}
            onPointerDown={() => props.onActivate?.()}
        >
            <div class="pane-body">
                {/* pdfjs-dist@6.3 硬约束 DOM 壳：pdf-stage(relative) → pdf-container(absolute;inset:0;overflow:auto) → .pdfViewer */}
                <div ref={(el) => (stageEl = el)} class="pdf-stage">
                    <div
                        ref={(el) => (containerEl = el)}
                        class="pdf-container"
                        tabindex="0"
                    >
                        <div ref={(el) => (viewerEl = el)} class="pdfViewer" />
                    </div>
                    <Show when={hoverFig()}>
                        {(hf) => (
                            <button
                                type="button"
                                class="fig-zoom-btn"
                                style={{
                                    top: `${Math.round(hf().top)}px`,
                                    left: `${Math.round(hf().left)}px`,
                                }}
                                title={t.pane.figZoom}
                                aria-label={t.pane.figZoom}
                                onClick={(e) => {
                                    e.stopPropagation();
                                    const cur = hf();
                                    setHoverFig(null);
                                    props.overlay?.openLightbox({
                                        side,
                                        pdfPage: cur.pdfPage,
                                        box: cur.box,
                                        pageNum: cur.pageNum,
                                        figLabel: `p.${cur.pageNum}`,
                                        fallbackFocus: () => containerEl,
                                    });
                                }}
                            >
                                <svg
                                    viewBox="0 0 24 24"
                                    width="13"
                                    height="13"
                                    fill="none"
                                    stroke="currentColor"
                                    stroke-width="1.8"
                                    stroke-linecap="round"
                                    stroke-linejoin="round"
                                    aria-hidden="true"
                                >
                                    <polyline points="15 3 21 3 21 9" />
                                    <polyline points="9 21 3 21 3 15" />
                                    <line x1="21" y1="3" x2="14" y2="10" />
                                    <line x1="3" y1="21" x2="10" y2="14" />
                                </svg>
                            </button>
                        )}
                    </Show>
                </div>
                <Show when={!session()?.loaded() && !session()?.error()}>
                    <div class="pane-veil">
                        <div
                            class="spinner"
                            role="status"
                            aria-label={t.pane.pdfLoading}
                        />
                    </div>
                </Show>
                <Show when={session()?.error()}>
                    {(e) => (
                        <div
                            class="pane-veil pane-error"
                            style={{ "flex-direction": "column", gap: "8px" }}
                        >
                            <span>
                                {t.pane.pdfError}
                                {e()}
                            </span>
                            <Show when={props.onReload}>
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    onClick={() => props.onReload?.()}
                                >
                                    {t.reader.retry}
                                </button>
                            </Show>
                        </div>
                    )}
                </Show>
            </div>
        </div>
    );
}
