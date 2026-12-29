/**
 * PDF 纯文本 arXiv ID 零侵入覆盖层：
 * 只读扫描 .textLayer 文本节点（绝不修改 .textLayer DOM），
 * 在 .textLayer 之后、.annotationLayer 之前渲染百分比定位的 .arxiv-overlay 热区，
 * 并与原生 PDF arXiv 链接注解双向乱序去重。
 */

import {
    findArxivMatches,
    isArxivHref,
    isSameArxiv,
    parseArxivId,
} from "../../arxivId";
import type { PdfOverlayEventBus } from "./pdfSentOverlay";

export interface PdfArxivOverlayHost {
    readonly eventBus: PdfOverlayEventBus;
    readonly viewer?: { readonly pagesRotation?: number };
    pageDiv(page: number): HTMLElement | undefined;
}

interface TextSeg {
    node: Text;
    start: number;
    end: number;
}

interface NormRect {
    left: number;
    top: number;
    width: number;
    height: number;
}

interface NativeArxivRect {
    id: string;
    rect: NormRect;
}

const PREV_SPACE_OR_HYPHEN_RX = /[\s-]$/;
const PREV_PREFIX_RX =
    /(?:arxiv[:.]|10\.48550\/arxiv\.|oai:arxiv\.org:|https?:\/\/\S*\/|\/)$/i;
const PREV_ARXIV_WORD_RX = /arxiv$/i;
const PREV_DIGIT_RX = /\d$/;
const NEXT_SPACE_RX = /^\s/;
const NEXT_ARXIV_CONT_RX = /^[:.\d]/;
const NEXT_OLD_TAIL_RX = /^\/\d{7}/;
const NEXT_NUM_TAIL_RX = /^(?:\.\d{4,5}|[vV]\d{1,3}\b)/;
const MIN_RECT_PX = 2;
const OVERLAP_RATIO = 0.35;

function needsBreak(prev: string, next: string): boolean {
    if (PREV_SPACE_OR_HYPHEN_RX.test(prev) || NEXT_SPACE_RX.test(next)) {
        return false;
    }
    if (PREV_PREFIX_RX.test(prev)) return false;
    if (PREV_ARXIV_WORD_RX.test(prev) && NEXT_ARXIV_CONT_RX.test(next)) {
        return false;
    }
    if (NEXT_OLD_TAIL_RX.test(next)) return false;
    if (PREV_DIGIT_RX.test(prev) && NEXT_NUM_TAIL_RX.test(next)) {
        return false;
    }
    return true;
}

function collectText(textLayer: HTMLElement): {
    joined: string;
    segs: TextSeg[];
} {
    const doc = textLayer.ownerDocument;
    const walker = doc.createTreeWalker(textLayer, NodeFilter.SHOW_TEXT);
    const segs: TextSeg[] = [];
    let joined = "";
    let prevText = "";
    let prevParent: HTMLElement | null = null;
    let node: Node | null;
    while ((node = walker.nextNode())) {
        const tn = node as Text;
        const data = tn.data;
        if (!data) continue;
        const parent = tn.parentElement;
        if (parent?.closest(".endOfContent")) continue;
        if (
            segs.length &&
            parent !== prevParent &&
            needsBreak(prevText, data)
        ) {
            joined += "\n";
        }
        const start = joined.length;
        joined += data;
        segs.push({ node: tn, start, end: joined.length });
        prevText = data;
        prevParent = parent;
    }
    return { joined, segs };
}

function findSpanEndpoints(
    segs: readonly TextSeg[],
    start: number,
    end: number,
): { sNode: Text; sOff: number; eNode: Text; eOff: number } | null {
    let sNode: Text | null = null;
    let sOff = 0;
    let eNode: Text | null = null;
    let eOff = 0;
    for (const seg of segs) {
        if (seg.end <= start) continue;
        if (seg.start >= end) break;
        if (!sNode) {
            sNode = seg.node;
            sOff = Math.max(0, start - seg.start);
        }
        eNode = seg.node;
        eOff = Math.min(seg.node.data.length, end - seg.start);
    }
    return sNode && eNode ? { sNode, sOff, eNode, eOff } : null;
}

function normalizeRect(r: DOMRect, pr: DOMRect): NormRect | null {
    if (r.width < MIN_RECT_PX || r.height < MIN_RECT_PX) return null;
    return {
        left: ((r.left - pr.left) / pr.width) * 100,
        top: ((r.top - pr.top) / pr.height) * 100,
        width: (r.width / pr.width) * 100,
        height: (r.height / pr.height) * 100,
    };
}

/** 标记原生 PDF arXiv 链接注解（排除自引用与非 arXiv URL）并返回其归一化矩形。 */
function scanNativeArxivLinks(
    pageDiv: HTMLElement,
    curId: string | null | undefined,
): NativeArxivRect[] {
    const anchors = pageDiv.querySelectorAll<HTMLAnchorElement>(
        ".annotationLayer section.linkAnnotation a[href]",
    );
    if (!anchors.length) return [];
    // Read 阶段：集中完成全部属性与几何读取，避免与 dataset 写入交错引发强制同步回流。
    const pr = pageDiv.getBoundingClientRect();
    const canMeasure = pr.width > 0 && pr.height > 0;
    const toClear: HTMLAnchorElement[] = [];
    const toMark: HTMLAnchorElement[] = [];
    const out: NativeArxivRect[] = [];
    for (const a of anchors) {
        const href = (a.getAttribute("href") ?? "").trim();
        const id = isArxivHref(href) ? parseArxivId(href) : null;
        if (!id || isSameArxiv(id, curId)) {
            if (a.dataset.arxivNative !== undefined) toClear.push(a);
            continue;
        }
        if (a.dataset.arxivNative !== "1") toMark.push(a);
        if (canMeasure) {
            const rect = normalizeRect(a.getBoundingClientRect(), pr);
            if (rect) out.push({ id, rect });
        }
    }
    // Write 阶段：集中批量更新 dataset.arxivNative。
    for (const a of toClear) delete a.dataset.arxivNative;
    for (const a of toMark) a.dataset.arxivNative = "1";
    return out;
}

/** 保持 .arxiv-overlay 位于 .textLayer 之后，且在 .annotationLayer 位于其后时严格插在它之前。 */
function placeOverlay(
    pageDiv: HTMLElement,
    ov: HTMLDivElement,
    textLayer: HTMLElement,
): void {
    const annotLayer = pageDiv.querySelector<HTMLElement>(
        ":scope > .annotationLayer",
    );
    const annotAfterText =
        annotLayer != null &&
        !!(
            textLayer.compareDocumentPosition(annotLayer) &
            Node.DOCUMENT_POSITION_FOLLOWING
        );
    if (annotAfterText && annotLayer) {
        if (
            ov.parentElement !== pageDiv ||
            ov.nextElementSibling !== annotLayer
        ) {
            pageDiv.insertBefore(ov, annotLayer);
        }
        return;
    }
    if (
        ov.parentElement !== pageDiv ||
        ov.previousElementSibling !== textLayer
    ) {
        pageDiv.insertBefore(ov, textLayer.nextSibling);
    }
}

function isCoveredByNative(
    cand: NormRect,
    id: string,
    natives: readonly NativeArxivRect[],
): boolean {
    const cx = cand.left + cand.width / 2;
    const cy = cand.top + cand.height / 2;
    const candArea = cand.width * cand.height;
    if (candArea <= 0) return true;
    for (const n of natives) {
        if (!isSameArxiv(id, n.id)) continue;
        const nr = n.rect;
        if (
            cx >= nr.left &&
            cx <= nr.left + nr.width &&
            cy >= nr.top &&
            cy <= nr.top + nr.height
        ) {
            return true;
        }
        const ix =
            Math.min(cand.left + cand.width, nr.left + nr.width) -
            Math.max(cand.left, nr.left);
        const iy =
            Math.min(cand.top + cand.height, nr.top + nr.height) -
            Math.max(cand.top, nr.top);
        if (ix > 0 && iy > 0 && (ix * iy) / candArea > OVERLAP_RATIO) {
            return true;
        }
    }
    return false;
}

export function createPdfArxivOverlay(
    session: PdfArxivOverlayHost,
    currentArxivId: () => string | null | undefined,
): { dispose(): void } {
    const overlays = new Map<number, HTMLDivElement>();
    let disposed = false;

    const clearPage = (page: number) => {
        const ov = overlays.get(page);
        if (ov) {
            ov.remove();
            overlays.delete(page);
        }
    };

    const clearAll = () => {
        for (const ov of overlays.values()) ov.remove();
        overlays.clear();
    };

    const isPageRotated = (pageDiv: HTMLElement): boolean => {
        if ((session.viewer?.pagesRotation ?? 0) !== 0) return true;
        const rot = pageDiv.getAttribute("data-main-rotation");
        return rot !== null && rot !== "0";
    };

    const reattachPage = (page: number) => {
        if (disposed) return;
        const ov = overlays.get(page);
        if (!ov) return;
        const pageDiv = session.pageDiv(page);
        if (!pageDiv || isPageRotated(pageDiv)) {
            clearPage(page);
            return;
        }
        const textLayer = pageDiv.querySelector<HTMLElement>(
            ":scope > .textLayer",
        );
        if (!textLayer) {
            clearPage(page);
            return;
        }
        if (!ov.isConnected || ov.parentElement !== pageDiv) {
            placeOverlay(pageDiv, ov, textLayer);
        }
    };

    const reattachAll = () => {
        if (disposed) return;
        for (const page of [...overlays.keys()]) reattachPage(page);
    };

    const pruneOverlaps = (page: number) => {
        if (disposed) return;
        const pageDiv = session.pageDiv(page);
        if (!pageDiv) return;
        const natives = scanNativeArxivLinks(pageDiv, currentArxivId());
        const ov = overlays.get(page);
        if (!ov) return;
        const textLayer = pageDiv.querySelector<HTMLElement>(
            ":scope > .textLayer",
        );
        if (!textLayer) {
            clearPage(page);
            return;
        }
        placeOverlay(pageDiv, ov, textLayer);
        if (!natives.length) return;
        for (const a of ov.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit")) {
            const rect: NormRect = {
                left: parseFloat(a.style.left),
                top: parseFloat(a.style.top),
                width: parseFloat(a.style.width),
                height: parseFloat(a.style.height),
            };
            const id = a.dataset.arxivId ?? "";
            if (isCoveredByNative(rect, id, natives)) a.remove();
        }
        if (!ov.childElementCount) clearPage(page);
    };

    const renderPage = (page: number) => {
        if (disposed) return;
        const pageDiv = session.pageDiv(page);
        if (!pageDiv || isPageRotated(pageDiv)) {
            clearPage(page);
            return;
        }
        const textLayer = pageDiv.querySelector<HTMLElement>(
            ":scope > .textLayer",
        );
        if (!textLayer) {
            clearPage(page);
            return;
        }
        const { joined, segs } = collectText(textLayer);
        const matches = findArxivMatches(joined);
        if (!matches.length) {
            clearPage(page);
            return;
        }
        const curId = currentArxivId();
        const filtered = matches.filter((m) => !isSameArxiv(m.id, curId));
        if (!filtered.length) {
            clearPage(page);
            return;
        }
        const pr = pageDiv.getBoundingClientRect();
        if (pr.width <= 0 || pr.height <= 0) {
            clearPage(page);
            return;
        }

        clearPage(page);
        const natives = scanNativeArxivLinks(pageDiv, curId);
        const doc = pageDiv.ownerDocument;
        const range = doc.createRange();
        const ov = doc.createElement("div");
        ov.className = "arxiv-overlay";

        for (const m of filtered) {
            const ep = findSpanEndpoints(segs, m.start, m.end);
            if (!ep) continue;
            range.setStart(ep.sNode, ep.sOff);
            range.setEnd(ep.eNode, ep.eOff);
            const rects = range.getClientRects();
            for (const cr of rects) {
                const norm = normalizeRect(cr, pr);
                if (!norm) continue;
                if (natives.length && isCoveredByNative(norm, m.id, natives)) {
                    continue;
                }
                const a = doc.createElement("a");
                a.className = "arxiv-hit";
                a.href = `https://arxiv.org/abs/${m.id}`;
                a.target = "_blank";
                a.rel = "noopener noreferrer";
                a.dataset.arxivId = m.id;
                a.setAttribute("aria-label", `arXiv:${m.id}`);
                a.style.left = `${norm.left}%`;
                a.style.top = `${norm.top}%`;
                a.style.width = `${norm.width}%`;
                a.style.height = `${norm.height}%`;
                ov.appendChild(a);
            }
        }

        if (!ov.childElementCount) return;
        placeOverlay(pageDiv, ov, textLayer);
        overlays.set(page, ov);
    };

    const onTextLayerRendered = (e: { pageNumber?: number }) => {
        if (typeof e?.pageNumber === "number") renderPage(e.pageNumber);
    };
    const onNativeLinksChanged = (e: { pageNumber?: number }) => {
        if (typeof e?.pageNumber === "number") pruneOverlaps(e.pageNumber);
    };
    const onPageEvent = (e: { pageNumber?: number }) => {
        if (typeof e?.pageNumber === "number") reattachPage(e.pageNumber);
        else reattachAll();
    };
    const onScaleChanging = () => reattachAll();
    const onReset = () => clearAll();

    const bus = session.eventBus;
    bus.on("textlayerrendered", onTextLayerRendered);
    bus.on("annotationlayerrendered", onNativeLinksChanged);
    bus.on("linkannotationsadded", onNativeLinksChanged);
    bus.on("pagerender", onPageEvent);
    bus.on("pagerendered", onPageEvent);
    bus.on("scalechanging", onScaleChanging);
    bus.on("rotationchanging", onReset);
    bus.on("pagesdestroy", onReset);

    return {
        dispose() {
            if (disposed) return;
            disposed = true;
            bus.off("textlayerrendered", onTextLayerRendered);
            bus.off("annotationlayerrendered", onNativeLinksChanged);
            bus.off("linkannotationsadded", onNativeLinksChanged);
            bus.off("pagerender", onPageEvent);
            bus.off("pagerendered", onPageEvent);
            bus.off("scalechanging", onScaleChanging);
            bus.off("rotationchanging", onReset);
            bus.off("pagesdestroy", onReset);
            clearAll();
        },
    };
}
