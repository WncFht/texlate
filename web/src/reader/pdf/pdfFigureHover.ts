// pdfFigureHover —— PDF 插图悬停放大钮与双击灯箱触发控制器（自 PdfPane.tsx 拆出）。

import {
    detectPageFigures,
    readCachedFigures,
    type FigBox,
} from "./pdfFigureDetect";
import type { PdfSession } from "./pdfSession";
import type { LightboxPdfPage } from "../panes/FigureLightbox";
import type { LightboxOverlayState } from "../state/overlayHost";
import type { DocId } from "../logic/alignment";

const SCROLL_IDLE_MS = 200;
const HOVER_REST_MS = 250;
const DBLCLICK_MAX_OPS = 150_000;
const DBLCLICK_MAX_MS = 20;
const ZOOM_BTN_SIZE = 26;
const ZOOM_BTN_PAD = 8;
const HOVER_IGNORE_SEL = "a, button, input, textarea, select, .reader-pop";
const DBLCLICK_IGNORE_SEL =
    ".textLayer span, a, button, input, .annotationLayer, .reader-pop";

export interface HoverFigState {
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

export interface PdfFigureHoverDeps {
    side: DocId;
    session: PdfSession;
    stageEl: HTMLElement;
    containerEl: HTMLElement;
    isBlocked(): boolean;
    isLightboxOpen(): boolean;
    setHoverFig(v: HoverFigState | null): void;
    openLightbox(lb: LightboxOverlayState): void;
}

export function attachPdfFigureHover(deps: PdfFigureHoverDeps): {
    clearHover(): void;
    dispose(): void;
} {
    const { session: s, stageEl, containerEl } = deps;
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

    const clearHover = () => {
        clearRestTimer();
        lastHoverPageNum = 0;
        lastHoverPageEl = null;
        deps.setHoverFig(null);
    };

    const hasSelection = () => {
        const sel = containerEl.ownerDocument.getSelection();
        return !!sel && !sel.isCollapsed;
    };

    const pdfPageOf = (pageNum: number): LightboxPdfPage | undefined =>
        s.pageViews()[pageNum - 1]?.pdfPage;

    const placeHoverBtn = (
        clientX: number,
        clientY: number,
        pageEl: HTMLElement,
        pdfPage: LightboxPdfPage,
        pageNum: number,
        boxes: FigBox[],
    ) => {
        if (!boxes.length || !pageEl.isConnected) {
            deps.setHoverFig(null);
            return;
        }
        const pageRect = pageEl.getBoundingClientRect();
        if (pageRect.width <= 0 || pageRect.height <= 0) {
            deps.setHoverFig(null);
            return;
        }
        const fx = (clientX - pageRect.left) / pageRect.width;
        const fy = (clientY - pageRect.top) / pageRect.height;
        const hit = hitFigureBox(boxes, fx, fy);
        if (!hit) {
            deps.setHoverFig(null);
            return;
        }
        const stageRect = stageEl.getBoundingClientRect();
        const figLeft =
            pageRect.left - stageRect.left + hit.x0 * pageRect.width;
        const figRight =
            pageRect.left - stageRect.left + hit.x1 * pageRect.width;
        const figTop = pageRect.top - stageRect.top + hit.y0 * pageRect.height;
        const figBottom =
            pageRect.top - stageRect.top + hit.y1 * pageRect.height;
        if (
            figBottom < ZOOM_BTN_PAD ||
            figTop > stageRect.height - ZOOM_BTN_PAD ||
            figRight < ZOOM_BTN_PAD ||
            figLeft > stageRect.width - ZOOM_BTN_PAD
        ) {
            deps.setHoverFig(null);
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
        deps.setHoverFig({ pageNum, pdfPage, box: hit, top, left });
    };

    const onScrollPassive = () => {
        isScrolling = true;
        clearHover();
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
            deps.isLightboxOpen() ||
            hasSelection() ||
            deps.isBlocked() ||
            tgt?.closest(HOVER_IGNORE_SEL)
        ) {
            clearRestTimer();
            deps.setHoverFig(null);
            return;
        }
        const pageEl = tgt?.closest<HTMLElement>("[data-page-number]") ?? null;
        if (!pageEl || !containerEl.contains(pageEl)) {
            clearHover();
            return;
        }
        const pageNum = Number(pageEl.getAttribute("data-page-number"));
        if (!Number.isFinite(pageNum) || pageNum < 1) {
            clearRestTimer();
            deps.setHoverFig(null);
            return;
        }
        const pdfPage = pdfPageOf(pageNum);
        if (!pdfPage) {
            clearRestTimer();
            deps.setHoverFig(null);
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
        deps.setHoverFig(null);
        clearRestTimer();
        restTimer = window.setTimeout(() => {
            restTimer = 0;
            if (
                disposed ||
                isScrolling ||
                deps.isLightboxOpen() ||
                lastHoverPageNum !== pageNum ||
                !lastHoverPageEl
            ) {
                return;
            }
            void detectPageFigures(pdfPage).then((boxes) => {
                if (
                    disposed ||
                    isScrolling ||
                    deps.isLightboxOpen() ||
                    lastHoverPageNum !== pageNum ||
                    !lastHoverPageEl ||
                    hasSelection() ||
                    deps.isBlocked()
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

    const onDblClick = (e: MouseEvent) => {
        if (
            e.button !== 0 ||
            e.ctrlKey ||
            e.metaKey ||
            e.altKey ||
            e.shiftKey ||
            hasSelection() ||
            deps.isBlocked()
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
            if (disposed || !boxes.length) return;
            const hit = hitFigureBox(boxes, fx, fy);
            if (!hit) return;
            deps.setHoverFig(null);
            deps.openLightbox({
                side: deps.side,
                pdfPage,
                box: hit,
                pageNum,
                figLabel: `p.${pageNum}`,
                fallbackFocus: () => containerEl,
            });
        });
    };

    containerEl.addEventListener("scroll", onScrollPassive, { passive: true });
    stageEl.addEventListener("pointermove", onStagePointerMove);
    stageEl.addEventListener("pointerleave", clearHover);
    containerEl.addEventListener("dblclick", onDblClick);
    s.eventBus.on("scalechanging", clearHover);
    s.eventBus.on("rotationchanging", clearHover);

    return {
        clearHover,
        dispose() {
            disposed = true;
            clearHover();
            if (scrollIdleTimer) window.clearTimeout(scrollIdleTimer);
            containerEl.removeEventListener("scroll", onScrollPassive);
            stageEl.removeEventListener("pointermove", onStagePointerMove);
            stageEl.removeEventListener("pointerleave", clearHover);
            containerEl.removeEventListener("dblclick", onDblClick);
            s.eventBus.off("scalechanging", clearHover);
            s.eventBus.off("rotationchanging", clearHover);
        },
    };
}
