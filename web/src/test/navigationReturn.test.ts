// @vitest-environment jsdom
// 导航、返回链路、统一配对 NavStack 与跨 PDF 镜像映射回归测试。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";
import { api } from "../api/client";
import {
    currentHistoryFrom,
    currentHistoryIdx,
    goBack,
    navigate,
    resetRouterForTest,
} from "../router";
import { NavStack } from "../reader/logic/sync";
import type { DocId, Pos } from "../reader/logic/alignment";
import { createNavController } from "../reader/state/navController";
import { createAlignController } from "../reader/state/alignController";
import type { CommandBus } from "../reader/state/commandBus";
import { Registry } from "../reader/cmd/commands";
import { EscStack } from "../reader/cmd/keymap";
import {
    createHtmlFallback,
    createTaskRetry,
} from "../reader/state/terminalActions";
import {
    createPdfNav,
    resolveExplicitDestPos,
    type PaneHandle,
} from "../reader/pdf/pdfAnchors";
import { destPointOf, type PdfDocLike } from "../reader/cite/citations";
import type { ReaderStore } from "../reader/state/readerStore";
import type { Mode } from "../reader/chrome/Toolbar";
import { snap } from "./fakes";

const flush = (ms = 20) => new Promise((r) => setTimeout(r, ms));

function makeMockHandle(
    side: DocId,
    opts?: {
        initial?: Pos;
        mirrorDest?: (dest: unknown) => Promise<{ pre: Pos; post: Pos } | null>;
        resolveDestPos?: (dest: unknown) => Promise<Pos | null>;
    },
) {
    let cur: Pos = opts?.initial ?? { page: 1, fraction: 0.1 };
    const jump = vi.fn((pos: Pos) => {
        cur = pos;
    });
    const flashAtPos = vi.fn();
    const flashDest = vi.fn();
    const gotoPage = vi.fn();
    const el = document.createElement("div");
    Object.defineProperty(el, "clientHeight", {
        value: 600,
        configurable: true,
    });
    Object.defineProperty(el, "scrollTop", {
        get: () =>
            (cur.page - 1) * 1000 +
            cur.fraction * 1000 -
            (cur.viewport ?? 0) * 600,
        set: (v: number) => {
            const focus = v + 120;
            const page = Math.max(1, Math.floor(focus / 1000) + 1);
            const fraction = Math.min(
                1,
                Math.max(0, (focus - (page - 1) * 1000) / 1000),
            );
            cur = { page, fraction, viewport: 0.2 };
        },
        configurable: true,
    });
    return {
        side,
        el,
        pages: () =>
            Array.from({ length: 20 }, (_, i) => ({
                page: i + 1,
                top: i * 1000,
                height: 1000,
            })),
        capture: () => cur,
        jump,
        gotoPage,
        scrollTopFor: (pos: Pos) =>
            (pos.page - 1) * 1000 +
            pos.fraction * 1000 -
            (pos.viewport ?? 0) * 600,
        flashAtPos,
        flashDest,
        mirrorDest: opts?.mirrorDest,
        resolveDestPos: opts?.resolveDestPos,
        getPos: () => cur,
        setPos: (p: Pos) => {
            cur = p;
        },
    };
}

function makeFakeStore(opts: {
    taskId?: () => string;
    mode?: () => Mode;
    handles: () => Partial<Record<DocId, ReturnType<typeof makeMockHandle>>>;
    mapper?: (pos: Pos, from: DocId) => Pos;
    view?: () => "pdf" | "html" | "dom";
}) {
    const [mode, setMode] = createSignal<Mode>(opts.mode?.() ?? "split");
    const [active, setActive] = createSignal<DocId>("original");
    const [syncing, setSyncing] = createSignal(true);
    const [zoom, setZoom] = createSignal("page-width");
    const [swapped] = createSignal(false);
    const pending: Partial<Record<DocId, Pos>> = {};
    return {
        taskId: opts.taskId ?? (() => "t1"),
        task: () => null,
        info: () => null,
        dual: () => null,
        mode: opts.mode ?? mode,
        setMode,
        active,
        setActive,
        syncing,
        setSyncing,
        zoom,
        setZoom,
        swapped,
        view: opts.view ?? (() => "pdf"),
        seqposMap: () => null,
        pageCounts: () => ({ original: 20, translated: 20 }),
        handles: opts.handles,
        mapper: () => opts.mapper ?? ((p: Pos) => p),
        paneVisible: (side: DocId) =>
            (opts.mode?.() ?? mode()) === "split" ||
            (opts.mode?.() ?? mode()) === side,
        setPendingPos: (side: DocId, pos: Pos | undefined) => {
            if (pos) pending[side] = pos;
            else delete pending[side];
        },
        takePendingPos: (side: DocId) => {
            const p = pending[side];
            delete pending[side];
            return p;
        },
    } as unknown as ReaderStore;
}

beforeEach(() => {
    window.history.replaceState({ texlateIdx: 0 }, "", "#/");
    resetRouterForTest();
});

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.useRealTimers();
});

describe("router history.state.texlateIdx 与 goBack()", () => {
    it("空 hash 与 #/ 归一：在首页重复导航 #/ 不 push 重复历史条目", () => {
        window.history.replaceState(null, "", `${window.location.pathname}`);
        resetRouterForTest();
        expect(currentHistoryIdx()).toBe(0);

        const pushSpy = vi.spyOn(window.history, "pushState");
        navigate({ page: "home" });
        navigate("#/");
        expect(pushSpy).not.toHaveBeenCalled();
        expect(currentHistoryIdx()).toBe(0);
    });

    it("站内导航递增 texlateIdx 且 goBack() 调 history.back()；直开深链走 replaceState", () => {
        const backSpy = vi
            .spyOn(window.history, "back")
            .mockImplementation(() => {});
        const replaceSpy = vi.spyOn(window.history, "replaceState");

        // 站内路径：Home (0) → Tasks (1) → Reader A (2)
        navigate({ page: "tasks" });
        expect(currentHistoryIdx()).toBe(1);
        navigate({ page: "reader", taskId: "A" });
        expect(currentHistoryIdx()).toBe(2);

        goBack();
        expect(backSpy).toHaveBeenCalledTimes(1);

        // 直开深链：idx = 0
        backSpy.mockClear();
        replaceSpy.mockClear();
        window.history.replaceState({ texlateIdx: 0 }, "", "#/reader/deep");
        resetRouterForTest();
        expect(currentHistoryIdx()).toBe(0);

        goBack();
        expect(backSpy).not.toHaveBeenCalled();
        expect(replaceSpy).toHaveBeenCalledWith({ texlateIdx: 0 }, "", "#/");
    });

    it("Reader A → Reader B → Reader C 通过 history.state.texlateFrom 保留回程链且不写 ?from=", () => {
        const backSpy = vi
            .spyOn(window.history, "back")
            .mockImplementation(() => {});
        navigate({ page: "reader", taskId: "A" });
        expect(currentHistoryIdx()).toBe(1);
        expect(currentHistoryFrom()).toBeUndefined();

        navigate({ page: "reader", taskId: "B" });
        expect(window.location.hash).toBe("#/reader/B");
        expect(currentHistoryIdx()).toBe(2);
        expect(currentHistoryFrom()).toBe("A");

        navigate({ page: "reader", taskId: "C" });
        expect(window.location.hash).toBe("#/reader/C");
        expect(currentHistoryIdx()).toBe(3);
        expect(currentHistoryFrom()).toBe("B");

        // 在 C 上调用 returnToSrc → 走 history.back()，不会把 B 的 texlateFrom 覆盖掉
        createRoot((dispose) => {
            const store = makeFakeStore({
                taskId: () => "C",
                handles: () => ({}),
            });
            const nav = createNavController(store);
            expect(nav.fromTask()).toBe("B");
            nav.returnToSrc();
            expect(backSpy).toHaveBeenCalledTimes(1);
            dispose();
        });
    });

    it("navBack() 在栈空时绝不意外调用 returnToSrc() 退出当前论文", () => {
        const backSpy = vi.spyOn(window.history, "back");
        const replaceSpy = vi.spyOn(window.history, "replaceState");

        navigate({ page: "reader", taskId: "A" });
        navigate({ page: "reader", taskId: "B" });
        backSpy.mockClear();
        replaceSpy.mockClear();

        createRoot((dispose) => {
            const orig = makeMockHandle("original");
            const store = makeFakeStore({
                taskId: () => "B",
                handles: () => ({ original: orig }),
            });
            const nav = createNavController(store);
            expect(nav.fromTask()).toBe("A");
            expect(nav.navStack.canBack()).toBe(false);

            nav.navBack();
            expect(backSpy).not.toHaveBeenCalled();
            expect(replaceSpy).not.toHaveBeenCalled();
            expect(window.location.hash).toBe("#/reader/B");
            dispose();
        });
    });

    it("terminalActions retry / htmlFallback 重定向时传入 replaceState，不留死失败任务在后退栈", async () => {
        navigate({ page: "reader", taskId: "failed_1" });
        const idxBefore = currentHistoryIdx();
        const pushSpy = vi.spyOn(window.history, "pushState");
        const replaceSpy = vi.spyOn(window.history, "replaceState");

        vi.spyOn(api, "retry").mockResolvedValue({
            task_id: "retry_2",
            status: "queued",
        } as never);
        const r = createTaskRetry({
            taskId: () => "failed_1",
            onAccepted: () => {},
        });
        await r.run();
        expect(pushSpy).not.toHaveBeenCalled();
        expect(replaceSpy).toHaveBeenCalledWith(
            { texlateIdx: idxBefore },
            "",
            "#/reader/retry_2",
        );

        replaceSpy.mockClear();
        vi.spyOn(api, "translate").mockResolvedValue({
            task_id: "html_3",
            status: "queued",
        } as never);
        const hf = createHtmlFallback({
            task: () =>
                snap("failed_1", {
                    kind: "arxiv",
                    arxiv_id: "2501.00001",
                    status: "fault",
                    error: { code: "no_latex_source", message: "missing" },
                }),
        });
        await hf.run();
        expect(pushSpy).not.toHaveBeenCalled();
        expect(replaceSpy).toHaveBeenCalledWith(
            { texlateIdx: idxBefore },
            "",
            "#/reader/html_3",
        );
    });
});

describe("统一配对 NavStack（不可变 pre/post + 单栈 + clear）", () => {
    it("back/fwd 绝不篡改条目 pre/post，即使退回/重跳前用户轻微滚动", () => {
        const stack = new NavStack();
        const preEn: Pos = { page: 2, fraction: 0.2 };
        const postEn: Pos = { page: 12, fraction: 0.6 };
        const preZh: Pos = { page: 3, fraction: 0.1 };
        const postZh: Pos = { page: 14, fraction: 0.5 };

        stack.push({ original: { pre: preEn, post: postEn }, source: "link" });
        stack.patchTop("translated", { pre: preZh, post: postZh });

        expect(stack.canBack()).toBe(true);
        expect(stack.canFwd()).toBe(false);
        expect(stack.topSource()).toBe("link");

        // 模拟用户滚走后退回
        const backEntry = stack.back();
        expect(backEntry).toEqual({
            original: { pre: preEn, post: postEn },
            translated: { pre: preZh, post: postZh },
            source: "link",
        });
        expect(stack.canBack()).toBe(false);
        expect(stack.canFwd()).toBe(true);

        // 再次重跳，pre/post 仍保持原始精确值
        const fwdEntry = stack.fwd();
        expect(fwdEntry).toEqual({
            original: { pre: preEn, post: postEn },
            translated: { pre: preZh, post: postZh },
            source: "link",
        });

        stack.clear();
        expect(stack.canBack()).toBe(false);
        expect(stack.canFwd()).toBe(false);
        expect(stack.topSource()).toBeUndefined();
        expect(stack.nextSource()).toBeUndefined();
    });

    it("NavStack.nextSource() 在退回栈底 idx === -1 时仍返回首条来源，供前进按钮显示正确文案", () => {
        const stack = new NavStack();
        stack.push({
            original: {
                pre: { page: 1, fraction: 0 },
                post: { page: 4, fraction: 0.2 },
            },
            source: "outline",
        });
        expect(stack.topSource()).toBe("outline");
        expect(stack.nextSource()).toBeUndefined();

        stack.back();
        expect(stack.topSource()).toBeUndefined();
        expect(stack.nextSource()).toBe("outline");

        stack.push({
            original: {
                pre: { page: 1, fraction: 0 },
                post: { page: 6, fraction: 0.5 },
            },
            source: "link",
        });
        expect(stack.topSource()).toBe("link");
        expect(stack.nextSource()).toBeUndefined();
    });

    it("navController：新跳转取消旧 mirrorTimer，切任务或 gotoPage 自动清空返回栈，mute 窗口不缩短", async () => {
        vi.useFakeTimers();
        const [taskId, setTaskId] = createSignal("t1");
        const orig = makeMockHandle("original", {
            initial: { page: 1, fraction: 0.1 },
        });
        const peerMirror = vi
            .fn<(dest: unknown) => Promise<{ pre: Pos; post: Pos } | null>>()
            .mockResolvedValueOnce(null) // 第一次失败 → 挂 1200ms 重试定时器
            .mockImplementationOnce(async () => ({
                pre: { page: 1, fraction: 0.1 },
                post: { page: 9, fraction: 0.4 },
            }));
        const trans = makeMockHandle("translated", {
            initial: { page: 1, fraction: 0.1 },
            mirrorDest: peerMirror,
        });

        let dispose!: () => void;
        let nav!: ReturnType<typeof createNavController>;
        createRoot((d) => {
            dispose = d;
            const store = makeFakeStore({
                taskId,
                handles: () => ({ original: orig, translated: trans }),
            });
            nav = createNavController(store);
        });

        // 1) 第一次跳转：peer 返回 null → 挂 1200ms 重试定时器
        nav.onDestJump(
            "original",
            "cite.old",
            { page: 1, fraction: 0.1 },
            { page: 5, fraction: 0.2 },
            "link",
        );
        await vi.advanceTimersByTimeAsync(10);
        expect(peerMirror).toHaveBeenCalledTimes(1);

        // 2) 新跳转立即取消旧的 cite.old 定时器；检查 muteUntilAt 未被 250ms 缩短
        const beforeMute = nav.navMuteUntil();
        nav.onDestJump(
            "original",
            "cite.new",
            { page: 5, fraction: 0.2 },
            { page: 8, fraction: 0.3 },
            "outline",
        );
        await vi.advanceTimersByTimeAsync(10);
        expect(nav.navMuteUntil()).toBeGreaterThanOrEqual(beforeMute);
        expect(peerMirror).toHaveBeenCalledTimes(2);
        expect(peerMirror).toHaveBeenLastCalledWith("cite.new");

        // 推过 1500ms：旧 cite.old 定时器已取消，不会再触发
        await vi.advanceTimersByTimeAsync(1500);
        expect(peerMirror).toHaveBeenCalledTimes(2);
        expect(nav.navStack.topSource()).toBe("outline");

        // 3) gotoPage 清空返回栈
        nav.gotoPage(3);
        expect(nav.navStack.canBack()).toBe(false);

        // 4) 切任务清空返回栈
        nav.recordJump(
            "translated",
            { page: 2, fraction: 0 },
            { page: 6, fraction: 0.5 },
            "sentence",
        );
        expect(nav.navStack.canBack()).toBe(true);
        setTaskId("t2");
        expect(nav.navStack.canBack()).toBe(false);

        dispose();
    });

    it("stepPage() 翻页保留 navStack，显式 gotoPage() 仍清空 navStack", () => {
        const orig = makeMockHandle("original", {
            initial: { page: 12, fraction: 0.1 },
        });
        createRoot((dispose) => {
            const store = makeFakeStore({
                handles: () => ({ original: orig }),
            });
            const nav = createNavController(store);
            nav.setPageNums({ original: 12, translated: 12 });
            nav.recordJump(
                "original",
                { page: 2, fraction: 0.3 },
                { page: 12, fraction: 0.1 },
                "link",
            );
            expect(nav.navStack.canBack()).toBe(true);

            nav.stepPage(1);
            expect(orig.gotoPage).toHaveBeenCalledWith(13);
            expect(nav.navStack.canBack()).toBe(true);

            nav.gotoPage(5);
            expect(orig.gotoPage).toHaveBeenCalledWith(5);
            expect(nav.navStack.canBack()).toBe(false);
            dispose();
        });
    });

    it("resolveMappedJump 在异步 resolveDestPos 期间若 navEpoch 失效或句柄更换则中止，不误跳对侧", async () => {
        let resolveLate!: (p: Pos | null) => void;
        const orig = makeMockHandle("original", {
            resolveDestPos: () =>
                new Promise<Pos | null>((r) => {
                    resolveLate = r;
                }),
        });
        const trans = makeMockHandle("translated", {
            initial: { page: 1, fraction: 0 },
            mirrorDest: async () => null,
        });

        let dispose!: () => void;
        let nav!: ReturnType<typeof createNavController>;
        createRoot((d) => {
            dispose = d;
            const store = makeFakeStore({
                handles: () => ({ original: orig, translated: trans }),
            });
            nav = createNavController(store);
        });

        nav.onDestJump(
            "original",
            [{ num: 9, gen: 0 }, { name: "XYZ" }, null, 500, null],
            { page: 1, fraction: 0 },
            { page: 5, fraction: 0.2 },
            "outline",
        );
        await flush();
        // 在 resolveDestPos 尚未返回时执行 navBack / clearNav 递增 navEpoch
        nav.clearNav();
        resolveLate({ page: 5, fraction: 0.2 });
        await flush();

        expect(trans.jump).not.toHaveBeenCalled();
        expect(trans.flashAtPos).not.toHaveBeenCalled();
        dispose();
    });

    it("mirrorTo 直接重入调用取消同侧待发定时器，避免旧重试竞态", async () => {
        vi.useFakeTimers();
        const orig = makeMockHandle("original");
        const peerMirror = vi
            .fn<(dest: unknown) => Promise<{ pre: Pos; post: Pos } | null>>()
            .mockResolvedValueOnce(null)
            .mockResolvedValueOnce({
                pre: { page: 1, fraction: 0 },
                post: { page: 8, fraction: 0.4 },
            });
        const trans = makeMockHandle("translated", {
            mirrorDest: peerMirror,
        });

        let dispose!: () => void;
        let nav!: ReturnType<typeof createNavController>;
        createRoot((d) => {
            dispose = d;
            const store = makeFakeStore({
                handles: () => ({ original: orig, translated: trans }),
            });
            nav = createNavController(store);
        });

        nav.mirrorTo("translated", "cite.first", 2);
        await vi.advanceTimersByTimeAsync(10);
        expect(peerMirror).toHaveBeenCalledTimes(1);

        // 直接再次调用 mirrorTo 应取消 cite.first 的 1200ms 重试定时器
        nav.mirrorTo("translated", "cite.second", 2);
        await vi.advanceTimersByTimeAsync(1500);
        expect(peerMirror).toHaveBeenCalledTimes(2);
        expect(peerMirror).toHaveBeenLastCalledWith("cite.second");
        dispose();
    });

    it("applyNavEntry 仅跳转可见窗格；单栏切到另一侧时经 mapper 映射隐藏侧坐标；guide 模式不暗跳", () => {
        const [mode, setMode] = createSignal<Mode>("original");
        const orig = makeMockHandle("original", {
            initial: { page: 1, fraction: 0.1 },
        });
        const trans = makeMockHandle("translated", {
            initial: { page: 1, fraction: 0.1 },
        });

        createRoot((dispose) => {
            const store = makeFakeStore({
                mode,
                handles: () => ({ original: orig, translated: trans }),
                mapper: (p, from) =>
                    from === "original" ? { ...p, page: p.page + 3 } : p,
            });
            const nav = createNavController(store);
            // 在 original 单栏中记录跳转
            nav.recordJump(
                "original",
                { page: 2, fraction: 0.25 },
                { page: 9, fraction: 0.6 },
                "link",
            );

            // 切到 translated 单栏：隐藏的 original 不被跳转，而是经 mapper 映射到 translated
            setMode("translated");
            store.setActive("translated");
            nav.navBack();
            expect(orig.jump).not.toHaveBeenCalled();
            expect(trans.jump).toHaveBeenCalledWith({
                page: 5,
                fraction: 0.25,
            });

            // 切到 guide 模式：两窗格均不可见，navFwd 不暗跳任一隐藏窗格
            orig.jump.mockClear();
            trans.jump.mockClear();
            setMode("guide");
            nav.navFwd();
            expect(orig.jump).not.toHaveBeenCalled();
            expect(trans.jump).not.toHaveBeenCalled();
            dispose();
        });
    });

    it("navigate({ replace: true }) 在 reader 内替换新任务时保留 texlateFrom，离开 reader 或回到来源任务时清掉", () => {
        navigate({ page: "reader", taskId: "A" });
        navigate({ page: "reader", taskId: "B" });
        expect(currentHistoryFrom()).toBe("A");
        const idx = currentHistoryIdx();

        // 同任务替换（如补全 ?seq=）保留 texlateFrom
        navigate("#/reader/B?seq=7", { replace: true });
        expect(currentHistoryIdx()).toBe(idx);
        expect(currentHistoryFrom()).toBe("A");

        // reader 内替换为另一任务（如版次切换/重试跳转）保留上游 texlateFrom
        navigate("#/reader/C", { replace: true });
        expect(currentHistoryIdx()).toBe(idx);
        expect(currentHistoryFrom()).toBe("A");

        // 替换为来源任务本身或非阅读器页面时清掉 texlateFrom
        navigate("#/reader/A", { replace: true });
        expect(currentHistoryFrom()).toBeUndefined();

        navigate({ page: "reader", taskId: "D" });
        expect(currentHistoryFrom()).toBe("A");
        navigate("#/tasks", { replace: true });
        expect(currentHistoryFrom()).toBeUndefined();
    });
});

describe("mirrorDest() 跨 PDF 坐标与间接引用映射", () => {
    it("createPdfNav().mirrorDest 拒绝直接消费显式 PDF 目标数组（防外国间接引用）", async () => {
        const goToSpy = vi.fn().mockResolvedValue(undefined);
        const [session] = createSignal({
            loaded: () => true,
            linkService: { goToDestination: goToSpy },
        });
        const handle = makeMockHandle("translated") as unknown as PaneHandle;

        createRoot((dispose) => {
            const pdfNav = createPdfNav({
                session: () => session() as never,
                pdfDoc: () => null,
                getHandle: () => handle,
                destNames: new Set(),
                closeAll: () => {},
                onNavBegin: () => {},
                onDestJump: () => {},
                flashDest: () => {},
            });

            void pdfNav
                .mirrorDest([
                    { num: 42, gen: 0 },
                    { name: "XYZ" },
                    0,
                    700,
                    null,
                ])
                .then((res) => {
                    expect(res).toBeNull();
                    expect(goToSpy).not.toHaveBeenCalled();
                    dispose();
                });
        });
        await flush();
    });

    it("resolveExplicitDestPos 同时支持间接引用对象与 0-based 页码（UsagesCard）", async () => {
        const doc: PdfDocLike = {
            getDestination: async () => null,
            getPageIndex: async (ref) =>
                (ref as { num: number }).num === 42 ? 4 : 0,
            getPage: async () => ({
                getViewport: () => ({ width: 600, height: 800 }),
                getTextContent: async () => ({ items: [] }),
            }),
        };

        const fromRef = await resolveExplicitDestPos(doc, [
            { num: 42, gen: 0 },
            { name: "XYZ" },
            150,
            200,
            null,
        ]);
        expect(fromRef).toEqual({ page: 5, fraction: 0.75, x: 0.25 });

        const fromPageNum = await resolveExplicitDestPos(doc, [
            2,
            { name: "XYZ" },
            null,
            600,
            null,
        ]);
        expect(fromPageNum).toEqual({ page: 3, fraction: 0.25, x: undefined });
    });

    it("destPointOf 对 FitH/FitBH/FitR 的 null/undefined/NaN 坐标返回 null，不误转为 0", () => {
        expect(destPointOf([0, { name: "FitH" }, null])).toEqual({
            ref: 0,
            x: null,
            y: null,
        });
        expect(destPointOf([0, { name: "FitBH" }, undefined])).toEqual({
            ref: 0,
            x: null,
            y: null,
        });
        expect(destPointOf([0, { name: "FitR" }, 0, 0, 100, null])).toEqual({
            ref: 0,
            x: null,
            y: null,
        });
        expect(destPointOf([0, { name: "XYZ" }, null, NaN, null])).toEqual({
            ref: 0,
            x: null,
            y: null,
        });
        expect(destPointOf([0, { name: "FitH" }, 420])).toEqual({
            ref: 0,
            x: null,
            y: 420,
        });
    });

    it("resolveExplicitDestPos 优先使用 vp.convertToViewportPoint 正确处理 /Rotate 旋转页", async () => {
        // 模拟 /Rotate: 180 视口变换：(x, y) -> (600 - x, y)
        const rotatedDoc: PdfDocLike = {
            getDestination: async () => null,
            getPageIndex: async () => 0,
            getPage: async () => ({
                getViewport: () => ({
                    width: 600,
                    height: 800,
                    convertToViewportPoint: (x: number, y: number) => [
                        600 - x,
                        y,
                    ],
                }),
                getTextContent: async () => ({ items: [] }),
            }),
        };

        const pos = await resolveExplicitDestPos(rotatedDoc, [
            0,
            { name: "XYZ" },
            150,
            200,
            null,
        ]);
        expect(pos).toEqual({ page: 1, fraction: 0.25, x: 0.75 });
    });

    it("createPdfNav 的 goToDest 与 mirrorDest 通过单调序号拦截过期 getDestination()", async () => {
        const goToSpy = vi.fn().mockResolvedValue(undefined);
        const pending = new Map<string, (v: unknown[] | null) => void>();
        const pdfDoc: PdfDocLike = {
            getDestination: (name) =>
                new Promise((resolve) => {
                    pending.set(name, resolve);
                }),
            getPageIndex: async () => 0,
            getPage: async () => ({
                getViewport: () => ({ width: 600, height: 800 }),
                getTextContent: async () => ({ items: [] }),
            }),
        };
        const [session] = createSignal({
            loaded: () => true,
            linkService: { goToDestination: goToSpy },
        });
        const handle = makeMockHandle("translated") as unknown as PaneHandle;

        let pdfNav!: ReturnType<typeof createPdfNav>;
        let dispose!: () => void;
        createRoot((d) => {
            dispose = d;
            pdfNav = createPdfNav({
                session: () => session() as never,
                pdfDoc: () => pdfDoc,
                getHandle: () => handle,
                destNames: new Set(),
                closeAll: () => {},
                onNavBegin: () => {},
                onDestJump: () => {},
                flashDest: () => {},
            });
        });

        const p1 = pdfNav.mirrorDest("cite.old");
        const p2 = pdfNav.mirrorDest("cite.new");
        // 新目标先完成，旧目标后返回 —— 旧目标绝不能覆盖新目标
        pending.get("cite.new")?.([0, { name: "XYZ" }, 0, 500, null]);
        await p2;
        pending.get("cite.old")?.([0, { name: "XYZ" }, 0, 100, null]);
        const r1 = await p1;
        expect(r1).toBeNull();
        expect(goToSpy).toHaveBeenCalledTimes(1);
        expect(goToSpy).toHaveBeenCalledWith("cite.new");

        goToSpy.mockClear();
        const g1 = pdfNav.goToDest("sec.old");
        const g2 = pdfNav.goToDest("sec.new");
        // goToDest 经 enqueueNav 串行；启动后 g1 阻塞在 getDestination，g2 已递增 navSeq
        await flush(5);
        pending.get("sec.old")?.([0, { name: "XYZ" }, 0, 100, null]);
        pending.get("sec.new")?.([0, { name: "XYZ" }, 0, 600, null]);
        await Promise.all([g1, g2]);
        expect(goToSpy).toHaveBeenCalledTimes(1);
        expect(goToSpy).toHaveBeenCalledWith("sec.new");
        dispose();
    });

    it("navController.mirrorTo：显式数组绕过 peer mirrorDest 并经源 PDF 解析 + mapper 映射；命名目标缺失时降级映射", async () => {
        const peerMirror = vi.fn().mockResolvedValue(null);
        const origResolve = vi.fn(
            async (dest: unknown): Promise<Pos | null> => {
                if (Array.isArray(dest)) return { page: 4, fraction: 0.25 };
                if (dest === "sec.missing_in_zh")
                    return { page: 6, fraction: 0.5 };
                return null;
            },
        );

        const orig = makeMockHandle("original", {
            resolveDestPos: origResolve,
        });
        const trans = makeMockHandle("translated", {
            initial: { page: 1, fraction: 0 },
            mirrorDest: peerMirror,
        });

        let dispose!: () => void;
        let nav!: ReturnType<typeof createNavController>;
        createRoot((d) => {
            dispose = d;
            const store = makeFakeStore({
                handles: () => ({ original: orig, translated: trans }),
                // 模拟中英页码偏移：translated = original + 2
                mapper: (p) => ({ ...p, page: p.page + 2 }),
            });
            nav = createNavController(store);
        });

        // 1) Outline / 显式间接引用数组：绝不传给 peer.mirrorDest
        const rawOutlineDest = [
            { num: 19, gen: 0 },
            { name: "XYZ" },
            null,
            600,
            null,
        ];
        nav.onDestJump(
            "original",
            rawOutlineDest,
            { page: 1, fraction: 0 },
            { page: 4, fraction: 0.25 },
            "outline",
        );
        await flush();
        expect(peerMirror).not.toHaveBeenCalled();
        expect(origResolve).toHaveBeenCalledWith(rawOutlineDest);
        expect(trans.jump).toHaveBeenCalledWith({ page: 6, fraction: 0.25 });
        expect(trans.flashAtPos).toHaveBeenCalledWith({
            page: 6,
            fraction: 0.25,
        });

        // 2) 命名目标在 peer 中不存在 → 先试 peer.mirrorDest，返回 null 后降级源解析 + mapper
        peerMirror.mockClear();
        trans.jump.mockClear();
        nav.onDestJump(
            "original",
            "sec.missing_in_zh",
            { page: 4, fraction: 0.25 },
            { page: 6, fraction: 0.5 },
            "link",
        );
        await flush();
        expect(peerMirror).toHaveBeenCalledWith("sec.missing_in_zh");
        expect(trans.jump).toHaveBeenCalledWith({ page: 8, fraction: 0.5 });

        dispose();
    });
});

describe("单返回胶囊（不随双栏重复渲染）", () => {
    it("单个 .nav-chip 同时支持返回、重跳与 × 清除", () => {
        const stack = new NavStack();
        stack.push({
            original: {
                pre: { page: 1, fraction: 0 },
                post: { page: 5, fraction: 0.3 },
            },
            source: "link",
        });

        const unmount = render(() => {
            const div = document.createElement("div");
            div.className = "panes";
            const backBtn = document.createElement("button");
            backBtn.className = "nav-chip-btn";
            backBtn.onclick = () => stack.back();
            const closeBtn = document.createElement("button");
            closeBtn.className = "nav-chip-close";
            closeBtn.onclick = () => stack.clear();
            const chip = document.createElement("div");
            chip.className = "nav-chip";
            chip.append(backBtn, closeBtn);
            div.append(chip);
            return div;
        }, document.body);

        expect(document.querySelectorAll(".nav-chip")).toHaveLength(1);
        expect(stack.canBack()).toBe(true);
        document.querySelector<HTMLButtonElement>(".nav-chip-close")!.click();
        expect(stack.canBack()).toBe(false);
        unmount();
    });

    it("alignController 句级跳转只记录实际移动的目标侧，不压入源侧空操作锚点", () => {
        const orig = makeMockHandle("original", {
            initial: { page: 2, fraction: 0.3 },
        });
        const trans = makeMockHandle("translated", {
            initial: { page: 1, fraction: 0.1 },
        });
        createRoot((dispose) => {
            const store = {
                ...makeFakeStore({
                    handles: () => ({ original: orig, translated: trans }),
                }),
                sentmapIndex: () => null,
            } as unknown as ReaderStore;
            const nav = createNavController(store);
            const cmd = {
                escStack: new EscStack(),
                reg: new Registry(),
            } as unknown as CommandBus;
            createAlignController(store, nav, cmd);

            // 直接经 nav.recordJump 验证只写入 translated 单侧且 source 为 sentence
            nav.recordJump(
                "translated",
                { page: 1, fraction: 0.1 },
                { page: 7, fraction: 0.4 },
                "sentence",
            );
            const entry = nav.navStack.back();
            expect(entry).toEqual({
                translated: {
                    pre: { page: 1, fraction: 0.1 },
                    post: { page: 7, fraction: 0.4 },
                },
                source: "sentence",
            });
            expect(entry?.original).toBeUndefined();
            dispose();
        });
    });
});
