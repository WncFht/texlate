// App —— 手写 hash 路由（5 页，不引 router 依赖）：#/  #/tasks  #/discover
// #/reader/:id  #/settings。Reader 是重页（pdfjs+katex+marked ~1MB）——lazy
// 路由级分包，首屏不付解析成本；落地后空闲预取，点进任务时基本即时。

import {
    createEffect,
    createSignal,
    ErrorBoundary,
    lazy,
    Match,
    onCleanup,
    onMount,
    Show,
    Suspense,
    Switch,
} from "solid-js";
import Home from "./pages/Home";
import Tasks from "./pages/Tasks";
import Discover from "./pages/Discover";
import Settings from "./pages/Settings";
import ToastHost from "./components/ToastHost";
import { applyPaletteChrome } from "./theme/palette";
import { taskStore } from "./stores/tasks";
import { t } from "./i18n";

const Reader = lazy(() => import("./pages/Reader"));

/** 非 Reader 路由回退键（供 Reader 返回钮跨刷新读取） */
export const BACK_HREF_KEY = "texlate:backHref";

const NON_READER_HASH: Partial<Record<Route["page"], string>> = {
    home: "#/",
    tasks: "#/tasks",
    discover: "#/discover",
    settings: "#/settings",
};

type Route =
    | { page: "home"; arxivId?: string }
    | { page: "tasks" }
    | { page: "discover" }
    | { page: "reader"; taskId: string; seq?: number; from?: string }
    | { page: "settings" };

export function parseHash(hash: string): Route {
    const m = hash.match(/^#\/reader\/([A-Za-z0-9_-]+)(?:[/?#]|$)/);
    if (m) {
        // chunk.copyLink 深链 #/reader/{id}?seq=N&from=X——Reader 挂载期消费
        const qi = hash.indexOf("?");
        const sp = qi >= 0 ? new URLSearchParams(hash.slice(qi + 1)) : null;
        const seqRaw = sp?.get("seq");
        const seq =
            seqRaw && /^\d+$/.test(seqRaw) ? Number(seqRaw) : undefined;
        const from = sp?.get("from") || undefined;
        const out: Route = { page: "reader", taskId: m[1] };
        if (seq !== undefined) out.seq = seq;
        if (from !== undefined) out.from = from;
        return out;
    }
    // #/arxiv/{id} 深链：预填首页输入框（Home 侧守卫，不自动提交）；允许 % 供编码旧式 id（如 math%2F0601234）
    const a = hash.match(/^#\/arxiv\/([A-Za-z0-9][A-Za-z0-9._/%-]*)/);
    if (a) {
        try {
            return { page: "home", arxivId: decodeURIComponent(a[1]) };
        } catch {
            return { page: "home", arxivId: a[1] };
        }
    }
    if (/^#\/tasks(?:[/?]|$)/.test(hash)) return { page: "tasks" };
    if (/^#\/discover(?:[/?]|$)/.test(hash)) return { page: "discover" };
    if (/^#\/settings(?:[/?]|$)/.test(hash)) return { page: "settings" };
    return { page: "home" };
}

export function nav(to: string) {
    window.location.hash = to;
}

function RouteErrorFallback(props: { err: unknown; reset: () => void }) {
    // 路由级错误兜底：保住顶导航与 ToastHost，hashchange 时自动复位脱离错误态
    onMount(() => {
        const onHash = () => props.reset();
        window.addEventListener("hashchange", onHash);
        onCleanup(() => window.removeEventListener("hashchange", onHash));
    });
    return (
        <main class="reader-fatal">
            <p>
                {props.err instanceof Error
                    ? props.err.message
                    : String(props.err)}
            </p>
            <a
                class="btn-ghost"
                href="#/"
                onClick={(e) => {
                    e.preventDefault();
                    const h = window.location.hash;
                    if (h === "#/" || h === "") {
                        if (h !== "#/") window.location.hash = "#/";
                        props.reset();
                    } else {
                        window.location.hash = "#/";
                    }
                }}
            >
                ← {t.reader.back}
            </a>
        </main>
    );
}

export default function App() {
    const [route, setRoute] = createSignal<Route>(
        parseHash(window.location.hash),
    );
    const onHash = () => setRoute(parseHash(window.location.hash));
    // 色板即全站主题(单轴合并):chrome 唯一写者——paperTheme/osDark
    // 信号读即依赖,选板与系统明暗翻转自动重放,全页面同源跟随
    createEffect(() => applyPaletteChrome(document.documentElement));
    // 记录最近访问的非 Reader 路由，供 Reader 返回按钮精确回到来源页
    createEffect(() => {
        const back = NON_READER_HASH[route().page];
        if (!back) return;
        try {
            sessionStorage.setItem(BACK_HREF_KEY, back);
        } catch {
            /* sessionStorage 不可用时静默跳过 */
        }
    });
    onMount(() => {
        window.addEventListener("hashchange", onHash);
        // 任务列表全局面：徽标/进行中提示/Tasks 页共享一份 store——
        // TTL 门内幂等，落地 #/reader 直开也顺手预热
        void taskStore.ensureFresh();
        const prefetch = () => {
            void import("./pages/Reader").catch(() => undefined);
        };
        if (typeof window.requestIdleCallback === "function") {
            const id = window.requestIdleCallback(prefetch);
            onCleanup(() => window.cancelIdleCallback?.(id));
        } else {
            const id = window.setTimeout(prefetch, 1500);
            onCleanup(() => window.clearTimeout(id));
        }
    });
    onCleanup(() => window.removeEventListener("hashchange", onHash));

    const isReader = () => route().page === "reader";
    /** 深链参数只喂 Home——其余页不携带，narrow 后取 arxivId */
    const homeArxivId = () => {
        const r = route();
        return r.page === "home" ? r.arxivId : undefined;
    };
    /** 顶导航「任务」徽标：进行中（非终态）任务计数（taskStore 单源） */
    const activeCount = () => taskStore.activeCount();

    return (
        <div class="app">
            <nav class="topnav" classList={{ hidden: isReader() }}>
                <a href="#/" class="brand">
                    {t.appName}
                </a>
                <a href="#/" classList={{ on: route().page === "home" }}>
                    {t.nav.translate}
                </a>
                <a href="#/tasks" classList={{ on: route().page === "tasks" }}>
                    {t.nav.tasks}
                    <Show when={activeCount() > 0}>
                        <span class="nav-badge">{activeCount()}</span>
                    </Show>
                </a>
                <a
                    href="#/discover"
                    classList={{ on: route().page === "discover" }}
                >
                    {t.nav.discover}
                </a>
                <a
                    href="#/settings"
                    classList={{ on: route().page === "settings" }}
                >
                    {t.nav.settings}
                </a>
            </nav>
            <ErrorBoundary
                fallback={(err, reset) => (
                    <RouteErrorFallback err={err} reset={reset} />
                )}
            >
                <Suspense
                    fallback={
                        <div class="route-loading">
                            <span class="spinner" />
                            <span class="muted">{t.reader.loading}</span>
                        </div>
                    }
                >
                    <Switch>
                        {/* keyed：#/reader/A → #/reader/B 整树重挂，不残留上个任务的状态 */}
                        <Match
                            when={
                                route().page === "reader" &&
                                (route() as { taskId: string }).taskId
                            }
                            keyed
                        >
                            {(taskId) => <Reader taskId={taskId} nav={nav} />}
                        </Match>
                        <Match when={route().page === "tasks"}>
                            <Tasks nav={nav} />
                        </Match>
                        <Match when={route().page === "discover"}>
                            <Discover nav={nav} />
                        </Match>
                        <Match when={route().page === "settings"}>
                            <Settings />
                        </Match>
                        <Match when={true}>
                            <Home nav={nav} arxivId={homeArxivId()} />
                        </Match>
                    </Switch>
                </Suspense>
            </ErrorBoundary>
            {/* app 级 toast 栈——窗格外事件回执统一收口（fixed 定位，页面无关） */}
            <ToastHost />
        </div>
    );
}
