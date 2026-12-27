// channels/ProbeModal —— 逐模型测试弹窗（带 runSeq 跨渠道防串数据守卫 + 忙碌禁关）。

import {
    createEffect,
    createMemo,
    createSignal,
    For,
    Index,
    on,
    Show,
    untrack,
} from "solid-js";
import { apiErrText, type Channel, type ProbeReport } from "../api/client";
import Dialog from "../components/Dialog";
import { colonJoin, dashJoin, t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { chipText, verdictCls, verdictText, type TestRow } from "./model";

export default function ProbeModal(props: {
    channel: Channel | null;
    initialModel?: string;
    onReport(channelId: string, report: ProbeReport): void;
    onError(text: string): void;
    onProbingChange?(probing: boolean): void;
    onClose(): void;
}) {
    const [model, setModel] = createSignal("");
    const [rows, setRows] = createSignal<TestRow[]>([]);
    const [probing, setProbing] = createSignal(false);
    // 弹层内联错误——<dialog> top layer 会遮蔽外层 .form-msg，须在弹窗内部直接呈现
    const [err, setErr] = createSignal("");
    let selEl: HTMLSelectElement | undefined;
    // 跨渠道/关闭防串数据代次闸：切换渠道或关窗递增 runSeq，迟到探针结果自动丢弃
    let runSeq = 0;
    const ep = () => t.settings.channels;

    // createMemo 对字符串 id 做 === 去重：同渠道 refreshChannels() 返回新对象引用时
    // channelId() 不变，绝不触发重置 effect / 递增 runSeq / 丢弃探针结果
    const channelId = createMemo(() => props.channel?.id ?? "");
    createEffect(
        on(channelId, () => {
            const c = untrack(() => props.channel);
            runSeq++;
            setModel(
                props.initialModel ||
                    c?.models.find((m) => m.enabled)?.model ||
                    c?.models[0]?.model ||
                    "",
            );
            setRows([]);
            setErr("");
            setProbing(false);
            props.onProbingChange?.(false);
        }),
    );

    // 同渠道刷新产生新 models 数组对象时，保持 select DOM 值与 model() 信号一致
    createEffect(() => {
        void props.channel?.models;
        const m = model();
        queueMicrotask(() => {
            if (selEl && m) selEl.value = m;
        });
    });

    const runModels = async (names: string[]) => {
        const c = props.channel;
        if (!c || !names.length || probing()) return;
        const cid = c.id;
        const mySeq = ++runSeq;
        setErr("");
        setProbing(true);
        props.onProbingChange?.(true);
        try {
            const r = await settingsStore.probeChannel(cid, names);
            if (mySeq !== runSeq || props.channel?.id !== cid) return;
            props.onReport(cid, r);
            const nextRows: TestRow[] = Object.entries(r.models ?? {}).map(
                ([uid, mr]) => ({
                    name: uid,
                    sample: mr.sample,
                    verdict: mr.verdict,
                    latency_s: mr.latency_s,
                    detail: mr.detail,
                    listed: mr.listed,
                }),
            );
            if (!nextRows.length && r.stage1) {
                nextRows.push({
                    name: "stage1",
                    verdict: r.stage1.verdict ?? "unreachable",
                    detail: r.stage1.detail,
                });
            }
            setRows((cur) => [...nextRows, ...cur]);
        } catch (e) {
            if (mySeq !== runSeq || props.channel?.id !== cid) return;
            const text = colonJoin(ep().probeFailed, apiErrText(e));
            setErr(text);
            props.onError(text);
        } finally {
            if (mySeq === runSeq) {
                setProbing(false);
                props.onProbingChange?.(false);
            }
        }
    };

    const run = () => {
        const name = model();
        if (name) return runModels([name]);
    };

    const runAll = () => {
        const c = props.channel;
        if (!c) return;
        const enabled = c.models
            .filter((m) => m.enabled && m.model.trim())
            .map((m) => m.model);
        const names = enabled.length
            ? enabled
            : c.models.map((m) => m.model).filter((n) => n.trim());
        if (names.length) return runModels(names);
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
                            {dashJoin(ep().testTitle, c().name || c().id)}
                        </h3>
                        <p class="muted">{ep().sampleHint}</p>
                        <Show
                            when={c().models.length > 0}
                            fallback={
                                <p class="muted ch-test-empty">
                                    {ep().testNoModels}
                                </p>
                            }
                        >
                            <div class="ch-test-bar">
                                <select
                                    ref={(el) => (selEl = el)}
                                    class="tx-select"
                                    aria-label={ep().colName}
                                    value={model()}
                                    disabled={probing()}
                                    onChange={(e) =>
                                        setModel(e.currentTarget.value)
                                    }
                                >
                                    <Index each={c().models}>
                                        {(m) => (
                                            <option
                                                value={m().model}
                                                selected={m().model === model()}
                                            >
                                                {chipText(m())}
                                            </option>
                                        )}
                                    </Index>
                                </select>
                                <button
                                    type="button"
                                    class="btn-primary"
                                    disabled={probing() || !model()}
                                    onClick={() => void run()}
                                >
                                    {probing()
                                        ? ep().testRunning
                                        : ep().testRun}
                                </button>
                                <Show when={c().models.length > 1}>
                                    <button
                                        type="button"
                                        class="btn-ghost"
                                        disabled={probing()}
                                        onClick={() => void runAll()}
                                    >
                                        {ep().testAll}
                                    </button>
                                </Show>
                            </div>
                        </Show>
                        <Show when={err()}>
                            <p class="form-error" role="alert">
                                {err()}
                            </p>
                        </Show>
                        <div class="ch-test-rows">
                            <Show
                                when={rows().length > 0}
                                fallback={<p class="muted">{ep().testEmpty}</p>}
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
                                            <Show when={row.sample}>
                                                <span class="ch-test-detail">
                                                    {row.sample}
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
