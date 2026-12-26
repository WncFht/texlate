/**
 * PDF 阅读窗格：基于 pdfjs-dist@6.3 渲染文档页面、文本层、注解层与悬浮卡片。
 */

import "pdfjs-dist/web/pdf_viewer.css";
import "../../styles/pdfjs.css";

import {
    createEffect,
    createSignal,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";

import {
    capturePos,
    jumpTo,
    onPaneScroll,
    scrollTopFor,
    type PageGeom,
} from "../logic/sync";
import type { PdfDocLike } from "../cite/citations";
import CiteCard, { CiteCardBody } from "../cards/CiteCard";
import UsagesCard from "../cards/UsagesCard";
import { MARKED_SEL, seqOfMarkedSpan } from "../pdf/pdfSeq";
import { currentPdfTheme } from "../pdf/pdfTheme";
import { createPdfSession, type PdfSession } from "../pdf/pdfSession";
import { createPdfDestIndex } from "../pdf/pdfDestIndex";
import {
    attachWheelForward,
    createPdfInspect,
    createPdfNav,
    createSeqFx,
    type PaneHandle,
    type PdfPaneProps,
} from "../pdf/pdfAnchors";
import { usePdfCards } from "../pdf/pdfCards";
import { DocInfo, FindBar, PdfSidebar } from "./PdfChrome";
import { t } from "../../i18n";

const clampViewportFrac = (v?: number): number =>
    v != null && Number.isFinite(v) ? Math.min(Math.max(v, 0.12), 0.78) : 0.18;

export default function PdfPane(props: PdfPaneProps) {
    let paneEl!: HTMLDivElement;
    let containerEl!: HTMLDivElement;
    let viewerEl!: HTMLDivElement;
    let findInput: HTMLInputElement | undefined;
    let findBtn: HTMLButtonElement | undefined;

    const [session, setSession] = createSignal<PdfSession | null>(null);
    const [findOpen, setFindOpen] = createSignal(false);
    const [infoOpen, setInfoOpen] = createSignal(false);

    const pdfDoc = (): PdfDocLike | null =>
        (session()?.document() ?? null) as unknown as PdfDocLike | null;
    const pageDivOf = (page: number) => session()?.pageDiv(page);
    const seqEls = (seq: number): HTMLElement[] => session()?.seqEls(seq) ?? [];

    // 3 级懒加载 dest/seqPage 索引（首开仅扫 currentPage ± 2）
    const destIndex = createPdfDestIndex({
        pdfDoc,
        numPages: () => session()?.numPages() ?? 0,
        currentPage: () => session()?.pageNumber() ?? 1,
    });

    const fx = createSeqFx({
        container: () => session()?.viewer.container,
        pageViews: () => session()?.pageViews() ?? [],
        seqEls,
        pageDiv: pageDivOf,
        destIndex,
        pdfDoc,
    });
    const { reapplyTint, ...fxSlice } = fx;

    const inspect = createPdfInspect({
        container: () => session()?.viewer.container,
        destIndex,
        pageDiv: pageDivOf,
        openCard: (a) => cards.openCard(a),
        openUsagesFor: (tgt, a, at) => cards.openUsagesFor(tgt, a, at),
    });

    const cards = usePdfCards({
        session,
        paneEl: () => paneEl,
        pdfDoc,
        destIndex,
        pageDiv: pageDivOf,
        citeIndex: () => props.citeIndex,
        citeMeta: (key) => props.citeMeta?.(key),
        destAtPoint: (x, y, tol, opts) => inspect.destAtPoint(x, y, tol, opts),
    });

    const nav = createPdfNav({
        session,
        pdfDoc,
        getHandle: () => handle,
        destNames: destIndex.destNames,
        closeAll: cards.closeAll,
        onNavBegin: () => props.onNavBegin?.(),
        onDestJump: (dest, pre, post) => props.onDestJump?.(dest, pre, post),
        flashDest: fxSlice.flashDest,
    });

    let geomCache: PageGeom[] | null = null;
    const invalidateGeom = () => {
        geomCache = null;
    };

    const openFind = (query?: string) => {
        setInfoOpen(false);
        setFindOpen(true);
        props.onActivate?.();
        queueMicrotask(() => {
            if (query != null && findInput) {
                findInput.value = query;
                findInput.dispatchEvent(new Event("input", { bubbles: true }));
            }
            findInput?.focus();
            if (query != null) findInput?.select();
        });
    };

    const closeFind = () => {
        setFindOpen(false);
        findBtn?.focus();
    };

    let edSelected = false;

    const handle: PaneHandle = {
        side: untrack(() => props.side),
        get el() {
            const s = session();
            if (!s) throw new Error("PdfPane: session not mounted");
            return s.viewer.container;
        },
        get session() {
            return session();
        },
        pages(): PageGeom[] {
            if (geomCache) return geomCache;
            const views = session()?.pageViews() ?? [];
            const out: PageGeom[] = [];
            views.forEach((v, i) => {
                if (v?.div)
                    out.push({
                        page: i + 1,
                        top: v.div.offsetTop,
                        height: v.div.offsetHeight,
                    });
            });
            geomCache = out;
            return out;
        },
        numPages: () => session()?.numPages() ?? 0,
        pageNumber: () => session()?.pageNumber() ?? 1,
        gotoPage: (n) => session()?.gotoPage(n),
        setScaleValue: (v) => session()?.setScaleValue(v),
        setScale: (v) => session()?.setScale(v),
        capture() {
            return capturePos(this);
        },
        jump(pos, viewportFrac) {
            if (viewportFrac != null && Number.isFinite(viewportFrac)) {
                jumpTo(this, {
                    ...pos,
                    viewport: clampViewportFrac(viewportFrac),
                });
                return;
            }
            jumpTo(this, pos);
        },
        scrollTopFor(pos) {
            return scrollTopFor(this, pos);
        },
        openFind,
        escOpen: (l) =>
            l === "cite"
                ? cards.card() != null || cards.ucard() != null
                : l === "find"
                  ? findOpen()
                  : l === "info"
                    ? infoOpen()
                    : false,
        escClose: (l) => {
            if (l === "cite") {
                cards.closeAll();
            } else if (l === "find") {
                session()?.eventBus.dispatch("findbarclose", {});
                closeFind();
            } else if (l === "info") {
                setInfoOpen(false);
            }
        },
        pdfjsState: () => ({
            armed: (session()?.annotationEditorMode() ?? 0) !== 0,
            selected: edSelected,
        }),
        seqEls,
        seqPage: (seq) => {
            const hit = destIndex.seqPageMap.get(seq);
            if (hit) return hit.page;
            // 缺失时按需触发全页扫描（Tier 3a）
            void destIndex.ensureAllPages();
            return null;
        },
        seqAtPoint: (x, y) => {
            const c = session()?.viewer.container;
            if (!c) return null;
            const sp = c.ownerDocument
                .elementFromPoint(x, y)
                ?.closest<HTMLElement>(MARKED_SEL);
            if (!sp || !c.contains(sp)) return null;
            return seqOfMarkedSpan(sp);
        },
        posAtPoint: (x, y) => {
            const c = session()?.viewer.container;
            if (!c) return null;
            const pg = c.ownerDocument
                .elementFromPoint(x, y)
                ?.closest<HTMLElement>("[data-page-number]");
            if (!pg || !c.contains(pg)) return null;
            const page = Number(pg.getAttribute("data-page-number"));
            if (!Number.isFinite(page) || page < 1) return null;
            const r = pg.getBoundingClientRect();
            return {
                page,
                fraction:
                    r.height > 0
                        ? Math.min(Math.max((y - r.top) / r.height, 0), 1)
                        : 0,
                x:
                    r.width > 0
                        ? Math.min(Math.max((x - r.left) / r.width, 0), 1)
                        : 0,
            };
        },
        ...fxSlice,
        ...inspect,
        openUsagesFor: cards.openUsagesFor,
        mirrorDest: nav.mirrorDest,
        dests: () => destIndex.destNames,
        async posDest(pos, viewportFrac) {
            const doc = pdfDoc();
            if (!doc) return null;
            try {
                const page = await doc.getPage(pos.page);
                const view = (page as unknown as { view?: number[] }).view;
                const h =
                    view && view.length >= 4
                        ? view[3]! - view[1]!
                        : page.getViewport({ scale: 1 }).height;
                if (!(h > 0)) return null;
                const s = session();
                const scale = s?.viewer.currentScale ?? 1;
                const visH =
                    scale > 0
                        ? (s?.viewer.container.clientHeight ?? 0) / scale
                        : 0;
                const y0 = view && view.length >= 4 ? view[1]! : 0;
                const vf = clampViewportFrac(viewportFrac);
                const y = Math.min(
                    y0 + (1 - pos.fraction) * h + vf * visH,
                    y0 + h,
                );
                return [pos.page - 1, { name: "XYZ" }, null, y, null];
            } catch {
                return null;
            }
        },
        waitForPageTextLayer: (page, timeoutMs) =>
            session()?.waitForPageTextLayer(page, timeoutMs) ??
            Promise.resolve(false),
    };

    onMount(() => {
        const s = createPdfSession({
            url: untrack(() => props.url),
            container: containerEl,
            viewerEl,
            scaleValue: () => props.scaleValue ?? "page-width",
            onReady() {
                invalidateGeom();
                props.onReady?.(handle);
                // Tier 1：仅扫当前视口页 ±2（打开 100 页仅扫 ≤5 页）
                destIndex.scanWindow(s.pageNumber());
            },
        });
        setSession(s);

        const detachWheel = attachWheelForward(
            paneEl,
            () => s.viewer.container,
        );

        onCleanup(() => {
            detachWheel();
            destIndex.abort();
            props.onDispose?.(handle);
            s.dispose();
            setSession(null);
        });
    });

    // 纸面色板变化 → applyTheme（切回 "none" 时自动 detach Blender；首挂已按当前色板渲染，跳过冗余 2× 重绘）
    let prevPaletteKey: string | null = null;
    createEffect(() => {
        const s = session();
        if (!s || !s.loaded()) return;
        const th = currentPdfTheme();
        const key = th
            ? `${th.background}|${th.foreground}|${!!th.invertImages}`
            : "";
        if (prevPaletteKey === null) {
            prevPaletteKey = key;
            return;
        }
        if (key === prevPaletteKey) return;
        prevPaletteKey = key;
        s.applyTheme();
    });

    // 几何缓存失效 + editingstateschanged + textlayerrendered 补染 + 翻页滑窗扫
    createEffect(() => {
        const s = session();
        if (!s) return;
        const bus = s.eventBus;
        for (const ev of [
            "scalechanging",
            "rotationchanging",
            "pagesinit",
            "pagesdestroy",
        ]) {
            bus.on(ev, invalidateGeom);
        }
        const onEdState = (e: object) => {
            const d = e as {
                details?: { hasSelectedEditor?: boolean };
                hasSelectedEditor?: boolean;
            };
            edSelected = !!(
                d.details?.hasSelectedEditor ?? d.hasSelectedEditor
            );
        };
        const onPageChange = (e: { pageNumber?: number }) => {
            if (typeof e?.pageNumber === "number") {
                destIndex.scanWindow(e.pageNumber);
            }
        };
        bus.on("editingstateschanged", onEdState);
        bus.on("textlayerrendered", reapplyTint);
        bus.on("pagechanging", onPageChange);

        // 容器宽度变化（分栏切换 / 拖分割条 / 侧栏展开 / 从隐藏切可见）时，对相对适配缩放模式重算适配宽度
        const isRelativeScale = (sv: string) =>
            sv === "page-width" || sv === "page-fit" || sv === "auto";
        const container = s.viewer.container;
        let lastWidth = container.clientWidth;
        let fitTimer: number | undefined;
        const reapplyFit = () => {
            const cur = session();
            if (!cur || cur.viewer.container !== container) return;
            if (!cur.loaded() || cur.numPages() <= 0) return;
            if ((cur.viewer as { pagesCount?: number }).pagesCount === 0) return;
            const sv = untrack(() => props.scaleValue) ?? "page-width";
            if (!isRelativeScale(sv)) return;
            cur.setScaleValue(sv);
        };

        const ro =
            typeof ResizeObserver === "function"
                ? new ResizeObserver(() => {
                      invalidateGeom();
                      const nextW = container.clientWidth;
                      if (nextW <= 0) {
                          lastWidth = 0;
                          if (fitTimer !== undefined) {
                              window.clearTimeout(fitTimer);
                              fitTimer = undefined;
                          }
                          return;
                      }
                      const wasHidden = lastWidth <= 0;
                      if (!wasHidden && Math.abs(nextW - lastWidth) < 2) return;
                      lastWidth = nextW;
                      if (fitTimer !== undefined) {
                          window.clearTimeout(fitTimer);
                          fitTimer = undefined;
                      }
                      if (wasHidden) {
                          reapplyFit();
                          invalidateGeom();
                      } else {
                          fitTimer = window.setTimeout(() => {
                              fitTimer = undefined;
                              reapplyFit();
                          }, 80);
                      }
                  })
                : null;
        ro?.observe(container);

        onPaneScroll(container, () => props.onScroll?.());

        onCleanup(() => {
            for (const ev of [
                "scalechanging",
                "rotationchanging",
                "pagesinit",
                "pagesdestroy",
            ]) {
                bus.off(ev, invalidateGeom);
            }
            bus.off("editingstateschanged", onEdState);
            bus.off("textlayerrendered", reapplyTint);
            bus.off("pagechanging", onPageChange);
            if (fitTimer !== undefined) {
                window.clearTimeout(fitTimer);
                fitTimer = undefined;
            }
            ro?.disconnect();
        });
    });

    // 文档信息面板打开时按需拉取文件大小，避免打开 PDF 即触发 getDownloadInfo
    createEffect(() => {
        if (infoOpen()) {
            void session()?.ensureDownloadInfo();
        }
    });

    // 文档标题上报
    createEffect(() => {
        const title = session()?.meta().title;
        if (title) props.onDocTitle?.(title);
    });

    // 页码上报
    createEffect(() => {
        const s = session();
        if (!s) return;
        props.onPageChange?.(s.pageNumber(), s.numPages());
    });

    return (
        <div
            ref={(el) => (paneEl = el)}
            class="pane pane-pdf"
            classList={{ active: !!props.active }}
            data-side={props.side}
            onPointerDown={() => props.onActivate?.()}
        >
            <PdfSidebar
                session={session}
                onOpenFind={openFind}
                findBtnRef={(el) => (findBtn = el)}
                onToggleInfo={() =>
                    setInfoOpen((v) => {
                        const next = !v;
                        if (next && findOpen()) {
                            session()?.eventBus.dispatch("findbarclose", {});
                            setFindOpen(false);
                        }
                        return next;
                    })
                }
                annotName={props.annotName}
            />
            <div class="pane-body">
                {/* pdfjs-dist@6.3 硬约束 DOM 壳：pdf-stage(relative) → pdf-container(absolute;inset:0;overflow:auto) → .pdfViewer */}
                <div class="pdf-stage">
                    <div
                        ref={(el) => (containerEl = el)}
                        class="pdf-container"
                    >
                        <div ref={(el) => (viewerEl = el)} class="pdfViewer" />
                    </div>
                </div>
                <Show when={cards.card()}>
                    {(c) => (
                        <CiteCard
                            rect={c().rect}
                            onCardEnter={cards.onCardEnter}
                            onCardLeave={cards.onCardLeave}
                        >
                            <CiteCardBody
                                entry={c().entry}
                                meta={() => {
                                    const en = c().entry;
                                    return en
                                        ? props.citeMeta?.(en.key)
                                        : undefined;
                                }}
                                loading={c().loading}
                                notFound={c().notFound}
                                kept={props.citeKept?.(cards.citeKey(c()))}
                                onShowUsages={
                                    destIndex.destNames.has(c().dest) ||
                                    destIndex.destSites.get(c().dest)?.length
                                        ? () =>
                                              cards.openUsagesFor(
                                                  c().dest,
                                                  cards.curAnchor(),
                                              )
                                        : undefined
                                }
                                usagesCount={
                                    destIndex.destSites.get(c().dest)?.length
                                }
                                onToggleKeep={
                                    props.onToggleKeep
                                        ? () =>
                                              props.onToggleKeep?.(
                                                  cards.citeKey(c()),
                                                  cards.keepPayload(c()),
                                              )
                                        : undefined
                                }
                                onTranslate={
                                    props.onTranslateRef
                                        ? () =>
                                              props.onTranslateRef?.(
                                                  c().entry ?? {
                                                      key: cards.citeKey(c()),
                                                      order: 0,
                                                      label: "",
                                                      text: "",
                                                  },
                                              )
                                        : undefined
                                }
                                refTask={props.refStatusOf}
                                onJump={() => {
                                    const ls = session()?.linkService;
                                    if (ls) void ls.goToDestination(c().dest);
                                    cards.closeCard();
                                }}
                            />
                        </CiteCard>
                    )}
                </Show>
                <Show when={cards.ucard()}>
                    {(u) => (
                        <UsagesCard
                            rect={u().rect}
                            entry={u().entry}
                            onCardEnter={cards.onCardEnter}
                            onCardLeave={cards.onCardLeave}
                            onJump={(s) => {
                                const j = cards.usageJumps()[s.order];
                                const ls = session()?.linkService;
                                if (j && ls)
                                    void ls.goToDestination([
                                        j.page - 1,
                                        { name: "XYZ" },
                                        null,
                                        j.y,
                                        null,
                                    ]);
                                cards.closeUcard();
                            }}
                            onJumpTarget={() => {
                                const ls = session()?.linkService;
                                if (ls)
                                    void ls.goToDestination(
                                        u().entry.target.id,
                                    );
                                cards.closeUcard();
                            }}
                        />
                    )}
                </Show>
                <FindBar
                    eventBus={() => session()?.eventBus}
                    open={findOpen()}
                    inputRef={(el) => (findInput = el)}
                    onClose={closeFind}
                />
                <Show when={infoOpen() && session()}>
                    {(s) => (
                        <DocInfo
                            meta={s().meta()}
                            numPages={s().numPages()}
                            onClose={() => setInfoOpen(false)}
                        />
                    )}
                </Show>
                <Show when={!session()?.loaded() && !session()?.error()}>
                    <div class="pane-veil">
                        <div
                            class="spinner"
                            role="status"
                            aria-label={t.pane.pdfLoading}
                        />
                    </div>
                </Show>
                <Show when={session()?.error()}>
                    {(e) => (
                        <div
                            class="pane-veil pane-error"
                            style={{ "flex-direction": "column", gap: "8px" }}
                        >
                            <span>
                                {t.pane.pdfError}
                                {e()}
                            </span>
                            <Show when={props.onReload}>
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    onClick={() => props.onReload?.()}
                                >
                                    {t.reader.retry}
                                </button>
                            </Show>
                        </div>
                    )}
                </Show>
            </div>
        </div>
    );
}
