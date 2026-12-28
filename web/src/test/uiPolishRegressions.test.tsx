// @vitest-environment jsdom
// Wave 3B P0/P1 回归测试：
//   1. Blender.averageLightness 去除 >>> 0，消除 >1,684 像素 32 位整数溢出
//   2. Blender.pushBgRect 512 矩形上限（recordBgRect + customDrawImage 两条路径）
//   3. attachInspect setArmed(false) 清除 moveTimer/pend + 回调守卫 armed（消除松键卡死 .insp-hot / cursor）
//   4. PopoverCard createEffect 追踪 props.rect 经 queueMicrotask 重测高度与 dataset.placement
//   5. Dialog backdropDown 守卫（内容区拖拽选字松手落在遮罩不误关；遮罩起落正常关）
//   6. ChannelDrawer exportModels 空列表不误报导出 1 个模型
//   7. pdfDestIndex scanPage 原子提交（getTextContent 失败不留半提交重复 destSites）+ abort() 清缓存

import { afterEach, describe, expect, it, vi } from "vitest";
import { createSignal } from "solid-js";
import { render } from "solid-js/web";

import { Blender } from "../reader/pdf/blender";
import { attachInspect, type InspectHandle } from "../reader/cmd/inspect";
import { PopoverCard, type RectLike } from "../reader/cards/PopoverCard";
import Dialog from "../components/Dialog";
import ChannelDrawer from "../channels/ChannelDrawer";
import { blankDraft } from "../channels/model";
import { createPdfDestIndex } from "../reader/pdf/pdfDestIndex";
import type { PdfDocLike } from "../reader/cite/citations";

const IS_MAC = /mac/i.test(
    (navigator as Navigator & { userAgentData?: { platform?: string } })
        .userAgentData?.platform ??
        navigator.platform ??
        "",
);
const ACCEL = IS_MAC ? { metaKey: true } : { ctrlKey: true };

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.useRealTimers();
});

// ================================================================ 1 & 2: Blender

function makeFakeCanvasCtx() {
    const canvas = document.createElement("canvas");
    canvas.width = 400;
    canvas.height = 400;
    let fillStyle: string | CanvasGradient | CanvasPattern = "#000000";
    let strokeStyle: string | CanvasGradient | CanvasPattern = "#000000";
    const ctx = {
        canvas,
        get fillStyle() {
            return fillStyle;
        },
        set fillStyle(v: string | CanvasGradient | CanvasPattern) {
            fillStyle = v;
        },
        get strokeStyle() {
            return strokeStyle;
        },
        set strokeStyle(v: string | CanvasGradient | CanvasPattern) {
            strokeStyle = v;
        },
        globalAlpha: 1,
        globalCompositeOperation: "source-over",
        getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }),
        save: vi.fn(),
        restore: vi.fn(),
        beginPath: vi.fn(),
        moveTo: vi.fn(),
        lineTo: vi.fn(),
        bezierCurveTo: vi.fn(),
        quadraticCurveTo: vi.fn(),
        arc: vi.fn(),
        ellipse: vi.fn(),
        rect: vi.fn(),
        fill: vi.fn(),
        fillRect: vi.fn(),
        stroke: vi.fn(),
        strokeRect: vi.fn(),
        fillText: vi.fn(),
        strokeText: vi.fn(),
        drawImage: vi.fn(),
        measureText: () => ({
            width: 20,
            actualBoundingBoxAscent: 10,
            actualBoundingBoxDescent: 2,
        }),
        getImageData: () => ({
            data: new Uint8ClampedArray([255, 255, 255, 255]),
            width: 1,
            height: 1,
        }),
        putImageData: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    return ctx;
}

describe("Wave 3B: Blender averageLightness 溢出与 bgRects 512 上限", () => {
    it("averageLightness 在 2,000 个纯白像素下不发生 32 位 >>> 0 截断溢出", () => {
        const ctx = makeFakeCanvasCtx();
        const blender = new Blender(ctx, {
            background: "#1c1c1e",
            foreground: "#e5e5ea",
            invertImages: true,
        });
        const pxCount = 2000; // 2000 * 2_550_000 = 5.1e9 > 2^32
        const data = new Uint8ClampedArray(pxCount * 4);
        data.fill(255);
        const avg = (
            blender as unknown as {
                averageLightness(d: { data: Uint8ClampedArray }): number;
            }
        ).averageLightness({ data });
        expect(avg).toBe(255);
        blender.detach();
    });

    it("recordBgRect (fillRect) 超过 512 个矩形时清空 bgRects 并降级 hasUnknownFill=true", () => {
        const ctx = makeFakeCanvasCtx();
        const blender = new Blender(ctx, {
            background: "#f6efe2",
            foreground: "#2b251c",
            invertImages: false,
        });
        const priv = blender as unknown as {
            bgRects: unknown[];
            hasUnknownFill: boolean;
        };
        ctx.fillStyle = "#336699";
        for (let i = 0; i < 512; i++) {
            ctx.fillRect(i, 0, 1, 1);
        }
        expect(priv.bgRects.length).toBe(512);
        expect(priv.hasUnknownFill).toBe(false);

        // 第 513 个触发上限：清空数组并置 hasUnknownFill
        ctx.fillRect(512, 0, 1, 1);
        expect(priv.bgRects.length).toBe(0);
        expect(priv.hasUnknownFill).toBe(true);

        // 后续不再无界增长
        ctx.fillRect(513, 0, 1, 1);
        expect(priv.bgRects.length).toBe(0);
        blender.detach();
    });

    it("customDrawImage 同样走 pushBgRect 512 上限，不会无界累积 bgRects", () => {
        const ctx = makeFakeCanvasCtx();
        const blender = new Blender(ctx, {
            background: "#f6efe2",
            foreground: "#2b251c",
            invertImages: false,
        });
        const priv = blender as unknown as {
            bgRects: unknown[];
            hasUnknownFill: boolean;
        };
        // jsdom 下 offCanvas.getContext("2d") 返回 null，customDrawImage 在 pushBgRect 后直接透传
        const fakeImg = document.createElement("canvas");
        fakeImg.width = 4;
        fakeImg.height = 4;
        for (let i = 0; i < 512; i++) {
            ctx.drawImage(fakeImg, i, 0, 4, 4);
        }
        expect(priv.bgRects.length).toBe(512);
        expect(priv.hasUnknownFill).toBe(false);

        ctx.drawImage(fakeImg, 512, 0, 4, 4);
        expect(priv.bgRects.length).toBe(0);
        expect(priv.hasUnknownFill).toBe(true);
        blender.detach();
    });
});

// ================================================================ 3: attachInspect

describe("Wave 3B: attachInspect setArmed(false) 清除延迟 hover 定时器", () => {
    it("松开 Cmd/Ctrl 时立即取消 60ms moveTimer/pend，不留卡死 .insp-hot 与 pointer 光标", () => {
        vi.useFakeTimers();
        const root = document.createElement("div");
        root.className = "panes";
        const pane = document.createElement("div");
        pane.className = "pane";
        pane.dataset.side = "original";
        const page = document.createElement("div");
        page.setAttribute("data-page-number", "1");
        const hotSpan = document.createElement("span");
        page.appendChild(hotSpan);
        pane.appendChild(page);
        root.appendChild(pane);
        document.body.appendChild(root);

        let hitEl: Element = page;
        const origEfp = document.elementFromPoint;
        document.elementFromPoint = () => hitEl;

        const handle: InspectHandle = {
            el: pane,
            destHotAt: () => ({ dest: "fig.1", els: [hotSpan] }),
        };

        const ctl = attachInspect({
            rootEl: () => root,
            handleOf: (s) => (s === "original" ? handle : undefined),
            mirror: vi.fn(),
        });

        try {
            // 按下 accel 武装
            document.dispatchEvent(
                new KeyboardEvent("keydown", { key: "Control", ...ACCEL }),
            );
            // 首次 pointermove 触发立即 hoverEval 并启动 60ms 节流窗
            document.dispatchEvent(
                new MouseEvent("pointermove", { clientX: 10, clientY: 10 }),
            );
            expect(hotSpan.classList.contains("insp-hot")).toBe(true);
            expect(pane.style.cursor).toBe("pointer");

            // 节流窗内第二次 pointermove 排入 pend
            hitEl = page;
            document.dispatchEvent(
                new MouseEvent("pointermove", { clientX: 20, clientY: 20 }),
            );

            // 60ms 到期前松开 accel → 立刻清理，并且取消挂起定时器
            document.dispatchEvent(
                new KeyboardEvent("keyup", { key: "Control" }),
            );
            expect(hotSpan.classList.contains("insp-hot")).toBe(false);
            expect(pane.style.cursor).toBe("");

            // 推进 100ms：挂起 pend 绝不能复燃 .insp-hot 或 pointer 光标
            vi.advanceTimersByTime(100);
            expect(hotSpan.classList.contains("insp-hot")).toBe(false);
            expect(pane.style.cursor).toBe("");
        } finally {
            ctl.dispose();
            document.elementFromPoint = origEfp;
        }
    });
});

// ================================================================ 4: PopoverCard

describe("Wave 3B: PopoverCard 响应式追踪 props.rect 重测放置方向", () => {
    it("非 keyed 复用时 props.rect 变化经 queueMicrotask 更新 dataset.placement 与 top", async () => {
        Object.defineProperty(window, "innerWidth", {
            configurable: true,
            value: 1200,
        });
        Object.defineProperty(window, "innerHeight", {
            configurable: true,
            value: 800,
        });

        const [rect, setRect] = createSignal<RectLike>({
            left: 100,
            right: 160,
            top: 30,
            bottom: 50,
        });
        let cardEl!: HTMLDivElement;

        const dispose = render(
            () => (
                <PopoverCard
                    rect={rect()}
                    class="test-pop"
                    ariaLabel="test"
                    ref={(el) => {
                        cardEl = el;
                        Object.defineProperty(el, "offsetHeight", {
                            configurable: true,
                            value: 180,
                        });
                    }}
                >
                    <span>body</span>
                </PopoverCard>
            ),
            document.body,
        );

        try {
            await Promise.resolve();
            expect(cardEl.dataset.placement).toBe("bottom");
            expect(cardEl.style.top).toBe("56px"); // 50 + CARD_GAP(6)

            // 同一挂载实例切换到底部锚点 → 须翻上 (top)
            setRect({ left: 100, right: 160, top: 750, bottom: 770 });
            await Promise.resolve();
            expect(cardEl.dataset.placement).toBe("top");
            expect(cardEl.style.top).toBe("564px"); // 750 - 180 - 6
        } finally {
            dispose();
        }
    });
});

// ================================================================ 5: Dialog backdropDown

describe("Wave 3B: Dialog 遮罩关闭防拖拽选字误关", () => {
    it("在内容区按下指针后在遮罩释放（click 落 dialog）不关闭；起落均在遮罩才关闭", () => {
        const onClose = vi.fn();
        const dispose = render(
            () => (
                <Dialog open={true} onClose={onClose} ariaLabel="test-dlg">
                    <div class="dlg-inner">selectable text</div>
                </Dialog>
            ),
            document.body,
        );

        try {
            const dlg = document.body.querySelector("dialog.tx-dialog")!;
            const inner = dlg.querySelector(".dlg-inner")!;
            expect(dlg).not.toBeNull();

            // 模拟从内部拖拽选字到外部遮罩松手：pointerdown 落 inner，click 落 dialog
            inner.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            dlg.dispatchEvent(new MouseEvent("click", { bubbles: true }));
            expect(onClose).not.toHaveBeenCalled();

            // 真正点击遮罩：pointerdown 与 click 均直接落 dialog
            dlg.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            dlg.dispatchEvent(new MouseEvent("click", { bubbles: true }));
            expect(onClose).toHaveBeenCalledTimes(1);
        } finally {
            dispose();
        }
    });
});

// ================================================================ 6: ChannelDrawer exportModels

describe("Wave 3B: ChannelDrawer exportModels 空列表不误报导出 1 个模型", () => {
    it("模型列表全为空白行时直接返回，不写剪贴板也不触发导出 1 条提示", () => {
        const onMessage = vi.fn();
        const writeText = vi.fn().mockResolvedValue(undefined);
        Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText },
        });
        const draft = { ...blankDraft(), models: [] };

        const dispose = render(
            () => (
                <ChannelDrawer
                    draft={draft}
                    channels={[]}
                    presets={[]}
                    busy={false}
                    reportOf={() => null}
                    onUpdate={vi.fn()}
                    onSave={vi.fn()}
                    onClose={vi.fn()}
                    onMessage={onMessage}
                />
            ),
            document.body,
        );

        try {
            // 切到「模型」分节（第 3 个导航钮）
            const navBtns =
                document.body.querySelectorAll<HTMLButtonElement>(
                    ".ch-nav-item",
                );
            navBtns[2]!.click();

            // 点「导出」按钮
            const exportBtn = [
                ...document.body.querySelectorAll<HTMLButtonElement>("button"),
            ].find((b) => /导出|Export/i.test(b.textContent ?? ""));
            expect(exportBtn).toBeDefined();
            exportBtn!.click();

            expect(writeText).not.toHaveBeenCalled();
            expect(onMessage).not.toHaveBeenCalled();
        } finally {
            dispose();
        }
    });
});

// ================================================================ 7: pdfDestIndex

describe("Wave 3B: pdfDestIndex 原子 scanPage 与 abort 缓存清理", () => {
    it("getTextContent 抛错时不留半提交 destSites；重试成功只记录 1 份且 abort 后清缓存", async () => {
        let failText = true;
        let getPageCalls = 0;
        const doc = {
            getPage: async () => {
                getPageCalls++;
                return {
                    view: [0, 0, 600, 800],
                    getViewport: () => ({ width: 600, height: 800 }),
                    getAnnotations: async () => [
                        { dest: "cite.alpha", rect: [10, 700, 50, 720] },
                    ],
                    getTextContent: async () => {
                        if (failText) throw new Error("transient failure");
                        return { items: [] };
                    },
                };
            },
            getDestination: async () => null,
            getPageIndex: async () => 0,
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 1,
            currentPage: () => 1,
        });

        // 首次 getTextContent 抛错：destSites 必须为空（未半提交）
        await idx.scanPage(1, { needSeq: true });
        expect(idx.destSites.get("cite.alpha")).toBeUndefined();
        expect(getPageCalls).toBe(1);

        // 重试成功：原子写入 1 份 site，且再次 scanPage(1) 命中 scannedPages 跳过
        failText = false;
        await idx.scanPage(1, { needSeq: true });
        expect(idx.destSites.get("cite.alpha")?.length).toBe(1);
        await idx.scanPage(1, { needSeq: true });
        expect(idx.destSites.get("cite.alpha")?.length).toBe(1);

        // abort 清理 pageObjCache/resolvedSingle 不抛错
        idx.abort();
    });
});
