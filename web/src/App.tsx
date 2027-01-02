// App —— 全站外壳与 5 页路由分发：#/  #/tasks  #/discover  #/reader/:id  #/settings。
// 路由单一事实源位于 router.ts；Reader 是重页（pdfjs+katex+marked ~1MB），按路由懒加载
// 并在首屏空闲时预取。.topnav 仅在阅读器 Toolbar 挂载（immersive()=true）时隐藏。

import {
    createEffect,
    createRenderEffect,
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
import ErrorFallback from "./components/ErrorFallback";
import Icon from "./components/Icon";
import Link from "./components/Link";
import ToastHost from "./components/ToastHost";
import { immersive, route } from "./router";
import {
    applyInterfaceTheme,
    interfaceScheme,
    uiTheme,
    watchAppearance,
} from "./theme/preferences";
import { taskStore } from "./stores/tasks";
import { isReaderPrefetched, prefetchReader } from "./prefetch";
import { t } from "./i18n";

const Reader = lazy(() => import("./pages/Reader"));
const Discover = lazy(() => import("./pages/Discover"));
const Settings = lazy(() => import("./pages/Settings"));

function scheduleIdle(fn: () => void): () => void {
    if (typeof window.requestIdleCallback === "function") {
        const id = window.requestIdleCallback(fn);
        return () => window.cancelIdleCallback?.(id);
    }
    const id = window.setTimeout(fn, 1500);
    return () => window.clearTimeout(id);
}

export default function App() {
    createRenderEffect(() => applyInterfaceTheme(document.documentElement));
    onMount(() => onCleanup(watchAppearance()));

    onMount(() => {
        // 直开 #/reader 时把列表预热推入空闲期，避免抢占首屏 HTTP/1.1 连接池
        if (route().page === "reader") {
            onCleanup(scheduleIdle(() => void taskStore.ensureFresh()));
            return;
        }
        void taskStore.ensureFresh();
    });

    // 任务列表非空且尚未预取过时，空闲预取 Reader；已完成预取则不再调度
    createEffect(() => {
        if (isReaderPrefetched() || taskStore.tasks().length === 0) return;
        onCleanup(scheduleIdle(prefetchReader));
    });

    /** 深链参数只喂 Home——其余页不携带，narrow 后取 arxivId */
    const homeArxivId = () => {
        const r = route();
        return r.page === "home" ? r.arxivId : undefined;
    };
    /** 顶导航「任务」徽标：进行中（非终态）任务计数（taskStore 单源） */
    const activeCount = () => taskStore.activeCount();
    const isDark = () => interfaceScheme() === "dark";
    const toggleTheme = () => uiTheme.set(isDark() ? "light" : "dark");

    return (
        <div class="app">
            <nav
                class="topnav"
                aria-label={t.appName}
                classList={{
                    hidden: immersive(),
                    bordered: route().page !== "home",
                }}
            >
                <Link to={{ page: "home" }} class="brand">
                    <svg
                        class="brand-mark"
                        viewBox="0 0 24 24"
                        width="20"
                        height="20"
                        aria-hidden="true"
                    >
                        <rect
                            x="2.5"
                            y="3.5"
                            width="8.5"
                            height="17"
                            rx="2"
                            fill="currentColor"
                        />
                        <rect
                            x="13"
                            y="3.5"
                            width="8.5"
                            height="17"
                            rx="2"
                            fill="var(--accent)"
                        />
                    </svg>
                    <span class="brand-text">{t.appName}</span>
                </Link>
                <div class="topnav-links">
                    <Link
                        to={{ page: "home" }}
                        classList={{ on: route().page === "home" }}
                        aria-current={
                            route().page === "home" ? "page" : undefined
                        }
                    >
                        {t.nav.translate}
                    </Link>
                    <Link
                        to={{ page: "tasks" }}
                        classList={{ on: route().page === "tasks" }}
                        aria-current={
                            route().page === "tasks" ? "page" : undefined
                        }
                    >
                        {t.nav.tasks}
                        <Show when={activeCount() > 0}>
                            <span class="nav-badge">{activeCount()}</span>
                        </Show>
                    </Link>
                    <Link
                        to={{ page: "discover" }}
                        classList={{ on: route().page === "discover" }}
                        aria-current={
                            route().page === "discover" ? "page" : undefined
                        }
                    >
                        {t.nav.discover}
                    </Link>
                </div>
                <div class="topnav-right">
                    <Link
                        to={{ page: "settings" }}
                        classList={{ on: route().page === "settings" }}
                        aria-label={t.nav.settings}
                        aria-current={
                            route().page === "settings" ? "page" : undefined
                        }
                    >
                        <Icon name="settings" size={15} />
                        <span class="nav-settings-text">{t.nav.settings}</span>
                    </Link>
                    <button
                        type="button"
                        class="nav-icon-btn"
                        aria-label={t.nav.toggleTheme}
                        aria-pressed={isDark()}
                        title={t.nav.toggleTheme}
                        onClick={toggleTheme}
                    >
                        <Icon name={isDark() ? "sun" : "moon"} size={15} />
                    </button>
                </div>
            </nav>
            <ErrorBoundary
                fallback={(err, reset) => (
                    <ErrorFallback err={err} reset={reset} />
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
                            {(taskId) => <Reader taskId={taskId} />}
                        </Match>
                        <Match when={route().page === "tasks"}>
                            <Tasks />
                        </Match>
                        <Match when={route().page === "discover"}>
                            <Discover />
                        </Match>
                        <Match when={route().page === "settings"}>
                            <Settings />
                        </Match>
                        <Match when={true}>
                            <Home arxivId={homeArxivId()} />
                        </Match>
                    </Switch>
                </Suspense>
            </ErrorBoundary>
            {/* app 级 toast 栈——窗格外事件回执统一收口（fixed 定位，页面无关） */}
            <ToastHost />
        </div>
    );
}
