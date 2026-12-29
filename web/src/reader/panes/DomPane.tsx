// DomPane —— arxiv_html 链阅读窗格。
// 生命周期与去重重构：
//   - onReady 仅在 load() 成功时触发（失败态不误报就绪）；重试成功后补报 onReady；
//   - seqOf 响应式跟踪 props.chunks（dual.json 晚到时自动更新 chunk_id→seq 映射）；
//   - 移除全局 paneIndexes Map，改用 per-instance 回调 onUsageIndex / pairUsageIndex；
//   - 悬停/触屏/键盘卡委托复用统一 cards/popover.tsx attachHoverCard。

import {
    createEffect,
    createMemo,
    createSignal,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";

import type { DocId, Pos } from "../logic/alignment";
import { sanitizeDomHtml } from "../logic/markdown";
import { linkifyArxivText, unlinkSelfArxiv } from "../logic/arxivLinkify";
import { externalLinksBlank, zoomToFontPx } from "../logic/paneUtils";
import {
    bindChunkGeom,
    forEachSliced,
    makeChunkPaneHandle,
    onPaneScroll,
    type ChunkPaneHandle,
} from "../logic/sync";
import CiteCard, { CiteCardBody } from "../cards/CiteCard";
import UsagesCard from "../cards/UsagesCard";
import { attachHoverCard, type HoverCardCtl } from "../cards/PopoverCard";
import { extractRefIds, type RefMeta } from "../cite/citations";
import {
    attachUsages,
    buildUsageIndex,
    usageDestOf,
    type UsageDest,
    type UsageIndex,
    type UsageSite,
    type UsagesCtl,
    type UsagesOpen,
} from "../cite/usages";
import { errText, type DualChunk, type KeptRef } from "../../api/client";
import { colonJoin, t } from "../../i18n";

export interface DomPaneHandle extends ChunkPaneHandle {
    bodyEl(): HTMLElement;
    jumpAnchor(id: string): { pre: Pos; post: Pos } | null;
    escOpen?(layer: string): boolean;
    escClose?(layer: string): void;
    openUsagesFor?(
        target: Element | string | null,
        anchor?: Element | null,
    ): boolean;
    mirrorDest?(dest: unknown): { pre: Pos; post: Pos } | null;
    usageIndex?(): UsageIndex | undefined;
    inspectAt?(x: number, y: number): boolean;
    inspectDestAt?(x: number, y: number): { dest: unknown } | null;
}

export interface DomPaneProps {
    side: DocId;
    url: string;
    zoom?: string;
    currentArxivId?: string | null;
    active?: boolean;
    onReady?(h: DomPaneHandle): void;
    onDispose?(h: DomPaneHandle): void;
    onActivate?(): void;
    onScroll?(): void;
    onNavBegin?(): void;
    onDestJump?(dest: unknown, pre: Pos, post: Pos): void;
    chunks?: DualChunk[];
    citeMeta?(key: string): RefMeta | undefined;
    citeKept?(key: string): boolean;
    onToggleKeep?(key: string, payload: KeptRef): void;
    /** per-instance 索引注册（取代全局 paneIndexes Map） */
    onUsageIndex?(idx: UsageIndex | null): void;
    pairUsageIndex?(): UsageIndex | undefined;
}

const ARXIV_ORIGIN = "https://arxiv.org";

function fixupRelativeUrls(root: HTMLElement): void {
    for (const el of root.querySelectorAll<HTMLElement>(
        "[src^='/'], [href^='/']",
    )) {
        for (const attr of ["src", "href"] as const) {
            const v = el.getAttribute(attr);
            if (v?.startsWith("/"))
                el.setAttribute(attr, `${ARXIV_ORIGIN}${v}`);
        }
    }
}

export default function DomPane(props: DomPaneProps) {
    let scrollEl!: HTMLDivElement;
    let bodyEl!: HTMLDivElement;
    const [phase, setPhase] = createSignal<"loading" | "ready" | "error">(
        "loading",
    );
    const [errMsg, setErrMsg] = createSignal("");
    const geom = bindChunkGeom(
        () => scrollEl,
        () => bodyEl,
    );

    const handle = makeChunkPaneHandle({
        side: untrack(() => props.side),
        scroller: () => scrollEl,
        body: () => bodyEl,
        geom,
    }) as DomPaneHandle;

    interface DomCardState {
        rect: DOMRect;
        id: string;
        target: HTMLElement;
        clone: HTMLElement;
    }
    const [card, setCard] = createSignal<DomCardState | null>(null);
    const [ucard, setUcard] = createSignal<UsagesOpen | null>(null);
    let usageIndex: UsageIndex | null = null;
    let usagesCtl: UsagesCtl | null = null;
    let citeHoverCtl: HoverCardCtl | null = null;

    // 响应式 seqOf：dual.json 晚到时自动重建 chunk_id→seq 映射
    const seqMap = createMemo(() => {
        const m = new Map<string, number>();
        for (const c of props.chunks ?? []) {
            if (c.chunk_id != null) m.set(c.chunk_id, Number(c.seq));
        }
        return m;
    });
    const seqOf = (key: string): number | null => seqMap().get(key) ?? null;

    const closeCard = () => {
        citeHoverCtl?.clearTimers();
        setCard(null);
    };

    const keepPayload = (c: DomCardState): KeptRef => {
        const text = c.clone.textContent?.trim() || undefined;
        return {
            label:
                c.clone
                    .querySelector(".ltx_tag_bibitem")
                    ?.textContent?.trim() || undefined,
            text,
            ...extractRefIds(text ?? ""),
            meta: props.citeMeta?.(c.id),
        };
    };

    const anchorTarget = (
        a: Element,
    ): { id: string; el: HTMLElement } | null => {
        const href = a.getAttribute("href") ?? "";
        if (!href.startsWith("#")) return null;
        let id = href.slice(1);
        try {
            id = decodeURIComponent(id);
        } catch {
            /* keep raw */
        }
        const el = bodyEl.querySelector<HTMLElement>(`#${CSS.escape(id)}`);
        return el ? { id, el } : null;
    };
    const bibOf = (el: HTMLElement): HTMLElement | null =>
        el.matches("li.ltx_bibitem, .ltx_bibitem")
            ? el
            : el.closest<HTMLElement>("li.ltx_bibitem, .ltx_bibitem");
    const anchorOf = (t: EventTarget | null): Element | null =>
        (t as Element | null)?.closest?.("a[href^='#']") ?? null;

    let flashEl: HTMLElement | null = null;
    let flashTimer = 0;
    const flash = (el: HTMLElement) => {
        if (flashEl && flashEl !== el) flashEl.classList.remove("cite-flash");
        window.clearTimeout(flashTimer);
        flashEl = el;
        el.classList.add("cite-flash");
        flashTimer = window.setTimeout(() => {
            el.classList.remove("cite-flash");
            if (flashEl === el) flashEl = null;
        }, 1400);
    };

    const jumpToEl = (
        id: string,
        el: HTMLElement,
        record: boolean,
    ): { pre: Pos; post: Pos } => {
        const pre = handle.capture();
        if (record) props.onNavBegin?.();
        closeCard();
        usagesCtl?.close();
        const sr = scrollEl.getBoundingClientRect();
        scrollEl.scrollTop += el.getBoundingClientRect().top - sr.top - 12;
        flash(el);
        const post = handle.capture();
        if (record) props.onDestJump?.(id, pre, post);
        return { pre, post };
    };

    // eslint-disable-next-line solid/reactivity -- 命令式 handle 槽
    handle.gotoAnchor = (id) => {
        const el = bodyEl.querySelector<HTMLElement>(`#${CSS.escape(id)}`);
        return el ? jumpToEl(id, el, false) : null;
    };
    handle.bodyEl = () => bodyEl;
    // eslint-disable-next-line solid/reactivity -- 命令式 handle 槽
    handle.jumpAnchor = (id) => {
        const el = bodyEl.querySelector<HTMLElement>(`#${CSS.escape(id)}`);
        return el ? jumpToEl(id, el, true) : null;
    };
    // eslint-disable-next-line solid/reactivity -- 命令式 handle 槽
    handle.escOpen = (l) => l === "cite" && (card() != null || ucard() != null);
    handle.escClose = (l) => {
        if (l === "cite") {
            closeCard();
            usagesCtl?.close(true);
        }
    };
    handle.openUsagesFor = (target, anchor) =>
        usagesCtl?.openFor(target, anchor) ?? false;
    handle.usageIndex = () => usageIndex ?? undefined;
    handle.mirrorDest = (dest) => {
        const d = dest as UsageDest | string;
        if (typeof d === "string") return handle.gotoAnchor?.(d) ?? null;
        if (d && d.u === 1 && typeof d.id === "string") {
            const el = (() => {
                const e = usageIndex?.forId(d.id!);
                if (!e) return null;
                const flat = e.sites
                    .flatMap((s) => s.anchors)
                    .filter((a) => a.el)
                    .sort((a, b) => a.ord - b.ord);
                return (
                    (flat[d.ord ?? 0]?.el as HTMLElement | undefined) ?? null
                );
            })();
            if (el) {
                const pre = handle.capture();
                const sr = scrollEl.getBoundingClientRect();
                scrollEl.scrollTop +=
                    el.getBoundingClientRect().top - sr.top - 12;
                flash(el);
                return { pre, post: handle.capture() };
            }
            if (typeof d.chunkOrd === "number" && d.chunkOrd >= 0) {
                const c =
                    bodyEl.querySelectorAll<HTMLElement>("[data-chunk]")[
                        d.chunkOrd
                    ];
                if (c) {
                    const pre = handle.capture();
                    const sr = scrollEl.getBoundingClientRect();
                    scrollEl.scrollTop +=
                        c.getBoundingClientRect().top - sr.top - 12;
                    return { pre, post: handle.capture() };
                }
            }
        }
        return null;
    };

    const sectionTitleHit = (host: Element, el: Element) => {
        const ti = el.closest(".ltx_title, h1, h2, h3, h4, h5, h6");
        return ti != null && host.contains(ti);
    };
    handle.inspectAt = (x, y) => {
        const el = bodyEl.ownerDocument.elementFromPoint(x, y);
        if (!el || !bodyEl.contains(el)) return false;
        const a = anchorOf(el);
        if (a) {
            const hit = anchorTarget(a);
            if (!hit) return false;
            const bib = bibOf(hit.el);
            if (bib) {
                openDomCard(a, hit.id, bib);
                return true;
            }
            return usagesCtl?.openFor(hit.el, a) ?? false;
        }
        const entry = usageIndex?.forEl(el);
        const host = entry?.target.el ?? null;
        if (!entry || !host) return false;
        if (entry.target.kind === "section" && !sectionTitleHit(host, el))
            return false;
        return usagesCtl?.openFor(el, el) ?? false;
    };
    handle.inspectDestAt = (x, y) => {
        const el = bodyEl.ownerDocument.elementFromPoint(x, y);
        if (!el || !bodyEl.contains(el)) return null;
        const a = anchorOf(el);
        if (a) {
            const hit = anchorTarget(a);
            return hit ? { dest: hit.id } : null;
        }
        const entry = usageIndex?.forEl(el);
        const host = entry?.target.el ?? null;
        if (!entry || !host) return null;
        if (entry.target.kind === "section" && !sectionTitleHit(host, el))
            return null;
        return { dest: entry.target.id };
    };

    const jumpToUsage = (site: UsageSite) => {
        const a = site.anchors[0];
        const el = a?.el as HTMLElement | undefined;
        if (!a || !el?.isConnected) return;
        const pre = handle.capture();
        props.onNavBegin?.();
        closeCard();
        usagesCtl?.close();
        const sr = scrollEl.getBoundingClientRect();
        scrollEl.scrollTop += el.getBoundingClientRect().top - sr.top - 12;
        flash(el);
        const post = handle.capture();
        props.onDestJump?.(usageDestOf(site), pre, post);
    };

    const openDomCard = (a: Element, id: string, bibEl: HTMLElement) => {
        usagesCtl?.close();
        const clone = bibEl.cloneNode(true) as HTMLElement;
        clone.removeAttribute("id");
        for (const n of clone.querySelectorAll("[id]")) n.removeAttribute("id");
        for (const n of clone.querySelectorAll("a")) n.removeAttribute("href");
        citeHoverCtl?.markOpened(a);
        setCard({
            rect: a.getClientRects()[0] ?? a.getBoundingClientRect(),
            id,
            target: bibEl,
            clone,
        });
    };

    let disposed = false;
    let readyReported = false;
    let ac: AbortController | null = null;

    const load = async (): Promise<boolean> => {
        ac?.abort();
        const ctl = (ac = new AbortController());
        setPhase("loading");
        setErrMsg("");
        try {
            const res = await fetch(props.url, { signal: ctl.signal });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const raw = await res.text();
            const doc = new DOMParser().parseFromString(raw, "text/html");
            const page = doc.querySelector(".ltx_page_main") ?? doc.body;
            if (disposed) return false;
            const tmp = document.createElement("div");
            tmp.innerHTML = sanitizeDomHtml(page.innerHTML);
            fixupRelativeUrls(tmp);
            externalLinksBlank(tmp);
            linkifyArxivText(tmp, props.currentArxivId);
            const nodes = [...tmp.childNodes];
            bodyEl.replaceChildren();
            await forEachSliced(
                nodes,
                (n) => {
                    bodyEl.append(n);
                    setPhase("ready");
                },
                () => disposed || ctl.signal.aborted,
            );
            if (disposed || ctl.signal.aborted) return false;
            geom.rebind();
            usageIndex = buildUsageIndex(bodyEl, { seqOf });
            props.onUsageIndex?.(usageIndex);
            usagesCtl?.armTargets(bodyEl);
            setPhase("ready");
            if (!readyReported) {
                readyReported = true;
                props.onReady?.(handle);
            }
            return true;
        } catch (e) {
            if (
                disposed ||
                (e instanceof DOMException && e.name === "AbortError")
            )
                return false;
            setErrMsg(errText(e));
            setPhase("error");
            return false;
        }
    };

    // currentArxivId 晚到时原地解包自引用 arXiv 链接
    createEffect(() => {
        const id = props.currentArxivId;
        if (phase() !== "ready" || !id) return;
        unlinkSelfArxiv(bodyEl, id);
    });

    // dual.chunks 晚到时刷新 usageIndex 中的 seq 映射
    createEffect(() => {
        const m = seqMap();
        if (!usageIndex || m.size === 0 || phase() !== "ready") return;
        for (const e of usageIndex.entries) {
            for (const s of e.sites) {
                for (const a of s.anchors) {
                    const ck = a.el
                        ?.closest?.("[data-chunk]")
                        ?.getAttribute("data-chunk");
                    if (ck) {
                        const sq = m.get(ck) ?? null;
                        a.seq = sq;
                        if (s.seq == null) s.seq = sq;
                    }
                }
            }
        }
    });

    onMount(() => {
        usagesCtl = attachUsages(
            { el: scrollEl, bodyEl: () => bodyEl },
            {
                source: () => usageIndex ?? undefined,
                pairIndex: () => props.pairUsageIndex?.(),
                onWillOpen: closeCard,
                open: (p) => setUcard(p),
                close: () => setUcard(null),
            },
        );

        type BibHit = { a: Element; id: string; bib: HTMLElement };
        citeHoverCtl = attachHoverCard<BibHit>({
            surfaceEl: bodyEl,
            hostEl: scrollEl,
            scrollEl,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            isOpen: () => card() != null,
            resolve(target) {
                const a = anchorOf(target);
                if (!a) return null;
                const hit = anchorTarget(a);
                if (!hit) return null;
                const bib = bibOf(hit.el);
                if (!bib) return null;
                return { key: a, payload: { a, id: hit.id, bib } };
            },
            onOpen(hit) {
                openDomCard(hit.a, hit.id, hit.bib);
            },
            onClose: closeCard,
            onClick(e, isTouch) {
                const a = anchorOf(e.target);
                if (!a) {
                    if (card()) closeCard();
                    return true;
                }
                e.preventDefault();
                const hit = anchorTarget(a);
                if (!hit) {
                    if (card()) closeCard();
                    return true;
                }
                const bib = bibOf(hit.el);
                if (isTouch && e.detail !== 0 && bib) {
                    citeHoverCtl?.clearTimers();
                    openDomCard(a, hit.id, bib);
                    return true;
                }
                jumpToEl(hit.id, hit.el, true);
                return true;
            },
        });

        void load();
    });

    onCleanup(() => {
        disposed = true;
        ac?.abort();
        usagesCtl?.dispose();
        usagesCtl = null;
        citeHoverCtl?.dispose();
        citeHoverCtl = null;
        props.onUsageIndex?.(null);
        usageIndex = null;
        window.clearTimeout(flashTimer);
        flashEl?.classList.remove("cite-flash");
        flashEl = null;
        geom.dispose();
        if (readyReported) props.onDispose?.(handle);
    });

    createEffect(() => {
        if (props.zoom) {
            bodyEl.style.fontSize = `${zoomToFontPx(props.zoom)}px`;
            geom.invalidate();
        }
    });

    createEffect(() => {
        onPaneScroll(scrollEl, () => props.onScroll?.());
    });

    return (
        <div
            ref={(el) => (scrollEl = el)}
            class="pane pane-html pane-dom"
            tabindex="0"
            classList={{ active: !!props.active }}
            data-side={props.side}
            onPointerDown={() => props.onActivate?.()}
        >
            <div ref={(el) => (bodyEl = el)} class="pane-html-body" />
            <Show when={card()}>
                {(c) => (
                    <CiteCard
                        rect={c().rect}
                        onCardEnter={() => citeHoverCtl?.cardEnter()}
                        onCardLeave={() => citeHoverCtl?.cardLeave()}
                    >
                        <CiteCardBody
                            meta={() => props.citeMeta?.(c().id)}
                            kept={props.citeKept?.(c().id)}
                            onShowUsages={
                                usageIndex?.forEl(c().target)
                                    ? () => usagesCtl?.openFor(c().target)
                                    : undefined
                            }
                            usagesCount={
                                usageIndex?.forEl(c().target)?.sites.length
                            }
                            onToggleKeep={
                                props.onToggleKeep
                                    ? () =>
                                          props.onToggleKeep?.(
                                              c().id,
                                              keepPayload(c()),
                                          )
                                    : undefined
                            }
                            onJump={() => {
                                jumpToEl(c().id, c().target, true);
                            }}
                        >
                            {c().clone}
                        </CiteCardBody>
                    </CiteCard>
                )}
            </Show>
            <Show when={ucard()}>
                {(u) => (
                    <UsagesCard
                        rect={u().rect}
                        entry={u().entry}
                        onCardEnter={() => usagesCtl?.cardEnter()}
                        onCardLeave={() => usagesCtl?.cardLeave()}
                        onJump={(s) => jumpToUsage(s)}
                        onJumpTarget={() => {
                            const tg = u().entry.target;
                            if (tg.el?.isConnected)
                                jumpToEl(tg.id, tg.el, true);
                        }}
                    />
                )}
            </Show>
            <Show when={phase() === "loading"}>
                <div class="pane-veil">
                    <div
                        class="spinner"
                        role="status"
                        aria-label={t.pane.loading}
                    />
                </div>
            </Show>
            <Show when={phase() === "error"}>
                <div
                    class="pane-veil pane-error"
                    style={{ "flex-direction": "column", gap: "8px" }}
                >
                    <span>{colonJoin(t.pane.loadFailed, errMsg())}</span>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={() => void load()}
                    >
                        {t.reader.retry}
                    </button>
                </div>
            </Show>
        </div>
    );
}
