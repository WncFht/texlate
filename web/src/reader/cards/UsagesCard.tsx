// UsagesCard —— find-usages 反向引用悬浮卡（基于统一 PopoverCard，Esc 经单一 EscStack）。

import { For, Show } from "solid-js";
import type { UsageEntry, UsageSite } from "../cite/usages";
import { PopoverCard, type RectLike } from "./PopoverCard";
import { fmt, t } from "../../i18n";

const TRUNC = 280;
const trunc = (s: string): string =>
    s.length > TRUNC ? `${s.slice(0, TRUNC)}…` : s;

interface CardProps {
    rect: RectLike;
    entry: UsageEntry;
    onClose?(): void;
    onCardEnter?(): void;
    onCardLeave?(): void;
    onJump(s: UsageSite): void;
    onJumpTarget(): void;
    count?: number;
}

export default function UsagesCard(props: CardProps) {
    const count = () => props.count ?? props.entry.sites.length;

    return (
        <PopoverCard
            rect={props.rect}
            class="usage-card"
            ariaLabel={fmt(t.usages.aria, {
                label: props.entry.target.label,
            })}
            width={380}
            onClose={props.onClose}
            onCardEnter={props.onCardEnter}
            onCardLeave={props.onCardLeave}
        >
            <div class="usage-card-head">
                <span class="usage-card-label">{props.entry.target.label}</span>
                <span class="usage-card-count">
                    {fmt(t.usages.count, { n: count() })}
                </span>
            </div>
            <Show
                when={props.entry.sites.length}
                fallback={
                    <div class="usage-card-empty">{t.usages.empty}</div>
                }
            >
                <ol class="usage-card-list">
                    <For each={props.entry.sites}>
                        {(s, i) => (
                            <li>
                                <button
                                    type="button"
                                    class="usage-card-item"
                                    onClick={() => props.onJump(s)}
                                >
                                    <span class="usage-card-idx">
                                        {i() + 1}.
                                    </span>
                                    <span class="usage-card-sents">
                                        <span class="usage-card-sent">
                                            {trunc(s.text)}
                                        </span>
                                        <Show when={s.zhText}>
                                            <span class="usage-card-sent-zh">
                                                {trunc(s.zhText ?? "")}
                                            </span>
                                        </Show>
                                    </span>
                                </button>
                            </li>
                        )}
                    </For>
                </ol>
            </Show>
            <div class="usage-card-foot">
                <button
                    type="button"
                    class="usage-card-jump"
                    onClick={() => props.onJumpTarget()}
                >
                    {t.usages.jumpTo}
                </button>
            </div>
        </PopoverCard>
    );
}
