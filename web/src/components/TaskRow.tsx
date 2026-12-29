// TaskRow —— 单行任务卡（TaskList 的 <For> 行体）。自 TaskList.tsx 拆出。

import { Show, type Setter } from "solid-js";
import type { TaskError, TaskSnapshot } from "../api/client";
import { api, isTerminal } from "../api/client";
import { settingsStore } from "../stores/settings";
import { isDocKind } from "../taskFiles";
import Icon from "./Icon";
import Link from "./Link";
import { menuTriggerKey } from "./menuNav";
import RetryMenu from "./RetryMenu";
import TaskDownloads from "./TaskDownloads";
import { fmt, t } from "../i18n";
import { editionInfo, canRead, paperLabel } from "../library";

const MIN = 60_000;
const HOUR = 3_600_000;
const DAY = 86_400_000;

/** 相对时间：7 天内用 t.time 模板，超出回退日期；now 由调用方 60s tick 驱动 */
function fmtRel(ts: number, now: number): string {
    const ms = ts < 1e12 ? ts * 1000 : ts;
    const diff = now - ms;
    const n = (v: number, tpl: string) => tpl.replace("{n}", String(v));
    if (diff < MIN) return t.time.justNow;
    if (diff < HOUR) return n(Math.floor(diff / MIN), t.time.minAgo);
    if (diff < DAY) return n(Math.floor(diff / HOUR), t.time.hourAgo);
    if (diff < 7 * DAY) return n(Math.floor(diff / DAY), t.time.dayAgo);
    return new Date(ms).toLocaleDateString();
}

/** 行内重试分支允许的状态集合（对齐服务端 RETRYABLE_STATUSES，排除需跳设置的 needs_auth）。 */
export const RETRYABLE = new Set([
    "fault",
    "partial",
    "cancelled",
    "interrupted",
]);

/**
 * 单行任务卡——<For> 行体抽出：↻ 菜单 wrap/trigger ref 收成行内局部量
 * 随行生灭（旧父级 Map 按 task_id 登记 + 行卸载 delete 的账本省掉）；
 * 父级只下传谓词信号（armedId/busy/menu-open 判定）与动作回调。
 */
export default function TaskRow(props: {
    task: TaskSnapshot;
    now(): number;
    byReading?: boolean;
    grouped?: boolean;
    acting(): string | null;
    deleting(): string | null;
    cleaning(): boolean;
    retryMenu(): string | null;
    setRetryMenu: Setter<string | null>;
    onCancel(task: TaskSnapshot): void;
    onRetry(task: TaskSnapshot, engine?: string | null): void;
    onDelete(task: TaskSnapshot): void;
}) {
    const readable = () => canRead(props.task);
    const time = () =>
        props.byReading && props.task.last_read_at
            ? fmt(t.home.readAgo, {
                  time: fmtRel(props.task.last_read_at, props.now()),
              })
            : fmtRel(props.task.created_at, props.now());
    // 终态 fault/partial 的 error 徽标内容
    const errOf = (x: TaskSnapshot): TaskError | null => {
        if (x.status !== "fault" && x.status !== "partial") return null;
        return x.error ?? null;
    };
    // ↻ 菜单 wrap/trigger——行内局部 ref：Escape 回焦本行触发钮、外点
    // 判定圈在本行 span 内；行卸载（过滤/删除/整表收敛）随组件生灭释放
    let retryWrap: HTMLElement | undefined;
    let retryBtn: HTMLButtonElement | undefined;
    return (
        <div class="task-wrap">
            {/* 统一 Link 路由：保留中键/修饰键/复制链接原生行为 */}
            <Link
                class="task-row"
                to={{ page: "reader", taskId: props.task.task_id }}
            >
                <span
                    class="task-title"
                    title={
                        props.grouped
                            ? editionInfo(props.task)
                            : paperLabel(props.task)
                    }
                >
                    {props.grouped
                        ? props.task.model || t.home.modelUnknown
                        : paperLabel(props.task)}
                </span>
                <Show
                    when={readable()}
                    fallback={
                        <span class={`task-status st-${props.task.status}`}>
                            {props.task.status === "partial"
                                ? t.home.sourceOnly
                                : (t.status[props.task.status] ??
                                  props.task.status)}
                        </span>
                    }
                >
                    <span class="task-read">
                        {props.task.last_read_at
                            ? t.home.resume
                            : t.home.readNow}
                        <Icon name="chevronRight" size={14} />
                    </span>
                </Show>
                <span class="task-time">{time()}</span>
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
                                {t.kind[props.task.kind] ?? props.task.kind}
                            </span>
                        }
                    >
                        <span class="task-id">{props.task.arxiv_id}</span>
                    </Show>
                    <Show when={readable() && props.task.status !== "done"}>
                        <span
                            class="task-partial"
                            title={props.task.error?.message}
                        >
                            {props.task.status === "partial"
                                ? t.home.partialRead
                                : t.status[props.task.status]}
                        </span>
                    </Show>
                    <Show
                        when={
                            !isTerminal(props.task.status) &&
                            props.task.stage &&
                            props.task.stage !== props.task.status
                        }
                    >
                        <span>
                            {t.status[props.task.stage ?? props.task.status] ??
                                props.task.stage}
                        </span>
                    </Show>
                    {/* 同 arXiv id 重复任务靠 model 区分 */}
                    <Show when={props.grouped}>
                        <span>{props.task.target_lang}</span>
                    </Show>
                    <Show when={!props.grouped && props.task.model}>
                        <span class="task-model">{props.task.model}</span>
                    </Show>
                    <Show when={props.task.published_engine}>
                        {(eng) => <span class="task-engine">{eng()}</span>}
                    </Show>
                    <Show when={!readable() && errOf(props.task)}>
                        {(e) => (
                            <span class="task-err" title={e().message}>
                                [{e().code}]
                            </span>
                        )}
                    </Show>
                    {/* 窄屏换位副本：≤640px 时 .task-time 隐藏、
                    时间落到 meta 行保住可见（responsive.css） */}
                    <span class="task-time-m">{time()}</span>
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
            <Show when={readable() && !props.grouped && props.task.arxiv_id}>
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
            <Show when={props.task.artifacts?.share_zip}>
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
                disabled={
                    !isTerminal(props.task.status) ||
                    props.acting() !== null ||
                    props.deleting() !== null ||
                    props.cleaning()
                }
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
