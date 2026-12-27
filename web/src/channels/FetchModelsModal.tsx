// channels/FetchModelsModal —— 从渠道拉取模型清单并勾选并入草稿（原生 <Dialog>）。

import { createEffect, createSignal, For, Show } from "solid-js";
import Dialog from "../components/Dialog";
import { fmt, t } from "../i18n";
import { MAX_MODELS, type FetchState } from "./model";

export default function FetchModelsModal(props: {
    state: FetchState | null;
    maxSelect?: number;
    existingNames?: ReadonlySet<string>;
    onToggle(name: string, on: boolean): void;
    onConfirm(): void;
    onClose(): void;
}) {
    const [query, setQuery] = createSignal("");
    const ep = () => t.settings.channels;
    const list = () => (props.state?.kind === "list" ? props.state : null);
    const errText = () =>
        props.state?.kind === "error" ? props.state.text : "";
    const maxSelect = () => Math.max(0, props.maxSelect ?? MAX_MODELS);

    // 每次重新打开列表态时清空搜索词
    createEffect(() => {
        if (props.state?.kind !== "list") setQuery("");
    });

    const filteredModels = () => {
        const ls = list();
        if (!ls) return [];
        const q = query().trim().toLowerCase();
        if (!q) return ls.models;
        return ls.models.filter((name) => name.toLowerCase().includes(q));
    };

    const atCap = () => {
        const ls = list();
        return ls ? ls.checked.size >= maxSelect() : false;
    };

    return (
        <Dialog
            open={props.state !== null}
            onClose={props.onClose}
            busy={props.state?.kind === "loading"}
            ariaLabel={ep().fetchTitle}
        >
            <div class="ch-box ch-fetch-models">
                <h3 class="ch-box-title">{ep().fetchTitle}</h3>
                <Show
                    when={list()}
                    fallback={
                        <>
                            <p class="muted" role="status">
                                {props.state?.kind === "loading"
                                    ? ep().fetchLoading
                                    : errText()}
                            </p>
                            <div class="ch-box-foot">
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    disabled={props.state?.kind === "loading"}
                                    onClick={() => props.onClose()}
                                >
                                    {ep().cancel}
                                </button>
                            </div>
                        </>
                    }
                >
                    {(ls) => (
                        <>
                            <input
                                type="search"
                                class="ch-pick-search"
                                placeholder={ep().fetchSearchPh}
                                aria-label={ep().fetchSearchPh}
                                value={query()}
                                onInput={(e) => setQuery(e.currentTarget.value)}
                            />
                            <div class="ch-pick">
                                <Show
                                    when={filteredModels().length > 0}
                                    fallback={
                                        <p class="muted ch-pick-empty">
                                            {ep().fetchNoMatch}
                                        </p>
                                    }
                                >
                                    <For each={filteredModels()}>
                                        {(name) => {
                                            const exists = () =>
                                                props.existingNames?.has(
                                                    name,
                                                ) ?? false;
                                            const checked = () =>
                                                ls().checked.has(name);
                                            const disabled = () =>
                                                exists() ||
                                                (!checked() && atCap());
                                            return (
                                                <label
                                                    class="ch-pick-item"
                                                    classList={{
                                                        disabled: disabled(),
                                                    }}
                                                >
                                                    <input
                                                        type="checkbox"
                                                        checked={
                                                            exists() ||
                                                            checked()
                                                        }
                                                        disabled={disabled()}
                                                        onChange={(e) =>
                                                            props.onToggle(
                                                                name,
                                                                e.currentTarget
                                                                    .checked,
                                                            )
                                                        }
                                                    />
                                                    <code>{name}</code>
                                                    <Show when={exists()}>
                                                        <span class="ch-pick-added muted">
                                                            {ep().fetchAdded}
                                                        </span>
                                                    </Show>
                                                </label>
                                            );
                                        }}
                                    </For>
                                </Show>
                            </div>
                            <p class="muted ch-pick-foot-meta">
                                {fmt(ep().pickCount, {
                                    n: ls().checked.size,
                                    max: maxSelect(),
                                })}
                                <Show when={atCap()}>
                                    {" · "}
                                    <span class="ch-pick-cap">
                                        {fmt(ep().fetchCapReached, {
                                            max: MAX_MODELS,
                                        })}
                                    </span>
                                </Show>
                            </p>
                            <div class="ch-box-foot">
                                <button
                                    type="button"
                                    class="btn-primary"
                                    disabled={ls().checked.size === 0}
                                    onClick={() => props.onConfirm()}
                                >
                                    {ep().fetchConfirm}
                                </button>
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    onClick={() => props.onClose()}
                                >
                                    {ep().cancel}
                                </button>
                            </div>
                        </>
                    )}
                </Show>
            </div>
        </Dialog>
    );
}
