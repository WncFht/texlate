// keptRefs —— 文献收藏（kept_refs）store：reader 页单任务单例。
// toggle = 乐观写 + 失败回滚 + 全局写链串行；
// sessionSeq + curTask 守卫确保切任务后旧任务失败回滚绝不污染新任务，
// load-merge 确保在 load() 在途期间用户的乐观 toggle 不被迟到快照冲掉。

import { createSignal } from "solid-js";
import { api, type KeptRef } from "../api/client";

const [kept, setKept] = createSignal<Record<string, KeptRef>>({});
let curTask: string | null = null;
let sessionSeq = 0;
const keySeq = new Map<string, number>();
/** 当前 session 内已发起的乐观 toggle（null = unkeep），供 load() 返回时合并保留 */
const sessionToggles = new Map<string, KeptRef | null>();
let tail: Promise<unknown> = Promise.resolve();

export const keptRefs = {
    /** key → payload 快照表（响应式——isKept 在渲染上下文里读即订阅） */
    kept,
    count: () => Object.keys(kept()).length,
    isKept: (key: string): boolean => kept()[key] !== undefined,

    /** 全量取回——Reader mount 调一次；切任务重调即推进 sessionSeq 并清空旧态 */
    async load(taskId: string): Promise<void> {
        curTask = taskId;
        const mySession = ++sessionSeq;
        keySeq.clear();
        sessionToggles.clear();
        setKept({});
        try {
            const res = await api.refsKept(taskId);
            if (curTask !== taskId || mySession !== sessionSeq) return;
            const merged: Record<string, KeptRef> = { ...(res.kept ?? {}) };
            for (const [k, v] of sessionToggles) {
                if (v === null) delete merged[k];
                else merged[k] = v;
            }
            setKept(merged);
        } catch {
            /* 端点缺席/拉取失败——kept 面保留现有乐观态，不挡阅读器 */
        }
    },

    /**
     * 乐观切换：kept 态立即翻转，后台 PUT/DELETE 落库；失败仅在同任务、
     * 同 session、且仍是该 key 最新意图时才回滚。
     */
    toggle(taskId: string, key: string, payload: KeptRef): void {
        if (curTask === null) curTask = taskId;
        const mySession = sessionSeq;
        const prev = kept()[key];
        const had = prev !== undefined;
        const my = (keySeq.get(key) ?? 0) + 1;
        keySeq.set(key, my);
        if (curTask === taskId) {
            sessionToggles.set(key, had ? null : payload);
            setKept((m) => {
                const n = { ...m };
                if (had) delete n[key];
                else n[key] = payload;
                return n;
            });
        }
        const job = () => api.refsKeepWrite(taskId, key, had ? null : payload);
        tail = tail.then(job).catch(() => {
            if (
                curTask !== taskId ||
                mySession !== sessionSeq ||
                keySeq.get(key) !== my
            )
                return;
            if (had) sessionToggles.set(key, prev);
            else sessionToggles.set(key, null);
            setKept((m) => {
                const n = { ...m };
                if (had) n[key] = prev;
                else delete n[key];
                return n;
            });
        });
    },
};
