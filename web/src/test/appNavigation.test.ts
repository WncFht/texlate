// @vitest-environment jsdom
// 端到端 <App /> 路由、沉浸态顶栏、自卸载 <Link>、ErrorFallback 复位
// 与 taskTransport visibilitychange 生命周期集成测试。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSignal, ErrorBoundary } from "solid-js";
import { render } from "solid-js/web";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    snapshot: vi.fn(),
    files: vi.fn(),
    reader: vi.fn(),
    refsKept: vi.fn(),
    refsLookup: vi.fn(),
    health: vi.fn(),
    getSettings: vi.fn(),
    putSettings: vi.fn(),
    getChannels: vi.fn(),
    getChannelPresets: vi.fn(),
    discoverFeed: vi.fn(),
    discoverSearch: vi.fn(),
    putPosition: vi.fn(),
    cancel: vi.fn(),
    openTaskEvents: vi.fn(),
    shouldThrowPane: (() => false) as () => boolean,
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks);
});

vi.mock("../reader/panes/PdfPane", async () => {
    const { createRenderEffect } = await import("solid-js");
    const { mkPaneStub } = await import("./_sharekit");
    const Stub = mkPaneStub("pdf-pane-stub");
    return {
        default: () => {
            const el = Stub();
            createRenderEffect(() => {
                if (mocks.shouldThrowPane()) throw new Error("pane boom");
            });
            return el;
        },
    };
});
vi.mock("../reader/panes/HtmlPane", async () => ({
    default: (await import("./_sharekit")).mkPaneStub("html-pane-stub"),
}));
vi.mock("../reader/panes/DomPane", async () => ({
    default: (await import("./_sharekit")).mkPaneStub("dom-pane-stub"),
}));

import type { TaskEventHandlers } from "../api/client";
import App from "../App";
import ErrorFallback from "../components/ErrorFallback";
import { t } from "../i18n";
import {
    immersive,
    lastNonReaderHref,
    navigate,
    navSeq,
    parseHash,
    resetRouterForTest,
    route,
} from "../router";
import { POLL_INTERVAL_MS, taskStore } from "../stores/tasks";
import { toast } from "../stores/toastStore";
import { snap } from "./fakes";
import { shareReaderInfo } from "./_sharekit";

const localHealth = {
    ok: true,
    version: "1.0",
    commit: "abc",
    started_at: "2026-01-01T00:00:00Z",
    data_dir: "/tmp",
    compilers: { babeldoc: true, "hjfy-pdflatex": true, xelatex: true },
};

const settle = async (ticks = 10) => {
    for (let i = 0; i < ticks; i++) {
        await new Promise((r) => setTimeout(r, 0));
    }
};

let dispose: (() => void) | undefined;
let origHidden: PropertyDescriptor | undefined;

const setDocHidden = (hidden: boolean) => {
    Object.defineProperty(document, "hidden", {
        configurable: true,
        get: () => hidden,
    });
    document.dispatchEvent(new Event("visibilitychange"));
};

beforeEach(() => {
    origHidden = Object.getOwnPropertyDescriptor(document, "hidden");
    for (const m of Object.values(mocks)) {
        if ("mockReset" in m) m.mockReset();
    }
    mocks.shouldThrowPane = () => false;
    mocks.tasks.mockResolvedValue([
        snap("t1", { status: "done", title: "Alpha Paper" }),
        snap("t2", { status: "translating", title: "Beta Active" }),
    ]);
    mocks.snapshot.mockImplementation((id: string) =>
        Promise.resolve(
            id === "t2"
                ? snap("t2", { status: "translating", title: "Beta Active" })
                : snap(id, { status: "done", title: "Alpha Paper" }),
        ),
    );
    mocks.files.mockResolvedValue({ artifacts: {} });
    mocks.reader.mockImplementation((id: string) =>
        Promise.resolve(shareReaderInfo(id)),
    );
    mocks.refsKept.mockResolvedValue({ keys: [] });
    mocks.refsLookup.mockResolvedValue({ meta: {} });
    mocks.health.mockResolvedValue(localHealth);
    mocks.getSettings.mockResolvedValue({ target_lang: "zh-CN" });
    mocks.putSettings.mockResolvedValue({});
    mocks.getChannels.mockResolvedValue({
        channels: [],
        route: { channel_id: "auto", model: "" },
        active_id: "",
        active_model: "",
        cooling: [],
    });
    mocks.getChannelPresets.mockResolvedValue({ presets: [] });
    mocks.discoverFeed.mockResolvedValue({ papers: [] });
    mocks.discoverSearch.mockResolvedValue([]);
    mocks.putPosition.mockResolvedValue(undefined);
    mocks.cancel.mockResolvedValue(undefined);
    mocks.openTaskEvents.mockImplementation(
        (_id: string, h: TaskEventHandlers) => {
            const ch = {
                closed: false,
                close: vi.fn(() => {
                    if (!ch.closed) {
                        ch.closed = true;
                        h.transport?.("closed", "local");
                    }
                }),
            };
            return ch;
        },
    );
    vi.stubGlobal(
        "fetch",
        vi.fn(() => Promise.resolve(new Response("{}", { status: 404 }))),
    );
    window.location.hash = "#/";
    resetRouterForTest();
    toast.clear();
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    taskStore.unwatch("t1");
    taskStore.unwatch("t2");
    taskStore.unwatch("fg1");
    taskStore.unwatch("fg2");
    taskStore.unwatch("bg1");
    toast.clear();
    document.body.innerHTML = "";
    if (origHidden) Object.defineProperty(document, "hidden", origHidden);
    else delete (document as { hidden?: boolean }).hidden;
    vi.unstubAllGlobals();
    vi.useRealTimers();
    vi.restoreAllMocks();
});

const clickLeft = (el: Element | null | undefined) => {
    if (!el) throw new Error("expected clickable element");
    el.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 }),
    );
};

describe("<App /> 端到端导航与沉浸态顶栏", () => {
    it("贯穿 #/ → #/tasks → TaskRow → #/reader/t1 → 桌面/移动「任务」 → #/discover → #/settings", async () => {
        dispose = render(() => App(), document.body);
        await settle();

        const topnav = () => document.body.querySelector("nav.topnav")!;
        const navLink = (href: string) =>
            document.body.querySelector<HTMLAnchorElement>(
                `nav.topnav a[href="${href}"]`,
            );

        expect(window.location.hash).toBe("#/");
        expect(topnav().classList.contains("hidden")).toBe(false);

        // #/ → #/tasks
        clickLeft(navLink("#/tasks"));
        await settle();
        expect(window.location.hash).toBe("#/tasks");
        expect(route()).toEqual({ page: "tasks" });
        expect(topnav().classList.contains("hidden")).toBe(false);

        // 点击 TaskRow 进入 #/reader/t1（Toolbar 挂载 → immersive=true 隐藏 topnav）
        const row = document.body.querySelector<HTMLAnchorElement>(
            'a.task-row[href="#/reader/t1"]',
        );
        expect(row).not.toBeNull();
        clickLeft(row);
        await vi.waitFor(
            () => {
                expect(
                    document.body.querySelector(".reader-toolbar"),
                ).not.toBeNull();
            },
            { timeout: 5000 },
        );

        expect(window.location.hash).toBe("#/reader/t1");
        expect(immersive()).toBe(true);
        expect(topnav().classList.contains("hidden")).toBe(true);

        // 顶栏「任务」统一收拢至 ⋯ 菜单（避免与 ← 返回重复），点击后返回 #/tasks（Toolbar 卸载 → topnav 恢复）
        expect(
            document.body.querySelector(
                '.reader-toolbar > a.tb-btn[href="#/tasks"]',
            ),
        ).toBeNull();
        clickLeft(
            document.body.querySelector(
                `.reader-toolbar .tb-more-wrap button[aria-haspopup="menu"]`,
            ),
        );
        await settle();
        const menuTasks = document.body.querySelector<HTMLAnchorElement>(
            '.tb-more-wrap .tb-menu a[href="#/tasks"]',
        );
        clickLeft(menuTasks);
        await settle();
        expect(window.location.hash).toBe("#/tasks");
        expect(immersive()).toBe(false);
        expect(topnav().classList.contains("hidden")).toBe(false);

        // 再次进入 #/reader/t1，通过 ⋯ 溢出菜单的「任务」<Link> 返回
        clickLeft(
            document.body.querySelector('a.task-row[href="#/reader/t1"]'),
        );
        await vi.waitFor(() => {
            expect(
                document.body.querySelector(".reader-toolbar"),
            ).not.toBeNull();
        });
        expect(immersive()).toBe(true);
        clickLeft(
            document.body.querySelector(
                `.reader-toolbar .tb-more-wrap button[aria-haspopup="menu"]`,
            ),
        );
        await settle();
        const mobileTasks = document.body.querySelector<HTMLAnchorElement>(
            '.tb-more-wrap .tb-menu a[href="#/tasks"]',
        );
        clickLeft(mobileTasks);
        await settle();
        expect(window.location.hash).toBe("#/tasks");
        expect(immersive()).toBe(false);

        // #/tasks → #/discover → #/settings
        clickLeft(navLink("#/discover"));
        await settle();
        expect(window.location.hash).toBe("#/discover");
        expect(route()).toEqual({ page: "discover" });

        clickLeft(navLink("#/settings"));
        await settle();
        expect(window.location.hash).toBe("#/settings");
        expect(route()).toEqual({ page: "settings" });
    });

    it("进行中任务 t2（TaskProgress）保留 .topnav（非沉浸态）", async () => {
        window.location.hash = "#/reader/t2";
        resetRouterForTest();
        dispose = render(() => App(), document.body);
        await vi.waitFor(() => {
            expect(
                document.body.querySelector(".task-progress"),
            ).not.toBeNull();
        });

        expect(document.body.querySelector(".reader-toolbar")).toBeNull();
        expect(immersive()).toBe(false);
        expect(
            document.body
                .querySelector("nav.topnav")!
                .classList.contains("hidden"),
        ).toBe(false);
    });
});

describe("ToastHost 自卸载 <Link> 导航", () => {
    it("点击 toast「查看」即使同步 dismiss 仍成功跳转 #/reader/t_toast", async () => {
        dispose = render(() => App(), document.body);
        await settle();

        toast.ok("翻译完成", {
            action: { label: t.taskNotify.view, href: "#/reader/t_toast" },
        });
        await settle();

        const actLink = document.body.querySelector<HTMLAnchorElement>(
            ".toast-host a.toast-act",
        );
        expect(actLink).not.toBeNull();
        clickLeft(actLink);
        await settle();

        expect(window.location.hash).toBe("#/reader/t_toast");
        expect(toast.toasts()).toHaveLength(0);
    });
});

describe("ErrorFallback 同 hash 导航与浏览器后退复位", () => {
    it("同 hash #/ 点击 <Link> 与外部 hashchange 均能复位 ErrorBoundary", async () => {
        const [boom, setBoom] = createSignal(true);
        const Broken = () => {
            if (boom()) throw new Error("boom!");
            const el = document.createElement("p");
            el.className = "recovered";
            el.textContent = "OK";
            return el;
        };

        dispose = render(
            () =>
                ErrorBoundary({
                    fallback: (err, reset) => ErrorFallback({ err, reset }),
                    get children() {
                        return Broken();
                    },
                }),
            document.body,
        );
        expect(document.body.querySelector(".reader-fatal")).not.toBeNull();

        // 1. 同 hash #/ 点击恢复链接（navSeq 递增触发复位）
        setBoom(false);
        clickLeft(
            document.body.querySelector<HTMLAnchorElement>(
                '.reader-fatal a[href="#/"]',
            ),
        );
        expect(document.body.querySelector(".recovered")?.textContent).toBe(
            "OK",
        );

        // 2. 再次抛出后，外部浏览器后退（history.replaceState + hashchange）同样复位
        setBoom(true);
        expect(document.body.querySelector(".reader-fatal")).not.toBeNull();
        setBoom(false);
        window.history.replaceState(null, "", "#/tasks");
        window.dispatchEvent(new Event("hashchange"));
        expect(document.body.querySelector(".recovered")?.textContent).toBe(
            "OK",
        );

        // 3. navigate 同 hash 再次复位（模拟点击已激活的 .topnav「翻译」）
        setBoom(true);
        expect(document.body.querySelector(".reader-fatal")).not.toBeNull();
        setBoom(false);
        navigate({ page: "tasks" });
        expect(document.body.querySelector(".recovered")?.textContent).toBe(
            "OK",
        );
    });

    it("Reader 在 setImmersive(true) 后抛错时恢复 .topnav，点击 .topnav 链接复位 ErrorFallback", async () => {
        const [boom, setBoom] = createSignal(false);
        mocks.shouldThrowPane = boom;

        window.location.hash = "#/reader/t1";
        resetRouterForTest();
        dispose = render(() => App(), document.body);
        await vi.waitFor(() => {
            expect(
                document.body.querySelector(".reader-toolbar"),
            ).not.toBeNull();
        });

        const topnav = () => document.body.querySelector("nav.topnav")!;
        expect(immersive()).toBe(true);
        expect(topnav().classList.contains("hidden")).toBe(true);

        // Toolbar 已挂载并进入沉浸态后，子组件 PdfPane 抛错 → ErrorBoundary 卸载 Toolbar → topnav 恢复
        setBoom(true);
        await settle();
        expect(document.body.querySelector(".reader-fatal")).not.toBeNull();
        expect(immersive()).toBe(false);
        expect(topnav().classList.contains("hidden")).toBe(false);

        // 点击恢复后的 .topnav 链接应退出 ErrorFallback 并渲染目标页
        setBoom(false);
        clickLeft(
            topnav().querySelector<HTMLAnchorElement>('a[href="#/tasks"]'),
        );
        await settle();
        expect(window.location.hash).toBe("#/tasks");
        expect(document.body.querySelector(".reader-fatal")).toBeNull();
        expect(route()).toEqual({ page: "tasks" });
    });
});

describe("router navSeq 去重与 parseHash 边界", () => {
    it("跨 hash navigate() 即使随后收到浏览器回显的 hashchange + popstate，navSeq 仍只递增 1 次", () => {
        const before = navSeq();
        navigate({ page: "tasks" });
        expect(window.location.hash).toBe("#/tasks");
        expect(navSeq()).toBe(before + 1);

        window.dispatchEvent(new Event("hashchange"));
        window.dispatchEvent(new Event("popstate"));
        expect(navSeq()).toBe(before + 1);
    });

    it("parseHash 剥离 fragment、校验 seq/from、统一段边界且未知 hash 回退 #/", () => {
        expect(parseHash("#/reader/t1?seq=42&from=prev_1#frag")).toEqual({
            page: "reader",
            taskId: "t1",
            seq: 42,
            from: "prev_1",
        });
        expect(
            parseHash("#/reader/t1?seq=999999999999999999999999&from=bad!id"),
        ).toEqual({
            page: "reader",
            taskId: "t1",
        });
        expect(parseHash("#/tasks#section")).toEqual({ page: "tasks" });
        expect(parseHash("#/discover#section")).toEqual({ page: "discover" });
        expect(parseHash("#/settings#section")).toEqual({ page: "settings" });

        navigate("#/unknown-route");
        expect(route()).toEqual({ page: "home" });
        expect(lastNonReaderHref()).toBe("#/");
    });
});

describe("taskTransport visibilitychange 与非 pin 零 SSE", () => {
    it("hidden 时 local close SSE 并降级列表轮询；visible 时恢复 SSE 并补拍 tickList", async () => {
        vi.useFakeTimers();
        mocks.tasks.mockResolvedValue([
            snap("bg1", { status: "translating", updated_at: 50 }),
            snap("fg1", { status: "translating", updated_at: 40 }),
        ]);

        // 非 pin 任务绝不开 SSE
        await taskStore.refresh();
        expect(mocks.openTaskEvents).not.toHaveBeenCalled();

        // pin 聚焦 fg1 打开唯一 SSE
        taskStore.watch("fg1");
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(1);
        expect(mocks.openTaskEvents.mock.calls[0][0]).toBe("fg1");
        const firstCh = mocks.openTaskEvents.mock.results[0].value as {
            close: ReturnType<typeof vi.fn>;
        };

        // 页面切后台 → local close fg1 SSE 并临时并入列表轮询
        mocks.tasks.mockClear();
        setDocHidden(true);
        expect(firstCh.close).toHaveBeenCalledTimes(1);
        expect(taskStore.live("fg1")?.transport).toBe("polling");
        expect(mocks.snapshot).not.toHaveBeenCalled(); // 非远端终拒，零探活

        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(mocks.tasks).toHaveBeenCalled();

        // 页面切回前台 → 恢复 fg1 SSE 并补拍 listPolled（含 bg1）
        mocks.tasks.mockClear();
        setDocHidden(false);
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(2);
        expect(mocks.openTaskEvents.mock.calls[1][0]).toBe("fg1");
        expect(mocks.tasks).toHaveBeenCalledTimes(1);

        taskStore.unwatch("bg1");
        taskStore.unwatch("fg1");
    });

    it("hidden 期间 pin 任务经 pollListWanted 完成触发 notifyDone；unwatch 后无僵尸 SSE/轮询", async () => {
        vi.useFakeTimers();
        const created: Array<{
            title: string;
            options?: NotificationOptions;
            onclick?: () => void;
        }> = [];
        const focusSpy = vi.spyOn(window, "focus").mockImplementation(() => {});
        class MockNotification {
            static permission: NotificationPermission = "granted";
            title: string;
            options?: NotificationOptions;
            onclick?: () => void;
            constructor(title: string, options?: NotificationOptions) {
                this.title = title;
                this.options = options;
                created.push(this);
            }
        }
        vi.stubGlobal("Notification", MockNotification);

        mocks.tasks.mockResolvedValue([
            snap("fg1", {
                status: "translating",
                title: "Hidden Done Paper",
                last_seq: 1,
            }),
        ]);
        await taskStore.refresh();

        setDocHidden(true);
        taskStore.watch("fg1");
        expect(mocks.openTaskEvents).not.toHaveBeenCalled();

        // 后台完成 → pollListWanted 收敛并触发系统通知
        mocks.tasks.mockResolvedValue([
            snap("fg1", {
                status: "done",
                title: "Hidden Done Paper",
                progress: 100,
                last_seq: 10,
            }),
        ]);
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(created).toHaveLength(1);
        expect(created[0].title).toContain("Hidden Done Paper");

        // Notification.onclick 通过 navigate() 更新 route 与 hash
        created[0].onclick?.();
        expect(focusSpy).toHaveBeenCalledTimes(1);
        expect(window.location.hash).toBe("#/reader/fg1");
        expect(route()).toEqual({ page: "reader", taskId: "fg1" });

        // hidden 期间 watch 再 unwatch fg2 → 零僵尸轮询、恢复可见零僵尸 SSE
        mocks.tasks.mockResolvedValue([
            snap("fg2", {
                status: "translating",
                title: "Cancelled Hidden",
                last_seq: 1,
            }),
        ]);
        taskStore.watch("fg2");
        await Promise.resolve();
        taskStore.unwatch("fg2");

        mocks.tasks.mockClear();
        mocks.openTaskEvents.mockClear();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 3);
        expect(mocks.tasks).not.toHaveBeenCalled();

        setDocHidden(false);
        expect(mocks.openTaskEvents).not.toHaveBeenCalled();
        expect(mocks.tasks).not.toHaveBeenCalled();
    });
});
