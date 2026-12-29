// CiteCard —— 引用悬浮卡（基于统一 PopoverCard，Esc 由单一 EscStack 统一塌层）。

import { Show, type JSX } from "solid-js";

import type { BibEntry, RefMeta } from "../cite/citations";
import { copyText } from "../cite/copyLatex";
import { RefTaskChip } from "../../components/RefTaskChip";
import { PopoverCard, type RectLike } from "./PopoverCard";
import type { TaskSnapshot } from "../../api/client";
import { toast } from "../../stores/toastStore";
import { fmt, t } from "../../i18n";

interface CardProps {
    rect: RectLike;
    onClose?(): void;
    onCardEnter?(): void;
    onCardLeave?(): void;
    children: JSX.Element;
}

export default function CiteCard(props: CardProps) {
    return (
        <PopoverCard
            rect={props.rect}
            class="cite-card"
            ariaLabel={t.cite.cardAria}
            width={380}
            onClose={props.onClose}
            onCardEnter={props.onCardEnter}
            onCardLeave={props.onCardLeave}
        >
            {props.children}
        </PopoverCard>
    );
}

interface BodyProps {
    entry?: Pick<BibEntry, "label" | "text" | "arxivId" | "doi">;
    meta?: () => RefMeta | undefined;
    loading?: boolean;
    notFound?: boolean;
    onJump(): void;
    onShowUsages?(): void;
    usagesCount?: number;
    kept?: boolean;
    onToggleKeep?(): void;
    onTranslate?(): void | Promise<unknown>;
    onTranslateAuth?(taskId: string): void;
    refTask?(arxivId: string): TaskSnapshot | undefined;
    children?: JSX.Element;
}

export function CiteCardBody(props: BodyProps) {
    const e = () => props.entry;
    const meta = () => props.meta?.();
    const metaShown = () => {
        const m = meta();
        if (!m) return undefined;
        if (
            !m.title &&
            !m.tldr &&
            m.citationCount == null &&
            !m.venue &&
            !m.year &&
            !m.authors?.length
        )
            return undefined;
        return m;
    };
    return (
        <div class="cite-card-inner">
            <Show when={e()?.label}>
                <div class="cite-card-label">{e()?.label}</div>
            </Show>
            <Show when={metaShown()}>
                {(m) => (
                    <div class="cite-card-meta">
                        <Show when={m().title}>
                            <div class="cite-card-title">{m().title}</div>
                        </Show>
                        <div class="cite-card-sub">
                            {[
                                (m().authors ?? []).slice(0, 3).join(", ") +
                                    ((m().authors?.length ?? 0) > 3
                                        ? " et al."
                                        : ""),
                                m().venue,
                                m().year ? String(m().year) : "",
                                m().citationCount != null
                                    ? fmt(t.cite.citedBy, {
                                          n: m().citationCount!,
                                      })
                                    : "",
                            ]
                                .filter(Boolean)
                                .join(" · ")}
                        </div>
                        <Show when={m().tldr}>
                            <div class="cite-card-tldr">{m().tldr}</div>
                        </Show>
                    </div>
                )}
            </Show>
            <Show when={props.children}>
                <div class="cite-card-clone">{props.children}</div>
            </Show>
            <Show when={!props.children && e()?.text}>
                <div class="cite-card-text">{e()?.text}</div>
            </Show>
            <Show when={props.loading}>
                <div class="cite-card-text muted">{t.cite.loading}</div>
            </Show>
            <Show when={props.notFound}>
                <div class="cite-card-text muted">{t.cite.notFound}</div>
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
                        {fmt(t.usages.gotoUsages, {
                            n: props.usagesCount ?? 0,
                        })}
                    </button>
                </Show>
                <Show when={meta()?.arxivId ?? e()?.arxivId}>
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
                <Show when={meta()?.doi ?? e()?.doi}>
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
                <Show when={meta()?.arxivId ?? e()?.arxivId}>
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
