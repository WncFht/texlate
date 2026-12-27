import { fmtElapsed } from "../time";
import { Show } from "solid-js";
import type { ModelRuntime, ProbeModelReport } from "../api/client";
import { fmt, t } from "../i18n";
import { localTime, verdictCls, verdictText } from "./model";

export default function ModelHealth(props: {
    probe?: ProbeModelReport;
    runtime?: ModelRuntime;
    loaded: boolean;
}) {
    const ep = () => t.settings.channels;
    return (
        <div class="ch-health">
            <Show when={props.probe} fallback={<span>{ep().untested}</span>}>
                {(p) => (
                    <span title={p().detail}>
                        {ep().lastTest}{" "}
                        <i class={`ch-badge ${verdictCls(p().verdict)}`}>
                            {verdictText(p().verdict)}
                        </i>
                        {p().latency_s ? ` ${p().latency_s}s` : ""}
                        {p().at ? " · " + localTime(p().at!) : ""}
                    </span>
                )}
            </Show>
            <Show
                when={props.runtime}
                fallback={
                    <Show when={props.loaded}>
                        <span>{ep().noHistory}</span>
                    </Show>
                }
            >
                {(r) => (
                    <details>
                        <summary>
                            {fmt(ep().history, {
                                n: r().tasks,
                                readable: r().readable,
                                elapsed: fmtElapsed(r().avg_duration_s),
                            })}
                        </summary>
                        <div>
                            {fmt(ep().callsSummary, {
                                calls: r().calls,
                                retries: r().retries,
                                truncated: r().truncated_calls,
                            })}{" "}
                            · {fmt(ep().failureCount, { n: r().failed })}
                        </div>
                        <Show when={r().last_success_at}>
                            {(at) => (
                                <div>
                                    {ep().deliveryAt} · {localTime(at() * 1000)}
                                </div>
                            )}
                        </Show>
                        <Show when={r().last_failure_at}>
                            {(at) => (
                                <div>
                                    {ep().failureAt} · {localTime(at() * 1000)}
                                </div>
                            )}
                        </Show>
                        <small>{ep().sampleScope}</small>
                    </details>
                )}
            </Show>
        </div>
    );
}
