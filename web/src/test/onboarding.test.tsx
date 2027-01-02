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
import { t } from "../i18n";
import { refreshHealthNow } from "../home/health";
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

    it("缺凭据时拦截提交并聚焦内联 Key 输入框，保存并验证走 saveChannels + probeChannel", async () => {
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
        await vi.waitFor(() => expect(mocks.probeChannel).toHaveBeenCalled());
        expect(mocks.probeChannel).toHaveBeenCalledWith({
            id: "ch-new",
            models: ["deepseek-chat"],
        });
    });

    it("env_override 生效时首页和 ModelPicker 显示真实生效模型", async () => {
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
        expect(
            document.body.querySelector("#home-model option")?.textContent,
        ).toContain("env-model-x");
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
