// DomPane —— arxiv_html 链阅读窗格（复用 useChunkPaneHost，卡片统一经 overlayHost 渲染）。

import {
    createEffect,
    createMemo,
    createSignal,
    onCleanup,
    onMount,
    Show,
} from "solid-js";

import type { DocId, Pos } from "../logic/alignment";
import { sanitizeDomHtml } from "../logic/markdown";
import { linkifyArxivText } from "../logic/arxivLinkify";
import { externalLinksBlank } from "../logic/paneUtils";
import { forEachSliced } from "../logic/sync";
import { attachHoverCard, type HoverCardCtl } from "../cards/PopoverCard";
import {
    attachUsages,
    buildUsageIndex,
    usageDestOf,
    type UsageDest,
    type UsageIndex,
    type UsageSite,
    type UsagesCtl,
} from "../cite/usages";
import type { OverlayHost } from "../state/overlayHost";
import type { DomPaneHandle } from "./handles";
import { useChunkPaneHost } from "./useChunkPaneHost";
import { errText, type DualChunk } from "../../api/client";
import { colonJoin, t } from "../../i18n";

export type { DomPaneHandle };

export interface DomPaneProps {
    side: DocId;
    url: string;
    zoom?: string;
    currentArxivId?: string | null;
    active?: boolean;
    overlay?: OverlayHost;
    onReady?(h: DomPaneHandle): void;
    onDispose?(h: DomPaneHandle): void;
    onActivate?(): void;
    onScroll?(): void;
    onNavBegin?(): void;
    onDestJump?(dest: unknown, pre: Pos, post: Pos): void;
    chunks?: DualChunk[];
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
    const [phase, setPhase] = createSignal<"loading" | "ready" | "error">(
        "loading",
    );
    const [errMsg, setErrMsg] = createSignal("");

    const host = useChunkPaneHost({
        kind: "dom",
        side: () => props.side,
        zoom: () => props.zoom,
        currentArxivId: () => props.currentArxivId,
        isReady: () => phase() === "ready",
        onScroll: () => props.onScroll?.(),
    });

    let usageIndex: UsageIndex | null = null;
    let usagesCtl: UsagesCtl | null = null;
    let citeHoverCtl: HoverCardCtl | null = null;

    const isSideCiteOpen = () => {
        const cur = props.overlay?.activeCard();
        return cur?.kind === "cite" && cur.side === props.side;
    };

    const closeCard = () => {
        citeHoverCtl?.clearTimers();
        if (isSideCiteOpen()) props.overlay?.closeCardForSide(props.side);
    };

    const seqMap = createMemo(() => {
        const m = new Map<string, number>();
        for (const c of props.chunks ?? []) {
            if (c.chunk_id != null) m.set(c.chunk_id, Number(c.seq));
        }
        return m;
    });
    const seqOf = (key: string): number | null => seqMap().get(key) ?? null;

    const anchorTarget = (
        a: Element,
    ): { id: string; el: HTMLElement } | null => {
        const body = host.bodyEl;
        if (!body) return null;
        const href = a.getAttribute("href") ?? "";
        if (!href.startsWith("#")) return null;
        let id = href.slice(1);
        try {
            id = decodeURIComponent(id);
        } catch {
            /* keep raw */
        }
        const el = body.querySelector<HTMLElement>(`#${CSS.escape(id)}`);
        return el ? { id, el } : null;
    };
    const bibOf = (el: HTMLElement): HTMLElement | null =>
        el.matches("li.ltx_bibitem, .ltx_bibitem")
            ? el
            : el.closest<HTMLElement>("li.ltx_bibitem, .ltx_bibitem");
    const anchorOf = (target: EventTarget | null): Element | null =>
        (target as Element | null)?.closest?.("a[href^='#']") ?? null;

    const jumpToEl = (
        id: string,
        el: HTMLElement,
        record: boolean,
    ): { pre: Pos; post: Pos } => {
        const pair = host.capturePair(() => {
            if (record) props.onNavBegin?.();
            closeCard();
            usagesCtl?.close();
            host.scrollToEl(el);
            host.flash(el);
        });
        if (record) props.onDestJump?.(id, pair.pre, pair.post);
        return pair;
    };

    const jumpToUsage = (site: UsageSite) => {
        const a = site.anchors[0];
        const el = a?.el as HTMLElement | undefined;
        if (!a || !el?.isConnected) return;
        const pair = host.capturePair(() => {
            props.onNavBegin?.();
            closeCard();
            usagesCtl?.close();
            host.scrollToEl(el);
            host.flash(el);
        });
        props.onDestJump?.(usageDestOf(site), pair.pre, pair.post);
    };

    const openDomCard = (a: Element, id: string, bibEl: HTMLElement) => {
        const ov = props.overlay;
        if (!ov) return;
        usagesCtl?.close();
        const clone = bibEl.cloneNode(true) as HTMLElement;
        clone.removeAttribute("id");
        for (const n of clone.querySelectorAll("[id]")) n.removeAttribute("id");
        for (const n of clone.querySelectorAll("a")) n.removeAttribute("href");
        citeHoverCtl?.markOpened(a);
        const uEntry = usageIndex?.forEl(bibEl);
        const token = ov.setCard({
            kind: "cite",
            side: props.side,
            rect: a.getClientRects()[0] ?? a.getBoundingClientRect(),
            dest: id,
            keepKey: id,
            clone,
            onCardEnter: () => citeHoverCtl?.cardEnter(),
            onCardLeave: () => citeHoverCtl?.cardLeave(),
            onClose: (rf) => citeHoverCtl?.close(rf),
            onShowUsages: uEntry ? () => usagesCtl?.openFor(bibEl) : undefined,
            usagesCount: uEntry?.sites.length,
            onJump: () => {
                ov.closeCardByToken(token);
                jumpToEl(id, bibEl, true);
            },
        });
    };

    const sectionTitleHit = (hostEl: Element, el: Element) => {
        const ti = el.closest(".ltx_title, h1, h2, h3, h4, h5, h6");
        return ti != null && hostEl.contains(ti);
    };

    const handle: DomPaneHandle = host.extendHandle<DomPaneHandle>({
        kind: "dom",
        gotoAnchor: (id) => {
            const el = host.bodyEl?.querySelector<HTMLElement>(
                `#${CSS.escape(id)}`,
            );
            return el ? jumpToEl(id, el, false) : null;
        },
        jumpAnchor: (id) => {
            const el = host.bodyEl?.querySelector<HTMLElement>(
                `#${CSS.escape(id)}`,
            );
            return el ? jumpToEl(id, el, true) : null;
        },
        openUsagesFor: (target, anchor) =>
            usagesCtl?.openFor(target, anchor) ?? false,
        usageIndex: () => usageIndex ?? undefined,
        mirrorDest: (dest) => {
            const body = host.bodyEl;
            if (!body) return null;
            const d = dest as UsageDest | string;
            if (typeof d === "string") return handle.gotoAnchor(d);
            if (d && d.u === 1 && typeof d.id === "string") {
                const el = (() => {
                    const e = usageIndex?.forId(d.id!);
                    if (!e) return null;
                    const flat = e.sites
                        .flatMap((s) => s.anchors)
                        .filter((a) => a.el)
                        .sort((a, b) => a.ord - b.ord);
                    return (
                        (flat[d.ord ?? 0]?.el as HTMLElement | undefined) ??
                        null
                    );
                })();
                if (el) {
                    return host.capturePair(() => {
                        host.scrollToEl(el);
                        host.flash(el);
                    });
                }
                if (typeof d.chunkOrd === "number" && d.chunkOrd >= 0) {
                    const c =
                        body.querySelectorAll<HTMLElement>("[data-chunk]")[
                            d.chunkOrd
                        ];
                    if (c) return host.capturePair(() => host.scrollToEl(c));
                }
            }
            return null;
        },
        inspectAt: (x, y) => {
            const body = host.bodyEl;
            if (!body) return false;
            const el = body.ownerDocument.elementFromPoint(x, y);
            if (!el || !body.contains(el)) return false;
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
            const targetEl = entry?.target.el ?? null;
            if (!entry || !targetEl) return false;
            if (
                entry.target.kind === "section" &&
                !sectionTitleHit(targetEl, el)
            )
                return false;
            return usagesCtl?.openFor(el, el) ?? false;
        },
        inspectDestAt: (x, y) => {
            const body = host.bodyEl;
            if (!body) return null;
            const el = body.ownerDocument.elementFromPoint(x, y);
            if (!el || !body.contains(el)) return null;
            const a = anchorOf(el);
            if (a) {
                const hit = anchorTarget(a);
                return hit ? { dest: hit.id } : null;
            }
            const entry = usageIndex?.forEl(el);
            const targetEl = entry?.target.el ?? null;
            if (!entry || !targetEl) return null;
            if (
                entry.target.kind === "section" &&
                !sectionTitleHit(targetEl, el)
            )
                return null;
            return { dest: entry.target.id };
        },
    });

    let disposed = false;
    let readyReported = false;
    let ac: AbortController | null = null;

    const load = async (): Promise<boolean> => {
        const body = host.bodyEl;
        if (!body) return false;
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
            body.replaceChildren();
            await forEachSliced(
                nodes,
                (n) => {
                    body.append(n);
                    setPhase("ready");
                },
                () => disposed || ctl.signal.aborted,
            );
            if (disposed || ctl.signal.aborted) return false;
            host.geom.rebind();
            usageIndex = buildUsageIndex(body, { seqOf });
            props.onUsageIndex?.(usageIndex);
            usagesCtl?.armTargets(body);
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
        const scroller = host.scrollEl;
        const body = host.bodyEl;
        if (!scroller || !body) return;

        usagesCtl = attachUsages(
            { el: scroller, bodyEl: () => body },
            {
                source: () => usageIndex ?? undefined,
                pairIndex: () => props.pairUsageIndex?.(),
                onWillOpen: closeCard,
                open: (p) => {
                    props.overlay?.setCard({
                        kind: "usages",
                        side: props.side,
                        rect: p.rect,
                        entry: p.entry,
                        onCardEnter: () => usagesCtl?.cardEnter(),
                        onCardLeave: () => usagesCtl?.cardLeave(),
                        onClose: (rf) => usagesCtl?.close(rf),
                        onJump: (s) => jumpToUsage(s),
                        onJumpTarget: () => {
                            const tg = p.entry.target;
                            if (tg.el?.isConnected)
                                jumpToEl(tg.id, tg.el, true);
                        },
                    });
                },
                close: () => {
                    if (props.overlay?.activeCard()?.kind === "usages") {
                        props.overlay.closeCardForSide(props.side);
                    }
                },
            },
        );

        type BibHit = { a: Element; id: string; bib: HTMLElement };
        citeHoverCtl = attachHoverCard<BibHit>({
            surfaceEl: body,
            hostEl: scroller,
            scrollEl: scroller,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            isOpen: isSideCiteOpen,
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
                    if (isSideCiteOpen()) closeCard();
                    return true;
                }
                e.preventDefault();
                const hit = anchorTarget(a);
                if (!hit) {
                    if (isSideCiteOpen()) closeCard();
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
        props.overlay?.closeCardForSide(props.side);
        props.onUsageIndex?.(null);
        usageIndex = null;
        if (readyReported) props.onDispose?.(handle);
        host.detach();
    });

    return (
        <div
            ref={host.setScrollEl}
            class="pane pane-html pane-dom"
            tabindex="0"
            classList={{ active: !!props.active }}
            data-side={props.side}
            onPointerDown={() => props.onActivate?.()}
        >
            <div ref={host.setBodyEl} class="pane-html-body" />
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
