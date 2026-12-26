// LatexCard —— 声明式公式 LaTeX 源码悬浮卡（基于统一 PopoverCard）。
// 删除原命令式 openLatexCard() / render() DOM 挂载，由 ReaderShell 声明式渲染；
// Esc 经单一 EscStack 塌层（零散 keydown Escape 监听已移除）。

import { createSignal, onCleanup, onMount, Show } from "solid-js";
import { Portal } from "solid-js/web";

import { copyText, type MathTex } from "../cite/copyLatex";
import { PopoverCard, type RectLike } from "./PopoverCard";
import { t } from "../../i18n";

export interface LatexCardProps {
    rect: RectLike;
    tex?: MathTex | null;
    load?(): Promise<MathTex | null>;
    inline?: boolean;
    onClose(): void;
    onCopied?(chars: number, approx: boolean): void;
    onCopyFail?(): void;
}

export default function LatexCard(props: LatexCardProps) {
    let el: HTMLDivElement | undefined;
    // eslint-disable-next-line solid/reactivity -- 按开卡快照初始化
    const [src, setSrc] = createSignal<MathTex | null>(props.tex ?? null);
    const [loading, setLoading] = createSignal(
        // eslint-disable-next-line solid/reactivity -- 同上
        props.tex == null && !!props.load,
    );
    const [withDelim, setWithDelim] = createSignal(false);
    const [copiedFlash, setCopiedFlash] = createSignal(false);
    let flashTimer = 0;

    onMount(() => {
        if (src() != null || !props.load) return;
        let alive = true;
        void props
            .load()
            .then((r) => {
                if (alive && r) setSrc(r);
            })
            .catch(() => undefined)
            .finally(() => {
                if (alive) setLoading(false);
            });
        onCleanup(() => {
            alive = false;
        });
    });

    onMount(() => {
        const onDown = (e: Event) => {
            if (el && !el.contains(e.target as Node)) props.onClose();
        };
        const onScroll = () => props.onClose();
        document.addEventListener("pointerdown", onDown);
        document.addEventListener("scroll", onScroll, {
            capture: true,
            passive: true,
        });
        onCleanup(() => {
            document.removeEventListener("pointerdown", onDown);
            document.removeEventListener("scroll", onScroll, { capture: true });
            window.clearTimeout(flashTimer);
        });
    });

    const body = (): string => {
        const tex = src()?.tex ?? "";
        if (!tex) return "";
        return props.inline && withDelim() ? `$${tex}$` : tex;
    };

    const doCopy = async () => {
        const tex = body();
        if (!tex) return;
        const ok = await copyText(tex);
        if (ok) {
            props.onCopied?.(tex.length, src()?.approx ?? false);
            setCopiedFlash(true);
            window.clearTimeout(flashTimer);
            flashTimer = window.setTimeout(() => setCopiedFlash(false), 1200);
        } else {
            props.onCopyFail?.();
        }
    };

    const L = t.reader.copyLatex;

    return (
        <Portal>
            <PopoverCard
                ref={(n) => (el = n)}
                rect={props.rect}
                class="latex-card"
                ariaLabel={L.cardAria}
                width={420}
            >
                <div class="latex-card-inner">
                    <Show
                        when={src()}
                        fallback={
                            <div class="latex-empty muted">
                                {loading() ? L.loading : L.unavailable}
                            </div>
                        }
                    >
                        {(m) => (
                            <>
                                <pre
                                    class="latex-src"
                                    data-approx={m().approx || undefined}
                                >
                                    {body()}
                                </pre>
                                <div class="latex-foot">
                                    <button
                                        type="button"
                                        class="latex-copy"
                                        onClick={() => void doCopy()}
                                    >
                                        {copiedFlash() ? L.copied : L.copy}
                                    </button>
                                    <span class="latex-count muted">
                                        {body().length} {L.chars}
                                    </span>
                                    <Show when={m().approx}>
                                        <span class="latex-approx">
                                            {L.approx}
                                        </span>
                                    </Show>
                                    <Show when={props.inline}>
                                        <label class="latex-delim">
                                            <input
                                                type="checkbox"
                                                checked={withDelim()}
                                                onChange={(e) =>
                                                    setWithDelim(
                                                        e.currentTarget.checked,
                                                    )
                                                }
                                            />
                                            {L.delim}
                                        </label>
                                    </Show>
                                </div>
                            </>
                        )}
                    </Show>
                </div>
            </PopoverCard>
        </Portal>
    );
}
