/**
 * 双指缩放单一事实源（零框架依赖）：
 * - 缩放档位常量与步进工具（ZOOM_STEPS / ZOOM_MIN / ZOOM_MAX / resolveZoomPercent / stepZoomPercent）
 * - 三态互斥捏合手势原语 attachPinchGesture（wheel / Safari gesture* / touch*）
 */

import { clamp } from "./paneUtils";

export const ZOOM_STEPS = [50, 75, 100, 125, 150, 200, 250, 300] as const;
export const ZOOM_MIN = 50;
export const ZOOM_MAX = 300;

type ZoomHandle = {
    session?: { viewer?: { currentScale?: number } } | null;
};

/** 解析当前缩放百分比：显式百分比直读，相对模式优先读取活动 PDF 窗格实时 scale。 */
export function resolveZoomPercent(
    raw: string,
    handle: ZoomHandle | null | undefined,
): number {
    if (raw.endsWith("%")) {
        const n = Number(raw.slice(0, -1));
        if (Number.isFinite(n) && n > 0) return n;
    }
    const scale = handle?.session?.viewer?.currentScale;
    if (typeof scale === "number" && Number.isFinite(scale) && scale > 0) {
        return Math.round(scale * 100);
    }
    return 100;
}

/** 按预设档位单步缩放；已在档位极值之外时返回 null，避免反向跳变。 */
export function stepZoomPercent(cur: number, dir: 1 | -1): number | null {
    if (dir > 0) return ZOOM_STEPS.find((s) => s > cur) ?? null;
    for (let i = ZOOM_STEPS.length - 1; i >= 0; i--) {
        if (ZOOM_STEPS[i]! < cur) return ZOOM_STEPS[i]!;
    }
    return null;
}

export interface PinchCallbacks {
    onStart?(x: number, y: number): boolean | void;
    onChange(
        factor: number,
        x: number,
        y: number,
        dx: number,
        dy: number,
    ): void;
    onEnd?(cancelled?: boolean): void;
}

export interface PinchOptions {
    plainWheel?: boolean;
    wheelIdleMs?: number;
}

interface GestureEventLike extends UIEvent {
    scale?: number;
    clientX?: number;
    clientY?: number;
}

type GestureSource = null | "wheel" | "gesture" | "touch";

const DEFAULT_WHEEL_IDLE_MS = 180;
const GESTURE_TAIL_MS = 80;

const touchMetrics = (touches: TouchList) => {
    const a = touches[0]!;
    const b = touches[1]!;
    return {
        dist: Math.hypot(b.clientX - a.clientX, b.clientY - a.clientY),
        mx: (a.clientX + b.clientX) / 2,
        my: (a.clientY + b.clientY) / 2,
    };
};

export interface PinchController {
    dispose(): void;
    cancel(): void;
}

/**
 * 在目标元素上挂载三态互斥的缩放手势监听（wheel / gesture* / touch*）：
 * - 不拦截仅按住 metaKey 的滚轮（保护 ⌘-Inspect）；
 * - 触屏激活时仅拦截 gesture* 默认行为以消除 iOS/iPadOS r² 双倍缩放；
 * - gestureend 后 80ms 内屏蔽尾帧 wheel 以防止双触发。
 */
export function attachPinchGesture(
    el: HTMLElement,
    cb: PinchCallbacks,
    opts?: PinchOptions,
): PinchController {
    const win = el.ownerDocument.defaultView ?? window;
    const plainWheel = !!opts?.plainWheel;
    const wheelIdleMs = opts?.wheelIdleMs ?? DEFAULT_WHEEL_IDLE_MS;

    let source: GestureSource = null;
    let wheelTimer = 0;
    let gestureEndAt = -Infinity;
    let lastGScale = 1;
    let lastDist = 0;
    let lastX = 0;
    let lastY = 0;

    const clearWheelTimer = () => {
        if (wheelTimer) {
            win.clearTimeout(wheelTimer);
            wheelTimer = 0;
        }
    };

    const finish = (cancelled: boolean) => {
        clearWheelTimer();
        if (source === null) return;
        source = null;
        cb.onEnd?.(cancelled);
    };

    const onWheel = (e: WheelEvent) => {
        if (!plainWheel && !e.ctrlKey) {
            if (source === "wheel") finish(false);
            return;
        }
        if (e.deltaY === 0) {
            if (e.ctrlKey || source === "wheel") e.preventDefault();
            return;
        }
        if (
            source === "gesture" ||
            source === "touch" ||
            performance.now() - gestureEndAt < GESTURE_TAIL_MS
        ) {
            e.preventDefault();
            return;
        }
        if (source === null) {
            if (cb.onStart?.(e.clientX, e.clientY) === false) return;
            source = "wheel";
        }
        e.preventDefault();
        const dy =
            e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1);
        const factor = e.ctrlKey
            ? Math.exp(-clamp(dy, -20, 20) * 0.01)
            : Math.exp(-clamp(dy, -120, 120) * 0.0022);
        cb.onChange(factor, e.clientX, e.clientY, 0, 0);
        clearWheelTimer();
        wheelTimer = win.setTimeout(() => {
            wheelTimer = 0;
            finish(false);
        }, wheelIdleMs);
    };

    const onGestureStart = (e: Event) => {
        if (source === "touch") {
            e.preventDefault();
            return;
        }
        const ge = e as GestureEventLike;
        if (source === "wheel") {
            e.preventDefault();
            lastGScale = ge.scale && ge.scale > 0 ? ge.scale : 1;
            clearWheelTimer();
            source = "gesture";
            return;
        }
        if (source === null) {
            if (cb.onStart?.(ge.clientX ?? 0, ge.clientY ?? 0) === false)
                return;
            e.preventDefault();
            lastGScale = ge.scale && ge.scale > 0 ? ge.scale : 1;
            source = "gesture";
        }
    };

    const onGestureChange = (e: Event) => {
        if (source === null) return;
        e.preventDefault();
        if (source !== "gesture") return;
        const ge = e as GestureEventLike;
        const s = ge.scale && ge.scale > 0 ? ge.scale : lastGScale;
        const factor = lastGScale > 0 ? s / lastGScale : 1;
        lastGScale = s;
        cb.onChange(factor, ge.clientX ?? 0, ge.clientY ?? 0, 0, 0);
    };

    const onGestureEnd = (e: Event) => {
        if (source === null) return;
        e.preventDefault();
        if (source !== "gesture") return;
        gestureEndAt = performance.now();
        finish(false);
    };

    const onTouchStart = (e: TouchEvent) => {
        if (e.touches.length !== 2) {
            if (source === "touch") finish(false);
            return;
        }
        const { dist, mx, my } = touchMetrics(e.touches);
        if (source === "wheel") {
            finish(false);
        }
        if (source === null) {
            if (cb.onStart?.(mx, my) === false) return;
            source = "touch";
        }
        e.preventDefault();
        lastDist = dist;
        lastX = mx;
        lastY = my;
    };

    const onTouchMove = (e: TouchEvent) => {
        if (source !== "touch" || e.touches.length !== 2) return;
        e.preventDefault();
        const { dist, mx, my } = touchMetrics(e.touches);
        const factor = lastDist > 0 && dist > 0 ? dist / lastDist : 1;
        const dx = mx - lastX;
        const dy = my - lastY;
        lastDist = dist;
        lastX = mx;
        lastY = my;
        cb.onChange(factor, mx, my, dx, dy);
    };

    const onTouchEnd = (e: TouchEvent) => {
        if (source === "touch" && e.touches.length < 2) finish(false);
    };

    const onTouchCancel = () => {
        if (source === "touch") finish(true);
    };

    const onBlur = () => finish(true);

    el.addEventListener("wheel", onWheel, { passive: false });
    el.addEventListener("gesturestart", onGestureStart, { passive: false });
    el.addEventListener("gesturechange", onGestureChange, { passive: false });
    el.addEventListener("gestureend", onGestureEnd, { passive: false });
    el.addEventListener("touchstart", onTouchStart, { passive: false });
    el.addEventListener("touchmove", onTouchMove, { passive: false });
    el.addEventListener("touchend", onTouchEnd, { passive: true });
    el.addEventListener("touchcancel", onTouchCancel, { passive: true });
    win.addEventListener("blur", onBlur);

    return {
        cancel() {
            clearWheelTimer();
            source = null;
        },
        dispose() {
            finish(true);
            el.removeEventListener("wheel", onWheel);
            el.removeEventListener("gesturestart", onGestureStart);
            el.removeEventListener("gesturechange", onGestureChange);
            el.removeEventListener("gestureend", onGestureEnd);
            el.removeEventListener("touchstart", onTouchStart);
            el.removeEventListener("touchmove", onTouchMove);
            el.removeEventListener("touchend", onTouchEnd);
            el.removeEventListener("touchcancel", onTouchCancel);
            win.removeEventListener("blur", onBlur);
        },
    };
}
