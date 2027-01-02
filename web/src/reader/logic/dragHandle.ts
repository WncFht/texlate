// dragHandle —— 分栏与侧栏拖拽原语：window 级 pointermove/up/cancel + pointerId 过滤 + 幂等清理。
// 不在事件回调内调用 onCleanup；由宿主保存返回值并在顶层 onCleanup 中调用兜底。

export interface DragHandleOpts {
    onMove(ev: PointerEvent): void;
    onEnd(cancelled: boolean): void;
}

export function startDrag(
    e: PointerEvent,
    opts: DragHandleOpts,
): (() => void) | null {
    if (e.pointerType === "mouse" && e.button !== 0) return null;
    e.preventDefault();

    const target = e.currentTarget as Element | null;
    const win = target?.ownerDocument?.defaultView ?? window;
    const pointerId = e.pointerId;
    let ended = false;

    try {
        target?.setPointerCapture?.(pointerId);
    } catch {
        /* 合成事件无活跃指针时忽略，仍由 window 监听兜底 */
    }

    const onMove = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return;
        opts.onMove(ev);
    };
    const onUp = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return;
        stop(false);
    };
    const onCancel = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return;
        stop(true);
    };
    const onBlur = () => {
        stop(true);
    };

    const stop = (cancelled = true) => {
        if (ended) return;
        ended = true;
        win.removeEventListener("pointermove", onMove);
        win.removeEventListener("pointerup", onUp);
        win.removeEventListener("pointercancel", onCancel);
        win.removeEventListener("blur", onBlur);
        opts.onEnd(cancelled);
    };

    win.addEventListener("pointermove", onMove);
    win.addEventListener("pointerup", onUp);
    win.addEventListener("pointercancel", onCancel);
    win.addEventListener("blur", onBlur);
    return stop;
}
