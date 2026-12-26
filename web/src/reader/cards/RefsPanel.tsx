// RefsPanel + RefTaskChip —— 文献表抽屉面板与文献翻译五态钮。
// 样式全部收进 styles/cite.css（零内联样式），文案直读 t.cite.* / t.citeTran.*，
// Esc 塌层经 onRegisterDismiss 接入单一 EscStack（零独立 document keydown 监听）。

import { createSignal, For, onCleanup, onMount, Show } from "solid-js";
import { api, apiErrText, type TaskSnapshot } from "../../api/client";
import { taskStore } from "../../stores/tasks";
import type { TaskLive } from "../../stores/liveFrames";
import { toast } from "../../stores/toastStore";
import {
    estimateEta,
    fmtEta,
    REF_WARN_BIG,
    refViewOf,
    type CiteTranslate,
    type PreflightBuckets,
    type RefItem,
    type RefView,
} from "../cite/citeTranslate";
import type { BibEntry, RefMeta } from "../cite/citations";
import Link from "../../components/Link";
import { navigate, readerHrefWithFrom } from "../../router";
import { fmt, t } from "../../i18n";

// ================================================================ RefTaskChip

export interface RefTaskChipProps {
    arxivId: string;
    task?(): TaskSnapshot | undefined;
    live?(): TaskLive | undefined;
    onTranslate?(): void | Promise<unknown>;
    onAuth?(taskId: string): void;
    retry?(taskId: string): void | Promise<unknown>;
}

export function RefTaskChip(props: RefTaskChipProps) {
    const [busy, setBusy] = createSignal(false);

    const row = () => props.task?.() ?? taskStore.taskByArxiv(props.arxivId);
    const liveOf = (r: TaskSnapshot | undefined) =>
        r ? taskStore.live(r.task_id) : undefined;
    const view = (): RefView =>
        refViewOf(row(), props.live?.() ?? liveOf(row()));

    const retryDefault = async (taskId: string) => {
        try {
            const res = await api.retry(taskId);
            taskStore.resetLive(taskId, { pin: false });
            taskStore.patch(taskId, {
                status: res.status,
                stage: undefined,
                message: undefined,
                error: null,
                progress: 0,
            });
        } catch (e) {
            toast.err(apiErrText(e));
        }
    };

    const onClick = () => {
        const v = view();
        if (v.phase === "idle") {
            if (!props.onTranslate || busy()) return;
            setBusy(true);
            void Promise.resolve(props.onTranslate()).finally(() =>
                setBusy(false),
            );
        } else if (v.phase === "failed" && v.taskId) {
            if (busy()) return;
            setBusy(true);
            void Promise.resolve(
                (props.retry ?? retryDefault)(v.taskId),
            ).finally(() => setBusy(false));
        } else if (v.phase === "needsAuth" && v.taskId) {
            (props.onAuth ?? ((id) => navigate(readerHrefWithFrom(id))))(
                v.taskId,
            );
        }
    };

    const label = (): string => {
        const v = view();
        switch (v.phase) {
            case "queued":
                return t.cite.queued;
            case "running":
                return v.stage === "compiling"
                    ? t.citeTran.compiling
                    : t.cite.translating;
            case "done":
                return t.cite.openZh;
            case "failed":
                return `↻ ${t.cite.retryRef}`;
            case "needsAuth":
                return t.citeTran.authKeyCta;
            default:
                return t.cite.translate;
        }
    };

    return (
        <Show
            when={view().phase !== "idle" || props.onTranslate}
            fallback={null}
        >
            <Show
                when={view().phase === "done" && view().taskId}
                fallback={
                    <button
                        type="button"
                        class="ref-task-chip"
                        classList={{
                            [`is-${view().phase}`]: true,
                            busy: busy(),
                        }}
                        disabled={
                            busy() ||
                            view().phase === "queued" ||
                            view().phase === "running"
                        }
                        title={
                            view().phase === "running"
                                ? `${view().pct}%`
                                : undefined
                        }
                        onClick={onClick}
                    >
                        {label()}
                        <Show when={view().phase === "queued"}>…</Show>
                    </button>
                }
            >
                <Link
                    class="ref-task-chip is-done"
                    to={readerHrefWithFrom(view().taskId ?? "")}
                >
                    {label()}
                    <Show when={view().failedChunks > 0}>
                        <span class="ref-chip-badge">
                            {fmt(t.citeTran.failedChunks, {
                                n: view().failedChunks,
                            })}
                        </span>
                    </Show>
                </Link>
            </Show>
        </Show>
    );
}

// ================================================================ RefsPanel

interface Props {
    entries: BibEntry[];
    meta?(key: string): RefMeta | undefined;
    ct: CiteTranslate;
    onClose(): void;
    /** 向宿主 EscStack 暴露单层塌陷回调：confirm → authBox → close */
    dismissRef?(fn: (() => void) | null): void;
}

const entryArxiv = (e: BibEntry, meta: Props["meta"]): string | undefined =>
    e.arxivId ?? meta?.(e.key)?.arxivId;

export default function RefsPanel(props: Props) {
    const [confirm, setConfirm] = createSignal<PreflightBuckets | null>(null);
    const [busy, setBusy] = createSignal<"preflight" | "submit" | null>(null);
    const [authBox, setAuthBox] = createSignal<{
        key: string;
        run: (apiKey: string) => Promise<unknown>;
    } | null>(null);
    const [authBusy, setAuthBusy] = createSignal(false);
    let panelEl!: HTMLDivElement;

    const dismissOne = () => {
        if (confirm()) setConfirm(null);
        else if (authBox()) setAuthBox(null);
        else props.onClose();
    };

    onMount(() => {
        props.ct.setAuthHost((retry) => setAuthBox({ key: "", run: retry }));
        props.dismissRef?.(dismissOne);
        queueMicrotask(() => panelEl?.focus());
    });
    onCleanup(() => {
        props.ct.setAuthHost(undefined);
        props.dismissRef?.(null);
    });

    const items = (): RefItem[] =>
        props.entries.flatMap((entry) => {
            const id = entryArxiv(entry, props.meta);
            return id ? [{ arxivId: id, entry }] : [];
        });

    const rowOf = (e: BibEntry): TaskSnapshot | undefined => {
        const id = entryArxiv(e, props.meta);
        return id ? taskStore.taskByArxiv(id) : undefined;
    };

    const openConfirm = async () => {
        if (busy()) return;
        setBusy("preflight");
        try {
            setConfirm(await props.ct.preflight(items()));
        } catch (e) {
            toast.err(apiErrText(e));
        } finally {
            setBusy(null);
        }
    };

    const runBatch = async () => {
        const b = confirm();
        if (!b || busy()) return;
        setBusy("submit");
        try {
            const out = await props.ct.submitAll(b.fresh);
            for (const f of out.failed) toast.err(`${f.arxivId}: ${f.message}`);
            if (out.stoppedBy !== "auth") setConfirm(null);
        } finally {
            setBusy(null);
        }
    };

    const submitAuth = async () => {
        const a = authBox();
        if (!a || authBusy() || !a.key.trim()) return;
        setAuthBusy(true);
        try {
            await a.run(a.key.trim());
            setAuthBox(null);
            setConfirm(null);
        } catch (e) {
            toast.err(apiErrText(e));
        } finally {
            setAuthBusy(false);
        }
    };

    const rowAuth = (taskId: string) =>
        setAuthBox({
            key: "",
            run: async (apiKey) => {
                const res = await api.retry(taskId, undefined, { apiKey });
                taskStore.resetLive(taskId, { pin: false });
                taskStore.patch(taskId, {
                    status: res.status,
                    stage: undefined,
                    message: undefined,
                    error: null,
                    progress: 0,
                });
            },
        });

    const idBadge = (
        e: BibEntry,
    ): { kind: "arxiv" | "doi" | "none"; text: string } => {
        if (entryArxiv(e, props.meta)) return { kind: "arxiv", text: "arXiv" };
        if (e.doi ?? props.meta?.(e.key)?.doi)
            return { kind: "doi", text: "DOI" };
        return { kind: "none", text: t.citeTran.idNone };
    };

    const etaLine = (b: PreflightBuckets): string => {
        const { lo, hi } = estimateEta(b.counts.active + b.counts.fresh);
        return fmt(t.citeTran.waitEta, { lo: fmtEta(lo), hi: fmtEta(hi) });
    };

    return (
        <div
            ref={(el) => (panelEl = el)}
            class="refs-panel"
            role="dialog"
            aria-modal="true"
            aria-label={t.citeTran.panelTitle}
            tabIndex={-1}
        >
            <div class="refs-panel-head">
                <strong class="refs-panel-title">
                    {t.citeTran.panelTitle}
                </strong>
                <button
                    type="button"
                    class="tb-btn"
                    disabled={busy() !== null || items().length === 0}
                    onClick={() => void openConfirm()}
                >
                    {busy() === "preflight"
                        ? t.citeTran.preflightBusy
                        : busy() === "submit"
                          ? t.citeTran.submitBusy
                          : t.citeTran.translateAll}
                </button>
                <button
                    type="button"
                    class="tb-btn"
                    aria-label={t.citeTran.close}
                    onClick={() => props.onClose()}
                >
                    ×
                </button>
            </div>

            <Show when={confirm()}>
                {(b) => (
                    <div
                        class="refs-panel-box"
                        role="alertdialog"
                        aria-label={t.citeTran.confirmTitle}
                    >
                        <div class="refs-panel-box-title">
                            {t.citeTran.confirmTitle}
                        </div>
                        <div>
                            {fmt(t.citeTran.counts, {
                                total: b().counts.total,
                                n_new: b().counts.fresh,
                                n_active: b().counts.active,
                                n_done: b().counts.done,
                            })}
                        </div>
                        <Show when={b().counts.fresh + b().counts.active > 0}>
                            <div class="muted">{etaLine(b())}</div>
                        </Show>
                        <div class="muted">{t.citeTran.hint}</div>
                        <Show when={b().counts.fresh > REF_WARN_BIG}>
                            <div class="refs-panel-warn" role="alert">
                                {fmt(t.citeTran.warnBig, {
                                    n: b().counts.fresh,
                                    lo: fmtEta(
                                        estimateEta(
                                            b().counts.active +
                                                b().counts.fresh,
                                        ).lo,
                                    ),
                                    hi: fmtEta(
                                        estimateEta(
                                            b().counts.active +
                                                b().counts.fresh,
                                        ).hi,
                                    ),
                                })}
                            </div>
                        </Show>
                        <div class="refs-panel-actions">
                            <button
                                type="button"
                                class="tb-btn"
                                disabled={
                                    b().counts.fresh === 0 ||
                                    busy() === "submit"
                                }
                                onClick={() => void runBatch()}
                            >
                                {b().counts.fresh === 0
                                    ? t.citeTran.ctaAllDone
                                    : fmt(t.citeTran.cta, {
                                          n: b().counts.fresh,
                                      })}
                            </button>
                            <button
                                type="button"
                                class="tb-btn"
                                onClick={() => setConfirm(null)}
                            >
                                {t.citeTran.authCancel}
                            </button>
                        </div>
                    </div>
                )}
            </Show>

            <Show when={authBox()}>
                {(a) => (
                    <div class="refs-panel-box">
                        <div class="muted">{t.citeTran.toastAuth}</div>
                        <input
                            type="password"
                            class="tx-select refs-panel-input"
                            placeholder={t.citeTran.authPlaceholder}
                            aria-label={t.citeTran.authPlaceholder}
                            value={a().key}
                            onInput={(e) =>
                                setAuthBox({
                                    key: e.currentTarget.value,
                                    run: a().run,
                                })
                            }
                            onKeyDown={(e) => {
                                if (e.key === "Enter") {
                                    e.preventDefault();
                                    void submitAuth();
                                } else if (e.key === "Escape") {
                                    e.preventDefault();
                                    e.stopImmediatePropagation();
                                    setAuthBox(null);
                                }
                            }}
                        />
                        <div class="refs-panel-actions">
                            <button
                                type="button"
                                class="tb-btn"
                                disabled={authBusy() || !a().key.trim()}
                                onClick={() => void submitAuth()}
                            >
                                {t.citeTran.authSubmit}
                            </button>
                            <button
                                type="button"
                                class="tb-btn"
                                onClick={() => setAuthBox(null)}
                            >
                                {t.citeTran.authCancel}
                            </button>
                        </div>
                    </div>
                )}
            </Show>

            <div class="refs-panel-list">
                <For each={props.entries}>
                    {(e, i) => {
                        const aid = () => entryArxiv(e, props.meta);
                        const m = () => props.meta?.(e.key);
                        const row = () => rowOf(e);
                        const linkable = () => {
                            const r = row();
                            return r &&
                                !["fault", "cancelled", "interrupted"].includes(
                                    r.status,
                                )
                                ? r.task_id
                                : undefined;
                        };
                        const badge = () => idBadge(e);
                        return (
                            <div class="refs-row">
                                <span class="refs-row-label">
                                    {e.label || `[${e.order || i() + 1}]`}
                                </span>
                                <div class="refs-row-main">
                                    <Show
                                        when={linkable()}
                                        fallback={
                                            <div class="refs-row-text">
                                                {e.text}
                                            </div>
                                        }
                                    >
                                        {(tid) => (
                                            <Link
                                                to={readerHrefWithFrom(tid())}
                                                class="refs-row-text"
                                            >
                                                {e.text}
                                            </Link>
                                        )}
                                    </Show>
                                    <Show when={m()?.title}>
                                        <div class="muted refs-row-meta">
                                            {m()?.title}
                                        </div>
                                    </Show>
                                </div>
                                <span
                                    class={`refs-id refs-id-${badge().kind}`}
                                    title={
                                        aid() ??
                                        e.doi ??
                                        props.meta?.(e.key)?.doi ??
                                        undefined
                                    }
                                >
                                    {badge().text}
                                </span>
                                <Show when={aid()}>
                                    {(id) => (
                                        <RefTaskChip
                                            arxivId={id()}
                                            onTranslate={() =>
                                                props.ct.submit(id(), {
                                                    quiet: false,
                                                })
                                            }
                                            onAuth={(tid) => rowAuth(tid)}
                                        />
                                    )}
                                </Show>
                            </div>
                        );
                    }}
                </For>
            </div>
        </div>
    );
}
