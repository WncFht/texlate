// @vitest-environment jsdom
// FindBar 组件面：
// - 回退 PDF.js 模式：eventBus 订阅 / 250ms 防抖派发 / Enter→again / ✕ 关闭
// - 双语检索模式：渲染 P.{page} + 片段列表 / 计数 `1 / N` / Enter 循环跳转 / 点击跳转
// - Escape 交由统一 EscStack 处理
// - setPdfFindScrollSuppressed 抑制与恢复 scrollMatchIntoView

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "solid-js/web";
import type { DualChunk } from "../api/client";
import {
    FindBar,
    setPdfFindScrollSuppressed,
    type EventBusLike,
} from "../reader/panes/PdfChrome";

interface Bus {
    dispatch: ReturnType<typeof vi.fn>;
    on: ReturnType<typeof vi.fn>;
    off: ReturnType<typeof vi.fn>;
}

let dispose: (() => void) | undefined;
let bus: Bus;

const busOf = () => bus as unknown as EventBusLike;
const input = () => document.body.querySelector<HTMLInputElement>(".fb-input")!;

const type = (v: string) => {
    const el = input();
    el.value = v;
    el.dispatchEvent(new Event("input", { bubbles: true }));
};

const mount = (
    extra: Partial<Parameters<typeof FindBar>[0]> = {},
    onClose = vi.fn(),
) => {
    dispose = render(
        () => FindBar({ eventBus: busOf, open: true, onClose, ...extra }),
        document.body,
    );
    return onClose;
};

beforeEach(() => {
    bus = { dispatch: vi.fn(), on: vi.fn(), off: vi.fn() };
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.useRealTimers();
});

describe("FindBar (PDF fallback mode)", () => {
    it("挂载即订阅 updatefindmatchescount / updatefindcontrolstate", () => {
        mount();
        const chans = bus.on.mock.calls.map((c) => c[0]);
        expect(chans).toContain("updatefindmatchescount");
        expect(chans).toContain("updatefindcontrolstate");
    });

    it("输入走 250ms 防抖，合并派发完整 find 载荷", async () => {
        vi.useFakeTimers();
        mount();
        type("atten");
        type("attention");
        await vi.advanceTimersByTimeAsync(249);
        expect(bus.dispatch).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(1);
        expect(bus.dispatch).toHaveBeenCalledTimes(1);
        const [ev, payload] = bus.dispatch.mock.calls[0];
        expect(ev).toBe("find");
        expect(payload.type).toBeUndefined();
        expect(payload).toMatchObject({
            query: "attention",
            phraseSearch: true,
            caseSensitive: false,
            entireWord: false,
            highlightAll: true,
            matchDiacritics: false,
            findPrevious: false,
        });
    });

    it("Enter 即时派发 again；Shift+Enter 带 findPrevious", () => {
        mount();
        type("x");
        input().dispatchEvent(
            new KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
        );
        expect(bus.dispatch).toHaveBeenCalledTimes(1);
        expect(bus.dispatch.mock.calls[0][1]).toMatchObject({
            type: "again",
            findPrevious: false,
        });
        input().dispatchEvent(
            new KeyboardEvent("keydown", {
                key: "Enter",
                shiftKey: true,
                bubbles: true,
            }),
        );
        expect(bus.dispatch).toHaveBeenCalledTimes(2);
        expect(bus.dispatch.mock.calls[1][1]).toMatchObject({
            type: "again",
            findPrevious: true,
        });
    });

    it("Escape 不由 FindBar 局部截断，放行交统一 EscStack 按优先级塌层", () => {
        const onClose = mount();
        const docSpy = vi.fn();
        document.addEventListener("keydown", docSpy);
        try {
            input().dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "Escape",
                    bubbles: true,
                }),
            );
        } finally {
            document.removeEventListener("keydown", docSpy);
        }
        expect(onClose).not.toHaveBeenCalled();
        expect(docSpy).toHaveBeenCalledTimes(1);
    });

    it("✕ 关闭钮 → findbarclose+onClose", () => {
        const onClose = mount();
        // .fb-row 三钮序：↑ prev / ↓ next / ✕ close
        document.body.querySelectorAll<HTMLButtonElement>(".fb-btn")[2].click();
        expect(bus.dispatch).toHaveBeenCalledWith("findbarclose", {});
        expect(onClose).toHaveBeenCalledTimes(1);
    });
});

describe("FindBar (bilingual mode)", () => {
    const chunks: DualChunk[] = [
        {
            seq: 1,
            en: "Nesterov momentum accelerates optimization.",
            zh: "涅斯捷罗夫动量加速优化。",
            status: "ok",
        },
        {
            seq: 3,
            en: "Second Nesterov occurrence here.",
            zh: "强化学习方法也采用该技术。",
            status: "ok",
        },
    ];
    const seqpos = {
        "1": { o: { page: 1, fraction: 0.2 }, t: { page: 2, fraction: 0.1 } },
        "3": { o: { page: 4, fraction: 0.5 }, t: { page: 5, fraction: 0.3 } },
    };

    it("renders P.{page} list with underlined match, counter, and jumps on Enter/Shift+Enter/click", () => {
        const onJumpMatch = vi.fn();
        mount({ chunks, seqpos, activeSide: "translated", onJumpMatch });
        type("Nesterov");

        expect(document.body.querySelector(".fb-count")?.textContent).toBe(
            "1 / 2",
        );
        const rows =
            document.body.querySelectorAll<HTMLButtonElement>(".fb-hit-row");
        expect(rows).toHaveLength(2);
        expect(rows[0]!.querySelector(".fb-hit-page")?.textContent).toBe("P.2");
        expect(rows[0]!.querySelector("mark.fb-hit-mark")?.textContent).toBe(
            "Nesterov",
        );
        expect(rows[1]!.querySelector(".fb-hit-page")?.textContent).toBe("P.5");

        // First Enter jumps to match 0, second Enter advances to match 1
        input().dispatchEvent(
            new KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
        );
        expect(onJumpMatch).toHaveBeenNthCalledWith(
            1,
            expect.objectContaining({ seq: 1, page: 2, side: "en" }),
            "Nesterov",
        );
        input().dispatchEvent(
            new KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
        );
        expect(onJumpMatch).toHaveBeenNthCalledWith(
            2,
            expect.objectContaining({ seq: 3, page: 5, side: "en" }),
            "Nesterov",
        );
        expect(document.body.querySelector(".fb-count")?.textContent).toBe(
            "2 / 2",
        );

        // Shift+Enter steps back to match 0
        input().dispatchEvent(
            new KeyboardEvent("keydown", {
                key: "Enter",
                shiftKey: true,
                bubbles: true,
            }),
        );
        expect(onJumpMatch).toHaveBeenNthCalledWith(
            3,
            expect.objectContaining({ seq: 1, page: 2 }),
            "Nesterov",
        );

        // Clicking second row jumps directly to it
        rows[1]!.click();
        expect(onJumpMatch).toHaveBeenNthCalledWith(
            4,
            expect.objectContaining({ seq: 3, page: 5 }),
            "Nesterov",
        );
    });
});

describe("setPdfFindScrollSuppressed", () => {
    it("temporarily suppresses scrollMatchIntoView and restores original", () => {
        const orig = vi.fn();
        const fc = { scrollMatchIntoView: orig };
        setPdfFindScrollSuppressed(fc, true);
        fc.scrollMatchIntoView();
        expect(orig).not.toHaveBeenCalled();

        setPdfFindScrollSuppressed(fc, false);
        fc.scrollMatchIntoView();
        expect(orig).toHaveBeenCalledTimes(1);
    });
});
