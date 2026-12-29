// ReaderShell —— 统一阅读器壳层（合并原 pages/Reader.tsx + ReaderView.tsx + PaneSlot.tsx）。
// 装配 4 个严格有向无环控制器：readerStore → navController → commandBus → alignController。
// 删除重复 buildCiteIndex、公式卡走声明式 <LatexCard>。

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
import type { KeptRef } from "../api/client";
import { keptRefs } from "../stores/keptRefs";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";
import { toast } from "../stores/toastStore";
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
import CiteCard, { CiteCardBody } from "./cards/CiteCard";
import LatexCard from "./cards/LatexCard";
import { PopoverCard } from "./cards/PopoverCard";
import RefsPanel from "./cards/RefsPanel";
import RefTaskChip from "../components/RefTaskChip";
import HtmlPane from "./panes/HtmlPane";
import DomPane from "./panes/DomPane";
import GuidePane from "./panes/GuidePane";
import {
    FindBar,
    PdfSidebar,
    setPdfFindScrollSuppressed,
} from "./panes/PdfChrome";
import type { PaneHandle } from "./pdf/pdfAnchors";
import { copyText } from "./cite/copyLatex";
import { createReaderStore, type AnyHandle } from "./state/readerStore";
import {
    createNavController,
    SPLIT_PCT_MAX,
    SPLIT_PCT_MIN,
} from "./state/navController";
import { createCommandBus } from "./state/commandBus";
import { createAlignController } from "./state/alignController";

const PdfPane = lazy(() => import("./panes/PdfPane"));

export function preloadPdfPane(): Promise<unknown> {
    return PdfPane.preload();
}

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

    const [drawerOpen, setDrawerOpen] = createSignal(false);

    // 4 个严格 DAG 控制器：readerStore → navController → commandBus → alignController
    const store = createReaderStore({
        taskId: () => props.taskId,
    });
    const nav = createNavController(store);
    const cmd = createCommandBus(store, nav, {
        panesEl: () => panesEl(),
        liveEl: () => liveEl,
        shareBtnEl: () => shareBtnEl,
        statsBtnEl: () => statsBtnEl,
    });
    const align = createAlignController(store, nav, cmd);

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

    // 分享/统计弹层外部点击收起（Escape 由统一 EscStack 接管，避免双塌两层）
    bindMenuDismiss({
        open: cmd.shareOpen,
        close: () => cmd.setShareOpen(false),
        wrap: () => sharePop,
        trigger: () => shareBtnEl,
        handleEscape: false,
    });
    bindMenuDismiss({
        open: cmd.statsOpen,
        close: () => cmd.setStatsOpen(false),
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
    const activePdfHandle = createMemo<PaneHandle | null>(() => {
        if (!store.isPdf() || store.mode() === "guide") return null;
        const handles = store.handles();
        const active = store.active();
        const candidates: DocId[] =
            store.mode() === "split"
                ? [active, other(active)]
                : [store.mode() as DocId];
        for (const side of candidates) {
            const h = handles[side];
            if (h && "session" in h && h.session) return h;
        }
        return null;
    });
    const drawerSession = () => activePdfHandle()?.session ?? null;

    const highlightPdfPanes = (q: string) => {
        const trimmed = q.trim();
        for (const side of ["original", "translated"] as const) {
            if (!store.paneVisible(side)) continue;
            const h = store.handles()[side];
            if (!h || !("session" in h) || !h.session) continue;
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

    // 切离 PDF 或进入导读模式时自动收起抽屉/查找浮条
    createEffect(() => {
        if (!store.isPdf() || store.mode() === "guide") {
            setDrawerOpen(false);
        }
        if (store.mode() === "guide" && cmd.findOpen()) {
            cmd.closeFind();
        }
    });

    // 分栏条/空白区滚轮转发到活动窗格
    onMount(() => {
        if (store.view() !== "html" && store.view() !== "dom") {
            void PdfPane.preload().catch(() => {});
        }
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
            let el: HTMLElement | undefined;
            try {
                el = store.handles()[store.active()]?.el;
            } catch {
                return;
            }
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
        if (!("syncLayout" in h) || !h.syncLayout) {
            const target = takeTargetPosFor(side);
            if (target) {
                if (hasBothSaved) nav.holdAfterJump();
                try {
                    h.jump(target);
                } catch {
                    /* PDF 会话已卸载，跳过迟到跳转 */
                }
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
    const citeKept = (key: string) => keptRefs.isKept(key);
    const onToggleKeep = (key: string, payload: KeptRef) => {
        keptRefs.toggle(props.taskId, key, payload);
    };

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
                                    <DomPane
                                        side={side}
                                        url={store.docUrl(side)}
                                        zoom={store.zoom()}
                                        currentArxivId={
                                            store.task()?.arxiv_id ?? null
                                        }
                                        chunks={store.dual()?.chunks ?? []}
                                        active={store.active() === side}
                                        citeMeta={store.citeMeta}
                                        citeKept={citeKept}
                                        onToggleKeep={onToggleKeep}
                                        onUsageIndex={(idx) =>
                                            store.setUsageIndex(side, idx)
                                        }
                                        pairUsageIndex={() =>
                                            store.usageIndexOf(other(side))
                                        }
                                        onReady={(h) => paneReady(side, h)}
                                        onDispose={(h) => paneDisposed(side, h)}
                                        onActivate={() => store.setActive(side)}
                                        onScroll={() => nav.onUserScroll(side)}
                                        onNavBegin={nav.onNavBegin}
                                        onDestJump={(d, pre, post) =>
                                            nav.onDestJump(side, d, pre, post)
                                        }
                                    />
                                )}
                            </Show>
                        }
                    >
                        <Show
                            when={store.view() !== "html"}
                            fallback={
                                <HtmlPane
                                    side={side}
                                    chunks={store.dual()?.chunks ?? []}
                                    zoom={store.zoom()}
                                    currentArxivId={
                                        store.task()?.arxiv_id ?? null
                                    }
                                    canRetranslate={store.canRetranslate()}
                                    onRetranslate={(seq) =>
                                        store.retranslateChunk(seq)
                                    }
                                    isRetxPending={store.isRetxPending}
                                    active={store.active() === side}
                                    onReady={(h) => paneReady(side, h)}
                                    onDispose={(h) => paneDisposed(side, h)}
                                    onActivate={() => store.setActive(side)}
                                    onScroll={() => nav.onUserScroll(side)}
                                    onNavBegin={nav.onNavBegin}
                                    onDestJump={(d, pre, post) =>
                                        nav.onDestJump(side, d, pre, post)
                                    }
                                />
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
                                    <Suspense
                                        fallback={
                                            <div class="pane-veil">
                                                <div
                                                    class="spinner"
                                                    role="status"
                                                    aria-label={
                                                        t.pane.pdfLoading
                                                    }
                                                />
                                            </div>
                                        }
                                    >
                                        <PdfPane
                                            url={store.docUrl(side)}
                                            side={side}
                                            scaleValue={store.zoom()}
                                            currentArxivId={
                                                store.task()?.arxiv_id ?? null
                                            }
                                            visible={store.paneVisible(side)}
                                            dividerDragging={nav.dividerDragging()}
                                            hasSentmap={
                                                store.sentmap() !== null
                                            }
                                            takeTargetPos={() =>
                                                takeTargetPosFor(side)
                                            }
                                            active={store.active() === side}
                                            citeIndex={store.citeIndex()}
                                            citeMeta={store.citeMeta}
                                            citeKept={citeKept}
                                            onToggleKeep={onToggleKeep}
                                            onTranslateRef={(entry) =>
                                                cmd.translateEntry(entry)
                                            }
                                            refStatusOf={(id) =>
                                                taskStore.taskByArxiv(id)
                                            }
                                            onReady={(h) => paneReady(side, h)}
                                            onDispose={(h) =>
                                                paneDisposed(side, h)
                                            }
                                            onPageChange={(p) =>
                                                nav.setPageNums((s) => ({
                                                    ...s,
                                                    [side]: p,
                                                }))
                                            }
                                            onActivate={() =>
                                                store.setActive(side)
                                            }
                                            onScroll={() =>
                                                nav.onUserScroll(side)
                                            }
                                            onNavBegin={nav.onNavBegin}
                                            onDestJump={(
                                                d,
                                                pre,
                                                post,
                                                source,
                                            ) =>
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
                                            onReload={() =>
                                                setPdfNonces((m) => ({
                                                    ...m,
                                                    [side]: m[side] + 1,
                                                }))
                                            }
                                        />
                                    </Suspense>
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

    const showDoneShare = () =>
        store.task()?.status === "done" && store.canShare();

    const showStatsBtn = () => {
        const s = store.task();
        if (!s) return false;
        return (
            store.resultStats() != null ||
            Boolean(s.published_engine) ||
            (s.warnings?.length ?? 0) > 0
        );
    };

    const statsPill = () =>
        formatStatsPill(store.resultStats(), store.task()?.published_engine);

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
                    task={store.task()}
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
                        status={store.task()?.status}
                        mode={store.mode()}
                        syncing={store.syncing()}
                        zoom={store.zoom()}
                        page={nav.pageNums()[store.active()]}
                        numPages={store.pageCounts()[store.active()]}
                        downloads={store.downloads()}
                        arxivId={store.task()?.arxiv_id ?? undefined}
                        fromTitle={
                            nav.fromTask()
                                ? (taskStore.task(nav.fromTask()!)?.title ??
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
                        onHelp={() => cmd.setHelpOpen(true)}
                        onShare={
                            showDoneShare()
                                ? () => cmd.setShareOpen((v) => !v)
                                : undefined
                        }
                        shareOpen={cmd.shareOpen()}
                        shareBtnRef={(el) => (shareBtnEl = el)}
                        onStats={
                            showStatsBtn()
                                ? () => cmd.setStatsOpen((v) => !v)
                                : undefined
                        }
                        statsOpen={cmd.statsOpen()}
                        statsPill={statsPill()}
                        statsBtnRef={(el) => (statsBtnEl = el)}
                        onRefs={() => cmd.setRefsOpen(true)}
                        refsTotal={cmd.refsTotal()}
                        refsCount={cmd.refsCount()}
                        onToggleOutline={
                            store.isPdf() && store.mode() !== "guide"
                                ? () => setDrawerOpen((v) => !v)
                                : undefined
                        }
                        outlineOpen={drawerOpen()}
                        outlineBtnRef={(el) => (outlineBtnEl = el)}
                        onOpenDownloads={store.ensureManifest}
                    />
                    <Show when={cmd.statsOpen() && showStatsBtn()}>
                        <div
                            class="stats-pop"
                            ref={(el) => (statsPop = el)}
                            role="dialog"
                            aria-label={t.reader.statsTitle}
                        >
                            <div class="stats-pop-head">
                                <strong>{t.reader.statsTitle}</strong>
                                <div class="stats-pop-meta">
                                    <Show when={store.task()?.published_engine}>
                                        {(eng) => (
                                            <span
                                                class="fx-badge"
                                                title={t.reader.statsEngine}
                                            >
                                                {eng()}
                                            </span>
                                        )}
                                    </Show>
                                    <Show when={store.task()?.model}>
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
                                    onClick={() => cmd.setStatsOpen(false)}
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
                    <Show when={cmd.shareOpen() && showDoneShare()}>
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
                                    onClick={() => cmd.setShareOpen(false)}
                                >
                                    <Icon name="close" size={14} />
                                </button>
                            </div>
                            {renderShare()}
                        </div>
                    </Show>
                    <Show when={cmd.refsOpen()}>
                        <RefsPanel
                            {...cmd.refsPanelProps()}
                            onClose={() => cmd.setRefsOpen(false)}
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
                                "z-index": 7,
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
                        <GuidePane
                            arxivId={store.task()?.arxiv_id ?? undefined}
                        />
                    </Show>
                    <Show when={store.isPdf() && store.mode() !== "guide"}>
                        <PdfSidebar
                            open={drawerOpen()}
                            session={drawerSession}
                            triggerEl={() => outlineBtnEl}
                            onClose={() => setDrawerOpen(false)}
                            onOutlineJump={(dest) =>
                                activePdfHandle()?.goToDest?.(dest, "outline")
                            }
                        />
                    </Show>
                    <Show when={store.mode() !== "guide"}>
                        <FindBar
                            open={cmd.findOpen()}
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

                <Show when={cmd.menuCard()} keyed>
                    {(c) => (
                        <CiteCard
                            rect={c.rect}
                            onClose={() => cmd.setMenuCard(null)}
                        >
                            <CiteCardBody
                                entry={cmd.citeEntryOf(c.hit.cite)}
                                meta={() =>
                                    store.citeMeta(cmd.citeKeyOf(c.hit.cite))
                                }
                                kept={keptRefs.isKept(
                                    cmd.citeKeyOf(c.hit.cite),
                                )}
                                onToggleKeep={() =>
                                    keptRefs.toggle(
                                        props.taskId,
                                        cmd.citeKeyOf(c.hit.cite),
                                        cmd.citeKeepPayload(c.hit.cite),
                                    )
                                }
                                onJump={() => {
                                    const hit = c.hit;
                                    cmd.setMenuCard(null);
                                    cmd.jumpToCite(hit);
                                }}
                                onTranslate={() =>
                                    cmd.translateEntry({
                                        key: cmd.citeKeyOf(c.hit.cite),
                                        arxivId: cmd.citeEntryOf(c.hit.cite)
                                            .arxivId,
                                    })
                                }
                                refTask={(id) => taskStore.taskByArxiv(id)}
                            />
                        </CiteCard>
                    )}
                </Show>

                <Show when={cmd.latexCard()} keyed>
                    {(lc) => (
                        <LatexCard
                            rect={lc.rect}
                            tex={lc.tex}
                            load={lc.load}
                            inline={lc.inline}
                            onClose={() => cmd.setLatexCard(null)}
                            onCopied={(n, approx) =>
                                toast.ok(cmd.copiedCharsMsg(n, approx))
                            }
                            onCopyFail={() =>
                                toast.err(t.reader.copyLatex.failed)
                            }
                        />
                    )}
                </Show>

                <Show when={cmd.arxivCard()} keyed>
                    {(ac) => (
                        <PopoverCard
                            rect={ac.rect}
                            class="cite-card"
                            ariaLabel={ac.id}
                            width={300}
                            ignoreCloseSel=".pane a[href], a.arxiv-hit"
                            onClose={() => cmd.closeArxivCard()}
                            onCardEnter={() => cmd.arxivCardEnter()}
                            onCardLeave={() => cmd.arxivCardLeave()}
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
                                        onTranslate={() => cmd.ct.submit(ac.id)}
                                    />
                                </div>
                            </div>
                        </PopoverCard>
                    )}
                </Show>

                <div
                    class="sr-only"
                    aria-live="polite"
                    ref={(el) => (liveEl = el)}
                />
                <Show when={cmd.helpOpen()}>
                    <HelpOverlay
                        open={cmd.helpOpen}
                        onClose={() => cmd.setHelpOpen(false)}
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
