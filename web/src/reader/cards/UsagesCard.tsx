// UsagesCard —— find-usages 反向引用悬浮卡（基于统一 PopoverCard，外部关闭与 Esc 经 overlayHost）。

import { For, Show } from "solid-js";
import {
    kwicParts,
    totalUsageHits,
    type UsageEntry,
    type UsageSite,
} from "../cite/usages";
import { PopoverCard, type RectLike } from "./PopoverCard";
import { fmt, t } from "../../i18n";

const truncText = (s: string, max = 140): string => {
    if (s.length <= max) return s;
    let end = max;
    const hi = s.charCodeAt(end - 1);
    const lo = s.charCodeAt(end);
    if (hi >= 0xd800 && hi <= 0xdbff && lo >= 0xdc00 && lo <= 0xdfff) end++;
    return `${s.slice(0, end).trimEnd()}…`;
};

interface CardProps {
    rect: RectLike;
    token?: number;
    entry: UsageEntry;
    loading?: boolean;
    onCardEnter?(): void;
    onCardLeave?(): void;
    onJump(s: UsageSite): void;
    onJumpTarget(): void;
}

export default function UsagesCard(props: CardProps) {
    const count = () => totalUsageHits(props.entry);

    return (
        <PopoverCard
            rect={props.rect}
            token={props.token}
            class="usage-card"
            ariaLabel={fmt(t.usages.aria, {
                label: props.entry.target.label,
            })}
            width={380}
            onCardEnter={props.onCardEnter}
            onCardLeave={props.onCardLeave}
        >
            <div class="usage-card-head">
                <span class="usage-card-label" title={props.entry.target.label}>
                    {props.entry.target.label}
                </span>
                <span class="usage-card-count">
                    {fmt(count() === 1 ? t.usages.countOne : t.usages.count, {
                        n: count(),
                    })}
                </span>
                <button
                    type="button"
                    class="usage-card-jump"
                    onClick={() => props.onJumpTarget()}
                >
                    {t.usages.jumpTo}
                </button>
            </div>
            <Show
                when={props.entry.sites.length}
                fallback={
                    <div class="usage-card-empty">
                        {props.loading ? t.usages.scanning : t.usages.empty}
                    </div>
                }
            >
                <ol class="usage-card-list">
                    <For each={props.entry.sites}>
                        {(s) => (
                            <li>
                                <button
                                    type="button"
                                    class="usage-card-item"
                                    onClick={() => props.onJump(s)}
                                >
                                    <span class="usage-card-sents">
                                        <span class="usage-card-sent">
                                            <For
                                                each={kwicParts(s.text, s.hits)}
                                            >
                                                {(p) => (
                                                    <Show
                                                        when={p.hit}
                                                        fallback={p.text}
                                                    >
                                                        <mark class="usage-hit">
                                                            {p.text}
                                                        </mark>
                                                    </Show>
                                                )}
                                            </For>
                                        </span>
                                        <Show when={s.zhText}>
                                            <span class="usage-card-sent-zh">
                                                {truncText(s.zhText ?? "")}
                                            </span>
                                        </Show>
                                    </span>
                                    <Show when={s.anchors.length > 1}>
                                        <span class="usage-card-hits">
                                            ×{s.anchors.length}
                                        </span>
                                    </Show>
                                    <Show when={s.page != null}>
                                        <span class="usage-card-page">
                                            p.{s.page}
                                        </span>
                                    </Show>
                                </button>
                            </li>
                        )}
                    </For>
                </ol>
            </Show>
        </PopoverCard>
    );
}
