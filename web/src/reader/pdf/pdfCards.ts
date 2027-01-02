/**
 * PDF 悬浮卡片控制器（CiteCard 与 UsagesCard）：经 overlayHost 统一渲染，
 * 零本地卡片 signal、零 extractBibAtDest、零 tlxs 过滤，按需触发 pdfDestIndex.ensureAllPages()。
 */

import { createEffect, onCleanup } from "solid-js";
import {
    citeAnchorOf,
    destLineText,
    destOf,
    type PdfPageDivOf,
} from "./pdfAnchors";
import { colOf, type DocId } from "../logic/alignment";
import { classifyDestName } from "../logic/paneUtils";
import { canonCiteKey, type BibIndex } from "../cite/citations";
import {
    formatTargetLabel,
    mergeHits,
    type UsageEntry,
    type UsageKind,
    type UsageSite,
} from "../cite/usages";
import {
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
import type { OverlayHost } from "../state/overlayHost";
import { currentLang, fmt, t } from "../../i18n";

export interface PdfCardsDeps {
    side: DocId;
    session(): PdfSession | null;
    paneEl(): HTMLElement;
    destIndex: PdfDestIndex;
    pageDiv: PdfPageDivOf;
    bibIndex(): BibIndex | undefined;
    bibSource?(): string | undefined;
    overlay?: OverlayHost;
}

export interface PdfCards {
    openCard(
        a: Element,
        via?: "hover" | "tap" | "focus" | "cmd",
    ): boolean;
    openUsagesFor(
        target: Element | string | null,
        anchor: Element | null,
        at?: RectLike,
    ): boolean;
    hasOpenCard(): boolean;
    closeAll(): void;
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

export const dedupeDestSites = (
    sites: readonly DestSite[] | undefined,
): DestSite[] => {
    if (!sites?.length) return [];
    const sorted = sortDestSites(sites);
    const byPage = new Map<number, DestSite[]>();
    const out: DestSite[] = [];
    for (const s of sorted) {
        let bucket = byPage.get(s.page);
        if (!bucket) {
            bucket = [];
            byPage.set(s.page, bucket);
        }
        const fKey = Math.round((s.frac ?? 0) * 1000);
        const xKey = Math.round((s.fx ?? 0) * 1000);
        const dup = bucket.some((prev) => {
            if (
                Math.round((prev.frac ?? 0) * 1000) === fKey &&
                Math.round((prev.fx ?? 0) * 1000) === xKey
            ) {
                return true;
            }
            if (prev.rect && s.rect) {
                const sameLine =
                    Math.abs((prev.frac ?? 0) - (s.frac ?? 0)) < 0.004;
                const overlapX =
                    prev.rect[0] <= s.rect[2] + 0.001 &&
                    s.rect[0] <= prev.rect[2] + 0.001;
                return sameLine && overlapX;
            }
            return false;
        });
        if (dup) continue;
        bucket.push(s);
        out.push(s);
    }
    return out;
};

export const usePdfCards = (deps: PdfCardsDeps): PdfCards => {
    let usageJumps: { page: number; y: number }[] = [];
    let activeToken = 0;
    let hoverCtl: HoverCardCtl | null = null;

    const isSideCardOpen = () => {
        const cur = deps.overlay?.activeCard();
        return cur != null && "side" in cur && cur.side === deps.side;
    };

    const closeAll = () => {
        hoverCtl?.reset();
        activeToken = 0;
        deps.overlay?.closeCardForSide(deps.side);
    };

    const openCard = (
        a: Element,
        via: "hover" | "tap" | "focus" | "cmd" = "tap",
    ): boolean => {
        const ov = deps.overlay;
        if (!ov || !a.isConnected) return false;
        const dest = destOf(a);
        if (!dest || classifyDestName(dest) !== "bib") return false;
        // 纯 PDF 任务（source === "none"）不开猜测性空卡，保留原生跳转
        if (deps.bibSource?.() === "none") return false;
        const showUsages =
            deps.destIndex.destNames.has(dest) ||
            !!deps.destIndex.destSites.get(dest)?.length;
        let token = 0;
        token = ov.setCard({
            kind: "cite",
            side: deps.side,
            via,
            triggerEl: a,
            scrollEl: deps.session()?.viewer.container ?? null,
            rect: a.getClientRects()[0] ?? a.getBoundingClientRect(),
            refKey: dest,
            onCardEnter: () => hoverCtl?.cardEnter(),
            onCardLeave: () => hoverCtl?.cardLeave(),
            onDismiss: () => {
                hoverCtl?.reset();
                if (activeToken === token) activeToken = 0;
            },
            onShowUsages: showUsages
                ? () => openUsagesFor(dest, a)
                : undefined,
            usagesCount: () => {
                deps.destIndex.version();
                if (!deps.destIndex.allAnnotScanned()) return undefined;
                return dedupeDestSites(deps.destIndex.destSites.get(dest))
                    .length;
            },
            onJump: () => {
                const ls = deps.session()?.linkService;
                if (ls) void ls.goToDestination(dest);
                ov.closeCardByToken(token);
            },
        });
        activeToken = token;
        hoverCtl?.markOpened(a);
        return true;
    };

    const resolveLabel = (
        destName: string,
        kind: UsageKind,
        key: string,
        anchor: Element | null,
        contexts: readonly (SiteContext | null)[] | null,
    ): string => {
        if (kind === "bib") {
            return deps.bibIndex()?.lookup(destName)?.label || key;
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
        const rawSites = dedupeDestSites(
            ordered ?? deps.destIndex.destSites.get(destName),
        );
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
        const ov = deps.overlay;
        if (!ov) return false;
        const raw =
            typeof target === "string"
                ? target
                : ((target as Element | null)?.id ?? "");
        const bare = canonCiteKey(raw);
        if (!bare) return false;
        const cands = raw.includes(".")
            ? [raw]
            : [`cite.${bare}`, `bib.${bare}`, bare];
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

        const initialOrdered = dedupeDestSites(
            deps.destIndex.destSites.get(destName),
        );
        const built = buildUsageEntry(
            destName,
            bare,
            anchor,
            null,
            initialOrdered,
        );
        usageJumps = built.jumps;
        let token = 0;
        token = ov.setCard({
            kind: "usages",
            side: deps.side,
            via: "tap",
            triggerEl: anchor,
            scrollEl: deps.session()?.viewer.container ?? null,
            rect,
            entry: built.entry,
            loading: !deps.destIndex.allAnnotScanned(),
            onCardEnter: () => hoverCtl?.cardEnter(),
            onCardLeave: () => hoverCtl?.cardLeave(),
            onDismiss: () => {
                hoverCtl?.reset();
                if (activeToken === token) activeToken = 0;
            },
            onJump: (s) => {
                const j = usageJumps[s.order];
                const ls = deps.session()?.linkService;
                if (j && ls)
                    void ls.goToDestination([
                        j.page - 1,
                        { name: "XYZ" },
                        null,
                        j.y,
                        null,
                    ]);
                ov.closeCardByToken(token);
            },
            onJumpTarget: () => {
                const ls = deps.session()?.linkService;
                if (ls) void ls.goToDestination(destName);
                ov.closeCardByToken(token);
            },
        });
        activeToken = token;
        hoverCtl?.markOpened(anchor);

        const snapDest = destName;
        let hydratedGen = 0;
        const sitesSig = (list: readonly DestSite[]) =>
            list
                .map((s) => `${s.page}:${s.y}:${s.frac ?? ""}:${s.fx ?? ""}`)
                .join("|");
        const hydrateWith = async (
            ordered: readonly DestSite[],
            loading: boolean,
        ) => {
            if (!ordered.length) {
                ov.updateUsagesCard(token, { loading });
                return;
            }
            const myGen = ++hydratedGen;
            const contexts = await deps.destIndex.extractSiteContexts(ordered);
            if (token !== activeToken || myGen !== hydratedGen) return;
            const cur = ov.activeCard();
            if (
                cur?.kind !== "usages" ||
                cur.token !== token ||
                cur.entry.target.id !== snapDest
            )
                return;
            const refreshed = buildUsageEntry(
                snapDest,
                bare,
                anchor,
                contexts,
                ordered,
            );
            usageJumps = refreshed.jumps;
            ov.updateUsagesCard(token, { entry: refreshed.entry, loading });
        };
        const initialSig = sitesSig(initialOrdered);
        void hydrateWith(initialOrdered, !deps.destIndex.allAnnotScanned());
        void (async () => {
            await deps.destIndex.ensureAllPages({ needSeq: false });
            if (token !== activeToken) return;
            const allOrdered = dedupeDestSites(
                deps.destIndex.destSites.get(snapDest),
            );
            if (sitesSig(allOrdered) === initialSig) {
                ov.updateUsagesCard(token, { loading: false });
                return;
            }
            await hydrateWith(allOrdered, false);
        })();
        return true;
    };

    const ANCHOR_SEL = "section.linkAnnotation a[href^='#']";
    const applyAnchorLabel = (a: HTMLAnchorElement, idx: BibIndex | undefined) => {
        const dest = destOf(a);
        if (!dest) return;
        deps.destIndex.destNames.add(dest);
        const kind = classifyDestName(dest);
        if (kind === "bib") {
            if (deps.bibSource?.() === "none") return;
            a.removeAttribute("title");
            const entry = idx?.lookup(dest);
            const label = entry?.label
                ? fmt(t.cite.linkAria, { n: entry.label })
                : t.cite.linkFallback;
            a.setAttribute("aria-label", label);
            return;
        }
        if (USAGE_HOVER.has(kind)) {
            a.removeAttribute("title");
        }
    };

    const refreshAllAnchorLabels = (
        root: Element | null | undefined,
        idx: BibIndex | undefined,
    ) => {
        if (!root) return;
        for (const a of root.querySelectorAll<HTMLAnchorElement>(ANCHOR_SEL)) {
            applyAnchorLabel(a, idx);
        }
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
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            overlay: deps.overlay,
            isOpen: isSideCardOpen,
            captureClick: true,
            resolve(target) {
                const a = citeAnchorOf(target);
                if (!a) return null;
                const lane = destLane(a);
                const dest = destOf(a);
                if (!lane || !dest) return null;
                if (lane === "bib" && deps.bibSource?.() === "none") return null;
                return { key: a, payload: { lane, anchor: a, dest } };
            },
            onOpen(hit, _trig, via) {
                if (hit.lane === "bib") openCard(hit.anchor, via);
                else openUsagesFor(hit.dest, hit.anchor);
            },
            onClose: closeAll,
            onClick(e, isTouch, hit) {
                const a = citeAnchorOf(e.target);
                if (!a) {
                    if (
                        e.target instanceof Element &&
                        deps.overlay?.matchesTrigger(e.target, isTouch)
                    ) {
                        return true;
                    }
                    if (isSideCardOpen()) closeAll();
                    return true;
                }
                if (isTouch && e.detail !== 0 && hit) {
                    e.stopPropagation();
                    e.preventDefault();
                    ctl.clearTimers();
                    if (hit.payload.lane === "bib")
                        openCard(hit.payload.anchor, "tap");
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

        const onAnnotLayerRendered = (e?: {
            source?: {
                div?: HTMLElement | null;
                annotationLayer?: { div?: HTMLElement | null } | null;
            };
        }) => {
            refreshAllAnchorLabels(
                e?.source?.annotationLayer?.div ?? e?.source?.div,
                deps.bibIndex(),
            );
        };
        refreshAllAnchorLabels(container, deps.bibIndex());
        s.eventBus.on("annotationlayerrendered", onAnnotLayerRendered);

        onCleanup(() => {
            ctl.dispose();
            if (hoverCtl === ctl) hoverCtl = null;
            s.eventBus.off("scalechanging", closeAll);
            s.eventBus.off("pagesdestroy", closeAll);
            s.eventBus.off("annotationlayerrendered", onAnnotLayerRendered);
        });
    });

    // bibIndex 异步到达后原地刷新已渲染 PDF 引用链接的 aria-label（不留冻结原始 bibkey）
    createEffect(() => {
        const idx = deps.bibIndex();
        const s = deps.session();
        if (!s || !s.loaded()) return;
        refreshAllAnchorLabels(s.viewer.container, idx);
    });

    return {
        openCard,
        openUsagesFor,
        hasOpenCard: isSideCardOpen,
        closeAll,
    };
};
