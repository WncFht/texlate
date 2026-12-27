// state/terminalActions —— 终态任务编排工厂与单段重译轮询辅助（纯 TS 无 JSX，Node 环境可直测）。

import { batch, createSignal } from "solid-js";
import {
    api,
    ApiError,
    apiErrText,
    errText,
    type SharePackResponse,
    type TaskSnapshot,
    type TaskStatus,
} from "../../api/client";
import { hrefOf, navigate } from "../../router";
import { taskStore } from "../../stores/tasks";
import { parenText, t } from "../../i18n";

export interface RetryError {
    status: number;
    code?: string;
    message: string;
}

export interface ShareError {
    code?: string;
    message: string;
}

export function createTaskRetry(deps: {
    taskId(): string;
    onAccepted(status: TaskStatus): void;
}) {
    const [retrying, setRetrying] = createSignal(false);
    const [retryError, setRetryError] = createSignal<RetryError | null>(null);
    const [authKey, setAuthKey] = createSignal("");

    const run = async () => {
        if (retrying()) return;
        setRetrying(true);
        setRetryError(null);
        const taskId = deps.taskId();
        try {
            const res = await api.retry(
                taskId,
                undefined,
                authKey() ? { apiKey: authKey() } : undefined,
            );
            if (res.task_id !== taskId) {
                navigate(hrefOf({ page: "reader", taskId: res.task_id }), {
                    replace: true,
                });
                return;
            }
            batch(() => {
                taskStore.resetLive(taskId, { pin: true });
                taskStore.patch(taskId, {
                    status: res.status,
                    stage: undefined,
                    message: undefined,
                    error: null,
                    progress: 0,
                });
                deps.onAccepted(res.status);
            });
            setAuthKey("");
        } catch (e) {
            const ae = e instanceof ApiError ? e : null;
            setRetryError({
                status: ae?.status ?? 0,
                code: ae?.code,
                message: apiErrText(e),
            });
        } finally {
            setRetrying(false);
        }
    };

    return { retrying, retryError, authKey, setAuthKey, run };
}

const HTML_FALLBACK_CODES: ReadonlySet<string> = new Set([
    "arxiv_fetch",
    "no_latex_source",
]);

export function createHtmlFallback(deps: {
    task(): TaskSnapshot | null;
}) {
    const [htmlBusy, setHtmlBusy] = createSignal(false);
    const [htmlErr, setHtmlErr] = createSignal("");

    const can = () => {
        const s = deps.task();
        return (
            s?.kind === "arxiv" &&
            !!s.arxiv_id &&
            HTML_FALLBACK_CODES.has(s.error?.code ?? "")
        );
    };

    const run = async () => {
        const s = deps.task();
        if (!s?.arxiv_id || htmlBusy()) return;
        setHtmlBusy(true);
        setHtmlErr("");
        try {
            const options: Record<string, unknown> = { ...(s.options ?? {}) };
            delete options.idempotency_key;
            options.source = "html";
            const res = await api.translate(s.arxiv_id, {
                model: s.model,
                target_lang: s.target_lang,
                glossary: s.glossary,
                options,
            });
            navigate(hrefOf({ page: "reader", taskId: res.task_id }), {
                replace: true,
            });
        } catch (e) {
            setHtmlErr(apiErrText(e));
        } finally {
            setHtmlBusy(false);
        }
    };

    return { htmlBusy, htmlErr, can, run };
}

const SHARE_ERR_TEXT: Record<string, string> = {
    share_pack_rejected: t.reader.shareErrRejected,
    share_pack_artifacts: t.reader.shareErrArtifacts,
    share_pack_failed: t.reader.shareErrFailed,
};

const shareErrText = (ae: ApiError | null, e: unknown) => {
    const detail = ae?.detail ?? errText(e);
    const mapped =
        ae?.status === 409
            ? t.reader.shareErrState
            : SHARE_ERR_TEXT[ae?.code ?? ""];
    return mapped ? (detail ? parenText(mapped, detail) : mapped) : detail;
};

export function createSharePack(taskId: () => string) {
    const [busy, setBusy] = createSignal(false);
    const [result, setResult] = createSignal<SharePackResponse | null>(null);
    const [error, setError] = createSignal<ShareError | null>(null);

    const pack = async () => {
        if (busy() || result()) return;
        setBusy(true);
        setError(null);
        try {
            setResult(await api.sharePack(taskId()));
        } catch (e) {
            const ae = e instanceof ApiError ? e : null;
            setError({ code: ae?.code, message: shareErrText(ae, e) });
        } finally {
            setBusy(false);
        }
    };

    const reset = () => {
        setResult(null);
        setError(null);
    };

    return { busy, result, error, pack, reset };
}

export interface RetxRow {
    zh?: string;
    status?: string;
}

/** 单段重译公共轮询原语：先 POST retranslateChunk，再按周期拉取直到译文或状态变化。 */
export async function pollChunkRetranslate(opts: {
    taskId: string;
    seq: number;
    prevZh: string;
    prevStatus?: string;
    pollMs: number;
    maxPolls: number;
    alive(): boolean;
    fetchRow(): Promise<RetxRow | undefined>;
}): Promise<RetxRow | null> {
    await api.retranslateChunk(opts.taskId, opts.seq);
    for (let i = 0; i < opts.maxPolls && opts.alive(); i++) {
        await new Promise((r) => window.setTimeout(r, opts.pollMs));
        if (!opts.alive()) return null;
        const row = await opts.fetchRow().catch(() => undefined);
        if (!row) continue;
        const changed =
            (row.zh ?? "") !== opts.prevZh ||
            (row.status === "ok" && opts.prevStatus !== "ok");
        if (changed) return row;
    }
    return null;
}
