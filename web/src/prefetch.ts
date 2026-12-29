import { api, type ReaderInfo } from "./api/client";

let readerPrefetched = false;
let preloadedReader: {
    taskId: string;
    promise: Promise<ReaderInfo>;
} | null = null;

/** 是否已触发过 Reader 懒加载块预取（失败时重置为 false 允许重试） */
export function isReaderPrefetched(): boolean {
    return readerPrefetched;
}

/** 按需幂等预取 Reader 懒加载块（避免首页无活跃任务时冷启动白下重包） */
export function prefetchReader(): void {
    if (readerPrefetched) return;
    readerPrefetched = true;
    void import("./pages/Reader").catch(() => {
        readerPrefetched = false;
    });
}

/** 单飞单槽预拉 `/api/task/{id}/reader`，供首屏入口与按下导航重叠 RTT */
export function preloadReaderData(taskId: string): void {
    if (!taskId || preloadedReader?.taskId === taskId) return;
    const promise = api.reader(taskId);
    const slot = { taskId, promise };
    preloadedReader = slot;
    void promise.catch(() => {
        if (preloadedReader === slot) preloadedReader = null;
    });
}

/** 消费并清空单槽预拉结果；taskId 不匹配返回 null */
export function consumePreloadedReader(
    taskId: string,
): Promise<ReaderInfo> | null {
    if (!preloadedReader || preloadedReader.taskId !== taskId) return null;
    const { promise } = preloadedReader;
    preloadedReader = null;
    return promise;
}
