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
import Link from "./components/Link";
import ToastHost from "./components/ToastHost";
import { immersive, route } from "./router";
import Icon from "./components/Icon";
import {
    applyInterfaceTheme,
    watchAppearance,
    interfaceScheme,
    uiTheme,
} from "./theme/preferences";
import { taskStore } from "./stores/tasks";
import { t } from "./i18n";

const Reader = lazy(() => import("./pages/Reader"));
const Discover = lazy(() => import("./pages/Discover"));
const Settings = lazy(() => import("./pages/Settings"));

let readerPrefetched = false;

/** 按需幂等预取 Reader 懒加载块（避免首页无活跃任务时冷启动白下重包） */
export function prefetchReader(): void {
    if (readerPrefetched) return;
    readerPrefetched = true;
    void import("./pages/Reader").catch(() => {
        readerPrefetched = false;
    });
}

export default function App() {
    createRenderEffect(() => applyInterfaceTheme(document.documentElement));
    onMount(() => onCleanup(watchAppearance()));

    onMount(() => {
        // 任务列表全局面：徽标/进行中提示/Tasks 页共享一份 store——
        // TTL 门内幂等，落地 #/reader 直开也顺手预热
        void taskStore.ensureFresh();
    });

    // 仅在有活跃任务时空闲预取 Reader；已完成预取或无活跃任务时不再调度空回调
    createEffect(() => {
        if (readerPrefetched || taskStore.activeCount() <= 0) return;
        if (typeof window.requestIdleCallback === "function") {
            const id = window.requestIdleCallback(prefetchReader);
            onCleanup(() => window.cancelIdleCallback?.(id));
        } else {
            const id = window.setTimeout(prefetchReader, 1500);
            onCleanup(() => window.clearTimeout(id));
        }
    });

    /** 深链参数只喂 Home——其余页不携带，narrow 后取 arxivId */
    const homeArxivId = () => {
        const r = route();
        return r.page === "home" ? r.arxivId : undefined;
    };
    /** 顶导航「任务」徽标：进行中（非终态）任务计数（taskStore 单源） */
    const activeCount = () => taskStore.activeCount();

    return (
        <div class="app">
            <nav class="topnav" classList={{ hidden: immersive() }}>
                <Link to={{ page: "home" }} class="brand">
                    <img src="/texlate.svg" width="33" height="33" alt="" />
                    <span>{t.appName}</span>
                </Link>
                <div class="primary-nav">
                    <Link
                        to={{ page: "home" }}
                        classList={{ on: route().page === "home" }}
                    >
                        {t.nav.translate}
                    </Link>
                    <Link
                        to={{ page: "tasks" }}
                        classList={{ on: route().page === "tasks" }}
                    >
                        {t.nav.tasks}
                        <Show when={activeCount() > 0}>
                            <span class="nav-badge">{activeCount()}</span>
                        </Show>
                    </Link>
                    <Link
                        to={{ page: "discover" }}
                        classList={{ on: route().page === "discover" }}
                    >
                        {t.nav.discover}
                    </Link>
                </div>
                <div class="nav-preferences">
                    <button
                        type="button"
                        class="theme-toggle"
                        aria-label={
                            interfaceScheme() === "light"
                                ? t.workspace.dark
                                : t.workspace.light
                        }
                        title={
                            interfaceScheme() === "light"
                                ? t.workspace.dark
                                : t.workspace.light
                        }
                        onClick={() =>
                            uiTheme.set(
                                interfaceScheme() === "light"
                                    ? "dark"
                                    : "light",
                            )
                        }
                    >
                        <Icon
                            name={
                                interfaceScheme() === "light" ? "moon" : "sun"
                            }
                            size={17}
                        />
                    </button>
                    <Link
                        aria-label={t.nav.settings}
                        to={{ page: "settings" }}
                        classList={{ on: route().page === "settings" }}
                    >
                        <Icon name="settings" size={16} />
                        <span>{t.nav.settings}</span>
                    </Link>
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
