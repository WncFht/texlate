// channels/ProbeModal —— 逐模型测试弹窗（带 runSeq 跨渠道防串数据守卫 + 忙碌禁关）。

import { createEffect, createSignal, For, Show } from "solid-js";
import { apiErrText, type Channel, type ProbeReport } from "../api/client";
import Dialog from "../components/Dialog";
import { t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { chipText, verdictCls, verdictText, type TestRow } from "./model";

export default function ProbeModal(props: {
    channel: Channel | null;
    onReport(channelId: string, report: ProbeReport): void;
    onError(text: string): void;
    onProbingChange?(probing: boolean): void;
    onClose(): void;
}) {
    const [model, setModel] = createSignal("");
    const [rows, setRows] = createSignal<TestRow[]>([]);
    const [probing, setProbing] = createSignal(false);
    // 跨渠道/关闭防串数据代次闸：切换渠道或关窗递增 runSeq，迟到探针结果自动丢弃
    let runSeq = 0;
    const ep = () => t.settings.channels;

    createEffect(() => {
        const c = props.channel;
        runSeq++;
        setModel(c?.models[0]?.model ?? "");
        setRows([]);
        setProbing(false);
        props.onProbingChange?.(false);
    });

    const run = async () => {
        const c = props.channel;
        const name = model();
        if (!c || !name || probing()) return;
        const cid = c.id;
        const mySeq = ++runSeq;
        setProbing(true);
        props.onProbingChange?.(true);
        try {
            const r = await settingsStore.probeChannel(cid, [name]);
            if (mySeq !== runSeq || props.channel?.id !== cid) return;
            props.onReport(cid, r);
            const nextRows: TestRow[] = Object.entries(r.models ?? {}).map(
                ([uid, mr]) => ({
                    name: uid,
                    verdict: mr.verdict,
                    latency_s: mr.latency_s,
                    detail: mr.detail,
                    listed: mr.listed,
                }),
            );
            if (!nextRows.length && r.stage1) {
                nextRows.push({
                    name: "stage1",
                    verdict: r.stage1.verdict,
                    detail: r.stage1.detail,
                });
            }
            setRows((cur) => [...nextRows, ...cur]);
        } catch (e) {
            if (mySeq !== runSeq || props.channel?.id !== cid) return;
            props.onError(`${ep().probeFailed}：${apiErrText(e)}`);
        } finally {
            if (mySeq === runSeq) {
                setProbing(false);
                props.onProbingChange?.(false);
            }
        }
    };

    return (
        <Dialog
            open={props.channel !== null}
            onClose={props.onClose}
            busy={probing()}
            ariaLabel={ep().testTitle}
        >
            <Show when={props.channel}>
                {(c) => (
                    <div class="ch-box">
                        <h3 class="ch-box-title">
                            {ep().testTitle}——{c().name || c().id}
                        </h3>
                        <div class="ch-test-bar">
                            <select
                                class="tx-select"
                                value={model()}
                                disabled={probing()}
                                onChange={(e) =>
                                    setModel(e.currentTarget.value)
                                }
                            >
                                <For each={c().models}>
                                    {(m) => (
                                        <option value={m.model}>
                                            {chipText(m)}
                                        </option>
                                    )}
                                </For>
                            </select>
                            <button
                                type="button"
                                class="btn-primary"
                                disabled={probing() || !model()}
                                onClick={() => void run()}
                            >
                                {probing() ? ep().testRunning : ep().testRun}
                            </button>
                        </div>
                        <div class="ch-test-rows">
                            <Show
                                when={rows().length > 0}
                                fallback={
                                    <p class="muted">{ep().testEmpty}</p>
                                }
                            >
                                <For each={rows()}>
                                    {(row) => (
                                        <div class="ch-test-row">
                                            <code>{row.name}</code>
                                            <i
                                                class={`ch-badge ${verdictCls(
                                                    row.verdict,
                                                )}`}
                                            >
                                                {verdictText(row.verdict)}
                                                {row.latency_s
                                                    ? ` ${row.latency_s}s`
                                                    : ""}
                                            </i>
                                            <Show when={row.listed === false}>
                                                <span class="muted">
                                                    {ep().unlisted}
                                                </span>
                                            </Show>
                                            <Show when={row.detail}>
                                                <span
                                                    class="muted ch-test-detail"
                                                    title={row.detail}
                                                >
                                                    {row.detail}
                                                </span>
                                            </Show>
                                        </div>
                                    )}
                                </For>
                            </Show>
                        </div>
                        <div class="ch-box-foot">
                            <button
                                type="button"
                                class="btn-ghost"
                                disabled={probing()}
                                onClick={() => props.onClose()}
                            >
                                {ep().close}
                            </button>
                        </div>
                    </div>
                )}
            </Show>
        </Dialog>
    );
}
