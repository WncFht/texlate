// SSE 面 —— 任务事件流订阅（§2.2）。EventSource 自带断线重连 +
// Last-Event-ID 重放；终态自动关流。client.ts 门面对外再导出。

import {
    isTerminal,
    type ChunkEvent,
    type DoneEvent,
    type FixloopEvent,
    type LogfixEvent,
    type LogEvent,
    type ResyncEvent,
    type StageEvent,
    type TaskErrorEvent,
    type TaskSnapshot,
    type WarningEvent,
} from "./types";

const BASE = "/api";

/**
 * 传输层状态机：
 *  connecting    —— 首连尚未 open（初订/重建途中）
 *  live          —— EventSource open
 *  reconnecting  —— 传输错误后浏览器自动重连在途
 *  polling       —— SSE 槽外/服务端终结后的降级轮询（store 置，非本层发）
 *  closed        —— 彻底断开（终态收尾/服务端 HTTP 错误终拒/主动 close）
 */
export type TransportState =
    "live" | "connecting" | "reconnecting" | "polling" | "closed";

/** close 归因：local=主动 close/终态/淘汰；remote=EventSource onerror CLOSED */
export type CloseReason = "local" | "remote";

/** 严格对齐 schema.gen.ts TaskEventFrame 的 10 个具名事件 */
export interface TaskEventHandlers {
    snapshot?: (s: TaskSnapshot) => void;
    stage?: (e: StageEvent, seq?: number) => void;
    chunk?: (e: ChunkEvent, seq?: number) => void;
    log?: (e: LogEvent) => void;
    warning?: (e: WarningEvent) => void;
    error?: (e: TaskErrorEvent) => void;
    done?: (e: DoneEvent, seq?: number) => void;
    resync?: (e?: ResyncEvent) => void;
    fixloop?: (e: FixloopEvent) => void;
    logfix?: (e: LogfixEvent) => void;
    /** 传输层状态：closed 时带 CloseReason 区分本地关流与远端终拒 */
    transport?: (state: TransportState, reason?: CloseReason) => void;
}

export interface TaskChannel {
    close(): void;
    readonly closed: boolean;
}

const seqWatermark = new Map<string, number>();

/** 任务删除（remove/服务端 deleted 帧）才清其 seq 水位线 */
export function forgetTaskEvents(taskId: string): void {
    seqWatermark.delete(taskId);
}

/** 任务已消费事件 seq 水位线（refresh 拒列表旧读回退用——0 = 未见过事件） */
export function liveSeqWatermark(taskId: string): number {
    return seqWatermark.get(taskId) ?? 0;
}

/**
 * 订阅任务 SSE。浏览器 EventSource 自带断线重连 + Last-Event-ID 重放；
 * 终态（done 事件或 snapshot 已是终态）自动关闭，不再重连。
 */
export function openTaskEvents(
    taskId: string,
    h: TaskEventHandlers,
    opts?: { after?: number },
): TaskChannel {
    const after =
        opts?.after != null && opts.after > 0 ? Math.floor(opts.after) : 0;
    const url =
        after > 0
            ? `${BASE}/task/${taskId}?after=${after}`
            : `${BASE}/task/${taskId}`;
    const es = new EventSource(url);
    let closed = false;

    const on = <T>(type: string, fn: (data: T, seq: number) => void) =>
        es.addEventListener(type, (ev) => {
            // close 后队列中仍可能有旧事件，不能推进同 task_id 新连接的水位。
            if (closed) return;
            const msg = ev as MessageEvent;
            const seq = Number(msg.lastEventId) || 0;
            const wm = seqWatermark.get(taskId) ?? 0;
            if (seq !== 0 && seq <= wm) return;
            if (seq > wm) seqWatermark.set(taskId, seq);
            try {
                fn(JSON.parse(msg.data) as T, seq);
            } catch {
                /* 忽略坏帧 */
            }
        });

    on("snapshot", (s: TaskSnapshot) => {
        h.snapshot?.(s);
        if (isTerminal(s.status)) close("local");
    });
    on("stage", (e: StageEvent, seq: number) => h.stage?.(e, seq));
    on("chunk", (e: ChunkEvent, seq: number) => h.chunk?.(e, seq));
    on("log", (e: LogEvent) => h.log?.(e));
    on("warning", (e: WarningEvent) => h.warning?.(e));
    on("error", (e: TaskErrorEvent) => h.error?.(e));
    on("resync", (d: ResyncEvent, seq: number) => {
        seqWatermark.set(taskId, seq);
        h.resync?.(d);
    });
    on("done", (e: DoneEvent, seq: number) => {
        h.done?.(e, seq);
        close("local");
    });
    on("fixloop", (e: FixloopEvent) => h.fixloop?.(e));
    on("logfix", (e: LogfixEvent) => h.logfix?.(e));
    es.onopen = () => {
        if (!closed) h.transport?.("live");
    };
    es.onerror = (ev) => {
        if (closed || "data" in ev || ev instanceof MessageEvent) return;
        if (es.readyState === EventSource.CLOSED) close("remote");
        else h.transport?.("reconnecting");
    };

    function close(reason: CloseReason = "local") {
        if (!closed) {
            closed = true;
            es.close();
            h.transport?.("closed", reason);
        }
    }

    return {
        close: () => close("local"),
        get closed() {
            return closed;
        },
    };
}
