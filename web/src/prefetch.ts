let readerPrefetched = false;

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
