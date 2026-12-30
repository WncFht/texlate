/**
 * PDF 页面渲染期与 DarkBlender 调色层的接线模块；
 * 仅 6 套暗纸色（dark-blend）挂载 DarkBlender，其余 9 套（none/css-multiply/css-invert）走纯 CSS 硬件合成。
 */

import { untrack } from "solid-js";
import { DarkBlender } from "./blender";
import {
    currentPdfTheme,
    paperRenderMode,
    type PaperRenderMode,
} from "../../theme/palette";
import type { PaperSlot } from "../../theme/catalog";

export { currentPdfTheme, paperRenderMode };

const blenders = new WeakMap<CanvasRenderingContext2D, DarkBlender>();
const renderOptions = new WeakMap<CanvasRenderingContext2D, PdfRenderOptions>();
const canvasCtxMap = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
const viewerThemeStates = new WeakMap<
    object,
    { mode: PaperRenderMode; key: string }
>();
const PATCHED = Symbol("texlate-render-patched");

function themeStateOf(theme: PaperSlot | null): {
    mode: PaperRenderMode;
    key: string;
} {
    const mode = paperRenderMode(theme);
    if (mode !== "dark-blend" || !theme) return { mode, key: mode };
    return {
        mode,
        key: `dark-blend|${theme.background}|${theme.foreground}|${!!theme.invertImages}`,
    };
}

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

export interface PdfPageRenderLike<
    V extends { width: number; height: number } = {
        width: number;
        height: number;
    },
> {
    render(params: {
        canvasContext?: CanvasRenderingContext2D;
        canvas: HTMLCanvasElement | null;
        viewport: V;
        transform?: number[];
        annotationMode?: number;
        background?: string;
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

export function patchPdfPage<
    V extends { width: number; height: number } = {
        width: number;
        height: number;
    },
>(pg: PdfPageRenderLike<V>) {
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
        const needBlender =
            paperRenderMode(theme) === "dark-blend" && !opts?.skipBlender;
        // 全 15 套主题主画布均不传 willReadFrequently: true，保持 GPU 硬件光栅化
        const ctx =
            existingCtx ??
            (needBlender
                ? (params?.canvas?.getContext?.("2d", {
                      alpha: false,
                  }) ?? null)
                : null);
        if (ctx?.canvas) canvasCtxMap.set(ctx.canvas, ctx);
        let b: DarkBlender | undefined;
        let tok: number | undefined;
        if (ctx) {
            if (needBlender) {
                b = blenders.get(ctx);
                if (!b) {
                    b = new DarkBlender(ctx, theme!);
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
                // 非 dark-blend 或 skipBlender：解绑以防旧 DarkBlender 残留在复用 canvas 上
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
            if (task && typeof task.cancel === "function") {
                const origCancel = task.cancel.bind(task);
                task.cancel = (...args: unknown[]) => {
                    blender.abort(renderTok);
                    return origCancel(...args);
                };
            }
        }
        return task;
    };
}

const DOC_PATCHED = Symbol("texlate-getpage-patched");

export interface PdfDocPatchLike<
    V extends { width: number; height: number } = {
        width: number;
        height: number;
    },
> {
    getPage(n: number): Promise<PdfPageRenderLike<V>>;
    [DOC_PATCHED]?: boolean;
}

export function patchPdfDocument<
    V extends { width: number; height: number } = {
        width: number;
        height: number;
    },
>(doc: PdfDocPatchLike<V> | null | undefined) {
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

export interface PdfThemeTarget<
    V extends { width: number; height: number } = {
        width: number;
        height: number;
    },
> {
    document?: PdfDocPatchLike<V> | null;
    viewer?: {
        _pages?: PageViewLike[];
        update(): void;
    } | null;
    onThemeChanged?(): void;
}

export function applyPdfTheme<
    V extends { width: number; height: number } = {
        width: number;
        height: number;
    },
>(target: PdfThemeTarget<V> | null | undefined) {
    if (!target) return;
    patchPdfDocument(target.document);
    const viewer = target.viewer;
    const next = themeStateOf(untrack(currentPdfTheme));
    if (viewer) {
        const prev = viewerThemeStates.get(viewer);
        const hasAttachedBlender = !!viewer._pages?.some((pv) => {
            const ctx = pv?.canvas ? canvasCtxMap.get(pv.canvas) : undefined;
            return !!ctx && blenders.has(ctx);
        });
        const needReset =
            next.mode === "dark-blend"
                ? prev?.key !== next.key
                : prev?.mode === "dark-blend" || hasAttachedBlender;
        viewerThemeStates.set(viewer, next);
        if (!needReset) return;
        if (viewer._pages) {
            for (const pv of viewer._pages) {
                if (next.mode !== "dark-blend" && pv?.canvas) {
                    detachCanvasBlender(canvasCtxMap.get(pv.canvas));
                }
                if (pv?.pdfPage) patchPdfPage(pv.pdfPage);
                pv?.reset?.({ keepTextLayer: true });
            }
            viewer.update();
        }
    }
    target.onThemeChanged?.();
}
