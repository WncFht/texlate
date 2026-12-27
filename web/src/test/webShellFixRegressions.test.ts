// @vitest-environment jsdom
// Track W1 回归测试：
//  1. base.css / palette.ts —— html[data-theme] 提权 + inline colorScheme 防 pdf_viewer.css 渗漏
//  2. App.tsx / arxivId.ts —— parseHash %2F 解码、精确路由段匹配、hjfy.top 前缀识别
//  3. Route ErrorBoundary —— hashchange 自动复位、恢复链接可用且顶导航存活
//  4. ChannelsPanel / ChannelDrawer / SortModal / ModelTable —— 弹层内联错误、× 禁用与 fetchSt 清理、onDragEnd、仅删可见勾选项
//  5. Discover —— 模块级 loading/failed 防并发与空去重终止翻页
//  6. taskStore / TaskRow / TaskList —— 删除防复活、ensureFresh 短退避、当前阅读页静音 toast、TaskRow preventDefault、精确 hash 删除回跳
//  7. Settings / SuggestList / home/health / api/rest —— 加载失败锁保存、SuggestList 点击收起、health 快速重挂自愈、taskId 编码与 abort listener 清理

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    snapshot: vi.fn(),
    deleteTask: vi.fn(),
    health: vi.fn(),
    getSettings: vi.fn(),
    putSettings: vi.fn(),
    getChannels: vi.fn(),
    putChannels: vi.fn(),
    setChannelRoute: vi.fn(),
    getChannelPresets: vi.fn(),
    probeChannel: vi.fn(),
    discoverFeed: vi.fn(),
    discoverSearch: vi.fn(),
    openTaskEvents: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks);
});

import { ApiError, type Channel, type DiscoverPaper } from "../api/client";
import * as router from "../router";
import { parseHash } from "../router";
import ChannelsPanel from "../channels/ChannelsPanel";
import ModelTable from "../channels/ModelTable";
import SortModal from "../channels/SortModal";
import TaskRow from "../components/TaskRow";
import { createHomeHealth } from "../home/health";
import { parseArxivId } from "../home/search";
import { createHomeSuggest } from "../home/search";
import SuggestList from "../home/SuggestList";
import { t } from "../i18n";
import Discover from "../pages/Discover";
import Settings from "../pages/Settings";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";
import { toast } from "../stores/toastStore";
import { applyPaletteChrome } from "../theme/palette";
import { handlersOf, mkChannel, mkSnap, trackWatches } from "./_taskkit";
import { mountToBody } from "./helpers";

/** fakeTimers 下兼容的沉降工具（避免 _taskkit.flush 的 setTimeout(0) 挂死） */
const flush = async () => {
    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();
    await Promise.resolve();
};

const snap = mkSnap();
const used: string[] = [];
trackWatches(used, taskStore);

const localHealth = {
    ok: true,
    version: "1.0",
    commit: "abc",
    started_at: "2026-01-01T00:00:00Z",
    data_dir: "/tmp",
    compilers: { babeldoc: true, "hjfy-pdflatex": true, xelatex: true },
};

const mkChannelRow = (id: string, name: string, priority = 10): Channel => ({
    id,
    name,
    preset: "custom",
    base_url: `https://example.com/${id}`,
    protocol: "auto",
    models: [
        {
            model: "m1",
            redirect_model: "",
            enabled: true,
            max_concurrency: null,
            reasoning_effort: "",
        },
    ],
    priority,
    max_concurrency: null,
    enabled: true,
    has_api_key: true,
    key_env: "",
    has_env_key: false,
    last_probe: null,
});

beforeEach(() => {
    vi.useFakeTimers();
    for (const m of Object.values(mocks)) m.mockReset();
    mocks.tasks.mockResolvedValue([]);
    mocks.deleteTask.mockResolvedValue(undefined);
    mocks.health.mockResolvedValue(localHealth);
    mocks.getSettings.mockResolvedValue({
        target_lang: "zh-CN",
        concurrency: 3,
        engine: "auto",
        context_guidance: true,
    });
    mocks.putSettings.mockResolvedValue({});
    mocks.getChannels.mockResolvedValue({
        channels: [],
        route: { channel_id: "auto", model: "" },
        active_id: "",
        active_model: "",
        cooling: [],
    });
    mocks.getChannelPresets.mockResolvedValue({ presets: [] });
    mocks.openTaskEvents.mockImplementation(() => ({
        closed: false,
        close: vi.fn(),
    }));
    toast.clear();
    window.location.hash = "#/";
    router.resetRouterForTest();
    sessionStorage.clear();
});

afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    toast.clear();
});

describe("P0: 主题 color-scheme 防渗漏", () => {
    it("base.css 使用 html[data-theme=...] 提升优先级压过 pdf_viewer.css 的 :root", () => {
        const css = readFileSync(
            resolve(process.cwd(), "src/styles/base.css"),
            "utf8",
        );
        expect(css).toContain('html[data-theme="dark"]');
        expect(css).toContain('html[data-theme="light"]');
    });

    it("palette.applyPaletteChrome 在无自定义色板时仍显式设置 inline colorScheme", () => {
        settingsStore.setPaperTheme("none");
        const el = document.documentElement;
        applyPaletteChrome(el);
        expect(
            el.style.colorScheme === "light" || el.style.colorScheme === "dark",
        ).toBe(true);
        settingsStore.setPaperTheme("auto");
    });
});

describe("P1: parseHash 与 hjfy.top 前缀", () => {
    it("parseHash 支持编码斜杠 %2F 与精确段匹配", () => {
        expect(parseHash("#/arxiv/math%2F0601234")).toEqual({
            page: "home",
            arxivId: "math/0601234",
        });
        expect(parseHash("#/tasks-extra")).toEqual({ page: "home" });
        expect(parseHash("#/discoveries")).toEqual({ page: "home" });
        expect(parseHash("#/settings-foo")).toEqual({ page: "home" });
        expect(parseHash("#/tasks?q=1")).toEqual({ page: "tasks", query: "1" });
        const library = {
            page: "tasks",
            query: "benchmark 翻译 & test",
        } as const;
        expect(parseHash(router.hrefOf(library))).toEqual(library);
        expect(parseHash("#/discover/hot")).toEqual({ page: "discover" });
        expect(parseHash("#/settings/channels")).toEqual({ page: "settings" });
        expect(parseHash("#/reader/t_1?seq=4&from=tasks")).toEqual({
            page: "reader",
            taskId: "t_1",
            seq: 4,
            from: "tasks",
        });
    });

    it("parseArxivId 识别 hjfy.top/arxiv/ URL", () => {
        expect(parseArxivId("https://hjfy.top/arxiv/2606.07082")).toBe(
            "2606.07082",
        );
        expect(parseArxivId("https://hjfy.top/arxiv/math.GT/0309136v2")).toBe(
            "math/0309136v2",
        );
    });
});

describe("P0: Channels 弹层内联错误与交互修复", () => {
    it("SortModal 错误在弹窗内部显示且拖拽取消后清理 dragIdx", () => {
        const onReorder = vi.fn();
        mountToBody(() =>
            SortModal({
                ids: ["c1", "c2"],
                channels: [
                    mkChannelRow("c1", "A", 20),
                    mkChannelRow("c2", "B", 10),
                ],
                busy: false,
                error: "排序保存失败",
                onReorder,
                onSave: vi.fn(),
                onClose: vi.fn(),
            }),
        );
        const alert = document.body.querySelector(
            "dialog.tx-dialog [role='alert']",
        );
        expect(alert?.textContent).toBe("排序保存失败");

        const items =
            document.body.querySelectorAll<HTMLLIElement>(".ch-sort-item");
        items[0].dispatchEvent(new Event("dragstart", { bubbles: true }));
        items[0].dispatchEvent(new Event("dragend", { bubbles: true }));
        items[1].dispatchEvent(new Event("drop", { bubbles: true }));
        expect(onReorder).not.toHaveBeenCalled();
    });

    it("ChannelsPanel 删除失败时错误在 alertdialog 内部呈现", async () => {
        const c1 = mkChannelRow("c1", "Primary");
        mocks.getChannels.mockResolvedValue({
            channels: [c1],
            route: { channel_id: "auto", model: "" },
            active_id: "c1",
            active_model: "m1",
            cooling: [],
        });
        mocks.putChannels.mockRejectedValueOnce(new ApiError(500, "disk full"));
        mountToBody(() => ChannelsPanel());
        await flush();

        const delBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>("button"),
        ].find((b) => b.textContent === t.settings.channels.del)!;
        delBtn.click();
        await flush();

        const confirmBtn = document.body.querySelector<HTMLButtonElement>(
            "dialog.tx-dialog .tx-confirm-foot .btn-primary",
        )!;
        confirmBtn.click();
        await flush();

        const alert = document.body.querySelector(
            "dialog.tx-dialog [role='alert']",
        );
        expect(alert?.textContent).toContain("disk full");
    });

    it("ModelTable 过滤后批删仅移除当前可见的已勾选模型", () => {
        const onChange = vi.fn();
        mountToBody(() =>
            ModelTable({
                models: [
                    { model: "alpha-1", enabled: true },
                    { model: "beta-2", enabled: true },
                ],
                baseUrl: "https://example.com",
                fetching: false,
                modelStatus: () => null,
                onChange,
                onFetch: vi.fn(),
                onExport: vi.fn(),
            }),
        );
        const rowChecks = document.body.querySelectorAll<HTMLInputElement>(
            "tbody .ch-cb input[type='checkbox']",
        );
        rowChecks[0].click();
        rowChecks[1].click();

        const search =
            document.body.querySelector<HTMLInputElement>(".ch-th-search")!;
        search.value = "alpha";
        search.dispatchEvent(new Event("input", { bubbles: true }));

        const delBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(
                ".ch-mbatch button",
            ),
        ].find((b) => b.textContent === t.settings.channels.batchDel)!;
        delBtn.click();

        expect(onChange).toHaveBeenCalledWith([
            { model: "beta-2", enabled: true },
        ]);
    });
});

describe("P1: Discover 模块状态与翻页空去重", () => {
    it("翻页返回全重复条目时置 endFeed 隐藏加载更多", async () => {
        const page1: DiscoverPaper[] = Array.from({ length: 24 }, (_, i) => ({
            universal_paper_id: `2501.${String(i).padStart(5, "0")}`,
            title: `P${i}`,
        }));
        mocks.discoverFeed
            .mockResolvedValueOnce({ papers: page1 })
            .mockResolvedValueOnce({ papers: page1 });

        mountToBody(() => Discover());
        await flush();

        const moreBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(
                ".disc-more button",
            ),
        ].find((b) => b.textContent === t.discover.loadMore)!;
        expect(moreBtn).toBeTruthy();
        moreBtn.click();
        await flush();

        expect(document.body.querySelectorAll(".disc-more button").length).toBe(
            0,
        );
    });
});

describe("P1: taskStore 防复活 / 短退避 / 静音 toast", () => {
    it("删除完成前发起的在途 refresh() 不会复活已删任务", async () => {
        let resolveStale!: (v: ReturnType<typeof snap>[]) => void;
        mocks.tasks
            .mockResolvedValueOnce([
                snap("keep1", "done"),
                snap("del1", "done"),
            ])
            .mockImplementationOnce(
                () => new Promise((r) => (resolveStale = r)),
            );
        await taskStore.refresh();

        const inflight = taskStore.refresh();
        await taskStore.remove("del1");
        resolveStale([snap("keep1", "done"), snap("del1", "done")]);
        await inflight;

        expect(taskStore.task("del1")).toBeUndefined();
        expect(taskStore.task("keep1")).toBeDefined();
    });

    it("乱序旧 refresh #1 在新 refresh #2 清空 removedIds 后落定，仍不会复活已删任务", async () => {
        let resolveSlow1!: (v: ReturnType<typeof snap>[]) => void;
        let resolveFast2!: (v: ReturnType<typeof snap>[]) => void;
        mocks.tasks
            .mockResolvedValueOnce([
                snap("keep2", "done"),
                snap("del2", "done"),
            ])
            .mockImplementationOnce(
                () => new Promise((r) => (resolveSlow1 = r)),
            )
            .mockImplementationOnce(
                () => new Promise((r) => (resolveFast2 = r)),
            );
        await taskStore.refresh();

        const refresh1 = taskStore.refresh();
        await taskStore.remove("del2");
        const refresh2 = taskStore.refresh();

        // refresh #2 先返回并修剪 removedIds
        resolveFast2([snap("keep2", "done")]);
        await refresh2;
        expect(taskStore.task("del2")).toBeUndefined();

        // 迟到的 refresh #1 仍携带 del2，但序号过期，须被整体丢弃
        resolveSlow1([snap("keep2", "done"), snap("del2", "done")]);
        await refresh1;

        expect(taskStore.task("del2")).toBeUndefined();
        expect(taskStore.task("keep2")).toBeDefined();
    });

    it("ensureFresh 失败后只退避 3s 而非锁死 30s", async () => {
        mocks.tasks.mockRejectedValueOnce(new Error("offline"));
        await taskStore.ensureFresh(30_000);
        const callsAfterFail = mocks.tasks.mock.calls.length;

        // 2s 内仍受退避保护
        await vi.advanceTimersByTimeAsync(2_000);
        await taskStore.ensureFresh(30_000);
        expect(mocks.tasks.mock.calls.length).toBe(callsAfterFail);

        // 超过 3s 后允许重试
        mocks.tasks.mockResolvedValueOnce([]);
        await vi.advanceTimersByTimeAsync(1_500);
        await taskStore.ensureFresh(30_000);
        expect(mocks.tasks.mock.calls.length).toBe(callsAfterFail + 1);
    });

    it("前台正停留在 #/reader/{id} 时静音该任务的完成 toast", async () => {
        mocks.openTaskEvents.mockReset().mockImplementation(() => mkChannel());
        mocks.tasks.mockResolvedValueOnce([snap("r_stay", "translating")]);
        used.push("r_stay");
        window.location.hash = "#/reader/r_stay";
        await taskStore.refresh();
        taskStore.watch("r_stay");

        handlersOf(mocks, 0).done?.({
            status: "done",
            artifacts: {},
            stats: {},
        });
        expect(toast.toasts()).toHaveLength(0);
    });

    it("TaskRow 左键点击调用 preventDefault 并通过 router.navigate 跳转", () => {
        const navSpy = vi.spyOn(router, "navigate");
        mountToBody(() =>
            TaskRow({
                task: snap("row1", "done"),
                now: () => Date.now(),
                acting: () => null,
                deleting: () => null,
                cleaning: () => false,
                retryMenu: () => null,
                setRetryMenu: vi.fn(),
                onCancel: vi.fn(),
                onRetry: vi.fn(),
                onDelete: vi.fn(),
            }),
        );
        const link =
            document.body.querySelector<HTMLAnchorElement>("a.task-row")!;
        const ev = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            button: 0,
        });
        link.dispatchEvent(ev);
        expect(ev.defaultPrevented).toBe(true);
        expect(navSpy).toHaveBeenCalledWith("#/reader/row1", {
            replace: undefined,
        });
        navSpy.mockRestore();
    });
});

describe("P1: Settings / SuggestList / home/health / api/rest", () => {
    it("Settings 加载失败时禁用 fieldset 与提交按钮，防止覆盖服务端默认值", async () => {
        // 先清空 store 中可能残留的 settings
        mocks.getSettings.mockRejectedValueOnce(new Error("boom"));
        await settingsStore.refresh().catch(() => undefined);
        // 通过直调 Settings 且让 getSettings 失败，同时验证 loadErr() 锁定表单
        mocks.getSettings.mockRejectedValueOnce(new Error("boom"));
        mountToBody(() => Settings());
        await flush();

        const fs = document.body.querySelector<HTMLFieldSetElement>(
            "fieldset.settings-server-fields",
        )!;
        const submit = document.body.querySelector<HTMLButtonElement>(
            'button[type="submit"]',
        )!;
        expect(fs.disabled).toBe(true);
        expect(submit.disabled).toBe(true);
    });

    it("SuggestList 点击翻译按钮会先关闭下拉再跳转（含编码斜杠）", () => {
        const sg = createHomeSuggest({
            alive: () => true,
            fillId: vi.fn(),
        });
        const nav = vi.spyOn(router, "navigate");
        const closeSpy = vi.spyOn(sg, "close");
        // 手动触发一次 search 写入建议
        mocks.discoverSearch.mockResolvedValueOnce([
            { paperId: "math/0601234", title: "Algebra" },
        ]);
        sg.feed("algebra");
        return vi.advanceTimersByTimeAsync(350).then(() => {
            mountToBody(() => SuggestList({ sg }));
            const goBtn =
                document.body.querySelector<HTMLButtonElement>(
                    ".ax-suggest-go",
                )!;
            goBtn.click();
            expect(closeSpy).toHaveBeenCalledTimes(1);
            expect(nav).toHaveBeenCalledWith("#/arxiv/math%2F0601234");
            nav.mockRestore();
        });
    });

    it("home/health 快速卸载重挂载后仍会在失败落定时启动自动复测定时器", async () => {
        let rejectFirst!: () => void;
        mocks.health
            .mockImplementationOnce(
                () =>
                    new Promise(
                        (_r, rej) =>
                            (rejectFirst = () => rej(new Error("down"))),
                    ),
            )
            .mockResolvedValueOnce(localHealth);

        const h1 = createHomeHealth();
        h1.ensure();
        h1.dispose();

        const h2 = createHomeHealth();
        h2.ensure();
        rejectFirst();
        await flush();

        // 等待 30s 自动复测触发第二次请求
        await vi.advanceTimersByTimeAsync(30_000);
        await flush();
        expect(mocks.health).toHaveBeenCalledTimes(2);
        expect(h2.health()?.ok).toBe(true);
        h2.dispose();
    });

    it("api/rest 对 taskId 执行 encodeURIComponent", async () => {
        const fetchMock = vi.fn().mockResolvedValue(
            new Response(JSON.stringify({}), {
                status: 200,
                headers: { "content-type": "application/json" },
            }),
        );
        vi.stubGlobal("fetch", fetchMock);
        const real =
            await vi.importActual<typeof import("../api/rest")>("../api/rest");

        await real.api.snapshot("a/b?c");
        expect(fetchMock.mock.calls[0][0]).toBe("/api/task/a%2Fb%3Fc");
        expect(real.api.fileUrl("a/b", "zh.pdf")).toBe(
            "/api/files/a%2Fb/zh.pdf",
        );
        expect(real.api.refsBibUrl("a/b")).toBe("/api/task/a%2Fb/refs.bib");
    });
});
