// ReaderOverlayHost —— 阅读器唯一浮层渲染宿主（气泡卡片 + 强模态 FigureLightbox）。
// 窗格（PdfPane / DomPane / HtmlPane）只上报打开意图，零重复卡片 JSX。

import { createMemo, Match, Show, Switch } from "solid-js";
import type { KeptRef } from "../../api/client";
import { t } from "../../i18n";
import { keptRefs } from "../../stores/keptRefs";
import { taskStore } from "../../stores/tasks";
import { toast } from "../../stores/toastStore";
import RefTaskChip from "../../components/RefTaskChip";
import { copyText, extractRefIdsOrEmpty } from "./overlayCardUtils";
import CiteCard, { CiteCardBody } from "./CiteCard";
import LatexCard from "./LatexCard";
import { PopoverCard } from "./PopoverCard";
import UsagesCard from "./UsagesCard";
import FigureLightbox from "../panes/FigureLightbox";
import type { BibEntry } from "../cite/citations";
import type { OverlayHost } from "../state/overlayHost";
import type { ReaderStore } from "../state/readerStore";
import type { CommandBus } from "../state/commandBus";

export interface ReaderOverlayHostProps {
    overlay: OverlayHost;
    store: ReaderStore;
    cmd: CommandBus;
}

export default function ReaderOverlayHost(props: ReaderOverlayHostProps) {
    const keepPayloadFor = (
        key: string,
        entry?: BibEntry,
        clone?: HTMLElement,
    ): KeptRef => {
        if (entry) {
            return {
                label: entry.label || undefined,
                text: entry.text || undefined,
                arxivId: entry.arxivId,
                doi: entry.doi,
                meta: props.store.citeMeta(key),
            };
        }
        const text = clone?.textContent?.trim() || undefined;
        return {
            label:
                clone?.querySelector(".ltx_tag_bibitem")?.textContent?.trim() ||
                undefined,
            text,
            ...extractRefIdsOrEmpty(text ?? ""),
            meta: props.store.citeMeta(key),
        };
    };

    const closeActive = (ev?: Event) => {
        props.overlay.markDismissed(ev);
        props.overlay.closeCard(false);
    };

    const citeCard = createMemo(() => {
        const c = props.overlay.activeCard();
        return c?.kind === "cite" ? c : undefined;
    });
    const usagesCard = createMemo(() => {
        const c = props.overlay.activeCard();
        return c?.kind === "usages" ? c : undefined;
    });
    const citeKey = createMemo(() => {
        const c = citeCard();
        if (!c) return "";
        return (
            c.keepKey ??
            c.entry?.key ??
            c.dest?.replace(/^(?:cite|bib)\./, "") ??
            ""
        );
    });

    return (
        <>
            <Switch>
                <Match when={citeCard()}>
                    {(c) => (
                        <CiteCard
                            rect={c().rect}
                            onClose={closeActive}
                            onCardEnter={c().onCardEnter}
                            onCardLeave={c().onCardLeave}
                        >
                            <CiteCardBody
                                entry={c().entry}
                                meta={() => {
                                    const k = citeKey();
                                    return k
                                        ? props.store.citeMeta(k)
                                        : undefined;
                                }}
                                loading={c().loading}
                                notFound={c().notFound}
                                kept={
                                    citeKey()
                                        ? keptRefs.isKept(citeKey())
                                        : undefined
                                }
                                onShowUsages={c().onShowUsages}
                                usagesCount={c().usagesCount}
                                onToggleKeep={
                                    citeKey()
                                        ? () => {
                                              const k = citeKey();
                                              const cur = c();
                                              keptRefs.toggle(
                                                  props.store.taskId(),
                                                  k,
                                                  keepPayloadFor(
                                                      k,
                                                      cur.entry,
                                                      cur.clone,
                                                  ),
                                              );
                                          }
                                        : undefined
                                }
                                onTranslate={() => {
                                    const cur = c();
                                    props.cmd.translateEntry(
                                        cur.entry ?? {
                                            key: citeKey(),
                                            order: 0,
                                            label: "",
                                            text: "",
                                        },
                                    );
                                }}
                                refTask={(id) => taskStore.taskByArxiv(id)}
                                onJump={() => c().onJump()}
                            >
                                {c().clone}
                            </CiteCardBody>
                        </CiteCard>
                    )}
                </Match>
                <Match when={usagesCard()}>
                    {(u) => (
                        <UsagesCard
                            rect={u().rect}
                            entry={u().entry}
                            onClose={closeActive}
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
                            tex={lc.tex}
                            load={lc.load}
                            inline={lc.inline}
                            onClose={closeActive}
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
                            class="cite-card"
                            ariaLabel={ac.id}
                            width={300}
                            ignoreCloseSel=".pane a[href], a.arxiv-hit"
                            onClose={closeActive}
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
                        fallbackFocus={lb.fallbackFocus}
                        onClose={() => props.overlay.closeLightbox()}
                    />
                )}
            </Show>
        </>
    );
}
