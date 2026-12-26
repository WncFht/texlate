// channels/SortModal —— 渠道优先级排序弹窗：支持拖拽 + ↑/↓ 键盘/触控重排（原生 <Dialog>）。

import { For, Show } from "solid-js";
import type { Channel } from "../api/client";
import Dialog from "../components/Dialog";
import { t } from "../i18n";

export default function SortModal(props: {
    ids: string[] | null;
    channels: Channel[];
    busy: boolean;
    error?: string;
    onReorder(nextIds: string[]): void;
    onSave(): void;
    onClose(): void;
}) {
    let dragIdx = -1;
    const ep = () => t.settings.channels;

    const move = (from: number, to: number) => {
        const ids = props.ids;
        if (!ids || to < 0 || to >= ids.length || from === to) return;
        const next = [...ids];
        const [moved] = next.splice(from, 1);
        next.splice(to, 0, moved);
        props.onReorder(next);
    };

    return (
        <Dialog
            open={props.ids !== null}
            onClose={props.onClose}
            busy={props.busy}
            ariaLabel={ep().sortTitle}
        >
            <Show when={props.ids}>
                {(ids) => (
                    <div class="ch-box">
                        <h3 class="ch-box-title">{ep().sortTitle}</h3>
                        <p class="muted">{ep().sortHint}</p>
                        <ul class="ch-sort">
                            <For each={ids()}>
                                {(id, i) => {
                                    const c = () =>
                                        props.channels.find((x) => x.id === id);
                                    return (
                                        <li
                                            class="ch-sort-item"
                                            draggable
                                            onDragStart={() => {
                                                dragIdx = i();
                                            }}
                                            onDragEnd={() => {
                                                dragIdx = -1;
                                            }}
                                            onDragOver={(e) =>
                                                e.preventDefault()
                                            }
                                            onDrop={() => {
                                                if (dragIdx >= 0)
                                                    move(dragIdx, i());
                                                dragIdx = -1;
                                            }}
                                        >
                                            <span
                                                class="ch-grip"
                                                aria-hidden="true"
                                            >
                                                ⋮⋮
                                            </span>
                                            <span>{c()?.name || id}</span>
                                            <span class="muted ch-sort-url">
                                                {c()?.base_url}
                                            </span>
                                            <span class="ch-sort-ops">
                                                <button
                                                    type="button"
                                                    class="ch-op"
                                                    aria-label={ep().rowMoveUp}
                                                    title={ep().rowMoveUp}
                                                    disabled={
                                                        props.busy || i() === 0
                                                    }
                                                    onClick={() =>
                                                        move(i(), i() - 1)
                                                    }
                                                >
                                                    ↑
                                                </button>
                                                <button
                                                    type="button"
                                                    class="ch-op"
                                                    aria-label={
                                                        ep().rowMoveDown
                                                    }
                                                    title={ep().rowMoveDown}
                                                    disabled={
                                                        props.busy ||
                                                        i() === ids().length - 1
                                                    }
                                                    onClick={() =>
                                                        move(i(), i() + 1)
                                                    }
                                                >
                                                    ↓
                                                </button>
                                            </span>
                                        </li>
                                    );
                                }}
                            </For>
                        </ul>
                        <Show when={props.error}>
                            <p class="form-error" role="alert">
                                {props.error}
                            </p>
                        </Show>
                        <div class="ch-box-foot">
                            <button
                                type="button"
                                class="btn-primary"
                                disabled={props.busy}
                                onClick={() => props.onSave()}
                            >
                                {props.busy ? t.settings.saving : ep().save}
                            </button>
                            <button
                                type="button"
                                class="btn-ghost"
                                disabled={props.busy}
                                onClick={() => props.onClose()}
                            >
                                {ep().cancel}
                            </button>
                        </div>
                    </div>
                )}
            </Show>
        </Dialog>
    );
}
