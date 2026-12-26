// channels/ChannelCard —— 单张渠道卡展示与快捷操作。

import { For, Show } from "solid-js";
import type { Channel, ProbeReport } from "../api/client";
import { fmt, t } from "../i18n";
import {
    CHIP_MAX,
    chipText,
    credText,
    probeAt,
    verdictCls,
    verdictText,
} from "./model";

export default function ChannelCard(props: {
    channel: Channel;
    presetName: string;
    active: boolean;
    cooling: boolean;
    pinned: boolean;
    report: ProbeReport | null;
    busy: boolean;
    probing: boolean;
    onToggleEnabled(): void;
    onPin(): void;
    onProbe(): void;
    onEdit(): void;
    onDelete(): void;
}) {
    const ep = () => t.settings.channels;
    return (
        <li class="ch-card" classList={{ off: !props.channel.enabled }}>
            <div class="ch-head">
                <strong>{props.channel.name || props.channel.id}</strong>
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
                    <For each={props.channel.models.slice(0, CHIP_MAX)}>
                        {(m) => (
                            <code
                                class="ch-chip"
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
                            </code>
                        )}
                    </For>
                    <Show when={props.channel.models.length > CHIP_MAX}>
                        <code class="ch-chip ch-more">
                            {fmt(ep().moreN, {
                                n: props.channel.models.length - CHIP_MAX,
                            })}
                        </code>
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
                            {fmt(ep().at, { at: probeAt(r()) })}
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
                    disabled={props.busy || props.pinned}
                    onClick={() => props.onPin()}
                >
                    {ep().pinRoute}
                </button>
                <button
                    type="button"
                    class="btn-ghost"
                    disabled={props.probing}
                    onClick={() => props.onProbe()}
                >
                    {ep().probe}
                </button>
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
