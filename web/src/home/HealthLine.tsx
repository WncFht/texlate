// HealthLine —— Home 后端健康行：dot + 状态文案 + local(版本/编译器统计) /
// server(在线队列深度)；未连接出「重试」钮。

import { Show } from "solid-js";
import { fmt, t } from "../i18n";
import type { HomeHealth } from "./health";

export default function HealthLine(props: { hh: HomeHealth }) {
    const local = () => {
        const h = props.hh.health();
        return h?.mode === "local" ? h : null;
    };
    const serverQueue = () => {
        const h = props.hh.health();
        return h?.mode === "server" ? (h.queue_depth ?? null) : null;
    };

    return (
        <p
            class="health"
            role="status"
            classList={{
                checking: props.hh.healthPending(),
                bad: !props.hh.healthPending() && !props.hh.health()?.ok,
            }}
        >
            <i class="dot" />
            {props.hh.healthPending()
                ? t.home.healthChecking
                : props.hh.health()?.ok
                  ? t.home.healthOk
                  : t.home.healthBad}
            <Show when={!props.hh.healthPending() && props.hh.health()?.ok}>
                <Show when={local()}>
                    {(lh) => (
                        <span
                            class="muted"
                            title={
                                lh().compilers.pymupdf
                                    ? t.home.alignSentence
                                    : t.home.alignParagraph
                            }
                        >
                            v{lh().version} · {t.home.compilers}{" "}
                            {props.hh.compilersStat()}
                        </span>
                    )}
                </Show>
                <Show when={!local() && serverQueue() != null}>
                    <span class="muted">
                        {fmt(t.home.serverQueue, { n: serverQueue()! })}
                    </span>
                </Show>
            </Show>
            <Show when={!props.hh.healthPending() && !props.hh.health()?.ok}>
                <button
                    type="button"
                    class="btn-ghost health-retry"
                    onClick={() => props.hh.recheck()}
                >
                    {t.home.retry}
                </button>
            </Show>
        </p>
    );
}
