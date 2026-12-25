// pdfTheme —— PDF 页面渲染期与 Blender 的接线层。
// 全站色板与 Chrome Token 单一事实源已抽出至 ../../theme/palette.ts；
// 本件只负责 PDFPageProxy / PDFDocument 拦截与主题切换重渲。

import { untrack } from "solid-js";
import type { PDFSlick } from "@pdfslick/core";
import { Blender } from "./blender";
import { currentPdfTheme } from "../../theme/palette";

export { currentPdfTheme };

const blenders = new WeakMap<CanvasRenderingContext2D, Blender>();
const PATCHED = Symbol("texlate-render-patched");

interface PdfPageLike {
    render(params: {
        canvasContext?: CanvasRenderingContext2D;
        canvas?: HTMLCanvasElement;
        viewport?: { width: number; height: number };
    }): unknown;
    [PATCHED]?: boolean;
}

export function patchPdfPage(pg: PdfPageLike) {
    if (pg[PATCHED]) return;
    pg[PATCHED] = true;
    const orig = pg.render.bind(pg);
    pg.render = (params) => {
        const theme = untrack(currentPdfTheme);
        const ctx =
            params?.canvasContext ?? params?.canvas?.getContext?.("2d") ?? null;
        if (
            theme &&
            ctx &&
            !(ctx as CanvasRenderingContext2D & { skipBlender?: boolean })
                .skipBlender
        ) {
            let b = blenders.get(ctx);
            if (!b) {
                b = new Blender(ctx, theme);
                blenders.set(ctx, b);
            } else {
                b.setTheme(theme);
            }
            const vp = params.viewport;
            b.pageWidth = vp?.width ?? ctx.canvas.width;
            b.pageHeight = vp?.height ?? ctx.canvas.height;
        }
        return orig(params);
    };
}

const DOC_PATCHED = Symbol("texlate-getpage-patched");
interface PdfDocumentLike {
    getPage(n: number): Promise<PdfPageLike>;
    [DOC_PATCHED]?: boolean;
}

export function patchPdfDocument(doc: PdfDocumentLike | null | undefined) {
    if (!doc || doc[DOC_PATCHED]) return;
    doc[DOC_PATCHED] = true;
    const origGetPage = doc.getPage.bind(doc);
    doc.getPage = async (n: number) => {
        const pg = await origGetPage(n);
        patchPdfPage(pg);
        return pg;
    };
}

interface PageViewLike {
    pdfPage?: PdfPageLike;
    reset(opts?: Record<string, boolean>): void;
}
interface ThumbViewLike {
    pdfPage?: PdfPageLike;
    reset(): void;
}
interface ViewerLike {
    _pages?: PageViewLike[];
    update(): void;
}
interface ThumbViewerLike {
    _thumbnails?: ThumbViewLike[];
    forceRendering(): boolean;
}

export function applyPdfTheme(slick: PDFSlick | null | undefined) {
    patchPdfDocument(slick?.document as PdfDocumentLike | null | undefined);
    const viewer = slick?.viewer as unknown as ViewerLike | undefined;
    if (!viewer?._pages) return;
    for (const pv of viewer._pages) {
        if (pv?.pdfPage) patchPdfPage(pv.pdfPage);
        pv?.reset?.({ keepTextLayer: true });
    }
    const tv = slick?.thumbnailViewer as unknown as ThumbViewerLike | undefined;
    for (const t of tv?._thumbnails ?? []) {
        if (t?.pdfPage) patchPdfPage(t.pdfPage);
        t?.reset?.();
    }
    viewer.update();
    if (tv)
        while (tv.forceRendering()) {
            /* 逐次排队可见缩略图,直到没有可渲的 */
        }
}
