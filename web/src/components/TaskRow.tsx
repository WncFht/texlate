// TaskRow —— 单行任务卡（TaskList 的 <For> 行体）。自 TaskList.tsx 拆出。

import { For, Show } from "solid-js";
import type { TaskError, TaskRow as TaskRowData } from "../api/client";
import { api, isTerminal } from "../api/client";
import { arxivBaseId, canonArxivKey } from "../arxivId";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";
import { prefetchReader, preloadReaderData } from "../prefetch";
import { isDocKind } from "../taskFiles";
import Icon from "./Icon";
import Link from "./Link";
import { bindMenuDismiss, menuRoving, menuTriggerKey } from "./menuNav";
import RetryMenu from "./RetryMenu";
import TaskDownloads from "./TaskDownloads";
import { fmt, t } from "../i18n";
import {
    canRead,
    DEFAULT_LANG,
    editionLabel,
    nonDefaultEngine,
    paperLabel,
} from "../library";

/** 行内重试分支允许的状态集合（对齐服务端 RETRYABLE_STATUSES，排除需跳设置的 needs_auth）。 */
export const RETRYABLE = new Set([
    "fault",
    "partial",
    "cancelled",
    "interrupted",
]);

function EditionsMenu(props: {
    editions: readonly TaskRowData[];
    activeTaskId: string;
    baseArxivId: string;
    wrap(): HTMLElement | undefined;
    trigger(): HTMLElement | undefined;
    actionDisabled(task: TaskRowData): boolean;
    onClose(): void;
    onDelete(task: TaskRowData): void;
}) {
    bindMenuDismiss({
        open: () => true,
        close: () => props.onClose(),
        wrap: () => props.wrap(),
        trigger: () => props.trigger(),
    });
    return (
        <span
            class="retry-menu editions-menu"
            role="menu"
            onKeyDown={(e) => {
                if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
                    const target = e.target as HTMLElement | null;
                    const row = target?.closest(".edition-menu-row");
                    if (row) {
                        const dest =
                            e.key === "ArrowRight"
                                ? row.querySelector<HTMLElement>(
                                      ".edition-menu-del:not(:disabled)",
                                  )
                                : row.querySelector<HTMLElement>(
                                      ".edition-menu-link",
                                  );
                        if (dest && dest !== target) {
                            e.preventDefault();
                            dest.focus();
                            return;
                        }
                    }
                }
                menuRoving(e, props.onClose);
            }}
        >
            <For each={props.editions}>
                {(ed) => {
                    const active = () => ed.task_id === props.activeTaskId;
                    return (
                        <span
                            class="edition-menu-row"
                            classList={{ active: active() }}
                            role="none"
                        >
                            <Link
                                class="retry-item edition-menu-link"
                                role="menuitem"
                                tabIndex={-1}
                                to={{ page: "reader", taskId: ed.task_id }}
                                aria-current={active() ? "true" : undefined}
                                onNavigate={() => props.onClose()}
                            >
                                <span
                                    class="edition-menu-mark"
                                    aria-hidden="true"
                                >
                                    {active() ? "·" : ""}
                                </span>
                                <span class="edition-menu-label">
                                    {editionLabel(ed)}
                                </span>
                            </Link>
                            <button
                                type="button"
                                class="edition-menu-del"
                                tabIndex={-1}
                                disabled={props.actionDisabled(ed)}
                                title={t.home.del}
                                aria-label={`${t.home.delEdition}: ${editionLabel(ed)}`}
                                onClick={() => {
                                    props.onClose();
                                    props.onDelete(ed);
                                }}
                            >
                                <Icon name="close" size={12} />
                            </button>
                        </span>
                    );
                }}
            </For>
            <Show when={props.baseArxivId}>
                {(base) => (
                    <>
                        <span class="edition-menu-sep" role="separator" />
                        <Link
                            class="retry-item edition-menu-fresh"
                            role="menuitem"
                            tabIndex={-1}
                            to={{ page: "home", arxivId: base() }}
                            onNavigate={() => props.onClose()}
                        >
                            {t.home.freshVersion}
                        </Link>
                    </>
                )}
            </Show>
        </span>
    );
}

/**
 * 单行任务卡——<For> 行体抽出：↻ / 多译本菜单 wrap/trigger ref 收成行内局部量
 * 随行生灭；父级只下传谓词信号与动作回调。
 */
export default function TaskRow(props: {
    task: TaskRowData;
    editions?: readonly TaskRowData[];
    acting(): string | null;
    deleting(): string | null;
    cleaning(): boolean;
    retryMenu(): string | null;
    setRetryMenu(id: string | null): void;
    editionsMenu?(): string | null;
    setEditionsMenu?(id: string | null): void;
    onCancel(task: TaskRowData): void;
    onRetry(task: TaskRowData, engine?: string | null): void;
    onDelete(task: TaskRowData): void;
}) {
    const readable = () => canRead(props.task);
    const hasEditions = () => (props.editions?.length ?? 0) > 1;
    const editionsOpen = () =>
        hasEditions() && props.editionsMenu?.() === props.task.task_id;
    const baseArxivId = () => arxivBaseId(props.task.arxiv_id);
    const isPaperRow = () =>
        readable() && Boolean(canonArxivKey(props.task.arxiv_id));
    const rowTitle = () =>
        isPaperRow() && !props.task.title
            ? baseArxivId()
            : paperLabel(props.task);
    const extraEngine = () => nonDefaultEngine(props.task);
    const showLang = () =>
        props.task.target_lang && props.task.target_lang !== DEFAULT_LANG
            ? props.task.target_lang
            : null;
    // 终态 fault/partial 的 error 徽标内容
    const errOf = (x: TaskRowData): TaskError | null => {
        if (x.status !== "fault" && x.status !== "partial") return null;
        return x.error ?? null;
    };
    const delDisabled = (task: TaskRowData) =>
        !isTerminal(task.status) ||
        props.acting() !== null ||
        props.deleting() !== null ||
        props.cleaning();
    // ↻ 与多译本菜单 wrap/trigger——行内局部 ref：Escape 回焦本行触发钮、外点判定圈在本行 span 内
    let retryWrap: HTMLElement | undefined;
    let retryBtn: HTMLButtonElement | undefined;
    let edWrap: HTMLElement | undefined;
    let edBtn: HTMLButtonElement | undefined;
    const prefetch = (withData = false) => {
        if (!readable()) return;
        prefetchReader();
        if (withData) preloadReaderData(props.task.task_id);
    };
    return (
        <div class="task-wrap">
            {/* 统一 Link 路由：保留中键/修饰键/复制链接原生行为 */}
            <Link
                class="task-row"
                to={{ page: "reader", taskId: props.task.task_id }}
                onPointerEnter={() => prefetch()}
                onFocus={() => prefetch()}
                onPointerDown={(e) => {
                    if (e.button === 0) prefetch(true);
                }}
            >
                <span class="task-title" title={rowTitle()}>
                    {rowTitle()}
                </span>
                <Show when={!readable()}>
                    <span class={`task-status st-${props.task.status}`}>
                        {props.task.status === "partial"
                            ? t.home.sourceOnly
                            : (t.status[props.task.status] ??
                              props.task.status)}
                    </span>
                </Show>
                <span class="task-meta muted">
                    <Show
                        when={props.task.arxiv_id && props.task.title}
                        fallback={
                            <span
                                class="task-kind"
                                classList={{
                                    "k-doc": isDocKind(props.task.kind),
                                }}
                            >
                                {isPaperRow()
                                    ? t.kind.arxiv
                                    : (t.kind[props.task.kind] ??
                                      props.task.kind)}
                            </span>
                        }
                    >
                        <span class="task-id">
                            {isPaperRow() ? baseArxivId() : props.task.arxiv_id}
                        </span>
                        <Show
                            when={
                                !isPaperRow() &&
                                props.task.kind === "arxiv_html"
                            }
                        >
                            <span class="task-kind">{t.kind.arxiv_html}</span>
                        </Show>
                    </Show>
                    <Show
                        when={
                            !isPaperRow() &&
                            readable() &&
                            props.task.status !== "done"
                        }
                    >
                        <span
                            class="task-partial"
                            title={props.task.error?.message}
                        >
                            {props.task.status === "partial"
                                ? t.home.partialRead
                                : t.status[props.task.status]}
                        </span>
                    </Show>
                    <Show when={!isTerminal(props.task.status)}>
                        <span>
                            {t.status[props.task.stage ?? props.task.status] ??
                                props.task.stage ??
                                props.task.status}
                        </span>
                    </Show>
                    <Show when={!isPaperRow() && showLang()}>
                        {(lang) => <span class="task-lang">{lang()}</span>}
                    </Show>
                    <Show when={!isPaperRow() && props.task.model}>
                        <span class="task-model">{props.task.model}</span>
                    </Show>
                    <Show when={!isPaperRow() && extraEngine()}>
                        {(eng) => <span class="task-engine">{eng()}</span>}
                    </Show>
                    <Show when={!readable() && errOf(props.task)}>
                        {(e) => (
                            <span class="task-err" title={e().message}>
                                [{e().code}]
                            </span>
                        )}
                    </Show>
                </span>
                <Show when={!isTerminal(props.task.status)}>
                    <span
                        class="task-bar"
                        role="progressbar"
                        aria-label={paperLabel(props.task)}
                        aria-valuenow={props.task.progress}
                        aria-valuemin={0}
                        aria-valuemax={100}
                    >
                        <i style={{ width: `${props.task.progress}%` }} />
                    </span>
                </Show>
            </Link>
            {/* 多译本紧凑切换器：单行折叠，菜单内直达各译本、删除单版或另译 */}
            <Show when={hasEditions()}>
                <span class="task-editions" ref={(el) => (edWrap = el)}>
                    <button
                        type="button"
                        class="task-editions-btn"
                        ref={(el) => (edBtn = el)}
                        aria-haspopup="menu"
                        aria-expanded={editionsOpen()}
                        aria-label={t.home.switchEdition}
                        onClick={() =>
                            props.setEditionsMenu?.(
                                editionsOpen() ? null : props.task.task_id,
                            )
                        }
                        onKeyDown={(e) =>
                            menuTriggerKey(
                                e,
                                () =>
                                    props.setEditionsMenu?.(props.task.task_id),
                                () => edWrap,
                            )
                        }
                    >
                        {fmt(t.home.editionsBtn, {
                            n: props.editions!.length,
                        })}{" "}
                        ▾
                    </button>
                    <Show when={editionsOpen()}>
                        <EditionsMenu
                            editions={props.editions!}
                            activeTaskId={props.task.task_id}
                            baseArxivId={baseArxivId()}
                            wrap={() => edWrap}
                            trigger={() => edBtn}
                            actionDisabled={delDisabled}
                            onClose={() => props.setEditionsMenu?.(null)}
                            onDelete={props.onDelete}
                        />
                    </Show>
                </span>
            </Show>
            {/* 行内快捷臂（U8）：统一收进卡片右缘，在途取消 / 可重试终态重试 /
            needs_auth 缺 key（远程服务模式直跳阅读器内联填 Key，本地跳设置） */}
            <Show when={!isTerminal(props.task.status)}>
                <button
                    type="button"
                    class="task-act"
                    disabled={props.acting() !== null}
                    title={t.home.cancelTip}
                    aria-label={t.home.cancelTask}
                    onClick={() => void props.onCancel(props.task)}
                >
                    <Icon name="power" size={14} />
                </button>
            </Show>
            <Show when={props.task.status === "needs_auth"}>
                <Link
                    class="task-act"
                    to={
                        settingsStore.serverMode()
                            ? { page: "reader", taskId: props.task.task_id }
                            : { page: "settings" }
                    }
                    title={
                        settingsStore.serverMode()
                            ? t.reader.retryHintAuth
                            : t.home.authTip
                    }
                    aria-label={
                        settingsStore.serverMode()
                            ? t.reader.retryHintAuth
                            : t.home.goSettings
                    }
                >
                    <Icon name="settings" size={14} />
                </Link>
            </Show>
            <Show when={RETRYABLE.has(props.task.status)}>
                <span class="task-retry" ref={(el) => (retryWrap = el)}>
                    <button
                        type="button"
                        class="task-act"
                        ref={(el) => (retryBtn = el)}
                        disabled={props.acting() !== null}
                        title={t.home.retryTip}
                        aria-label={t.home.retry}
                        aria-haspopup="menu"
                        aria-expanded={props.retryMenu() === props.task.task_id}
                        onClick={() =>
                            props.setRetryMenu(
                                props.retryMenu() === props.task.task_id
                                    ? null
                                    : props.task.task_id,
                            )
                        }
                        onKeyDown={(e) =>
                            menuTriggerKey(
                                e,
                                () => props.setRetryMenu(props.task.task_id),
                                () => retryWrap,
                            )
                        }
                    >
                        <Icon name="retry" size={14} />
                    </button>
                    <Show when={props.retryMenu() === props.task.task_id}>
                        <RetryMenu
                            wrap={() => retryWrap}
                            trigger={() => retryBtn}
                            onClose={() => props.setRetryMenu(null)}
                            onPick={(eng) =>
                                void props.onRetry(props.task, eng)
                            }
                        />
                    </Show>
                </span>
            </Show>
            <Show when={readable() && !hasEditions() && baseArxivId()}>
                {(id) => (
                    <Link
                        class="task-another"
                        to={{ page: "home", arxivId: id() }}
                        title={t.home.freshVersion}
                    >
                        {t.home.another}
                    </Link>
                )}
            </Show>
            <Show
                when={
                    ("artifacts" in props.task
                        ? props.task.artifacts?.share_zip
                        : undefined) ??
                    taskStore.artifacts(props.task.task_id)?.share_zip
                }
            >
                <a
                    class="task-act"
                    href={api.fileUrl(props.task.task_id, "share.zip", {
                        download: true,
                    })}
                    download=""
                    title={t.home.shareZipTip}
                    aria-label={t.home.shareZip}
                >
                    <Icon name="download" size={14} />
                </a>
            </Show>
            <Show when={isTerminal(props.task.status)}>
                <TaskDownloads task={props.task} />
            </Show>
            <button
                type="button"
                class="task-del"
                classList={{
                    busy: props.deleting() === props.task.task_id,
                }}
                disabled={delDisabled(props.task)}
                title={
                    !isTerminal(props.task.status)
                        ? t.home.delBusy
                        : props.deleting() !== null
                          ? t.home.delWait
                          : t.home.delTip
                }
                aria-label={t.home.del}
                onClick={() => void props.onDelete(props.task)}
            >
                <Icon name="close" size={14} />
            </button>
        </div>
    );
}
