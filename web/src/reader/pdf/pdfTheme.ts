// pdfTheme —— PDF 页面渲染期与 Blender 的接线层（无 @pdfslick 依赖）。
// 切回 "none"（currentPdfTheme() === null）时彻底调用 blender.detach() 恢复
// canvas 原始方法与 fillStyle/strokeStyle descriptor。

import { untrack } from "solid-js";
import { Blender } from "./blender";
import { currentPdfTheme } from "../../theme/palette";

export { currentPdfTheme };

const blenders = new WeakMap<CanvasRenderingContext2D, Blender>();
const PATCHED = Symbol("texlate-render-patched");

export interface PdfPageRenderLike {
    render(params: {
        canvasContext?: CanvasRenderingContext2D;
        canvas?: HTMLCanvasElement;
        viewport?: { width: number; height: number };
    }): unknown;
    [PATCHED]?: boolean;
}

export function detachCanvasBlender(
    ctx: CanvasRenderingContext2D | null | undefined,
): void {
    if (!ctx) return;
    const b = blenders.get(ctx);
    if (b) {
        b.detach();
        blenders.delete(ctx);
    }
}

export function patchPdfPage(pg: PdfPageRenderLike) {
    if (pg[PATCHED]) return;
    pg[PATCHED] = true;
    const orig = pg.render.bind(pg);
    pg.render = (params) => {
        const theme = untrack(currentPdfTheme);
        const ctx =
            params?.canvasContext ?? params?.canvas?.getContext?.("2d") ?? null;
        if (ctx) {
            if (
                theme &&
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
                b.resetRender();
                const vp = params.viewport;
                b.pageWidth = vp?.width ?? ctx.canvas.width;
                b.pageHeight = vp?.height ?? ctx.canvas.height;
            } else {
                // 切回 "none" 主题或 skipBlender：彻底解绑，防止旧 Blender 残留在复用 canvas 上
                detachCanvasBlender(ctx);
            }
        }
        return orig(params);
    };
}

const DOC_PATCHED = Symbol("texlate-getpage-patched");

export interface PdfDocPatchLike {
    getPage(n: number): Promise<PdfPageRenderLike>;
    [DOC_PATCHED]?: boolean;
}

export function patchPdfDocument(doc: PdfDocPatchLike | null | undefined) {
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
    pdfPage?: PdfPageRenderLike;
    canvas?: HTMLCanvasElement | null;
    reset(opts?: Record<string, boolean>): void;
}

export interface PdfThemeTarget {
    document?: PdfDocPatchLike | null;
    viewer?: {
        _pages?: PageViewLike[];
        update(): void;
    } | null;
    onThemeChanged?(): void;
}

export function applyPdfTheme(target: PdfThemeTarget | null | undefined) {
    if (!target) return;
    patchPdfDocument(target.document);
    const viewer = target.viewer;
    const theme = untrack(currentPdfTheme);
    if (viewer?._pages) {
        for (const pv of viewer._pages) {
            if (!theme && pv?.canvas) {
                detachCanvasBlender(pv.canvas.getContext("2d"));
            }
            if (pv?.pdfPage) patchPdfPage(pv.pdfPage);
            pv?.reset?.({ keepTextLayer: true });
        }
        viewer.update();
    }
    target.onThemeChanged?.();
}
