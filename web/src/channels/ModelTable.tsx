// channels/ModelTable —— 渠道抽屉内的模型行式表格（批处理 / 行内搜索 / 重定向 / 推理档 / 并发 / 启用）。

import { createSignal, For, Show } from "solid-js";
import {
    REASONING_EFFORTS,
    type ChannelModel,
    type ProbeModelReport,
    type ReasoningEffort,
} from "../api/client";
import Icon from "../components/Icon";
import { fmt, t } from "../i18n";
import {
    blankModel,
    concOf,
    lowerModel,
    MAX_CONC,
    MAX_MODELS,
    stripPrefix,
    verdictCls,
    verdictText,
} from "./model";

export default function ModelTable(props: {
    models: ChannelModel[];
    baseUrl: string;
    fetching: boolean;
    modelStatus(name: string): ProbeModelReport | null;
    duplicateNames?: ReadonlySet<string>;
    testHint?: string;
    testingModel?: string | null;
    onTestModel?(name: string): void;
    onChange(next: ChannelModel[]): void;
    onFetch(): void;
    onExport(): void;
}) {
    const [sel, setSel] = createSignal<Set<number>>(new Set());
    const [filter, setFilter] = createSignal("");
    const ep = () => t.settings.channels;
    const filterActive = () => filter().trim().length > 0;

    const modelName = (i: number) => props.models[i].model.trim();
    const invalidName = (i: number) =>
        !modelName(i) || props.duplicateNames?.has(modelName(i));

    const setModel = (i: number, patch: Partial<ChannelModel>) =>
        props.onChange(
            props.models.map((m, j) => (j === i ? { ...m, ...patch } : m)),
        );

    const moveModel = (i: number, dir: -1 | 1) => {
        const j = i + dir;
        if (j < 0 || j >= props.models.length) return;
        const next = [...props.models];
        [next[i], next[j]] = [next[j], next[i]];
        setSel(new Set<number>());
        props.onChange(next);
    };

    const removeModels = (idxs: ReadonlySet<number>) => {
        props.onChange(props.models.filter((_, i) => !idxs.has(i)));
        setSel(new Set<number>());
    };

    const addModel = () => {
        if (props.models.length >= MAX_MODELS) return;
        setFilter("");
        props.onChange([...props.models, blankModel()]);
    };

    const visibleIdx = (): number[] => {
        const q = filter().trim().toLowerCase();
        return props.models
            .map((m, i) => ({ m, i }))
            .filter(
                ({ m }) =>
                    !q ||
                    m.model.toLowerCase().includes(q) ||
                    (m.redirect_model ?? "").toLowerCase().includes(q),
            )
            .map(({ i }) => i);
    };

    // 批处理仅作用在当前过滤后可见的已勾选行，避免误删/误改被筛选隐藏的模型
    const visSelSet = (): Set<number> => {
        const cur = sel();
        const out = new Set<number>();
        for (const i of visibleIdx()) {
            if (cur.has(i)) out.add(i);
        }
        return out;
    };

    const batchMap = (f: (m: ChannelModel) => ChannelModel) => {
        const cur = visSelSet();
        props.onChange(props.models.map((m, i) => (cur.has(i) ? f(m) : m)));
    };

    const batchLower = () => batchMap(lowerModel);
    const batchStrip = () =>
        batchMap((m) => ({ ...m, model: stripPrefix(m.model) }));
    const batchEnable = (on: boolean) =>
        batchMap((m) => ({ ...m, enabled: on }));

    const selAllChecked = () => {
        const vis = visibleIdx();
        return vis.length > 0 && vis.every((i) => sel().has(i));
    };

    const toggleSelAll = (on: boolean) => {
        const next = new Set(sel());
        for (const i of visibleIdx()) {
            if (on) next.add(i);
            else next.delete(i);
        }
        setSel(next);
    };

    const toggleSel = (i: number, on: boolean) => {
        const next = new Set(sel());
        if (on) next.add(i);
        else next.delete(i);
        setSel(next);
    };

    return (
        <>
            <div class="ch-mtools">
                <button
                    type="button"
                    class="btn-ghost"
                    disabled={
                        !props.baseUrl.trim() ||
                        props.fetching ||
                        props.models.length >= MAX_MODELS
                    }
                    onClick={() => props.onFetch()}
                >
                    {props.fetching ? ep().fetchLoading : ep().fetchModels}
                </button>
                <button
                    type="button"
                    class="btn-ghost"
                    disabled={props.models.length >= MAX_MODELS}
                    onClick={addModel}
                >
                    {ep().addModel}
                </button>
                <button
                    type="button"
                    class="btn-ghost"
                    disabled={!props.models.length}
                    title={ep().exportTip}
                    onClick={() => props.onExport()}
                >
                    {ep().exportModels}
                </button>
                <span class="ch-spacer" />
                <span class="muted">
                    {fmt(ep().modelsCount, { n: props.models.length })}
                </span>
            </div>
            <Show when={props.testHint && props.models.length}>
                <span class="muted">{props.testHint}</span>
            </Show>
            <Show when={visSelSet().size > 0}>
                <div class="ch-mbatch">
                    <span>{fmt(ep().selN, { n: visSelSet().size })}</span>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={() => batchEnable(true)}
                    >
                        {ep().batchEnable}
                    </button>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={() => batchEnable(false)}
                    >
                        {ep().batchDisable}
                    </button>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={batchLower}
                    >
                        {ep().batchLower}
                    </button>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={batchStrip}
                    >
                        {ep().batchStrip}
                    </button>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={() => removeModels(visSelSet())}
                    >
                        {ep().batchDel}
                    </button>
                </div>
            </Show>
            <div class="ch-mtable-scroll">
                <table class="ch-mtable">
                    <thead>
                        <tr>
                            <th class="ch-cb">
                                <input
                                    type="checkbox"
                                    aria-label={ep().colSelectAll}
                                    checked={selAllChecked()}
                                    onChange={(e) =>
                                        toggleSelAll(e.currentTarget.checked)
                                    }
                                />
                            </th>
                            <th class="ch-idx">#</th>
                            <th>
                                {ep().colName}
                                <input
                                    class="ch-th-search"
                                    aria-label={ep().searchPh}
                                    placeholder={ep().searchPh}
                                    value={filter()}
                                    onInput={(e) =>
                                        setFilter(e.currentTarget.value)
                                    }
                                />
                            </th>
                            <th>{ep().colRedirect}</th>
                            <th title={ep().colEffortTip}>{ep().colEffort}</th>
                            <th class="ch-conc">{ep().colConc}</th>
                            <th class="ch-on">{ep().colEnabled}</th>
                            <th>{ep().colStatus}</th>
                            <th />
                        </tr>
                    </thead>
                    <tbody>
                        <Show
                            when={visibleIdx().length > 0}
                            fallback={
                                <tr>
                                    <td colspan={9} class="muted">
                                        {filterActive()
                                            ? ep().fetchNoMatch
                                            : ep().modelsEmpty}
                                    </td>
                                </tr>
                            }
                        >
                            <For each={visibleIdx()}>
                                {(i) => (
                                    <tr
                                        classList={{
                                            off: !props.models[i].enabled,
                                        }}
                                    >
                                        <td class="ch-cb">
                                            <input
                                                type="checkbox"
                                                aria-label={fmt(
                                                    ep().colSelectRow,
                                                    {
                                                        n: i + 1,
                                                    },
                                                )}
                                                checked={sel().has(i)}
                                                onChange={(e) =>
                                                    toggleSel(
                                                        i,
                                                        e.currentTarget.checked,
                                                    )
                                                }
                                            />
                                        </td>
                                        <td class="ch-idx">{i + 1}</td>
                                        <td data-label={ep().colName}>
                                            <input
                                                class="ch-cell-in"
                                                aria-label={ep().colName}
                                                aria-invalid={invalidName(i)}
                                                value={props.models[i].model}
                                                onInput={(e) =>
                                                    setModel(i, {
                                                        model: e.currentTarget
                                                            .value,
                                                    })
                                                }
                                            />
                                        </td>
                                        <td data-label={ep().colRedirect}>
                                            <input
                                                class="ch-cell-in"
                                                aria-label={ep().colRedirect}
                                                placeholder={ep().redirectPh}
                                                value={
                                                    props.models[i]
                                                        .redirect_model ?? ""
                                                }
                                                onInput={(e) =>
                                                    setModel(i, {
                                                        redirect_model:
                                                            e.currentTarget
                                                                .value,
                                                    })
                                                }
                                            />
                                        </td>
                                        <td data-label={ep().colEffort}>
                                            <select
                                                class="ch-cell-in"
                                                aria-label={ep().colEffort}
                                                title={ep().colEffortTip}
                                                value={
                                                    props.models[i]
                                                        .reasoning_effort ?? ""
                                                }
                                                onChange={(e) =>
                                                    setModel(i, {
                                                        reasoning_effort: e
                                                            .currentTarget
                                                            .value as ReasoningEffort,
                                                    })
                                                }
                                            >
                                                <option value="">—</option>
                                                <For each={REASONING_EFFORTS}>
                                                    {(eff) => (
                                                        <option value={eff}>
                                                            {eff}
                                                        </option>
                                                    )}
                                                </For>
                                            </select>
                                        </td>
                                        <td
                                            data-label={ep().colConc}
                                            class="ch-conc"
                                        >
                                            <input
                                                type="number"
                                                min={1}
                                                max={MAX_CONC}
                                                class="ch-cell-in"
                                                aria-label={ep().colConc}
                                                placeholder="∞"
                                                value={
                                                    props.models[i]
                                                        .max_concurrency ?? ""
                                                }
                                                onInput={(e) =>
                                                    setModel(i, {
                                                        max_concurrency: concOf(
                                                            e.currentTarget
                                                                .value,
                                                        ),
                                                    })
                                                }
                                            />
                                        </td>
                                        <td
                                            data-label={ep().colEnabled}
                                            class="ch-on"
                                        >
                                            <input
                                                type="checkbox"
                                                aria-label={ep().colEnabled}
                                                checked={
                                                    props.models[i].enabled
                                                }
                                                onChange={(e) =>
                                                    setModel(i, {
                                                        enabled:
                                                            e.currentTarget
                                                                .checked,
                                                    })
                                                }
                                            />
                                        </td>
                                        <td>
                                            <Show
                                                when={props.modelStatus(
                                                    modelName(i),
                                                )}
                                            >
                                                {(mr) => (
                                                    <i
                                                        class={`ch-badge ${verdictCls(
                                                            mr().verdict,
                                                        )}`}
                                                        title={
                                                            mr().detail || ""
                                                        }
                                                    >
                                                        {verdictText(
                                                            mr().verdict,
                                                        )}
                                                        {mr().latency_s
                                                            ? ` ${mr().latency_s}s`
                                                            : ""}
                                                    </i>
                                                )}
                                            </Show>
                                        </td>
                                        <td class="ch-rowops">
                                            <Show when={props.onTestModel}>
                                                <button
                                                    type="button"
                                                    class="ch-op"
                                                    title={ep().rowTest}
                                                    aria-label={ep().rowTest}
                                                    disabled={
                                                        invalidName(i) ||
                                                        !!props.testingModel ||
                                                        !!props.testHint ||
                                                        !props.baseUrl.trim()
                                                    }
                                                    onClick={() =>
                                                        props.onTestModel?.(
                                                            modelName(i),
                                                        )
                                                    }
                                                >
                                                    {props.testingModel ===
                                                    modelName(i)
                                                        ? "…"
                                                        : "▶"}
                                                </button>
                                            </Show>
                                            <button
                                                type="button"
                                                class="ch-op"
                                                aria-label={
                                                    filterActive()
                                                        ? ep()
                                                              .rowReorderDisabled
                                                        : ep().rowMoveUp
                                                }
                                                title={
                                                    filterActive()
                                                        ? ep()
                                                              .rowReorderDisabled
                                                        : ep().rowMoveUp
                                                }
                                                disabled={
                                                    filterActive() || i === 0
                                                }
                                                onClick={() => moveModel(i, -1)}
                                            >
                                                ↑
                                            </button>
                                            <button
                                                type="button"
                                                class="ch-op"
                                                aria-label={
                                                    filterActive()
                                                        ? ep()
                                                              .rowReorderDisabled
                                                        : ep().rowMoveDown
                                                }
                                                title={
                                                    filterActive()
                                                        ? ep()
                                                              .rowReorderDisabled
                                                        : ep().rowMoveDown
                                                }
                                                disabled={
                                                    filterActive() ||
                                                    i ===
                                                        props.models.length - 1
                                                }
                                                onClick={() => moveModel(i, 1)}
                                            >
                                                ↓
                                            </button>
                                            <button
                                                type="button"
                                                class="ch-op"
                                                aria-label={ep().rowDel}
                                                title={ep().rowDel}
                                                onClick={() =>
                                                    removeModels(new Set([i]))
                                                }
                                            >
                                                <Icon name="close" size={14} />
                                            </button>
                                        </td>
                                    </tr>
                                )}
                            </For>
                        </Show>
                    </tbody>
                </table>
            </div>
        </>
    );
}
