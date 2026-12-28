// @vitest-environment jsdom
// anim —— 句对位动效层对拍：press 涟漪 / land 引导连线 / wheel+scroll 自动清场 /
// lineRects 去重滤壳 / shiftY 预测落点 / reduced-motion 全静默 / 单轨清算。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    ARC_TOTAL_MS,
    cancelLand,
    land,
    lineRects,
    press,
} from "../reader/align/anim";

const rect = (top: number, left = 0, width = 100, height = 12): DOMRect =>
    ({
        top,
        left,
        width,
        height,
        right: left + width,
        bottom: top + height,
        x: left,
        y: top,
        toJSON: () => ({}),
    }) as DOMRect;

// jsdom 无布局——getClientRects 注入假矩形组测纯几何面
const elWithRects = (rs: DOMRect[]): HTMLElement => {
    const el = document.createElement("span");
    el.getClientRects = () => rs as unknown as DOMRectList;
    document.body.append(el);
    return el;
};

beforeEach(() => {
    document.body.innerHTML = "";
    vi.useFakeTimers();
});
afterEach(() => {
    cancelLand();
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

describe("anim 句对位动效层", () => {
    it("press → .sa-ripple 定点落 + ~340ms 自清", () => {
        press(33, 44);
        const d = document.querySelector<HTMLElement>(".sa-ripple")!;
        expect(d).toBeTruthy();
        expect(d.style.left).toBe("33px");
        expect(d.style.top).toBe("44px");
        vi.advanceTimersByTime(350);
        expect(document.querySelector(".sa-ripple")).toBeNull();
    });

    it("lineRects——同行碎片并集（em/a 切片的句不被截尾）+ 零尺寸壳滤除 + 排序", () => {
        const a = elWithRects([rect(100, 50), rect(100, 60, 40)]);
        const b = elWithRects([rect(50, 10), rect(0, 0, 0, 0)]);
        const rs = lineRects([a, b]);
        expect(rs).toHaveLength(2);
        expect(rs[0]!.top).toBe(50);
        expect(rs[1]!.top).toBe(100);
        expect(rs[1]!.left).toBe(50);
        expect(rs[1]!.width).toBe(100);
    });

    it("land → 不再产出 .sa-wipe，仅绘制贝塞尔引导连线并在 ARC_TOTAL_MS 后自清", () => {
        land({ x: 10, y: 20 }, [elWithRects([rect(200, 300), rect(220, 300)])]);
        expect(document.querySelectorAll(".sa-wipe")).toHaveLength(0);
        const path = document.querySelector(".sa-arc-svg path")!;
        const d = path.getAttribute("d")!;
        expect(d.startsWith("M 10 20 C ")).toBe(true);
        expect(d.endsWith(", 300 206")).toBe(true); // 200+12/2
        vi.advanceTimersByTime(ARC_TOTAL_MS - 10);
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(1);
        vi.advanceTimersByTime(20);
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(0);
    });

    it("land 单轨——在飞连线被新 land 立即替换", () => {
        land({ x: 1, y: 1 }, [elWithRects([rect(100, 20)])]);
        land({ x: 2, y: 2 }, [elWithRects([rect(300, 40)])]);
        const arcs = document.querySelectorAll(".sa-arc-svg path");
        expect(arcs).toHaveLength(1);
        expect(arcs[0]!.getAttribute("d")!.endsWith(", 40 306")).toBe(true);
    });

    it("land 空 els/全壳零矩形 → 什么都不产", () => {
        land({ x: 1, y: 1 }, []);
        land({ x: 1, y: 1 }, [elWithRects([])]);
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(0);
    });

    it("land 不杀在飞涟漪——press ack 与连线并存，自清钟也不误杀新涟漪", () => {
        press(9, 9);
        land({ x: 1, y: 1 }, [elWithRects([rect(100)])]);
        expect(document.querySelector(".sa-ripple")).toBeTruthy();
        expect(document.querySelector(".sa-arc-svg")).toBeTruthy();
        vi.advanceTimersByTime(350); // 涟漪自清，连线仍在（500ms）
        expect(document.querySelector(".sa-ripple")).toBeNull();
        expect(document.querySelector(".sa-arc-svg")).toBeTruthy();
        press(5, 5);
        vi.advanceTimersByTime(160); // 连线到点自清，新涟漪仍在
        expect(document.querySelector(".sa-arc-svg")).toBeNull();
        expect(document.querySelector(".sa-ripple")).toBeTruthy();
    });

    it("land from=null（gotoPeer 非点击跳）→ 只清旧连线不产新弧", () => {
        land({ x: 1, y: 1 }, [elWithRects([rect(100)])]);
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(1);
        land(null, [elWithRects([rect(100), rect(120)])]);
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(0);
    });

    it("land 连线终点取首个视口内行，且 shiftY 偏移指向平滑滚动后的落点", () => {
        // jsdom innerHeight=768：首行 top=-40 画外，次行 100 画内
        land({ x: 1, y: 1 }, [elWithRects([rect(-40, 30), rect(100, 30)])]);
        const d1 = document
            .querySelector(".sa-arc-svg path")!
            .getAttribute("d")!;
        expect(d1.endsWith(", 30 106")).toBe(true);

        land({ x: 1, y: 1 }, [elWithRects([rect(260, 30)])], { shiftY: -80 });
        const d2 = document
            .querySelector(".sa-arc-svg path")!
            .getAttribute("d")!;
        expect(d2.endsWith(", 30 186")).toBe(true); // 260-80+6
    });

    it("wheel/scroll 立即取消在飞连线；smooth 滚动待 scrollend 后才武装 scroll 取消", () => {
        // 1) 无 scrollEl：wheel 与 scroll 均即时 cancelLand
        press(2, 2);
        land({ x: 1, y: 1 }, [elWithRects([rect(100)])]);
        window.dispatchEvent(new Event("wheel"));
        expect(
            document.querySelectorAll(".sa-arc-svg,.sa-ripple"),
        ).toHaveLength(0);

        land({ x: 1, y: 1 }, [elWithRects([rect(100)])]);
        window.dispatchEvent(new Event("scroll"));
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(0);

        // 2) smooth 滚动期间 scroll 不误杀，scrollend 后 scroll 正常取消，wheel 始终即时取消
        const scroller = document.createElement("div");
        document.body.append(scroller);
        land({ x: 1, y: 1 }, [elWithRects([rect(100)])], {
            scrollEl: scroller,
            smooth: true,
        });
        window.dispatchEvent(new Event("scroll"));
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(1);
        scroller.dispatchEvent(new Event("scrollend"));
        window.dispatchEvent(new Event("scroll"));
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(0);

        land({ x: 1, y: 1 }, [elWithRects([rect(100)])], {
            scrollEl: scroller,
            smooth: true,
        });
        window.dispatchEvent(new Event("wheel"));
        expect(document.querySelectorAll(".sa-arc-svg")).toHaveLength(0);
    });

    it("cancelLand 摘光在飞件（涟漪在内）——旧 timer 不再复活", () => {
        press(9, 9);
        land({ x: 1, y: 1 }, [elWithRects([rect(100)])]);
        cancelLand();
        expect(
            document.querySelectorAll(".sa-arc-svg,.sa-ripple"),
        ).toHaveLength(0);
        vi.advanceTimersByTime(1000);
        expect(
            document.querySelectorAll(".sa-arc-svg,.sa-ripple"),
        ).toHaveLength(0);
    });

    it("reduced-motion → press/land 全静默（静态落点由 sa-flash 承担）", () => {
        vi.stubGlobal("matchMedia", () => ({ matches: true }));
        press(1, 2);
        land({ x: 1, y: 1 }, [elWithRects([rect(100)])]);
        expect(
            document.querySelectorAll(".sa-ripple,.sa-arc-svg"),
        ).toHaveLength(0);
    });

    it("不向 window 泄漏 __saAnim 调试探针", () => {
        expect(
            (window as unknown as { __saAnim?: unknown }).__saAnim,
        ).toBeUndefined();
    });
});
