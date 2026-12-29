// RefTaskChip —— 共享论文任务五态钮（Discover 与 Reader 文献面板共用）。
// 样式：discover.css / cite.css（零内联样式）；文案直读 t.cite.* / t.citeTran.*。

import { createSignal, Show } from "solid-js";
import { api, apiErrText, type TaskSnapshot } from "../api/client";
import { taskStore } from "../stores/tasks";
import type { TaskLive } from "../stores/liveFrames";
import { toast } from "../stores/toastStore";
import Link from "./Link";
import { hrefOf, navigate } from "../router";
import { fmt, t } from "../i18n";
import { refViewOf, type RefView } from "../library";

export interface RefTaskChipProps {
    arxivId: string;
    task?(): TaskSnapshot | undefined;
    live?(): TaskLive | undefined;
    onTranslate?(): void | Promise<unknown>;
    onAuth?(taskId: string): void;
    retry?(taskId: string): void | Promise<unknown>;
}

export function RefTaskChip(props: RefTaskChipProps) {
    const [busy, setBusy] = createSignal(false);

    const row = () => props.task?.() ?? taskStore.taskByArxiv(props.arxivId);
    const liveOf = (r: TaskSnapshot | undefined) =>
        r ? taskStore.live(r.task_id) : undefined;
    const view = (): RefView =>
        refViewOf(row(), props.live?.() ?? liveOf(row()));

    const retryDefault = async (taskId: string) => {
        try {
            const res = await api.retry(taskId);
            taskStore.resetLive(taskId, { pin: false });
            taskStore.patch(taskId, {
                status: res.status,
                stage: undefined,
                message: undefined,
                error: null,
                progress: 0,
            });
        } catch (e) {
            toast.err(apiErrText(e));
        }
    };

    const onClick = () => {
        const v = view();
        if (v.phase === "idle") {
            if (!props.onTranslate || busy()) return;
            setBusy(true);
            void Promise.resolve(props.onTranslate()).finally(() =>
                setBusy(false),
            );
        } else if (v.phase === "failed" && v.taskId) {
            if (busy()) return;
            setBusy(true);
            void Promise.resolve(
                (props.retry ?? retryDefault)(v.taskId),
            ).finally(() => setBusy(false));
        } else if (v.phase === "needsAuth" && v.taskId) {
            (
                props.onAuth ??
                ((id) => navigate(hrefOf({ page: "reader", taskId: id })))
            )(v.taskId);
        }
    };

    const linkHref = () => {
        const v = view();
        if (!v.taskId) return undefined;
        if (v.phase === "done" || v.phase === "queued" || v.phase === "running")
            return hrefOf({ page: "reader", taskId: v.taskId });
        return undefined;
    };

    const label = (): string => {
        const v = view();
        switch (v.phase) {
            case "queued":
                return t.cite.queued;
            case "running":
                if (v.stage === "compiling") return t.citeTran.compiling;
                return v.pct > 0
                    ? `${t.cite.translating} ${Math.round(v.pct)}%`
                    : t.cite.translating;
            case "done":
                return t.cite.openZh;
            case "failed":
                return `↻ ${t.cite.retryRef}`;
            case "needsAuth":
                return t.citeTran.authKeyCta;
            default:
                return t.cite.translate;
        }
    };

    return (
        <Show
            when={view().phase !== "idle" || props.onTranslate}
            fallback={null}
        >
            <Show
                when={linkHref()}
                fallback={
                    <button
                        type="button"
                        class="ref-task-chip"
                        classList={{
                            [`is-${view().phase}`]: true,
                            busy: busy(),
                        }}
                        disabled={busy()}
                        onClick={onClick}
                    >
                        {label()}
                    </button>
                }
            >
                {(href) => (
                    <Link
                        class="ref-task-chip"
                        classList={{ [`is-${view().phase}`]: true }}
                        to={href()}
                        title={
                            view().phase === "running"
                                ? `${view().pct}%`
                                : undefined
                        }
                    >
                        {label()}
                        <Show when={view().phase === "queued"}>…</Show>
                        <Show
                            when={
                                view().phase === "done" &&
                                view().failedChunks > 0
                            }
                        >
                            <span class="ref-chip-badge">
                                {fmt(
                                    view().failedChunks === 1
                                        ? t.citeTran.failedChunksOne
                                        : t.citeTran.failedChunks,
                                    {
                                        n: view().failedChunks,
                                    },
                                )}
                            </span>
                        </Show>
                    </Link>
                )}
            </Show>
        </Show>
    );
}

export default RefTaskChip;
