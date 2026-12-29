/**
 * PDF 页面渲染期与 Blender 调色层的接线模块；切回原纸模式时卸载 Blender 并还原 canvas 原始方法。
 */

import { untrack } from "solid-js";
import { Blender } from "./blender";
import { currentPdfTheme } from "../../theme/palette";

export { currentPdfTheme };

const blenders = new WeakMap<CanvasRenderingContext2D, Blender>();
const renderOptions = new WeakMap<CanvasRenderingContext2D, PdfRenderOptions>();
const canvasCtxMap = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
const PATCHED = Symbol("texlate-render-patched");

export interface PdfRenderOptions {
    skipBlender?: boolean;
    pageSize?: { width: number; height: number };
}

export function setCanvasRenderOptions(
    ctx: CanvasRenderingContext2D | null | undefined,
    opts: PdfRenderOptions | null,
): void {
    if (!ctx) return;
    if (opts === null) {
        renderOptions.delete(ctx);
        if (ctx.canvas) canvasCtxMap.delete(ctx.canvas);
    } else {
        renderOptions.set(ctx, opts);
        if (ctx.canvas) canvasCtxMap.set(ctx.canvas, ctx);
    }
}

export interface PdfPageRenderLike {
    render(params: {
        canvasContext?: CanvasRenderingContext2D;
        canvas?: HTMLCanvasElement;
        viewport?: { width: number; height: number };
        transform?: number[] | null;
        annotationMode?: number;
        background?: string;
        optionalContentConfigPromise?: Promise<unknown> | null;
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

/** 仅查既有 canvasCtxMap 解绑 Blender 与渲染选项，绝不触发 getContext("2d")。 */
export function unbindCanvasBlender(
    canvas: HTMLCanvasElement | null | undefined,
): void {
    if (!canvas) return;
    const ctx = canvasCtxMap.get(canvas);
    if (!ctx) return;
    detachCanvasBlender(ctx);
    renderOptions.delete(ctx);
    canvasCtxMap.delete(canvas);
}

export function patchPdfPage(pg: PdfPageRenderLike) {
    if (pg[PATCHED]) return;
    pg[PATCHED] = true;
    const orig = pg.render.bind(pg);
    pg.render = (params) => {
        const theme = untrack(currentPdfTheme);
        const existingCtx =
            params?.canvasContext ??
            (params?.canvas ? canvasCtxMap.get(params.canvas) : undefined) ??
            null;
        const opts = existingCtx ? renderOptions.get(existingCtx) : undefined;
        const needBlender = !!theme && !opts?.skipBlender;
        // 仅在真正启用 Blender 时才请求 willReadFrequently: true，避免原纸模式锁死 CPU 栅格化
        const ctx =
            existingCtx ??
            (needBlender
                ? (params?.canvas?.getContext?.("2d", {
                      alpha: false,
                      willReadFrequently: true,
                  }) ?? null)
                : null);
        if (ctx?.canvas) canvasCtxMap.set(ctx.canvas, ctx);
        let b: Blender | undefined;
        let tok: number | undefined;
        if (ctx) {
            if (needBlender) {
                b = blenders.get(ctx);
                if (!b) {
                    b = new Blender(ctx, theme!);
                    blenders.set(ctx, b);
                } else {
                    b.setTheme(theme!);
                }
                tok = b.resetRender();
                const vp = params.viewport;
                b.pageWidth =
                    opts?.pageSize?.width ||
                    ctx.canvas?.width ||
                    vp?.width ||
                    0;
                b.pageHeight =
                    opts?.pageSize?.height ||
                    ctx.canvas?.height ||
                    vp?.height ||
                    0;
            } else {
                // 切回 "none" 主题或 skipBlender：解绑以防旧 Blender 残留在复用 canvas 上
                detachCanvasBlender(ctx);
            }
        }
        const task = orig(params) as
            | {
                  promise?: Promise<unknown>;
                  cancel?: (...args: unknown[]) => unknown;
              }
            | undefined;
        if (b && tok !== undefined) {
            const blender = b;
            const renderTok = tok;
            const cleanup = () => blender.releaseScratchIf(renderTok);
            if (task && typeof task.cancel === "function") {
                const origCancel = task.cancel.bind(task);
                task.cancel = (...args: unknown[]) => {
                    blender.abort(renderTok);
                    return origCancel(...args);
                };
            }
            task?.promise?.then?.(cleanup, cleanup);
        }
        return task;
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
                detachCanvasBlender(canvasCtxMap.get(pv.canvas));
            }
            if (pv?.pdfPage) patchPdfPage(pv.pdfPage);
            pv?.reset?.({ keepTextLayer: true });
        }
        viewer.update();
    }
    target.onThemeChanged?.();
}
