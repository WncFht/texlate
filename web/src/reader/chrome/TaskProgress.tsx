// TaskProgress —— 进行中任务的整页进度视图：transport 徽标 + 排队位次 +
// 阶段步进 + 进度条 + ETA + 统计条 + 段落棋盘格 +
// 「运行细节」折叠组（阶段时间线/fixloop/logfix/警告/日志抽屉）+ 错误 + 取消。
// 纯展示件：数据全走 props，秒表（elapsed 走时源）为组件私态。

import {
    createEffect,
    createMemo,
    createSignal,
    For,
    onCleanup,
    Show,
} from "solid-js";
import type { TaskSnapshot, TaskStage } from "../../api/client";
import type { TaskLive } from "../../stores/tasks";
import { ConfirmDialog } from "../../components/Dialog";
import ProgressGrid from "../../components/ProgressGrid";
import { fmtClock, fmtElapsed } from "../logic/paneUtils";
import {
    fmtCachePct,
    fmtCompactTokens,
    fmtInt,
    parseWarningTag,
} from "../../taskStats";
import { fmt, t } from "../../i18n";

const STAGES: TaskStage[] = ["fetching", "parsing", "translating", "compiling"];

const QUIET_SECONDS = 30;

interface TranslationSample {
    id: string;
    total: number;
    count: number;
    at: number;
    startCount: number;
    startAt: number;
}

interface Props {
    /** 任务快照（store 补丁/SSE 帧实时刷新） */
    task: TaskSnapshot | null;
    /** SSE 增量面（transport/chunk/stages/logs/warnings/error/done） */
    live: TaskLive | undefined;
    title: string;
    onCancel(): void;
}

export default function TaskProgress(props: Props) {
    const [cancelOpen, setCancelOpen] = createSignal(false);
    // 已用时秒表的走时源（created_at 为 epoch 秒）
    const [now, setNow] = createSignal(Date.now());
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    onCleanup(() => window.clearInterval(tick));

    /** 降级轮询时以任务快照为准，保留最后的棋盘格供失败定位；以严格有效性与单调总量仲裁 breakdown。 */
    const progStats = createMemo(() => {
        const c = props.live?.chunk;
        const k = props.task?.counters;
        const u = props.task?.usage;
        const polling = props.live?.transport === "polling";
        const primary = polling ? k : c;
        const fallback = polling ? c : k;
        const validTok = (s?: {
            prompt_tokens?: number;
            completion_tokens?: number;
        }) =>
            s?.prompt_tokens != null &&
            s?.completion_tokens != null &&
            s.prompt_tokens >= 0 &&
            s.completion_tokens >= 0 &&
            s.prompt_tokens + s.completion_tokens > 0;
        const kTotal = k?.tokens ?? 0;
        const cValid = validTok(c);
        const uValid = validTok(u);
        const cTotal = cValid ? c!.prompt_tokens! + c!.completion_tokens! : 0;
        const uTotal = uValid ? u!.prompt_tokens! + u!.completion_tokens! : 0;
        const uFresh = uValid && uTotal >= kTotal;
        const cFresh = cValid && (!polling || cTotal >= kTotal);
        const tokSrc =
            uFresh && (!cFresh || uTotal >= cTotal)
                ? u
                : cFresh
                  ? c
                  : undefined;
        const promptTokens = tokSrc?.prompt_tokens;
        const completionTokens = tokSrc?.completion_tokens;
        const cachedTokens = tokSrc?.cached_tokens;
        const hasBreakdown = tokSrc != null;
        return {
            done: primary?.done ?? fallback?.done ?? 0,
            total: primary?.total ?? fallback?.total ?? 0,
            cached: primary?.cached ?? fallback?.cached ?? 0,
            failed: primary?.failed ?? fallback?.failed ?? 0,
            tokens: c?.tokens ?? k?.tokens ?? 0,
            promptTokens,
            completionTokens,
            cachedTokens,
            hasBreakdown,
        };
    });
    const elapsed = () => {
        const ca = props.task?.created_at;
        return ca ? Math.max(0, now() / 1000 - ca) : 0;
    };

    const stageStart = () => {
        const mark = props.live?.stages.at(-1);
        return mark?.stage === props.task?.status ? mark?.at : undefined;
    };
    // 首批结果只建立基线，排除抽词、缓存和恢复任务的存量。
    // 只在计数变化时采样，避免把等待时间外推到所有剩余块。
    const sample = createMemo<TranslationSample | null>((prev) => {
        const task = props.task;
        const { done, total, cached } = progStats();
        if (task?.status !== "translating" || (total > 0 && done >= total))
            return null;
        const id = task.task_id;
        const count = Math.max(0, done - cached);
        const at = Date.now() / 1000;
        if (prev?.id === id && total === prev.total) {
            if (count === prev.count) return prev;
            if (
                prev.count > 0 &&
                count > prev.count &&
                at - prev.at < QUIET_SECONDS
            )
                return { ...prev, count, at };
        }
        return { id, total, count, at, startCount: count, startAt: at };
    }, null);
    const quietSeconds = () => {
        const last = sample();
        if (!last) return 0;
        return now() / 1000 - Math.max(last.at, stageStart() ?? 0);
    };
    const etaSec = () => {
        const last = sample();
        if (!last || quietSeconds() >= QUIET_SECONDS) return null;
        const delta = last.count - last.startCount;
        const seconds = last.at - last.startAt;
        if (last.total <= 0 || delta < 2 || seconds < 5) return null;
        return (seconds * (last.total - progStats().done)) / delta;
    };
    const etaText = () => {
        const s = etaSec();
        if (s == null) return "";
        return s < 60
            ? t.progress.etaUnder1
            : t.progress.etaMin.replace("{n}", String(Math.ceil(s / 60)));
    };

    let logPre: HTMLPreElement | undefined;
    let logDrawer: HTMLDetailsElement | undefined;
    let tpDetails: HTMLDetailsElement | undefined;
    // 棋盘格失败格点击 → 日志命中行号（null=无命中/未跳转）
    const [logHit, setLogHit] = createSignal<number | null>(null);
    const scrollLog = () => {
        if (logHit() !== null) return; // 命中定位在位——不抢滚回底部
        if (logDrawer?.open && logPre) logPre.scrollTop = logPre.scrollHeight;
    };
    // 新日志落地后贴底（For 渲染先于 effect，scrollHeight 已是新值）
    createEffect(() => {
        void props.live?.logs.length;
        scrollLog();
    });
    // 命中行越出日志面（resetLive 清空/截断）→ 释放 autoscroll
    createEffect(() => {
        const i = logHit();
        if (i != null && i >= (props.live?.logs.length ?? 0)) setLogHit(null);
    });
    // 用户手动滚回底部 → 命中使命完成，恢复贴底跟随（直挂 JSX onScroll，避开非响应式 let ref 死监听）
    const onLogScroll = (e: Event) => {
        const el = e.currentTarget as HTMLPreElement;
        if (
            logHit() !== null &&
            el.scrollTop + el.clientHeight >= el.scrollHeight - 4
        ) {
            setLogHit(null);
        }
    };
    createEffect(() => {
        const i = logHit();
        if (i == null) return;
        // pre 的子元素即 For 产的 .log-line 序列——children[i] 直取，
        // 不用 qSA 整表物化
        (logPre?.children[i] as HTMLElement | undefined)?.scrollIntoView({
            block: "center",
        });
    });

    /** 失败格点击：开抽屉 + 匹配 seq/错误码行高亮定位；无匹配只开抽屉 */
    const jumpLog = (seq: number) => {
        const code = props.live?.chunkItems[seq]?.error_code;
        const needles = [
            `seq=${seq}`,
            `seq:${seq}`,
            `seq ${seq}`,
            `chunk ${seq}`,
            `chunk #${seq}`,
            `#${seq}`,
        ];
        if (code) needles.push(code);
        // 边界匹配：needle 尾部是数字——后随数字即他人 seq（"seq=1" 不得
        // 命中 "seq=12"/"seq=100"）
        const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const re = new RegExp(`(?:${needles.map(esc).join("|")})(?!\\d)`);
        const lines = props.live?.logs ?? [];
        const hit = lines.findIndex((l) => re.test(l.line));
        setLogHit(hit >= 0 ? hit : null);
        // 日志抽屉收在「运行细节」组内——跳转须连父组一起展开
        if (tpDetails) tpDetails.open = true;
        if (logDrawer) logDrawer.open = true;
    };

    /** 「运行细节」组出场闸——时间线/fixloop/logfix/警告/日志任一在场即给 */
    const hasDetails = () =>
        (props.live?.stages.length ?? 0) > 0 ||
        props.live?.fixloop != null ||
        props.live?.logfix != null ||
        (props.live?.warnings.length ?? 0) > 0 ||
        (props.live?.logs.length ?? 0) > 0;

    // transport 四态徽标（connecting/polling 由 fe-live 侧 transport 契约扩展；
    // live 正常不显示）。宽转 string——契约字段落地前后都能编
    const transportText = () => {
        switch (props.live?.transport as string | undefined) {
            case "connecting":
                return t.progress.connecting;
            case "polling":
                return t.progress.polling;
            case "closed":
                return t.progress.closed;
            default:
                return t.progress.reconnecting;
        }
    };

    return (
        <main class="task-progress">
            <h1 class="tp-title">{props.title}</h1>
            <Show
                when={props.live?.transport && props.live!.transport !== "live"}
            >
                <p
                    class={`transport-badge ${props.live!.transport}`}
                    role="status"
                >
                    {transportText()}
                </p>
            </Show>
            <Show
                when={
                    props.task?.status === "queued" &&
                    props.task.queue_position != null
                }
            >
                <p class="queue-badge" role="status">
                    {t.progress.queuePos.replace(
                        "{n}",
                        String(props.task!.queue_position),
                    )}
                </p>
            </Show>
            <ol class="stage-stepper">
                <For each={STAGES}>
                    {(s) => {
                        const cur = () =>
                            props.task?.stage ?? props.task?.status;
                        const idx = () => STAGES.indexOf(cur() as TaskStage);
                        return (
                            <li
                                classList={{
                                    done: STAGES.indexOf(s) < idx(),
                                    on: cur() === s,
                                }}
                            >
                                {t.status[s] ?? s}
                            </li>
                        );
                    }}
                </For>
            </ol>
            <div
                class="tp-bar"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(props.task?.progress ?? 0)}
                aria-label={t.progress.chunks}
            >
                <i style={{ width: `${props.task?.progress ?? 0}%` }} />
            </div>
            <Show when={props.task?.message}>
                <p class="muted">
                    {props.task!.message}
                    {stageStart() != null &&
                        ` · ${fmtElapsed(now() / 1000 - stageStart()!)}`}
                </p>
            </Show>
            <Show
                when={
                    quietSeconds() >= QUIET_SECONDS &&
                    !(props.task?.message ?? "").includes("提取全文术语")
                }
            >
                <p class="muted">
                    {t.progress.waiting.replace(
                        "{time}",
                        fmtElapsed(quietSeconds()),
                    )}
                </p>
            </Show>
            <Show when={etaSec() != null}>
                <p class="tp-eta muted">{etaText()}</p>
            </Show>
            <dl class="stat-strip">
                <div class="stat">
                    <dt>{t.progress.doneChunks}</dt>
                    <dd class="stat-num">
                        {progStats().done}/{progStats().total}
                    </dd>
                </div>
                <Show when={progStats().cached > 0}>
                    <div class="stat">
                        <dt>{t.progress.cached}</dt>
                        <dd class="stat-num">{progStats().cached}</dd>
                    </div>
                </Show>
                <div class="stat">
                    <dt>{t.progress.failed}</dt>
                    <dd class="stat-num">{progStats().failed}</dd>
                </div>
                <Show
                    when={progStats().hasBreakdown}
                    fallback={
                        <div class="stat">
                            <dt>{t.progress.tokens}</dt>
                            <dd class="stat-num">
                                {fmtInt(progStats().tokens)}
                            </dd>
                        </div>
                    }
                >
                    <div class="stat">
                        <dt>{t.progress.tokensIo}</dt>
                        <dd
                            class="stat-num"
                            title={fmt(t.progress.tokensIoTitle, {
                                in: fmtInt(progStats().promptTokens!),
                                out: fmtInt(progStats().completionTokens!),
                                total: fmtInt(
                                    progStats().promptTokens! +
                                        progStats().completionTokens!,
                                ),
                            })}
                        >
                            {fmtCompactTokens(progStats().promptTokens!)} /{" "}
                            {fmtCompactTokens(progStats().completionTokens!)}
                        </dd>
                    </div>
                </Show>
                <Show
                    when={
                        progStats().hasBreakdown &&
                        (progStats().promptTokens ?? 0) > 0
                    }
                >
                    <div class="stat">
                        <dt>{t.progress.promptCache}</dt>
                        <dd
                            class="stat-num"
                            title={fmt(t.progress.promptCacheTitle, {
                                cached: fmtInt(progStats().cachedTokens ?? 0),
                                prompt: fmtInt(progStats().promptTokens!),
                            })}
                        >
                            {fmtCachePct(
                                (progStats().cachedTokens ?? 0) /
                                    progStats().promptTokens!,
                                0,
                            )}
                        </dd>
                    </div>
                </Show>
                <div class="stat">
                    <dt>{t.progress.elapsed}</dt>
                    <dd class="stat-num">{fmtElapsed(elapsed())}</dd>
                </div>
            </dl>
            <Show when={props.live?.chunk && progStats().total > 0}>
                <div class="tp-grid-block">
                    <div class="tp-grid-legend" aria-hidden="true">
                        <span>
                            <i class="lg-dot cell-ok" />
                            {t.progress.doneChunks}
                        </span>
                        <span>
                            <i class="lg-dot cell-fallback" />
                            {t.progress.logfixFallback}
                        </span>
                        <span>
                            <i class="lg-dot cell-failed" />
                            {t.progress.failed}
                        </span>
                    </div>
                    <ProgressGrid
                        total={progStats().total}
                        done={progStats().done}
                        cached={progStats().cached}
                        failed={progStats().failed}
                        items={props.live?.chunkItems ?? []}
                        hideMeta
                        onCellClick={jumpLog}
                    />
                </div>
            </Show>
            <Show when={props.live?.error}>
                {(e) => (
                    <p class="form-error">
                        [{e().code}] {e().message}
                    </p>
                )}
            </Show>
            {/* 运行细节：次级观测件收进折叠组（阶段时间线 + fixloop + logfix +
                警告 + 日志抽屉）——主区只留态势件；失败格跳转会连本组一起展开 */}
            <Show when={hasDetails()}>
                <details class="tp-details" ref={(el) => (tpDetails = el)}>
                    <summary>
                        {t.progress.details}
                        <Show when={(props.live?.warnings.length ?? 0) > 0}>
                            <span class="tp-details-warn-badge">
                                {props.live!.warnings.length}
                            </span>
                        </Show>
                    </summary>
                    <Show when={(props.live?.stages.length ?? 0) > 0}>
                        <ol class="stage-timeline">
                            <For each={props.live!.stages}>
                                {(e, i) => {
                                    // 相邻事件 .at 相减得段耗时；末段随秒表走
                                    // live elapsed
                                    const dur = () => {
                                        const ss = props.live?.stages ?? [];
                                        const nxt = ss[i() + 1];
                                        const end = nxt ? nxt.at : now() / 1000;
                                        return Math.max(0, end - e.at);
                                    };
                                    return (
                                        <li>
                                            <time class="tl-time">
                                                {fmtClock(e.at)}
                                            </time>
                                            <span class="tl-stage">
                                                {t.status[e.stage] ?? e.stage}
                                            </span>
                                            <span class="tl-dur muted">
                                                {fmtElapsed(dur())}
                                            </span>
                                            <Show when={e.message}>
                                                <span class="tl-msg muted">
                                                    {e.message}
                                                </span>
                                            </Show>
                                        </li>
                                    );
                                }}
                            </For>
                        </ol>
                    </Show>
                    {/* fixloop 修复循环：compiling 段帧起即见——逐轮增量 +
                        done 后 verdict 徽标 + floor_restored 提示（终态面板
                        复看同一 live 面） */}
                    <Show when={props.live?.fixloop}>
                        {(f) => (
                            <section
                                class="fx-panel"
                                aria-label={t.progress.fixloop}
                            >
                                <p class="fx-title muted">
                                    {t.progress.fixloop}
                                    <Show when={!f().done}>
                                        <span
                                            class="fx-spin"
                                            aria-hidden="true"
                                        />
                                        {t.progress.fxRunning}
                                    </Show>
                                </p>
                                <ol class="fx-rounds">
                                    <For each={f().rounds}>
                                        {(r) => (
                                            <li>
                                                {t.progress.fxRound.replace(
                                                    "{n}",
                                                    String(r.round),
                                                )}
                                                {r.n_errors != null &&
                                                    ` · ${t.progress.fxErrors.replace("{n}", String(r.n_errors))}`}
                                                {r.category != null &&
                                                    ` · ${r.category}`}
                                                {r.sec != null &&
                                                    ` · ${r.sec.toFixed(1)}s`}
                                                {r.died === true &&
                                                    ` · ${t.progress.fxDied}`}
                                            </li>
                                        )}
                                    </For>
                                </ol>
                                <Show when={f().done}>
                                    <p class="fx-verdict">
                                        <span class="fx-badge">
                                            {f().verdict ?? "—"}
                                        </span>
                                        <Show when={f().floor_restored}>
                                            <span class="fx-floor muted">
                                                {t.progress.fxFloor}
                                            </span>
                                        </Show>
                                    </p>
                                </Show>
                            </section>
                        )}
                    </Show>
                    {/* logfix 校验重译：start/progress 帧 → 进行态行；done 帧 →
                        统计行 */}
                    <Show when={props.live?.logfix}>
                        {(l) => (
                            <section
                                class="fx-panel"
                                aria-label={t.progress.logfix}
                            >
                                <p class="fx-title muted">
                                    {t.progress.logfix}
                                    <Show when={l().phase !== "done"}>
                                        <span
                                            class="fx-spin"
                                            aria-hidden="true"
                                        />
                                    </Show>
                                </p>
                                <Show
                                    when={l().phase === "done"}
                                    fallback={
                                        <p class="fx-note muted">
                                            {l().message ??
                                                t.progress.logfixRunning}
                                        </p>
                                    }
                                >
                                    <p class="fx-note muted">
                                        {t.progress.logfixErrors}{" "}
                                        {l().errors ?? 0} ·{" "}
                                        {t.progress.logfixRetranslated}{" "}
                                        {l().retranslated ?? 0} ·{" "}
                                        {t.progress.logfixFallback}{" "}
                                        {l().fallback ?? 0}
                                    </p>
                                </Show>
                            </section>
                        )}
                    </Show>
                    <Show when={(props.live?.warnings.length ?? 0) > 0}>
                        <p class="warn-title muted">{t.progress.warnings}</p>
                        <ul class="warn-list">
                            <For each={props.live!.warnings}>
                                {(w) => {
                                    const parsed = parseWarningTag(w.message);
                                    const code = w.code || parsed.code;
                                    const body = w.code
                                        ? w.message
                                        : parsed.body;
                                    return (
                                        <li>
                                            <Show when={code}>
                                                {(c) => (
                                                    <span class="warn-code">
                                                        {c()}
                                                    </span>
                                                )}
                                            </Show>
                                            <span>{body}</span>
                                        </li>
                                    );
                                }}
                            </For>
                        </ul>
                    </Show>
                    <Show when={(props.live?.logs.length ?? 0) > 0}>
                        <details
                            class="log-drawer"
                            ref={(el) => (logDrawer = el)}
                            onToggle={scrollLog}
                        >
                            <summary>{t.progress.log}</summary>
                            <pre
                                ref={(el) => (logPre = el)}
                                onScroll={onLogScroll}
                            >
                                <For each={props.live?.logs ?? []}>
                                    {(l, i) => (
                                        <span
                                            class="log-line"
                                            classList={{
                                                hit: i() === logHit(),
                                            }}
                                        >
                                            {l.line + "\n"}
                                        </span>
                                    )}
                                </For>
                            </pre>
                        </details>
                    </Show>
                </details>
            </Show>
            <div class="tp-actions">
                <button
                    type="button"
                    class="btn-ghost"
                    onClick={() => setCancelOpen(true)}
                >
                    {t.reader.cancel}
                </button>
            </div>
            <ConfirmDialog
                open={cancelOpen()}
                title={t.home.cancelTitle}
                description={t.progress.cancelConfirm}
                confirmLabel={t.home.cancelTask}
                danger={true}
                onCancel={() => setCancelOpen(false)}
                onConfirm={() => {
                    setCancelOpen(false);
                    props.onCancel();
                }}
            />
        </main>
    );
}
