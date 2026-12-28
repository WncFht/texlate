import { describe, expect, it, vi } from "vitest";
import {
    capturePos,
    jumpTo,
    scrollTopFor,
    SyncEngine,
    trySmoothScrollTop,
    type PaneLike,
} from "../reader/logic/sync";
import type { Pos } from "../reader/logic/alignment";

/** 假滚动容器：scrollTop/clientHeight + 按事件类型分派的 EventTarget 最小实现 */
class FakeEl {
    scrollTop = 0;
    clientHeight = 500;
    private listeners = new Map<string, Set<(e?: unknown) => void>>();
    addEventListener(type: string, l: (e?: unknown) => void) {
        let set = this.listeners.get(type);
        if (!set) {
            set = new Set();
            this.listeners.set(type, set);
        }
        set.add(l);
    }
    removeEventListener(type: string, l: (e?: unknown) => void) {
        this.listeners.get(type)?.delete(l);
    }
    listenerCount(type: string): number {
        return this.listeners.get(type)?.size ?? 0;
    }
    dispatch(type: string, event?: unknown) {
        for (const l of [...(this.listeners.get(type) ?? [])]) l(event);
    }
    /** 模拟浏览器：写 scrollTop 后派发 scroll 事件（同步派发是测试替身
     *  简化——真实浏览器 scroll 事件异步，flush() 的 25ms 等待掩盖差异） */
    scrollTo(top: number) {
        this.scrollTop = top;
        this.dispatch("scroll");
    }
    dispatchScroll() {
        this.dispatch("scroll");
    }
}

function fakePane(
    side: "original" | "translated",
    pageTops: number[],
    pageH = 800,
): PaneLike & { fel: FakeEl } {
    const fel = new FakeEl();
    return {
        fel,
        side,
        get el() {
            return fel as unknown as HTMLElement;
        },
        pages: () =>
            pageTops.map((top, i) => ({ page: i + 1, top, height: pageH })),
    };
}

// rAF 在 node 里由 sync.ts 的 setTimeout 兜底 → 用 await 排空
const flush = () => new Promise((r) => setTimeout(r, 25));

describe("capturePos / jumpTo", () => {
    it("capture：焦点行 = scrollTop+20%vh，返回页码+fraction+viewport", () => {
        const p = fakePane("original", [0, 800, 1600]);
        p.fel.scrollTop = 900; // focus = 900 + 100 = 1000 → page2 (top 800), fraction 0.25
        const pos = capturePos(p);
        expect(pos.page).toBe(2);
        expect(pos.fraction).toBeCloseTo(0.25);
        expect(pos.viewport).toBeCloseTo(0.2); // (1000-900)/500
    });

    it("capture：focus 在页边界前取最后 top<=focus 的页", () => {
        const p = fakePane("original", [0, 800, 1600]);
        p.fel.scrollTop = 0;
        const pos = capturePos(p);
        expect(pos.page).toBe(1); // focus=100 在 page1 内
    });

    it("jump：scrollTop = top + fraction*h - viewport*vh；scrollTopFor 不动", () => {
        const p = fakePane("original", [0, 800, 1600]);
        const pos: Pos = { page: 2, fraction: 0.25, viewport: 0.2 };
        expect(scrollTopFor(p, pos)).toBe(800 + 200 - 100);
        jumpTo(p, pos);
        expect(p.fel.scrollTop).toBe(900);
    });

    it("capture：纯索引访问二分——pages 数组不可迭代也正常工作（不复制整表）", () => {
        const geoms = [
            { page: 1, top: 0, height: 800 },
            { page: 2, top: 800, height: 800 },
            { page: 3, top: 1600, height: 800 },
        ];
        // 迭代器炸掉——[...pages] 式复制会抛；索引遍历不受影响
        Object.defineProperty(geoms, Symbol.iterator, {
            value: () => {
                throw new Error("pages must not be iterated/copied");
            },
        });
        const fel = new FakeEl();
        fel.scrollTop = 900;
        const pane: PaneLike = {
            side: "original",
            get el() {
                return fel as unknown as HTMLElement;
            },
            pages: () => geoms,
        };
        const pos = capturePos(pane);
        expect(pos.page).toBe(2);
        expect(pos.fraction).toBeCloseTo(0.25);
    });
});

describe("SyncEngine", () => {
    const identity = (pos: Pos): Pos => pos;

    it("源滚动 → rAF 后把对侧跳到映射位置", async () => {
        const A = fakePane("original", [0, 800]);
        const B = fakePane("translated", [0, 800]);
        new SyncEngine(A, B, identity);
        A.fel.scrollTo(400);
        await flush();
        // A: focus=400+100=500 → p1 f0.625 viewport 0.2 → B: top = 0+500-100=400
        expect(B.fel.scrollTop).toBe(400);
    });

    it("程序跳转的回声被 ignoreTop 吞掉，不回环", async () => {
        const A = fakePane("original", [0, 800]);
        const B = fakePane("translated", [0, 800]);
        new SyncEngine(A, B, identity);
        A.fel.scrollTo(400);
        await flush();
        // B 已被程序跳到 400；模拟派发 scroll 回声
        B.fel.dispatchScroll();
        await flush();
        expect(A.fel.scrollTop).toBe(400); // A 未被回声推回
    });

    it("syncing=false 时不同步", async () => {
        const A = fakePane("original", [0, 800]);
        const B = fakePane("translated", [0, 800]);
        const e = new SyncEngine(A, B, identity);
        e.syncing = false;
        A.fel.scrollTo(700);
        await flush();
        expect(B.fel.scrollTop).toBe(0);
    });

    it("pendingSrc 覆盖：连续滚动只应用最后一帧", async () => {
        const A = fakePane("original", [0, 800, 1600]);
        const B = fakePane("translated", [0, 800, 1600]);
        new SyncEngine(A, B, identity);
        A.fel.scrollTo(100);
        A.fel.scrollTo(1200); // 第二次滚动覆盖 pendingSrc，第一帧不再生效
        await flush();
        expect(B.fel.scrollTop).toBe(1200);
    });

    it("滚动突发合帧：事件期零采样，rAF 内对最新位置采样一次", async () => {
        const A = fakePane("original", [0, 800, 1600]);
        const B = fakePane("translated", [0, 800, 1600]);
        let aCalls = 0;
        const origPages = A.pages;
        A.pages = () => {
            aCalls++;
            return origPages();
        };
        new SyncEngine(A, B, identity);
        A.fel.scrollTo(100);
        A.fel.scrollTo(1200);
        expect(aCalls).toBe(0); // 事件回调不读几何——全部推迟到 rAF
        await flush();
        expect(B.fel.scrollTop).toBe(1200);
        expect(aCalls).toBe(1); // 三次事件合并成一次 capturePos
    });

    it("dispose 移除监听", async () => {
        const A = fakePane("original", [0, 800]);
        const B = fakePane("translated", [0, 800]);
        const e = new SyncEngine(A, B, identity);
        e.dispose();
        A.fel.scrollTo(400);
        await flush();
        expect(B.fel.scrollTop).toBe(0);
        for (const ev of [
            "scroll",
            "wheel",
            "touchstart",
            "pointerdown",
            "keydown",
        ]) {
            expect(A.fel.listenerCount(ev)).toBe(0);
            expect(B.fel.listenerCount(ev)).toBe(0);
        }
    });

    it("holdAfterJump 挂起反向同步，直到 wheel/touchstart/pointerdown/导航按键触发才恢复", async () => {
        const A = fakePane("original", [0, 800, 1600]);
        const B = fakePane("translated", [0, 800, 1600]);
        const e = new SyncEngine(A, B, identity);

        e.holdAfterJump();
        // 跳转后的程序/微调滚动不得反向拉回对侧
        A.fel.scrollTo(500);
        await flush();
        expect(B.fel.scrollTop).toBe(0);

        // 非导航按键不解除挂起
        A.fel.dispatch("keydown", { key: "Escape" });
        A.fel.scrollTo(600);
        await flush();
        expect(B.fel.scrollTop).toBe(0);

        // wheel 立即解除挂起
        A.fel.dispatch("wheel");
        A.fel.scrollTo(700);
        await flush();
        expect(B.fel.scrollTop).toBe(700);

        // touchstart / pointerdown / 导航键均可解除（双侧容器均生效）
        e.holdAfterJump();
        B.fel.dispatch("touchstart");
        A.fel.scrollTo(900);
        await flush();
        expect(B.fel.scrollTop).toBe(900);

        e.holdAfterJump();
        A.fel.dispatch("pointerdown");
        A.fel.scrollTo(1000);
        await flush();
        expect(B.fel.scrollTop).toBe(1000);

        e.holdAfterJump();
        B.fel.dispatch("keydown", { key: "PageDown" });
        A.fel.scrollTo(1100);
        await flush();
        expect(B.fel.scrollTop).toBe(1100);

        // releaseJumpHold 显式立即解除（供 [ / ] 翻页或工具栏跳页调用）
        e.holdAfterJump();
        A.fel.scrollTo(1200);
        await flush();
        expect(B.fel.scrollTop).toBe(1100);
        e.releaseJumpHold();
        A.fel.scrollTo(1250);
        await flush();
        expect(B.fel.scrollTop).toBe(1250);

        e.dispose();
    });

    it("dispose() 复用构造期缓存的 el，PdfPane 卸载清 session 后 getter 抛错也不中断清理", () => {
        const A = fakePane("original", [0, 1000]);
        const B = fakePane("translated", [0, 1000]);
        let mounted = true;
        const wrap = (p: ReturnType<typeof fakePane>) => ({
            side: p.side,
            get el() {
                if (!mounted) throw new Error("PdfPane: session not mounted");
                return p.el;
            },
            pages: () => p.pages(),
        });
        const e = new SyncEngine(wrap(A), wrap(B), (pos) => pos);
        mounted = false;
        expect(() => e.dispose()).not.toThrow();
        expect(() => e.dispose()).not.toThrow();
        // 已卸载后再触发滚动也不抛错
        expect(() => A.fel.scrollTo(500)).not.toThrow();
    });
});

describe("trySmoothScrollTop", () => {
    const makeEl = (
        scrollTop: number,
        clientHeight: number,
        scrollHeight: number,
    ) => {
        const scrollTo = vi.fn();
        const el = {
            scrollTop,
            clientHeight,
            scrollHeight,
            scrollTo,
        } as unknown as HTMLElement;
        return { el, scrollTo };
    };

    it("近距离（≤1.5 视口）且未开启 reduceMotion 时平滑滚动并钳制到可滚范围", () => {
        const { el, scrollTo } = makeEl(400, 500, 2000);
        // delta = 600 <= 750
        expect(trySmoothScrollTop(el, 1000, false)).toBe(1000);
        expect(scrollTo).toHaveBeenCalledWith({
            top: 1000,
            behavior: "smooth",
        });

        // 目标超出底端 → 钳制为 scrollHeight - clientHeight = 1500
        const b = makeEl(1200, 500, 2000);
        expect(trySmoothScrollTop(b.el, 1800, false)).toBe(1500);
        expect(b.scrollTo).toHaveBeenCalledWith({
            top: 1500,
            behavior: "smooth",
        });
    });

    it("远距离（>1.5 视口）、reduceMotion 或位移 ≤1px 时返回 null", () => {
        const far = makeEl(0, 500, 3000);
        expect(trySmoothScrollTop(far.el, 900, false)).toBeNull();
        expect(far.scrollTo).not.toHaveBeenCalled();

        const reduced = makeEl(0, 500, 3000);
        expect(trySmoothScrollTop(reduced.el, 300, true)).toBeNull();
        expect(reduced.scrollTo).not.toHaveBeenCalled();

        const noop = makeEl(300, 500, 3000);
        expect(trySmoothScrollTop(noop.el, 300.5, false)).toBeNull();
        expect(noop.scrollTo).not.toHaveBeenCalled();
    });
});
