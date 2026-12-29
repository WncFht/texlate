import {
    batch,
    createEffect,
    on,
    createMemo,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
} from "solid-js";
import type { TaskSnapshot } from "../api/client";
import { api, errText, isFailed, isTerminal } from "../api/client";
import { navigate, readerTaskIdOfHash, route } from "../router";
import { taskStore } from "../stores/tasks";
import { toast } from "../stores/toastStore";
import { fmtBytes } from "../taskFiles";
import { ConfirmDialog } from "./Dialog";
import { bindMenuDismiss, menuRoving, menuTriggerKey } from "./menuNav";
import PurgeDialog from "./PurgeDialog";
import Icon from "./Icon";
import Link from "./Link";
import TaskRow, { RETRYABLE } from "./TaskRow";
import {
    groupPapers,
    canRead,
    matchesPaper,
    paperLabel,
    searchWords,
} from "../library";
import type { LibraryController } from "../library/controller";
import PaperTools from "../library/PaperTools";
import { colonJoin, fmt, t } from "../i18n";

interface Props {
    tasks: TaskSnapshot[];
    catalog?: LibraryController;
}

type Filter = "all" | "active" | "done" | "recent" | "failed" | "editions";
const WINDOW = 100;
const [limit, setLimit] = createSignal(WINDOW);

// ---- 模块级 UI 状态：进出阅读器保留筛选/搜索与滚动位 ----
const [filter, setFilter] = createSignal<Filter>("all");
const [query, setQuery] = createSignal("");
let savedScrollY = 0;

/** 测试隔离专用：清空任务列表的模块级筛选、搜索与滚动状态。 */
export function resetTaskListUiState(): void {
    setLimit(WINDOW);
    setFilter("all");
    setQuery("");
    savedScrollY = 0;
}

export default function TaskList(props: Props) {
    const [deleting, setDeleting] = createSignal<string | null>(null);
    const [acting, setActing] = createSignal<string | null>(null);
    const [cleaning, setCleaning] = createSignal(false);
    let listEl: HTMLDivElement | undefined;
    // 删除 / 取消确认框目标（统一走原生 <ConfirmDialog>，替代两击 armed 与 window.confirm）
    const [delTarget, setDelTarget] = createSignal<TaskSnapshot | null>(null);
    const [cancelTarget, setCancelTarget] = createSignal<TaskSnapshot | null>(
        null,
    );
    // ↻ 重试迷你菜单：打开的 task_id（null=全收）；wrap/trigger ref
    // 随 TaskRow 收进行内局部量（Escape 回焦/外点判定契约不变）
    const [retryMenu, setRetryMenu] = createSignal<string | null>(null);
    // 「清理 ▾」维护菜单 + 删除确认框；estBytes=slim dry-run 预估（开菜单懒拉）
    const [maintOpen, setMaintOpen] = createSignal(false);
    const [purgeRows, setPurgeRows] = createSignal<TaskSnapshot[]>([]);
    const [estBytes, setEstBytes] = createSignal<number | null>(null);
    let estTried = false;
    let maintWrap: HTMLSpanElement | undefined;
    let maintBtn: HTMLButtonElement | undefined;
    bindMenuDismiss({
        open: maintOpen,
        close: () => setMaintOpen(false),
        wrap: () => maintWrap,
        trigger: () => maintBtn,
    });
    createEffect(() => {
        if (!maintOpen() || estTried) return;
        estTried = true;
        api.slimTasks({ dry: true })
            .then((r) => setEstBytes(r.freed_bytes))
            .catch(() => {
                estTried = false; // 失败不锁死——下次开菜单重拉 dry-run
                setEstBytes(null);
            });
    });
    // 恢复与记录列表宿主（main.page）滚动位
    onMount(() => {
        const scroller = listEl?.closest("main.page") ?? null;
        if (!scroller) return;
        const onScroll = () => {
            savedScrollY = scroller.scrollTop;
        };
        if (savedScrollY > 0) {
            const targetY = savedScrollY;
            scroller.scrollTop = targetY;
            requestAnimationFrame(() => {
                scroller.scrollTop = targetY;
            });
        }
        scroller.addEventListener("scroll", onScroll, { passive: true });
        onCleanup(() => {
            savedScrollY = scroller.scrollTop;
            scroller.removeEventListener("scroll", onScroll);
        });
    });
    // fmtRel 60s tick——相对时间随墙钟刷新，不靠任务事件顺带更新
    const [now, setNow] = createSignal(Date.now());
    const tick = setInterval(() => setNow(Date.now()), 60_000);
    onCleanup(() => {
        clearInterval(tick);
    });

    const FILTERS: { value: Filter; label: string }[] = [
        { value: "all", label: t.home.fAll },
        { value: "done", label: t.home.fDone },
        { value: "recent", label: t.home.fRecent },
        { value: "editions", label: t.home.multiple },
        { value: "active", label: t.home.fActive },
        { value: "failed", label: t.home.fFailed },
    ];

    // 外部搜索深链重置旧筛选。阅读器返回同一搜索时保留筛选和滚动位。
    createEffect(
        on(route, (current) => {
            if (current.page !== "tasks") return;
            const next = current.query ?? "";
            if (next !== query()) {
                resetTaskListUiState();
                setQuery(next);
            }
        }),
    );
    const sorted = createMemo(() =>
        [...props.tasks].sort(
            (a, b) =>
                Number(isTerminal(a.status)) - Number(isTerminal(b.status)) ||
                Number(a.status === "queued") - Number(b.status === "queued") ||
                (a.status === "queued"
                    ? a.created_at - b.created_at
                    : b.created_at - a.created_at),
        ),
    );
    const editions = createMemo(() =>
        [...groupPapers(sorted().filter(canRead))].filter(
            ([, group]) => group.length > 1,
        ),
    );
    const buckets = createMemo(() => {
        const words = searchWords(query());
        const all = words.length
            ? sorted().filter((task) =>
                  matchesPaper(
                      task,
                      words,
                      props.catalog?.searchText(task.task_id),
                  ),
              )
            : sorted();
        const readable = all.filter(canRead);
        const done = groupPapers(readable);
        return {
            all: groupPapers(all),
            done,
            editions: new Map(editions().filter(([key]) => done.has(key))),
            recent: groupPapers(
                readable
                    .filter((row) => row.last_read_at)
                    .sort((a, b) => b.last_read_at! - a.last_read_at!),
            ),
            active: groupPapers(all.filter((row) => !isTerminal(row.status))),
            failed: groupPapers(
                all.filter((row) => isFailed(row.status) && !canRead(row)),
            ),
        };
    });
    const visible = () => buckets()[filter()];
    const displayed = createMemo(() => [...visible().keys()].slice(0, limit()));
    const finished = createMemo(() =>
        displayed()
            .flatMap((key) => visible().get(key) ?? [])
            .filter((row) => isTerminal(row.status)),
    );
    const termCount = () => finished().length;
    const resetWindow = () => {
        setLimit(WINDOW);
        const scroller = listEl?.closest("main.page");
        if (scroller) scroller.scrollTop = 0;
    };

    /** 任一互斥操作在途（行内取消/重试 acting、删除 deleting、清理 cleaning）——
     *  slim/purge/删除入口共用一把锁，防并行提交互相踩 */
    const busy = () => cleaning() || deleting() !== null || acting() !== null;

    const requestDelete = (task: TaskSnapshot) => {
        if (!isTerminal(task.status) || busy()) return;
        setDelTarget(task);
    };

    const runDelete = async () => {
        const task = delTarget();
        if (!task || !isTerminal(task.status) || busy()) return;
        setDelTarget(null);
        setDeleting(task.task_id);
        try {
            await taskStore.remove(task.task_id);
            if (readerTaskIdOfHash(window.location.hash) === task.task_id) {
                navigate({ page: "home" });
            }
        } catch {
            toast.err(colonJoin(t.home.delFailed, paperLabel(task)));
        } finally {
            setDeleting(null);
        }
    };

    const requestCancel = (task: TaskSnapshot) => {
        if (isTerminal(task.status) || acting() !== null) return;
        setCancelTarget(task);
    };

    const runCancel = async () => {
        const task = cancelTarget();
        if (!task || isTerminal(task.status) || acting() !== null) return;
        setCancelTarget(null);
        setActing(task.task_id);
        try {
            await api.cancel(task.task_id);
        } catch (e) {
            toast.err(errText(e));
        } finally {
            setActing(null);
        }
    };

    /** 行内 ↻：retry 复用 task_id——resetLive 清上轮痕迹重订阅，refresh 拉新快照。
     *  engine 三态：undefined=裸重试（沿用已存 engine_resolved）；null=auto
     *  （options 不带 engine 键）；字符串=指定引擎重决议。 */
    const retryTask = async (task: TaskSnapshot, engine?: string | null) => {
        if (!RETRYABLE.has(task.status) || acting() !== null) return;
        setActing(task.task_id);
        setRetryMenu(null);
        try {
            await (engine === undefined
                ? api.retry(task.task_id)
                : api.retry(task.task_id, {
                      options: engine === null ? {} : { engine },
                  }));
            taskStore.resetLive(task.task_id, { pin: false });
            void taskStore.refresh();
        } catch (e) {
            toast.err(errText(e));
        } finally {
            setActing(null);
        }
    };

    /** 清理中间文件：POST /tasks/slim——只清 workdir 未登记字节
     *  （产物/记录全留），非破坏操作不需要确认；结果走全局 toast。 */
    const slimAll = async () => {
        if (busy()) return;
        setCleaning(true);
        try {
            const r = await api.slimTasks();
            setEstBytes(0); // 预估失效——刚清完下拍近乎为 0
            toast.ok(
                r.freed_bytes > 0
                    ? fmt(t.home.slimFreed, { size: fmtBytes(r.freed_bytes) })
                    : t.home.slimNone,
            );
        } catch (e) {
            toast.err(errText(e));
        } finally {
            setCleaning(false);
        }
    };

    /** 删除已结束：确认框选定范围后逐行走 taskStore.remove（复用 404 容忍
     *  与 dropTask 清理）。删的是产物+记录本身，非瘦身——busy 期对话框
     *  保持开着让用户看见在删，结束才收。 */
    const purge = async (sel: { done: boolean; failed: boolean }) => {
        if (busy()) return;
        setCleaning(true);
        let n = 0;
        try {
            for (const task of purgeRows()) {
                const hit =
                    (task.status === "done" && sel.done) ||
                    (isFailed(task.status) && sel.failed);
                if (!hit) continue;
                try {
                    await taskStore.remove(task.task_id);
                    n++;
                } catch {
                    toast.err(colonJoin(t.home.delFailed, paperLabel(task)));
                }
            }
            if (n) {
                toast.ok(
                    fmt(n === 1 ? t.home.purgeDoneOne : t.home.purgeDone, {
                        n,
                    }),
                );
            }
        } finally {
            setCleaning(false);
            setPurgeRows([]);
        }
    };

    return (
        <div class="task-list" ref={(el) => (listEl = el)}>
            <div class="task-tools">
                <label class="library-search">
                    <Icon name="search" size={16} />
                    <input
                        class="task-search"
                        type="search"
                        placeholder={
                            props.catalog ? t.workspace.search : t.home.search
                        }
                        aria-label={t.home.searchLabel}
                        value={query()}
                        onInput={(e) => {
                            const value = e.currentTarget.value;
                            batch(() => {
                                setQuery(value);
                                if (route().page === "tasks")
                                    navigate(
                                        { page: "tasks", query: value },
                                        { replace: true },
                                    );
                            });
                            resetWindow();
                        }}
                    />
                </label>
                <div class="task-chips" role="group" aria-label={t.home.tasks}>
                    <For each={FILTERS}>
                        {(f) => (
                            <button
                                type="button"
                                class="task-chip"
                                classList={{ on: filter() === f.value }}
                                aria-pressed={filter() === f.value}
                                onClick={() => {
                                    setFilter(f.value);
                                    resetWindow();
                                }}
                            >
                                {f.label}
                                <span class="chip-n">
                                    {buckets()[f.value].size}
                                </span>
                            </button>
                        )}
                    </For>
                </div>
                {/* 「清理 ▾」维护菜单——安全项（清中间文件）直接跑并出结果，
                    破坏项（删已结束）收进确认框；预估字节开菜单时 dry-run 懒拉 */}
                <span class="task-maint" ref={(el) => (maintWrap = el)}>
                    <button
                        type="button"
                        class="task-clean"
                        ref={(el) => (maintBtn = el)}
                        aria-haspopup="menu"
                        aria-expanded={maintOpen()}
                        title={t.home.maintTip}
                        onClick={() => setMaintOpen((v) => !v)}
                        onKeyDown={(e) =>
                            menuTriggerKey(
                                e,
                                () => setMaintOpen(true),
                                () => maintWrap,
                            )
                        }
                    >
                        {t.home.maint} ▾
                    </button>
                    <Show when={maintOpen()}>
                        <span
                            class="retry-menu maint-menu"
                            role="menu"
                            onKeyDown={(e) =>
                                menuRoving(e, () => setMaintOpen(false))
                            }
                        >
                            <button
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                class="retry-item maint-slim"
                                disabled={cleaning()}
                                title={t.home.slimTip}
                                onClick={() => {
                                    setMaintOpen(false);
                                    void slimAll();
                                }}
                            >
                                {cleaning()
                                    ? t.home.slimBusy
                                    : t.home.maintSlim}
                                <Show
                                    when={!cleaning() && (estBytes() ?? 0) > 0}
                                >
                                    <span class="menu-hint">
                                        {fmt(t.home.maintSlimEst, {
                                            size: fmtBytes(estBytes()!),
                                        })}
                                    </span>
                                </Show>
                            </button>
                            <button
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                class="retry-item danger maint-purge"
                                disabled={termCount() === 0 || cleaning()}
                                title={t.home.purgeTip}
                                onClick={() => {
                                    setMaintOpen(false);
                                    setPurgeRows(finished());
                                }}
                            >
                                {t.home.maintPurge}
                                <span class="menu-hint">
                                    {fmt(
                                        termCount() === 1
                                            ? t.home.purgeNOne
                                            : t.home.purgeN,
                                        { n: termCount() },
                                    )}
                                </span>
                            </button>
                        </span>
                    </Show>
                </span>
            </div>
            <Show when={props.tasks.length === 0}>
                <p class="task-empty">
                    {props.catalog?.selected()
                        ? t.workspace.noMatch
                        : t.home.empty}
                </p>
            </Show>
            <Show when={props.tasks.length > 0 && visible().size === 0}>
                <p class="task-empty">{t.home.searchEmpty}</p>
            </Show>
            <For each={displayed()}>
                {(key) => {
                    const rows = () => visible().get(key) ?? [];
                    const multiple = () => rows().length > 1;
                    return (
                        <div classList={{ "edition-group": multiple() }}>
                            <Show when={multiple()}>
                                <header class="edition-heading">
                                    <h2>{paperLabel(rows()[0])}</h2>
                                    <span>
                                        {fmt(t.home.editionCount, {
                                            n: rows().length,
                                        })}
                                    </span>
                                    <Link
                                        to={{
                                            page: "home",
                                            arxivId: rows()[0].arxiv_id,
                                        }}
                                    >
                                        {t.home.freshVersion}
                                    </Link>
                                </header>
                            </Show>
                            <For each={rows()}>
                                {(task) => (
                                    <div
                                        classList={{
                                            "paper-entry":
                                                !!props.catalog?.paper(
                                                    task.task_id,
                                                ),
                                        }}
                                    >
                                        <TaskRow
                                            task={task}
                                            grouped={multiple()}
                                            now={now}
                                            byReading={filter() === "recent"}
                                            acting={acting}
                                            deleting={deleting}
                                            cleaning={cleaning}
                                            retryMenu={retryMenu}
                                            setRetryMenu={setRetryMenu}
                                            onCancel={requestCancel}
                                            onRetry={retryTask}
                                            onDelete={requestDelete}
                                        />
                                        <Show when={props.catalog}>
                                            {(catalog) => (
                                                <PaperTools
                                                    catalog={catalog()}
                                                    task={task}
                                                    query={query()}
                                                    onKeyword={(word) => {
                                                        setQuery(word);
                                                        navigate(
                                                            {
                                                                page: "tasks",
                                                                query: word,
                                                            },
                                                            { replace: true },
                                                        );
                                                        resetWindow();
                                                    }}
                                                />
                                            )}
                                        </Show>
                                    </div>
                                )}
                            </For>
                        </div>
                    );
                }}
            </For>
            <Show when={visible().size > limit()}>
                <button
                    class="btn-ghost library-more"
                    type="button"
                    onClick={() => setLimit((n) => n + WINDOW)}
                >
                    {fmt(t.home.loadMore, { n: visible().size - limit() })}
                </button>
            </Show>
            <ConfirmDialog
                open={delTarget() !== null}
                title={t.home.delTitle}
                description={t.home.delConfirm}
                confirmLabel={t.home.del}
                danger={true}
                busy={deleting() !== null}
                onCancel={() => setDelTarget(null)}
                onConfirm={() => void runDelete()}
            />
            <ConfirmDialog
                open={cancelTarget() !== null}
                title={t.home.cancelTitle}
                description={t.progress.cancelConfirm}
                confirmLabel={t.home.cancelTask}
                danger={true}
                busy={acting() !== null}
                onCancel={() => setCancelTarget(null)}
                onConfirm={() => void runCancel()}
            />
            <Show when={purgeRows().length > 0}>
                <PurgeDialog
                    doneCount={
                        purgeRows().filter((row) => row.status === "done")
                            .length
                    }
                    failedCount={
                        purgeRows().filter((row) => isFailed(row.status)).length
                    }
                    busy={cleaning()}
                    onCancel={() => setPurgeRows([])}
                    onConfirm={(sel) => void purge(sel)}
                />
            </Show>
        </div>
    );
}
