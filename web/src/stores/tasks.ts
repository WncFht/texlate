// 任务列表/活动任务 store —— 三槽正交分离：
//   - summaries[id] + summaryOrder：列表轮询（GET /api/tasks）专用
//   - details[id]：单任务详情（GET /api/task/{id} / SSE snapshot）专用
//   - live[id]：SSE 实时增量与终态 done 帧
// patchCore(id, patch) 是唯一跨槽同步原语，确保 SSE 推流与乐观 cancel/retry 同步两张表。

import { batch, createMemo, createRoot } from "solid-js";
import { createStore, produce, reconcile, unwrap } from "solid-js/store";
import {
    api,
    ApiError,
    errText,
    forgetTaskEvents,
    isFailed,
    isTerminal,
    liveSeqWatermark,
    type ChunkItem,
    type TaskChannel,
    type TaskCore,
    type TaskDetail,
    type TaskRow,
    type TaskStatus,
    type TaskSummary,
} from "../api/client";
import {
    chunkCap,
    foldFixloop,
    mergeChunkItemsInto,
    normalizeLogfix,
    type TaskLive,
} from "./liveFrames";
import { createTransport } from "./taskTransport";
import { toast } from "./toastStore";
import { indexBestByArxiv } from "../library";
import { canonArxivKey } from "../arxivId";
import { hrefOf, navigate, readerTaskIdOfHash } from "../router";
import { fmt, t } from "../i18n";

export type { TaskLive } from "./liveFrames";
export { MAX_SSE_TASKS, POLL_INTERVAL_MS } from "./taskTransport";
export { canonArxivKey };

export type TaskCorePatch = Partial<
    TaskCore &
        Pick<TaskSummary, "title" | "source_name" | "target_lang" | "model">
>;

interface TasksState {
    summaryOrder: string[];
    summaries: Record<string, TaskSummary>;
    details: Record<string, TaskDetail>;
    live: Record<string, TaskLive>;
    loaded: boolean;
    loadError?: string;
}

const [state, setState] = createStore<TasksState>({
    summaryOrder: [],
    summaries: {},
    details: {},
    live: {},
    loaded: false,
});

const freshLive = (): TaskLive => ({
    stages: [],
    chunkItems: [],
    logs: [],
    warnings: [],
    transport: "connecting",
});

function ensureLive(taskId: string): void {
    setState("live", taskId, (l) => l ?? freshLive());
}

/** 跨槽同步共享核心字段：同时触达已存在的 summaries[id] 与 details[id]。 */
function patchCore(taskId: string, patch: TaskCorePatch): void {
    batch(() => {
        if (state.summaries[taskId]) {
            setState(
                "summaries",
                taskId,
                produce((row) => {
                    Object.assign(row, patch);
                }),
            );
        }
        if (state.details[taskId]) {
            setState(
                "details",
                taskId,
                produce((row) => {
                    Object.assign(row, patch);
                }),
            );
        }
    });
}

function corePatchFromDetail(
    snap: TaskDetail,
    prevLastReadAt?: number,
): TaskCorePatch {
    const out: TaskCorePatch = {
        kind: snap.kind,
        status: snap.status,
        progress: snap.progress,
        message: snap.message,
        created_at: snap.created_at,
        updated_at: snap.updated_at,
        counters: snap.counters,
        published_rev: snap.published_rev,
        last_seq: snap.last_seq,
        error: snap.error,
        published_engine: snap.published_engine,
        stage: snap.stage,
        arxiv_id: snap.arxiv_id,
    };
    if (snap.readable !== undefined) out.readable = snap.readable;
    if (snap.shareable !== undefined) out.shareable = snap.shareable;
    if (snap.last_read_at !== undefined || prevLastReadAt !== undefined) {
        out.last_read_at = Math.max(
            snap.last_read_at ?? 0,
            prevLastReadAt ?? 0,
        );
    }
    if (snap.title !== undefined) out.title = snap.title;
    if (snap.source_name !== undefined) out.source_name = snap.source_name;
    if (snap.target_lang !== undefined) out.target_lang = snap.target_lang;
    if (snap.model !== undefined) out.model = snap.model;
    return out;
}

const isReadableArtifacts = (artifacts: Record<string, string>): boolean =>
    "dual_json" in artifacts || "zh_pdf" in artifacts || "zh_html" in artifacts;

// ---------------------------------------------------------------------------
// B2 观测面：track/intents/taskByArxiv + 完成通知
// ---------------------------------------------------------------------------

const INTENT_TTL_MS = 60_000;

interface TaskIntent {
    taskId: string;
    arxiv: string;
    at: number;
}

const intents = new Map<string, TaskIntent>();

const summaryList = createRoot(() =>
    createMemo<TaskSummary[]>(() => {
        const out: TaskSummary[] = [];
        for (const id of state.summaryOrder) {
            const s = state.summaries[id];
            if (s) out.push(s);
        }
        return out;
    }),
);

/**
 * canonArxivKey → 最佳任务行索引（O(1) 查表）。
 * 覆盖 summaries 并补充仅在 details 中存在的聚焦任务（如直链进入阅读页尚未拉取列表时）。
 */
const arxivIndex = createRoot(() =>
    createMemo(() => {
        const rows: TaskRow[] = [...summaryList()];
        for (const id in state.details) {
            if (!state.summaries[id]) rows.push(state.details[id]!);
        }
        return indexBestByArxiv(rows);
    }),
);

function isOlder(incoming: TaskRow, cur: TaskRow | undefined): boolean {
    const latest = Math.max(
        liveSeqWatermark(incoming.task_id),
        cur?.last_seq ?? 0,
    );
    return latest > (incoming.last_seq ?? 0);
}

/** 写入完整详情槽，并仅向已存在的摘要行同步核心字段（保留 last_read_at 单调增，不二次写 details）。 */
function upsertDetail(snap: TaskDetail): void {
    const id = snap.task_id;
    const prevLastReadAt = Math.max(
        state.details[id]?.last_read_at ?? 0,
        state.summaries[id]?.last_read_at ?? 0,
    );
    const merged: TaskDetail =
        snap.last_read_at !== undefined || prevLastReadAt > 0
            ? {
                  ...snap,
                  last_read_at: Math.max(
                      snap.last_read_at ?? 0,
                      prevLastReadAt,
                  ),
              }
            : snap;
    batch(() => {
        if (state.details[id]) {
            setState("details", id, reconcile(merged));
        } else {
            setState("details", id, merged);
        }
        if (state.summaries[id]) {
            setState(
                "summaries",
                id,
                produce((row) => {
                    Object.assign(
                        row,
                        corePatchFromDetail(
                            merged,
                            state.summaries[id]?.last_read_at,
                        ),
                    );
                }),
            );
        }
    });
}

function applySnapshot(s: TaskDetail): boolean {
    const latest = Math.max(
        liveSeqWatermark(s.task_id),
        state.details[s.task_id]?.last_seq ?? 0,
        state.summaries[s.task_id]?.last_seq ?? 0,
    );
    if (latest > (s.last_seq ?? 0)) return false;
    upsertDetail(s);
    return true;
}

function settleLive(taskId: string) {
    if (!state.live[taskId]) return;
    setState("live", taskId, "logs", []);
    setState("live", taskId, "stages", []);
}

let listReqSeq = 0;
let lastAppliedListSeq = 0;
const ignoreListThrough = new Map<string, number>();

function notifyDone(task: TaskRow): void {
    if (typeof window === "undefined" || typeof document === "undefined")
        return;
    if (
        !document.hidden &&
        readerTaskIdOfHash(window.location.hash) === task.task_id
    )
        return;
    const status = task.status;
    const title = task.title ?? task.arxiv_id ?? task.task_id;
    const tpl = isFailed(status) ? t.taskNotify.failed : t.taskNotify.done;
    const text = fmt(tpl, {
        title,
        status: t.status[status] ?? status,
    });
    const key = `texlate-${task.task_id}`;
    if (
        document.hidden &&
        typeof Notification !== "undefined" &&
        Notification.permission === "granted"
    ) {
        try {
            const n = new Notification(text, { tag: key });
            n.onclick = () => {
                window.focus();
                navigate(hrefOf({ page: "reader", taskId: task.task_id }));
            };
            return;
        } catch {
            /* 构造被拒（非安全上下文等）——回落 toast */
        }
    }
    const action = {
        label: t.taskNotify.view,
        href: hrefOf({ page: "reader", taskId: task.task_id }),
    };
    if (isFailed(status)) toast.err(text, { key, action });
    else toast.ok(text, { key, action });
}

function convergeTerminal(taskId: string, s: TaskRow) {
    ensureLive(taskId);
    if (!state.live[taskId]?.done) {
        const d = state.details[taskId];
        const canReuseDetail =
            d != null &&
            d.published_rev === s.published_rev &&
            isTerminal(d.status);
        const artifacts =
            "artifacts" in s
                ? { ...s.artifacts }
                : canReuseDetail
                  ? { ...d.artifacts }
                  : {};
        setState("live", taskId, "done", {
            status: s.status,
            artifacts,
            stats: {},
        });
        notifyDone(s);
    }
    settleLive(taskId);
    tp.unwant(taskId);
}

function cleanDroppedTaskMeta(taskId: string) {
    ignoreListThrough.set(taskId, listReqSeq);
    tp.drop(taskId);
    forgetTaskEvents(taskId);
    for (const [k, it] of intents) if (it.taskId === taskId) intents.delete(k);
    setState(
        "details",
        produce((d) => {
            delete d[taskId];
        }),
    );
    setState(
        "live",
        produce((l) => {
            delete l[taskId];
        }),
    );
}

function dropTask(taskId: string) {
    batch(() => {
        cleanDroppedTaskMeta(taskId);
        setState("summaryOrder", (ord) => ord.filter((id) => id !== taskId));
        setState(
            "summaries",
            produce((s) => {
                delete s[taskId];
            }),
        );
    });
}

const tp = createTransport({
    ensureLive,
    setTransport: (taskId, s) => setState("live", taskId, "transport", s),
    applySnapshot,
    onTerminal: convergeTerminal,
    onDrop: dropTask,
    pollListWanted: () => refreshList(true),
    clearChunkLive: (taskId) => {
        setState("live", taskId, "stage", undefined);
        setState("live", taskId, "chunk", undefined);
        setState("live", taskId, "chunkItems", []);
    },
    frameHandlers: (taskId) => {
        const coreSeq = (): number =>
            Math.max(
                state.details[taskId]?.last_seq ?? 0,
                state.summaries[taskId]?.last_seq ?? 0,
            );
        const isReplay = (seq?: number): boolean =>
            seq !== undefined && seq > 0 && seq <= coreSeq();
        return {
            snapshot: (s) => {
                if (!applySnapshot(s)) return;
                if (isTerminal(s.status)) {
                    convergeTerminal(taskId, s);
                    tp.rebalance();
                }
            },
            stage: (e, seq) => {
                batch(() => {
                    setState("live", taskId, "stages", (ss) => [...ss, e]);
                    if (isReplay(seq)) return;
                    setState("live", taskId, "stage", e);
                    patchCore(taskId, {
                        status: e.stage,
                        stage: e.stage,
                        progress: e.progress,
                        message: e.message,
                        ...(seq ? { last_seq: seq } : {}),
                    });
                });
            },
            chunk: (e, seq) => {
                batch(() => {
                    const cap = chunkCap(e.total);
                    setState(
                        "live",
                        taskId,
                        "chunkItems",
                        produce((items: ChunkItem[]) =>
                            mergeChunkItemsInto(items, e.items, cap),
                        ),
                    );
                    if (isReplay(seq)) return;
                    setState("live", taskId, "chunk", e);
                    const prev =
                        state.details[taskId]?.counters ??
                        state.summaries[taskId]?.counters;
                    const frameTokens =
                        e.tokens ??
                        (e.prompt_tokens !== undefined ||
                        e.completion_tokens !== undefined
                            ? (e.prompt_tokens ?? 0) +
                              (e.completion_tokens ?? 0)
                            : undefined);
                    patchCore(taskId, {
                        counters: {
                            done: e.done,
                            total: e.total,
                            cached: e.cached,
                            failed: e.failed,
                            tokens: frameTokens ?? prev?.tokens ?? 0,
                        },
                        ...(e.progress !== undefined
                            ? { progress: e.progress }
                            : {}),
                        ...(seq ? { last_seq: seq } : {}),
                    });
                });
            },
            log: (e) => {
                const len = state.live[taskId]?.logs.length ?? 0;
                if (len >= 600) {
                    setState("live", taskId, "logs", (ls) => [
                        ...ls.slice(-499),
                        e,
                    ]);
                } else {
                    setState("live", taskId, "logs", len, e);
                }
            },
            warning: (e) =>
                setState("live", taskId, "warnings", (ws) => [...ws, e]),
            error: (e) => setState("live", taskId, "error", e),
            fixloop: (e) =>
                setState(
                    "live",
                    taskId,
                    "fixloop",
                    foldFixloop(state.live[taskId]?.fixloop, e),
                ),
            logfix: (e) =>
                setState("live", taskId, "logfix", normalizeLogfix(e)),
            done: (e, seq) => {
                if (e.status === "deleted") {
                    dropTask(taskId);
                    tp.rebalance();
                    return;
                }
                const status = e.status;
                const hadDone = state.live[taskId]?.done !== undefined;
                batch(() => {
                    setState("live", taskId, "done", e);
                    patchCore(taskId, {
                        status,
                        progress: 100,
                        readable: isReadableArtifacts(e.artifacts),
                        ...(seq ? { last_seq: seq } : {}),
                    });
                    if (state.details[taskId]) {
                        setState(
                            "details",
                            taskId,
                            "artifacts",
                            reconcile({ ...e.artifacts }),
                        );
                    }
                    settleLive(taskId);
                });
                tp.unwant(taskId);
                tp.rebalance();
                if (!hadDone) {
                    const row =
                        state.details[taskId] ?? state.summaries[taskId];
                    if (row) notifyDone(row);
                }
            },
        };
    },
});

const FAILURE_BACKOFF_MS = 3_000;
let lastFreshAt = 0;
let lastFreshOk = true;

/** 列表轮询主写 summaries + summaryOrder；仅在 published_rev/终态切换时驱逐过期 details，或同步同轮非终态核心标量。 */
async function refreshList(background: boolean) {
    const reqSeq = ++listReqSeq;
    try {
        const list = await api.tasks();
        if (reqSeq < lastAppliedListSeq) return;
        lastAppliedListSeq = reqSeq;
        for (const [id, through] of ignoreListThrough) {
            if (reqSeq > through) ignoreListThrough.delete(id);
        }
        const seen = new Set<string>();
        const nextOrder: string[] = [];
        const nextSummaries: Record<string, TaskSummary> = {};
        const toConverge: TaskRow[] = [];
        const detailsToEvict: string[] = [];
        const detailsToSync: { id: string; patch: TaskCorePatch }[] = [];
        let dirty = false;

        for (const s of list) {
            if (s == null || seen.has(s.task_id)) continue;
            const id = s.task_id;
            seen.add(id);
            if (ignoreListThrough.has(id)) {
                const cur = state.summaries[id];
                if (cur) {
                    nextOrder.push(id);
                    nextSummaries[id] = unwrap(cur);
                }
                continue;
            }
            const cur = state.summaries[id];
            const older = Boolean(cur && isOlder(s, cur));
            let kept: TaskSummary;
            if (older) {
                kept = unwrap(cur!);
            } else if (
                cur?.last_read_at !== undefined &&
                cur.last_read_at > (s.last_read_at ?? 0)
            ) {
                kept = { ...s, last_read_at: cur.last_read_at };
            } else {
                kept = s;
            }
            nextOrder.push(id);
            nextSummaries[id] = kept;

            if (!older) {
                const d = state.details[id];
                if (d) {
                    if (
                        d.published_rev !== kept.published_rev ||
                        isTerminal(d.status) !== isTerminal(kept.status)
                    ) {
                        detailsToEvict.push(id);
                    } else if (
                        !isTerminal(kept.status) &&
                        (kept.last_seq ?? 0) >= (d.last_seq ?? 0)
                    ) {
                        detailsToSync.push({
                            id,
                            patch: {
                                status: kept.status,
                                stage: kept.stage,
                                progress: kept.progress,
                                message: kept.message,
                                counters: kept.counters,
                                updated_at: kept.updated_at,
                                last_seq: kept.last_seq,
                            },
                        });
                    }
                }
                if (
                    isTerminal(kept.status) &&
                    tp.wanted.has(id) &&
                    !state.live[id]?.done
                ) {
                    toConverge.push(kept);
                    dirty = true;
                }
            }
            if (!isTerminal(kept.status) && !tp.wanted.has(id)) {
                tp.wanted.set(id, { pin: false });
                dirty = true;
            }
        }

        const removed: string[] = [];
        for (const id of state.summaryOrder) {
            if (seen.has(id)) continue;
            if (tp.wanted.get(id)?.pin || ignoreListThrough.has(id)) {
                const cur = state.summaries[id];
                if (cur) {
                    nextOrder.push(id);
                    nextSummaries[id] = unwrap(cur);
                }
                continue;
            }
            removed.push(id);
            dirty = true;
        }

        batch(() => {
            setState("summaries", reconcile(nextSummaries));
            setState("summaryOrder", reconcile(nextOrder));
            if (detailsToEvict.length) {
                setState(
                    "details",
                    produce((d) => {
                        for (const id of detailsToEvict) delete d[id];
                    }),
                );
            }
            for (const { id, patch } of detailsToSync) {
                if (state.details[id]) {
                    setState(
                        "details",
                        id,
                        produce((row) => {
                            Object.assign(row, patch);
                        }),
                    );
                }
            }
            for (const id of removed) cleanDroppedTaskMeta(id);
            for (const m of toConverge) convergeTerminal(m.task_id, m);
        });
        if (dirty) tp.rebalance();
        setState({ loaded: true, loadError: undefined });
        lastFreshOk = true;
    } catch (e) {
        if (background || reqSeq < lastAppliedListSeq) return;
        lastFreshOk = false;
        lastFreshAt = Date.now();
        setState({ loaded: true, loadError: errText(e) });
    }
}

export const taskStore = {
    state,

    /** 列表摘要视图（只读 memo，来源于 summaryOrder + summaries）。 */
    tasks: summaryList,

    summary(taskId: string): TaskSummary | undefined {
        return state.summaries[taskId];
    },

    detail(taskId: string): TaskDetail | undefined {
        return state.details[taskId];
    },

    artifacts(taskId: string): Record<string, string> | undefined {
        return (
            state.details[taskId]?.artifacts ??
            state.live[taskId]?.done?.artifacts
        );
    },

    async ensureFresh(ttlMs = 30_000) {
        const gate = lastFreshOk ? ttlMs : Math.min(ttlMs, FAILURE_BACKOFF_MS);
        if (Date.now() - lastFreshAt < gate) return;
        lastFreshAt = Date.now();
        lastFreshOk = true;
        await taskStore.refresh();
    },

    refresh() {
        return refreshList(false);
    },

    watch(taskId: string): TaskChannel {
        return tp.watch(taskId);
    },

    unwatch(taskId: string) {
        tp.unwatch(taskId);
    },

    upsertDetail,
    patchCore,

    async remove(taskId: string) {
        try {
            await api.deleteTask(taskId);
        } catch (e) {
            if (!(e instanceof ApiError && e.status === 404)) throw e;
        }
        dropTask(taskId);
        tp.rebalance();
    },

    /** retry 复用 task_id：同步驱逐/清空旧轮 details，reconcile 原子替换 live，并重新订阅。 */
    resetLive(taskId: string, opts?: { pin?: boolean }) {
        ignoreListThrough.set(taskId, listReqSeq);
        const pin = opts?.pin ?? true;
        tp.revive(taskId);
        tp.unwant(taskId);
        batch(() => {
            const d = state.details[taskId];
            if (d) {
                if (isTerminal(d.status) && state.summaries[taskId]) {
                    setState(
                        "details",
                        produce((map) => {
                            delete map[taskId];
                        }),
                    );
                } else {
                    setState(
                        "details",
                        taskId,
                        produce((row) => {
                            row.artifacts = {};
                            row.warnings = [];
                            row.usage = undefined;
                            row.error = null;
                            row.shareable = false;
                            row.readable = false;
                        }),
                    );
                }
            }
            setState("live", taskId, reconcile(freshLive()));
        });
        if (pin) taskStore.watch(taskId);
        else taskStore.track(taskId);
    },

    live(taskId: string): TaskLive | undefined {
        return state.live[taskId];
    },

    track(taskId: string, opts: { arxivId?: string } = {}) {
        if (!tp.wanted.has(taskId)) tp.wanted.set(taskId, { pin: false });
        if (opts.arxivId) {
            const key = canonArxivKey(opts.arxivId);
            if (key)
                intents.set(key, {
                    taskId,
                    arxiv: opts.arxivId,
                    at: Date.now(),
                });
        }
        tp.rebalance();
    },

    intents: intents as ReadonlyMap<string, TaskIntent>,

    taskByArxiv(arxivId: string): TaskRow | undefined {
        const key = canonArxivKey(arxivId);
        if (!key) return undefined;
        const hit = arxivIndex().get(key);
        if (hit) return hit;
        const it = intents.get(key);
        if (!it) return undefined;
        if (Date.now() - it.at > INTENT_TTL_MS) {
            intents.delete(key);
            return undefined;
        }
        const row = state.details[it.taskId] ?? state.summaries[it.taskId];
        if (row) return row;
        return {
            task_id: it.taskId,
            kind: "arxiv",
            status: "queued",
            progress: 0,
            message: "",
            counters: {},
            error: null,
            artifacts: {},
            warnings: [],
            published_rev: 0,
            last_seq: 0,
            created_at: Math.floor(it.at / 1000),
            updated_at: Math.floor(it.at / 1000),
            arxiv_id: it.arxiv,
        };
    },

    taskStatusOf(arxivId: string): TaskStatus | undefined {
        return taskStore.taskByArxiv(arxivId)?.status;
    },

    activeCount(): number {
        let n = 0;
        for (const id of state.summaryOrder) {
            const s = state.summaries[id];
            if (s && !isTerminal(s.status)) n++;
        }
        for (const id in state.details) {
            if (
                !state.summaries[id] &&
                !isTerminal(state.details[id]!.status)
            ) {
                n++;
            }
        }
        return n;
    },
};
