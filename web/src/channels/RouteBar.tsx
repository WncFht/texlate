// channels/RouteBar —— 渠道路由选择器 + 下一请求真实决议行。
// 仅列出已启用渠道下的已启用模型（m.enabled）；停用/已删旧档走 disabled 合成项回显。

import { createEffect, For, Show } from "solid-js";
import type { Channel, ChannelsView } from "../api/client";
import { fmt, t } from "../i18n";
import { chipText, routeSelKnown, routeSelOf, routeSelPick } from "./model";

export default function RouteBar(props: {
    view: ChannelsView;
    channels: Channel[];
    busy: boolean;
    onSelect(channelId: string, model: string): Promise<boolean>;
}) {
    let routeSelEl: HTMLSelectElement | undefined;
    const ep = () => t.settings.channels;
    const selVal = () => routeSelOf(props.view.route);
    const known = () => routeSelKnown(props.view.route, props.channels);

    // 渠道列表刷新导致 <optgroup>/<option> 重建后，显式回写 select DOM 值保持与 selVal() 一致
    createEffect(() => {
        void props.channels;
        const v = selVal();
        queueMicrotask(() => {
            if (routeSelEl) routeSelEl.value = v;
        });
    });

    const synthLabel = () => {
        const r = props.view.route;
        const cid = r.channel_id ?? "auto";
        const model = r.model ?? "";
        if (cid === "auto") return fmt(ep().autoModel, { model });
        const c = props.channels.find((x) => x.id === cid);
        const nm = c?.name || cid;
        return model ? `${nm} · ${model}` : fmt(ep().chAuto, { name: nm });
    };

    const activeName = () => {
        const id = props.view.active_id;
        return props.channels.find((c) => c.id === id)?.name || id;
    };

    const pinCooling = () => {
        const cid = props.view.route.channel_id;
        return (
            cid != null && cid !== "auto" && props.view.cooling.includes(cid)
        );
    };

    const onChange = async (value: string) => {
        const [cid, model] = routeSelPick(value);
        const saved = await props.onSelect(cid, model);
        if (!saved && routeSelEl) routeSelEl.value = selVal();
    };

    return (
        <div class="ch-routing">
            <div class="ch-active" role="status">
                <span>{ep().activeNow}</span>
                <strong classList={{ unavailable: !props.view.active_id }}>
                    {props.view.active_id
                        ? `${activeName()} · ${props.view.active_model}`
                        : ep().activeNone}
                </strong>
                <Show when={pinCooling()}>
                    <span class="unavailable">{ep().activeCooling}</span>
                </Show>
            </div>
            <Show when={props.channels.length > 1 || !known()}>
                <div class="ch-route">
                    <span class="ch-route-label">{ep().route}</span>
                    <select
                        ref={(el) => (routeSelEl = el)}
                        class="tx-select"
                        aria-label={ep().route}
                        value={selVal()}
                        disabled={props.busy}
                        onChange={(e) => void onChange(e.currentTarget.value)}
                    >
                        <option value="auto">{ep().routeAuto}</option>
                        <For each={props.channels.filter((c) => c.enabled)}>
                            {(c) => (
                                <optgroup label={c.name || c.id}>
                                    <option value={`${c.id}|`}>
                                        {fmt(ep().chAuto, {
                                            name: c.name || c.id,
                                        })}
                                    </option>
                                    <For
                                        each={c.models.filter((m) => m.enabled)}
                                    >
                                        {(m) => (
                                            <option
                                                value={`${c.id}|${m.model}`}
                                            >
                                                {c.name || c.id} · {chipText(m)}
                                            </option>
                                        )}
                                    </For>
                                </optgroup>
                            )}
                        </For>
                        <Show when={!known()}>
                            <option value={selVal()} disabled>
                                {synthLabel()}
                            </option>
                        </Show>
                    </select>
                    <Show when={selVal() !== "auto"}>
                        <button
                            type="button"
                            class="btn-ghost"
                            disabled={props.busy}
                            onClick={() => void onChange("auto")}
                        >
                            {ep().useAuto}
                        </button>
                    </Show>
                </div>
                <div class="muted ch-route-hint">{ep().routeHint}</div>
            </Show>
        </div>
    );
}
