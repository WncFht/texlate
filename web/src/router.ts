// router —— 全站单一事实源 hash 路由状态与导航动作（零 App.tsx / solid-js/web 依赖，
// 纯 Node 测试环境导入安全）。对外提供 route/navSeq/immersive/lastNonReaderHref
// 信号与 parseHash/readerTaskIdOfHash/hrefOf/readerHrefWithFrom/navigate/goBack 动作。

import { batch, createSignal } from "solid-js";

export type Route =
    | { page: "home"; arxivId?: string }
    | { page: "tasks" }
    | { page: "discover" }
    | { page: "reader"; taskId: string; seq?: number; from?: string }
    | { page: "settings" };

const READER_HASH_RE = /^#\/reader\/([A-Za-z0-9_-]+)(?:[/?#]|$)/;

/** 从 hash 精确解析当前正在浏览的 reader taskId，避免前缀误判 */
export function readerTaskIdOfHash(hash: string): string | null {
    const m = READER_HASH_RE.exec(hash);
    return m ? m[1] : null;
}

/** 解析 hash 为结构化路由（保留 %2F 解码、精确路由段边界与 ?seq=&from=） */
export function parseHash(hash: string): Route {
    const m = READER_HASH_RE.exec(hash);
    if (m) {
        const fi = hash.indexOf("#", 1);
        const base = fi >= 0 ? hash.slice(0, fi) : hash;
        const qi = base.indexOf("?");
        const sp = qi >= 0 ? new URLSearchParams(base.slice(qi + 1)) : null;
        const seqRaw = sp?.get("seq");
        const seqNum =
            seqRaw && /^\d+$/.test(seqRaw) ? Number(seqRaw) : undefined;
        const seq =
            seqNum !== undefined && Number.isSafeInteger(seqNum)
                ? seqNum
                : undefined;
        const fromRaw = sp?.get("from");
        const from =
            fromRaw && /^[A-Za-z0-9_-]+$/.test(fromRaw) ? fromRaw : undefined;
        const out: Route = { page: "reader", taskId: m[1] };
        if (seq !== undefined) out.seq = seq;
        if (from !== undefined) out.from = from;
        return out;
    }
    // #/arxiv/{id} 深链：允许 % 供编码旧式 id（如 math%2F0601234）
    const a = hash.match(/^#\/arxiv\/([A-Za-z0-9][A-Za-z0-9._/%-]*)/);
    if (a) {
        try {
            return { page: "home", arxivId: decodeURIComponent(a[1]) };
        } catch {
            return { page: "home", arxivId: a[1] };
        }
    }
    if (/^#\/tasks(?:[/?#]|$)/.test(hash)) return { page: "tasks" };
    if (/^#\/discover(?:[/?#]|$)/.test(hash)) return { page: "discover" };
    if (/^#\/settings(?:[/?#]|$)/.test(hash)) return { page: "settings" };
    return { page: "home" };
}

/** 将结构化路由序列化为 hash URL */
export function hrefOf(to: Route): string {
    switch (to.page) {
        case "tasks":
            return "#/tasks";
        case "discover":
            return "#/discover";
        case "settings":
            return "#/settings";
        case "reader": {
            const sp = new URLSearchParams();
            if (to.seq !== undefined) sp.set("seq", String(to.seq));
            if (to.from) sp.set("from", to.from);
            const qs = sp.toString();
            return `#/reader/${to.taskId}${qs ? `?${qs}` : ""}`;
        }
        case "home":
            return to.arxivId
                ? `#/arxiv/${encodeURIComponent(to.arxivId)}`
                : "#/";
    }
}

const currentHash = () =>
    typeof window !== "undefined" ? window.location.hash : "";

let lastHash = currentHash();
const initRoute = parseHash(lastHash);
const [route, setRoute] = createSignal<Route>(initRoute);
/** 单调导航序号：每次 navigate()（含同 hash）及外部 hashchange/popstate 均自增 */
const [navSeq, setNavSeq] = createSignal(0);
/** 沉浸态：仅阅读器 Toolbar 挂载期间为 true，隐藏全站 .topnav */
const [immersive, setImmersive] = createSignal(false);
/** 最近一次非阅读器路由 hash（纯内存，供 goBack 离开阅读器） */
const [lastNonReaderHref, setLastNonReaderHref] = createSignal<string>(
    initRoute.page === "reader" ||
        (initRoute.page === "home" && !initRoute.arxivId)
        ? "#/"
        : lastHash || "#/",
);

function applyRoute(next: Route, href: string): void {
    batch(() => {
        setRoute(next);
        if (next.page !== "reader") {
            setLastNonReaderHref(
                next.page === "home" && !next.arxivId ? "#/" : href || "#/",
            );
        }
        setNavSeq((n) => n + 1);
    });
}

function syncFromLocation(): void {
    const h = currentHash();
    if (h === lastHash) return;
    lastHash = h;
    applyRoute(parseHash(h), h);
}

/** 若当前停留在另一篇阅读页，则附带 ?from=<curTaskId> 回程票 */
export function readerHrefWithFrom(taskId: string): string {
    const cur = route();
    if (cur.page === "reader" && cur.taskId !== taskId) {
        return hrefOf({ page: "reader", taskId, from: cur.taskId });
    }
    return hrefOf({ page: "reader", taskId });
}

/** 统一导航入口：同步更新 route 与 navSeq（零伪造 hashchange 事件） */
export function navigate(
    to: Route | string,
    opts?: { replace?: boolean },
): void {
    const href = typeof to === "string" ? to : hrefOf(to);
    if (typeof window !== "undefined") {
        if (opts?.replace) {
            if (typeof window.history?.replaceState === "function") {
                window.history.replaceState(null, "", href);
            } else if (window.location.hash !== href) {
                window.location.hash = href;
            }
        } else if (window.location.hash !== href) {
            window.location.hash = href;
        }
        lastHash = currentHash();
    }
    applyRoute(parseHash(href), href);
}

/** 离开阅读器工作区，回到最近访问的非阅读器页面 */
export function goBack(): void {
    navigate(lastNonReaderHref());
}

/** 测试夹具重置：重读 window.location.hash，复位回退目标与沉浸态 */
export function resetRouterForTest(): void {
    const h = currentHash();
    lastHash = h;
    batch(() => {
        setRoute(parseHash(h));
        setLastNonReaderHref("#/");
        setImmersive(false);
    });
}

if (typeof window !== "undefined") {
    window.addEventListener("hashchange", syncFromLocation);
    window.addEventListener("popstate", syncFromLocation);
}

export { route, navSeq, immersive, setImmersive, lastNonReaderHref };
