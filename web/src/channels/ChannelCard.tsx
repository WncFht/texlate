// channels/ChannelCard —— 单张渠道卡展示与快捷操作。

import { createSignal, For, Show } from "solid-js";
import type {
    Channel,
    ChannelRoute,
    ProbeReport,
    ModelRuntime,
} from "../api/client";
import ModelHealth from "./ModelHealth";
import { fmt, t } from "../i18n";
import {
    CHIP_MAX,
    chipText,
    credText,
    probeAt,
    verdictCls,
    verdictText,
} from "./model";

// 仅标记回环端点，不能从模型名判断请求是否发往本机。
function isLoopback(baseUrl: string) {
    try {
        const host = new URL(baseUrl).hostname;
        return (
            host === "localhost" ||
            host === "[::1]" ||
            /^127\.\d+\.\d+\.\d+$/.test(host)
        );
    } catch {
        return false;
    }
}

export default function ChannelCard(props: {
    channel: Channel;
    presetName: string;
    active: boolean;
    cooling: boolean;
    route: ChannelRoute;
    report: ProbeReport | null;
    busy: boolean;
    probing: boolean;
    onToggleEnabled(): void;
    onPin(model: string): void;
    runtime?: ModelRuntime[];
    onProbe(model?: string): void;
    onManage(): void;
    onEdit(): void;
    onDelete(): void;
}) {
    const ep = () => t.settings.channels;
    const [expanded, setExpanded] = createSignal(false);
    const pinned = () => props.route.channel_id === props.channel.id;
    const selected = (name: string) => pinned() && props.route.model === name;
    const visible = () => {
        const models = props.channel.models;
        if (expanded()) return models;
        return models.filter((m, i) => i < CHIP_MAX || selected(m.model));
    };
    const hiddenCount = () => props.channel.models.length - visible().length;
    const moreLabel = (template: string) =>
        expanded() ? ep().lessModels : fmt(template, { n: hiddenCount() });
    return (
        <li
            class="ch-card"
            classList={{ off: !props.channel.enabled, active: props.active }}
        >
            <div class="ch-head">
                <strong>{props.channel.name || props.channel.id}</strong>
                <Show when={isLoopback(props.channel.base_url)}>
                    <span class="ch-preset">{ep().localEndpoint}</span>
                </Show>
                <Show when={props.presetName}>
                    <span class="ch-preset">{props.presetName}</span>
                </Show>
                <Show when={props.active}>
                    <span class="ch-badge ok">{ep().routedBadge}</span>
                </Show>
                <Show when={props.cooling}>
                    <span class="ch-badge warn">{ep().coolingBadge}</span>
                </Show>
                <span class="ch-spacer" />
                <label class="ch-toggle">
                    <input
                        type="checkbox"
                        aria-label={`${ep().enabledTip} · ${props.channel.name || props.channel.id}`}
                        checked={props.channel.enabled}
                        disabled={props.busy}
                        onChange={() => props.onToggleEnabled()}
                    />
                    {ep().enabledTip}
                </label>
            </div>
            <div class="ch-url">{props.channel.base_url}</div>
            <Show when={props.channel.models.length > 0}>
                <div class="ch-models">
                    <For each={visible()}>
                        {(m) => (
                            <div class="ch-model-line">
                                <div class="ch-model-main">
                                    <button
                                        type="button"
                                        class="ch-chip"
                                        aria-label={fmt(ep().pickModel, {
                                            channel:
                                                props.channel.name ||
                                                props.channel.id,
                                            model: chipText(m),
                                        })}
                                        aria-pressed={selected(m.model)}
                                        disabled={
                                            props.busy ||
                                            !props.channel.enabled ||
                                            !m.enabled
                                        }
                                        onClick={() => {
                                            if (!selected(m.model))
                                                props.onPin(m.model);
                                        }}
                                        classList={{ off: !m.enabled }}
                                        title={
                                            m.reasoning_effort
                                                ? `${chipText(m)} · ${ep().colEffortTip}: ${m.reasoning_effort}`
                                                : chipText(m)
                                        }
                                    >
                                        {m.model}
                                        <Show when={m.redirect_model}>
                                            <i class="ch-chip-red">
                                                ({m.redirect_model})
                                            </i>
                                        </Show>
                                        <Show when={m.reasoning_effort}>
                                            <i
                                                class="ch-chip-eff"
                                                title={ep().colEffortTip}
                                            >
                                                {m.reasoning_effort}
                                            </i>
                                        </Show>
                                        <Show when={selected(m.model)}>
                                            <span class="ch-selected">
                                                {ep().selected}
                                            </span>
                                        </Show>
                                    </button>
                                    <button
                                        class="btn-ghost ch-try"
                                        type="button"
                                        disabled={props.probing || props.busy}
                                        onClick={() => props.onProbe(m.model)}
                                    >
                                        {ep().tryModel}
                                    </button>
                                </div>
                                <ModelHealth
                                    probe={props.report?.models?.[m.model]}
                                    runtime={props.runtime?.find(
                                        (x) =>
                                            x.channel_id === props.channel.id &&
                                            x.model ===
                                                (m.redirect_model || m.model),
                                    )}
                                    loaded={props.runtime !== undefined}
                                />
                            </div>
                        )}
                    </For>
                    <Show when={expanded() || hiddenCount() > 0}>
                        <button
                            type="button"
                            class="ch-chip ch-more"
                            aria-expanded={expanded()}
                            aria-label={moreLabel(ep().moreModels)}
                            onClick={() => setExpanded(!expanded())}
                        >
                            {moreLabel(ep().moreN)}
                        </button>
                    </Show>
                </div>
            </Show>
            <div class="ch-meta">
                <span>{credText(props.channel)}</span>
                <Show when={props.channel.max_concurrency}>
                    <span class="muted">
                        {fmt(ep().concN, {
                            n: props.channel.max_concurrency ?? 0,
                        })}
                    </span>
                </Show>
                <Show when={props.report}>
                    {(r) => (
                        <span class="ch-probe">
                            {ep().directory} · {probeAt(r())}
                            <i
                                class={`ch-badge ${verdictCls(
                                    r().stage1?.verdict ?? "",
                                )}`}
                            >
                                {verdictText(r().stage1?.verdict ?? "")}
                            </i>
                        </span>
                    )}
                </Show>
            </div>
            <div class="ch-actions">
                <button
                    type="button"
                    class="btn-ghost"
                    onClick={() => props.onManage()}
                >
                    {ep().manageModels}
                </button>
                <button
                    type="button"
                    class="btn-ghost"
                    disabled={
                        props.busy ||
                        !props.channel.enabled ||
                        !props.channel.models.length ||
                        (pinned() && !props.route.model)
                    }
                    onClick={() => props.onPin("")}
                >
                    {ep().pinRoute}
                </button>
                <Show when={props.channel.models.length !== 1}>
                    <button
                        type="button"
                        class="btn-ghost ch-probe-button"
                        disabled={props.probing}
                        onClick={() => props.onProbe()}
                    >
                        {ep().probe}
                    </button>
                </Show>
                <button
                    type="button"
                    class="btn-ghost"
                    onClick={() => props.onEdit()}
                >
                    {ep().edit}
                </button>
                <button
                    type="button"
                    class="btn-ghost"
                    disabled={props.busy}
                    onClick={() => props.onDelete()}
                >
                    {ep().del}
                </button>
            </div>
        </li>
    );
}
