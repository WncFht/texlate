/**
 * alphaXiv 防抖快搜状态机：供 Discover 页与 Home 输入建议共用，
 * 提供 300ms 防抖、请求序号去重与卸载守卫。
 */

import { api, type DiscoverHit } from "./api/client";

/**
 * 300ms 防抖发起 alphaXiv 快搜：空查询或被 gate 拦截时直接清空结果；
 * 通过序号丢弃过期响应，通过 alive 卸载守卫阻止卸载后更新状态。
 */
export const createDebouncedAxSearch = (deps: {
    /** 返回 true 视为非检索输入（清空结果不发起请求） */
    gate?(q: string): boolean;
    /** 卸载守卫：响应到达前检查宿主是否仍存活，缺省恒真 */
    alive?(): boolean;
    onClear(): void;
    onResult(res: DiscoverHit[]): void;
    onError(): void;
}) => {
    let searchTimer = 0;
    // seq 防慢响应盖新查询（旧响应落地时输入早已变）：feed/cancel 同步换代，
    // 让防抖窗内未发请求的间隙里旧响应也立刻作废，不等到下个 timer 点火
    let searchSeq = 0;
    const feed = (v: string) => {
        window.clearTimeout(searchTimer);
        const seq = ++searchSeq;
        const q = v.trim();
        if (!q || deps.gate?.(q)) {
            deps.onClear();
            return;
        }
        searchTimer = window.setTimeout(() => {
            api.discoverSearch(q)
                .then((res) => {
                    if ((deps.alive?.() ?? true) && seq === searchSeq) {
                        deps.onResult(res);
                    }
                })
                .catch(() => {
                    if ((deps.alive?.() ?? true) && seq === searchSeq) {
                        deps.onError();
                    }
                });
        }, 300);
    };
    /** 卸载清防抖 timer + 换代——在飞 fetch 由 alive/seq 闸兜底 */
    const cancel = () => {
        window.clearTimeout(searchTimer);
        searchSeq++;
    };
    return { feed, cancel };
};
