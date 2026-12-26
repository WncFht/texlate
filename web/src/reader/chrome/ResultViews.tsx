// ResultViews —— 合并终态面板主体（ResultBody）+ 分享打包视图（ShareBlock）+
// 快捷键帮助浮层（HelpOverlay）。纯展示 JSX 件；retry/htmlFallback/sharePack 状态工厂归 readerStore。

import { createEffect, createSignal, For, Show, type JSX } from "solid-js";
import type { SharePackResponse, TaskSnapshot } from "../../api/client";
import type { ResultStats } from "../../taskStats";
import { fmtElapsed } from "../logic/paneUtils";
import type { RetryError, ShareError } from "../state/readerStore";
import { t } from "../../i18n";

export type { RetryError, ShareError };

export function ShareBlock(props: {
    when: boolean;
    busy: boolean;
    result: SharePackResponse | null;
    error: ShareError | null;
    onPack(): void;
}) {
    const [copied, setCopied] = createSignal(false);
    const copyKey = async () => {
        const key = props.result?.share_key;
        if (!key || !navigator.clipboard) return;
        try {
            await navigator.clipboard.writeText(key);
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
        } catch {
            /* ignore */
        }
    };
    return (
        <Show when={props.when}>
            <span class="share-pack">
                <Show
                    when={!props.result}
                    fallback={
                        <span class="share-ok">
                            {t.reader.shareOk}
                            <code class="share-key">
                                {props.result!.share_key}
                            </code>
                            <button
                                type="button"
                                class="tb-btn share-copy"
                                title={t.reader.shareCopy}
                                onClick={() => void copyKey()}
                            >
                                {copied() ? t.reader.copied : t.reader.copy}
                            </button>
                            <span class="muted">{t.reader.shareOkHint}</span>
                        </span>
                    }
                >
                    <button
                        type="button"
                        class="tb-btn share-btn"
                        disabled={props.busy}
                        title={t.reader.shareBtnTip}
                        onClick={() => props.onPack()}
                    >
                        {props.busy ? t.reader.shareBusy : t.reader.shareBtn}
                    </button>
                </Show>
                <Show when={props.error}>
                    {(e) => (
                        <span class="form-error share-err">
                            [{e().code ?? "share_pack"}] {e().message}
                        </span>
                    )}
                </Show>
            </span>
        </Show>
    );
}

// ------------------------------------------------------------------ 终态面板主体

export const RESULT_TEXT: Record<string, string> = {
    fault: t.reader.resultFault,
    partial: t.reader.resultPartial,
    cancelled: t.reader.resultCancelled,
    interrupted: t.reader.resultInterrupted,
    needs_auth: t.reader.resultNeedsAuth,
    done: t.reader.resultDone,
};

const STAGE_LABEL: Record<string, string> = {
    fetch: t.status.fetching,
    parse: t.status.parsing,
    translate: t.status.translating,
    compile: t.status.compiling,
};

export function ResultBody(props: {
    st: string;
    task: TaskSnapshot | null;
    retryError: RetryError | null;
    retrying: boolean;
    authKey: string;
    onAuthKey(v: string): void;
    onRetry(): void;
    canTryHtml: boolean;
    htmlBusy: boolean;
    htmlErr: string;
    onTryHtml(): void;
    stats: ResultStats | null;
    grid?: JSX.Element;
    share?: JSX.Element;
}) {
    const mockWarn = () =>
        (props.task?.warnings ?? []).some((w) => w.includes("mock_translator"));
    return (
        <>
            <h2 class="rp-status">
                {RESULT_TEXT[props.st] ?? t.status[props.st] ?? props.st}
            </h2>
            <Show when={props.task?.error}>
                {(e) => (
                    <p class="form-error">
                        [{e().code}] {e().message}
                        {e().retryable ? t.reader.retryable : ""}
                    </p>
                )}
            </Show>
            <Show when={props.retryError}>
                {(e) => (
                    <p class="form-error" role="alert">
                        [{e().code ?? "retry"}] {e().message}
                        <Show
                            when={
                                e().status === 401 ||
                                e().code === "auth_required"
                            }
                        >
                            {" "}
                            {t.reader.retryHintAuth}
                        </Show>
                    </p>
                )}
            </Show>
            <Show when={(props.task?.warnings?.length ?? 0) > 0}>
                <ul class="warn-list">
                    <For each={props.task!.warnings}>{(w) => <li>{w}</li>}</For>
                </ul>
            </Show>
            <Show when={props.stats}>
                {(s) => (
                    <dl class="stat-strip">
                        <Show when={s().tokens != null}>
                            <div class="stat">
                                <dt>{t.reader.statsTokens}</dt>
                                <dd class="stat-num">{s().tokens}</dd>
                            </div>
                        </Show>
                        <Show when={s().prompt != null}>
                            <div class="stat">
                                <dt>{t.reader.statsPrompt}</dt>
                                <dd class="stat-num">{s().prompt}</dd>
                            </div>
                        </Show>
                        <Show when={s().completion != null}>
                            <div class="stat">
                                <dt>{t.reader.statsCompletion}</dt>
                                <dd class="stat-num">{s().completion}</dd>
                            </div>
                        </Show>
                        <Show when={s().cached != null}>
                            <div class="stat">
                                <dt>{t.reader.statsCached}</dt>
                                <dd class="stat-num">{s().cached}</dd>
                            </div>
                        </Show>
                        <Show
                            when={
                                s().cacheHitRate != null &&
                                (s().prompt ?? 0) > 0
                            }
                        >
                            <div class="stat">
                                <dt>{t.reader.statsCacheHitRate}</dt>
                                <dd class="stat-num">
                                    {`${((s().cacheHitRate ?? 0) * 100).toFixed(1)}%`}
                                </dd>
                            </div>
                        </Show>
                        <Show when={(s().reasoning ?? 0) > 0}>
                            <div class="stat">
                                <dt>{t.reader.statsReasoning}</dt>
                                <dd class="stat-num">{s().reasoning}</dd>
                            </div>
                        </Show>
                        <Show when={(s().truncated ?? 0) > 0}>
                            <div class="stat">
                                <dt>{t.reader.statsTruncated}</dt>
                                <dd class="stat-num">
                                    <span class="fx-badge">
                                        {s().truncated}
                                    </span>
                                </dd>
                            </div>
                        </Show>
                        <Show when={s().calls != null}>
                            <div class="stat">
                                <dt>{t.reader.statsCalls}</dt>
                                <dd class="stat-num">{s().calls}</dd>
                            </div>
                        </Show>
                        <Show when={s().latency != null}>
                            <div class="stat">
                                <dt>{t.reader.statsLatency}</dt>
                                <dd class="stat-num">
                                    {fmtElapsed(s().latency ?? 0)}
                                </dd>
                            </div>
                        </Show>
                        <Show when={s().seconds != null}>
                            <div class="stat">
                                <dt>{t.reader.statsSeconds}</dt>
                                <dd class="stat-num">
                                    {fmtElapsed(s().seconds ?? 0)}
                                </dd>
                            </div>
                        </Show>
                        <Show when={s().failed != null}>
                            <div class="stat">
                                <dt>{t.reader.statsFailed}</dt>
                                <dd class="stat-num">{s().failed}</dd>
                            </div>
                        </Show>
                    </dl>
                )}
            </Show>
            <Show when={props.stats?.stageSeconds}>
                {(ss) => (
                    <p class="stage-secs muted">
                        <span class="ss-label">{t.reader.statsStage}</span>
                        <For each={Object.entries(ss())}>
                            {([k, v]) => (
                                <span class="ss-item">
                                    {STAGE_LABEL[k] ?? k} {fmtElapsed(v)}
                                </span>
                            )}
                        </For>
                    </p>
                )}
            </Show>
            <Show when={props.stats?.fixloop}>
                {(v) => (
                    <p class="stage-secs muted">
                        <span class="ss-label">{t.reader.statsFixloop}</span>
                        <span class="fx-badge">{v()}</span>
                    </p>
                )}
            </Show>
            <Show when={props.stats?.logfix}>
                {(l) => (
                    <p class="stage-secs muted">
                        <span class="ss-label">{t.reader.statsLogfix}</span>
                        <Show when={l().enabled === false}>
                            <span class="ss-item">
                                {t.reader.statsLogfixOff}
                            </span>
                        </Show>
                        <Show when={l().enabled !== false}>
                            <span class="ss-item">
                                {t.progress.logfixErrors} {l().errors ?? 0}
                            </span>
                            <span class="ss-item">
                                {t.progress.logfixRetranslated}{" "}
                                {l().retranslated ?? 0}
                            </span>
                            <span class="ss-item">
                                {t.progress.logfixFallback} {l().fallback ?? 0}
                            </span>
                        </Show>
                    </p>
                )}
            </Show>
            {props.grid}
            <div class="rp-actions">
                <Show
                    when={
                        props.st === "needs_auth" ||
                        (props.st === "done" && mockWarn())
                    }
                >
                    <input
                        type="password"
                        class="auth-key-input"
                        placeholder={t.reader.authKeyPlaceholder}
                        aria-label={t.reader.authKeyPlaceholder}
                        value={props.authKey}
                        disabled={props.retrying}
                        onInput={(e) => props.onAuthKey(e.currentTarget.value)}
                    />
                </Show>
                <Show when={props.st !== "done" || mockWarn()}>
                    <button
                        type="button"
                        class="tb-btn"
                        disabled={props.retrying}
                        onClick={() => props.onRetry()}
                    >
                        {props.retrying ? t.reader.retrying : t.reader.retry}
                    </button>
                </Show>
                <Show when={props.st === "done" && mockWarn()}>
                    <span class="muted">{t.reader.mockNotice}</span>
                </Show>
                <Show when={props.canTryHtml}>
                    <button
                        type="button"
                        class="tb-btn"
                        disabled={props.htmlBusy}
                        title={t.reader.tryHtmlHint}
                        onClick={() => props.onTryHtml()}
                    >
                        {props.htmlBusy ? t.reader.retrying : t.reader.tryHtml}
                    </button>
                </Show>
                <Show when={props.htmlErr}>
                    {(m) => (
                        <p class="form-error" role="alert">
                            {m()}
                        </p>
                    )}
                </Show>
                <Show
                    when={
                        props.st === "needs_auth" &&
                        !(
                            props.retryError?.status === 401 ||
                            props.retryError?.code === "auth_required"
                        )
                    }
                >
                    <span class="muted">{t.reader.retryHintAuth}</span>
                </Show>
                {props.share}
            </div>
        </>
    );
}

// ------------------------------------------------------------------ 快捷键帮助浮层

export function HelpOverlay(props: {
    open(): boolean;
    onClose(): void;
}) {
    const HELP_ITEMS: [string, string][] = [
        ["1 / 2 / 3", t.reader.helpModes],
        ["4", t.reader.helpGuide],
        ["S", t.reader.helpSync],
        ["[ / ]", t.reader.helpPages],
        ["Ctrl+F", t.reader.helpFind],
        ["Backspace", t.reader.helpNavBack],
        ["Alt+←/→", t.reader.helpNavHist],
        ["⌘+Click / Ctrl+Click", t.reader.helpInspect],
        ["V", t.reader.helpCursor],
        ["?", t.reader.helpHelp],
    ];

    let helpCard!: HTMLDivElement;
    createEffect(() => {
        if (props.open()) queueMicrotask(() => helpCard?.focus());
    });
    const onHelpKey = (e: KeyboardEvent) => {
        if (e.key === "Tab") e.preventDefault();
    };

    return (
        <div
            class="kbd-help"
            role="dialog"
            aria-modal="true"
            aria-label={t.reader.helpTitle}
            onClick={() => props.onClose()}
            onKeyDown={onHelpKey}
        >
            <div
                class="kbd-help-card"
                ref={(el) => (helpCard = el)}
                tabIndex={-1}
                onClick={(e) => e.stopPropagation()}
            >
                <h2 class="rp-status">{t.reader.helpTitle}</h2>
                <dl class="kbd-help-list">
                    <For each={HELP_ITEMS}>
                        {([k, d]) => (
                            <div class="kbd-help-row">
                                <dt>
                                    <kbd>{k}</kbd>
                                </dt>
                                <dd>{d}</dd>
                            </div>
                        )}
                    </For>
                </dl>
            </div>
        </div>
    );
}
