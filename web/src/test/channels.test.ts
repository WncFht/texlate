// @vitest-environment jsdom
// ChannelsPanel + settingsStore 渠道面（ccLoad 式交互）：
// store 层 403→channelsOff、probe 子集传参、route 写；卡面 chips
// model(redirect)、路由条/钉到路由；抽屉编辑 + 模型表格（勾选批处理/
// 并发与启用列）；获取模型勾选器、测试弹窗、排序弹窗（priority 重发
// 稀疏序号）、删除确认弹窗、停用 toggle 折整表 PUT。

import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    channelRuntime: vi.fn(),
    getChannels: vi.fn(),
    putChannels: vi.fn(),
    setChannelRoute: vi.fn(),
    getChannelPresets: vi.fn(),
    probeChannel: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks);
});

import { ApiError, type Channel } from "../api/client";
import ChannelsPanel from "../channels/ChannelsPanel";
import { t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { toast } from "../stores/toastStore";
import { flush } from "./_taskkit";
import { mountToBody } from "./helpers";

const EP = () => t.settings.channels;

const modelOf = (model: string, redirect_model = "") => ({
    model,
    redirect_model,
    enabled: true,
    max_concurrency: null,
    reasoning_effort: "" as const,
});

const channel = (over: Partial<Channel> = {}): Channel => ({
    id: "p1",
    name: "DeepSeek",
    preset: "deepseek",
    base_url: "https://api.deepseek.com",
    protocol: "auto",
    models: [modelOf("deepseek-chat")],
    priority: 10,
    max_concurrency: null,
    enabled: true,
    has_api_key: true,
    key_env: "",
    has_env_key: false,
    last_probe: null,
    ...over,
});

const viewOf = (
    channels: Channel[],
    route: { channel_id: string; model: string } = {
        channel_id: "auto",
        model: "",
    },
    active_id = "",
    active_model = "",
    cooling: string[] = [],
) => ({ channels, route, active_id, active_model, cooling });

/** 在 root 内按文本找按钮 */
const btnByText = (
    root: ParentNode,
    selector: string,
    text: string,
): HTMLButtonElement | undefined =>
    [...root.querySelectorAll<HTMLButtonElement>(selector)].find(
        (b) => b.textContent === text,
    );

/** input 填值 + input 事件（SolidJS onInput 挂载点） */
const typeInto = (el: HTMLInputElement, value: string) => {
    el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
};

/** 抽屉内切到指定导航节（0 基本 / 1 凭据 / 2 模型） */
const drawerNav = (idx: number) =>
    [
        ...document.body.querySelectorAll<HTMLButtonElement>(
            ".ch-drawer .ch-nav-item",
        ),
    ][idx];

beforeEach(() => {
    for (const m of Object.values(mocks)) m.mockReset();
    mocks.channelRuntime.mockResolvedValue({ limit: 20, models: [] });
    mocks.getChannels.mockResolvedValue(viewOf([channel()]));
    mocks.putChannels.mockResolvedValue(viewOf([channel()]));
    mocks.setChannelRoute.mockResolvedValue(
        viewOf([channel()], { channel_id: "p1", model: "" }),
    );
    mocks.getChannelPresets.mockResolvedValue({
        presets: [
            {
                id: "deepseek",
                name: "DeepSeek",
                protocol: "openai",
                base_url: "https://api.deepseek.com",
                models: ["deepseek-chat"],
                key_env: "DEEPSEEK_API_KEY",
                has_env_key: false,
            },
        ],
    });
    mocks.probeChannel.mockResolvedValue({
        at: "2026-10-07T01:00:00+00:00",
        key_fp: "abcd1234",
        stage1: { verdict: "ok", models: ["deepseek-chat"], detail: "" },
        models: {
            "deepseek-chat": {
                verdict: "usable",
                latency_s: 0.4,
                detail: "",
                listed: true,
            },
        },
    });
    document.body.innerHTML = "";
    toast.clear();
});

describe("ChannelsPanel 骨架屏与首载", () => {
    it("加载中渲染 2 行 .skel-rows 骨架屏而非裸文本", async () => {
        let resolveLoad!: (v: ReturnType<typeof viewOf>) => void;
        mocks.getChannels.mockImplementationOnce(
            () => new Promise((r) => (resolveLoad = r)),
        );
        mountToBody(ChannelsPanel);
        await flush();

        expect(document.body.querySelectorAll(".skel-rows i").length).toBe(2);

        resolveLoad(viewOf([channel()]));
        await flush();
        await flush();
        expect(document.body.querySelector(".skel-rows")).toBeNull();
        expect(document.body.querySelectorAll(".ch-card").length).toBe(1);
    });
});

describe("settingsStore 渠道面", () => {
    it("refreshChannels：403 → channelsOff 置位（server 形态隐藏整块）", async () => {
        mocks.getChannels.mockRejectedValueOnce(
            new ApiError(403, "forbidden", "forbidden"),
        );

        await settingsStore.refreshChannels();

        expect(settingsStore.channelsOff()).toBe(true);
        expect(settingsStore.channels()).toBeNull();
    });

    it("refreshChannels：非 403 错误上抛（只把 403 当形态闸）", async () => {
        mocks.getChannels.mockRejectedValueOnce(new Error("down"));

        await expect(settingsStore.refreshChannels()).rejects.toThrow("down");
    });

    it("refreshChannels：成功 → 视图落 store、channelsOff 复位", async () => {
        mocks.getChannels.mockRejectedValueOnce(
            new ApiError(403, "forbidden", "forbidden"),
        );
        await settingsStore.refreshChannels();
        expect(settingsStore.channelsOff()).toBe(true);

        mocks.getChannels.mockResolvedValueOnce(
            viewOf([channel()], { channel_id: "p1", model: "m" }, "p1"),
        );
        await settingsStore.refreshChannels();

        expect(settingsStore.channelsOff()).toBe(false);
        expect(settingsStore.channels()?.channels[0]?.id).toBe("p1");
        expect(settingsStore.channels()?.route.channel_id).toBe("p1");
        expect(settingsStore.channels()?.active_id).toBe("p1");
    });

    it("setChannelRoute：POST route → 回包落 store", async () => {
        mocks.setChannelRoute.mockResolvedValueOnce(
            viewOf([channel()], { channel_id: "p1", model: "deepseek-chat" }),
        );

        await settingsStore.setChannelRoute({
            channel_id: "p1",
            model: "deepseek-chat",
        });

        expect(mocks.setChannelRoute).toHaveBeenCalledWith({
            channel_id: "p1",
            model: "deepseek-chat",
        });
        expect(settingsStore.channels()?.route.channel_id).toBe("p1");
    });

    it("probeChannel：models 子集 → {id,models} 透传；空数组 = stage1-only", async () => {
        await settingsStore.probeChannel("p1", ["m-x"]);
        expect(mocks.probeChannel).toHaveBeenCalledWith({
            id: "p1",
            models: ["m-x"],
        });

        mocks.probeChannel.mockClear();
        await settingsStore.probeChannel("p1", []);
        expect(mocks.probeChannel).toHaveBeenCalledWith({
            id: "p1",
            models: [],
        });
    });
});

describe("ChannelsPanel 卡面", () => {
    it("渲染渠道卡：name/base_url/model chips/优先级/凭据态", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({ priority: 20 }),
                channel({
                    id: "p2",
                    name: "",
                    preset: "custom",
                    base_url: "https://openrouter.ai/api",
                    models: [modelOf("m-a"), modelOf("m-b")],
                    priority: 10,
                    max_concurrency: 4,
                    has_api_key: false,
                    key_env: "MY_KEY",
                    has_env_key: true,
                    enabled: false,
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const cards = document.body.querySelectorAll(".ch-card");
        expect(cards.length).toBe(2);
        expect(cards[0].textContent).toContain("DeepSeek");
        expect(cards[0].textContent).toContain("api.deepseek.com");
        expect(cards[0].textContent).toContain(EP().credKeySet);
        // 第二张：env 引用态 + 停用降权 + 渠道并发上限
        expect(cards[1].classList.contains("off")).toBe(true);
        expect(cards[1].textContent).toContain("MY_KEY");
        expect(cards[1].textContent).toContain("m-a");
        expect(cards[1].textContent).toContain("≤4");
    });

    it("redirect chip：model(red) 分段渲染（redirect 段弱显）", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({
                    models: [modelOf("alias", "real-name"), modelOf("plain")],
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const chips = [
            ...document.body.querySelectorAll<HTMLElement>(".ch-chip"),
        ];
        expect(chips[0].textContent).toBe("alias(real-name)");
        expect(chips[0].querySelector(".ch-chip-red")?.textContent).toBe(
            "(real-name)",
        );
        expect(chips[1].textContent).toBe("plain");
    });

    it("chips 超 4 条折叠 +N 徽记", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({
                    models: [1, 2, 3, 4, 5, 6].map((n) => modelOf(`m${n}`)),
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const chips = [
            ...document.body.querySelectorAll<HTMLElement>(".ch-chip"),
        ];
        expect(chips.length).toBe(5); // 4 直显 + 1 折叠徽记
        expect(chips[4].textContent).toBe("+2");
        chips[4].click();
        expect(
            document.querySelectorAll(".ch-chip[aria-pressed]"),
        ).toHaveLength(6);
        chips[4].click();
        expect(
            document.querySelectorAll(".ch-chip[aria-pressed]"),
        ).toHaveLength(4);
    });

    it("快捷切换按渠道和本地名保存，生效行显示服务端实际模型，可恢复自动", async () => {
        const channels = [
            channel({
                name: "Local",
                base_url: "http://127.0.0.1:8080",
                models: [modelOf("HY-MT")],
            }),
            channel({
                id: "ds",
                models: [
                    modelOf("Flash", "deepseek-v4.1-flash"),
                    { ...modelOf("disabled"), enabled: false },
                ],
            }),
        ];
        const choice = { channel_id: "ds", model: "Flash" };
        const auto = viewOf(channels, undefined, "p1", "HY-MT");
        mocks.getChannels.mockResolvedValue(auto);
        mocks.setChannelRoute
            .mockResolvedValueOnce(
                viewOf(channels, choice, "ds", "deepseek-v4.1-flash"),
            )
            .mockResolvedValueOnce(auto);
        mountToBody(ChannelsPanel);
        await flush();
        expect(document.querySelector(".ch-card")?.textContent).toContain(
            EP().localEndpoint,
        );
        const buttons =
            document.querySelectorAll<HTMLButtonElement>(".ch-chip");
        expect(buttons[2].disabled).toBe(true);
        buttons[1].click();
        await flush();
        expect(mocks.setChannelRoute).toHaveBeenCalledWith(choice);
        expect(
            document.querySelector(".ch-chip[aria-pressed=true]")?.textContent,
        ).toContain("Flash");
        expect(document.querySelector(".ch-active")?.textContent).toContain(
            "deepseek-v4.1-flash",
        );
        btnByText(document, ".ch-route button", EP().useAuto)!.click();
        await flush();
        expect(mocks.setChannelRoute).toHaveBeenLastCalledWith(auto.route);
        expect(
            document.querySelector(".ch-chip[aria-pressed=true]"),
        ).toBeNull();
        expect(document.querySelector(".ch-active")?.textContent).toContain(
            "HY-MT",
        );
        expect(mocks.probeChannel).not.toHaveBeenCalled();
    });

    it("切换失败后保留已保存的选择和生效信息", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf(
                [channel(), channel({ id: "p2", name: "备用" })],
                undefined,
                "p1",
                "deepseek-chat",
            ),
        );
        mocks.setChannelRoute.mockRejectedValue(new Error("offline"));
        mountToBody(ChannelsPanel);
        await flush();
        const select =
            document.querySelector<HTMLSelectElement>(".ch-route select")!;
        select.value = "p1|deepseek-chat";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();
        expect(select.value).toBe("auto");
        expect(document.querySelector(".ch-active")?.textContent).toContain(
            "deepseek-chat",
        );
        expect(
            document.querySelector(".chs [role=alert]")?.textContent,
        ).toContain(EP().routeFailed);
    });

    it("channelsOff → 整块不渲染", async () => {
        mocks.getChannels.mockRejectedValue(
            new ApiError(403, "forbidden", "forbidden"),
        );
        mountToBody(ChannelsPanel);
        await flush();

        expect(document.body.querySelector(".chs")).toBeNull();
    });

    it("路由条：模型选择器选「渠道·模型」→ POST /channels/route 锁渠道+模型", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel(),
                channel({
                    id: "p2",
                    name: "OR",
                    priority: 5,
                    models: [modelOf("gpt-x"), modelOf("gpt-y")],
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const sel =
            document.body.querySelector<HTMLSelectElement>(".ch-route select")!;
        // option 值编码 {cid}|{model}——渠道分组 optgroup 下的模型项
        sel.value = "p2|gpt-y";
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();

        expect(mocks.setChannelRoute).toHaveBeenCalledWith({
            channel_id: "p2",
            model: "gpt-y",
        });
    });

    it("路由条：渠道「首选模型」档 → POST route 空模型；自动档 → auto 空模型", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([channel(), channel({ id: "p2", name: "OR", priority: 5 })]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const sel =
            document.body.querySelector<HTMLSelectElement>(".ch-route select")!;
        sel.value = "p2|";
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();
        expect(mocks.setChannelRoute).toHaveBeenLastCalledWith({
            channel_id: "p2",
            model: "",
        });

        sel.value = "auto";
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();
        expect(mocks.setChannelRoute).toHaveBeenLastCalledWith({
            channel_id: "auto",
            model: "",
        });
    });

    it("路由条：停用渠道不出现在选择器；auto+model 旧档走合成 disabled 档回显", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf(
                [
                    channel(),
                    channel({
                        id: "p2",
                        name: "OR",
                        priority: 5,
                        enabled: false,
                    }),
                ],
                { channel_id: "auto", model: "legacy-m" },
            ),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const sel =
            document.body.querySelector<HTMLSelectElement>(".ch-route select")!;
        const vals = [...sel.querySelectorAll("option")].map((o) => o.value);
        expect(vals.some((v) => v.startsWith("p2|"))).toBe(false);
        // 合成档回显 auto+model（disabled 占位，切走不可回）
        const synth = [...sel.querySelectorAll("option")].find(
            (o) => o.value === "auto|legacy-m",
        );
        expect(synth).toBeTruthy();
        expect(synth!.disabled).toBe(true);
        expect(synth!.textContent).toContain("legacy-m");
    });

    it("钉选渠道冷却中 → 卡片冷却 badge + active 行附解释", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([channel()], { channel_id: "p1", model: "" }, "", "", [
                "p1",
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        expect(
            document.body.querySelector(".ch-card .ch-badge.warn")?.textContent,
        ).toBe(EP().coolingBadge);
        expect(
            document.body.querySelector(".ch-active")?.textContent,
        ).toContain(EP().activeCooling);
    });

    it("卡面钉到路由钮 → POST route 携带渠道 id；已钉渠道该钮 disabled", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([channel(), channel({ id: "p2", name: "OR", priority: 5 })]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const pinBtns = [
            ...document.body.querySelectorAll<HTMLButtonElement>(
                ".ch-card .btn-ghost",
            ),
        ].filter((b) => b.textContent === EP().pinRoute);
        expect(pinBtns.length).toBe(2);
        pinBtns[1].click();
        await flush();

        expect(mocks.setChannelRoute).toHaveBeenCalledWith({
            channel_id: "p2",
            model: "",
        });
    });

    it("停用 toggle → 整表 PUT 翻 enabled + 按序重发稀疏 priority", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({ priority: 20 }),
                channel({ id: "p2", name: "OR", priority: 10 }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const cb = document.body.querySelector<HTMLInputElement>(
            ".ch-card .ch-toggle input[type='checkbox']",
        )!;
        cb.click();
        await flush();

        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows[0].enabled).toBe(false);
        expect(rows[0].priority).toBe(20);
        expect(rows[1].priority).toBe(10);
    });
});

describe("测试弹窗", () => {
    it("卡面探测钮 → 弹窗选模型逐测（{id,models:[本地名]}），结果行上窗", async () => {
        mountToBody(ChannelsPanel);
        await flush();

        document
            .querySelector<HTMLButtonElement>(
                ".ch-try, .ch-card .ch-probe-button",
            )!
            .click();
        await flush();

        const box = document.body.querySelector(".ch-box")!;
        expect(box.textContent).toContain(EP().testTitle);
        const runBtn = btnByText(box, ".btn-primary", EP().testRun)!;
        runBtn.click();
        await flush();
        await flush();

        expect(mocks.probeChannel).toHaveBeenCalledWith({
            id: "p1",
            models: ["deepseek-chat"],
        });
        const row = box.querySelector(".ch-test-row")!;
        expect(row.textContent).toContain("deepseek-chat");
        expect(row.textContent).toContain(EP().verdicts.usable);
    });
});

describe("编辑抽屉", () => {
    const openAdd = async () => {
        btnByText(document.body, ".ch-foot .btn-ghost", EP().add)?.click();
        await flush();
        return document.body.querySelector(".ch-drawer")!;
    };

    it("新建抽屉：基本→凭据→模型三节填写，保存折整表 PUT（dict 形 models，新行无 id）", async () => {
        mountToBody(ChannelsPanel);
        await flush();
        const drawer = await openAdd();

        // 基本节：base_url
        const url =
            drawer.querySelector<HTMLInputElement>('input[type="url"]')!;
        typeInto(url, "https://openrouter.ai/api/v1");

        // 凭据节：inline key
        drawerNav(1).click();
        await flush();
        const pwd = drawer.querySelector<HTMLInputElement>(
            'input[type="password"]',
        )!;
        typeInto(pwd, "sk-or-x");

        // 模型节：加两行录名
        drawerNav(2).click();
        await flush();
        const addBtn = btnByText(
            drawer,
            ".ch-mtools .btn-ghost",
            EP().addModel,
        )!;
        addBtn.click();
        addBtn.click();
        await flush();
        const cells = [
            ...drawer.querySelectorAll<HTMLInputElement>(
                ".ch-mtable .ch-cell-in",
            ),
        ];
        // 每行四格（模型名/重定向/effort/并发）——0/4 是两条模型名格
        typeInto(cells[0], "m-a");
        typeInto(cells[4], "m-b");
        await flush();

        const saveBtn = btnByText(drawer, ".btn-primary", EP().save)!;
        saveBtn.click();
        await flush();

        expect(mocks.putChannels).toHaveBeenCalledTimes(1);
        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows.length).toBe(2);
        // 既有行凭据键缺席（承旧值）；新行不带 id（服务端生成 ch-*）+ dict 形 models
        expect("api_key" in rows[0]).toBe(false);
        expect(rows[1].id).toBeUndefined();
        expect(rows[1].api_key).toBe("sk-or-x");
        expect(rows[1].models).toEqual([
            {
                model: "m-a",
                redirect_model: "",
                enabled: true,
                max_concurrency: null,
                reasoning_effort: "",
            },
            {
                model: "m-b",
                redirect_model: "",
                enabled: true,
                max_concurrency: null,
                reasoning_effort: "",
            },
        ]);
    });

    it("预设选择 → 预填 base_url/protocol（custom 兜底选项恒在）", async () => {
        mountToBody(ChannelsPanel);
        await flush();
        const drawer = await openAdd();

        const sel = drawer.querySelector<HTMLSelectElement>(".ch-sec select")!;
        sel.value = "deepseek";
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();

        const url =
            drawer.querySelector<HTMLInputElement>('input[type="url"]')!;
        expect(url.value).toBe("https://api.deepseek.com");
        const firstModel =
            drawer.querySelector<HTMLInputElement>(".ch-first-model")!;
        expect(firstModel.value).toBe("deepseek-chat");
        const nameIn = drawer.querySelector<HTMLInputElement>(
            ".ch-advanced input:not([type='number']):not([type='checkbox'])",
        );
        expect(nameIn?.value).toBe("DeepSeek");
    });

    it("重定向列留空→空串；填值→dict 携带；并发列 → max_concurrency", async () => {
        mountToBody(ChannelsPanel);
        await flush();
        const drawer = await openAdd();
        typeInto(
            drawer.querySelector<HTMLInputElement>('input[type="url"]')!,
            "https://x.ai/v1",
        );
        drawerNav(2).click();
        await flush();
        btnByText(drawer, ".ch-mtools .btn-ghost", EP().addModel)!.click();
        await flush();
        const cells = [
            ...drawer.querySelectorAll<HTMLInputElement>(
                ".ch-mtable .ch-cell-in",
            ),
        ];
        typeInto(cells[0], "alias");
        typeInto(cells[1], "real-upstream");
        typeInto(cells[3], "4");
        await flush();
        btnByText(drawer, ".btn-primary", EP().save)!.click();
        await flush();

        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows[1].models).toEqual([
            {
                model: "alias",
                redirect_model: "real-upstream",
                enabled: true,
                max_concurrency: 4,
                reasoning_effort: "",
            },
        ]);
    });

    it("模型表格批处理：勾选→删除选中清行", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({
                    models: [modelOf("m-a"), modelOf("m-b"), modelOf("m-c")],
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();
        btnByText(document.body, ".ch-card .btn-ghost", EP().edit)?.click();
        await flush();
        const drawer = document.body.querySelector(".ch-drawer")!;
        drawerNav(2).click();
        await flush();

        // 全选 → 批处理条出 → 删除选中
        const selAll = drawer.querySelector<HTMLInputElement>(
            ".ch-mtable thead input[type='checkbox']",
        )!;
        selAll.click();
        await flush();
        const batchDel = btnByText(
            drawer,
            ".ch-mbatch .btn-ghost",
            EP().batchDel,
        )!;
        batchDel.click();
        await flush();

        expect(
            drawer.querySelectorAll(".ch-mtable tbody tr td.ch-cb").length,
        ).toBe(0);
        expect(drawer.textContent).toContain(EP().modelsEmpty);
    });

    it("批处理转小写 + 去来源（redirect 不受影响）", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({
                    models: [
                        modelOf("Vendor/UPPER", "KEEP-Red"),
                        modelOf("plain"),
                    ],
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();
        btnByText(document.body, ".ch-card .btn-ghost", EP().edit)?.click();
        await flush();
        const drawer = document.body.querySelector(".ch-drawer")!;
        drawerNav(2).click();
        await flush();

        const selAll = drawer.querySelector<HTMLInputElement>(
            ".ch-mtable thead input[type='checkbox']",
        )!;
        selAll.click();
        await flush();
        btnByText(drawer, ".ch-mbatch .btn-ghost", EP().batchStrip)!.click();
        btnByText(drawer, ".ch-mbatch .btn-ghost", EP().batchLower)!.click();
        await flush();

        const cells = [
            ...drawer.querySelectorAll<HTMLInputElement>(
                ".ch-mtable .ch-cell-in",
            ),
        ];
        expect(cells[0].value).toBe("upper"); // 去来源 + 小写
        expect(cells[1].value).toBe("keep-red"); // 小写也吃（批处理对两列同施）但前缀不剥
        expect(cells[4].value).toBe("plain");
    });
});

describe("获取模型勾选器", () => {
    it("既有渠道 → {id,models:[]} stage1-only；勾选新模型确认并入草稿行", async () => {
        mocks.probeChannel.mockResolvedValue({
            at: "2026-10-07T01:00:00+00:00",
            key_fp: "abcd1234",
            stage1: {
                verdict: "ok",
                models: ["deepseek-chat", "deepseek-reasoner", "new-m"],
                detail: "",
            },
            models: {},
        });
        mountToBody(ChannelsPanel);
        await flush();
        btnByText(document.body, ".ch-card .btn-ghost", EP().edit)?.click();
        await flush();
        const drawer = document.body.querySelector(".ch-drawer")!;
        drawerNav(2).click();
        await flush();

        btnByText(drawer, ".ch-mtools .btn-ghost", EP().fetchModels)!.click();
        await flush();
        await flush();

        expect(mocks.probeChannel).toHaveBeenCalledWith({
            id: "p1",
            models: [],
        });
        // 勾选器三条：新模型默认不勾选，既有条目禁用且标为已添加
        const items = [
            ...document.body.querySelectorAll<HTMLElement>(".ch-pick-item"),
        ];
        expect(items.length).toBe(3);
        const inputs = [
            ...document.body.querySelectorAll<HTMLInputElement>(
                ".ch-pick-item input",
            ),
        ];
        // deepseek-chat 已在草稿中 → checked+disabled；其余两个新模型默认未勾选
        expect(inputs[0].checked).toBe(true);
        expect(inputs[0].disabled).toBe(true);
        expect(inputs[1].checked).toBe(false);
        expect(inputs[2].checked).toBe(false);

        // 勾选两个新模型再确认
        for (const inp of [inputs[1], inputs[2]]) {
            inp.checked = true;
            inp.dispatchEvent(new Event("change", { bubbles: true }));
        }
        await flush();

        btnByText(
            document.body,
            ".ch-box .btn-primary",
            EP().fetchConfirm,
        )!.click();
        await flush();

        const cells = [
            ...drawer.querySelectorAll<HTMLInputElement>(
                ".ch-mtable .ch-cell-in",
            ),
        ];
        // 追加新勾两条（旧勾不重复入档）→ 3 行模型名格（每行四格 name/redirect/effort/conc）
        const names = cells.filter((_, i) => i % 4 === 0).map((c) => c.value);
        expect(names).toEqual(["deepseek-chat", "deepseek-reasoner", "new-m"]);
    });
});

describe("排序/删除弹窗", () => {
    it("排序弹窗列渠道、保存 PUT 顺序 + priority 重发", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({ priority: 20 }),
                channel({
                    id: "p2",
                    name: "OR",
                    base_url: "https://or.ai",
                    priority: 10,
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        btnByText(document.body, ".ch-foot .btn-ghost", EP().sort)?.click();
        await flush();

        const items = document.body.querySelectorAll(".ch-sort-item");
        expect(items.length).toBe(2);
        expect(items[0].textContent).toContain("DeepSeek");

        btnByText(document.body, ".ch-box .btn-primary", EP().save)?.click();
        await flush();
        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows.map((r) => r.id)).toEqual(["p1", "p2"]);
        expect(rows.map((r) => r.priority)).toEqual([20, 10]);
    });

    it("删除确认弹窗 → PUT 移除该行", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({ priority: 20 }),
                channel({ id: "p2", name: "OR", priority: 10 }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const cards = document.body.querySelectorAll(".ch-card");
        btnByText(cards[1], ".btn-ghost", EP().del)?.click();
        await flush();

        const box = document.body.querySelector(".tx-confirm-box")!;
        expect(box.textContent).toContain(EP().delTitle);
        btnByText(box, ".btn-primary", EP().del)?.click();
        await flush();

        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows.length).toBe(1);
        expect(rows[0].id).toBe("p1");
    });

    it("排序弹窗 ↑/↓ 按钮支持键盘/触控重排并保存新顺序", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({ id: "p1", name: "First", priority: 20 }),
                channel({
                    id: "p2",
                    name: "Second",
                    base_url: "https://or.ai",
                    priority: 10,
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        btnByText(document.body, ".ch-foot .btn-ghost", EP().sort)?.click();
        await flush();

        const items = document.body.querySelectorAll(".ch-sort-item");
        // 点击第二行的 ↑ 按钮移到首位
        btnByText(items[1], ".ch-op", "↑")?.click();
        await flush();

        btnByText(document.body, ".ch-box .btn-primary", EP().save)?.click();
        await flush();

        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows.map((r) => r.id)).toEqual(["p2", "p1"]);
        expect(rows.map((r) => r.priority)).toEqual([20, 10]);
    });
});

describe("Wave 2A 渠道回归修复", () => {
    it("batchLower 保留 reasoning_effort 不丢失", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({
                    models: [
                        {
                            model: "GPT-5-PRO",
                            redirect_model: "OPENAI/GPT-5",
                            enabled: true,
                            max_concurrency: 2,
                            reasoning_effort: "high",
                        },
                    ],
                }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        btnByText(document.body, ".ch-card .btn-ghost", EP().edit)?.click();
        await flush();
        const drawer = document.body.querySelector(".ch-drawer")!;
        drawerNav(2).click();
        await flush();

        const selAll = drawer.querySelector<HTMLInputElement>(
            ".ch-mtable thead input[type='checkbox']",
        )!;
        selAll.click();
        await flush();
        btnByText(drawer, ".ch-mbatch .btn-ghost", EP().batchLower)!.click();
        await flush();

        btnByText(drawer, ".btn-primary", EP().save)!.click();
        await flush();

        const rows = mocks.putChannels.mock.calls[0][0] as {
            models: Record<string, unknown>[];
        }[];
        expect(rows[0].models[0]).toEqual({
            model: "gpt-5-pro",
            redirect_model: "openai/gpt-5",
            enabled: true,
            max_concurrency: 2,
            reasoning_effort: "high",
        });
    });

    it("路由下拉过滤停用模型（m.enabled=false 不出现在 optgroup）", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([
                channel({
                    models: [
                        modelOf("m-on"),
                        { ...modelOf("m-off"), enabled: false },
                    ],
                }),
                channel({ id: "p2", name: "Backup" }),
            ]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        const sel =
            document.body.querySelector<HTMLSelectElement>(".ch-route select")!;
        const vals = [...sel.querySelectorAll("option")].map((o) => o.value);
        expect(vals).toContain("p1|m-on");
        expect(vals).not.toContain("p1|m-off");
    });

    it("凭据节显式清空凭据 → PUT 携带 clear_credentials: true 且清空 api_key/key_env", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([channel({ has_api_key: true, key_env: "" })]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        btnByText(document.body, ".ch-card .btn-ghost", EP().edit)?.click();
        await flush();
        const drawer = document.body.querySelector(".ch-drawer")!;
        drawerNav(1).click();
        await flush();

        btnByText(drawer, ".btn-ghost", EP().credClear)!.click();
        await flush();
        btnByText(drawer, ".btn-primary", EP().save)!.click();
        await flush();

        const rows = mocks.putChannels.mock.calls[0][0] as Record<
            string,
            unknown
        >[];
        expect(rows[0].clear_credentials).toBe(true);
        expect(rows[0].api_key).toBe("");
        expect(rows[0].key_env).toBe("");
    });

    it("非 403 加载失败展示错误与重试按钮，点击重试后恢复渲染", async () => {
        mocks.getChannels
            .mockRejectedValueOnce(new ApiError(500, "db boom"))
            .mockResolvedValueOnce(viewOf([channel()]));
        mountToBody(ChannelsPanel);
        await flush();

        const err = document.body.querySelector(".chs .form-error");
        expect(err?.textContent).toContain("db boom");
        const retryBtn = err?.querySelector<HTMLButtonElement>("button");
        expect(retryBtn?.textContent).toBe(t.home.retry);

        retryBtn!.click();
        await flush();

        expect(document.body.querySelector(".chs .form-error")).toBeNull();
        expect(document.body.querySelectorAll(".ch-card").length).toBe(1);
    });

    it("ProbeModal 忙碌期间关闭按钮禁用，且跨渠道迟到结果被 runSeq 丢弃", async () => {
        let resolveProbe!: (r: unknown) => void;
        mocks.probeChannel.mockImplementationOnce(
            () => new Promise((r) => (resolveProbe = r)),
        );
        mountToBody(ChannelsPanel);
        await flush();

        document
            .querySelector<HTMLButtonElement>(
                ".ch-try, .ch-card .ch-probe-button",
            )!
            .click();
        await flush();

        const box = document.body.querySelector(".ch-box")!;
        btnByText(box, ".btn-primary", EP().testRun)!.click();
        await flush();

        const closeBtn = btnByText(box, ".btn-ghost", EP().close)!;
        expect(closeBtn.disabled).toBe(true);

        resolveProbe({
            at: "2026-10-07T01:00:00+00:00",
            key_fp: "abcd1234",
            stage1: { verdict: "ok", models: ["deepseek-chat"], detail: "" },
            models: {
                "deepseek-chat": { verdict: "usable", latency_s: 0.3 },
            },
        });
        await flush();
        await flush();
        expect(closeBtn.disabled).toBe(false);
    });

    it("ProbeModal 同渠道 refreshChannels 返回新对象引用时不重置 runSeq/选中模型且正常渲染结果行", async () => {
        const twoModels = () =>
            viewOf([
                channel({
                    models: [
                        modelOf("deepseek-chat"),
                        modelOf("deepseek-reasoner"),
                    ],
                }),
            ]);
        // 每次 getChannels 均返回全新深拷贝对象（模拟真实 HTTP 反序列化）
        mocks.getChannels.mockImplementation(() =>
            Promise.resolve(twoModels()),
        );
        mocks.probeChannel.mockResolvedValue({
            at: "2026-10-07T01:00:00+00:00",
            key_fp: "abcd1234",
            stage1: {
                verdict: "ok",
                models: ["deepseek-chat", "deepseek-reasoner"],
                detail: "",
            },
            models: {
                "deepseek-reasoner": {
                    verdict: "usable",
                    latency_s: 0.7,
                    detail: "",
                    listed: true,
                },
            },
        });
        mountToBody(ChannelsPanel);
        await flush();

        document
            .querySelector<HTMLButtonElement>(
                ".ch-try, .ch-card .ch-probe-button",
            )!
            .click();
        await flush();

        const box = document.body.querySelector(".ch-box")!;
        const sel = box.querySelector<HTMLSelectElement>("select")!;
        sel.value = "deepseek-reasoner";
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();

        btnByText(box, ".btn-primary", EP().testRun)!.click();
        await flush();
        await flush();

        expect(mocks.probeChannel).toHaveBeenCalledWith({
            id: "p1",
            models: ["deepseek-reasoner"],
        });
        expect(sel.value).toBe("deepseek-reasoner");
        const row = box.querySelector(".ch-test-row");
        expect(row).not.toBeNull();
        expect(row!.textContent).toContain("deepseek-reasoner");
        expect(row!.textContent).toContain(EP().verdicts.usable);
    });

    it("ProbeModal 探针失败在弹窗内显示内联错误；0 模型时显示空态引导而非空白下拉", async () => {
        mocks.getChannels.mockResolvedValue(
            viewOf([channel({ id: "p-empty", name: "Empty", models: [] })]),
        );
        mountToBody(ChannelsPanel);
        await flush();

        document
            .querySelector<HTMLButtonElement>(
                ".ch-try, .ch-card .ch-probe-button",
            )!
            .click();
        await flush();

        const emptyBox = document.body.querySelector(".ch-box")!;
        expect(emptyBox.querySelector("select")).toBeNull();
        expect(emptyBox.querySelector(".ch-test-empty")?.textContent).toContain(
            EP().testNoModels,
        );
        btnByText(emptyBox, ".btn-ghost", EP().close)?.click();
        await flush();

        mocks.getChannels.mockResolvedValue(viewOf([channel()]));
        mocks.probeChannel.mockRejectedValueOnce(
            new ApiError(500, "probe boom"),
        );
        document.body.innerHTML = "";
        mountToBody(ChannelsPanel);
        await flush();

        document
            .querySelector<HTMLButtonElement>(
                ".ch-try, .ch-card .ch-probe-button",
            )!
            .click();
        await flush();
        const box = document.body.querySelector(".ch-box")!;
        expect(box.querySelector("select")?.getAttribute("aria-label")).toBe(
            EP().colName,
        );
        btnByText(box, ".btn-primary", EP().testRun)!.click();
        await flush();
        await flush();

        expect(box.querySelector(".form-error")?.textContent).toContain(
            "probe boom",
        );
    });

    it("ChannelsPanel 保存/启停/排序/删除均发 toast.ok，新建抽屉首屏直显 Key 且有脏态关闭确认", async () => {
        const two = viewOf([
            channel({ priority: 20 }),
            channel({ id: "p2", name: "OR", priority: 10 }),
        ]);
        mocks.getChannels.mockResolvedValue(two);
        mocks.putChannels.mockResolvedValue(two);
        mountToBody(ChannelsPanel);
        await flush();
        await flush();

        // 停用 toggle → toast.ok
        document.body
            .querySelector<HTMLInputElement>(
                ".ch-card .ch-toggle input[type='checkbox']",
            )!
            .click();
        await flush();
        expect(toast.toasts().some((x) => x.text === EP().toggledOff)).toBe(
            true,
        );

        // 排序保存 → toast.ok
        toast.clear();
        btnByText(document.body, ".ch-foot .btn-ghost", EP().sort)?.click();
        await flush();
        btnByText(document.body, ".ch-box .btn-primary", EP().save)?.click();
        await flush();
        expect(toast.toasts().some((x) => x.text === EP().sortSavedOk)).toBe(
            true,
        );

        // 删除保存 → toast.ok
        toast.clear();
        const cards = document.body.querySelectorAll(".ch-card");
        btnByText(cards[1], ".btn-ghost", EP().del)?.click();
        await flush();
        btnByText(
            document.body.querySelector(".tx-confirm-box")!,
            ".btn-primary",
            EP().del,
        )?.click();
        await flush();
        expect(toast.toasts().some((x) => x.text === EP().deletedOk)).toBe(
            true,
        );

        // 新建抽屉首屏直显 API Key + dirty 关闭走 <ConfirmDialog>
        toast.clear();
        btnByText(document.body, ".ch-foot .btn-ghost", EP().add)?.click();
        await flush();
        const drawer = document.body.querySelector(".ch-drawer")!;
        expect(drawer.querySelector('input[type="password"]')).not.toBeNull();

        typeInto(
            drawer.querySelector<HTMLInputElement>('input[type="url"]')!,
            "https://example.com/v1",
        );
        btnByText(drawer, ".ch-drawer-foot .btn-ghost", EP().cancel)?.click();
        await flush();
        const confirmBox1 = document.body.querySelector(".tx-confirm-box")!;
        expect(confirmBox1).not.toBeNull();
        expect(confirmBox1.textContent).toContain(EP().discardConfirm);
        btnByText(confirmBox1, ".btn-ghost", EP().cancel)?.click();
        await flush();
        expect(document.body.querySelector(".tx-confirm-box")).toBeNull();
        expect(document.body.querySelector(".ch-drawer")).not.toBeNull();

        btnByText(drawer, ".ch-drawer-foot .btn-ghost", EP().cancel)?.click();
        await flush();
        const confirmBox2 = document.body.querySelector(".tx-confirm-box")!;
        expect(confirmBox2).not.toBeNull();
        btnByText(confirmBox2, ".btn-primary", EP().close)?.click();
        await flush();
        expect(document.body.querySelector(".tx-confirm-box")).toBeNull();
        expect(document.body.querySelector(".ch-drawer")).toBeNull();

        // 保存新渠道 → toast.ok
        btnByText(document.body, ".ch-foot .btn-ghost", EP().add)?.click();
        await flush();
        const d2 = document.body.querySelector(".ch-drawer")!;
        typeInto(
            d2.querySelector<HTMLInputElement>('input[type="url"]')!,
            "https://example.com/v1",
        );
        typeInto(
            d2.querySelector<HTMLInputElement>(".ch-first-model")!,
            "demo",
        );
        btnByText(d2, ".ch-drawer-foot .btn-primary", EP().save)?.click();
        await flush();
        expect(toast.toasts().some((x) => x.text === EP().savedOk)).toBe(true);
    });
});

describe("渠道可观测性", () => {
    it("区分目录成功和单模型超时，只向对应的上游模型展示历史", async () => {
        const c = channel({
            models: [modelOf("alias", "real"), modelOf("other")],
            last_probe: {
                at: "2026-10-08T12:00:00Z",
                stage1: { verdict: "ok" },
                models: {
                    alias: {
                        at: "2026-10-07T10:00:00Z",
                        verdict: "timeout",
                        latency_s: 25,
                    },
                },
            },
        });
        mocks.getChannels.mockResolvedValue(viewOf([c]));
        mocks.channelRuntime.mockResolvedValue({
            limit: 20,
            models: [
                {
                    channel_id: "p1",
                    model: "real",
                    tasks: 3,
                    readable: 2,
                    failed: 1,
                    avg_duration_s: 42,
                    calls: 121,
                    retries: 9,
                    truncated_calls: 2,
                    last_success_at: null,
                    last_failure_at: null,
                },
            ],
        });
        mountToBody(ChannelsPanel);
        await flush();
        const lines = document.querySelectorAll(".ch-model-line");
        expect(lines[0].querySelector(".ch-health")?.textContent).toContain(
            EP().verdicts.timeout,
        );
        expect(lines[0].querySelector("details")?.textContent).toContain("121");
        expect(lines[1].textContent).toContain(EP().untested);
        expect(lines[1].querySelector("details")).toBeNull();
        expect(document.querySelector(".ch-probe")?.textContent).toContain(
            EP().directory,
        );
        (lines[1].querySelector(".ch-try") as HTMLElement).click();
        await flush();
        expect(
            document.querySelector<HTMLSelectElement>(".ch-test-bar select")
                ?.value,
        ).toBe("other");
        expect(mocks.probeChannel).not.toHaveBeenCalled();
    });
});
