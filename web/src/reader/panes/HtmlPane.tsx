// HtmlPane —— 降级视图（MinerU markdown / 编译失败但译文在库）。
// 复用 useChunkPaneHost；重译按钮走 Map 差量更新；UsagesCard 统一经 overlayHost 渲染。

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
import { linkifyArxivText } from "../logic/arxivLinkify";
import {
    chunkSideText,
    chunkUntranslated,
    escapeHtml,
    finishChunk,
    loadMdLibs,
    type MdLibs,
} from "../logic/markdown";
import { forEachSliced } from "../logic/sync";
import {
    attachUsages,
    buildCiteUsageMap,
    usageDestOf,
    usageEntryFromCiteMap,
    type UsageDest,
    type UsageEntry,
    type UsageSite,
    type UsagesCtl,
    type UsagesSource,
} from "../cite/usages";
import type { OverlayHost } from "../state/overlayHost";
import type { HtmlPaneHandle } from "./handles";
import { useChunkPaneHost } from "./useChunkPaneHost";
import type { DualChunk } from "../../api/client";
import { t } from "../../i18n";

export type { HtmlPaneHandle };

export interface HtmlPaneProps {
    side: DocId;
    chunks: DualChunk[];
    zoom?: string;
    currentArxivId?: string | null;
    canRetranslate?: boolean;
    onRetranslate?(seq: number): Promise<void> | void;
    isRetxPending?(seq: number): boolean;
    active?: boolean;
    overlay?: OverlayHost;
    onReady?(h: HtmlPaneHandle): void;
    onDispose?(h: HtmlPaneHandle): void;
    onActivate?(): void;
    onScroll?(): void;
    onNavBegin?(): void;
    onDestJump?(dest: unknown, pre: Pos, post: Pos): void;
}

export default function HtmlPane(props: HtmlPaneProps) {
    const [ready, setReady] = createSignal(false);
    const host = useChunkPaneHost({
        kind: "html",
        side: () => props.side,
        zoom: () => props.zoom,
        currentArxivId: () => props.currentArxivId,
        isReady: ready,
        onScroll: () => props.onScroll?.(),
    });

    let libs: MdLibs | null = null;
    let disposed = false;
    let usagesCtl: UsagesCtl | null = null;

    const renderedSnap = new Map<number, { zh?: string; status?: string }>();
    const retxButtons = new Map<
        number,
        { btn: HTMLButtonElement; busy: boolean }
    >();
    const seqIndex = new Map<number, number>();
    const citeMap = createMemo(() =>
        buildCiteUsageMap({ chunks: props.chunks }),
    );

    const bareKey = (id: string): string => id.replace(/^(?:cite|bib)\./, "");
    const bibAnchorEl = (key: string): HTMLElement | null =>
        host.bodyEl?.querySelector<HTMLElement>(
            `[data-bib-key="${key.replace(/(["\\])/g, "\\$1")}"]`,
        ) ?? null;

    const usageEntryFor = (
        key: string,
        anchor: HTMLElement | null,
    ): UsageEntry | undefined => {
        const cm = citeMap();
        if (!cm.byKey.has(key) && !cm.bibAt.has(key)) return undefined;
        const base = (anchor?.textContent ?? "").trim() || key;
        const label = cm.keyReliable ? base : `${base} · ${t.usages.degraded}`;
        const e = usageEntryFromCiteMap(cm, key, label);
        if (anchor) e.target.el = anchor;
        return e;
    };

    const usageSrc: UsagesSource = {
        forEl(el) {
            const anchor = el?.closest?.("[data-bib-key]") ?? null;
            if (!(anchor instanceof HTMLElement)) return undefined;
            const key = anchor.getAttribute("data-bib-key") ?? "";
            if (!key) return undefined;
            return usageEntryFor(key, anchor);
        },
        forId(id) {
            const key = bareKey(id);
            return usageEntryFor(key, bibAnchorEl(key));
        },
    };

    const jumpSeq = (
        seq: number | null,
        fraction: number,
    ): { pre: Pos; post: Pos } | null => {
        const idx = seq != null ? seqIndex.get(seq) : undefined;
        if (idx == null) return null;
        return host.capturePair(() =>
            host.baseHandle.jump({ page: idx + 1, fraction }),
        );
    };

    const jumpToUsage = (site: UsageSite) => {
        const a = site.anchors[0];
        const seq = site.seq ?? a?.seq ?? null;
        if (seq == null || !seqIndex.has(seq)) return;
        const pair = host.capturePair(() => {
            props.onNavBegin?.();
            usagesCtl?.close();
            host.baseHandle.jump({
                page: (seqIndex.get(seq) ?? 0) + 1,
                fraction: site.fraction ?? 0,
            });
        });
        props.onDestJump?.(usageDestOf(site), pair.pre, pair.post);
    };

    const handle = host.extendHandle<HtmlPaneHandle>({
        kind: "html",
        openUsagesFor: (target, anchor) =>
            usagesCtl?.openFor(target, anchor) ?? false,
        usageIndex: () => (citeMap().hasTokens ? usageSrc : undefined),
        mirrorDest: (dest) => {
            const cm = citeMap();
            const d = dest as UsageDest | string;
            if (typeof d === "string") {
                const at = cm.bibAt.get(bareKey(d));
                return at
                    ? jumpSeq(at.seq, at.enLen > 0 ? at.charOff / at.enLen : 0)
                    : null;
            }
            if (d && d.u === 1 && typeof d.id === "string") {
                const key = bareKey(d.id);
                const occs = cm.byKey.get(key) ?? [];
                const occ = occs[d.ord ?? 0] ?? occs[0];
                if (occ)
                    return jumpSeq(
                        occ.seq,
                        occ.enLen > 0 ? occ.charOff / occ.enLen : 0,
                    );
                const at = cm.bibAt.get(key);
                if (at)
                    return jumpSeq(
                        at.seq,
                        at.enLen > 0 ? at.charOff / at.enLen : 0,
                    );
            }
            return null;
        },
        inspectAt: (x, y) => {
            const body = host.bodyEl;
            if (!body) return false;
            const el = body.ownerDocument.elementFromPoint(x, y);
            if (!el || !body.contains(el)) return false;
            const cr = el.closest<HTMLElement>(".cite-ref");
            if (cr) {
                const key = (cr.getAttribute("data-key") ?? "")
                    .split(",")[0]
                    ?.trim();
                return key ? (usagesCtl?.openFor(key, cr) ?? false) : false;
            }
            if (el.closest("[data-bib-key]"))
                return usagesCtl?.openFor(el, el) ?? false;
            return false;
        },
        inspectDestAt: (x, y) => {
            const body = host.bodyEl;
            if (!body) return null;
            const el = body.ownerDocument.elementFromPoint(x, y);
            if (!el || !body.contains(el)) return null;
            const cr = el.closest<HTMLElement>(".cite-ref, [data-bib-key]");
            if (!cr) return null;
            const key = (
                cr.getAttribute("data-key") ??
                cr.getAttribute("data-bib-key") ??
                ""
            )
                .split(",")[0]
                ?.trim();
            return key ? { dest: { u: 1, id: key } satisfies UsageDest } : null;
        },
    });

    const registerRetxBtn = (sec: HTMLElement, seq: number) => {
        if (!Number.isInteger(seq)) return;
        const btn = sec.querySelector<HTMLButtonElement>("button.chunk-retx");
        if (btn) retxButtons.set(seq, { btn, busy: btn.disabled });
        else retxButtons.delete(seq);
    };

    const armUsageTargets = (root: HTMLElement) => {
        usagesCtl?.armTargets(root);
        for (const el of root.querySelectorAll<HTMLElement>(".bib-anchor")) {
            if (el.tabIndex < 0) el.tabIndex = 0;
            el.classList.add("insp-t");
        }
    };

    const seqAttr = (seq: number): string =>
        Number.isInteger(seq) ? String(seq) : escapeHtml(String(seq));

    const sectionHtml = (c: DualChunk): string => {
        const md = chunkSideText(c, props.side);
        const inner = libs ? libs.mdToHtml(md) : `<p>${escapeHtml(md)}</p>`;
        let s = `<section class="chunk" data-chunk="${seqAttr(c.seq)}">`;
        if (props.side === "translated" && chunkUntranslated(c))
            s += `<span class="chunk-badge">${escapeHtml(t.live.untranslated)}</span>`;
        if (
            props.canRetranslate &&
            props.onRetranslate &&
            Number.isInteger(c.seq)
        ) {
            const busy = props.isRetxPending?.(c.seq);
            s += `<button type="button" class="chunk-retx" data-retx="${seqAttr(c.seq)}" title="${escapeHtml(t.live.retranslate)}"${busy ? " disabled" : ""}>${escapeHtml(busy ? t.live.retranslating : t.live.retranslate)}</button>`;
        }
        return `${s}${inner}</section>`;
    };

    const repaintChunk = (c: DualChunk) => {
        const sec = host.bodyEl?.querySelector(
            `section[data-chunk="${c.seq}"]`,
        );
        if (!sec) return;
        const tmp = document.createElement("div");
        tmp.innerHTML = sectionHtml(c);
        const fresh = tmp.firstElementChild as HTMLElement | null;
        if (!fresh) return;
        sec.replaceWith(fresh);
        finishChunk(fresh, libs, c.ph);
        linkifyArxivText(fresh, props.currentArxivId);
        armUsageTargets(fresh);
        registerRetxBtn(fresh, c.seq);
        renderedSnap.set(c.seq, { zh: c.zh, status: c.status });
        host.geom.invalidate();
    };

    const onBodyClick = (e: MouseEvent) => {
        const btn = (e.target as HTMLElement).closest<HTMLButtonElement>(
            ".chunk-retx",
        );
        if (!btn || btn.disabled) return;
        const seq = Number(btn.dataset.retx);
        if (!Number.isInteger(seq)) return;
        void props.onRetranslate?.(seq);
    };

    createEffect(() => {
        const list = props.chunks;
        if (!ready() || disposed) return;
        for (const c of list) {
            const prev = renderedSnap.get(c.seq);
            if (prev && (prev.zh !== c.zh || prev.status !== c.status)) {
                repaintChunk(c);
            }
        }
    });

    // 差量更新重译按钮禁用态（基于 Map，避免每拍全量 querySelectorAll）
    createEffect(() => {
        if (!ready() || disposed) return;
        for (const [seq, rec] of retxButtons) {
            const busy = props.isRetxPending?.(seq) ?? false;
            if (rec.busy === busy) continue;
            rec.busy = busy;
            rec.btn.disabled = busy;
            rec.btn.textContent = busy
                ? t.live.retranslating
                : t.live.retranslate;
        }
    });

    onMount(async () => {
        const scroller = host.scrollEl;
        const body = host.bodyEl;
        if (!scroller || !body) return;

        usagesCtl = attachUsages(
            { el: scroller, bodyEl: () => body },
            {
                source: () => (citeMap().hasTokens ? usageSrc : undefined),
                pairIndex: () => undefined,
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
                            if (tg.el?.isConnected) {
                                const pair = host.capturePair(() => {
                                    props.onNavBegin?.();
                                    usagesCtl?.close();
                                    host.scrollToEl(tg.el!);
                                });
                                props.onDestJump?.(tg.id, pair.pre, pair.post);
                            }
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
        libs = await loadMdLibs().catch(() => null);
        if (disposed) return;
        const initChunks = untrack(() => props.chunks);
        retxButtons.clear();
        if (!initChunks.length) {
            body.innerHTML = `<p class="chunk-empty">${t.reader.chunkEmpty}</p>`;
        } else {
            const tmp = document.createElement("div");
            await forEachSliced(
                initChunks,
                (c) => {
                    tmp.innerHTML = sectionHtml(c);
                    const sec = tmp.firstElementChild as HTMLElement | null;
                    if (sec) {
                        finishChunk(sec, libs, c.ph);
                        linkifyArxivText(sec, props.currentArxivId);
                        body.append(sec);
                        registerRetxBtn(sec, c.seq);
                        if (Number.isInteger(c.seq)) {
                            renderedSnap.set(c.seq, {
                                zh: c.zh,
                                status: c.status,
                            });
                        }
                    }
                },
                () => disposed,
            );
            if (disposed) return;
        }
        body.addEventListener("click", onBodyClick);
        seqIndex.clear();
        body.querySelectorAll<HTMLElement>("[data-chunk]").forEach((el, i) => {
            const n = Number(el.getAttribute("data-chunk"));
            if (Number.isInteger(n)) seqIndex.set(n, i);
        });
        armUsageTargets(body);
        host.geom.rebind();
        setReady(true);
        props.onReady?.(handle);
    });

    onCleanup(() => {
        disposed = true;
        host.bodyEl?.removeEventListener("click", onBodyClick);
        retxButtons.clear();
        usagesCtl?.dispose();
        usagesCtl = null;
        props.overlay?.closeCardForSide(props.side);
        props.onDispose?.(handle);
        host.detach();
    });

    return (
        <div
            ref={host.setScrollEl}
            class="pane pane-html"
            tabindex="0"
            classList={{ active: !!props.active }}
            data-side={props.side}
            onPointerDown={() => props.onActivate?.()}
        >
            <div ref={host.setBodyEl} class="pane-html-body" />
            <Show when={!ready()}>
                <div class="pane-veil">
                    <div
                        class="spinner"
                        role="status"
                        aria-label={t.pane.loading}
                    />
                </div>
            </Show>
        </div>
    );
}
