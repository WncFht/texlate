/**
 * PDF 悬浮卡片控制器（CiteCard 与 UsagesCard）：基于 attachHoverCard 管理悬停与点击交互，
 * 按需触发 pdfDestIndex.ensureAllPages() 并为链接注解补充 aria-label。
 */

import { createEffect, createSignal, onCleanup } from "solid-js";
import {
    anchorTextOf,
    citeAnchorOf,
    destLineText,
    destOf,
    type PdfPageDivOf,
} from "./pdfAnchors";
import { classifyDestName } from "../logic/paneUtils";
import {
    extractBibAtDest,
    extractRefIds,
    type BibEntry,
    type CiteIndex,
    type PdfDocLike,
    type RefMeta,
} from "../cite/citations";
import type { UsageEntry } from "../cite/usages";
import { isTlxsDest, type PdfDestIndex } from "./pdfDestIndex";
import type { PdfSession } from "./pdfSession";
import {
    attachHoverCard,
    type HoverCardCtl,
    type RectLike,
} from "../cards/PopoverCard";
import type { KeptRef } from "../../api/client";
import { t } from "../../i18n";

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
}

export interface PdfCardsDeps {
    session(): PdfSession | null;
    paneEl(): HTMLElement;
    pdfDoc(): PdfDocLike | null;
    destIndex: PdfDestIndex;
    pageDiv: PdfPageDivOf;
    citeIndex(): CiteIndex | undefined;
    citeMeta(key: string): RefMeta | undefined;
    destAtPoint(
        x: number,
        y: number,
        tol?: number,
        opts?: { kinds?: ReadonlySet<string>; maxDx?: number },
    ): string | null;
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

export const usePdfCards = (deps: PdfCardsDeps): PdfCards => {
    const [card, setCard] = createSignal<CardState | null>(null);
    const [ucard, setUcard] = createSignal<UcardState | null>(null);
    let usageJumps: { page: number; y: number }[] = [];
    let cardSeq = 0;
    let hoverCtl: HoverCardCtl | null = null;

    const closeCard = () => setCard(null);
    const closeUcard = () => setUcard(null);
    const closeAll = () => {
        hoverCtl?.clearTimers();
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

    const destRowLabel = (dest: string, kind: string): string => {
        const pt = deps.destIndex.destPoint.get(dest);
        if (!pt) return "";
        const line = destLineText(
            deps.pageDiv,
            pt.page,
            pt.frac,
            pt.fx ?? undefined,
        );
        if (!line) return "";
        if (kind === "equation") {
            const m = /\(\s*\d{1,3}[a-zA-Z]?\s*\)/.exec(line);
            if (m) return m[0].replace(/\s+/g, "");
        }
        const m =
            /(Fig(?:ure)?s?\.?|Tab(?:le)?s?\.?|Sec(?:tion)?s?\.?|Eq(?:uation)?s?\.?|Theorem|Lemma|Proposition|Corollary|Algorithm|Appendix|图|表|式|节|章|定理|引理|命题|推论|算法|附录)\s*[\w.:-]{0,10}/.exec(
                line,
            );
        if (m) return m[0].trim();
        return line.split(/\s+/).slice(0, 4).join(" ");
    };

    const buildUsageEntry = (
        destName: string,
        key: string,
        anchor: Element | null,
    ): { entry: UsageEntry; jumps: { page: number; y: number }[] } => {
        const sites = deps.destIndex.destSites.get(destName) ?? [];
        const kind = classifyDestName(destName);
        let label = kind === "bib" ? key : anchorTextOf(anchor);
        if (
            kind !== "bib" &&
            (!label || label.length < 2 || !/[\p{L}\p{N}]/u.test(label))
        )
            label = destRowLabel(destName, kind) || label || key;
        return {
            jumps: sites,
            entry: {
                target: {
                    kind,
                    el: null as unknown as HTMLElement,
                    id: destName,
                    label,
                },
                sites: sites.map((s, i) => ({
                    text:
                        s.frac != null
                            ? `p.${s.page} · ${destLineText(deps.pageDiv, s.page, s.frac, s.fx).slice(0, 60) || "…"}`
                            : `p.${s.page}`,
                    zhText: null,
                    anchors: [
                        {
                            id: destName,
                            ord: i,
                            chunkOrd: -1,
                            charOff: -1,
                            seq: null,
                        },
                    ],
                    block: null,
                    order: i,
                    seq: null,
                })),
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
        const built = buildUsageEntry(destName, key, anchor);
        usageJumps = built.jumps;
        setUcard({ rect, entry: built.entry });

        // Tier 3a 懒扫：打开 UsagesCard 仅需引用站点，跳过全文档 getTextContent
        const snapDest = destName;
        // eslint-disable-next-line solid/reactivity -- 异步补扫完成回调，现读当前 ucard 快照
        void deps.destIndex.ensureAllPages({ needSeq: false }).then(() => {
            const cur = ucard();
            if (!cur || cur.entry.target.id !== snapDest) return;
            const refreshed = buildUsageEntry(snapDest, key, anchor);
            if (refreshed.jumps.length !== cur.entry.sites.length) {
                usageJumps = refreshed.jumps;
                setUcard({ rect: cur.rect, entry: refreshed.entry });
            }
        });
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
            cardSel: ".cite-card, .usage-card",
            focusableInCardSel:
                ".cite-card button, .cite-card a[href], .usage-card button, .usage-card a[href]",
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

        // 本体右键直开 UsagesCard（仅紧贴章节/图表/公式锚点时拦截，正文段落放行给 ReaderShell 右键菜单）
        const USAGE_FLOAT_KINDS = new Set(["figure", "table", "equation"]);
        const onCtxMenu = (e: MouseEvent) => {
            if (e.shiftKey || citeAnchorOf(e.target)) return;
            const tgt = e.target as Element | null;
            const onText = tgt?.closest?.(".textLayer span") != null;
            const dest = onText
                ? (deps.destAtPoint(e.clientX, e.clientY, 0.02, {
                      maxDx: 0.45,
                  }) ??
                  deps.destAtPoint(e.clientX, e.clientY, 0.045, {
                      kinds: USAGE_FLOAT_KINDS,
                      maxDx: 0.45,
                  }))
                : deps.destAtPoint(e.clientX, e.clientY, 0.06, {
                      kinds: USAGE_FLOAT_KINDS,
                      maxDx: 0.45,
                  });
            if (!dest) return;
            e.preventDefault();
            e.stopPropagation();
            const span =
                (e.target as Element | null)?.closest?.(".textLayer span") ??
                null;
            openUsagesFor(dest, span, {
                left: e.clientX - 1,
                right: e.clientX + 1,
                top: e.clientY - 1,
                bottom: e.clientY + 1,
            });
        };
        container.addEventListener("contextmenu", onCtxMenu);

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
                t.cite.linkAria.replace("{n}", entry?.label ?? dest.slice(5)),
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
        // 先扫一次已渲染的批注层，再订阅 PDF.js 原生单页事件（取代全局 subtree MutationObserver）
        scanAnnotRoot(container);
        s.eventBus.on("annotationlayerrendered", onAnnotLayerRendered);

        onCleanup(() => {
            ctl.dispose();
            if (hoverCtl === ctl) hoverCtl = null;
            container.removeEventListener("contextmenu", onCtxMenu);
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
