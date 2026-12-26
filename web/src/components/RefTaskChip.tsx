// RefTaskChip —— 共享论文任务五态钮（Discover 与 Reader 文献面板共用）。
// 样式：discover.css / cite.css（零内联样式）；文案直读 t.cite.* / t.citeTran.*。

import { createSignal, Show } from "solid-js";
import {
    api,
    apiErrText,
    isFailed,
    type TaskSnapshot,
} from "../api/client";
import { taskStore } from "../stores/tasks";
import type { TaskLive } from "../stores/liveFrames";
import { toast } from "../stores/toastStore";
import Link from "./Link";
import { navigate, readerHrefWithFrom } from "../router";
import { fmt, t } from "../i18n";

/** 交付桶——partial 降级交付归 done 相（徽标区分 failed_chunks） */
const DONE_OK: ReadonlySet<string> = new Set(["done", "partial"]);

type RefPhase = "idle" | "queued" | "running" | "done" | "failed" | "needsAuth";

interface ChipView {
    phase: RefPhase;
    pct: number;
    taskId?: string;
    failedChunks: number;
    stage?: string;
}

const projectView = (
    row: TaskSnapshot | undefined,
    live?: TaskLive | undefined,
): ChipView => {
    if (!row) {
        return { phase: "idle", pct: 0, failedChunks: 0 };
    }
    const st = row.status;
    const stage = live?.stage?.stage ?? row.stage ?? undefined;
    const failedChunks =
        live?.chunk?.failed ??
        live?.done?.stats?.chunks_failed ??
        row.counters?.failed ??
        0;
    const base = { taskId: row.task_id, failedChunks, stage };
    if (st === "queued") return { ...base, phase: "queued", pct: 0 };
    if (DONE_OK.has(st)) return { ...base, phase: "done", pct: 100 };
    if (st === "needs_auth") return { ...base, phase: "needsAuth", pct: 0 };
    if (isFailed(st))
        return { ...base, phase: "failed", pct: row.progress ?? 0 };
    return { ...base, phase: "running", pct: row.progress ?? 0 };
};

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
    const view = (): ChipView =>
        projectView(row(), props.live?.() ?? liveOf(row()));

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
            (props.onAuth ?? ((id) => navigate(readerHrefWithFrom(id))))(
                v.taskId,
            );
        }
    };

    const label = (): string => {
        const v = view();
        switch (v.phase) {
            case "queued":
                return t.cite.queued;
            case "running":
                return v.stage === "compiling"
                    ? t.citeTran.compiling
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
                when={view().phase === "done" && view().taskId}
                fallback={
                    <button
                        type="button"
                        class="ref-task-chip"
                        classList={{
                            [`is-${view().phase}`]: true,
                            busy: busy(),
                        }}
                        disabled={
                            busy() ||
                            view().phase === "queued" ||
                            view().phase === "running"
                        }
                        title={
                            view().phase === "running"
                                ? `${view().pct}%`
                                : undefined
                        }
                        onClick={onClick}
                    >
                        {label()}
                        <Show when={view().phase === "queued"}>…</Show>
                    </button>
                }
            >
                <Link
                    class="ref-task-chip is-done"
                    to={readerHrefWithFrom(view().taskId ?? "")}
                >
                    {label()}
                    <Show when={view().failedChunks > 0}>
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
            </Show>
        </Show>
    );
}

export default RefTaskChip;
