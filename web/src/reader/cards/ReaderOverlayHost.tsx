// ReaderOverlayHost —— 阅读器唯一浮层渲染宿主（气泡卡片 + 强模态 FigureLightbox）。
// 窗格（PdfPane / DomPane / HtmlPane）只上报打开意图，零重复卡片 JSX。

import { createEffect, createMemo, Match, Show, Switch } from "solid-js";
import { t } from "../../i18n";
import { taskStore } from "../../stores/tasks";
import { toast } from "../../stores/toastStore";
import RefTaskChip from "../../components/RefTaskChip";
import { copyText } from "../cite/copyLatex";
import CiteCard, { CiteCardBody } from "./CiteCard";
import LatexCard from "./LatexCard";
import { PopoverCard } from "./PopoverCard";
import UsagesCard from "./UsagesCard";
import FigureLightbox from "../panes/FigureLightbox";
import type { OverlayHost } from "../state/overlayHost";
import type { ReaderStore } from "../state/readerStore";
import type { CommandBus } from "../state/commandBus";

export interface ReaderOverlayHostProps {
    overlay: OverlayHost;
    store: ReaderStore;
    cmd: CommandBus;
}

export default function ReaderOverlayHost(props: ReaderOverlayHostProps) {
    const citeCard = createMemo(() => {
        const c = props.overlay.activeCard();
        return c?.kind === "cite" ? c : undefined;
    });
    const usagesCard = createMemo(() => {
        const c = props.overlay.activeCard();
        return c?.kind === "usages" ? c : undefined;
    });

    createEffect(() => {
        if (citeCard()) {
            props.store.ensureRefMeta();
        }
    });

    const localEntry = createMemo(() => {
        const c = citeCard();
        return c ? props.store.bibIndex().lookup(c.refKey) : undefined;
    });
    const citeKey = createMemo(() => {
        const c = citeCard();
        if (!c) return "";
        return localEntry()?.key ?? c.refKey;
    });
    const resolved = createMemo(() => {
        const k = citeKey();
        return k ? props.store.resolvedRef(k) : undefined;
    });
    const bibState = () => props.store.bibState();

    return (
        <>
            <Switch>
                <Match when={citeCard()}>
                    {(c) => (
                        <CiteCard
                            rect={c().rect}
                            token={c().token}
                            onCardEnter={c().onCardEnter}
                            onCardLeave={c().onCardLeave}
                        >
                            <CiteCardBody
                                entry={resolved()}
                                loading={
                                    bibState() === "idle" ||
                                    bibState() === "loading"
                                }
                                error={bibState() === "error"}
                                onRetry={() => props.store.ensureBib(true)}
                                notFound={
                                    (bibState() === "ready" ||
                                        bibState() === "absent") &&
                                    !localEntry()
                                }
                                kept={
                                    citeKey()
                                        ? props.store.isKept(citeKey())
                                        : undefined
                                }
                                onShowUsages={c().onShowUsages}
                                usagesCount={c().usagesCount?.()}
                                onToggleKeep={
                                    citeKey()
                                        ? () =>
                                              props.store.toggleKeep(citeKey())
                                        : undefined
                                }
                                onTranslate={() => {
                                    const cur = resolved();
                                    if (cur) props.cmd.translateEntry(cur);
                                }}
                                onTranslateAuth={(tid) =>
                                    props.cmd.openTranslateAuth(tid)
                                }
                                refTask={(id) => taskStore.taskByArxiv(id)}
                                onJump={() => c().onJump()}
                            />
                        </CiteCard>
                    )}
                </Match>
                <Match when={usagesCard()}>
                    {(u) => (
                        <UsagesCard
                            rect={u().rect}
                            token={u().token}
                            entry={u().entry}
                            loading={u().loading}
                            onCardEnter={u().onCardEnter}
                            onCardLeave={u().onCardLeave}
                            onJump={(s) => u().onJump(s)}
                            onJumpTarget={() => u().onJumpTarget()}
                        />
                    )}
                </Match>
                <Match
                    when={(() => {
                        const c = props.overlay.activeCard();
                        return c?.kind === "latex" ? c : undefined;
                    })()}
                    keyed
                >
                    {(lc) => (
                        <LatexCard
                            rect={lc.rect}
                            token={lc.token}
                            tex={lc.tex}
                            load={lc.load}
                            inline={lc.inline}
                            onCopied={(n, approx) =>
                                toast.ok(props.cmd.copiedCharsMsg(n, approx))
                            }
                            onCopyFail={() =>
                                toast.err(t.reader.copyLatex.failed)
                            }
                        />
                    )}
                </Match>
                <Match
                    when={(() => {
                        const c = props.overlay.activeCard();
                        return c?.kind === "arxiv" ? c : undefined;
                    })()}
                    keyed
                >
                    {(ac) => (
                        <PopoverCard
                            rect={ac.rect}
                            token={ac.token}
                            class="cite-card"
                            ariaLabel={ac.id}
                            width={300}
                            onCardEnter={ac.onCardEnter}
                            onCardLeave={ac.onCardLeave}
                        >
                            <div class="cite-card-inner">
                                <div
                                    class="cite-card-label"
                                    style={{
                                        "font-family": "var(--font-mono)",
                                    }}
                                >
                                    {ac.id}
                                </div>
                                <div class="cite-card-foot">
                                    <a
                                        class="cite-card-ext"
                                        href={`https://arxiv.org/abs/${ac.id}`}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                    >
                                        arXiv ↗
                                    </a>
                                    <button
                                        type="button"
                                        class="cite-card-copy"
                                        onClick={() =>
                                            void copyText(ac.id).then((ok) =>
                                                ok
                                                    ? toast.ok(t.reader.copied)
                                                    : toast.err(
                                                          t.reader.copyLatex
                                                              .failed,
                                                      ),
                                            )
                                        }
                                    >
                                        {t.reader.copy}
                                    </button>
                                    <RefTaskChip
                                        arxivId={ac.id}
                                        onTranslate={() =>
                                            props.cmd.ct.submit(ac.id)
                                        }
                                        onAuth={(tid) =>
                                            props.cmd.openTranslateAuth(tid)
                                        }
                                    />
                                </div>
                            </div>
                        </PopoverCard>
                    )}
                </Match>
            </Switch>

            <Show when={props.overlay.lightbox()} keyed>
                {(lb) => (
                    <FigureLightbox
                        pdfPage={lb.pdfPage}
                        box={lb.box}
                        pageNum={lb.pageNum}
                        figLabel={lb.figLabel}
                        active={() => props.overlay.topModal() === "lightbox"}
                        fallbackFocus={lb.fallbackFocus}
                        onClose={() => props.overlay.closeLightbox()}
                    />
                )}
            </Show>
        </>
    );
}
