// taskTransport —— 每任务观测通道编排：wanted 意愿集 + 单槽 SSE
// （MAX_SSE_TASKS = 1，仅服务 pin: true 的聚焦阅读页）+ 非 pin 任务直走共享
// 列表轮询（3s 一拍 /api/tasks）+ 页面不可见时暂停 SSE 降级列表轮询（保后台
// 完成通知）+ 服务端终拒（404 等 readyState=CLOSED）探活兜底。
//
// 自 tasks.ts 拆出：传输层只管「谁被盯、走 SSE 还是轮询、死了怎么收」；
// 帧→状态归约经 hooks 回注 store 侧（本层不认 TaskLive 形状）。

import {
    api,
    ApiError,
    isTerminal,
    liveSeqWatermark,
    openTaskEvents,
    type TaskChannel,
    type TaskEventHandlers,
    type TaskSnapshot,
    type TransportState,
} from "../api/client";

export const MAX_SSE_TASKS = 1;
export const POLL_INTERVAL_MS = 3000;

/** 传输→store 回注点：状态读写与帧归约全在 store 侧，本层只调钩子 */
export interface TransportHooks {
    ensureLive(taskId: string): void;
    setTransport(taskId: string, s: TransportState): void;
    applySnapshot(snap: TaskSnapshot): boolean;
    /** 探到终态（snapshot 帧/轮询/探活三路共用）：合成 done + 收敛 + unwant */
    onTerminal(taskId: string, s: TaskSnapshot): void;
    /** 任务已删（本地 remove/deleted 帧/轮询 404/探活 404）：状态面全清 */
    onDrop(taskId: string): void;
    pollListWanted(): Promise<void>;
    /** resync 帧清 chunk 派生态——水位线已被 client 重置，累积值不可信 */
    clearChunkLive(taskId: string): void;
    /** 帧→状态归约 handlers（transport/resync 由本层自持） */
    frameHandlers(taskId: string): TaskEventHandlers;
}

export interface TaskTransport {
    /** 观测意愿集（pin=聚焦阅读页独占 SSE 槽；非 pin 直走共享列表轮询） */
    readonly wanted: Map<string, { pin: boolean }>;
    watch(taskId: string): TaskChannel;
    unwatch(taskId: string): void;
    /** 纯摘除观测意愿 + 关通道停轮询；调用方按需补 rebalance */
    unwant(taskId: string): void;
    /** 传输侧全清（sseDead/watchHandles/wanted/通道/轮询）——状态面归调用方 */
    drop(taskId: string): void;
    /** retry 新轮：清服务端终拒标记，给 SSE 一次复活机会 */
    revive(taskId: string): void;
    rebalance(): void;
    /** 卸载传输实例：解绑 visibilitychange 并清理所有定时器与通道 */
    dispose(): void;
}

const isDocHidden = (): boolean =>
    typeof document !== "undefined" && document.hidden;

export function createTransport(hooks: TransportHooks): TaskTransport {
    const channels = new Map<string, TaskChannel>();
    // 每次重新订阅或切换传输方式，上一请求即失效（含迟到的 404）。
    const snapshots = new Map<string, symbol>();
    const pollers = new Map<string, ReturnType<typeof setInterval>>();
    /** 共享列表轮询集：承载所有非 pin 任务，以及页面 hidden 时临时降级的 pin 任务 */
    const listPolled = new Set<string>();
    let listPollTimer: ReturnType<typeof setInterval> | undefined;
    let listInFlight = false;
    const wanted = new Map<string, { pin: boolean }>();
    /**
     * 服务端终结的 SSE（readyState CLOSED ≈ HTTP 错——404 删行/5xx）：
     * ensureChannel 不得复活它们——复活即 404 重连循环。
     * revive（retry 新轮）与 drop 清除。
     */
    const sseDead = new Set<string>();
    /** watch 句柄按任务缓存——幂等 watch 返回同一对象（close→unwatch 语义） */
    const watchHandles = new Map<string, TaskChannel>();

    // 同步派发防护：handler 内 unwant→rebalance 可嵌套——脏标记重跑
    let rebalancing = false;
    let rebalanceDirty = false;

    function closeChannel(taskId: string) {
        const ch = channels.get(taskId);
        if (ch) snapshots.delete(taskId);
        channels.delete(taskId);
        ch?.close();
    }

    function stopPoll(taskId: string) {
        const t = pollers.get(taskId);
        if (t !== undefined) {
            clearInterval(t);
            pollers.delete(taskId);
            snapshots.delete(taskId);
        }
    }

    async function tickList() {
        if (listInFlight) return;
        if (!listPolled.size) return;
        listInFlight = true;
        try {
            await hooks.pollListWanted();
        } catch {
            /* 抖动下拍再试——与 per-task tick 同策略 */
        } finally {
            listInFlight = false;
        }
    }

    /** 集合非空才挂共享定时器；首个任务入集即补一拍 */
    function syncListPoll() {
        if (listPolled.size && listPollTimer === undefined) {
            listPollTimer = setInterval(
                () => void tickList(),
                POLL_INTERVAL_MS,
            );
            void tickList();
        } else if (!listPolled.size && listPollTimer !== undefined) {
            clearInterval(listPollTimer);
            listPollTimer = undefined;
        }
    }

    /** 入共享列表轮询（非 pin 任务与 hidden 期间的 pin 任务共用） */
    function listPoll(taskId: string) {
        stopPoll(taskId);
        hooks.ensureLive(taskId);
        hooks.setTransport(taskId, "polling");
        listPolled.add(taskId);
    }

    function unwant(taskId: string) {
        snapshots.delete(taskId);
        wanted.delete(taskId);
        listPolled.delete(taskId);
        watchHandles.delete(taskId);
        closeChannel(taskId);
        stopPoll(taskId);
        syncListPoll();
    }

    function drop(taskId: string) {
        sseDead.delete(taskId);
        watchHandles.delete(taskId);
        unwant(taskId);
    }

    /** snapshot 一拍定去留（tick/probeAfterClose/resync 三路共用归约） */
    async function settleSnapshot(taskId: string): Promise<boolean> {
        const request = Symbol();
        snapshots.set(taskId, request);
        try {
            const s = await api.snapshot(taskId);
            if (snapshots.get(taskId) !== request || !hooks.applySnapshot(s))
                return false;
            if (!isTerminal(s.status)) return false;
            hooks.onTerminal(taskId, s);
            return true;
        } catch (e) {
            if (snapshots.get(taskId) !== request) return false;
            if (!(e instanceof ApiError && e.status === 404)) return false;
            hooks.onDrop(taskId);
            return true;
        } finally {
            if (snapshots.get(taskId) === request) snapshots.delete(taskId);
        }
    }

    function startPoll(taskId: string) {
        hooks.ensureLive(taskId);
        hooks.setTransport(taskId, "polling");
        if (pollers.has(taskId)) return;
        const tick = async () => {
            if (snapshots.has(taskId)) return;
            if (await settleSnapshot(taskId)) rebalance();
        };
        pollers.set(
            taskId,
            setInterval(() => void tick(), POLL_INTERVAL_MS),
        );
        void tick();
    }

    /** SSE 被服务端终结：snapshot 一次定去留，尾部 rebalance 兜底降级 */
    async function probeAfterClose(taskId: string) {
        await settleSnapshot(taskId);
        rebalance();
    }

    /**
     * 通道分配（单槽极简策略）：
     * - 仅 pin: true 任务在页面可见且未死槽时占用 SSE（上限 MAX_SSE_TASKS = 1）
     * - 页面 hidden 时主动 local close SSE（不毒化 sseDead）并临时入共享列表轮询
     * - pin 但死槽/超槽走 per-task snapshot 轮询（保持 404→drop 精度）
     * - 所有非 pin 任务直接入共享列表轮询
     */
    function rebalance() {
        if (rebalancing) {
            rebalanceDirty = true;
            return;
        }
        rebalancing = true;
        try {
            do {
                rebalanceDirty = false;
                const hidden = isDocHidden();
                let sseUsed = 0;
                for (const [id, w] of [...wanted]) {
                    if (!wanted.has(id)) continue;
                    if (!w.pin) {
                        closeChannel(id);
                        listPoll(id);
                        continue;
                    }
                    if (hidden && !sseDead.has(id)) {
                        // 后台标签页释放长连接，降级列表轮询保 OS 通知
                        closeChannel(id);
                        listPoll(id);
                        continue;
                    }
                    if (!sseDead.has(id) && sseUsed < MAX_SSE_TASKS) {
                        sseUsed++;
                        listPolled.delete(id);
                        stopPoll(id);
                        ensureChannel(id);
                    } else {
                        closeChannel(id);
                        listPolled.delete(id);
                        startPoll(id);
                    }
                }
            } while (rebalanceDirty);
            syncListPoll();
        } finally {
            rebalancing = false;
        }
    }

    function ensureChannel(taskId: string): TaskChannel {
        const existing = channels.get(taskId);
        if (existing && !existing.closed) return existing;
        hooks.ensureLive(taskId);
        hooks.setTransport(taskId, "connecting");
        snapshots.delete(taskId);
        const after = liveSeqWatermark(taskId);
        const ch = openTaskEvents(
            taskId,
            {
                transport: (s, reason) => {
                    hooks.setTransport(taskId, s);
                    // 仅远端终拒（reason === "remote"）才标 sseDead 并探活；
                    // 本地主动关流（hidden 暂停 / 切页释放）绝不毒化 sseDead
                    if (
                        s === "closed" &&
                        reason === "remote" &&
                        wanted.has(taskId) &&
                        !sseDead.has(taskId)
                    ) {
                        sseDead.add(taskId);
                        void probeAfterClose(taskId);
                    }
                },
                resync: () => {
                    if (!wanted.has(taskId)) return;
                    hooks.clearChunkLive(taskId);
                    void settleSnapshot(taskId).then((settled) => {
                        if (settled) rebalance();
                    });
                },
                ...hooks.frameHandlers(taskId),
            },
            after > 0 ? { after } : undefined,
        );
        channels.set(taskId, ch);
        return ch;
    }

    const onVisibilityChange = () => {
        rebalance();
        if (
            typeof document !== "undefined" &&
            !document.hidden &&
            listPolled.size > 0
        ) {
            void tickList();
        }
    };

    if (typeof document !== "undefined") {
        document.addEventListener("visibilitychange", onVisibilityChange);
    }

    const tp: TaskTransport = {
        wanted,

        watch(taskId: string): TaskChannel {
            if (!wanted.get(taskId)?.pin) wanted.set(taskId, { pin: true });
            rebalance();
            let h = watchHandles.get(taskId);
            if (!h) {
                h = {
                    close: () => {
                        if (watchHandles.get(taskId) === h) tp.unwatch(taskId);
                    },
                    get closed() {
                        return watchHandles.get(taskId) !== h;
                    },
                };
                watchHandles.set(taskId, h);
            }
            return h;
        },

        unwatch(taskId: string) {
            unwant(taskId);
            rebalance();
        },

        unwant,
        drop,

        revive(taskId: string) {
            sseDead.delete(taskId);
        },

        rebalance,

        dispose() {
            if (typeof document !== "undefined") {
                document.removeEventListener(
                    "visibilitychange",
                    onVisibilityChange,
                );
            }
            if (listPollTimer !== undefined) {
                clearInterval(listPollTimer);
                listPollTimer = undefined;
            }
            for (const t of pollers.values()) clearInterval(t);
            pollers.clear();
            snapshots.clear();
            wanted.clear();
            listPolled.clear();
            watchHandles.clear();
            sseDead.clear();
            for (const ch of channels.values()) ch.close();
            channels.clear();
        },
    };
    return tp;
}
