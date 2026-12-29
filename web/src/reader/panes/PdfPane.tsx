/**
 * PDF 阅读窗格：基于 pdfjs-dist@6.3 渲染文档页面、文本层、注解层与悬浮卡片。
 */

import "pdfjs-dist/web/pdf_viewer.css";
import "../../styles/pdfjs.css";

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
import type { PdfDocLike } from "../cite/citations";
import CiteCard, { CiteCardBody } from "../cards/CiteCard";
import UsagesCard from "../cards/UsagesCard";
import { currentPdfTheme } from "../pdf/pdfTheme";
import { createPdfSession, type PdfSession } from "../pdf/pdfSession";
import {
    createPdfSentOverlay,
    type PdfSentOverlay,
} from "../pdf/pdfSentOverlay";
import { createPdfArxivOverlay } from "../pdf/pdfArxivOverlay";
import { createPdfDestIndex } from "../pdf/pdfDestIndex";
import {
    attachWheelForward,
    createDestFlash,
    createPdfInspect,
    createPdfNav,
    resolveExplicitDestPos,
    type PaneHandle,
    type PdfPaneProps,
} from "../pdf/pdfAnchors";
import { usePdfCards } from "../pdf/pdfCards";
import { clamp } from "../logic/paneUtils";
import {
    attachPinchGesture,
    ZOOM_MAX,
    ZOOM_MIN,
    type PinchController,
} from "../logic/pinchZoom";
import { cleanPdfCopyText } from "../logic/cleanCopyText";
import { t } from "../../i18n";
import {
    detectPageFigures,
    readCachedFigures,
    type FigBox,
} from "../pdf/pdfFigureDetect";
import FigureLightbox, { type LightboxPdfPage } from "./FigureLightbox";

const SCROLL_IDLE_MS = 200;
const HOVER_REST_MS = 250;
const DBLCLICK_MAX_OPS = 150_000;
const DBLCLICK_MAX_MS = 20;
const ZOOM_BTN_SIZE = 26;
const ZOOM_BTN_PAD = 8;
const HOVER_IGNORE_SEL = "a, button, input, textarea, select, .reader-pop";
const DBLCLICK_IGNORE_SEL =
    ".textLayer span, a, button, input, .annotationLayer, .reader-pop";

interface LightboxState {
    pdfPage: LightboxPdfPage;
    box: FigBox;
    pageNum: number;
    figLabel: string;
}

interface HoverFigState {
    pageNum: number;
    pdfPage: LightboxPdfPage;
    box: FigBox;
    top: number;
    left: number;
}

function hitFigureBox(boxes: FigBox[], fx: number, fy: number): FigBox | null {
    let best: FigBox | null = null;
    let bestArea = Infinity;
    for (const b of boxes) {
        if (fx >= b.x0 && fx <= b.x1 && fy >= b.y0 && fy <= b.y1) {
            const area = (b.x1 - b.x0) * (b.y1 - b.y0);
            if (area < bestArea) {
                best = b;
                bestArea = area;
            }
        }
    }
    return best;
}

const clampViewportFrac = (v?: number): number =>
    v != null && Number.isFinite(v) ? Math.min(Math.max(v, 0.12), 0.78) : 0.18;

export default function PdfPane(props: PdfPaneProps) {
    let paneEl!: HTMLDivElement;
    let stageEl!: HTMLDivElement;
    let containerEl!: HTMLDivElement;
    let viewerEl!: HTMLDivElement;

    const [session, setSession] = createSignal<PdfSession | null>(null);
    const [lightbox, setLightbox] = createSignal<LightboxState | null>(null);
    const [hoverFig, setHoverFig] = createSignal<HoverFigState | null>(null);

    const closeLightbox = () => setLightbox(null);

    const pdfDoc = (): PdfDocLike | null =>
        (session()?.document() ?? null) as unknown as PdfDocLike | null;
    const pageDivOf = (page: number) => session()?.pageDiv(page);

    // 3 级懒加载 dest/seqPage 索引（首开仅扫 currentPage ± 2）
    const destIndex = createPdfDestIndex({
        pdfDoc,
        numPages: () => session()?.numPages() ?? 0,
        currentPage: () => session()?.pageNumber() ?? 1,
        skipTlxs: () => !!props.hasSentmap,
    });

    const flash = createDestFlash({
        pageDiv: pageDivOf,
        destIndex,
        pdfDoc,
    });
    let sentOverlay: PdfSentOverlay | undefined;
    let arxivOverlay: { dispose(): void } | undefined;

    const inspect = createPdfInspect({
        container: () => session()?.viewer.container,
        destIndex,
        pageDiv: pageDivOf,
        openCard: (a) => cards.openCard(a),
        openUsagesFor: (tgt, a, at) => cards.openUsagesFor(tgt, a, at),
    });

    const cards = usePdfCards({
        session,
        paneEl: () => paneEl,
        pdfDoc,
        destIndex,
        pageDiv: pageDivOf,
        citeIndex: () => props.citeIndex,
        citeMeta: (key) => props.citeMeta?.(key),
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
        const viewer = s.viewer as unknown as {
            defaultRenderingQueue?: boolean;
            update(): void;
        };
        const prevQueue = viewer.defaultRenderingQueue;
        viewer.defaultRenderingQueue = false;
        let shouldUpdate = true;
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

    let edSelected = false;

    const handle: PaneHandle = {
        side: untrack(() => props.side),
        get el() {
            const s = session();
            if (!s) throw new Error("PdfPane: session not mounted");
            return s.viewer.container;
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
        capture() {
            return capturePos(this);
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
        escOpen: (l) =>
            l === "lightbox"
                ? lightbox() != null
                : l === "cite"
                  ? cards.card() != null || cards.ucard() != null
                  : false,
        escClose: (l) => {
            if (l === "lightbox") closeLightbox();
            else if (l === "cite") cards.closeAll();
        },
        pdfjsState: () => ({
            armed: (session()?.annotationEditorMode() ?? 0) !== 0,
            selected: edSelected,
        }),
        seqPage: (seq) => {
            const hit = destIndex.seqPageMap.get(seq);
            if (hit) return hit.page;
            // 缺失时按需触发全页扫描（Tier 3a，需显式开启 seq 解析）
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
            side: untrack(() => props.side),
            container: containerEl,
            viewerEl,
            onReady() {
                invalidateGeom();
                if (canSync()) {
                    syncLayout(props.takeTargetPos?.());
                }
                props.onReady?.(handle);
                // Tier 1：首屏第 1 页出图后再扫当前视口页 ±2，避免抢占首屏 render()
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

        // PDF.js 在 .textLayer 冒泡阶段拦截 copy 并调用 stopEvent，必须在捕获阶段先清洗剪贴板文本。
        // 按住 Shift 复制时跳过清洗，保留原始 PDF.js 文本层输出作逃生口。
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
            const normalized = s.normalizeSelectionText(raw);
            e.clipboardData.setData("text/plain", cleanPdfCopyText(normalized));
            e.preventDefault();
            e.stopImmediatePropagation();
        };
        containerEl.addEventListener("copy", onCopyCapture, true);

        // 图片放大：被动滚动静默 + 指针停驻 250ms 后仅查缓存 opList，零主线程卡顿
        let isScrolling = false;
        let scrollIdleTimer = 0;
        let restTimer = 0;
        let moveRaf = 0;
        let pendingMoveEvent: PointerEvent | null = null;
        let lastX = 0;
        let lastY = 0;
        let lastHoverPageNum = 0;
        let lastHoverPageEl: HTMLElement | null = null;
        let disposed = false;

        const cancelPendingMove = () => {
            if (moveRaf) {
                window.cancelAnimationFrame(moveRaf);
                moveRaf = 0;
            }
            pendingMoveEvent = null;
        };

        const clearRestTimer = () => {
            cancelPendingMove();
            if (restTimer) {
                window.clearTimeout(restTimer);
                restTimer = 0;
            }
        };

        const hasSelection = () => {
            const sel = containerEl.ownerDocument.getSelection();
            return !!sel && !sel.isCollapsed;
        };

        const pdfPageOf = (pageNum: number): LightboxPdfPage | undefined => {
            const pv = s.pageViews()[pageNum - 1];
            return pv?.pdfPage as unknown as LightboxPdfPage | undefined;
        };

        const placeHoverBtn = (
            clientX: number,
            clientY: number,
            pageEl: HTMLElement,
            pdfPage: LightboxPdfPage,
            pageNum: number,
            boxes: FigBox[],
        ) => {
            if (!boxes.length || !stageEl || !pageEl.isConnected) {
                setHoverFig(null);
                return;
            }
            const pageRect = pageEl.getBoundingClientRect();
            if (pageRect.width <= 0 || pageRect.height <= 0) {
                setHoverFig(null);
                return;
            }
            const fx = (clientX - pageRect.left) / pageRect.width;
            const fy = (clientY - pageRect.top) / pageRect.height;
            const hit = hitFigureBox(boxes, fx, fy);
            if (!hit) {
                setHoverFig(null);
                return;
            }
            const stageRect = stageEl.getBoundingClientRect();
            const figLeft =
                pageRect.left - stageRect.left + hit.x0 * pageRect.width;
            const figRight =
                pageRect.left - stageRect.left + hit.x1 * pageRect.width;
            const figTop =
                pageRect.top - stageRect.top + hit.y0 * pageRect.height;
            const figBottom =
                pageRect.top - stageRect.top + hit.y1 * pageRect.height;
            if (
                figBottom < ZOOM_BTN_PAD ||
                figTop > stageRect.height - ZOOM_BTN_PAD ||
                figRight < ZOOM_BTN_PAD ||
                figLeft > stageRect.width - ZOOM_BTN_PAD
            ) {
                setHoverFig(null);
                return;
            }
            const maxLeft = Math.max(
                ZOOM_BTN_PAD,
                stageRect.width - ZOOM_BTN_SIZE - ZOOM_BTN_PAD,
            );
            const maxTop = Math.max(
                ZOOM_BTN_PAD,
                stageRect.height - ZOOM_BTN_SIZE - ZOOM_BTN_PAD,
            );
            const left = Math.max(
                ZOOM_BTN_PAD,
                Math.min(
                    Math.max(
                        figLeft + ZOOM_BTN_PAD,
                        figRight - ZOOM_BTN_SIZE - ZOOM_BTN_PAD,
                    ),
                    maxLeft,
                ),
            );
            const top = Math.min(
                Math.max(ZOOM_BTN_PAD, figTop + ZOOM_BTN_PAD),
                maxTop,
            );
            setHoverFig({ pageNum, pdfPage, box: hit, top, left });
        };

        const onScrollPassive = () => {
            isScrolling = true;
            clearRestTimer();
            setHoverFig(null);
            if (scrollIdleTimer) window.clearTimeout(scrollIdleTimer);
            scrollIdleTimer = window.setTimeout(() => {
                scrollIdleTimer = 0;
                isScrolling = false;
            }, SCROLL_IDLE_MS);
        };

        const handleStagePointerMove = (e: PointerEvent) => {
            const tgt = e.target instanceof Element ? e.target : null;
            if (tgt?.closest(".fig-zoom-btn")) return;
            if (
                isScrolling ||
                lightbox() != null ||
                hasSelection() ||
                cards.card() != null ||
                cards.ucard() != null ||
                tgt?.closest(HOVER_IGNORE_SEL)
            ) {
                clearRestTimer();
                setHoverFig(null);
                return;
            }
            const pageEl =
                tgt?.closest<HTMLElement>("[data-page-number]") ?? null;
            if (!pageEl || !containerEl.contains(pageEl)) {
                clearRestTimer();
                lastHoverPageNum = 0;
                lastHoverPageEl = null;
                setHoverFig(null);
                return;
            }
            const pageNum = Number(pageEl.getAttribute("data-page-number"));
            if (!Number.isFinite(pageNum) || pageNum < 1) {
                clearRestTimer();
                setHoverFig(null);
                return;
            }
            const pdfPage = pdfPageOf(pageNum);
            if (!pdfPage) {
                clearRestTimer();
                setHoverFig(null);
                return;
            }
            lastX = e.clientX;
            lastY = e.clientY;
            lastHoverPageNum = pageNum;
            lastHoverPageEl = pageEl;

            const cached = readCachedFigures(pdfPage);
            if (cached !== null) {
                clearRestTimer();
                placeHoverBtn(
                    e.clientX,
                    e.clientY,
                    pageEl,
                    pdfPage,
                    pageNum,
                    cached,
                );
                return;
            }
            setHoverFig(null);
            clearRestTimer();
            restTimer = window.setTimeout(() => {
                restTimer = 0;
                if (
                    disposed ||
                    isScrolling ||
                    lightbox() != null ||
                    lastHoverPageNum !== pageNum ||
                    !lastHoverPageEl
                ) {
                    return;
                }
                void detectPageFigures(pdfPage).then((boxes) => {
                    if (
                        disposed ||
                        isScrolling ||
                        lightbox() != null ||
                        lastHoverPageNum !== pageNum ||
                        !lastHoverPageEl ||
                        hasSelection() ||
                        cards.card() != null ||
                        cards.ucard() != null
                    ) {
                        return;
                    }
                    placeHoverBtn(
                        lastX,
                        lastY,
                        lastHoverPageEl,
                        pdfPage,
                        pageNum,
                        boxes,
                    );
                });
            }, HOVER_REST_MS);
        };

        const onStagePointerMove = (e: PointerEvent) => {
            pendingMoveEvent = e;
            if (moveRaf) return;
            moveRaf = window.requestAnimationFrame(() => {
                moveRaf = 0;
                const ev = pendingMoveEvent;
                pendingMoveEvent = null;
                if (disposed || !ev) return;
                handleStagePointerMove(ev);
            });
        };

        const onStagePointerLeave = () => {
            clearRestTimer();
            lastHoverPageNum = 0;
            lastHoverPageEl = null;
            setHoverFig(null);
        };

        const onDblClick = (e: MouseEvent) => {
            if (
                e.button !== 0 ||
                e.ctrlKey ||
                e.metaKey ||
                e.altKey ||
                e.shiftKey ||
                hasSelection() ||
                cards.card() != null ||
                cards.ucard() != null
            ) {
                return;
            }
            const tgt = e.target instanceof Element ? e.target : null;
            if (!tgt || tgt.closest(DBLCLICK_IGNORE_SEL)) return;
            const pageEl = tgt.closest<HTMLElement>("[data-page-number]");
            if (!pageEl || !containerEl.contains(pageEl)) return;
            const pageNum = Number(pageEl.getAttribute("data-page-number"));
            if (!Number.isFinite(pageNum) || pageNum < 1) return;
            const pdfPage = pdfPageOf(pageNum);
            if (!pdfPage) return;
            const pageRect = pageEl.getBoundingClientRect();
            if (pageRect.width <= 0 || pageRect.height <= 0) return;
            const fx = (e.clientX - pageRect.left) / pageRect.width;
            const fy = (e.clientY - pageRect.top) / pageRect.height;

            void detectPageFigures(pdfPage, {
                allowFetch: true,
                maxOps: DBLCLICK_MAX_OPS,
                maxMs: DBLCLICK_MAX_MS,
            }).then((boxes) => {
                if (disposed || session() !== s || !boxes.length) return;
                const hit = hitFigureBox(boxes, fx, fy);
                if (!hit) return;
                setHoverFig(null);
                setLightbox({
                    pdfPage,
                    box: hit,
                    pageNum,
                    figLabel: `p.${pageNum}`,
                });
            });
        };

        const clearHover = () => {
            clearRestTimer();
            lastHoverPageNum = 0;
            lastHoverPageEl = null;
            setHoverFig(null);
        };

        // 捏合缩放：预览期零布局重排，以 CSS transform + ::after 钉住滚动底板；提交期一次原子重排
        interface PinchState {
            cr: DOMRect;
            Wc: number;
            Hc: number;
            sl0: number;
            st0: number;
            sw0: number;
            sh0: number;
            s0: number;
            curScale: number;
            anchorPage: number;
            px0: number;
            py0: number;
            fx: number;
            fy: number;
            Wmax0: number;
            Wa0: number;
            La0: number;
            gapsAbove: number;
            gapsBelow: number;
            panX: number;
            panY: number;
            targetX: number;
            targetY: number;
        }
        let pinch: PinchState | null = null;
        let pinchRaf = 0;
        let pinchCtl: PinchController | null = null;

        const computePinchTransform = (p: PinchState) => {
            const r = p.curScale / p.s0;
            const rawUx = p.px0 * (1 - r) + p.panX;
            const rawUy = p.py0 * (1 - r) + p.panY;

            const maxSl = Math.max(0, r * p.Wmax0 - p.Wc);
            const La1 = Math.max(0, (p.Wc - r * p.Wa0) / 2);
            const curL = r * (p.La0 - p.sl0);
            const ux = clamp(rawUx, La1 - maxSl - curL, La1 - curL);

            const topVis = r * p.st0;
            const grow = Math.max(0, r - 1);
            const maxUy = topVis - grow * p.gapsAbove;
            const minUy = Math.min(
                maxUy,
                Math.min(0, p.Hc - r * p.sh0) + topVis + grow * p.gapsBelow,
            );
            const uy = clamp(rawUy, minUy, maxUy);

            p.targetX = p.cr.left + r * p.px0 + ux;
            p.targetY = p.cr.top + r * p.py0 + uy;
            return { r, ux, uy };
        };

        abortPinch = () => {
            if (pinchRaf) {
                window.cancelAnimationFrame(pinchRaf);
                pinchRaf = 0;
            }
            pinchCtl?.cancel();
            if (!pinch) return;
            pinch = null;
            containerEl.classList.remove("is-pinching");
            containerEl.style.removeProperty("--pinch-sw");
            containerEl.style.removeProperty("--pinch-sh");
            viewerEl.style.transform = "";
            viewerEl.style.transformOrigin = "";
        };

        pinchCtl = attachPinchGesture(stageEl, {
            onStart(x, y) {
                if (!canSync()) return false;
                const s0 = Number(s.viewer.currentScale) || 0;
                if (!(s0 > 0)) return false;
                const hitPg = containerEl.ownerDocument
                    .elementFromPoint?.(x, y)
                    ?.closest<HTMLElement>("[data-page-number]");
                const hitNum =
                    hitPg && containerEl.contains(hitPg)
                        ? Number(hitPg.getAttribute("data-page-number"))
                        : NaN;
                const anchorPage =
                    Number.isFinite(hitNum) && hitNum >= 1
                        ? hitNum
                        : s.pageNumber();
                const pgEl = s.pageDiv(anchorPage);
                if (!pgEl) return false;
                const pr = pgEl.getBoundingClientRect();
                if (!(pr.width > 0) || !(pr.height > 0)) return false;
                clearHover();
                cards.closeAll();
                props.onActivate?.();
                const cr = containerEl.getBoundingClientRect();
                const Wc = containerEl.clientWidth;
                const Hc = containerEl.clientHeight;
                const sl0 = containerEl.scrollLeft;
                const st0 = containerEl.scrollTop;
                const sw0 = containerEl.scrollWidth;
                const sh0 = containerEl.scrollHeight;
                let Wmax0 = 0;
                let pagesAbove = 0;
                let pagesBelow = 0;
                const views = s.pageViews();
                for (let i = 0; i < views.length; i++) {
                    const d = views[i]?.div;
                    if (!d) continue;
                    if (d.offsetWidth > Wmax0) Wmax0 = d.offsetWidth;
                    if (i < anchorPage - 1) pagesAbove += d.offsetHeight;
                    else if (i > anchorPage - 1) pagesBelow += d.offsetHeight;
                }
                if (!(Wmax0 > 0)) Wmax0 = sw0 || pr.width;
                const gapsAbove = Math.max(0, pgEl.offsetTop - pagesAbove);
                const gapsBelow = Math.max(
                    0,
                    sh0 - pgEl.offsetTop - pgEl.offsetHeight - pagesBelow,
                );
                pinch = {
                    cr,
                    Wc,
                    Hc,
                    sl0,
                    st0,
                    sw0,
                    sh0,
                    s0,
                    curScale: s0,
                    anchorPage,
                    px0: x - cr.left,
                    py0: y - cr.top,
                    fx: (x - pr.left) / pr.width,
                    fy: (y - pr.top) / pr.height,
                    Wmax0,
                    Wa0: pr.width,
                    La0: pr.left - cr.left + sl0,
                    gapsAbove,
                    gapsBelow,
                    panX: 0,
                    panY: 0,
                    targetX: x,
                    targetY: y,
                };
                containerEl.style.setProperty("--pinch-sw", `${sw0}px`);
                containerEl.style.setProperty("--pinch-sh", `${sh0}px`);
                containerEl.classList.add("is-pinching");
                viewerEl.style.transformOrigin = `${sl0}px ${st0}px`;
            },
            onChange(factor, _x, _y, dx, dy) {
                const p = pinch;
                if (!p) return;
                p.curScale = clamp(
                    p.curScale * factor,
                    Math.min(p.s0, ZOOM_MIN / 100),
                    Math.max(p.s0, ZOOM_MAX / 100),
                );
                p.panX += dx;
                p.panY += dy;
                if (pinchRaf) return;
                pinchRaf = window.requestAnimationFrame(() => {
                    pinchRaf = 0;
                    if (!pinch) return;
                    const { r, ux, uy } = computePinchTransform(pinch);
                    viewerEl.style.transform = `translate3d(${ux}px, ${uy}px, 0) scale(${r})`;
                });
            },
            onEnd(cancelled) {
                const p = pinch;
                if (pinchRaf) {
                    window.cancelAnimationFrame(pinchRaf);
                    pinchRaf = 0;
                }
                if (p && !cancelled) computePinchTransform(p);
                abortPinch();
                if (cancelled || !p || !canSync()) return;
                if (Math.abs(p.curScale - p.s0) < 0.005) {
                    containerEl.scrollLeft -= p.panX;
                    containerEl.scrollTop -= p.panY;
                    return;
                }
                const nextPct = clamp(
                    Math.round(p.curScale * 100),
                    ZOOM_MIN,
                    ZOOM_MAX,
                );
                const curPct = Math.round(p.s0 * 100);
                if (nextPct === curPct) {
                    containerEl.scrollLeft -= p.panX;
                    containerEl.scrollTop -= p.panY;
                    return;
                }
                const nextZoom = `${nextPct}%`;
                applyScaleWith(nextZoom, () => {
                    invalidateGeom();
                    const pgNow = s.pageDiv(p.anchorPage);
                    if (pgNow) {
                        const rNow = pgNow.getBoundingClientRect();
                        containerEl.scrollLeft +=
                            rNow.left + p.fx * rNow.width - p.targetX;
                        containerEl.scrollTop +=
                            rNow.top + p.fy * rNow.height - p.targetY;
                    }
                    hasLayout = true;
                });
                prevScaleValue = nextZoom;
                props.onZoom?.(nextZoom);
            },
        });

        containerEl.addEventListener("scroll", onScrollPassive, {
            passive: true,
        });
        stageEl.addEventListener("pointermove", onStagePointerMove);
        stageEl.addEventListener("pointerleave", onStagePointerLeave);
        containerEl.addEventListener("dblclick", onDblClick);
        s.eventBus.on("scalechanging", clearHover);
        s.eventBus.on("rotationchanging", clearHover);

        onCleanup(() => {
            disposed = true;
            abortPinch();
            abortPinch = () => {};
            pinchCtl?.dispose();
            pinchCtl = null;
            clearRestTimer();
            if (scrollIdleTimer) window.clearTimeout(scrollIdleTimer);
            containerEl.removeEventListener("scroll", onScrollPassive);
            stageEl.removeEventListener("pointermove", onStagePointerMove);
            stageEl.removeEventListener("pointerleave", onStagePointerLeave);
            containerEl.removeEventListener("dblclick", onDblClick);
            s.eventBus.off("scalechanging", clearHover);
            s.eventBus.off("rotationchanging", clearHover);
            setHoverFig(null);
            setLightbox(null);
            win?.removeEventListener("keydown", onShiftKey, true);
            win?.removeEventListener("keyup", onShiftKey, true);
            win?.removeEventListener("blur", onShiftBlur);
            containerEl.removeEventListener("copy", onCopyCapture, true);
            detachWheel();
            destIndex.abort();
            props.onDispose?.(handle);
            arxivOverlay?.dispose();
            arxivOverlay = undefined;
            sentOverlay?.dispose();
            sentOverlay = undefined;
            s.dispose();
            setSession(null);
        });
    });

    // 纸面色板变化 → applyTheme（切回 "none" 时自动 detach Blender；首挂色板已在 createPdfSession 时记录）
    createEffect(() => {
        const s = session();
        if (!s || !s.loaded()) return;
        const key = paletteKeyOf();
        if (key === prevPaletteKey) return;
        prevPaletteKey = key;
        s.applyTheme();
    });

    // 可见性 false → true：0ms 同步重算布局并消费待恢复位置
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

    // 缩放值变化：可见且完成首排后统一经 syncLayout 原子更新（untrack visible，避免与 visible effect 双触）
    createEffect(() => {
        const next = props.scaleValue;
        if (next === prevScaleValue) return;
        prevScaleValue = next;
        if (untrack(() => props.visible !== false) && hasLayout) {
            syncLayout();
        }
    });

    // 几何缓存失效 + editingstateschanged + 翻页滑窗扫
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
        const onEdState = (e: object) => {
            const d = e as {
                details?: { hasSelectedEditor?: boolean };
                hasSelectedEditor?: boolean;
            };
            edSelected = !!(
                d.details?.hasSelectedEditor ?? d.hasSelectedEditor
            );
        };
        const onPageChange = (e: { pageNumber?: number }) => {
            if (typeof e?.pageNumber === "number") {
                destIndex.scanWindow(e.pageNumber);
            }
        };
        bus.on("editingstateschanged", onEdState);
        bus.on("pagechanging", onPageChange);

        // 容器宽度变化（分栏拖条 / 侧栏展开）：仅在已可见且宽度变化 ≥2px 时防抖 80ms 重算相对缩放；
        // 隐藏态与 false → true 切换分别由 canSync 与 visible effect 接管。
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
            bus.off("editingstateschanged", onEdState);
            bus.off("pagechanging", onPageChange);
            if (fitTimer !== undefined) {
                window.clearTimeout(fitTimer);
                fitTimer = undefined;
            }
            ro?.disconnect();
        });
    });

    // 文档标题上报
    createEffect(() => {
        const title = session()?.meta().title;
        if (title) props.onDocTitle?.(title);
    });

    // 页码上报
    createEffect(() => {
        const s = session();
        if (!s) return;
        props.onPageChange?.(s.pageNumber(), s.numPages());
    });

    // 首屏加载失败时同样释放次级资源门控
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
                                    setLightbox({
                                        pdfPage: cur.pdfPage,
                                        box: cur.box,
                                        pageNum: cur.pageNum,
                                        figLabel: `p.${cur.pageNum}`,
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
                <Show when={lightbox()}>
                    {(lb) => (
                        <FigureLightbox
                            pdfPage={lb().pdfPage}
                            box={lb().box}
                            pageNum={lb().pageNum}
                            figLabel={lb().figLabel}
                            fallbackFocus={() => containerEl}
                            onClose={closeLightbox}
                        />
                    )}
                </Show>
                <Show when={cards.card()}>
                    {(c) => (
                        <CiteCard
                            rect={c().rect}
                            onCardEnter={cards.onCardEnter}
                            onCardLeave={cards.onCardLeave}
                        >
                            <CiteCardBody
                                entry={c().entry}
                                meta={() => {
                                    const en = c().entry;
                                    return en
                                        ? props.citeMeta?.(en.key)
                                        : undefined;
                                }}
                                loading={c().loading}
                                notFound={c().notFound}
                                kept={props.citeKept?.(cards.citeKey(c()))}
                                onShowUsages={
                                    destIndex.destNames.has(c().dest) ||
                                    destIndex.destSites.get(c().dest)?.length
                                        ? () =>
                                              cards.openUsagesFor(
                                                  c().dest,
                                                  cards.curAnchor(),
                                              )
                                        : undefined
                                }
                                usagesCount={
                                    destIndex.destSites.get(c().dest)?.length
                                }
                                onToggleKeep={
                                    props.onToggleKeep
                                        ? () =>
                                              props.onToggleKeep?.(
                                                  cards.citeKey(c()),
                                                  cards.keepPayload(c()),
                                              )
                                        : undefined
                                }
                                onTranslate={
                                    props.onTranslateRef
                                        ? () =>
                                              props.onTranslateRef?.(
                                                  c().entry ?? {
                                                      key: cards.citeKey(c()),
                                                      order: 0,
                                                      label: "",
                                                      text: "",
                                                  },
                                              )
                                        : undefined
                                }
                                refTask={props.refStatusOf}
                                onJump={() => {
                                    const ls = session()?.linkService;
                                    if (ls) void ls.goToDestination(c().dest);
                                    cards.closeCard();
                                }}
                            />
                        </CiteCard>
                    )}
                </Show>
                <Show when={cards.ucard()}>
                    {(u) => (
                        <UsagesCard
                            rect={u().rect}
                            entry={u().entry}
                            onCardEnter={cards.onCardEnter}
                            onCardLeave={cards.onCardLeave}
                            onJump={(s) => {
                                const j = cards.usageJumps()[s.order];
                                const ls = session()?.linkService;
                                if (j && ls)
                                    void ls.goToDestination([
                                        j.page - 1,
                                        { name: "XYZ" },
                                        null,
                                        j.y,
                                        null,
                                    ]);
                                cards.closeUcard();
                            }}
                            onJumpTarget={() => {
                                const ls = session()?.linkService;
                                if (ls)
                                    void ls.goToDestination(
                                        u().entry.target.id,
                                    );
                                cards.closeUcard();
                            }}
                        />
                    )}
                </Show>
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
