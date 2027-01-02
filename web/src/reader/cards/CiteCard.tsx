// CiteCard —— 引用悬浮卡（基于统一 PopoverCard，外部关闭与 Esc 统一归 overlayHost）。

import { Show, type JSX } from "solid-js";

import type { BibEntry, RefMeta } from "../cite/citations";
import { copyText } from "../cite/copyLatex";
import { RefTaskChip } from "../../components/RefTaskChip";
import { PopoverCard, type RectLike } from "./PopoverCard";
import type { TaskRow } from "../../api/client";
import { toast } from "../../stores/toastStore";
import { fmt, t } from "../../i18n";

interface CardProps {
    rect: RectLike;
    token?: number;
    onCardEnter?(): void;
    onCardLeave?(): void;
    children: JSX.Element;
}

export default function CiteCard(props: CardProps) {
    return (
        <PopoverCard
            rect={props.rect}
            token={props.token}
            class="cite-card"
            ariaLabel={t.cite.cardAria}
            width={380}
            onCardEnter={props.onCardEnter}
            onCardLeave={props.onCardLeave}
        >
            {props.children}
        </PopoverCard>
    );
}

interface BodyProps {
    entry?: Partial<BibEntry> & Partial<RefMeta>;
    loading?: boolean;
    error?: boolean;
    onRetry?(): void;
    notFound?: boolean;
    onJump(): void;
    onShowUsages?(): void;
    usagesCount?: number;
    kept?: boolean;
    onToggleKeep?(): void;
    onTranslate?(): void | Promise<unknown>;
    onTranslateAuth?(taskId: string): void;
    refTask?(arxivId: string): TaskRow | undefined;
}

export function CiteCardBody(props: BodyProps) {
    const e = () => props.entry;
    const hasStructHeader = () => {
        const cur = e();
        if (!cur) return false;
        return Boolean(
            cur.title ||
                cur.tldr ||
                cur.citationCount != null ||
                cur.venue ||
                cur.year ||
                cur.authors?.length,
        );
    };
    const subLine = () => {
        const cur = e();
        if (!cur) return "";
        const authors = cur.authors ?? [];
        const authStr =
            authors.length > 0
                ? `${authors.slice(0, 3).join(", ")}${authors.length > 3 ? " et al." : ""}`
                : "";
        return [
            authStr,
            cur.venue,
            cur.year ? String(cur.year) : "",
            cur.citationCount != null
                ? fmt(t.cite.citedBy, { n: cur.citationCount })
                : "",
        ]
            .filter(Boolean)
            .join(" · ");
    };
    const hasExtLinks = () => Boolean(e()?.arxivId || e()?.doi || e()?.url);
    const usagesLabel = () =>
        props.usagesCount != null
            ? fmt(t.usages.gotoUsages, { n: props.usagesCount })
            : t.usages.gotoUsagesPlain;

    return (
        <div class="cite-card-inner">
            <Show when={e()?.label}>
                <div class="cite-card-label">{e()?.label}</div>
            </Show>
            <Show when={hasStructHeader()}>
                <div class="cite-card-meta">
                    <Show when={e()?.title}>
                        <div class="cite-card-title">{e()?.title}</div>
                    </Show>
                    <Show when={subLine()}>
                        <div class="cite-card-sub">{subLine()}</div>
                    </Show>
                    <Show when={e()?.tldr}>
                        <div class="cite-card-tldr">{e()?.tldr}</div>
                    </Show>
                </div>
            </Show>
            <Show when={!e()?.title && e()?.text}>
                <div class="cite-card-text">{e()?.text}</div>
            </Show>
            <Show when={props.loading}>
                <div class="cite-card-text muted">{t.cite.loading}</div>
            </Show>
            <Show when={props.error}>
                <div class="cite-card-text muted cite-card-err">
                    <span>{t.cite.loadError}</span>
                    <Show when={props.onRetry}>
                        <button
                            type="button"
                            class="cite-card-copy"
                            onClick={() => props.onRetry?.()}
                        >
                            {t.cite.retryRef}
                        </button>
                    </Show>
                </div>
            </Show>
            <Show when={props.notFound}>
                <div class="cite-card-text muted">{t.cite.notFound}</div>
            </Show>
            <Show when={hasExtLinks()}>
                <div class="cite-card-ext-row">
                    <Show when={e()?.arxivId}>
                        {(id) => (
                            <a
                                class="cite-card-ext"
                                href={`https://arxiv.org/abs/${id()}`}
                                target="_blank"
                                rel="noreferrer"
                            >
                                arXiv ↗
                            </a>
                        )}
                    </Show>
                    <Show when={e()?.doi}>
                        {(d) => (
                            <a
                                class="cite-card-ext"
                                href={`https://doi.org/${d()}`}
                                target="_blank"
                                rel="noreferrer"
                            >
                                DOI ↗
                            </a>
                        )}
                    </Show>
                    <Show when={e()?.url}>
                        {(u) => (
                            <a
                                class="cite-card-ext"
                                href={u()}
                                target="_blank"
                                rel="noopener noreferrer"
                            >
                                URL ↗
                            </a>
                        )}
                    </Show>
                </div>
            </Show>
            <div class="cite-card-foot">
                <button
                    type="button"
                    class="cite-card-jump"
                    onClick={() => props.onJump()}
                >
                    {t.cite.jumpToBib}
                </button>
                <Show when={e()?.text?.trim()}>
                    {(txt) => (
                        <button
                            type="button"
                            class="cite-card-copy"
                            onClick={() =>
                                void copyText(txt()).then((ok) =>
                                    ok
                                        ? toast.ok(t.reader.copied)
                                        : toast.err(t.reader.copyLatex.failed),
                                )
                            }
                        >
                            {t.reader.copy}
                        </button>
                    )}
                </Show>
                <Show when={props.onShowUsages}>
                    <button
                        type="button"
                        class="cite-card-usages"
                        onClick={() => props.onShowUsages?.()}
                    >
                        {usagesLabel()}
                    </button>
                </Show>
                <Show when={props.onToggleKeep}>
                    <button
                        type="button"
                        class={`cite-card-keep${props.kept ? " on" : ""}`}
                        aria-pressed={props.kept ?? false}
                        title={props.kept ? t.cite.keepRemove : t.cite.keep}
                        aria-label={
                            props.kept ? t.cite.keepRemove : t.cite.keep
                        }
                        onClick={() => props.onToggleKeep?.()}
                    >
                        {props.kept ? "★" : "☆"}{" "}
                        {props.kept ? t.cite.kept : t.cite.keep}
                    </button>
                </Show>
                <Show when={e()?.arxivId}>
                    {(id) => (
                        <RefTaskChip
                            arxivId={id()}
                            task={
                                props.refTask
                                    ? () => props.refTask?.(id())
                                    : undefined
                            }
                            onTranslate={props.onTranslate}
                            onAuth={props.onTranslateAuth}
                        />
                    )}
                </Show>
            </div>
        </div>
    );
}
