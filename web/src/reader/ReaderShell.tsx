// ReaderShell —— 统一阅读器壳层。
// 装配无环 DAG：readerStore → overlayHost → navController → commandBus / alignController。
// 全阅读器浮层统一挂载 <ReaderOverlayHost>，窗格仅上报打开意图。

import {
    createEffect,
    createMemo,
    createSignal,
    For,
    lazy,
    onCleanup,
    onMount,
    Show,
    Suspense,
} from "solid-js";
import { currentPdfTheme, readerPalette } from "../theme/palette";
import { taskStore } from "../stores/tasks";
import { bindMenuDismiss } from "../components/menuNav";
import Icon from "../components/Icon";
import ProgressGrid from "../components/ProgressGrid";
import { fmtCachePct, fmtCompactTokens, type ResultStats } from "../taskStats";
import { t } from "../i18n";
import { other, type DocId, type Pos } from "./logic/alignment";
import { clamp } from "./logic/paneUtils";
import Toolbar from "./chrome/Toolbar";
import TaskProgress from "./chrome/TaskProgress";
import { FloatBar } from "./chrome/FloatBar";
import {
    foldedBannerLabel,
    HelpOverlay,
    ResultBody,
    ShareBlock,
    StatsDetails,
    WarningsList,
} from "./chrome/ResultViews";
import ReaderOverlayHost from "./cards/ReaderOverlayHost";
import RefsPanel from "./cards/RefsPanel";
import PdfPane from "./panes/PdfPane";
import {
    FindBar,
    PdfSidebar,
    setPdfFindScrollSuppressed,
} from "./panes/PdfChrome";
import type { AnyHandle, PdfPaneHandle } from "./panes/handles";
import { createReaderStore } from "./state/readerStore";
import { createOverlayHost } from "./state/overlayHost";
import {
    createNavController,
    SPLIT_PCT_MAX,
    SPLIT_PCT_MIN,
} from "./state/navController";
import { createCommandBus } from "./state/commandBus";
import { createAlignController } from "./state/alignController";

import { settingsStore } from "../stores/settings";

const HtmlPane = lazy(() => import("./panes/HtmlPane"));
const DomPane = lazy(() => import("./panes/DomPane"));
const GuidePane = lazy(() => import("./panes/GuidePane"));

const SPLIT_PCT_KEY = "texlate.reader.splitPct";

const clampSplit = (v: number): number =>
    clamp(v, SPLIT_PCT_MIN, SPLIT_PCT_MAX);

const readSavedSplit = (): number | null => {
    try {
        const raw = localStorage.getItem(SPLIT_PCT_KEY);
        if (raw == null) return null;
        const n = Number(raw);
        return Number.isFinite(n) ? clampSplit(n) : null;
    } catch {
        return null;
    }
};

const writeSavedSplit = (v: number): void => {
    try {
        localStorage.setItem(SPLIT_PCT_KEY, String(clampSplit(v)));
    } catch {
        /* 忽略 storage 限制 */
    }
};

/** 顶栏统计胶囊文案：有 token 用量时仅展示紧凑用量（及缓存命中率），否则回退引擎名 */
export function formatStatsPill(
    st: ResultStats | null | undefined,
    publishedEngine?: string | null,
): string {
    const tok = st?.tokens ?? (st?.prompt ?? 0) + (st?.completion ?? 0);
    if (tok > 0) {
        const parts = [`${fmtCompactTokens(tok)} tok`];
        if (st?.cacheHitRate != null && (st.prompt ?? 0) > 0) {
            parts.push(fmtCachePct(st.cacheHitRate, 0));
        }
        return parts.join(" · ");
    }
    return publishedEngine ?? "";
}

export interface ReaderShellProps {
    taskId: string;
}

export default function ReaderShell(props: ReaderShellProps) {
    const [panesEl, setPanesEl] = createSignal<HTMLDivElement | undefined>();
    let liveEl: HTMLDivElement | undefined;
    let sharePop: HTMLDivElement | undefined;
    let shareBtnEl: HTMLButtonElement | undefined;
    let statsPop: HTMLDivElement | undefined;
    let statsBtnEl: HTMLButtonElement | undefined;
    let outlineBtnEl: HTMLButtonElement | undefined;

    // 严格无环 DAG：readerStore → overlayHost → navController → commandBus / alignController
    const store = createReaderStore({
        taskId: () => props.taskId,
    });
    const overlay = createOverlayHost({
        shareBtnEl: () => shareBtnEl,
        statsBtnEl: () => statsBtnEl,
    });
    overlay.setSidebarTriggerEl(() => outlineBtnEl);
    const nav = createNavController(store, overlay);
    const cmd = createCommandBus(store, nav, overlay, {
        panesEl: () => panesEl(),
        liveEl: () => liveEl,
    });
    const align = createAlignController(store, nav, overlay);

    // 恢复用户偏好的分栏比例（仅在拖拽松手 / 键盘调整 / 双击复位时写入）
    const savedSplit = readSavedSplit();
    if (savedSplit !== null) nav.setSplitPct(savedSplit);

    // done 含警告默认收起为单行摘要条，避免每次打开成品论文都把 PDF 往下挤；
    // partial / failed 等异常终态维持默认展开
    let lastDoneFoldTaskId: string | null = null;
    createEffect(() => {
        const s = store.task();
        if (!s || s.status !== "done" || !store.doneWarnings()) {
            if (!s || s.status !== "done") lastDoneFoldTaskId = null;
            return;
        }
        if (lastDoneFoldTaskId === s.task_id) return;
        lastDoneFoldTaskId = s.task_id;
        store.setBannerFold(true);
    });

    const onDividerKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Home") {
            e.preventDefault();
            nav.setSplitPct(0.5);
            writeSavedSplit(0.5);
            return;
        }
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const step = e.shiftKey ? 0.05 : 0.02;
        const dir = e.key === "ArrowLeft" ? -1 : 1;
        const logicalDir = store.swapped() ? -dir : dir;
        const next = clampSplit(nav.splitPct() + logicalDir * step);
        nav.setSplitPct(next);
        writeSavedSplit(next);
    };

    // 分享/统计弹层外部点击收起（Escape 由统一 overlayHost.EscStack 接管，标记事件防与 PdfSidebar 双塌）
    bindMenuDismiss({
        open: overlay.shareOpen,
        close: (ev) => {
            overlay.markDismissed(ev);
            overlay.closeCardIf("share", false);
        },
        wrap: () => sharePop,
        trigger: () => shareBtnEl,
        handleEscape: false,
    });
    bindMenuDismiss({
        open: overlay.statsOpen,
        close: (ev) => {
            overlay.markDismissed(ev);
            overlay.closeCardIf("stats", false);
        },
        wrap: () => statsPop,
        trigger: () => statsBtnEl,
        handleEscape: false,
    });

    const hasReaderView = () => {
        const v = store.view();
        return v === "pdf" || v === "html" || v === "dom";
    };

    const [mountedSides, setMountedSides] = createSignal<
        Partial<Record<DocId, boolean>>
    >({});
    createEffect(() => {
        if (!hasReaderView()) return;
        const m = store.mode();
        if (m === "guide") return;
        setMountedSides((prev) => {
            const needOrig = m === "split" || m === "original";
            const needTrans = m === "split" || m === "translated";
            if (
                (!needOrig || prev.original) &&
                (!needTrans || prev.translated)
            ) {
                return prev;
            }
            return {
                ...prev,
                ...(needOrig ? { original: true } : {}),
                ...(needTrans ? { translated: true } : {}),
            };
        });
    });
    const isMounted = (side: DocId) => !!mountedSides()[side];

    // 每个 PDF 侧的错误重试 nonce（重挂刷新 pdfSession）
    const [pdfNonces, setPdfNonces] = createSignal<Record<DocId, number>>({
        original: 0,
        translated: 0,
    });

    // 统一目录/缩略图抽屉与 PDF 回退查找共用的活动 PDF 窗格句柄
    const activePdfHandle = createMemo<PdfPaneHandle | null>(() => {
        if (!store.isPdf() || store.mode() === "guide") return null;
        const handles = store.handles();
        const active = store.active();
        const candidates: DocId[] =
            store.mode() === "split"
                ? [active, other(active)]
                : [store.mode() as DocId];
        for (const side of candidates) {
            const h = handles[side];
            if (h?.kind === "pdf" && h.session) return h;
        }
        return null;
    });
    const drawerSession = () => activePdfHandle()?.session ?? null;

    const highlightPdfPanes = (q: string) => {
        const trimmed = q.trim();
        for (const side of ["original", "translated"] as const) {
            if (!store.paneVisible(side)) continue;
            const h = store.handles()[side];
            if (h?.kind !== "pdf" || !h.session) continue;
            if (!trimmed) {
                h.session.eventBus.dispatch("findbarclose", {});
                setPdfFindScrollSuppressed(h.session.findController, false);
                continue;
            }
            setPdfFindScrollSuppressed(h.session.findController, true);
            h.session.eventBus.dispatch("find", {
                query: trimmed,
                phraseSearch: true,
                caseSensitive: false,
                entireWord: false,
                highlightAll: true,
                matchDiacritics: false,
                findPrevious: false,
            });
        }
    };

    // 切离 PDF 时收起目录抽屉（guide 模式下的 find/lightbox/cards 由 overlayHost.closeHiddenOverlays 单源托管）
    createEffect(() => {
        if (!store.isPdf()) {
            overlay.setSidebarOpen(false);
        }
    });

    // 分栏条/空白区滚轮转发到活动窗格
    onMount(() => {
        const onWheel = (e: WheelEvent) => {
            const pe = panesEl();
            if (e.ctrlKey || e.metaKey || !pe) return;
            const tgt = e.target as Element | null;
            if (!tgt || !pe.contains(tgt)) return;
            if (
                tgt.closest(".pane") ||
                tgt.closest(".guide") ||
                tgt.closest(".pane-side") ||
                tgt.closest(".findbar") ||
                tgt.closest(".nav-chip")
            )
                return;
            const el = store.handles()[store.active()]?.el;
            if (!el) return;
            const k = e.deltaMode === 1 ? 16 : 1;
            el.scrollTop += e.deltaY * k;
            el.scrollLeft += e.deltaX * k;
        };
        document.addEventListener("wheel", onWheel, { passive: true });
        onCleanup(() => document.removeEventListener("wheel", onWheel));
    });

    // ---------- 窗格生命周期枢纽 ----------
    const takeTargetPosFor = (side: DocId): Pos | undefined => {
        const pending = store.takePendingPos(side);
        if (pending) {
            store.restoredSides.add(side);
            return pending;
        }
        if (!store.restoredSides.has(side)) {
            store.restoredSides.add(side);
            const ds = nav.deepSeqTarget(side);
            const saved = ds ? null : store.info()?.reading?.positions?.[side];
            return ds ?? saved ?? undefined;
        }
        return undefined;
    };

    const paneReady = (side: DocId, h: AnyHandle) => {
        store.setHandles((prev) => ({ ...prev, [side]: h }));
        const hasBothSaved =
            !store.restoredSides.has(side) &&
            !!store.info()?.reading?.positions?.[other(side)];
        if (h.kind !== "pdf") {
            const target = takeTargetPosFor(side);
            if (target) {
                if (hasBothSaved) nav.holdAfterJump();
                h.jump(target);
            }
        } else if (hasBothSaved && store.paneVisible(side)) {
            nav.holdAfterJump();
        }
        const pd = nav.consumePendingMirror(side);
        if (pd !== undefined) {
            nav.mirrorTo(side, pd.dest, 2, {
                srcSide: pd.srcSide,
                epoch: pd.epoch,
                source: pd.source,
                hasBase: pd.hasBase,
            });
        }
        cmd.wireSelPane(side);
        align.syncPanes();
    };

    const paneDisposed = (side: DocId, h: AnyHandle) => {
        if (store.handles()[side] === h) {
            nav.flushSave();
            cmd.unwireSelPane(side);
        }
        store.setHandles((prev) => {
            if (prev[side] !== h) return prev;
            const next = { ...prev };
            delete next[side];
            return next;
        });
        align.syncPanes();
    };

    // ---------- 辅助渲染块 ----------

    const renderShare = () => (
        <ShareBlock
            when={store.canShare()}
            busy={store.share.busy()}
            result={store.share.result()}
            error={store.share.error()}
            onPack={() => void store.share.pack()}
        />
    );

    const gridSlot = () => {
        const c = store.live()?.chunk;
        const items = store.live()?.chunkItems ?? [];
        if (!c || !items.length) return undefined;
        return (
            <ProgressGrid
                total={c.total}
                done={c.done}
                cached={c.cached}
                failed={c.failed}
                items={items}
            />
        );
    };

    const renderResultBody = (st: string) => (
        <ResultBody
            st={st}
            task={store.task()}
            retryError={store.retry.retryError()}
            retrying={store.retry.retrying()}
            authKey={store.retry.authKey()}
            onAuthKey={store.retry.setAuthKey}
            onRetry={() => void store.retry.run()}
            canTryHtml={store.html.can()}
            htmlBusy={store.html.htmlBusy()}
            htmlErr={store.html.htmlErr()}
            onTryHtml={() => void store.html.run()}
            stats={store.resultStats()}
            grid={gridSlot()}
            share={st === "done" ? undefined : renderShare()}
        />
    );

    const renderDownloads = () => (
        <Show when={store.downloads().length > 0}>
            <ul class="file-list">
                <For each={store.downloads()}>
                    {(d) => (
                        <li>
                            <a href={d.url} download="">
                                {d.label}
                            </a>
                        </li>
                    )}
                </For>
            </ul>
        </Show>
    );

    const paneLoading = () => (
        <div class="pane-veil">
            <div class="spinner" role="status" aria-label={t.reader.loading} />
        </div>
    );

    const renderSlot = (side: DocId) => {
        const version = () =>
            store.info()?.documents[side]?.version || undefined;
        const pdfKey = () =>
            version() ? `${version()}#${pdfNonces()[side]}` : undefined;

        return (
            <div
                class="pane-slot"
                style={{
                    display: store.paneVisible(side) ? "" : "none",
                    "--split-grow":
                        store.mode() === "split"
                            ? String(
                                  side === "original"
                                      ? nav.splitPct()
                                      : 1 - nav.splitPct(),
                              )
                            : undefined,
                }}
            >
                <Show when={isMounted(side)}>
                    <Show
                        when={store.view() !== "dom"}
                        fallback={
                            <Show
                                when={version()}
                                keyed
                                fallback={
                                    <div class="pane-veil pane-empty">
                                        <p class="muted">
                                            {t.reader.docMissing}
                                        </p>
                                    </div>
                                }
                            >
                                {(_v) => (
                                    <Suspense fallback={paneLoading()}>
                                        <DomPane
                                            side={side}
                                            url={store.docUrl(side)}
                                            zoom={store.zoom()}
                                            currentArxivId={
                                                store.task()?.arxiv_id ??
                                                store.summary()?.arxiv_id ??
                                                null
                                            }
                                            chunks={store.dual()?.chunks ?? []}
                                            active={store.active() === side}
                                            overlay={overlay}
                                            onUsageIndex={(idx) =>
                                                store.setUsageIndex(side, idx)
                                            }
                                            pairUsageIndex={() =>
                                                store.usageIndexOf(other(side))
                                            }
                                            onReady={(h) => paneReady(side, h)}
                                            onDispose={(h) =>
                                                paneDisposed(side, h)
                                            }
                                            onActivate={() =>
                                                store.setActive(side)
                                            }
                                            onScroll={() =>
                                                nav.onUserScroll(side)
                                            }
                                            onNavBegin={nav.onNavBegin}
                                            onDestJump={(d, pre, post) =>
                                                nav.onDestJump(
                                                    side,
                                                    d,
                                                    pre,
                                                    post,
                                                )
                                            }
                                        />
                                    </Suspense>
                                )}
                            </Show>
                        }
                    >
                        <Show
                            when={store.view() !== "html"}
                            fallback={
                                <Suspense fallback={paneLoading()}>
                                    <HtmlPane
                                        side={side}
                                        chunks={store.dual()?.chunks ?? []}
                                        zoom={store.zoom()}
                                        currentArxivId={
                                            store.task()?.arxiv_id ??
                                            store.summary()?.arxiv_id ??
                                            null
                                        }
                                        canRetranslate={store.canRetranslate()}
                                        onRetranslate={(seq) =>
                                            store.retranslateChunk(seq)
                                        }
                                        isRetxPending={store.isRetxPending}
                                        active={store.active() === side}
                                        overlay={overlay}
                                        onReady={(h) => paneReady(side, h)}
                                        onDispose={(h) => paneDisposed(side, h)}
                                        onActivate={() => store.setActive(side)}
                                        onScroll={() => nav.onUserScroll(side)}
                                        onNavBegin={nav.onNavBegin}
                                        onDestJump={(d, pre, post) =>
                                            nav.onDestJump(side, d, pre, post)
                                        }
                                    />
                                </Suspense>
                            }
                        >
                            <Show
                                when={pdfKey()}
                                keyed
                                fallback={
                                    <div class="pane-veil pane-empty">
                                        <p class="muted">
                                            {t.reader.docMissing}
                                        </p>
                                    </div>
                                }
                            >
                                {(_v) => (
                                    <PdfPane
                                        url={store.docUrl(side)}
                                        side={side}
                                        scaleValue={store.zoom()}
                                        onZoom={(z) => nav.applyZoom(z, side)}
                                        currentArxivId={
                                            store.task()?.arxiv_id ??
                                            store.summary()?.arxiv_id ??
                                            null
                                        }
                                        visible={store.paneVisible(side)}
                                        dividerDragging={nav.dividerDragging()}
                                        takeTargetPos={() =>
                                            takeTargetPosFor(side)
                                        }
                                        active={store.active() === side}
                                        citeIndex={store.citeIndex()}
                                        overlay={overlay}
                                        onReady={(h) => paneReady(side, h)}
                                        onDispose={(h) => paneDisposed(side, h)}
                                        onPageChange={(p) =>
                                            nav.setPageNums((s) => ({
                                                ...s,
                                                [side]: p,
                                            }))
                                        }
                                        onActivate={() => store.setActive(side)}
                                        onScroll={() => nav.onUserScroll(side)}
                                        onNavBegin={nav.onNavBegin}
                                        onDestJump={(d, pre, post, source) =>
                                            nav.onDestJump(
                                                side,
                                                d,
                                                pre,
                                                post,
                                                source,
                                            )
                                        }
                                        onDocTitle={(ti) =>
                                            store.setDocTitles((m) => ({
                                                ...m,
                                                [side]: ti,
                                            }))
                                        }
                                        onSettled={() =>
                                            store.setPdfSettled(true)
                                        }
                                        onReload={() =>
                                            setPdfNonces((m) => ({
                                                ...m,
                                                [side]: m[side] + 1,
                                            }))
                                        }
                                    />
                                )}
                            </Show>
                        </Show>
                    </Show>
                </Show>

                <Show when={nav.drift()[side]}>
                    <button
                        type="button"
                        class="jump-back"
                        onClick={() => nav.jumpBack(side)}
                    >
                        ⌖ {t.reader.jumpBack}
                    </button>
                </Show>
            </div>
        );
    };

    const showDoneShare = createMemo(
        () => store.core()?.status === "done" && store.canShare(),
    );

    const showStatsBtn = createMemo(() => {
        const c = store.core();
        if (!c) return false;
        const d = store.task();
        return (
            store.resultStats() != null ||
            Boolean(c.published_engine) ||
            (d?.warnings?.length ?? 0) > 0
        );
    });

    const statsPill = createMemo(() =>
        formatStatsPill(store.resultStats(), store.core()?.published_engine),
    );

    // 卸载阅读器主视图或进入重试/错误态时清空全部浮层；按钮隐藏时同步关闭对应幽灵卡片
    createEffect(() => {
        if (!hasReaderView() || store.activeTask() || store.fatal()) {
            overlay.resetAll();
            return;
        }
        if (overlay.shareOpen() && !showDoneShare()) {
            overlay.closeCardIf("share", false);
        }
        if (overlay.statsOpen() && !showStatsBtn()) {
            overlay.closeCardIf("stats", false);
        }
    });

    const navBackLabel = () =>
        !nav.navStack.topSource() || nav.navStack.topSource() === "link"
            ? t.cite.navBack
            : t.cite.navBackJump;
    const navFwdLabel = () =>
        !nav.navStack.nextSource() || nav.navStack.nextSource() === "link"
            ? t.cite.navFwd
            : t.cite.navFwdJump;

    const paper = createMemo(() => readerPalette(currentPdfTheme()));
    // ---------- 渲染 ----------
    return (
        <div
            class="reader"
            data-page-theme={paper().scheme}
            data-paper-mode={paper().renderMode}
            style={paper().style}
        >
            <Show when={store.fatal()}>
                <main class="reader-fatal">
                    <p>{store.fatal()}</p>
                    <button
                        type="button"
                        class="btn-ghost"
                        onClick={store.reload}
                    >
                        {t.reader.retry}
                    </button>
                </main>
            </Show>

            <Show when={!store.fatal() && store.activeTask()}>
                <TaskProgress
                    task={store.core()}
                    live={store.live()}
                    title={store.title()}
                    onCancel={store.cancelCurrent}
                />
            </Show>

            <Show
                when={!store.fatal() && !store.activeTask() && hasReaderView()}
            >
                <div class="tb-host">
                    <Toolbar
                        taskId={props.taskId}
                        title={store.title()}
                        status={store.core()?.status}
                        mode={store.mode()}
                        syncing={store.syncing()}
                        zoom={store.zoom()}
                        page={nav.pageNums()[store.active()]}
                        numPages={store.pageCounts()[store.active()]}
                        downloads={store.downloads()}
                        arxivId={store.core()?.arxiv_id ?? undefined}
                        fromTitle={
                            nav.fromTask()
                                ? (taskStore.summary(nav.fromTask()!)?.title ??
                                  taskStore.detail(nav.fromTask()!)?.title ??
                                  nav.fromTask()!)
                                : undefined
                        }
                        pageUnit={
                            store.isPdf() ? undefined : t.reader.pageUnitChunk
                        }
                        onMode={nav.planModeChange}
                        onSync={nav.setSync}
                        onZoom={nav.applyZoom}
                        onGotoPage={nav.gotoPage}
                        onSwap={() => store.setSwapped((v) => !v)}
                        onRetry={() => void store.retry.run()}
                        onCancel={store.cancelCurrent}
                        onHelp={() => overlay.setHelpOpen(true)}
                        onShare={
                            showDoneShare()
                                ? () => overlay.toggleShare()
                                : undefined
                        }
                        shareOpen={overlay.shareOpen()}
                        shareBtnRef={(el) => (shareBtnEl = el)}
                        onStats={
                            showStatsBtn()
                                ? () => overlay.toggleStats()
                                : undefined
                        }
                        statsOpen={overlay.statsOpen()}
                        statsPill={statsPill()}
                        statsBtnRef={(el) => (statsBtnEl = el)}
                        onRefs={() => overlay.setRefsOpen(true)}
                        refsTotal={cmd.refsTotal()}
                        refsCount={cmd.refsCount()}
                        onToggleOutline={
                            store.isPdf() && store.mode() !== "guide"
                                ? () => overlay.setSidebarOpen((v) => !v)
                                : undefined
                        }
                        outlineOpen={overlay.sidebarOpen()}
                        outlineBtnRef={(el) => (outlineBtnEl = el)}
                        onOpenDownloads={store.ensureManifest}
                    />
                    <Show when={overlay.statsOpen() && showStatsBtn()}>
                        <div
                            class="stats-pop"
                            ref={(el) => (statsPop = el)}
                            role="dialog"
                            aria-label={t.reader.statsTitle}
                        >
                            <div class="stats-pop-head">
                                <strong>{t.reader.statsTitle}</strong>
                                <div class="stats-pop-meta">
                                    <Show when={store.core()?.published_engine}>
                                        {(eng) => (
                                            <span
                                                class="fx-badge"
                                                title={t.reader.statsEngine}
                                            >
                                                {eng()}
                                            </span>
                                        )}
                                    </Show>
                                    <Show when={store.core()?.model}>
                                        {(m) => (
                                            <span
                                                class="muted stats-pop-model"
                                                title={`${t.reader.statsModel}: ${m()}`}
                                            >
                                                {m()}
                                            </span>
                                        )}
                                    </Show>
                                </div>
                                <button
                                    type="button"
                                    class="pop-close"
                                    aria-label={t.pane.close}
                                    title={t.pane.close}
                                    onClick={() => overlay.closeCard()}
                                >
                                    <Icon name="close" size={14} />
                                </button>
                            </div>
                            <StatsDetails stats={store.resultStats()} />
                            <WarningsList
                                warnings={store.task()?.warnings ?? []}
                            />
                        </div>
                    </Show>
                    <Show when={overlay.shareOpen() && showDoneShare()}>
                        <div
                            class="share-pop"
                            ref={(el) => (sharePop = el)}
                            role="dialog"
                            aria-label={t.reader.shareBtn}
                        >
                            <div class="share-pop-head">
                                <p class="share-pop-text">
                                    {t.reader.shareBanner}
                                </p>
                                <button
                                    type="button"
                                    class="pop-close"
                                    aria-label={t.pane.close}
                                    title={t.pane.close}
                                    onClick={() => overlay.closeCard()}
                                >
                                    <Icon name="close" size={14} />
                                </button>
                            </div>
                            {renderShare()}
                        </div>
                    </Show>
                    <Show when={overlay.refsOpen()}>
                        <RefsPanel
                            {...cmd.refsPanelProps()}
                            onClose={() => overlay.setRefsOpen(false)}
                        />
                    </Show>
                </div>

                <Show
                    when={
                        store.resultStatus() ??
                        (store.doneWarnings() ? "done" : null)
                    }
                >
                    {(st) => (
                        <section
                            class={`result-banner st-${st()}`}
                            classList={{ folded: store.bannerFold() }}
                        >
                            <Show
                                when={!store.bannerFold()}
                                fallback={
                                    <button
                                        type="button"
                                        class="rb-fold-line"
                                        title={t.reader.resultExpand}
                                        onClick={() =>
                                            store.setBannerFold(false)
                                        }
                                    >
                                        <span>
                                            {foldedBannerLabel(
                                                st(),
                                                store.task()?.warnings
                                                    ?.length ?? 0,
                                            )}
                                        </span>
                                        <span class="rb-fold-hint">
                                            {t.reader.resultExpand} ⌄
                                        </span>
                                    </button>
                                }
                            >
                                {renderResultBody(st())}
                                <button
                                    type="button"
                                    class="rb-fold"
                                    aria-label={t.reader.resultFold}
                                    title={t.reader.resultFold}
                                    onClick={() => store.setBannerFold(true)}
                                >
                                    ⌃ {t.reader.resultFold}
                                </button>
                            </Show>
                        </section>
                    )}
                </Show>

                <div
                    class="panes"
                    ref={(el) => setPanesEl(el)}
                    classList={{
                        swapped: store.swapped(),
                        single: store.mode() !== "split",
                        guide: store.mode() === "guide",
                    }}
                >
                    {renderSlot("original")}
                    <Show when={store.mode() === "split"}>
                        <div
                            class="pane-divider"
                            role="separator"
                            tabIndex={0}
                            aria-orientation="vertical"
                            aria-label={t.reader.splitDivider}
                            aria-valuenow={Math.round(nav.splitPct() * 100)}
                            aria-valuemin={Math.round(SPLIT_PCT_MIN * 100)}
                            aria-valuemax={Math.round(SPLIT_PCT_MAX * 100)}
                            title={t.reader.splitDividerTip}
                            style={{
                                cursor: "col-resize",
                                flex: "none",
                                width: "5px",
                                "margin-inline": "-2px",
                            }}
                            onPointerDown={(e) => {
                                const pe = panesEl();
                                if (pe)
                                    nav.onDividerDown(e, pe, (pct) =>
                                        writeSavedSplit(pct),
                                    );
                            }}
                            onKeyDown={onDividerKeyDown}
                            onDblClick={() => {
                                nav.setSplitPct(0.5);
                                writeSavedSplit(0.5);
                            }}
                        />
                    </Show>
                    {renderSlot("translated")}
                    <Show when={store.mode() === "guide"}>
                        <Suspense fallback={paneLoading()}>
                            <GuidePane
                                arxivId={store.core()?.arxiv_id ?? undefined}
                            />
                        </Suspense>
                    </Show>
                    <Show when={store.isPdf() && store.mode() !== "guide"}>
                        <PdfSidebar
                            open={overlay.sidebarOpen()}
                            session={drawerSession}
                            triggerEl={() => outlineBtnEl}
                            dismissBlocked={overlay.shouldBlockSidebarDismiss}
                            onClose={() => overlay.setSidebarOpen(false)}
                            onOutlineJump={(dest) =>
                                activePdfHandle()?.goToDest(dest, "outline")
                            }
                        />
                    </Show>
                    <Show when={store.mode() !== "guide"}>
                        <FindBar
                            open={overlay.findOpen()}
                            chunks={store.dual()?.chunks ?? []}
                            seqpos={store.seqposMap()}
                            activeSide={store.active()}
                            eventBus={() =>
                                activePdfHandle()?.session?.eventBus
                            }
                            querySeed={cmd.findSeed()}
                            inputRef={cmd.setFindInputRef}
                            onJumpMatch={(m, q) => {
                                nav.jumpToSeq(m.seq, m.page);
                                highlightPdfPanes(q);
                            }}
                            onHighlightPdf={(q) => highlightPdfPanes(q)}
                            onBeforeFallbackFind={() =>
                                setPdfFindScrollSuppressed(
                                    activePdfHandle()?.session?.findController,
                                    false,
                                )
                            }
                            onClose={() => cmd.closeFind()}
                        />
                    </Show>
                    <Show
                        when={
                            store.mode() !== "guide" &&
                            (nav.navStack.canBack() || nav.navStack.canFwd())
                        }
                    >
                        <div
                            class="nav-chip"
                            role="region"
                            aria-label={t.cite.navBackJump}
                        >
                            <Show when={nav.navStack.canBack()}>
                                <button
                                    type="button"
                                    class="nav-chip-btn"
                                    title={`${navBackLabel()} (Alt+←)`}
                                    onClick={() => nav.navBack()}
                                >
                                    ↩ {navBackLabel()}
                                </button>
                            </Show>
                            <Show when={nav.navStack.canFwd()}>
                                <button
                                    type="button"
                                    class="nav-chip-btn"
                                    title={`${navFwdLabel()} (Alt+→)`}
                                    onClick={() => nav.navFwd()}
                                >
                                    ↪ {navFwdLabel()}
                                </button>
                            </Show>
                            <button
                                type="button"
                                class="nav-chip-close"
                                title={t.pane.close}
                                aria-label={t.pane.close}
                                onClick={() => nav.clearNav()}
                            >
                                <Icon name="close" size={12} />
                            </button>
                        </div>
                    </Show>
                </div>

                <Show when={settingsStore.floatbar()}>
                    <FloatBar
                        itemsFor={cmd.barItemsFor}
                        onAction={cmd.barAction}
                        suppressed={cmd.barSuppressed}
                        observeEls={cmd.barObserveEls}
                    />
                </Show>

                <ReaderOverlayHost overlay={overlay} store={store} cmd={cmd} />

                <div
                    class="sr-only"
                    aria-live="polite"
                    ref={(el) => (liveEl = el)}
                />
                <Show when={overlay.helpOpen()}>
                    <HelpOverlay
                        open={overlay.helpOpen}
                        onClose={() => overlay.setHelpOpen(false)}
                    />
                </Show>
            </Show>

            <Show
                when={
                    !store.fatal() &&
                    !store.activeTask() &&
                    store.resultStatus() &&
                    (store.view() === "files" || store.view() === "empty")
                }
            >
                <main class="result-panel-wrap">
                    <section class={`result-panel st-${store.resultStatus()}`}>
                        {renderResultBody(store.resultStatus()!)}
                        {renderDownloads()}
                    </section>
                </main>
            </Show>

            <Show
                when={
                    !store.fatal() &&
                    !store.activeTask() &&
                    !store.resultStatus() &&
                    (store.view() === "files" || store.view() === "empty")
                }
            >
                <main class="result-panel-wrap">
                    <section class="result-panel">
                        <Show
                            when={store.downloads().length > 0}
                            fallback={<p class="muted">{t.reader.notReady}</p>}
                        >
                            <h2 class="rp-status">{t.reader.filesTitle}</h2>
                            <p class="muted">{t.reader.filesHint}</p>
                            {renderDownloads()}
                        </Show>
                        {renderShare()}
                    </section>
                </main>
            </Show>

            <Show
                when={
                    !store.fatal() &&
                    !store.activeTask() &&
                    store.view() === "loading"
                }
            >
                <main
                    class="reader-skel"
                    role="status"
                    aria-label={t.reader.loading}
                >
                    <div class="reader-skel-bar" aria-hidden="true">
                        <i class="rsk-pill wide" />
                        <i class="rsk-pill" />
                        <i class="rsk-pill" />
                    </div>
                    <div
                        class="reader-skel-panes"
                        classList={{ single: store.mode() !== "split" }}
                        aria-hidden="true"
                    >
                        <div class="reader-skel-pane" />
                        <Show when={store.mode() === "split"}>
                            <div class="reader-skel-pane" />
                        </Show>
                        <span class="spinner reader-skel-spin" />
                    </div>
                </main>
            </Show>
        </div>
    );
}
