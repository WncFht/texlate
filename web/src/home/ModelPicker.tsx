import { createMemo, For, Show } from "solid-js";
import type { ChannelModel } from "../api/client";
import Icon from "../components/Icon";
import { t } from "../i18n";
import { TARGET_LANGS } from "../options";
import { settingsStore } from "../stores/settings";
import type { HomeOptions } from "./options";

const wire = (m: ChannelModel) => m.redirect_model || m.model;
const describe = (name: string, model: string, entry?: ChannelModel) =>
    [
        model,
        entry?.reasoning_effort === "none" ? "" : entry?.reasoning_effort,
        name,
    ]
        .filter(Boolean)
        .join(" · ");

const localAgent = (model: string) =>
    (
        ({
            "codex-local": "Codex",
            "claude-local": "Claude Code",
            "agy-local": "Antigravity · agy",
            "zcode-local": "ZCode",
        }) as Record<string, string>
    )[model] ?? model;
const language = (id: string) =>
    (
        ({
            "zh-CN": t.workspace.simplified,
            "zh-TW": t.workspace.traditional,
            en: "English",
        }) as Record<string, string>
    )[id] ?? id;

export default function ModelPicker(props: {
    opts: HomeOptions;
    busy: boolean;
}) {
    const view = () =>
        props.opts.optKey().trim() ? null : settingsStore.channels();
    const routed = () => {
        const v = view();
        const c = v?.channels.find((ch) => ch.id === v.active_id);
        if (!v || !c) return props.opts.optKey().trim() ? t.home.optKey : "";
        if (c.preset === "local-agent") return localAgent(v.active_model);
        return describe(
            c.name || c.id,
            v.active_model,
            c.models.find((m) => wire(m) === v.active_model),
        );
    };
    // 后端按渠道 ID 和上游模型名选路，同一上游的多个别名只能选一次。
    const choices = createMemo(
        () =>
            view()?.channels.flatMap((c) => {
                if (!c.enabled || !(c.has_api_key || c.has_env_key)) return [];
                const seen = new Set<string>();
                return c.models.flatMap((m) => {
                    const model = wire(m);
                    if (m.enabled === false || seen.has(model)) return [];
                    seen.add(model);
                    return [
                        {
                            key: JSON.stringify([c.id, model]),
                            channel: c.id,
                            model,
                            label:
                                c.preset === "local-agent"
                                    ? localAgent(model)
                                    : describe(c.name || c.id, model, m),
                        },
                    ];
                });
            }) ?? [],
    );
    const select = (key: string) => {
        const choice = choices().find((x) => x.key === key);
        props.opts.setCustom(key === "custom");
        props.opts.setOptChannel(choice?.channel ?? "");
        props.opts.setOptModel(choice?.model ?? "");
    };

    return (
        <div class="home-pickers">
            <div class="model-menu">
                <Icon name="agent" size={17} />
                <label class="screen-reader" for="home-model">
                    {t.home.channelModel}
                </label>
                <select
                    id="home-model"
                    class="tx-select"
                    disabled={props.busy}
                    value={
                        props.opts.custom()
                            ? "custom"
                            : props.opts.optChannel()
                              ? JSON.stringify([
                                    props.opts.optChannel(),
                                    props.opts.optModel(),
                                ])
                              : ""
                    }
                    onChange={(e) => select(e.currentTarget.value)}
                >
                    <option value="">
                        {routed()
                            ? [t.home.defaultRoute, routed()].join(" · ")
                            : t.home.optDefault}
                    </option>
                    <For each={choices()}>
                        {(choice) => (
                            <option value={choice.key}>{choice.label}</option>
                        )}
                    </For>
                    <option value="custom">{t.home.customModel}</option>
                </select>
                <Show when={props.opts.custom()}>
                    <input
                        aria-label={t.home.modelName}
                        placeholder={t.home.modelName}
                        value={props.opts.optModel()}
                        disabled={props.busy}
                        required
                        pattern=".*\S.*"
                        onInput={(e) =>
                            props.opts.setOptModel(e.currentTarget.value)
                        }
                    />
                </Show>
            </div>
            <label class="language-menu">
                <Icon name="language" size={17} />
                <span class="screen-reader">{t.home.optLang}</span>
                <select
                    class="tx-select"
                    disabled={props.busy}
                    value={props.opts.optLang()}
                    onChange={(e) =>
                        props.opts.setOptLang(e.currentTarget.value)
                    }
                >
                    <option value="">
                        {t.home.defaultRoute} ·{" "}
                        {language(settingsStore.settings()?.target_lang || "…")}
                    </option>
                    <For each={TARGET_LANGS}>
                        {(lang) => (
                            <option value={lang}>{language(lang)}</option>
                        )}
                    </For>
                </select>
            </label>
        </div>
    );
}
