/**
 * PDF 悬浮卡片控制器（CiteCard 与 UsagesCard）：基于 attachHoverCard 管理悬停与点击交互，
 * 按需触发 pdfDestIndex.ensureAllPages() 并为链接注解补充 aria-label。
 */

import { createEffect, createSignal, onCleanup } from "solid-js";
import {
    citeAnchorOf,
    destLineText,
    destOf,
    type PdfPageDivOf,
} from "./pdfAnchors";
import { colOf } from "../logic/alignment";
import { classifyDestName } from "../logic/paneUtils";
import {
    extractBibAtDest,
    extractRefIds,
    type BibEntry,
    type CiteIndex,
    type PdfDocLike,
    type RefMeta,
} from "../cite/citations";
import {
    formatTargetLabel,
    mergeHits,
    type UsageEntry,
    type UsageKind,
    type UsageSite,
} from "../cite/usages";
import {
    isTlxsDest,
    type DestSite,
    type PdfDestIndex,
    type SiteContext,
} from "./pdfDestIndex";
import type { PdfSession } from "./pdfSession";
import {
    attachHoverCard,
    type HoverCardCtl,
    type RectLike,
} from "../cards/PopoverCard";
import type { KeptRef } from "../../api/client";
import { currentLang, fmt, t } from "../../i18n";

export interface CardState {
    rect: DOMRect;
    dest: string;
    entry?: BibEntry;
    loading: boolean;
    notFound: boolean;
    seq: number;
}

export interface UcardState {
    rect: RectLike;
    entry: UsageEntry;
    seq: number;
}

export interface PdfCardsDeps {
    session(): PdfSession | null;
    paneEl(): HTMLElement;
    pdfDoc(): PdfDocLike | null;
    destIndex: PdfDestIndex;
    pageDiv: PdfPageDivOf;
    citeIndex(): CiteIndex | undefined;
    citeMeta(key: string): RefMeta | undefined;
}

export interface PdfCards {
    card(): CardState | null;
    ucard(): UcardState | null;
    usageJumps(): { page: number; y: number }[];
    curAnchor(): Element | null;
    openCard(a: Element): void;
    openUsagesFor(
        target: Element | string | null,
        anchor: Element | null,
        at?: RectLike,
    ): boolean;
    citeKey(c: CardState): string;
    keepPayload(c: CardState): KeptRef;
    closeCard(): void;
    closeUcard(): void;
    closeAll(): void;
    onCardEnter(): void;
    onCardLeave(): void;
}

const USAGE_HOVER = new Set(["figure", "table", "equation", "theorem"]);

const sortDestSites = (sites: readonly DestSite[]): DestSite[] =>
    [...sites].sort((a, b) => {
        if (a.page !== b.page) return a.page - b.page;
        const ca = colOf({ page: a.page, fraction: a.frac ?? 0, x: a.fx });
        const cb = colOf({ page: b.page, fraction: b.frac ?? 0, x: b.fx });
        if (ca !== cb) return ca - cb;
        const fa = a.frac ?? 0;
        const fb = b.frac ?? 0;
        if (fa !== fb) return fa - fb;
        return (a.fx ?? 0) - (b.fx ?? 0);
    });

export const usePdfCards = (deps: PdfCardsDeps): PdfCards => {
    const [card, setCard] = createSignal<CardState | null>(null);
    const [ucard, setUcard] = createSignal<UcardState | null>(null);
    let usageJumps: { page: number; y: number }[] = [];
    let cardSeq = 0;
    let ucardSeq = 0;
    let hoverCtl: HoverCardCtl | null = null;

    const closeCard = () => setCard(null);
    const closeUcard = () => {
        ucardSeq++;
        setUcard(null);
    };
    const closeAll = () => {
        hoverCtl?.clearTimers();
        ucardSeq++;
        setCard(null);
        setUcard(null);
    };

    const bumpCard = (seq: number, patch: Partial<CardState>) =>
        setCard((c) => (c && c.seq === seq ? { ...c, ...patch } : c));

    const openCard = (a: Element) => {
        if (!a.isConnected) return;
        const dest = destOf(a);
        if (!dest || !dest.startsWith("cite.")) return;
        closeUcard();
        const entry = deps.citeIndex()?.lookup(dest);
        const seq = ++cardSeq;
        hoverCtl?.markOpened(a);
        setCard({
            rect: a.getClientRects()[0] ?? a.getBoundingClientRect(),
            dest,
            entry,
            loading: !entry,
            notFound: false,
            seq,
        });
        if (entry) return;
        const doc = deps.pdfDoc();
        if (!doc) {
            bumpCard(seq, { loading: false, notFound: true });
            return;
        }
        void extractBibAtDest(doc, dest)
            .then((hit) => {
                if (!hit) {
                    bumpCard(seq, { loading: false, notFound: true });
                    return;
                }
                const ids = extractRefIds(hit.text);
                bumpCard(seq, {
                    loading: false,
                    entry: {
                        key: dest.slice(5),
                        order: 0,
                        label: "",
                        text: hit.text,
                        ...ids,
                    },
                });
            })
            .catch(() => bumpCard(seq, { loading: false, notFound: true }));
    };

    const resolveLabel = (
        destName: string,
        kind: UsageKind,
        key: string,
        anchor: Element | null,
        contexts: readonly (SiteContext | null)[] | null,
    ): string => {
        if (kind === "bib") {
            return deps.citeIndex()?.lookup(destName)?.label || key;
        }
        const isZh = currentLang() === "zh";
        const pt = deps.destIndex.destPoint.get(destName);
        const targetLine = pt
            ? destLineText(deps.pageDiv, pt.page, pt.frac, pt.fx ?? undefined)
            : "";
        const anchorRaw =
            anchor?.textContent?.replace(/\s+/g, " ").trim() ?? "";
        const seenAnchor = new Set<string>();
        const siteAnchors: string[] = [];
        for (const c of contexts ?? []) {
            const s = c?.anchorText.trim();
            if (s && !seenAnchor.has(s)) {
                seenAnchor.add(s);
                siteAnchors.push(s);
            }
        }
        const cands = anchor
            ? [...siteAnchors, anchorRaw, targetLine]
            : [targetLine, ...siteAnchors];
        const bare = formatTargetLabel(destName, kind, null, isZh);
        for (const c of cands) {
            if (!c) continue;
            const formatted = formatTargetLabel(destName, kind, c, isZh);
            if (formatted !== bare) return formatted;
        }
        return bare;
    };

    const buildUsageEntry = (
        destName: string,
        key: string,
        anchor: Element | null,
        contexts: readonly (SiteContext | null)[] | null,
        ordered?: readonly DestSite[],
    ): { entry: UsageEntry; jumps: { page: number; y: number }[] } => {
        const rawSites =
            ordered ??
            sortDestSites(deps.destIndex.destSites.get(destName) ?? []);
        const kind = classifyDestName(destName);
        const label = resolveLabel(destName, kind, key, anchor, contexts);
        const sites: UsageSite[] = [];
        const jumps: { page: number; y: number }[] = [];
        const seenBySent = new Map<string, number>();

        rawSites.forEach((s, i) => {
            const ctx = contexts?.[i] ?? null;
            const anchorRec = {
                id: destName,
                ord: i,
                chunkOrd: -1,
                charOff: -1,
                seq: null,
            };
            if (ctx?.text) {
                const dk = `${s.page}\0${ctx.text}`;
                const existingIdx = seenBySent.get(dk);
                if (existingIdx != null) {
                    const existing = sites[existingIdx]!;
                    existing.anchors.push(anchorRec);
                    if (ctx.hits.length) {
                        existing.hits = mergeHits(
                            [...(existing.hits ?? []), ...ctx.hits],
                            existing.text.length,
                        );
                    }
                    return;
                }
                seenBySent.set(dk, sites.length);
            }
            const text =
                ctx?.text ||
                (s.frac != null
                    ? destLineText(deps.pageDiv, s.page, s.frac, s.fx).slice(
                          0,
                          140,
                      ) || "…"
                    : "…");
            const order = sites.length;
            jumps.push({ page: s.page, y: s.y });
            sites.push({
                text,
                zhText: null,
                page: s.page,
                hits: ctx?.hits.length ? ctx.hits : undefined,
                anchors: [anchorRec],
                block: null,
                order,
                seq: null,
            });
        });

        return {
            jumps,
            entry: {
                target: {
                    kind,
                    el: null,
                    id: destName,
                    label,
                },
                sites,
            },
        };
    };

    const openUsagesFor = (
        target: Element | string | null,
        anchor: Element | null,
        at?: RectLike,
    ): boolean => {
        const raw =
            typeof target === "string"
                ? target
                : ((target as Element | null)?.id ?? "");
        const key = raw.startsWith("cite.") ? raw.slice(5) : raw;
        if (!key) return false;
        const cands = raw.includes(".")
            ? [raw]
            : [`cite.${key}`, `bib.${key}`, key];
        const destName =
            cands.find((d) => deps.destIndex.destSites.get(d)?.length) ??
            cands.find((d) => deps.destIndex.destNames.has(d)) ??
            cands[0]!;
        const a = anchor as HTMLElement | null;
        const rect =
            at ??
            (a?.isConnected
                ? (a.getClientRects()[0] ?? a.getBoundingClientRect())
                : (deps.session()?.viewer.container.getBoundingClientRect() ??
                  null));
        if (!rect) return false;

        closeCard();
        hoverCtl?.markOpened(anchor);
        const seq = ++ucardSeq;
        const built = buildUsageEntry(destName, key, anchor, null);
        usageJumps = built.jumps;
        setUcard({ rect, entry: built.entry, seq });

        // 首屏对已知站点立即并行抽句，不阻塞在 ensureAllPages 上；补扫若发现新站点再刷新一帧
        const snapDest = destName;
        let hydratedGen = 0;
        const sitesSig = (list: readonly DestSite[]) =>
            list
                .map((s) => `${s.page}:${s.y}:${s.frac ?? ""}:${s.fx ?? ""}`)
                .join("|");
        const hydrateWith = async (ordered: readonly DestSite[]) => {
            if (!ordered.length) return;
            const myGen = ++hydratedGen;
            const contexts = await deps.destIndex.extractSiteContexts(ordered);
            if (seq !== ucardSeq || myGen !== hydratedGen) return;
            const cur = ucard();
            if (!cur || cur.seq !== seq || cur.entry.target.id !== snapDest)
                return;
            const refreshed = buildUsageEntry(
                snapDest,
                key,
                anchor,
                contexts,
                ordered,
            );
            usageJumps = refreshed.jumps;
            setUcard({ rect: cur.rect, entry: refreshed.entry, seq });
        };
        const initialOrdered = sortDestSites(
            deps.destIndex.destSites.get(snapDest) ?? [],
        );
        const initialSig = sitesSig(initialOrdered);
        void hydrateWith(initialOrdered);
        // eslint-disable-next-line solid/reactivity -- 异步补扫完成回调，现读当前 ucard 快照
        void (async () => {
            await deps.destIndex.ensureAllPages({ needSeq: false });
            if (seq !== ucardSeq) return;
            const allOrdered = sortDestSites(
                deps.destIndex.destSites.get(snapDest) ?? [],
            );
            if (sitesSig(allOrdered) === initialSig) return;
            await hydrateWith(allOrdered);
        })();
        return true;
    };

    const citeKey = (c: CardState) => c.entry?.key ?? c.dest.slice(5);
    const keepPayload = (c: CardState): KeptRef => {
        const e = c.entry;
        return {
            label: e?.label || undefined,
            text: e?.text || undefined,
            arxivId: e?.arxivId,
            doi: e?.doi,
            meta: deps.citeMeta(citeKey(c)),
        };
    };

    createEffect(() => {
        const s = deps.session();
        if (!s || !s.loaded()) return;
        const container = s.viewer.container;
        const paneEl = deps.paneEl();

        type LaneHit =
            | { lane: "bib"; anchor: Element; dest: string }
            | { lane: "usage"; anchor: Element | null; dest: string };

        const destLane = (a: Element): "bib" | "usage" | null => {
            const dest = destOf(a);
            if (!dest) return null;
            const kind = classifyDestName(dest);
            if (kind === "bib") return "bib";
            return USAGE_HOVER.has(kind) ? "usage" : null;
        };

        const ctl = attachHoverCard<LaneHit>({
            surfaceEl: container,
            hostEl: paneEl,
            scrollEl: container,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            isOpen: () => card() != null || ucard() != null,
            captureClick: true,
            resolve(target) {
                const a = citeAnchorOf(target);
                if (!a) return null;
                const lane = destLane(a);
                const dest = destOf(a);
                if (!lane || !dest) return null;
                return { key: a, payload: { lane, anchor: a, dest } };
            },
            onOpen(hit) {
                if (hit.lane === "bib") openCard(hit.anchor);
                else openUsagesFor(hit.dest, hit.anchor);
            },
            onClose: closeAll,
            onClick(e, isTouch, hit) {
                const a = citeAnchorOf(e.target);
                if (!a) {
                    if (card() || ucard()) closeAll();
                    return true;
                }
                if (isTouch && e.detail !== 0 && hit) {
                    e.stopPropagation();
                    e.preventDefault();
                    ctl.clearTimers();
                    if (hit.payload.lane === "bib")
                        openCard(hit.payload.anchor);
                    else openUsagesFor(hit.payload.dest, hit.payload.anchor);
                    return true;
                }
                closeAll();
                return true;
            },
        });
        hoverCtl = ctl;

        s.eventBus.on("scalechanging", closeAll);
        s.eventBus.on("pagesdestroy", closeAll);

        const labelAnchor = (a: HTMLAnchorElement) => {
            const dest = destOf(a);
            if (!dest || isTlxsDest(dest)) return;
            deps.destIndex.destNames.add(dest);
            if (a.hasAttribute("aria-label") || !dest.startsWith("cite."))
                return;
            const entry = deps.citeIndex()?.lookup(dest);
            a.setAttribute(
                "aria-label",
                fmt(t.cite.linkAria, { n: entry?.label ?? dest.slice(5) }),
            );
        };
        const ANCHOR_SEL = "section.linkAnnotation a[href^='#']";
        const scanAnnotRoot = (root: Element | null | undefined) => {
            if (!root) return;
            for (const a of root.querySelectorAll<HTMLAnchorElement>(
                ANCHOR_SEL,
            ))
                labelAnchor(a);
        };
        const onAnnotLayerRendered = (e?: {
            source?: {
                div?: HTMLElement | null;
                annotationLayer?: { div?: HTMLElement | null } | null;
            };
        }) => {
            scanAnnotRoot(e?.source?.annotationLayer?.div ?? e?.source?.div);
        };
        // 先扫已渲染批注层，再订阅单页事件覆盖后续挂载页
        scanAnnotRoot(container);
        s.eventBus.on("annotationlayerrendered", onAnnotLayerRendered);

        onCleanup(() => {
            ctl.dispose();
            if (hoverCtl === ctl) hoverCtl = null;
            s.eventBus.off("scalechanging", closeAll);
            s.eventBus.off("pagesdestroy", closeAll);
            s.eventBus.off("annotationlayerrendered", onAnnotLayerRendered);
        });
    });

    return {
        card,
        ucard,
        usageJumps: () => usageJumps,
        curAnchor: () => hoverCtl?.curTrigger() ?? null,
        openCard,
        openUsagesFor,
        citeKey,
        keepPayload,
        closeCard,
        closeUcard,
        closeAll,
        onCardEnter: () => hoverCtl?.cardEnter(),
        onCardLeave: () => hoverCtl?.cardLeave(),
    };
};
