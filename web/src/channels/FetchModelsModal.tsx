// channels/FetchModelsModal —— 从渠道拉取模型清单并勾选并入草稿（原生 <Dialog>）。

import { For, Show } from "solid-js";
import Dialog from "../components/Dialog";
import { fmt, t } from "../i18n";
import type { FetchState } from "./model";

export default function FetchModelsModal(props: {
    state: FetchState | null;
    onToggle(name: string, on: boolean): void;
    onConfirm(): void;
    onClose(): void;
}) {
    const ep = () => t.settings.channels;
    const list = () => (props.state?.kind === "list" ? props.state : null);
    const errText = () =>
        props.state?.kind === "error" ? props.state.text : "";

    return (
        <Dialog
            open={props.state !== null}
            onClose={props.onClose}
            busy={props.state?.kind === "loading"}
            ariaLabel={ep().fetchTitle}
        >
            <div class="ch-box">
                <h3 class="ch-box-title">{ep().fetchTitle}</h3>
                <Show
                    when={list()}
                    fallback={
                        <>
                            <p class="muted">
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
                            <div class="ch-pick">
                                <For each={ls().models}>
                                    {(name) => (
                                        <label class="ch-pick-item">
                                            <input
                                                type="checkbox"
                                                checked={ls().checked.has(name)}
                                                onChange={(e) =>
                                                    props.onToggle(
                                                        name,
                                                        e.currentTarget.checked,
                                                    )
                                                }
                                            />
                                            <code>{name}</code>
                                        </label>
                                    )}
                                </For>
                            </div>
                            <p class="muted">
                                {fmt(ep().pickCount, { n: ls().checked.size })}
                            </p>
                            <div class="ch-box-foot">
                                <button
                                    type="button"
                                    class="btn-primary"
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
