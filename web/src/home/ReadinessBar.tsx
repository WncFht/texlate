// home/ReadinessBar —— 首页内联就绪引导条（仅 local 模式缺依赖/缺凭据或存在 env 覆盖时显示）。
// 全绿自动收起，不做遮罩弹窗；快速配 Key 复用现有 saveChannels + probeChannel 链路。

import { createSignal, For, onMount, Show } from "solid-js";
import {
    api,
    apiErrText,
    type ChannelPreset,
    type ChannelWrite,
} from "../api/client";
import { fmt, t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { toast } from "../stores/toastStore";
import { PRIORITY_STEP } from "../channels/model";
import type { HomeHealth } from "./health";

const FALLBACK_PRESETS: ChannelPreset[] = [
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
        models: ["gpt-4o-mini", "gpt-4o"],
        key_env: "OPENAI_API_KEY",
        has_env_key: false,
    },
    {
        id: "qwen",
        name: "Alibaba Qwen",
        protocol: "openai",
        base_url: "https://dashscope.aliyuncs.com/compatible-mode",
        models: ["qwen-flash", "qwen-plus"],
        key_env: "DASHSCOPE_API_KEY",
        has_env_key: false,
    },
    {
        id: "anthropic",
        name: "Anthropic",
        protocol: "anthropic",
        base_url: "https://api.anthropic.com",
        models: ["claude-haiku-4-5", "claude-sonnet-4-5"],
        key_env: "ANTHROPIC_API_KEY",
        has_env_key: false,
    },
];

function texInstallCommand(platform: string): string {
    if (platform === "darwin") {
        return "brew install --cask mactex-no-gui && brew install poppler ghostscript && sudo tlmgr install ctex fandol amsmath";
    }
    if (platform === "windows") {
        return "docker run -p 127.0.0.1:8765:8765 -v texlate-data:/data ghcr.io/wncfht/texlate:latest";
    }
    return "sudo apt install -y texlive-latex-base texlive-latex-recommended texlive-fonts-recommended texlive-science texlive-pictures texlive-xetex texlive-lang-chinese fonts-noto-cjk ghostscript poppler-utils";
}

export default function ReadinessBar(props: {
    hh: HomeHealth;
    oneOffKey: string;
    keyInputRef?(el: HTMLInputElement): void;
    onReadyFocus?(): void;
}) {
    const [presetId, setPresetId] = createSignal("deepseek");
    const [apiKey, setApiKey] = createSignal("");
    const [savingKey, setSavingKey] = createSignal(false);
    const [keyErr, setKeyErr] = createSignal("");
    const [installing, setInstalling] = createSignal(false);
    const [installErr, setInstallErr] = createSignal("");

    onMount(() => {
        if (!settingsStore.serverMode()) {
            void settingsStore.refreshChannelPresets();
        }
    });

    const local = () => {
        const h = props.hh.health();
        return h?.mode === "local" ? h : null;
    };

    const presets = () => {
        const loaded = settingsStore
            .channelPresets()
            .filter(
                (p) => p.id !== "custom" && p.id !== "gateway" && p.base_url,
            );
        return loaded.length ? loaded : FALLBACK_PRESETS;
    };

    const missingTex = () => {
        const h = local();
        return !!h && h.compilers.tex_packages === false;
    };
    const missingEngine = () => {
        const h = local();
        return (
            !!h &&
            h.compilers.tex_packages === true &&
            !h.compilers["hjfy-pdflatex"] &&
            !h.compilers.xelatex
        );
    };
    const envOverride = () => {
        const h = local();
        return h?.env_override?.active ? h.env_override : null;
    };
    const needsCredential = () => {
        const h = local();
        if (!h || props.oneOffKey.trim()) return false;
        if (h.ready?.credential === true) return false;
        if (h.ready?.credential === false) return true;
        return settingsStore.hasCredential() === false;
    };
    const visible = () =>
        !settingsStore.serverMode() &&
        (missingTex() ||
            missingEngine() ||
            needsCredential() ||
            envOverride() !== null);

    const copyCmd = async (cmd: string) => {
        try {
            await navigator.clipboard.writeText(cmd);
            toast.ok(t.home.cmdCopied);
        } catch {
            toast.err(cmd);
        }
    };

    const installEngine = async () => {
        if (installing()) return;
        setInstalling(true);
        setInstallErr("");
        try {
            const res = await api.installHjfy();
            toast.ok(fmt(t.home.installEngineOk, { version: res.version }));
            props.hh.recheck();
        } catch (e) {
            setInstallErr(
                fmt(t.home.installEngineFail, { detail: apiErrText(e) }),
            );
        } finally {
            setInstalling(false);
        }
    };

    const saveAndVerify = async (e: Event) => {
        e.preventDefault();
        const key = apiKey().trim();
        if (!key || savingKey()) return;
        const spec =
            presets().find((p) => p.id === presetId()) ?? FALLBACK_PRESETS[0];
        const model = spec.models[0] ?? "";
        setSavingKey(true);
        setKeyErr("");
        try {
            const existing = settingsStore.channels()?.channels ?? [];
            const prevIds = new Set(existing.map((c) => c.id));
            const rows: ChannelWrite[] = existing.map((c) => ({
                id: c.id,
                name: c.name,
                preset: c.preset,
                base_url: c.base_url,
                protocol: c.protocol,
                models: c.models.map((m) => ({ ...m })),
                priority: c.priority,
                max_concurrency: c.max_concurrency ?? null,
                enabled: c.enabled,
            }));
            rows.unshift({
                id: undefined,
                name: spec.name,
                preset: spec.id,
                base_url: spec.base_url,
                protocol: spec.protocol,
                models: model
                    ? [
                          {
                              model,
                              redirect_model: "",
                              enabled: true,
                              max_concurrency: null,
                              reasoning_effort: "",
                          },
                      ]
                    : [],
                priority: (rows.length + 1) * PRIORITY_STEP,
                max_concurrency: null,
                enabled: true,
                api_key: key,
                key_env: "",
            });
            const saved = await settingsStore.saveChannels(
                rows,
                model ? { channel_id: "auto", model } : undefined,
            );
            const created = saved.channels.find((c) => !prevIds.has(c.id));
            if (created) {
                const probe = await settingsStore.probeChannel(
                    created.id,
                    model ? [model] : undefined,
                );
                const mv = model ? probe.models?.[model]?.verdict : undefined;
                if (
                    (probe.stage1?.verdict === "ok" ||
                        probe.stage1?.verdict === "no_models_dir") &&
                    (!mv || mv === "usable")
                ) {
                    toast.ok(t.home.quickKeyReady);
                } else {
                    const detail =
                        (model ? probe.models?.[model]?.detail : "") ||
                        mv ||
                        probe.stage1?.detail ||
                        probe.stage1?.verdict ||
                        "";
                    setKeyErr(fmt(t.home.quickKeySavedWarn, { detail }));
                }
            }
            setApiKey("");
            props.hh.recheck();
            props.onReadyFocus?.();
        } catch (err) {
            setKeyErr(apiErrText(err));
        } finally {
            setSavingKey(false);
        }
    };

    return (
        <Show when={visible()}>
            <section class="home-readiness" aria-label={t.home.readinessTitle}>
                <Show when={envOverride()}>
                    {(ov) => (
                        <p class="readiness-env" role="status">
                            {fmt(t.home.envOverrideNote, {
                                model: ov().effective_model || "—",
                            })}
                        </p>
                    )}
                </Show>

                <Show when={missingTex()}>
                    <div class="readiness-item" role="status">
                        <div class="readiness-copy">
                            <strong>{t.home.missingTexTitle}</strong>
                            <span>{t.home.missingTexHint}</span>
                        </div>
                        <div class="readiness-cmd-row">
                            <code>
                                {texInstallCommand(
                                    local()?.platform ?? "linux",
                                )}
                            </code>
                            <button
                                type="button"
                                class="btn-ghost"
                                onClick={() =>
                                    void copyCmd(
                                        texInstallCommand(
                                            local()?.platform ?? "linux",
                                        ),
                                    )
                                }
                            >
                                {t.home.copyCmd}
                            </button>
                            <button
                                type="button"
                                class="btn-ghost"
                                onClick={() => props.hh.recheck()}
                            >
                                {t.home.recheck}
                            </button>
                        </div>
                    </div>
                </Show>

                <Show when={missingEngine()}>
                    <div class="readiness-item" role="status">
                        <div class="readiness-copy">
                            <strong>{t.home.missingEngineTitle}</strong>
                            <span>
                                {local()?.platform === "windows"
                                    ? t.home.missingEngineWinHint
                                    : t.home.missingEngineHint}
                            </span>
                        </div>
                        <div class="readiness-actions">
                            <Show when={local()?.platform !== "windows"}>
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    disabled={installing()}
                                    onClick={() => void installEngine()}
                                >
                                    {installing()
                                        ? t.home.installingEngine
                                        : t.home.installEngine}
                                </button>
                            </Show>
                            <button
                                type="button"
                                class="btn-ghost"
                                disabled={installing()}
                                onClick={() => props.hh.recheck()}
                            >
                                {t.home.recheck}
                            </button>
                        </div>
                        <Show when={installErr()}>
                            <p class="form-error" role="alert">
                                {installErr()}
                            </p>
                        </Show>
                    </div>
                </Show>

                <Show when={needsCredential()}>
                    <form
                        class="readiness-item readiness-key"
                        onSubmit={(e) => void saveAndVerify(e)}
                    >
                        <div class="readiness-copy">
                            <strong>{t.home.quickKeyTitle}</strong>
                        </div>
                        <div class="readiness-key-row">
                            <select
                                class="tx-select"
                                aria-label={t.home.quickKeyPreset}
                                value={presetId()}
                                disabled={savingKey()}
                                onChange={(e) =>
                                    setPresetId(e.currentTarget.value)
                                }
                            >
                                <For each={presets()}>
                                    {(p) => (
                                        <option value={p.id}>{p.name}</option>
                                    )}
                                </For>
                            </select>
                            <input
                                ref={(el) => props.keyInputRef?.(el)}
                                type="password"
                                autocomplete="off"
                                class="auth-key-input"
                                placeholder={t.home.quickKeyPlaceholder}
                                aria-label={t.home.quickKeyPlaceholder}
                                value={apiKey()}
                                disabled={savingKey()}
                                onInput={(e) => {
                                    setApiKey(e.currentTarget.value);
                                    if (keyErr()) setKeyErr("");
                                }}
                            />
                            <button
                                type="submit"
                                class="btn-primary"
                                disabled={savingKey() || !apiKey().trim()}
                            >
                                {savingKey()
                                    ? t.home.quickKeySaving
                                    : t.home.quickKeySaveVerify}
                            </button>
                        </div>
                        <Show when={keyErr()}>
                            <p class="form-error" role="alert">
                                {keyErr()}
                            </p>
                        </Show>
                    </form>
                </Show>
            </section>
        </Show>
    );
}
