// @vitest-environment jsdom
// 首次体验回归：Home 内联就绪条（缺 TeX 宏包/缺引擎一键装/缺凭据快速保存验证/env 覆盖/示例芯片）、
// Settings 渠道置顶顺序与 ChannelDrawer 预设自动填模型。

import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    health: vi.fn(),
    installHjfy: vi.fn(),
    getSettings: vi.fn(),
    putSettings: vi.fn(),
    getChannels: vi.fn(),
    putChannels: vi.fn(),
    getChannelPresets: vi.fn(),
    probeChannel: vi.fn(),
    translate: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) =>
    (await import("./_homekit")).buildApiModule(
        await importOriginal<typeof import("../api/client")>(),
        mocks,
    ),
);

import Home from "../pages/Home";
import Settings from "../pages/Settings";
import { fmt, t } from "../i18n";
import { createHomeHealth, refreshHealthNow } from "../home/health";
import { settingsStore } from "../stores/settings";
import { EMPTY_CHANNELS, flush, resetHomeMocks, type } from "./_homekit";
import { mountToBody } from "./helpers";

const PRESETS = [
    {
        id: "deepseek",
        name: "DeepSeek",
        protocol: "openai",
        base_url: "https://api.deepseek.com",
        models: ["deepseek-chat", "deepseek-reasoner"],
        key_env: "DEEPSEEK_API_KEY",
        has_env_key: false,
    },
    {
        id: "openai",
        name: "OpenAI",
        protocol: "openai",
        base_url: "https://api.openai.com",
        models: ["gpt-4o-mini"],
        key_env: "OPENAI_API_KEY",
        has_env_key: false,
    },
];

beforeEach(() => {
    resetHomeMocks(mocks);
    mocks.getChannelPresets.mockResolvedValue({ presets: PRESETS });
    mocks.installHjfy.mockResolvedValue({
        ok: true,
        path: "/data/tools/hjfy-pdflatex",
        version: "0.1.4",
    });
    mocks.putChannels.mockResolvedValue({
        channels: [
            {
                id: "ch-new",
                name: "DeepSeek",
                preset: "deepseek",
                base_url: "https://api.deepseek.com",
                protocol: "openai",
                models: [
                    {
                        model: "deepseek-chat",
                        redirect_model: "",
                        enabled: true,
                        max_concurrency: null,
                        reasoning_effort: "",
                    },
                ],
                priority: 10,
                max_concurrency: null,
                enabled: true,
                has_api_key: true,
                key_env: "",
                has_env_key: false,
                last_probe: null,
            },
        ],
        route: { channel_id: "auto", model: "deepseek-chat" },
        active_id: "ch-new",
        active_model: "deepseek-chat",
        cooling: [],
    });
    mocks.probeChannel.mockResolvedValue({
        at: "2026-01-01T00:00:00Z",
        key_fp: "abcd1234",
        stage1: { verdict: "ok", models: ["deepseek-chat"], detail: "" },
        models: {
            "deepseek-chat": { verdict: "usable", latency_s: 0.2, detail: "" },
        },
    });
});

describe("Home 内联就绪条", () => {
    it("全绿且无 env 覆盖时不渲染就绪条，空库显示 1706.03762 预填芯片", async () => {
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        expect(document.body.querySelector(".home-readiness")).toBeNull();
        const chip =
            document.body.querySelector<HTMLButtonElement>(
                ".home-sample-chip",
            )!;
        expect(chip).not.toBeNull();
        chip.click();
        const input =
            document.body.querySelector<HTMLInputElement>(".arxiv-input")!;
        expect(input.value).toBe("1706.03762");
        expect(mocks.translate).not.toHaveBeenCalled();
    });

    it("缺编译引擎且已有 TeX 宏包时展示一键安装按钮并调用 installHjfy", async () => {
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": false,
                xelatex: false,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: false, credential: true },
        });
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        const btn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(
                ".home-readiness button",
            ),
        ].find((b) => b.textContent === t.home.installEngine);
        expect(btn).toBeTruthy();
        btn!.click();
        await flush();
        expect(mocks.installHjfy).toHaveBeenCalledOnce();
    });

    it("缺凭据时拦截提交并聚焦内联 Key 输入框，保存并验证走先探后存（route 留空 model）", async () => {
        const order: string[] = [];
        mocks.probeChannel.mockImplementation(async () => {
            order.push("probe");
            return {
                at: "2026-01-01T00:00:00Z",
                key_fp: "abcd1234",
                stage1: {
                    verdict: "ok",
                    models: ["deepseek-chat"],
                    detail: "",
                },
                models: {
                    "deepseek-chat": {
                        verdict: "usable",
                        latency_s: 0.2,
                        detail: "",
                    },
                },
            };
        });
        mocks.putChannels.mockImplementation(async () => {
            order.push("put");
            return {
                channels: [
                    {
                        id: "ch-new",
                        name: "DeepSeek",
                        preset: "deepseek",
                        base_url: "https://api.deepseek.com",
                        protocol: "openai",
                        models: [
                            {
                                model: "deepseek-chat",
                                redirect_model: "",
                                enabled: true,
                                max_concurrency: null,
                                reasoning_effort: "",
                            },
                        ],
                        priority: 10,
                        max_concurrency: null,
                        enabled: true,
                        has_api_key: true,
                        key_env: "",
                        has_env_key: false,
                        last_probe: null,
                    },
                ],
                route: { channel_id: "auto", model: "" },
                active_id: "ch-new",
                active_model: "deepseek-chat",
                cooling: [],
            };
        });
        mocks.getChannels.mockResolvedValue(EMPTY_CHANNELS);
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: true, credential: false },
        });
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        const idInput =
            document.body.querySelector<HTMLInputElement>(".arxiv-input")!;
        type(idInput, "1706.03762");
        document.body
            .querySelector<HTMLFormElement>("form.arxiv-form")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await flush();
        expect(mocks.translate).not.toHaveBeenCalled();

        const keyInput = document.body.querySelector<HTMLInputElement>(
            ".readiness-key-row input[type='password']",
        )!;
        expect(document.activeElement).toBe(keyInput);

        type(keyInput, "sk-quick");
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() => expect(mocks.putChannels).toHaveBeenCalled());
        expect(order).toEqual(["probe", "put"]);
        expect(mocks.probeChannel).toHaveBeenCalledWith({
            base_url: "https://api.deepseek.com",
            api_key: "sk-quick",
            protocol: "openai",
            models: [
                {
                    model: "deepseek-chat",
                    redirect_model: "",
                    enabled: true,
                    max_concurrency: null,
                    reasoning_effort: "",
                },
            ],
        });
        expect(mocks.putChannels.mock.calls[0][1]).toEqual({
            channel_id: "auto",
            model: "",
        });
    });

    it("探针失败（auth_failed 或网络异常）时不保存、不卸载表单并展示错误", async () => {
        mocks.getChannels.mockResolvedValue(EMPTY_CHANNELS);
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: true, credential: false },
        });
        mocks.probeChannel.mockResolvedValueOnce({
            at: "2026-01-01T00:00:00Z",
            key_fp: "abcd1234",
            stage1: { verdict: "auth_failed", models: [], detail: "HTTP 401" },
            models: {},
        });
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        const keyInput = document.body.querySelector<HTMLInputElement>(
            ".readiness-key-row input[type='password']",
        )!;
        type(keyInput, "sk-bad");
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() =>
            expect(
                document.body.querySelector(".readiness-key .form-error")
                    ?.textContent,
            ).toContain("HTTP 401"),
        );
        expect(mocks.putChannels).not.toHaveBeenCalled();
        expect(keyInput.isConnected).toBe(true);
        expect(keyInput.value).toBe("sk-bad");

        mocks.probeChannel.mockRejectedValueOnce(new Error("timeout"));
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() =>
            expect(
                document.body.querySelector(".readiness-key .form-error")
                    ?.textContent,
            ).toContain("timeout"),
        );
        expect(mocks.putChannels).not.toHaveBeenCalled();
    });

    it("channels 尚未加载时先刷新再合并保存，绝不覆写既有渠道", async () => {
        const existingChannel = {
            id: "ch-old",
            name: "Existing",
            preset: "openai",
            base_url: "https://api.openai.com",
            protocol: "openai",
            models: [
                {
                    model: "gpt-4o-mini",
                    redirect_model: "",
                    enabled: true,
                    max_concurrency: null,
                    reasoning_effort: "",
                },
            ],
            priority: 30,
            max_concurrency: null,
            enabled: true,
            has_api_key: true,
            key_env: "",
            has_env_key: false,
            last_probe: null,
        };
        mocks.getChannels.mockResolvedValue({
            channels: [existingChannel],
            route: { channel_id: "auto", model: "" },
            active_id: "ch-old",
            active_model: "gpt-4o-mini",
            cooling: [],
        });
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: true, credential: false },
        });
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        const keyInput = document.body.querySelector<HTMLInputElement>(
            ".readiness-key-row input[type='password']",
        )!;
        type(keyInput, "sk-new");
        const chSpy = vi
            .spyOn(settingsStore, "channels")
            .mockReturnValueOnce(null);
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() => expect(mocks.putChannels).toHaveBeenCalled());
        chSpy.mockRestore();
        const savedRows = mocks.putChannels.mock.calls[0][0];
        expect(savedRows).toHaveLength(2);
        expect(savedRows[0].priority).toBe(40);
        expect(savedRows[1].id).toBe("ch-old");
        expect(mocks.putChannels.mock.calls[0][1]).toBeUndefined();
    });

    it("回环无 Key 渠道就绪时不渲染就绪条且可直接提交论文", async () => {
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: true, credential: true },
        });
        mocks.getChannels.mockResolvedValue({
            channels: [
                {
                    id: "ch-ollama",
                    name: "Ollama",
                    preset: "custom",
                    base_url: "http://127.0.0.1:11434/v1",
                    protocol: "openai",
                    models: [
                        {
                            model: "qwen3:8b",
                            redirect_model: "",
                            enabled: true,
                            max_concurrency: null,
                            reasoning_effort: "",
                        },
                    ],
                    priority: 10,
                    max_concurrency: null,
                    enabled: true,
                    has_api_key: false,
                    key_env: "",
                    has_env_key: false,
                    last_probe: null,
                },
            ],
            route: { channel_id: "auto", model: "" },
            active_id: "ch-ollama",
            active_model: "qwen3:8b",
            cooling: [],
        });
        await settingsStore.refreshChannels();
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        expect(document.body.querySelector(".home-readiness")).toBeNull();
        const idInput =
            document.body.querySelector<HTMLInputElement>(".arxiv-input")!;
        type(idInput, "1706.03762");
        document.body
            .querySelector<HTMLFormElement>("form.arxiv-form")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() => expect(mocks.translate).toHaveBeenCalledOnce());
    });

    it("失效固定路由、探针缺模型与 saveChannels 抛错处理正确", async () => {
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: true, credential: false },
        });
        mocks.getChannels.mockResolvedValue({
            channels: [
                {
                    id: "ch-dead",
                    name: "Dead",
                    preset: "openai",
                    base_url: "https://api.openai.com",
                    protocol: "openai",
                    models: [
                        {
                            model: "gpt-4o-mini",
                            redirect_model: "",
                            enabled: true,
                            max_concurrency: null,
                            reasoning_effort: "",
                        },
                    ],
                    priority: 10,
                    max_concurrency: null,
                    enabled: false,
                    has_api_key: true,
                    key_env: "",
                    has_env_key: false,
                    last_probe: null,
                },
            ],
            route: { channel_id: "ch-dead", model: "gpt-4o-mini" },
            active_id: "",
            active_model: "",
            cooling: [],
        });
        await settingsStore.refreshChannels();
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        const keyInput = document.body.querySelector<HTMLInputElement>(
            ".readiness-key-row input[type='password']",
        )!;
        type(keyInput, "sk-miss");
        // probe.models 缺失声明模型 deepseek-chat → 拒绝保存
        mocks.probeChannel.mockResolvedValueOnce({
            at: "2026-01-01T00:00:00Z",
            key_fp: "abcd1234",
            stage1: { verdict: "ok", models: ["other"], detail: "" },
            models: {},
        });
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() =>
            expect(
                document.body.querySelector(".readiness-key .form-error")
                    ?.textContent,
            ).toContain(fmt(t.home.quickKeySavedWarn, { detail: "ok" })),
        );
        expect(mocks.putChannels).not.toHaveBeenCalled();

        // 探针通过但 saveChannels 失败 → 直接报保存错误，不误报「验证未通过」
        mocks.putChannels.mockRejectedValueOnce(new Error("disk full"));
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() =>
            expect(
                document.body.querySelector(".readiness-key .form-error")
                    ?.textContent,
            ).toContain("disk full"),
        );
        expect(
            document.body.querySelector(".readiness-key .form-error")
                ?.textContent,
        ).not.toContain(t.home.quickKeySavedWarn.split("{detail}")[0]);

        // 探针通过且保存成功 → 失效固定路由重置为 auto
        document.body
            .querySelector<HTMLFormElement>("form.readiness-key")!
            .dispatchEvent(
                new Event("submit", { bubbles: true, cancelable: true }),
            );
        await vi.waitFor(() =>
            expect(mocks.putChannels).toHaveBeenCalledTimes(2),
        );
        expect(mocks.putChannels.mock.calls[1][1]).toEqual({
            channel_id: "auto",
            model: "",
        });
    });

    it("慢健康探测晚于新 refreshHealthNow 返回时不覆写较新快照", async () => {
        let resolveSlow!: (v: unknown) => void;
        let resolveFast!: (v: unknown) => void;
        const slow = new Promise((r) => {
            resolveSlow = r;
        });
        const fast = new Promise((r) => {
            resolveFast = r;
        });
        mocks.health.mockReturnValueOnce(slow).mockReturnValueOnce(fast);

        const hh = createHomeHealth();
        hh.recheck();
        const pFast = refreshHealthNow();
        resolveFast({
            ok: true,
            mode: "local",
            version: "new",
            commit: "new",
            started_at: "2026-01-02T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: true, credential: true },
        });
        await pFast;
        resolveSlow({
            ok: true,
            mode: "local",
            version: "stale",
            commit: "old",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": false,
                xelatex: false,
                babeldoc: false,
                tex_packages: false,
                pymupdf: false,
            },
            env_override: {
                active: false,
                base_url: false,
                model: false,
                effective_model: "",
            },
            ready: { compiler: false, credential: false },
        });
        await flush();
        const h = hh.health();
        expect(h?.mode).toBe("local");
        if (h?.mode === "local") {
            expect(h.version).toBe("new");
            expect(h.ready.credential).toBe(true);
        }
        hh.dispose();
    });

    it("env_override 生效时首页和 ModelPicker 显示真实生效模型并隐藏不可选渠道项", async () => {
        mocks.getChannels.mockResolvedValue({
            channels: [
                {
                    id: "ch-web",
                    name: "WebChannel",
                    preset: "deepseek",
                    base_url: "https://api.deepseek.com",
                    protocol: "openai",
                    models: [
                        {
                            model: "deepseek-chat",
                            redirect_model: "",
                            enabled: true,
                            max_concurrency: null,
                            reasoning_effort: "",
                        },
                    ],
                    priority: 10,
                    max_concurrency: null,
                    enabled: true,
                    has_api_key: true,
                    key_env: "",
                    has_env_key: false,
                    last_probe: null,
                },
            ],
            route: { channel_id: "auto", model: "" },
            active_id: "ch-web",
            active_model: "deepseek-chat",
            cooling: [],
        });
        await settingsStore.refreshChannels();
        mocks.health.mockResolvedValue({
            ok: true,
            mode: "local",
            version: "0.1.1",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            platform: "linux",
            compilers: {
                "hjfy-pdflatex": true,
                xelatex: true,
                babeldoc: false,
                tex_packages: true,
                pymupdf: false,
            },
            env_override: {
                active: true,
                base_url: true,
                model: true,
                effective_model: "env-model-x",
            },
            ready: { compiler: true, credential: true },
        });
        mountToBody(() => Home({}));
        await refreshHealthNow();
        await flush();

        expect(
            document.body.querySelector(".readiness-env")?.textContent,
        ).toContain("env-model-x");
        const opts = [
            ...document.body.querySelectorAll("#home-model option"),
        ].map((o) => o.textContent ?? "");
        expect(opts[0]).toContain("env-model-x");
        expect(opts.some((s) => s.includes("WebChannel"))).toBe(false);
    });
});

describe("Settings 顺序与空态预设", () => {
    it("ChannelsPanel 排在 Appearance 之前且默认值一致", async () => {
        mocks.getSettings.mockResolvedValue({
            target_lang: "zh-CN",
            engine: "auto",
            context_guidance: true,
        });
        mountToBody(() => Settings());
        await refreshHealthNow();
        await flush();

        const chs = document.body.querySelector(".chs")!;
        const app = document.body.querySelector(".appearance")!;
        expect(
            chs.compareDocumentPosition(app) & Node.DOCUMENT_POSITION_FOLLOWING,
        ).toBeTruthy();
        const conc = document.body.querySelector<HTMLInputElement>(
            'input[name="concurrency"]',
        )!;
        expect(conc.value).toBe("10");
        expect(
            document.body.querySelector(".ch-preset-grid")?.textContent,
        ).toContain("DeepSeek");
    });
});
