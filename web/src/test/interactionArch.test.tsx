// @vitest-environment jsdom
// 交互架构重构成套回归测试（对应评审规格 §4.5 全部 5 组高信号场景）：
//   1. 原子切卡、只读 isClickSuppressed 多消费者一致性、无 click 拖拽不毒化、Toolbar capture 顺序无关
//   2. 单次点击塌单层、切换按钮豁免、显式 scrollEl 作用域（share/stats 免疫窗格滚动）
//   3. prevFocus 继承与 consumeRestoredFocus 防死循环、RefsPanel 单步 Esc / 禁用空导出 / [20] 跳转
//   4. LAYER_SPEC 抑制通道、useFocusScope Tab 环与 dialog[open] 避让、inspect.disarm、guide 查找、FindBar 与 .tb-menu 门控、PopoverCard 方向锁
//   5. /bib 三态（404/500 重试）、refsMeta degraded 30s 冷却、FindBar pending/切窗格重置、dedupeDestSites/totalUsageHits、startDrag

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";

import { api, type ReaderInfo } from "../api/client";
import { t } from "../i18n";
import { PopoverCard } from "../reader/cards/PopoverCard";
import RefsPanel from "../reader/cards/RefsPanel";
import UsagesCard from "../reader/cards/UsagesCard";
import { createCiteTranslate } from "../reader/cite/citeTranslate";
import { totalUsageHits } from "../reader/cite/usages";
import { attachInspect } from "../reader/cmd/inspect";
import { attachReaderKeys } from "../reader/cmd/keymap";
import { startDrag } from "../reader/logic/dragHandle";
import { useFocusScope } from "../reader/logic/focusScope";
import { FindBar, type EventBusLike } from "../reader/panes/PdfChrome";
import { dedupeDestSites } from "../reader/pdf/pdfCards";
import { createOverlayHost } from "../reader/state/overlayHost";
import { createReaderStore } from "../reader/state/readerStore";
import { snap } from "./fakes";

const rect = { left: 10, right: 60, top: 100, bottom: 120 };

beforeEach(() => {
    document.body.innerHTML = "";
});

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

describe("1. 原子切卡与只读 clickSuppressed（零漏判、零毒化、顺序无关）", () => {
    it("多消费者同时读取 isClickSuppressed 均得 true；无 click 拖拽后的下一轮 pointerdown 复位", () => {
        createRoot((dispose) => {
            const ov = createOverlayHost();
            const trigB = document.createElement("a");
            trigB.className = "cite-link";
            const blank = document.createElement("div");
            document.body.append(trigB, blank);

            ov.registerTriggerMatch((el) => el.closest(".cite-link") != null);

            const dismissed: string[] = [];
            ov.setCard({
                kind: "cite",
                refKey: "a",
                rect,
                onJump: vi.fn(),
                onDismiss: () => dismissed.push("a"),
            });

            // 点已注册触发器 B：pointerdown 不提前关闭 A，便于原子切换到 B
            trigB.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(ov.activeCard()?.kind).toBe("cite");
            expect(ov.isClickSuppressed()).toBe(false);
            ov.setCard({
                kind: "cite",
                refKey: "b",
                rect,
                onJump: vi.fn(),
                onDismiss: () => dismissed.push("b"),
            });
            expect(dismissed).toEqual(["a"]);
            expect(ov.activeCard()?.kind).toBe("cite");

            // 点空白关掉 B：两个下游消费者都看到 true（非消费即清零）
            blank.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(ov.activeCard()).toBeNull();
            expect(ov.isClickSuppressed()).toBe(true);
            expect(ov.isClickSuppressed()).toBe(true);

            // 未派发 click（如拖过阈值后松手），下一轮新 pointerdown 在 capture 期立即归零
            blank.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(ov.isClickSuppressed()).toBe(false);

            // 模拟比 overlayHost 更早注册的 bubble 阶段 Toolbar bindMenuDismiss 调 suppressClickOnce()
            const earlyBubble = () => ov.suppressClickOnce();
            document.addEventListener("pointerdown", earlyBubble);
            blank.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(ov.isClickSuppressed()).toBe(true);
            document.removeEventListener("pointerdown", earlyBubble);

            // window click 冒泡结束后延迟清零
            vi.useFakeTimers();
            window.dispatchEvent(new MouseEvent("click", { bubbles: true }));
            expect(ov.isClickSuppressed()).toBe(true);
            vi.runAllTimers();
            expect(ov.isClickSuppressed()).toBe(false);

            // pointerup 后跨 macrotask 延迟到达的 click 仍须保持抑制（不在 pointerup 清零）
            ov.setCard({ kind: "cite", refKey: "c", rect, onJump: vi.fn() });
            blank.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(ov.activeCard()).toBeNull();
            expect(ov.isClickSuppressed()).toBe(true);
            document.dispatchEvent(new Event("pointerup", { bubbles: true }));
            vi.advanceTimersByTime(50);
            expect(ov.isClickSuppressed()).toBe(true);
            // window click 触发后下一拍归零
            window.dispatchEvent(new MouseEvent("click", { bubbles: true }));
            vi.runAllTimers();
            expect(ov.isClickSuppressed()).toBe(false);

            // LatexCard: triggerEl 为 null、returnFocusEl 为窗格容器 → 点空白关卡片且抑制穿透，Esc 仍回焦点至 returnFocusEl
            const paneContainer = document.createElement("div");
            paneContainer.tabIndex = 0;
            const blankInPane = document.createElement("p");
            paneContainer.appendChild(blankInPane);
            document.body.appendChild(paneContainer);
            ov.setCard({
                kind: "latex",
                side: "original",
                via: "cmd",
                triggerEl: null,
                returnFocusEl: paneContainer,
                rect,
                tex: { tex: "E=mc^2", approx: false },
                inline: false,
            });
            blankInPane.dispatchEvent(
                new Event("pointerdown", { bubbles: true }),
            );
            expect(ov.activeCard()).toBeNull();
            expect(ov.isClickSuppressed()).toBe(true);
            blankInPane.dispatchEvent(
                new Event("pointerdown", { bubbles: true }),
            );
            ov.setCard({
                kind: "latex",
                side: "original",
                via: "cmd",
                triggerEl: null,
                returnFocusEl: paneContainer,
                rect,
                tex: { tex: "E=mc^2", approx: false },
                inline: false,
            });
            ov.escStack.collapseTop();
            expect(document.activeElement).toBe(paneContainer);

            dispose();
        });
    });
});

describe("2. 单次点击塌单层、切换按钮豁免与显式 scrollEl 作用域", () => {
    it("sidebar + card 同时打开时只塌 card；share/stats 免疫窗格滚动而卡片随 scrollEl 后代滚动关闭", () => {
        createRoot((dispose) => {
            const shareBtn = document.createElement("button");
            const panes = document.createElement("div");
            const pane = document.createElement("div");
            panes.appendChild(pane);
            document.body.append(shareBtn, panes);

            const ov = createOverlayHost({ shareBtnEl: () => shareBtn });
            ov.setSidebarOpen(true);
            ov.setCard({ kind: "share" });

            // 点 shareBtn 自身：不提前收起
            shareBtn.dispatchEvent(new Event("pointerdown", { bubbles: true }));
            expect(ov.shareOpen()).toBe(true);

            // 滚动 PDF 窗格：share 无 scrollEl，保持打开
            pane.dispatchEvent(new Event("scroll", { bubbles: false }));
            expect(ov.shareOpen()).toBe(true);

            // 外部点击一次只关 share，sidebar 保留
            document.body.dispatchEvent(
                new Event("pointerdown", { bubbles: true }),
            );
            expect(ov.shareOpen()).toBe(false);
            expect(ov.sidebarOpen()).toBe(true);

            // ArxivCard / LatexCard 传父容器 panesEl，后代 pane 滚动即可关闭
            ov.setCard({
                kind: "arxiv",
                id: "2401.00001",
                scrollEl: panes,
                rect,
            });
            pane.dispatchEvent(new Event("scroll", { bubbles: false }));
            expect(ov.activeCard()).toBeNull();

            dispose();
        });
    });
});

describe("3. prevFocus 继承、防重开与 RefsPanel 契约", () => {
    it("CiteCard 内按钮切换到 UsagesCard 继承 prevFocus，Esc 恢复焦点并标记防 :focus-visible 重开", () => {
        createRoot((dispose) => {
            const ov = createOverlayHost();
            const anchor = document.createElement("a");
            anchor.href = "#bib.k1";
            anchor.tabIndex = 0;
            const popBtn = document.createElement("button");
            popBtn.className = "reader-pop";
            document.body.append(anchor, popBtn);

            anchor.focus();
            ov.setCard({
                kind: "cite",
                refKey: "k1",
                via: "focus",
                triggerEl: anchor,
                rect,
                onJump: vi.fn(),
            });

            // 焦点移入卡片内并原子替换成 UsagesCard
            popBtn.focus();
            ov.setCard({
                kind: "usages",
                via: "tap",
                triggerEl: anchor,
                rect,
                entry: {
                    target: { kind: "bib", el: null, id: "k1", label: "[1]" },
                    sites: [],
                },
                onJump: vi.fn(),
                onJumpTarget: vi.fn(),
            });

            ov.escStack.collapseTop();
            expect(document.activeElement).toBe(anchor);
            expect(ov.consumeRestoredFocus(anchor)).toBe(true);
            expect(ov.consumeRestoredFocus(anchor)).toBe(false);
            dispose();
        });
    });

    it("RefsPanel 搜索框/密码框 Esc 单步塌层、kept 为 0 时禁用导出且点击 [1] 触发 onJumpRef", async () => {
        const host = document.createElement("div");
        document.body.appendChild(host);
        const onClose = vi.fn();
        const onJumpRef = vi.fn();
        let dismissFn: (() => void) | null = null;
        const ct = createCiteTranslate({
            hasCredential: () => true,
            listTasks: async () => [],
        });
        const keys = attachReaderKeys({
            isOpen: (l) => l === "refs",
            close: (l) => {
                if (l === "refs") dismissFn?.();
            },
        });

        const dispose = render(
            () => (
                <RefsPanel
                    entries={[
                        {
                            key: "k1",
                            order: 1,
                            label: "[20]",
                            text: "Paper One",
                            arxivId: "2401.00001",
                        },
                    ]}
                    keptKeys={() => new Set()}
                    onToggleKeep={() => {}}
                    exportBibUrl={(opts) =>
                        opts?.keys?.length
                            ? `/refs.bib?keys=${opts.keys.join(",")}`
                            : "/refs.bib?all=1"
                    }
                    ct={ct}
                    onJumpRef={onJumpRef}
                    dismissRef={(fn) => (dismissFn = fn)}
                    onClose={onClose}
                />
            ),
            host,
        );

        // 切到「已收藏 (0)」Tab，导出按钮应渲染为 disabled <button> 而非 all=1 链接
        const tabs = host.querySelectorAll<HTMLButtonElement>('[role="tab"]');
        tabs[1]!.click();
        expect(host.querySelector("a[download]")).toBeNull();
        const exportBtn = [
            ...host.querySelectorAll<HTMLButtonElement>("button"),
        ].find((b) => b.textContent === t.citeTran.exportBib);
        expect(exportBtn?.disabled).toBe(true);

        // 切回「全部」，点击 [20] 触发跳转
        tabs[0]!.click();
        host.querySelector<HTMLButtonElement>(".refs-row-label-btn")!.click();
        expect(onJumpRef).toHaveBeenCalledWith("k1");

        // 触发 authBox，密码框按 Esc 只关 authBox，再按 Esc 才关面板
        let triggerAuth!: (retry: (k: string) => Promise<void>) => void;
        ct.setAuthHost = (fn) => {
            if (fn) triggerAuth = fn;
        };
        const dispose2 = render(
            () => (
                <RefsPanel
                    entries={[
                        { key: "k1", order: 1, label: "[20]", text: "One" },
                        { key: "k2", order: 2, label: "[21]", text: "Two" },
                        { key: "k3", order: 3, label: "[22]", text: "Three" },
                        { key: "k4", order: 4, label: "[23]", text: "Four" },
                        { key: "k5", order: 5, label: "[24]", text: "Five" },
                        { key: "k6", order: 6, label: "[25]", text: "Six" },
                    ]}
                    ct={ct}
                    dismissRef={(fn) => (dismissFn = fn)}
                    onClose={onClose}
                />
            ),
            host,
        );
        triggerAuth(async () => {});
        const pwInput = host.querySelector<HTMLInputElement>(
            'input[type="password"]',
        )!;
        const esc1 = new KeyboardEvent("keydown", {
            key: "Escape",
            bubbles: true,
            cancelable: true,
        });
        pwInput.dispatchEvent(esc1);
        expect(esc1.defaultPrevented).toBe(true);
        expect(host.querySelector('input[type="password"]')).toBeNull();
        expect(onClose).not.toHaveBeenCalled();

        // 搜索框按 Esc 才关闭面板且阻止原生清空
        const searchInput = host.querySelector<HTMLInputElement>(
            'input[type="search"]',
        )!;
        const esc2 = new KeyboardEvent("keydown", {
            key: "Escape",
            bubbles: true,
            cancelable: true,
        });
        searchInput.dispatchEvent(esc2);
        expect(esc2.defaultPrevented).toBe(true);
        expect(onClose).toHaveBeenCalledTimes(1);

        dispose2();
        dispose();
        keys.dispose();
    });
});

describe("4. LAYER_SPEC、焦点域、抑制通道与 PopoverCard 方向锁", () => {
    it("useFocusScope 在 active() 时循环 Tab、避让 dialog[open] 并卸载恢复焦点", async () => {
        const outside = document.createElement("button");
        document.body.appendChild(outside);
        outside.focus();

        const [show, setShow] = createSignal(true);
        const [active, setActive] = createSignal(true);
        const host = document.createElement("div");
        document.body.appendChild(host);

        let b1!: HTMLButtonElement;
        let b2!: HTMLButtonElement;
        const dispose = render(() => {
            if (!show()) return null;
            let root!: HTMLDivElement;
            useFocusScope({ root: () => root, active });
            return (
                <div ref={(el) => (root = el)} tabIndex={-1}>
                    <button
                        ref={(el) => (b1 = el)}
                        type="button"
                        onClick={() => {}}
                    >
                        one
                    </button>
                    <button
                        ref={(el) => (b2 = el)}
                        type="button"
                        onClick={() => {}}
                    >
                        two
                    </button>
                </div>
            );
        }, host);

        vi.spyOn(b1, "getClientRects").mockReturnValue([
            rect as unknown as DOMRect,
        ] as unknown as DOMRectList);
        vi.spyOn(b2, "getClientRects").mockReturnValue([
            rect as unknown as DOMRect,
        ] as unknown as DOMRectList);

        await Promise.resolve();
        b2.focus();
        document.dispatchEvent(
            new KeyboardEvent("keydown", {
                key: "Tab",
                bubbles: true,
                cancelable: true,
            }),
        );
        expect(document.activeElement).toBe(b1);

        setActive(false);
        b2.focus();
        const tabIgnored = new KeyboardEvent("keydown", {
            key: "Tab",
            bubbles: true,
            cancelable: true,
        });
        document.dispatchEvent(tabIgnored);
        expect(tabIgnored.defaultPrevented).toBe(false);

        // 正常 <Show> 关闭（先将 active 置 false 再卸载，且焦点仍在 root 内/body）：必须恢复 prevFocus
        setActive(false);
        setShow(false);
        dispose();
        expect(document.activeElement).toBe(outside);

        // 若卸载前焦点已移到 root 外另一元素（或存在 dialog[open]），不得夺焦
        const otherTarget = document.createElement("button");
        document.body.appendChild(otherTarget);
        outside.focus();
        const [show2, setShow2] = createSignal(true);
        let root2!: HTMLDivElement;
        const dispose2 = render(() => {
            if (!show2()) return null;
            useFocusScope({ root: () => root2, active: () => true });
            return <div ref={(el) => (root2 = el)} tabIndex={-1} />;
        }, host);
        await Promise.resolve();
        otherTarget.focus();
        setShow2(false);
        dispose2();
        expect(document.activeElement).toBe(otherTarget);
    });

    it("guide 模式放行 Ctrl+F 和 /；FindBar 打开放行 [ / ]；.tb-menu 拦截 1-4；inspect.disarm 立即卸载", () => {
        const root = document.createElement("div");
        const findbar = document.createElement("div");
        findbar.className = "findbar";
        const fbBtn = document.createElement("button");
        findbar.appendChild(fbBtn);
        document.body.append(root, findbar);

        const acts: string[] = [];
        let findOpen = true;
        let canFind = false;
        const keys = attachReaderKeys({
            act: (_k, d) => acts.push((d as { action: string }).action),
            isOpen: (l) => l === "find" && findOpen,
            canFind: () => canFind,
        });

        // guide 模式：Ctrl+F 和 / 均不 preventDefault
        const cf = new KeyboardEvent("keydown", {
            key: "f",
            ctrlKey: true,
            bubbles: true,
            cancelable: true,
        });
        document.body.dispatchEvent(cf);
        expect(cf.defaultPrevented).toBe(false);
        const sl = new KeyboardEvent("keydown", {
            key: "/",
            bubbles: true,
            cancelable: true,
        });
        document.body.dispatchEvent(sl);
        expect(sl.defaultPrevented).toBe(false);

        // FindBar 打开时正文按 ] 正常翻页；焦点在 .findbar 按钮按 Backspace 不触发 nav:back
        canFind = true;
        acts.length = 0;
        document.body.dispatchEvent(
            new KeyboardEvent("keydown", { key: "]", bubbles: true }),
        );
        expect(acts).toContain("page:+1");
        acts.length = 0;
        fbBtn.dispatchEvent(
            new KeyboardEvent("keydown", {
                key: "Backspace",
                bubbles: true,
                cancelable: true,
            }),
        );
        expect(acts).not.toContain("nav:back");

        // 打开 .tb-menu 后单键 1-4 被拦截
        const menu = document.createElement("div");
        menu.className = "tb-menu";
        document.body.appendChild(menu);
        acts.length = 0;
        document.body.dispatchEvent(
            new KeyboardEvent("keydown", { key: "1", bubbles: true }),
        );
        expect(acts).not.toContain("mode:1");
        menu.remove();

        // inspect.disarm 立即撤除 .insp-armed
        let enabled = true;
        const insp = attachInspect({
            rootEl: () => root,
            handleOf: () => undefined,
            mirror: vi.fn(),
            enabled: () => enabled,
        });
        document.dispatchEvent(
            new KeyboardEvent("keydown", {
                key: "Control",
                ctrlKey: true,
                metaKey: true,
                bubbles: true,
            }),
        );
        expect(root.classList.contains("insp-armed")).toBe(true);
        enabled = false;
        insp.disarm();
        expect(root.classList.contains("insp-armed")).toBe(false);

        insp.dispose();
        keys.dispose();
        findOpen = false;
    });

    it("PopoverCard 仅在 offsetHeight > 0 后锁定方向，撑高不跳翻，token 变化或 resize 时解锁", async () => {
        Object.defineProperty(window, "innerHeight", {
            configurable: true,
            value: 600,
        });
        Object.defineProperty(window, "innerWidth", {
            configurable: true,
            value: 1000,
        });

        const ro: { cb?: () => void } = {};
        vi.stubGlobal(
            "ResizeObserver",
            class {
                constructor(cb: () => void) {
                    ro.cb = cb;
                }
                observe() {}
                disconnect() {}
            },
        );

        const [tok, setTok] = createSignal(1);
        const [r, setR] = createSignal({
            left: 20,
            right: 80,
            top: 260,
            bottom: 280,
        });
        let h = 100;
        const dispose = render(
            () => (
                <PopoverCard
                    rect={r()}
                    token={tok()}
                    class="cite-card"
                    ariaLabel="lock-test"
                >
                    <span>body</span>
                </PopoverCard>
            ),
            document.body,
        );
        const pop = document.body.querySelector<HTMLElement>(".reader-pop")!;
        Object.defineProperty(pop, "offsetHeight", {
            configurable: true,
            get: () => h,
        });
        await Promise.resolve();
        // 初始下方空间 320 >= 100 + 14，锁定在 bottom
        expect(pop.dataset.placement).toBe("bottom");

        // 异步撑高到 400（下方放不下），但保持 lockedFlip = bottom，不突然上翻
        h = 400;
        ro.cb?.();
        expect(pop.dataset.placement).toBe("bottom");

        // token 切换重置方向锁，改用上方空间更大的位置翻到 top
        setR({ left: 20, right: 80, top: 450, bottom: 470 });
        setTok(2);
        await Promise.resolve();
        expect(pop.dataset.placement).toBe("top");

        // 视口缩窄到 320px 时 resize 同步更新 style.width 防止右缘溢出
        Object.defineProperty(window, "innerWidth", {
            configurable: true,
            value: 320,
        });
        window.dispatchEvent(new Event("resize"));
        expect(pop.style.width).toBe("304px");

        dispose();
    });
});

describe("5. 异步三态、FindBar pending/切窗格、引用去重与 startDrag", () => {
    it("/bib 500 进 error 并支持强制重试，404 进 absent + source=none，refsMeta degraded 30s 冷却", async () => {
        vi.useFakeTimers();
        vi.setSystemTime(1000);

        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_bib", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: { original: { version: "v1", pages: 1, url: "/o.pdf" } },
            bib_url: "/api/task/t_bib/bib.json",
        } as ReaderInfo);
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} });

        const fetchMock = vi.fn().mockImplementation((url: string) => {
            if (url.includes("bib.json")) {
                const calls = fetchMock.mock.calls.filter((c) =>
                    String(c[0]).includes("bib.json"),
                ).length;
                if (calls === 1) {
                    return Promise.resolve({
                        ok: false,
                        status: 500,
                        json: async () => ({}),
                    });
                }
                return Promise.resolve({
                    ok: true,
                    status: 200,
                    json: async () => ({
                        v: 1,
                        source: "bbl",
                        has_bib_src: true,
                        entries: [{ key: "k1", label: "[1]", text: "Alpha" }],
                    }),
                });
            }
            return Promise.resolve({
                ok: false,
                status: 404,
                json: async () => ({}),
            });
        });
        vi.stubGlobal("fetch", fetchMock);

        const metaSpy = vi.spyOn(api, "refsMeta").mockResolvedValue({
            degraded: true,
            meta: { k1: { title: "Partial Title" } },
        });

        await createRoot(async (dispose) => {
            const store = createReaderStore({ taskId: () => "t_bib" });
            await vi.advanceTimersByTimeAsync(50);
            store.ensureBib();
            await vi.advanceTimersByTimeAsync(50);
            expect(store.bibState()).toBe("error");
            expect(store.bibSource()).toBeUndefined();

            // 手动点击重试绕过退避并恢复 ready
            store.ensureBib(true);
            await vi.advanceTimersByTimeAsync(50);
            expect(store.bibState()).toBe("ready");
            expect(store.bibSource()).toBe("bbl");

            // refsMeta degraded=true：展示部分元数据，30s 内重复调用只发 1 次，30s 后允许重拉
            store.ensureRefMeta();
            await vi.advanceTimersByTimeAsync(10);
            expect(metaSpy).toHaveBeenCalledTimes(1);
            expect(store.citeMeta("k1")?.title).toBe("Partial Title");
            store.ensureRefMeta();
            await vi.advanceTimersByTimeAsync(10);
            expect(metaSpy).toHaveBeenCalledTimes(1);
            await vi.advanceTimersByTimeAsync(30_000);
            store.ensureRefMeta();
            await vi.advanceTimersByTimeAsync(10);
            expect(metaSpy).toHaveBeenCalledTimes(2);
            dispose();
        });

        // 404 → absent + bibSource() === "none"
        vi.stubGlobal(
            "fetch",
            vi.fn().mockResolvedValue({
                ok: false,
                status: 404,
                json: async () => ({}),
            }),
        );
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: { original: { version: "v1", pages: 1, url: "/o.pdf" } },
            bib_url: "/api/task/t_bib404/bib.json",
        } as ReaderInfo);
        await createRoot(async (dispose) => {
            const store = createReaderStore({ taskId: () => "t_bib404" });
            await vi.advanceTimersByTimeAsync(50);
            store.ensureBib();
            await vi.advanceTimersByTimeAsync(50);
            expect(store.bibState()).toBe("absent");
            expect(store.bibSource()).toBe("none");
            dispose();
        });
    });

    it("FindBar 双语无本地命中时有 bus 进 pending 不闪红，切两个非空 PDF bus 重新高亮并保持 pending，无 bus 直接 notFound", () => {
        vi.useFakeTimers();
        const mkBus = (): EventBusLike => ({
            on: vi.fn(),
            off: vi.fn(),
            dispatch: vi.fn(),
        });
        const onHighlightPdf = vi.fn();
        const [bus, setBus] = createSignal<EventBusLike | null>(mkBus());
        const dispose = render(
            () => (
                <FindBar
                    open
                    chunks={[{ seq: 1, en: "hello", zh: "你好" }]}
                    eventBus={bus}
                    onHighlightPdf={onHighlightPdf}
                    onClose={() => {}}
                />
            ),
            document.body,
        );
        const input =
            document.body.querySelector<HTMLInputElement>(".fb-input")!;
        const count = document.body.querySelector(".fb-count")!;

        input.value = "zzzz-missing";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        expect(input.classList.contains("notfound")).toBe(false);
        expect(count.textContent).toBe("");

        // 切换到另一非空 PDF eventBus：重新触发高亮并保持 pending（不闪红“无匹配”）
        onHighlightPdf.mockClear();
        setBus(mkBus());
        expect(onHighlightPdf).toHaveBeenCalledWith("zzzz-missing");
        expect(input.classList.contains("notfound")).toBe(false);
        expect(count.textContent).toBe("");

        // 切换到无 eventBus（HTML/DOM）立即置为无匹配
        setBus(null);
        expect(input.classList.contains("notfound")).toBe(true);
        dispose();
    });

    it("dedupeDestSites 先排序再合并乱序/同行重叠框，UsagesCard 显示 totalUsageHits 与 ×N 徽标", () => {
        const sA = {
            page: 1,
            y: 100,
            frac: 0.2,
            fx: 0.36,
            rect: [0.34, 0.19, 0.38, 0.21] as [number, number, number, number],
        };
        const sB = {
            page: 1,
            y: 100,
            frac: 0.2,
            fx: 0.3,
            rect: [0.28, 0.19, 0.32, 0.21] as [number, number, number, number],
        };
        const sBridge = {
            page: 1,
            y: 100,
            frac: 0.201,
            fx: 0.33,
            rect: [0.319, 0.19, 0.341, 0.21] as [
                number,
                number,
                number,
                number,
            ],
        };
        const sP2 = {
            page: 2,
            y: 200,
            frac: 0.5,
            fx: 0.4,
            rect: [0.38, 0.49, 0.42, 0.51] as [number, number, number, number],
        };
        // 不同输入排列（模拟 CiteCard 原始序 vs UsagesCard 排序序）结果完全一致
        expect(dedupeDestSites([sA, sB, sBridge, sP2])).toEqual(
            dedupeDestSites([sBridge, sA, sB, sP2]),
        );
        expect(
            dedupeDestSites([
                sB,
                {
                    page: 1,
                    y: 100,
                    frac: 0.201,
                    fx: 0.34,
                    rect: [0.319, 0.19, 0.36, 0.21],
                },
                sP2,
            ]),
        ).toHaveLength(2);

        const entry = {
            target: { kind: "bib" as const, el: null, id: "k1", label: "[1]" },
            sites: [
                {
                    text: "Cited twice in one sentence.",
                    zhText: null,
                    anchors: [
                        {
                            id: "k1",
                            ord: 0,
                            chunkOrd: -1,
                            charOff: -1,
                            seq: null,
                        },
                        {
                            id: "k1",
                            ord: 1,
                            chunkOrd: -1,
                            charOff: -1,
                            seq: null,
                        },
                    ],
                    block: null,
                    order: 0,
                    seq: null,
                    page: 1,
                },
            ],
        };
        expect(totalUsageHits(entry)).toBe(2);
        const dispose = render(
            () => (
                <UsagesCard
                    rect={rect}
                    entry={entry}
                    onJump={() => {}}
                    onJumpTarget={() => {}}
                />
            ),
            document.body,
        );
        expect(
            document.body.querySelector(".usage-card-count")?.textContent,
        ).toContain("2");
        expect(
            document.body.querySelector(".usage-card-hits")?.textContent,
        ).toBe("×2");
        dispose();
    });

    it("startDrag 过滤鼠标右键并在 pointercancel 时触发清理", () => {
        const bar = document.createElement("div");
        document.body.appendChild(bar);
        const onMove = vi.fn();
        const onEnd = vi.fn();

        const mkPtr = (type: string, button = 0, pointerId = 7) => {
            const e = new Event(type, {
                bubbles: true,
                cancelable: true,
            }) as PointerEvent;
            Object.defineProperties(e, {
                pointerType: { value: "mouse" },
                button: { value: button },
                pointerId: { value: pointerId },
                currentTarget: { value: bar },
            });
            return e;
        };

        expect(
            startDrag(mkPtr("pointerdown", 2), { onMove, onEnd }),
        ).toBeNull();
        const stop = startDrag(mkPtr("pointerdown", 0, 7), { onMove, onEnd });
        expect(stop).not.toBeNull();
        window.dispatchEvent(mkPtr("pointermove", 0, 9)); // 不同 pointerId 忽略
        expect(onMove).not.toHaveBeenCalled();
        window.dispatchEvent(mkPtr("pointermove", 0, 7));
        expect(onMove).toHaveBeenCalledTimes(1);
        window.dispatchEvent(mkPtr("pointercancel", 0, 7));
        expect(onEnd).toHaveBeenCalledWith(true);
        stop?.();
        expect(onEnd).toHaveBeenCalledTimes(1);

        // window blur 同样收尾卡死拖拽
        const onEnd2 = vi.fn();
        startDrag(mkPtr("pointerdown", 0, 8), { onMove, onEnd: onEnd2 });
        window.dispatchEvent(new Event("blur"));
        expect(onEnd2).toHaveBeenCalledWith(true);
    });
});
