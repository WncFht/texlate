// RefsPanel —— 文献表抽屉面板（集成 keptKeys 过滤/收藏星标、.bib 导出与 canonArxivKey 去重）。
// Esc 塌层经 onRegisterDismiss 接入单一 EscStack。

import {
    createMemo,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
} from "solid-js";
import { api, apiErrText, type TaskRow } from "../../api/client";
import { canonArxivKey } from "../../arxivId";
import { taskStore } from "../../stores/tasks";
import { toast } from "../../stores/toastStore";
import {
    estimateEta,
    fmtEta,
    REF_WARN_BIG,
    type CiteTranslate,
    type PreflightBuckets,
    type RefItem,
} from "../cite/citeTranslate";
import type { BibEntry, RefMeta } from "../cite/citations";
import Icon from "../../components/Icon";
import Link from "../../components/Link";
import { RefTaskChip } from "../../components/RefTaskChip";
import { useFocusScope } from "../logic/focusScope";
import { hrefOf } from "../../router";
import { fmt, t } from "../../i18n";

interface Props {
    entries: BibEntry[];
    meta?(key: string): RefMeta | undefined;
    keptKeys?: () => ReadonlySet<string>;
    onToggleKeep?(key: string): void;
    exportBibUrl?(opts?: { all?: boolean; keys?: string[] }): string;
    onOpen?(): void;
    consumePendingAuthTaskId?(): string | null;
    ct: CiteTranslate;
    active?: () => boolean;
    onJumpRef?(key: string): void;
    onClose(): void;
    /** 向宿主 EscStack 暴露单层塌陷回调：confirm → authBox → close */
    dismissRef?(fn: (() => void) | null): void;
}

const entryArxiv = (e: BibEntry, meta: Props["meta"]): string | undefined =>
    meta?.(e.key)?.arxivId ?? e.arxivId;

const entryTitle = (e: BibEntry, meta: Props["meta"]): string | undefined =>
    meta?.(e.key)?.title ?? e.title;

const entrySub = (e: BibEntry, meta: Props["meta"]): string => {
    const m = meta?.(e.key);
    const authors = m?.authors?.length ? m.authors : (e.authors ?? []);
    const authStr =
        authors.length > 0
            ? `${authors.slice(0, 3).join(", ")}${authors.length > 3 ? " et al." : ""}`
            : "";
    const venue = m?.venue ?? e.venue;
    const year = m?.year ?? e.year;
    return [authStr, venue, year ? String(year) : ""]
        .filter(Boolean)
        .join(" · ");
};

export default function RefsPanel(props: Props) {
    const [confirm, setConfirm] = createSignal<PreflightBuckets | null>(null);
    const [busy, setBusy] = createSignal<"preflight" | "submit" | null>(null);
    const [authBox, setAuthBox] = createSignal<{
        key: string;
        run: (apiKey: string) => Promise<unknown>;
    } | null>(null);
    const [authBusy, setAuthBusy] = createSignal(false);
    const [query, setQuery] = createSignal("");
    const [tab, setTab] = createSignal<"all" | "kept">("all");
    let panelEl!: HTMLDivElement;

    const keptSet = () => props.keptKeys?.() ?? new Set<string>();
    const keptCount = () => keptSet().size;

    const filteredEntries = createMemo(() => {
        const base =
            tab() === "kept"
                ? props.entries.filter((e) => keptSet().has(e.key))
                : props.entries;
        const q = query().trim().toLowerCase();
        if (!q) return base;
        return base.filter((e) => {
            const m = props.meta?.(e.key);
            const hay = [
                e.label,
                e.text,
                e.title,
                e.venue,
                e.arxivId,
                e.doi,
                ...(e.authors ?? []),
                m?.title,
                m?.venue,
                m?.arxivId,
                m?.doi,
                ...(m?.authors ?? []),
            ]
                .filter(Boolean)
                .join(" ")
                .toLowerCase();
            return hay.includes(q);
        });
    });

    const emptyText = () => {
        if (props.entries.length === 0) return t.citeTran.emptyNone;
        if (tab() === "kept" && keptCount() === 0) return t.citeTran.emptyKept;
        return t.citeTran.searchEmpty;
    };

    const dismissOne = () => {
        if (confirm()) setConfirm(null);
        else if (authBox()) setAuthBox(null);
        else props.onClose();
    };

    useFocusScope({
        root: () => panelEl,
        active: () => props.active?.() ?? true,
    });

    onMount(() => {
        props.onOpen?.();
        props.ct.setAuthHost((retry) => setAuthBox({ key: "", run: retry }));
        props.dismissRef?.(dismissOne);
        const pendingTid = props.consumePendingAuthTaskId?.();
        if (pendingTid) rowAuth(pendingTid);
    });
    onCleanup(() => {
        props.ct.setAuthHost(undefined);
        props.dismissRef?.(null);
    });

    const items = (): RefItem[] => {
        const seen = new Set<string>();
        const out: RefItem[] = [];
        for (const entry of props.entries) {
            const id = entryArxiv(entry, props.meta);
            if (!id) continue;
            const ck = canonArxivKey(id) || id.toLowerCase();
            if (seen.has(ck)) continue;
            seen.add(ck);
            out.push({ arxivId: id, entry });
        }
        return out;
    };

    const rowOf = (e: BibEntry): TaskRow | undefined => {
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
                taskStore.patchCore(taskId, {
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
        if (props.meta?.(e.key)?.doi ?? e.doi)
            return { kind: "doi", text: "DOI" };
        return { kind: "none", text: t.citeTran.idNone };
    };

    const etaLine = (b: PreflightBuckets): string => {
        const { lo, hi } = estimateEta(b.counts.active + b.counts.fresh);
        return fmt(t.citeTran.waitEta, { lo: fmtEta(lo), hi: fmtEta(hi) });
    };

    const exportHref = () => {
        if (!props.exportBibUrl) return undefined;
        if (tab() === "kept") {
            if (keptCount() === 0) return undefined;
            return props.exportBibUrl({ keys: [...keptSet()] });
        }
        return props.exportBibUrl({ all: true });
    };

    return (
        <>
            <div
                class="refs-backdrop"
                aria-hidden="true"
                onClick={() => props.onClose()}
            />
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
                    <Show when={props.entries.length > 0 && props.exportBibUrl}>
                        <Show
                            when={exportHref()}
                            fallback={
                                <button type="button" class="tb-btn" disabled>
                                    {t.citeTran.exportBib}
                                </button>
                            }
                        >
                            {(href) => (
                                <a class="tb-btn" href={href()} download="">
                                    {t.citeTran.exportBib}
                                </a>
                            )}
                        </Show>
                    </Show>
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
                        class="pop-close"
                        aria-label={t.citeTran.close}
                        title={t.citeTran.close}
                        onClick={() => props.onClose()}
                    >
                        <Icon name="close" size={14} />
                    </button>
                </div>

                <Show when={props.keptKeys && props.entries.length > 0}>
                    <div class="refs-panel-tabs" role="tablist">
                        <button
                            type="button"
                            role="tab"
                            class={`refs-tab${tab() === "all" ? " on" : ""}`}
                            aria-selected={tab() === "all"}
                            onClick={() => setTab("all")}
                        >
                            {t.citeTran.tabAll}
                        </button>
                        <button
                            type="button"
                            role="tab"
                            class={`refs-tab${tab() === "kept" ? " on" : ""}`}
                            aria-selected={tab() === "kept"}
                            onClick={() => setTab("kept")}
                        >
                            {fmt(t.citeTran.tabKept, { n: keptCount() })}
                        </button>
                    </div>
                </Show>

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
                            <Show
                                when={b().counts.fresh + b().counts.active > 0}
                            >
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

                <Show when={props.entries.length > 5}>
                    <div class="refs-panel-search">
                        <input
                            type="search"
                            class="tx-select refs-panel-input"
                            placeholder={t.citeTran.searchPlaceholder}
                            aria-label={t.citeTran.searchPlaceholder}
                            value={query()}
                            onInput={(e) => setQuery(e.currentTarget.value)}
                        />
                    </div>
                </Show>

                <div class="refs-panel-list">
                    <Show when={filteredEntries().length === 0}>
                        <p class="refs-empty muted">{emptyText()}</p>
                    </Show>
                    <For each={filteredEntries()}>
                        {(e, i) => {
                            const aid = () => entryArxiv(e, props.meta);
                            const title = () => entryTitle(e, props.meta);
                            const sub = () => entrySub(e, props.meta);
                            const row = () => rowOf(e);
                            const kept = () => keptSet().has(e.key);
                            const linkable = () => {
                                const r = row();
                                return r &&
                                    ![
                                        "fault",
                                        "cancelled",
                                        "interrupted",
                                    ].includes(r.status)
                                    ? r.task_id
                                    : undefined;
                            };
                            const badge = () => idBadge(e);
                            return (
                                <div class="refs-row">
                                    <Show
                                        when={props.onJumpRef}
                                        fallback={
                                            <span class="refs-row-label">
                                                {e.label ||
                                                    `[${e.order || i() + 1}]`}
                                            </span>
                                        }
                                    >
                                        <button
                                            type="button"
                                            class="refs-row-label refs-row-label-btn"
                                            onClick={() =>
                                                props.onJumpRef?.(e.key)
                                            }
                                        >
                                            {e.label ||
                                                `[${e.order || i() + 1}]`}
                                        </button>
                                    </Show>
                                    <div class="refs-row-main">
                                        <Show
                                            when={title()}
                                            fallback={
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
                                                            to={hrefOf({
                                                                page: "reader",
                                                                taskId: tid(),
                                                            })}
                                                            class="refs-row-text"
                                                        >
                                                            {e.text}
                                                        </Link>
                                                    )}
                                                </Show>
                                            }
                                        >
                                            {(ti) => (
                                                <>
                                                    <Show
                                                        when={linkable()}
                                                        fallback={
                                                            <div class="refs-row-title">
                                                                {ti()}
                                                            </div>
                                                        }
                                                    >
                                                        {(tid) => (
                                                            <Link
                                                                to={hrefOf({
                                                                    page: "reader",
                                                                    taskId: tid(),
                                                                })}
                                                                class="refs-row-title"
                                                            >
                                                                {ti()}
                                                            </Link>
                                                        )}
                                                    </Show>
                                                    <Show when={sub()}>
                                                        <div class="muted refs-row-meta">
                                                            {sub()}
                                                        </div>
                                                    </Show>
                                                </>
                                            )}
                                        </Show>
                                    </div>
                                    <span
                                        class={`refs-id refs-id-${badge().kind}`}
                                        title={
                                            aid() ??
                                            props.meta?.(e.key)?.doi ??
                                            e.doi ??
                                            undefined
                                        }
                                    >
                                        {badge().text}
                                    </span>
                                    <Show when={props.onToggleKeep}>
                                        <button
                                            type="button"
                                            class={`refs-row-keep${kept() ? " on" : ""}`}
                                            aria-pressed={kept()}
                                            title={
                                                kept()
                                                    ? t.cite.keepRemove
                                                    : t.cite.keep
                                            }
                                            aria-label={
                                                kept()
                                                    ? t.cite.keepRemove
                                                    : t.cite.keep
                                            }
                                            onClick={() =>
                                                props.onToggleKeep?.(e.key)
                                            }
                                        >
                                            {kept() ? "★" : "☆"}
                                        </button>
                                    </Show>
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
        </>
    );
}
