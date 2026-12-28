// @vitest-environment jsdom
// Track W2 阅读器修复回归测试：覆盖 PDF 右键容差、PopoverCard Portal 与关闭、
// usages.css / reader.css 规范、PDF 缩放恢复、bindMenuDismiss 双塌防护、
// stats/share 互斥与隐藏栏 EscStack 过滤、同任务 ?seq=/?from= 响应式、
// retranslate 重载位置保留、FindBar Enter/防抖竞态、SentAlign 公式点击跳过。

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";
import fs from "node:fs";
import path from "node:path";

import CiteCard from "../reader/cards/CiteCard";
import UsagesCard from "../reader/cards/UsagesCard";
import { bindMenuDismiss } from "../components/menuNav";
import { FindBar, type EventBusLike } from "../reader/panes/PdfChrome";
import { createPdfInspect } from "../reader/pdf/pdfAnchors";
import { usePdfCards } from "../reader/pdf/pdfCards";
import type { PdfDestIndex } from "../reader/pdf/pdfDestIndex";
import type { PdfSession } from "../reader/pdf/pdfSession";
import { createReaderStore } from "../reader/state/readerStore";
import { resetRouterForTest } from "../router";
import { createNavController } from "../reader/state/navController";
import { createCommandBus } from "../reader/state/commandBus";
import { SentAlignSession } from "../reader/align/sentAlign";
import { api, type ReaderInfo } from "../api/client";
import { taskStore } from "../stores/tasks";
import { snap } from "./fakes";

const ROOT = path.resolve(__dirname, "..");

afterEach(() => {
    document.body.innerHTML = "";
    sessionStorage.clear();
    window.history.replaceState(null, "", "#/");
    vi.restoreAllMocks();
    vi.useRealTimers();
});

describe("W2 P0: PopoverCard Portal 脱壳与 CiteCard 外部点击/滚动关闭", () => {
    it("CiteCard 与 UsagesCard 通过 Portal 挂载到 document.body 逃离 .pane-body 层叠上下文", () => {
        const host = document.createElement("div");
        host.className = "pane-body";
        document.body.appendChild(host);
        const onClose = vi.fn();

        const dispose = render(
            () => [
                CiteCard({
                    rect: { left: 10, right: 50, top: 10, bottom: 30 },
                    onClose,
                    get children() {
                        const s = document.createElement("span");
                        s.textContent = "cite";
                        return s;
                    },
                }),
                UsagesCard({
                    rect: { left: 10, right: 50, top: 60, bottom: 80 },
                    entry: {
                        target: {
                            kind: "figure",
                            el: document.createElement("div"),
                            id: "fig.1",
                            label: "Fig. 1",
                        },
                        sites: [],
                    },
                    onJump: () => undefined,
                    onJumpTarget: () => undefined,
                }),
            ],
            host,
        );

        try {
            const citeEl = document.body.querySelector(".cite-card")!;
            const usageEl = document.body.querySelector(".usage-card")!;
            expect(citeEl).toBeTruthy();
            expect(usageEl).toBeTruthy();
            // SolidJS Portal 会在 document.body 下创建一层容器包裹弹层，完全脱离 .pane-body
            expect(citeEl.parentElement?.parentElement).toBe(document.body);
            expect(usageEl.parentElement?.parentElement).toBe(document.body);
            expect(host.contains(citeEl)).toBe(false);
            expect(host.contains(usageEl)).toBe(false);

            // 卡内点击/滚动不关闭
            citeEl.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            citeEl.dispatchEvent(new Event("scroll", { bubbles: false }));
            expect(onClose).not.toHaveBeenCalled();

            // 卡外 pointerdown 关闭
            host.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(onClose).toHaveBeenCalledTimes(1);

            // 外部容器滚动关闭
            host.dispatchEvent(new Event("scroll", { bubbles: false }));
            expect(onClose).toHaveBeenCalledTimes(2);
        } finally {
            dispose();
        }
    });
});

describe("W2 P0: PDF 右键紧容差，不劫持正文段落右键菜单", () => {
    it("文本层与浮动体右键均传入收紧 tol 与 maxDx，正文未命中时放行", async () => {
        const container = document.createElement("div");
        const textSpan = document.createElement("span");
        textSpan.textContent = "normal body paragraph";
        const textLayer = document.createElement("div");
        textLayer.className = "textLayer";
        textLayer.appendChild(textSpan);
        const canvas = document.createElement("canvas");
        container.append(textLayer, canvas);
        document.body.appendChild(container);

        const destAtPoint = vi.fn().mockReturnValue(null);
        const fakeSession = {
            viewer: { container },
            loaded: () => true,
            eventBus: { on: vi.fn(), off: vi.fn() },
        } as unknown as PdfSession;
        const fakeDestIndex = {
            destNames: new Set<string>(),
            destSites: new Map(),
            destPoint: new Map(),
            ensureAllPages: async () => undefined,
        } as unknown as PdfDestIndex;

        await createRoot(async (dispose) => {
            usePdfCards({
                session: () => fakeSession,
                paneEl: () => container,
                pdfDoc: () => null,
                destIndex: fakeDestIndex,
                pageDiv: () => undefined,
                citeIndex: () => undefined,
                citeMeta: () => undefined,
                destAtPoint,
            });
            // 等待 createEffect 挂载 contextmenu 监听
            await Promise.resolve();

            // 文本层右键
            const evText = new MouseEvent("contextmenu", {
                bubbles: true,
                cancelable: true,
                clientX: 120,
                clientY: 300,
            });
            textSpan.dispatchEvent(evText);
            expect(evText.defaultPrevented).toBe(false);
            expect(destAtPoint).toHaveBeenCalledWith(120, 300, 0.02, {
                maxDx: 0.45,
            });
            expect(destAtPoint).toHaveBeenCalledWith(120, 300, 0.045, {
                kinds: expect.any(Set),
                maxDx: 0.45,
            });

            destAtPoint.mockClear();
            // 非文本层（浮动体/空白区）右键
            const evFloat = new MouseEvent("contextmenu", {
                bubbles: true,
                cancelable: true,
                clientX: 200,
                clientY: 400,
            });
            canvas.dispatchEvent(evFloat);
            expect(evFloat.defaultPrevented).toBe(false);
            expect(destAtPoint).toHaveBeenCalledWith(200, 400, 0.06, {
                kinds: expect.any(Set),
                maxDx: 0.45,
            });
            dispose();
        });
    });

    it("双栏 PDF 右键 A 栏正文不会被 B 栏邻近高度的锚点劫持", async () => {
        const container = document.createElement("div");
        const page = document.createElement("div");
        page.setAttribute("data-page-number", "1");
        page.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                width: 1000,
                height: 1000,
                right: 1000,
                bottom: 1000,
            }) as DOMRect;
        const textLayer = document.createElement("div");
        textLayer.className = "textLayer";
        const spanA = document.createElement("span");
        spanA.textContent = "Column A body paragraph";
        textLayer.appendChild(spanA);
        page.appendChild(textLayer);
        container.appendChild(page);
        document.body.appendChild(container);

        const origElemFromPoint = document.elementFromPoint;
        document.elementFromPoint = () => spanA;
        try {
            const destIndex = {
                destNames: new Set(["section.2", "figure.1"]),
                destSites: new Map(),
                destPos: new Map([
                    [
                        1,
                        [
                            { name: "section.2", frac: 0.3, fx: 0.72 },
                            { name: "figure.1", frac: 0.31, fx: 0.75 },
                        ],
                    ],
                ]),
                ensureAllDestPoints: async () => undefined,
            } as unknown as PdfDestIndex;
            const inspect = createPdfInspect({
                container: () => container,
                destIndex,
                pageDiv: () => page,
                openCard: vi.fn(),
                openUsagesFor: vi.fn().mockReturnValue(true),
            });
            const fakeSession = {
                viewer: { container },
                loaded: () => true,
                eventBus: { on: vi.fn(), off: vi.fn() },
            } as unknown as PdfSession;

            await createRoot(async (dispose) => {
                usePdfCards({
                    session: () => fakeSession,
                    paneEl: () => container,
                    pdfDoc: () => null,
                    destIndex,
                    pageDiv: () => page,
                    citeIndex: () => undefined,
                    citeMeta: () => undefined,
                    destAtPoint: inspect.destAtPoint,
                });
                await Promise.resolve();

                // 右键点击 A 栏 (fx=0.15, fy=0.30)，B 栏 (fx=0.72/0.75) 存在同高锚点
                const ev = new MouseEvent("contextmenu", {
                    bubbles: true,
                    cancelable: true,
                    clientX: 150,
                    clientY: 300,
                });
                spanA.dispatchEvent(ev);
                expect(ev.defaultPrevented).toBe(false);
                dispose();
            });
        } finally {
            document.elementFromPoint = origElemFromPoint;
        }
    });
});

describe("W2 P0/P1: CSS 主题 token 与移动端分栏条", () => {
    it("usages.css 不含未定义暗色变量或硬编码纯白边框", () => {
        const css = fs.readFileSync(
            path.join(ROOT, "styles/usages.css"),
            "utf8",
        );
        expect(css).not.toContain("--card-bg");
        expect(css).not.toContain("--fg");
        expect(css).not.toContain("--accent");
        expect(css).not.toContain("rgba(255, 255, 255");
        expect(css).toContain("var(--panel)");
        expect(css).toContain("var(--ink)");
        expect(css).toContain("var(--cinnabar-deep)");
    });

    it("reader.css 在 <=640px 媒体查询下隐藏 .pane-divider", () => {
        const css = fs.readFileSync(
            path.join(ROOT, "styles/reader.css"),
            "utf8",
        );
        const mediaIdx = css.indexOf("@media (max-width: 640px)");
        expect(mediaIdx).toBeGreaterThan(-1);
        const tail = css.slice(mediaIdx);
        expect(tail).toMatch(/\.pane-divider\s*\{[^}]*display:\s*none/);
    });
});

describe("W2 P1: bindMenuDismiss handleEscape 与 stopImmediatePropagation", () => {
    it("handleEscape: false 时忽略 Escape，交给统一 EscStack 处理", () => {
        const wrap = document.createElement("div");
        const trigger = document.createElement("button");
        document.body.append(wrap, trigger);
        const close = vi.fn();
        const laterListener = vi.fn();
        document.addEventListener("keydown", laterListener);

        createRoot((dispose) => {
            const [open] = createSignal(true);
            bindMenuDismiss({
                open,
                close,
                wrap: () => wrap,
                trigger: () => trigger,
                handleEscape: false,
            });
            document.dispatchEvent(
                new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
            );
            expect(close).not.toHaveBeenCalled();
            expect(laterListener).toHaveBeenCalledTimes(1);
            dispose();
        });
        document.removeEventListener("keydown", laterListener);
    });

    it("默认 handleEscape: true 走捕获阶段，先于更早注册的冒泡 EscStack 拦截并防止双塌", async () => {
        const wrap = document.createElement("div");
        const trigger = document.createElement("button");
        const select = document.createElement("select");
        wrap.appendChild(select);
        document.body.append(wrap, trigger);
        const close = vi.fn();
        const escStackSpy = vi.fn();
        // 模拟真实挂载顺序：ReaderShell/keymap 的冒泡 EscStack 监听先于菜单打开注册
        document.addEventListener("keydown", escStackSpy);

        try {
            await createRoot(async (dispose) => {
                const [open] = createSignal(true);
                bindMenuDismiss({
                    open,
                    close,
                    wrap: () => wrap,
                    trigger: () => trigger,
                });
                await Promise.resolve();

                // 原生 <select> 内按 Escape 不应劫持下拉关闭
                select.dispatchEvent(
                    new KeyboardEvent("keydown", {
                        key: "Escape",
                        bubbles: true,
                    }),
                );
                expect(close).not.toHaveBeenCalled();

                // 普通 Escape 捕获阶段收菜单并阻止冒泡到更早注册的 EscStack
                escStackSpy.mockClear();
                trigger.dispatchEvent(
                    new KeyboardEvent("keydown", {
                        key: "Escape",
                        bubbles: true,
                    }),
                );
                expect(close).toHaveBeenCalledTimes(1);
                expect(escStackSpy).not.toHaveBeenCalled();
                dispose();
            });
        } finally {
            document.removeEventListener("keydown", escStackSpy);
        }
    });
});

describe("W2 P1: commandBus stats/share 互斥与隐藏栏 EscStack 过滤", () => {
    it("打开 statsOpen 自动关闭 shareOpen，隐藏栏浮层不阻塞 EscStack/barSuppressed", () => {
        const fakePane = (side: "original" | "translated", open: boolean) => ({
            side,
            el: document.createElement("div"),
            pages: () => [],
            gotoPage: vi.fn(),
            capture: () => ({ page: 1, fraction: 0 }),
            jump: vi.fn(),
            scrollTopFor: () => 0,
            openFind: vi.fn(),
            escOpen: (l: string) => open && l === "find",
            escClose: vi.fn(),
        });

        createRoot((dispose) => {
            const store = createReaderStore({
                taskId: () => "t_cmd",
            });
            store.setMode("translated");
            const hiddenOrig = fakePane("original", true);
            const visTrans = fakePane("translated", false);
            store.setHandles({
                original: hiddenOrig as never,
                translated: visTrans as never,
            });

            const nav = createNavController(store);
            const cmd = createCommandBus(store, nav, {
                panesEl: () => undefined,
                liveEl: () => undefined,
                shareBtnEl: () => undefined,
                statsBtnEl: () => undefined,
            });

            // 互斥验证
            cmd.setShareOpen(true);
            expect(cmd.shareOpen()).toBe(true);
            expect(cmd.statsOpen()).toBe(false);
            cmd.setStatsOpen(true);
            expect(cmd.statsOpen()).toBe(true);
            expect(cmd.shareOpen()).toBe(false);
            cmd.setStatsOpen(false);

            // 隐藏侧 original 的 find 浮层不得泄漏进 EscStack
            expect(cmd.escStack.isOpen("find")).toBe(false);
            expect(cmd.barSuppressed()).toBe(false);

            // 切回 split 后重新可见
            store.setMode("split");
            expect(cmd.escStack.isOpen("find")).toBe(true);

            // 切回 translated 时自动关闭隐藏侧 original 的浮层
            nav.planModeChange("translated");
            expect(hiddenOrig.escClose).toHaveBeenCalledWith("find");
            dispose();
        });
    });
});

describe("W2 P1: navController 同任务 ?seq= / ?from= 响应式与 returnToSrc", () => {
    it("hashchange 动态更新 fromTask 并在同任务切换 ?seq=N 时立即跳转已挂载窗格", async () => {
        window.history.replaceState(null, "", "#/reader/t_nav?from=t_src");
        resetRouterForTest();
        const jump = vi.fn();
        const handle = {
            side: "translated" as const,
            el: document.createElement("div"),
            pages: () => [],
            gotoPage: vi.fn(),
            capture: () => ({ page: 1, fraction: 0 }),
            jump,
            scrollTopFor: () => 0,
            openFind: vi.fn(),
        };

        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_nav", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
        } as ReaderInfo);
        vi.spyOn(api, "files").mockResolvedValue({
            artifacts: {},
        });
        vi.stubGlobal(
            "fetch",
            vi.fn().mockResolvedValue({
                ok: true,
                json: async () => ({
                    chunks: [
                        { seq: 1, en: "a", zh: "甲" },
                        { seq: 2, en: "b", zh: "乙" },
                    ],
                }),
            }),
        );

        await createRoot(async (dispose) => {
            const store = createReaderStore({
                taskId: () => "t_nav",
            });
            store.setHandles({ translated: handle as never });
            const nav = createNavController(store);
            // 等待 onMount boot -> loadReader 完成，避免并发 loadEpoch 互相取消
            await new Promise((r) => setTimeout(r, 20));
            expect(store.view()).toBe("html");
            expect(store.dual()?.chunks).toHaveLength(2);
            expect(nav.fromTask()).toBe("t_src");

            window.history.replaceState(null, "", "#/reader/t_nav?seq=2");
            window.dispatchEvent(new Event("hashchange"));
            expect(nav.fromTask()).toBeNull();
            expect(jump).toHaveBeenCalledWith({ page: 2, fraction: 0 });

            // returnToSrc 使用 replaceState 回到来源任务
            window.history.replaceState(
                null,
                "",
                "#/reader/t_nav?from=t_origin",
            );
            window.dispatchEvent(new Event("hashchange"));
            expect(nav.fromTask()).toBe("t_origin");
            const replaceSpy = vi.spyOn(window.history, "replaceState");
            nav.returnToSrc();
            expect(replaceSpy).toHaveBeenCalledWith(
                { texlateIdx: 0 },
                "",
                "#/reader/t_origin",
            );
            dispose();
        });
        vi.unstubAllGlobals();
    });
});

describe("W2 P1: readerStore preserveReading 版本变更保留滚动位 + readerGone 止损", () => {
    it("preserveReading 重载且文档版本变化时快照各侧位置并可供 paneReady 消费", async () => {
        const info1: ReaderInfo = {
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {
                translated: { version: "v1", pages: 10, url: "/z1.pdf" },
            },
        };
        const info2: ReaderInfo = {
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {
                translated: { version: "v2", pages: 10, url: "/z2.pdf" },
            },
        };
        const readerSpy = vi
            .spyOn(api, "reader")
            .mockResolvedValueOnce(info1)
            .mockResolvedValueOnce(info2);
        vi.spyOn(api, "files").mockResolvedValue({
            artifacts: {},
        });
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_keep", { status: "done", published_rev: 1 }),
        );
        vi.stubGlobal(
            "fetch",
            vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) }),
        );

        await createRoot(async (dispose) => {
            const store = createReaderStore({
                taskId: () => "t_keep",
            });
            // 等待首次 boot 完成，避免与手动 preserveReading 重载竞态
            await new Promise((r) => setTimeout(r, 20));
            expect(readerSpy).toHaveBeenCalledTimes(1);

            const scrollEl = document.createElement("div");
            Object.defineProperty(scrollEl, "scrollTop", {
                configurable: true,
                value: 600,
            });
            store.setHandles({
                translated: {
                    side: "translated",
                    el: scrollEl,
                    pages: () => [
                        { page: 1, top: 0, height: 500 },
                        { page: 2, top: 500, height: 500 },
                    ],
                    gotoPage: vi.fn(),
                    capture: () => ({ page: 2, fraction: 0.2 }),
                    jump: vi.fn(),
                    scrollTopFor: () => 600,
                    openFind: vi.fn(),
                } as never,
            });

            await store.loadReader({
                preserveReading: true,
                skipSnapshot: true,
            });
            expect(readerSpy).toHaveBeenCalledTimes(2);
            expect(store.consumePendingRestorePos("translated")).toMatchObject({
                page: 2,
                fraction: 0.2,
            });
            expect(store.consumePendingRestorePos("translated")).toBeNull();
            // 清理 taskStore 状态避免污染其他用例
            taskStore.upsert(snap("t_keep", { status: "done" }));
            dispose();
        });
        vi.unstubAllGlobals();
    });
});

describe("W2 P1: FindBar Enter 取消待决防抖 & SentAlign 公式点击跳过", () => {
    it("输入后 250ms 内按 Enter 派发 again 并取消防抖新查询", async () => {
        vi.useFakeTimers();
        const bus = { dispatch: vi.fn(), on: vi.fn(), off: vi.fn() };
        const dispose = render(
            () =>
                FindBar({
                    eventBus: () => bus as unknown as EventBusLike,
                    open: true,
                    onClose: vi.fn(),
                }),
            document.body,
        );
        try {
            const input =
                document.body.querySelector<HTMLInputElement>(".fb-input")!;
            input.value = "transformer";
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.dispatchEvent(
                new KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
            );
            expect(bus.dispatch).toHaveBeenCalledTimes(1);
            expect(bus.dispatch.mock.calls[0][1]).toMatchObject({
                type: "again",
                query: "transformer",
            });
            await vi.advanceTimersByTimeAsync(500);
            // 防抖计时器已被清理，不再二次派发重置查询
            expect(bus.dispatch).toHaveBeenCalledTimes(1);
        } finally {
            dispose();
        }
    });

    it("SentAlign 点击 .katex / math / mjx-container 内公式不触发对栏跳转", async () => {
        const mkBody = (side: "en" | "zh") => {
            const scroller = document.createElement("div");
            const body = document.createElement("div");
            body.innerHTML = `<section data-chunk="0"><span class="${side === "en" ? "ens" : "zhs"}" data-sid="0" data-bead="b0">Hello <span class="katex"><span class="mord">x</span></span> <math><mi>y</mi></math> <mjx-container><span>z</span></mjx-container> world</span></section>`;
            scroller.appendChild(body);
            document.body.appendChild(scroller);
            return { scroller, body };
        };
        const en = mkBody("en");
        const zh = mkBody("zh");
        const navBegin = vi.fn();
        const sa = new SentAlignSession({ navBegin });
        await sa.mountSide("en", en.body, { scroller: en.scroller });
        await sa.mountSide("zh", zh.body, { scroller: zh.scroller });

        try {
            en.body
                .querySelector(".katex .mord")!
                .dispatchEvent(new MouseEvent("click", { bubbles: true }));
            en.body
                .querySelector("math mi")!
                .dispatchEvent(new MouseEvent("click", { bubbles: true }));
            en.body
                .querySelector("mjx-container span")!
                .dispatchEvent(new MouseEvent("click", { bubbles: true }));
            expect(navBegin).not.toHaveBeenCalled();
        } finally {
            sa.unmountSide("en");
            sa.unmountSide("zh");
        }
    });
});
