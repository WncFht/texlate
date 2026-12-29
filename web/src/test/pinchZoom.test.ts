// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSignal } from "solid-js";
import { render } from "solid-js/web";

import {
    attachPinchGesture,
    resolveZoomPercent,
    stepZoomPercent,
    ZOOM_MAX,
    ZOOM_MIN,
    ZOOM_STEPS,
} from "../reader/logic/pinchZoom";
import * as commandBus from "../reader/state/commandBus";
import { ZoomSelect } from "../reader/chrome/Toolbar";

function fireWheel(
    el: HTMLElement,
    init: {
        deltaY: number;
        deltaMode?: number;
        ctrlKey?: boolean;
        metaKey?: boolean;
        clientX?: number;
        clientY?: number;
    },
) {
    const ev = new WheelEvent("wheel", {
        bubbles: true,
        cancelable: true,
        deltaY: init.deltaY,
        deltaMode: init.deltaMode ?? 0,
        ctrlKey: init.ctrlKey ?? false,
        metaKey: init.metaKey ?? false,
        clientX: init.clientX ?? 100,
        clientY: init.clientY ?? 200,
    });
    el.dispatchEvent(ev);
    return ev;
}

function fireGesture(
    el: HTMLElement,
    type: "gesturestart" | "gesturechange" | "gestureend",
    init: { scale: number; clientX?: number; clientY?: number },
) {
    const ev = new Event(type, { bubbles: true, cancelable: true }) as Event & {
        scale: number;
        clientX: number;
        clientY: number;
    };
    ev.scale = init.scale;
    ev.clientX = init.clientX ?? 120;
    ev.clientY = init.clientY ?? 180;
    el.dispatchEvent(ev);
    return ev;
}

function fireTouch(
    el: HTMLElement,
    type: "touchstart" | "touchmove" | "touchend" | "touchcancel",
    points: Array<[number, number]>,
) {
    const touches = points.map(([clientX, clientY], i) => ({
        identifier: i + 1,
        clientX,
        clientY,
        target: el,
    })) as unknown as Touch[];
    const ev = new Event(type, { bubbles: true, cancelable: true }) as Event & {
        touches: Touch[];
    };
    ev.touches = touches;
    el.dispatchEvent(ev);
    return ev;
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
});

afterEach(() => {
    vi.useRealTimers();
    document.body.innerHTML = "";
});

describe("缩放单一事实源重导出", () => {
    it("commandBus 原名重导出与 pinchZoom 同源", () => {
        expect(commandBus.ZOOM_STEPS).toBe(ZOOM_STEPS);
        expect(commandBus.ZOOM_MIN).toBe(ZOOM_MIN);
        expect(commandBus.ZOOM_MAX).toBe(ZOOM_MAX);
        expect(commandBus.resolveZoomPercent).toBe(resolveZoomPercent);
        expect(commandBus.stepZoomPercent).toBe(stepZoomPercent);
        expect(ZOOM_STEPS).toEqual([50, 75, 100, 125, 150, 200, 250, 300]);
    });
});

describe("attachPinchGesture 三态互斥状态机", () => {
    it("wheel+ctrlKey 指数缩放、deltaMode 归一化、180ms 停稳提交，且放行 wheel+metaKey", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        // ⌘+滚轮必须放行给 ⌘-Inspect
        const metaEv = fireWheel(el, { deltaY: -10, metaKey: true });
        expect(metaEv.defaultPrevented).toBe(false);
        expect(onStart).not.toHaveBeenCalled();
        expect(onChange).not.toHaveBeenCalled();

        // ctrlKey + px 滚轮：clamp(-10, -20, 20) → exp(0.1)
        const w1 = fireWheel(el, {
            deltaY: -10,
            ctrlKey: true,
            clientX: 300,
            clientY: 250,
        });
        expect(w1.defaultPrevented).toBe(true);
        expect(onStart).toHaveBeenCalledTimes(1);
        expect(onStart).toHaveBeenCalledWith(300, 250);
        expect(onChange.mock.calls[0]![0]).toBeCloseTo(Math.exp(0.1), 6);
        expect(onChange.mock.calls[0]!.slice(1)).toEqual([300, 250, 0, 0]);

        // deltaMode=1 (line, ×16) 与 deltaMode=2 (page, ×400) 归一化并 clamp 至 [-20, 20]
        vi.advanceTimersByTime(100);
        fireWheel(el, { deltaY: 2, deltaMode: 1, ctrlKey: true }); // 32 → clamped 20
        expect(onChange.mock.calls[1]![0]).toBeCloseTo(Math.exp(-0.2), 6);

        vi.advanceTimersByTime(100);
        fireWheel(el, { deltaY: -1, deltaMode: 2, ctrlKey: true }); // -400 → clamped -20
        expect(onChange.mock.calls[2]![0]).toBeCloseTo(Math.exp(0.2), 6);

        // 179ms 尚未提交，180ms 停稳提交
        vi.advanceTimersByTime(179);
        expect(onEnd).not.toHaveBeenCalled();
        vi.advanceTimersByTime(1);
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);

        ctl.dispose();
    });

    it("FigureLightbox plainWheel 分流灵敏度（0.0022 vs ctrlKey 0.01）", () => {
        const el = document.createElement("div");
        const onChange = vi.fn();
        const ctl = attachPinchGesture(el, { onChange }, { plainWheel: true });

        // 普通滚轮：clamp(-100, -120, 120) → exp(100 * 0.0022)
        const plainEv = fireWheel(el, { deltaY: -100, ctrlKey: false });
        expect(plainEv.defaultPrevented).toBe(true);
        expect(onChange.mock.calls[0]![0]).toBeCloseTo(Math.exp(0.22), 6);

        // 超大普通滚轮：clamped to 120 → exp(-120 * 0.0022)
        fireWheel(el, { deltaY: 500, ctrlKey: false });
        expect(onChange.mock.calls[1]![0]).toBeCloseTo(
            Math.exp(-120 * 0.0022),
            6,
        );

        // ctrlKey 捏合：clamped to 20 → exp(-20 * 0.01)
        fireWheel(el, { deltaY: 500, ctrlKey: true });
        expect(onChange.mock.calls[2]![0]).toBeCloseTo(Math.exp(-0.2), 6);

        ctl.dispose();
    });

    it("Safari gesturestart/change/end 0ms 提交、屏蔽并发 wheel 与 80ms 尾帧", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        const gs = fireGesture(el, "gesturestart", {
            scale: 1,
            clientX: 50,
            clientY: 60,
        });
        expect(gs.defaultPrevented).toBe(true);
        expect(onStart).toHaveBeenCalledTimes(1);
        expect(onStart).toHaveBeenCalledWith(50, 60);

        const gc = fireGesture(el, "gesturechange", { scale: 1.5 });
        expect(gc.defaultPrevented).toBe(true);
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onChange.mock.calls[0]![0]).toBeCloseTo(1.5, 6);

        // 并发 wheel 被拦截且不派发缩放
        const concurrentWheel = fireWheel(el, { deltaY: -10, ctrlKey: true });
        expect(concurrentWheel.defaultPrevented).toBe(true);
        expect(onChange).toHaveBeenCalledTimes(1);

        // gestureend 立即 0ms 提交
        const ge = fireGesture(el, "gestureend", { scale: 1.5 });
        expect(ge.defaultPrevented).toBe(true);
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);

        // 80ms 尾帧静默期内 wheel 仅拦截不派发
        vi.advanceTimersByTime(79);
        const tailWheel = fireWheel(el, { deltaY: -10, ctrlKey: true });
        expect(tailWheel.defaultPrevented).toBe(true);
        expect(onStart).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledTimes(1);

        // 80ms 后恢复正常 wheel
        vi.advanceTimersByTime(1);
        fireWheel(el, { deltaY: -10, ctrlKey: true });
        expect(onStart).toHaveBeenCalledTimes(2);
        expect(onChange).toHaveBeenCalledTimes(2);

        ctl.dispose();
    });

    it("gesturestart 可平滑接管 wheel 且不重发 onStart", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        fireWheel(el, { deltaY: -5, ctrlKey: true });
        expect(onStart).toHaveBeenCalledTimes(1);

        fireGesture(el, "gesturestart", { scale: 1 });
        expect(onStart).toHaveBeenCalledTimes(1);

        fireGesture(el, "gesturechange", { scale: 1.2 });
        expect(onChange).toHaveBeenCalledTimes(2);
        expect(onChange.mock.calls[1]![0]).toBeCloseTo(1.2, 6);

        // 原 wheel 定时器已被清除，180ms 内不提前提交
        vi.advanceTimersByTime(250);
        expect(onEnd).not.toHaveBeenCalled();

        fireGesture(el, "gestureend", { scale: 1.2 });
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);

        ctl.dispose();
    });

    it("触屏双指 touch* 屏蔽 iOS 并发 gesture*（防 r²）、输出平移增量并支持 touchcancel", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        // 初始间距 100，中点 (150, 100)
        const ts = fireTouch(el, "touchstart", [
            [100, 100],
            [200, 100],
        ]);
        expect(ts.defaultPrevented).toBe(true);
        expect(onStart).toHaveBeenCalledWith(150, 100);

        // iOS 并发 gesturestart/gesturechange 仅拦默认不派发缩放
        const gs = fireGesture(el, "gesturestart", { scale: 1 });
        const gc = fireGesture(el, "gesturechange", { scale: 2 });
        expect(gs.defaultPrevented).toBe(true);
        expect(gc.defaultPrevented).toBe(true);
        expect(onChange).not.toHaveBeenCalled();

        // 间距扩大至 200 (factor=2)，中点移至 (160, 115) (dx=10, dy=15)
        const tm = fireTouch(el, "touchmove", [
            [60, 115],
            [260, 115],
        ]);
        expect(tm.defaultPrevented).toBe(true);
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledWith(2, 160, 115, 10, 15);

        // 单指抬起 0ms 提交
        fireTouch(el, "touchend", [[60, 115]]);
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);

        // 再次双指后 touchcancel → cancelled = true
        fireTouch(el, "touchstart", [
            [100, 100],
            [200, 100],
        ]);
        fireTouch(el, "touchcancel", []);
        expect(onEnd).toHaveBeenCalledTimes(2);
        expect(onEnd).toHaveBeenCalledWith(true);

        ctl.dispose();
    });

    it("onStart 返回 false 时不激活手势，blur / dispose 取消活跃手势", () => {
        const el = document.createElement("div");
        const onStart = vi.fn(() => false);
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const d1 = attachPinchGesture(el, { onStart, onChange, onEnd });

        fireWheel(el, { deltaY: -10, ctrlKey: true });
        expect(onStart).toHaveBeenCalledTimes(1);
        expect(onChange).not.toHaveBeenCalled();
        vi.advanceTimersByTime(300);
        expect(onEnd).not.toHaveBeenCalled();
        d1.dispose();

        const onEnd2 = vi.fn();
        const d2 = attachPinchGesture(el, { onChange: vi.fn(), onEnd: onEnd2 });
        fireWheel(el, { deltaY: -10, ctrlKey: true });
        window.dispatchEvent(new Event("blur"));
        expect(onEnd2).toHaveBeenCalledTimes(1);
        expect(onEnd2).toHaveBeenCalledWith(true);
        d2.dispose();
    });

    it("180ms 尾窗松开 Ctrl 后立即结束 wheel 会话，且放行普通滚轮", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        fireWheel(el, { deltaY: -10, ctrlKey: true });
        expect(onStart).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onEnd).not.toHaveBeenCalled();

        vi.advanceTimersByTime(50);
        const plainEv = fireWheel(el, { deltaY: 40, ctrlKey: false });
        expect(plainEv.defaultPrevented).toBe(false);
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);
        expect(onChange).toHaveBeenCalledTimes(1);

        // 定时器已清理，不会在剩余 130ms 后重复触发 onEnd
        vi.advanceTimersByTime(200);
        expect(onEnd).toHaveBeenCalledTimes(1);

        ctl.dispose();
    });

    it("三指触控立即结束 touch 会话；wheel 切到双指 touch 时先结束旧会话并重新触发 onStart", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        // 双指开始后加入第三指 → 立即结束 touch 会话
        fireTouch(el, "touchstart", [
            [100, 100],
            [200, 100],
        ]);
        expect(onStart).toHaveBeenCalledTimes(1);
        const threeFinger = fireTouch(el, "touchstart", [
            [100, 100],
            [200, 100],
            [300, 100],
        ]);
        expect(threeFinger.defaultPrevented).toBe(false);
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);

        // 后续三指移动被忽略
        fireTouch(el, "touchmove", [
            [90, 100],
            [210, 100],
            [310, 100],
        ]);
        expect(onChange).not.toHaveBeenCalled();

        // wheel → 双指 touch：先 finish(false) 提交 wheel，再以新中点调用 onStart
        fireWheel(el, { deltaY: -10, ctrlKey: true, clientX: 40, clientY: 50 });
        expect(onStart).toHaveBeenCalledTimes(2);
        expect(onChange).toHaveBeenCalledTimes(1);

        const ts = fireTouch(el, "touchstart", [
            [100, 200],
            [200, 200],
        ]);
        expect(ts.defaultPrevented).toBe(true);
        expect(onEnd).toHaveBeenCalledTimes(2);
        expect(onEnd).toHaveBeenCalledWith(false);
        expect(onStart).toHaveBeenCalledTimes(3);
        expect(onStart).toHaveBeenLastCalledWith(150, 200);

        // 旧 wheel 定时器已清除，超过 180ms 不会提前结束新的 touch 会话
        vi.advanceTimersByTime(250);
        expect(onEnd).toHaveBeenCalledTimes(2);

        fireTouch(el, "touchmove", [
            [50, 200],
            [250, 200],
        ]);
        expect(onChange).toHaveBeenCalledTimes(2);
        expect(onChange).toHaveBeenLastCalledWith(2, 150, 200, 0, 0);

        ctl.dispose();
    });

    it("cancel() 复位状态机且不回调 onEnd，下一次手势正常触发 onStart", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        fireWheel(el, { deltaY: -10, ctrlKey: true, clientX: 10, clientY: 20 });
        expect(onStart).toHaveBeenCalledTimes(1);

        ctl.cancel();
        expect(onEnd).not.toHaveBeenCalled();

        // wheelTimer 已被取消
        vi.advanceTimersByTime(300);
        expect(onEnd).not.toHaveBeenCalled();

        // 下一次手势会重新触发 onStart
        fireWheel(el, { deltaY: -10, ctrlKey: true, clientX: 30, clientY: 40 });
        expect(onStart).toHaveBeenCalledTimes(2);
        expect(onStart).toHaveBeenLastCalledWith(30, 40);

        ctl.dispose();
    });

    it("deltaY === 0 的 wheel 仍 preventDefault 但不触发 onStart/onChange/尾窗", () => {
        const el = document.createElement("div");
        const onStart = vi.fn();
        const onChange = vi.fn();
        const onEnd = vi.fn();
        const ctl = attachPinchGesture(el, { onStart, onChange, onEnd });

        const zeroEv = fireWheel(el, { deltaY: 0, ctrlKey: true });
        expect(zeroEv.defaultPrevented).toBe(true);
        expect(onStart).not.toHaveBeenCalled();
        expect(onChange).not.toHaveBeenCalled();

        // 活跃会话中收到 deltaY === 0 也不重置或派发 onChange
        fireWheel(el, { deltaY: -10, ctrlKey: true });
        expect(onStart).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledTimes(1);

        vi.advanceTimersByTime(100);
        const midZeroEv = fireWheel(el, { deltaY: 0, ctrlKey: true });
        expect(midZeroEv.defaultPrevented).toBe(true);
        expect(onChange).toHaveBeenCalledTimes(1);

        // 仅再过 80ms（距上次非零事件 180ms）即正常结束
        vi.advanceTimersByTime(80);
        expect(onEnd).toHaveBeenCalledTimes(1);
        expect(onEnd).toHaveBeenCalledWith(false);

        ctl.dispose();
    });
});

describe("Toolbar ZoomSelect 自定义百分比不空白", () => {
    it("连续切换 137% → 152% → page-width → 250% → 300% 始终选中正确值", () => {
        const [zoom, setZoom] = createSignal("137%");
        const onZoom = vi.fn();
        const dispose = render(
            () =>
                ZoomSelect({
                    get zoom() {
                        return zoom();
                    },
                    onZoom,
                }),
            document.body,
        );
        try {
            const sel = document.body.querySelector("select")!;
            expect(sel.value).toBe("137%");

            setZoom("152%");
            expect(sel.value).toBe("152%");
            expect(sel.selectedOptions[0]?.textContent).toBe("152%");

            setZoom("page-width");
            expect(sel.value).toBe("page-width");

            setZoom("250%");
            expect(sel.value).toBe("250%");

            setZoom("300%");
            expect(sel.value).toBe("300%");
        } finally {
            dispose();
        }
    });
});
