// DomPane —— arxiv_html 链阅读窗格（复用 useChunkPaneHost；单一悬停路由驱动统一 CiteCard 与 UsagesCard）。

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
import {
    attachHoverCard,
    clampRectToViewport,
    type HoverCardCtl,
} from "../cards/PopoverCard";
import {
    buildUsageIndex,
    fillPairZh,
    totalUsageHits,
    usageDestOf,
    type UsageDest,
    type UsageEntry,
    type UsageIndex,
    type UsageSite,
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
const HOVER_USAGE_KINDS = new Set<UsageEntry["target"]["kind"]>([
    "figure",
    "table",
    "bib",
]);
const TAP_USAGE_KINDS = new Set<UsageEntry["target"]["kind"]>([
    "figure",
    "table",
    "bib",
    "equation",
    "theorem",
]);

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

const targetRect = (host: HTMLElement) => {
    const cap = host.querySelector("figcaption");
    return clampRectToViewport((cap ?? host).getBoundingClientRect());
};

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
    let hoverCtl: HoverCardCtl | null = null;

    const isSideCardOpen = () => {
        const cur = props.overlay?.activeCard();
        return cur != null && cur.side === props.side;
    };

    const closeCard = () => {
        hoverCtl?.clearTimers();
        if (isSideCardOpen()) props.overlay?.closeCardForSide(props.side);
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
            host.scrollToEl(el);
            host.flash(el);
        });
        props.onDestJump?.(usageDestOf(site), pair.pre, pair.post);
    };

    const openUsages = (
        target: Element | string | null,
        anchor?: Element | null,
    ): boolean => {
        const ov = props.overlay;
        if (!ov || !usageIndex) return false;
        const entry =
            typeof target === "string"
                ? usageIndex.forId(target)
                : usageIndex.forEl(target);
        const hostEl = entry?.target.el ?? null;
        if (!entry || !hostEl) return false;
        const trig = (anchor ?? hostEl) as HTMLElement;
        fillPairZh(entry, props.pairUsageIndex?.());
        ov.setCard({
            kind: "usages",
            side: props.side,
            via: "tap",
            triggerEl: trig,
            scrollEl: host.scrollEl,
            rect:
                anchor && anchor.isConnected
                    ? (anchor.getClientRects()[0] ??
                      anchor.getBoundingClientRect())
                    : targetRect(hostEl),
            entry,
            onCardEnter: () => hoverCtl?.cardEnter(),
            onCardLeave: () => hoverCtl?.cardLeave(),
            onDismiss: () => hoverCtl?.reset(),
            onJump: (s) => jumpToUsage(s),
            onJumpTarget: () => {
                const tg = entry.target;
                if (tg.el?.isConnected) jumpToEl(tg.id, tg.el, true);
            },
        });
        hoverCtl?.markOpened(trig, hostEl);
        return true;
    };

    const openDomCard = (
        a: Element,
        id: string,
        bibEl: HTMLElement,
        via: "hover" | "tap" | "focus" | "cmd" = "tap",
    ) => {
        const ov = props.overlay;
        if (!ov) return;
        const uEntry = usageIndex?.forEl(bibEl);
        const token = ov.setCard({
            kind: "cite",
            side: props.side,
            via,
            triggerEl: a,
            scrollEl: host.scrollEl,
            rect: a.getClientRects()[0] ?? a.getBoundingClientRect(),
            refKey: id,
            onCardEnter: () => hoverCtl?.cardEnter(),
            onCardLeave: () => hoverCtl?.cardLeave(),
            onDismiss: () => hoverCtl?.reset(),
            onShowUsages: uEntry ? () => openUsages(bibEl, a) : undefined,
            usagesCount: () => (uEntry ? totalUsageHits(uEntry) : undefined),
            onJump: () => {
                ov.closeCardByToken(token);
                jumpToEl(id, bibEl, true);
            },
        });
        hoverCtl?.markOpened(a);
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
        openCiteCard: (anchor) => {
            const a = anchorOf(anchor);
            if (!a) return false;
            const hit = anchorTarget(a);
            if (!hit) return false;
            const bib = bibOf(hit.el);
            if (!bib) return false;
            openDomCard(a, hit.id, bib, "cmd");
            return true;
        },
        openUsagesFor: (target, anchor) => openUsages(target, anchor),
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
                return openUsages(hit.el, a);
            }
            const entry = usageIndex?.forEl(el);
            const targetEl = entry?.target.el ?? null;
            if (!entry || !targetEl) return false;
            if (
                entry.target.kind === "section" &&
                !sectionTitleHit(targetEl, el)
            )
                return false;
            return openUsages(el, el);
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

    const armTargets = (root: HTMLElement) => {
        if (!usageIndex) return;
        for (const e of usageIndex.entries) {
            const el = e.target.el;
            if (!el || !root.contains(el)) continue;
            if (
                HOVER_USAGE_KINDS.has(e.target.kind) ||
                TAP_USAGE_KINDS.has(e.target.kind)
            ) {
                if (el.tabIndex < 0) el.tabIndex = 0;
                el.classList.add("insp-t");
            }
        }
    };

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
            armTargets(body);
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

        type DomHoverHit =
            | { lane: "bib"; a: Element; id: string; bib: HTMLElement }
            | { lane: "usage"; entry: UsageEntry };

        hoverCtl = attachHoverCard<DomHoverHit>({
            surfaceEl: body,
            hostEl: scroller,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            overlay: props.overlay,
            isOpen: isSideCardOpen,
            resolve(target, via, isTouch) {
                const a = anchorOf(target);
                if (a) {
                    const hit = anchorTarget(a);
                    if (!hit) return null;
                    const bib = bibOf(hit.el);
                    if (!bib) return null;
                    return {
                        key: a,
                        payload: { lane: "bib", a, id: hit.id, bib },
                    };
                }
                const entry = usageIndex?.forEl(target as Element | null);
                const hostEl = entry?.target.el ?? null;
                if (!entry || !hostEl) return null;
                const allowed =
                    via === "tap" && isTouch
                        ? TAP_USAGE_KINDS
                        : HOVER_USAGE_KINDS;
                if (!allowed.has(entry.target.kind)) return null;
                return { key: hostEl, payload: { lane: "usage", entry } };
            },
            onOpen(hit, trig, via) {
                if (hit.lane === "bib") {
                    openDomCard(hit.a, hit.id, hit.bib, via);
                    return;
                }
                const hostEl = hit.entry.target.el;
                if (hostEl) openUsages(hostEl, trig);
            },
            onClose: closeCard,
            onClick(e, isTouch, hit) {
                const a = anchorOf(e.target);
                if (!a) {
                    if (isTouch && hit?.payload.lane === "usage") {
                        return false;
                    }
                    if (
                        !hit &&
                        e.target instanceof Element &&
                        props.overlay?.matchesTrigger(e.target, isTouch)
                    ) {
                        return true;
                    }
                    if (isSideCardOpen()) closeCard();
                    return true;
                }
                e.preventDefault();
                const targetHit = anchorTarget(a);
                if (!targetHit) {
                    if (isSideCardOpen()) closeCard();
                    return true;
                }
                const bib = bibOf(targetHit.el);
                if (isTouch && e.detail !== 0 && bib) {
                    hoverCtl?.clearTimers();
                    openDomCard(a, targetHit.id, bib, "tap");
                    return true;
                }
                jumpToEl(targetHit.id, targetHit.el, true);
                return true;
            },
        });

        void load();
    });

    onCleanup(() => {
        disposed = true;
        ac?.abort();
        hoverCtl?.dispose();
        hoverCtl = null;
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
