/**
 * PDF 插图灯箱预览：Portal 全屏遮罩、裁剪高清双缓冲渲染、60fps CSS 缩放拖拽与原色/跟随主题切换。
 */

import {
    createEffect,
    createSignal,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";
import { Portal } from "solid-js/web";
import {
    currentPdfTheme,
    paperRenderMode,
    patchPdfPage,
    setCanvasRenderOptions,
    unbindCanvasBlender,
    type PdfPageRenderLike,
} from "../pdf/pdfTheme";
import type {
    FigBox,
    PdfPageOpLike,
    ViewportLike,
} from "../pdf/pdfFigureDetect";
import { t } from "../../i18n";
import Icon from "../../components/Icon";
import { attachPinchGesture } from "../logic/pinchZoom";

const ANNOTATION_MODE_ENABLE_FORMS = 2;
const MAX_EDGE = 2560;
const MAX_PIXELS = 4_194_304; // 16 MiB RGBA max per canvas
const MIN_ZOOM = 1;
const MAX_ZOOM = 4;
const ZOOM_STEP = 0.5;
const RENDER_DEBOUNCE_MS = 150;
const MAX_BASE_UPSCALE = 4;

interface RenderTaskLike {
    promise?: Promise<unknown>;
    cancel?: () => void;
}

export interface LightboxViewport extends ViewportLike {
    width: number;
    height: number;
}

export interface LightboxPdfPage extends PdfPageOpLike, PdfPageRenderLike {
    getViewport(params: {
        scale: number;
        offsetX?: number;
        offsetY?: number;
    }): LightboxViewport;
}

export interface FigureLightboxProps {
    pdfPage: LightboxPdfPage;
    box: FigBox;
    pageNum: number;
    figLabel?: string;
    fallbackFocus?: () => HTMLElement | null;
    onClose(): void;
}

interface CropGeom {
    cropX0: number;
    cropY0: number;
    cropW: number;
    cropH: number;
    fitScale: number;
    cssW: number;
    cssH: number;
}

const clamp = (v: number, lo: number, hi: number): number =>
    v < lo ? lo : v > hi ? hi : v;

function computeCropGeom(
    vp1: ViewportLike,
    box: FigBox,
    vw: number,
    vh: number,
): CropGeom {
    const pageW = Math.max(1, vp1.width);
    const pageH = Math.max(1, vp1.height);
    const figX0 = box.x0 * pageW;
    const figY0 = box.y0 * pageH;
    const figX1 = box.x1 * pageW;
    const figY1 = box.y1 * pageH;
    const figW = Math.max(1, figX1 - figX0);
    const figH = Math.max(1, figY1 - figY0);
    const pad = Math.min(20, Math.max(12, 0.03 * Math.max(figW, figH)));
    const cropX0 = Math.max(0, figX0 - pad);
    const cropY0 = Math.max(0, figY0 - pad);
    const cropX1 = Math.min(pageW, figX1 + pad);
    const cropY1 = Math.min(pageH, figY1 + pad);
    const cropW = Math.max(1, cropX1 - cropX0);
    const cropH = Math.max(1, cropY1 - cropY0);

    const availW = Math.max(200, vw - 64);
    const availH = Math.max(200, vh - 120);
    const fitScale = Math.min(availW / cropW, availH / cropH, MAX_BASE_UPSCALE);
    return {
        cropX0,
        cropY0,
        cropW,
        cropH,
        fitScale,
        cssW: Math.max(1, Math.round(cropW * fitScale)),
        cssH: Math.max(1, Math.round(cropH * fitScale)),
    };
}

function computeCappedRender(
    cropW: number,
    cropH: number,
    desiredScale: number,
) {
    let scale = desiredScale;
    const rawW = cropW * scale;
    const rawH = cropH * scale;
    const edgeCap = Math.min(1, MAX_EDGE / Math.max(rawW, rawH, 1));
    const pixelCap =
        rawW * rawH > MAX_PIXELS
            ? Math.sqrt(MAX_PIXELS / Math.max(rawW * rawH, 1))
            : 1;
    scale *= Math.min(edgeCap, pixelCap);
    const width = Math.max(1, Math.min(MAX_EDGE, Math.round(cropW * scale)));
    const height = Math.max(1, Math.min(MAX_EDGE, Math.round(cropH * scale)));
    return { scale, width, height };
}

function teardownCanvas(canvas: HTMLCanvasElement | undefined): void {
    if (!canvas) return;
    unbindCanvasBlender(canvas);
    canvas.width = 0;
    canvas.height = 0;
}

export default function FigureLightbox(props: FigureLightboxProps) {
    let dialogEl!: HTMLDivElement;
    let viewportEl!: HTMLDivElement;
    let closeBtnEl!: HTMLButtonElement;
    const canvasRefs: (HTMLCanvasElement | undefined)[] = [
        undefined,
        undefined,
    ];

    const [zoom, setZoom] = createSignal(MIN_ZOOM);
    const [pan, setPan] = createSignal({ x: 0, y: 0 });
    const [panning, setPanning] = createSignal(false);
    const [origColor, setOrigColor] = createSignal(false);
    const [activeBuf, setActiveBuf] = createSignal<0 | 1>(0);
    const [geom, setGeom] = createSignal<CropGeom>(
        computeCropGeom(
            untrack(() => props.pdfPage.getViewport({ scale: 1 })),
            untrack(() => props.box),
            window.innerWidth,
            window.innerHeight,
        ),
    );

    const hasTheme = () => currentPdfTheme() != null;
    const paperModeNow = () =>
        hasTheme() && !origColor()
            ? paperRenderMode(currentPdfTheme())
            : "none";
    const skipBlenderNow = () => paperModeNow() !== "dark-blend";
    const themeKeyNow = () => {
        if (paperModeNow() !== "dark-blend") return "";
        const th = currentPdfTheme();
        return th
            ? `${th.background}|${th.foreground}|${!!th.invertImages}`
            : "";
    };

    const clampPan = (x: number, y: number, z: number) => {
        if (z <= MIN_ZOOM + 1e-4) return { x: 0, y: 0 };
        const g = geom();
        const maxX = Math.max(0, (g.cssW * z) / 2);
        const maxY = Math.max(0, (g.cssH * z) / 2);
        return { x: clamp(x, -maxX, maxX), y: clamp(y, -maxY, maxY) };
    };

    const setZoomAt = (nextRaw: number, clientX?: number, clientY?: number) => {
        const oldZ = zoom();
        const newZ = clamp(nextRaw, MIN_ZOOM, MAX_ZOOM);
        if (Math.abs(newZ - oldZ) < 1e-4) return;
        const cur = pan();
        if (newZ <= MIN_ZOOM + 1e-4) {
            setZoom(MIN_ZOOM);
            setPan({ x: 0, y: 0 });
            return;
        }
        let nextX = (cur.x * newZ) / oldZ;
        let nextY = (cur.y * newZ) / oldZ;
        if (clientX != null && clientY != null && viewportEl) {
            const r = viewportEl.getBoundingClientRect();
            const dx = clientX - (r.left + r.width / 2);
            const dy = clientY - (r.top + r.height / 2);
            const ratio = newZ / oldZ;
            nextX = dx - (dx - cur.x) * ratio;
            nextY = dy - (dy - cur.y) * ratio;
        }
        setZoom(newZ);
        setPan(clampPan(nextX, nextY, newZ));
    };

    const resetView = () => {
        setZoom(MIN_ZOOM);
        setPan({ x: 0, y: 0 });
    };

    // 双缓冲渲染状态
    let disposed = false;
    let renderGen = 0;
    let renderedScale = 0;
    let renderedSkip = false;
    let renderedThemeKey = "";
    let debTimer = 0;
    const inFlight: (RenderTaskLike | null)[] = [null, null];
    const inFlightDone: (Promise<void> | null)[] = [null, null];

    const cancelBuf = (idx: 0 | 1) => {
        const task = inFlight[idx];
        inFlight[idx] = null;
        if (task) {
            try {
                task.cancel?.();
            } catch {
                /* 取消渲染可忽略 */
            }
        }
    };

    const clearDeb = () => {
        if (debTimer) {
            window.clearTimeout(debTimer);
            debTimer = 0;
        }
    };

    const startRender = (force: boolean) => {
        if (disposed) return;
        const g = untrack(geom);
        const z = untrack(zoom);
        const skip = untrack(skipBlenderNow);
        const tKey = untrack(themeKeyNow);
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const next = computeCappedRender(
            g.cropW,
            g.cropH,
            g.fitScale * z * dpr,
        );

        const ratio = renderedScale > 0 ? next.scale / renderedScale : 0;
        const modeChanged =
            skip !== renderedSkip || (!skip && tKey !== renderedThemeKey);
        if (
            !force &&
            renderedScale > 0 &&
            !modeChanged &&
            ratio >= 0.7 &&
            ratio <= 1.15
        ) {
            return;
        }

        const gen = ++renderGen;
        const prevFront = untrack(activeBuf);
        const backIdx: 0 | 1 =
            renderedScale === 0 ? prevFront : prevFront === 0 ? 1 : 0;
        const backCanvas = canvasRefs[backIdx];
        if (!backCanvas) return;

        cancelBuf(backIdx);
        const waitPrev = inFlightDone[backIdx];

        const launch = () => {
            if (disposed || gen !== renderGen) return;
            const ctx = backCanvas.getContext("2d", { alpha: false });
            if (!ctx) return;

            const pg = untrack(() => props.pdfPage);
            patchPdfPage(pg);
            backCanvas.width = next.width;
            backCanvas.height = next.height;

            const fullVp = pg.getViewport({ scale: next.scale });
            const cropVp = pg.getViewport({
                scale: next.scale,
                offsetX: -g.cropX0 * next.scale,
                offsetY: -g.cropY0 * next.scale,
            });
            cropVp.width = next.width;
            cropVp.height = next.height;

            setCanvasRenderOptions(ctx, {
                skipBlender: skip,
                pageSize: {
                    width: Math.round(fullVp.width),
                    height: Math.round(fullVp.height),
                },
            });

            let task: RenderTaskLike | undefined;
            try {
                task = pg.render({
                    canvas: backCanvas,
                    viewport: cropVp,
                    transform: null,
                    annotationMode: ANNOTATION_MODE_ENABLE_FORMS,
                }) as RenderTaskLike | undefined;
            } catch {
                teardownCanvas(backCanvas);
                return;
            }

            const doneP = Promise.resolve(task?.promise)
                .then(() => {
                    if (inFlight[backIdx] === task) inFlight[backIdx] = null;
                    if (disposed || gen !== renderGen) {
                        teardownCanvas(backCanvas);
                        return;
                    }
                    renderedScale = next.scale;
                    renderedSkip = skip;
                    renderedThemeKey = tKey;
                    const oldFront = untrack(activeBuf);
                    if (oldFront !== backIdx) {
                        setActiveBuf(backIdx);
                        teardownCanvas(canvasRefs[oldFront]);
                    }
                })
                .catch(() => {
                    if (inFlight[backIdx] === task) inFlight[backIdx] = null;
                    if (
                        gen !== renderGen ||
                        disposed ||
                        backIdx !== untrack(activeBuf)
                    ) {
                        teardownCanvas(backCanvas);
                    }
                })
                .finally(() => {
                    if (inFlightDone[backIdx] === doneP) {
                        inFlightDone[backIdx] = null;
                    }
                });

            inFlight[backIdx] = task ?? null;
            inFlightDone[backIdx] = doneP;
        };

        if (waitPrev) {
            void waitPrev.then(launch, launch);
        } else {
            launch();
        }
    };

    const scheduleRender = () => {
        clearDeb();
        debTimer = window.setTimeout(() => {
            debTimer = 0;
            startRender(false);
        }, RENDER_DEBOUNCE_MS);
    };

    // 主题或原色开关变化时立即重绘（首挂也经此触发初始高清渲染）
    let prevRenderModeKey: string | null = null;
    createEffect(() => {
        const modeKey = `${skipBlenderNow() ? "1" : "0"}|${themeKeyNow()}`;
        const first = prevRenderModeKey === null;
        if (!first && modeKey === prevRenderModeKey) return;
        prevRenderModeKey = modeKey;
        clearDeb();
        startRender(true);
    });

    // 缩放变化防抖重绘（CSS transform 即时 60fps 跟随）
    let lastZoomObserved = MIN_ZOOM;
    createEffect(() => {
        const z = zoom();
        if (z === lastZoomObserved) return;
        lastZoomObserved = z;
        scheduleRender();
    });

    // 监听窗口尺寸变化，更新适配尺寸并防抖重绘
    onMount(() => {
        const prevFocus =
            document.activeElement instanceof HTMLElement
                ? document.activeElement
                : null;
        closeBtnEl?.focus();

        const onResize = () => {
            setGeom(
                computeCropGeom(
                    untrack(() => props.pdfPage.getViewport({ scale: 1 })),
                    untrack(() => props.box),
                    window.innerWidth,
                    window.innerHeight,
                ),
            );
            setPan((p) => clampPan(p.x, p.y, zoom()));
            scheduleRender();
        };
        window.addEventListener("resize", onResize);
        const pinchCtl = attachPinchGesture(
            dialogEl,
            {
                onStart: () => {
                    dragPointerId = null;
                    pointerDownOnBackdrop = false;
                    setPanning(false);
                },
                onChange: (factor, x, y, dx, dy) => {
                    setZoomAt(zoom() * factor, x - dx, y - dy);
                    if ((dx || dy) && zoom() > MIN_ZOOM + 1e-4) {
                        setPan((p) => clampPan(p.x + dx, p.y + dy, zoom()));
                    }
                },
            },
            { plainWheel: true },
        );

        onCleanup(() => {
            disposed = true;
            renderGen++;
            clearDeb();
            pinchCtl.dispose();
            window.removeEventListener("resize", onResize);
            cancelBuf(0);
            cancelBuf(1);
            teardownCanvas(canvasRefs[0]);
            teardownCanvas(canvasRefs[1]);
            if (
                prevFocus &&
                prevFocus.isConnected &&
                prevFocus !== document.body
            ) {
                prevFocus.focus();
            } else {
                props.fallbackFocus?.()?.focus();
            }
        });
    });

    // > 100% 拖拽平移
    let dragPointerId: number | null = null;
    let dragStartX = 0;
    let dragStartY = 0;
    let dragOriginX = 0;
    let dragOriginY = 0;
    let pointerDownOnBackdrop = false;

    const onStagePointerDown = (e: PointerEvent) => {
        pointerDownOnBackdrop = false;
        if (e.button !== 0 || zoom() <= MIN_ZOOM + 1e-4) return;
        const el = e.currentTarget as HTMLElement;
        dragPointerId = e.pointerId;
        dragStartX = e.clientX;
        dragStartY = e.clientY;
        const cur = pan();
        dragOriginX = cur.x;
        dragOriginY = cur.y;
        setPanning(true);
        try {
            el.setPointerCapture?.(e.pointerId);
        } catch {
            /* 忽略合成事件无活跃指针 */
        }
    };

    const onStagePointerMove = (e: PointerEvent) => {
        if (dragPointerId !== e.pointerId) return;
        setPan(
            clampPan(
                dragOriginX + (e.clientX - dragStartX),
                dragOriginY + (e.clientY - dragStartY),
                zoom(),
            ),
        );
    };

    const endDrag = (e: PointerEvent) => {
        if (dragPointerId !== e.pointerId) return;
        dragPointerId = null;
        setPanning(false);
    };

    const onBackdropPointerDown = (e: PointerEvent) => {
        pointerDownOnBackdrop =
            e.target === dialogEl || e.target === viewportEl;
    };

    const onBackdropClick = (e: MouseEvent) => {
        const allow = pointerDownOnBackdrop;
        pointerDownOnBackdrop = false;
        if (allow && (e.target === dialogEl || e.target === viewportEl)) {
            props.onClose();
        }
    };

    const label = () => props.figLabel ?? `p.${props.pageNum}`;

    return (
        <Portal mount={document.body}>
            <div
                ref={(el) => (dialogEl = el)}
                class="fig-lightbox"
                role="dialog"
                aria-modal="true"
                aria-label={label()}
                onPointerDown={onBackdropPointerDown}
                onClick={onBackdropClick}
            >
                <div ref={(el) => (viewportEl = el)} class="fig-lb-viewport">
                    <div
                        class="fig-lb-stage"
                        data-paper-mode={paperModeNow()}
                        classList={{
                            "is-orig-color": hasTheme() && origColor(),
                            "can-pan": zoom() > MIN_ZOOM + 1e-4,
                            "is-panning": panning(),
                        }}
                        style={{
                            width: `${geom().cssW}px`,
                            height: `${geom().cssH}px`,
                            background:
                                hasTheme() && !origColor()
                                    ? currentPdfTheme()!.background
                                    : "#ffffff",
                            transform: `translate3d(${pan().x}px, ${pan().y}px, 0) scale(${zoom()})`,
                        }}
                        onPointerDown={onStagePointerDown}
                        onPointerMove={onStagePointerMove}
                        onPointerUp={endDrag}
                        onPointerCancel={endDrag}
                        onLostPointerCapture={endDrag}
                    >
                        <canvas
                            ref={(el) => (canvasRefs[0] = el)}
                            class="fig-lb-canvas"
                            style={{
                                opacity: activeBuf() === 0 ? 1 : 0,
                                visibility:
                                    activeBuf() === 0 ? "visible" : "hidden",
                            }}
                        />
                        <canvas
                            ref={(el) => (canvasRefs[1] = el)}
                            class="fig-lb-canvas"
                            style={{
                                opacity: activeBuf() === 1 ? 1 : 0,
                                visibility:
                                    activeBuf() === 1 ? "visible" : "hidden",
                            }}
                        />
                    </div>
                </div>

                <div class="fig-lb-bar" onClick={(e) => e.stopPropagation()}>
                    <span class="fig-lb-label">{label()}</span>
                    <span class="fig-lb-sep" aria-hidden="true" />
                    <button
                        type="button"
                        class="fig-lb-btn"
                        aria-label="−"
                        disabled={zoom() <= MIN_ZOOM + 1e-4}
                        onClick={() => setZoomAt(zoom() - ZOOM_STEP)}
                    >
                        −
                    </button>
                    <button
                        type="button"
                        class="fig-lb-zoom"
                        title={t.pane.figResetZoom}
                        aria-label={t.pane.figResetZoom}
                        onClick={resetView}
                    >
                        {`${Math.round(zoom() * 100)}%`}
                    </button>
                    <button
                        type="button"
                        class="fig-lb-btn"
                        aria-label="+"
                        disabled={zoom() >= MAX_ZOOM - 1e-4}
                        onClick={() => setZoomAt(zoom() + ZOOM_STEP)}
                    >
                        +
                    </button>
                    <Show when={hasTheme()}>
                        <span class="fig-lb-sep" aria-hidden="true" />
                        <button
                            type="button"
                            class="fig-lb-toggle"
                            classList={{ on: origColor() }}
                            aria-pressed={origColor()}
                            onClick={() => setOrigColor((v) => !v)}
                        >
                            {origColor()
                                ? t.pane.figFollowTheme
                                : t.pane.figOrigColor}
                        </button>
                    </Show>
                    <span class="fig-lb-sep" aria-hidden="true" />
                    <button
                        ref={(el) => (closeBtnEl = el)}
                        type="button"
                        class="fig-lb-btn fig-lb-close"
                        title={t.pane.figClose}
                        aria-label={t.pane.figClose}
                        onClick={() => props.onClose()}
                    >
                        <Icon name="close" size={14} />
                    </button>
                </div>
            </div>
        </Portal>
    );
}
