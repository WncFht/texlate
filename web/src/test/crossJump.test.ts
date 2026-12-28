// @vitest-environment jsdom
// Track 2 跨栏句级对位回归测试：
//   - DOM↔DOM 统一 DP alignBeads（含锚点）
//   - 单栏自动分栏 ensureDstVisible + navController skipAutoJump / 双 rAF 防竞态
//   - SyncEngine.holdAfterJump 防跳后 1px 回弹
//   - 持久化 .sa-active 生命周期（双侧落点 / 闪示后留存 / 再次点击替换 / Esc 清空 / 空白点击清空）
//   - 暗色纸面 CSS 完整覆写校验

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal, untrack } from "solid-js";
import { SentAlignSession } from "../reader/align/sentAlign";
import { EscStack } from "../reader/cmd/keymap";
import type { DocId, Pos } from "../reader/logic/alignment";
import { SyncEngine, type PageGeom, type PaneLike } from "../reader/logic/sync";
import { createNavController } from "../reader/state/navController";
import type { ReaderStore } from "../reader/state/readerStore";
import type { Mode } from "../reader/chrome/Toolbar";

const tick = (ms = 10): Promise<void> => new Promise((r) => setTimeout(r, ms));

const paneBody = (inner: string): HTMLElement => {
    const b = document.createElement("div");
    b.className = "pane-body";
    b.innerHTML = inner;
    document.body.appendChild(b);
    return b;
};

beforeEach(() => {
    document.body.innerHTML = "";
});

afterEach(() => {
    vi.restoreAllMocks();
});

// ================================================================ 1. 统一 DP alignBeads

describe("统一 DP alignBeads 句级对位（跨 DOM & PDF）", () => {
    it("DOM↔DOM 传入 extractSentAnchors：Fig. 2 / 图 2 锚点纠偏长度波动", async () => {
        // 刻意制造长度不对称但带有强编号锚点（Fig. 2 / [7]）的三句段落
        const en = paneBody(
            `<div data-chunk="c0"><p>` +
                `Short intro. ` +
                `As illustrated in Fig. 2 and [7], our model converges quickly. ` +
                `Final remark.` +
                `</p></div>`,
        );
        const zh = paneBody(
            `<div data-chunk="c0"><p>` +
                `这是一段相对展开较长的中文引言背景介绍内容。` +
                `如图 2 与 [7] 所示收敛。` +
                `结论。` +
                `</p></div>`,
        );
        const s = new SentAlignSession();
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);
        const enAnchor = en.querySelector('[data-sid="c0.1"]')!;
        const zhAnchor = zh.querySelector('[data-sid="c0.1"]')!;
        expect(enAnchor.getAttribute("data-bead")).toBeTruthy();
        expect(zhAnchor.getAttribute("data-bead")).toBe(
            enAnchor.getAttribute("data-bead"),
        );
        s.destroy();
    });
});

// ================================================================ 2. 单栏自动分栏与双 rAF

describe("单栏自动分栏与 navController planModeChange 防竞态", () => {
    it("ensureDstVisible 异步分栏：等待布局完成后再执行跳转，且快速二次点击取消陈旧跳转", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First one. Second two.</p></div>`,
        );
        const zh = paneBody(`<div data-chunk="c0"><p>甲一。乙二。</p></div>`);
        const resolvers: (() => void)[] = [];
        const ensureDstVisible = vi.fn(
            () =>
                new Promise<void>((resolve) => {
                    resolvers.push(resolve);
                }),
        );
        const land = vi.fn();
        const s = new SentAlignSession({
            ensureDstVisible,
            anim: { land },
        });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        // 连续点第一句与第二句，均在分栏布局等待中
        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(ensureDstVisible).toHaveBeenCalledWith("zh");
        expect(land).not.toHaveBeenCalled();

        en.querySelector('[data-sid="c0.1"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        // 第一个 resolve 已被第二次点击的 jumpGen 取消
        resolvers[0]!();
        await tick();
        expect(land).not.toHaveBeenCalled();

        // 第二个 resolve 落地 c0.1
        resolvers[1]!();
        await tick();
        expect(land).toHaveBeenCalledTimes(1);
        const landedEls = land.mock.calls[0]![1] as Element[];
        expect(landedEls[0]!.getAttribute("data-sid")).toBe("c0.1");
        s.destroy();
    });

    it("同步点击立即递增 jumpGen，取消仍在飞行的异步 ensureDstVisible 跳转", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First one. Second two.</p></div>`,
        );
        const zh = paneBody(`<div data-chunk="c0"><p>甲一。乙二。</p></div>`);
        let resolveFirst!: () => void;
        let callCount = 0;
        const ensureDstVisible = vi.fn(() => {
            callCount++;
            if (callCount === 1) {
                return new Promise<void>((r) => {
                    resolveFirst = r;
                });
            }
            // 第二次点击目标侧已可见，同步返回 undefined
            return undefined;
        });
        const land = vi.fn();
        const s = new SentAlignSession({
            ensureDstVisible,
            anim: { land },
        });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        // 1) 第一次点击触发异步分栏等待
        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(land).not.toHaveBeenCalled();

        // 2) 第二次点击同步落地 c0.1
        en.querySelector('[data-sid="c0.1"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(land).toHaveBeenCalledTimes(1);
        expect(
            (land.mock.calls[0]![1] as Element[])[0]!.getAttribute("data-sid"),
        ).toBe("c0.1");

        // 3) 第一次异步 Promise 晚到结算，不得覆盖 c0.1
        resolveFirst();
        await tick();
        expect(land).toHaveBeenCalledTimes(1);
        expect(
            zh
                .querySelector('[data-sid="c0.1"]')!
                .classList.contains("sa-active"),
        ).toBe(true);
        expect(
            zh
                .querySelector('[data-sid="c0.0"]')!
                .classList.contains("sa-active"),
        ).toBe(false);
        s.destroy();
    });

    it("navController planModeChange：skipAutoJump 跳过自动跳转，常规切换等待双 rAF 后跳转，gotoPage 解除跳后挂起", () => {
        const rafQueue: FrameRequestCallback[] = [];
        vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
            rafQueue.push(cb);
            return rafQueue.length;
        });
        vi.stubGlobal("cancelAnimationFrame", vi.fn());

        let dispose!: () => void;
        try {
            const ctx = createRoot((d) => {
                dispose = d;
                const [mode, setMode] = createSignal<Mode>("original");
                const [active, setActive] = createSignal<DocId>("original");
                const [syncing, setSyncing] = createSignal(true);
                const [zoom, setZoom] = createSignal("page-width");
                const [swapped] = createSignal(false);
                const jumpOriginal = vi.fn();
                const jumpTranslated = vi.fn();

                const makeHandle = (
                    side: DocId,
                    jump: ReturnType<typeof vi.fn>,
                ) => {
                    const el = document.createElement("div");
                    Object.defineProperty(el, "clientHeight", { value: 600 });
                    return {
                        side,
                        el,
                        pages: (): PageGeom[] => [
                            { page: 1, top: 0, height: 1000 },
                        ],
                        capture: () => ({ page: 1, fraction: 0.2 }),
                        jump,
                        gotoPage: vi.fn(),
                        scrollTopFor: () => 0,
                    };
                };
                const origH = makeHandle("original", jumpOriginal);
                const transH = makeHandle("translated", jumpTranslated);

                const fakeStore = {
                    taskId: () => "t1",
                    task: () => null,
                    info: () => null,
                    dual: () => null,
                    mode,
                    setMode,
                    active,
                    setActive,
                    syncing,
                    setSyncing,
                    zoom,
                    setZoom,
                    swapped,
                    view: () => "pdf" as const,
                    seqposMap: () => null,
                    pageCounts: () => ({ original: 5, translated: 5 }),
                    handles: () => ({ original: origH, translated: transH }),
                    mapper: () => (pos: Pos) => pos,
                    paneVisible: (side: DocId) =>
                        mode() === "split" || mode() === side,
                } as unknown as ReaderStore;

                const nav = createNavController(fakeStore);
                return { nav, mode, setMode, origH, jumpTranslated };
            });

            // 1) skipAutoJump: true → 切双栏前即激活 navMuteUntil、建引擎后 holdAfterJump 且不排 modeJumpRaf
            ctx.nav.planModeChange("split", { skipAutoJump: true });
            expect(untrack(ctx.mode)).toBe("split");
            expect(ctx.nav.navMuteUntil()).toBeGreaterThan(performance.now());
            expect(rafQueue).toHaveLength(0);
            expect(ctx.jumpTranslated).not.toHaveBeenCalled();

            // 2) gotoPage 调用 releaseJumpHold，使引擎立刻解除跳后挂起
            const eng = ctx.nav.engine();
            expect(eng).not.toBeNull();
            const releaseSpy = vi.spyOn(eng!, "releaseJumpHold");
            ctx.nav.gotoPage(3);
            expect(releaseSpy).toHaveBeenCalledTimes(1);
            expect(ctx.origH.gotoPage).toHaveBeenCalledWith(3);

            // 3) 切回单栏，再测常规切双栏（translated 曾隐藏 → 双 rAF 后才 jump）
            ctx.setMode("original");
            ctx.nav.planModeChange("split");
            expect(untrack(ctx.mode)).toBe("split");
            expect(rafQueue).toHaveLength(1);
            // 第一帧 rAF：仅排第二帧，尚未 jump（留给 ResizeObserver reapplyFit）
            rafQueue.shift()!(16);
            expect(ctx.jumpTranslated).not.toHaveBeenCalled();
            expect(rafQueue).toHaveLength(1);
            // 第二帧 rAF：执行 jump
            rafQueue.shift()!(32);
            expect(ctx.jumpTranslated).toHaveBeenCalledTimes(1);
        } finally {
            dispose?.();
            vi.unstubAllGlobals();
        }
    });
});

// ================================================================ 3. holdAfterJump 与持久化高亮

describe("holdAfterJump 与持久化高亮", () => {
    it("onJumpSettled → SyncEngine.holdAfterJump：跳后 1px 残余滚动绝不反向拉回源栏，用户 wheel 后恢复同步", async () => {
        const makePane = (side: DocId, scrollTop: number): PaneLike => {
            const el = document.createElement("div");
            Object.defineProperty(el, "clientHeight", { value: 500 });
            el.scrollTop = scrollTop;
            document.body.appendChild(el);
            return {
                side,
                el,
                pages: () => [{ page: 1, top: 0, height: 2000 }],
            };
        };
        const paneA = makePane("original", 100);
        const paneB = makePane("translated", 800);
        const engine = new SyncEngine(paneA, paneB, (pos) => pos);

        const en = paneBody(`<div data-chunk="c0"><p>One. Two.</p></div>`);
        const zh = paneBody(`<div data-chunk="c0"><p>一。二。</p></div>`);
        const s = new SentAlignSession({
            onJumpSettled: () => engine.holdAfterJump(),
        });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );

        // 模拟目标栏跳后 1px 布局抖动触发 scroll → 不得把 paneA 拉到 paneB 的 801
        paneB.el.scrollTop = 801;
        paneB.el.dispatchEvent(new Event("scroll"));
        await tick(30);
        expect(paneA.el.scrollTop).toBe(100);

        // 用户主动滚动（wheel）解除 holdAfterJump：预捕获滚动前视差，首帧平滑跟滚（零 800px 猛拉）
        paneB.el.dispatchEvent(new Event("wheel"));
        paneB.el.scrollTop = 900;
        paneB.el.dispatchEvent(new Event("scroll"));
        await tick(30);
        const afterFirstScroll = paneA.el.scrollTop;
        expect(afterFirstScroll).toBeGreaterThan(100);
        expect(afterFirstScroll).toBeLessThan(900);

        // 继续滚动向 paneB 收敛，releaseJumpHold 后立即贴合目标位置
        paneB.el.scrollTop = 1800;
        paneB.el.dispatchEvent(new Event("scroll"));
        await tick(30);
        expect(paneA.el.scrollTop).toBeGreaterThan(afterFirstScroll);
        expect(Math.abs(paneA.el.scrollTop - 1800)).toBeLessThan(80);

        engine.releaseJumpHold();
        paneB.el.scrollTop = 1500;
        paneB.el.dispatchEvent(new Event("scroll"));
        await tick(30);
        expect(paneA.el.scrollTop).toBe(1500);

        engine.dispose();
        s.destroy();
    });
});

// ================================================================ 4. sa-active 与交互守卫

describe("持久化 .sa-active 生命周期、拖拽/修饰键守卫与暗色纸面样式", () => {
    it(".sa-active：跳后双侧持久留存（sa-flash 结束后仍在），下次点击替换，Esc/空白点击清空", async () => {
        const en = paneBody(
            `<div data-chunk="c0"><p>First. Second.</p></div><div class="empty-gap"></div>`,
        );
        const zh = paneBody(`<div data-chunk="c0"><p>一。二。</p></div>`);
        const s = new SentAlignSession({ flashMs: 20 });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        const en0 = en.querySelector('[data-sid="c0.0"]')!;
        const en1 = en.querySelector('[data-sid="c0.1"]')!;
        const zh0 = zh.querySelector('[data-sid="c0.0"]')!;
        const zh1 = zh.querySelector('[data-sid="c0.1"]')!;

        // 1) 点击第一句 → 双侧 sa-active，且 sa-flash 过期后 sa-active 仍存
        en0.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(en0.classList.contains("sa-active")).toBe(true);
        expect(zh0.classList.contains("sa-active")).toBe(true);
        expect(zh0.classList.contains("sa-flash")).toBe(true);
        await tick(40);
        expect(zh0.classList.contains("sa-flash")).toBe(false);
        expect(en0.classList.contains("sa-active")).toBe(true);
        expect(zh0.classList.contains("sa-active")).toBe(true);

        // 2) 点击第二句 → 旧 pair 清空，新 pair 激活
        en1.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(en0.classList.contains("sa-active")).toBe(false);
        expect(zh0.classList.contains("sa-active")).toBe(false);
        expect(en1.classList.contains("sa-active")).toBe(true);
        expect(zh1.classList.contains("sa-active")).toBe(true);

        // 3) 按 Escape → 全部清空
        document.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(document.querySelectorAll(".sa-active")).toHaveLength(0);

        // 4) 再次激活后点击空白背景 → 清空
        en0.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(document.querySelectorAll(".sa-active")).toHaveLength(2);
        en.querySelector(".empty-gap")!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(document.querySelectorAll(".sa-active")).toHaveLength(0);
        s.destroy();
    });

    it("统一 EscStack：handleEsc=false 时由 EscStack 以最低优先级（sent）收口，不与上层浮层双塌", async () => {
        const en = paneBody(`<div data-chunk="c0"><p>One. Two.</p></div>`);
        const zh = paneBody(`<div data-chunk="c0"><p>一。二。</p></div>`);
        const s = new SentAlignSession({ handleEsc: false });
        await s.mountSide("en", en);
        await s.mountSide("zh", zh);

        const stack = new EscStack();
        let citeOpen = true;
        let selOpen = true;
        stack.bind("cite", {
            isOpen: () => citeOpen,
            close: () => {
                citeOpen = false;
            },
        });
        stack.bind("sel", {
            isOpen: () => selOpen,
            close: () => {
                selOpen = false;
            },
        });
        stack.bind("sent", {
            isOpen: () => s.hasActive(),
            close: () => s.clearActive(),
        });

        en.querySelector('[data-sid="c0.0"]')!.dispatchEvent(
            new MouseEvent("click", { bubbles: true }),
        );
        expect(s.hasActive()).toBe(true);

        // 直接派发裸 document Escape：handleEsc=false 不应私自清空
        document.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(s.hasActive()).toBe(true);

        // EscStack 按 cite > sel > sent 逐层塌陷，sent 优先级最低
        expect(stack.collapseTop()?.layer).toBe("cite");
        expect(s.hasActive()).toBe(true);
        expect(stack.collapseTop()?.layer).toBe("sel");
        expect(s.hasActive()).toBe(true);
        expect(stack.collapseTop()?.layer).toBe("sent");
        expect(s.hasActive()).toBe(false);
        expect(document.querySelectorAll(".sa-active")).toHaveLength(0);
        s.destroy();
    });

    it("sentalign.css 使用语义令牌驱动亮/暗纸面、无硬编码色值与 .sa-wipe，折行无外描边且保留 reduced-motion", () => {
        const css = readFileSync(
            resolve(__dirname, "../styles/sentalign.css"),
            "utf8",
        );
        expect(css).not.toContain(".sa-wipe");
        expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
        expect(css).not.toContain("0 0 0 1px");
        expect(css).toContain("--sa-accent: var(--cinnabar);");
        expect(css).toContain("--sa-peer: var(--ochre);");
        expect(css).toContain('[data-page-theme="light"]');
        expect(css).toContain('[data-page-theme="dark"]');
        expect(css).toContain("prefers-reduced-motion: reduce");
        const flashBlock =
            /@keyframes sa-flash\s*\{[\s\S]*?\n\}/.exec(css)?.[0] ?? "";
        expect(flashBlock).toContain("26%");
        expect(flashBlock).not.toContain("100%");
    });
});
