// 共享任务桩工厂——各测试文件的 snap/summary 手抄变体归一到此。
// status/progress 耦合保留：done → 100，其余 → 40（多数调用方依赖此形）。

import type { TaskListItem, TaskSnapshot } from "../api/client";

/** detail 槽（TaskSnapshot）任务桩。 */
export function snap(
    id: string,
    over: Partial<TaskSnapshot> = {},
): TaskSnapshot {
    const status = over.status ?? "done";
    return {
        task_id: id,
        kind: "arxiv",
        status,
        progress: over.progress ?? (status === "done" ? 100 : 40),
        message: "",
        counters: {},
        error: null,
        artifacts: {},
        warnings: [],
        published_rev: 0,
        last_seq: 0,
        created_at: 1_700_000_000,
        updated_at: 1_700_000_000,
        ...over,
    };
}

/** list 槽（TaskListItem）任务桩——与 detail 槽 snap() 分离，防跨槽字段混用。 */
export function summary(
    id: string,
    over: Partial<TaskListItem> = {},
): TaskListItem {
    const status = over.status ?? "done";
    return {
        task_id: id,
        kind: "arxiv",
        status,
        progress: over.progress ?? (status === "done" ? 100 : 40),
        message: "",
        counters: {},
        error: null,
        published_rev: 0,
        last_seq: 0,
        model: "",
        source_name: id,
        target_lang: "zh-CN",
        title: "",
        created_at: 1_700_000_000,
        updated_at: 1_700_000_000,
        ...over,
    };
}
