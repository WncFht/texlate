// state/readerStore —— 阅读器核心状态仓库（Strict DAG 第 1 层，零上游控制器依赖）。
// 收拢原 pages/Reader.tsx 数据装载 + host/paneRegistry + host/derives + 文献元数据增强 +
// P0 #4 published_rev 原子重载与 store 托管 retranslateChunk(seq)（彻底消除 btn.click() DOM hack
// 与 retxPending 卸载泄漏）。

import {
    batch,
    createEffect,
    createMemo,
    createSignal,
    onCleanup,
    onMount,
} from "solid-js";
import {
    api,
    ApiError,
    apiErrText,
    errText,
    isTerminal,
    landingHash,
    REQUEST_TIMEOUT_MS,
    type DualJson,
    type FileKind,
    type FileManifest,
    type ReaderInfo,
    type SharePackResponse,
    type TaskSnapshot,
    type TaskStatus,
} from "../../api/client";
import { keptRefs } from "../../stores/keptRefs";
import { settingsStore } from "../../stores/settings";
import { taskStore } from "../../stores/tasks";
import { toast } from "../../stores/toastStore";
import { downloadItems } from "../../taskFiles";
import { mergeResultStats } from "../../taskStats";
import { t } from "../../i18n";
import {
    createPositionMapper,
    type Alignment,
    type DocId,
} from "../logic/alignment";
import { resolveReaderView, type ReaderViewState } from "../logic/paneUtils";
import { buildCiteIndex, type RefMeta } from "../cite/citations";
import type { UsageIndex } from "../cite/usages";
import { buildSeqIndex, seqPairs, type SeqIndex } from "../pdf/pdfSeq";
import type { PaneHandle } from "../pdf/pdfAnchors";
import type { HtmlPaneHandle } from "../panes/HtmlPane";
import type { DomPaneHandle } from "../panes/DomPane";
import type { DownloadItem, Mode } from "../chrome/Toolbar";
import type { HitCtx } from "../cmd/hitctx";

// ---------- 终态任务编排工厂（纯 TS 无 JSX，Node 环境可直测） ----------

export interface RetryError {
    status: number;
    code?: string;
    message: string;
}

export interface ShareError {
    code?: string;
    message: string;
}

export function createTaskRetry(deps: {
    taskId(): string;
    nav(to: string): void;
    onAccepted(status: TaskStatus): void;
}) {
    const [retrying, setRetrying] = createSignal(false);
    const [retryError, setRetryError] = createSignal<RetryError | null>(null);
    const [authKey, setAuthKey] = createSignal("");

    const run = async () => {
        if (retrying()) return;
        setRetrying(true);
        setRetryError(null);
        const taskId = deps.taskId();
        try {
            const res = await api.retry(
                taskId,
                undefined,
                authKey() ? { apiKey: authKey() } : undefined,
            );
            if (res.task_id !== taskId) {
                deps.nav(`#/reader/${res.task_id}`);
                return;
            }
            batch(() => {
                taskStore.resetLive(taskId, { pin: true });
                taskStore.patch(taskId, {
                    status: res.status,
                    stage: undefined,
                    message: undefined,
                    error: null,
                    progress: 0,
                });
                deps.onAccepted(res.status);
            });
            setAuthKey("");
        } catch (e) {
            const ae = e instanceof ApiError ? e : null;
            setRetryError({
                status: ae?.status ?? 0,
                code: ae?.code,
                message: apiErrText(e),
            });
        } finally {
            setRetrying(false);
        }
    };

    return { retrying, retryError, authKey, setAuthKey, run };
}

const HTML_FALLBACK_CODES: ReadonlySet<string> = new Set([
    "arxiv_fetch",
    "no_latex_source",
    "pdf_wrapper",
]);

export function createHtmlFallback(deps: {
    task(): TaskSnapshot | null;
    nav(to: string): void;
}) {
    const [htmlBusy, setHtmlBusy] = createSignal(false);
    const [htmlErr, setHtmlErr] = createSignal("");

    const can = () => {
        const s = deps.task();
        return (
            s?.kind === "arxiv" &&
            !!s.arxiv_id &&
            HTML_FALLBACK_CODES.has(s.error?.code ?? "")
        );
    };

    const run = async () => {
        const s = deps.task();
        if (!s?.arxiv_id || htmlBusy()) return;
        setHtmlBusy(true);
        setHtmlErr("");
        try {
            const options: Record<string, unknown> = { ...(s.options ?? {}) };
            delete options.idempotency_key;
            options.source = "html";
            const res = await api.translate(s.arxiv_id, {
                model: s.model,
                target_lang: s.target_lang,
                glossary: s.glossary,
                options,
            });
            deps.nav(landingHash(res));
        } catch (e) {
            setHtmlErr(apiErrText(e));
        } finally {
            setHtmlBusy(false);
        }
    };

    return { htmlBusy, htmlErr, can, run };
}

const SHARE_ERR_TEXT: Record<string, string> = {
    share_pack_rejected: t.reader.shareErrRejected,
    share_pack_artifacts: t.reader.shareErrArtifacts,
    share_pack_failed: t.reader.shareErrFailed,
};

const shareErrText = (ae: ApiError | null, e: unknown) => {
    const detail = ae?.detail ?? errText(e);
    const mapped =
        ae?.status === 409
            ? t.reader.shareErrState
            : SHARE_ERR_TEXT[ae?.code ?? ""];
    return mapped ? (detail ? `${mapped}（${detail}）` : mapped) : detail;
};

export function createSharePack(taskId: () => string) {
    const [busy, setBusy] = createSignal(false);
    const [result, setResult] = createSignal<SharePackResponse | null>(null);
    const [error, setError] = createSignal<ShareError | null>(null);

    const pack = async () => {
        if (busy() || result()) return;
        setBusy(true);
        setError(null);
        try {
            setResult(await api.sharePack(taskId()));
        } catch (e) {
            const ae = e instanceof ApiError ? e : null;
            setError({ code: ae?.code, message: shareErrText(ae, e) });
        } finally {
            setBusy(false);
        }
    };

    const reset = () => {
        setResult(null);
        setError(null);
    };

    return { busy, result, error, pack, reset };
}

/** 三种窗格上报的 handle 联合 */
export type AnyHandle = PaneHandle | HtmlPaneHandle | DomPaneHandle;

/**
 * 计算终态任务的版本指纹（P0 #4：替代一次性 readerRequested 锁存）。
 * 优先使用服务端发布版本号 published_rev；缺失时回退 status + updated_at。
 */
export function revKeyOf(
    snap: TaskSnapshot | null | undefined,
): string | null {
    if (!snap || !isTerminal(snap.status)) return null;
    if (snap.published_rev != null) {
        return `rev:${snap.published_rev}:${snap.status}`;
    }
    return `${snap.status}:${snap.updated_at ?? 0}`;
}

const RETX_POLL_MS = 1500;
const RETX_MAX_POLLS = 45;

export interface ReaderStoreDeps {
    taskId(): string;
    nav(to: string): void;
}

export function createReaderStore(deps: ReaderStoreDeps) {
    const taskId = () => deps.taskId();

    // ---------- 核心数据与阅读态信号 ----------
    const [task, setTask] = createSignal<TaskSnapshot | null>(null);
    const [info, setInfo] = createSignal<ReaderInfo | null>(null);
    // undefined = dual.json 未拉完；null = 无文件/拉取失败
    const [dual, setDual] = createSignal<DualJson | null | undefined>(
        undefined,
    );
    const [manifest, setManifest] = createSignal<FileManifest | null>(null);

    const [mode, setMode] = createSignal<Mode>("split");
    const [syncing, setSyncing] = createSignal(true);
    const [zoom, setZoom] = createSignal("page-width");
    const [active, setActive] = createSignal<DocId>("original");
    const [swapped, setSwapped] = createSignal(false);
    const [fatal, setFatal] = createSignal("");
    const [bannerFold, setBannerFold] = createSignal(false);
    const [readerGone, setReaderGone] = createSignal(false);
    const [docTitles, setDocTitles] = createSignal<
        Partial<Record<DocId, string>>
    >({});

    // ---------- 窗格注册表 + per-instance UsageIndex（取代全局 paneIndexes） ----------
    const [handles, setHandles] = createSignal<
        Partial<Record<DocId, AnyHandle>>
    >({});
    const restoredSides = new Set<DocId>();
    const paneUsageIndexes = new Map<DocId, UsageIndex>();

    const setUsageIndex = (side: DocId, idx: UsageIndex | null) => {
        if (idx) paneUsageIndexes.set(side, idx);
        else paneUsageIndexes.delete(side);
    };
    const usageIndexOf = (side: DocId): UsageIndex | undefined =>
        paneUsageIndexes.get(side);

    const sideOfHit = (hit: HitCtx): DocId =>
        hit.paneSide === "en"
            ? "original"
            : hit.paneSide === "zh"
              ? "translated"
              : active();

    const bodyOf = (side: DocId): HTMLElement | null => {
        const h = handles()[side];
        return h && "bodyEl" in h && typeof h.bodyEl === "function"
            ? h.bodyEl()
            : null;
    };

    const liveBodyEl = (): HTMLElement | null =>
        document.querySelector<HTMLElement>(".live-pane .pane-html-body");

    const paneVisible = (side: DocId) => mode() === "split" || mode() === side;

    // ---------- 原子版本装载（P0 #4：revKeyOf + loadEpoch + preserveReading） ----------
    let alive = true;
    let loadEpoch = 0;
    let loadedRevKey: string | null = null;
    let inFlightRevKey: string | null = null;

    onCleanup(() => {
        alive = false;
        loadEpoch++;
        paneUsageIndexes.clear();
    });

    const loadReader = async (opts?: {
        preserveReading?: boolean;
        revKey?: string | null;
    }) => {
        if (!alive) return;
        const preserveReading = opts?.preserveReading ?? false;
        const rk = opts?.revKey ?? revKeyOf(task());
        if (rk && (rk === loadedRevKey || rk === inFlightRevKey) && !preserveReading)
            return;
        const epoch = ++loadEpoch;
        inFlightRevKey = rk;
        const id = taskId();
        try {
            const m = await api.files(id).catch(() => null);
            if (!alive || epoch !== loadEpoch) return;
            const dualSha = m?.artifacts["dual_json"]?.sha256;
            const dualUrl = api.fileUrl(id, "dual.json", {
                version: dualSha || undefined,
            });
            const [r, dj] = await Promise.all([
                api.reader(id),
                fetch(dualUrl, {
                    signal: AbortSignal.timeout?.(REQUEST_TIMEOUT_MS) ?? null,
                })
                    .then((res) =>
                        res.ok ? (res.json() as Promise<DualJson>) : null,
                    )
                    .catch(() => null),
            ]);
            if (!alive || epoch !== loadEpoch) return;
            loadedRevKey = rk ?? revKeyOf(task()) ?? "loaded";
            inFlightRevKey = null;
            batch(() => {
                setManifest(m);
                setInfo(r);
                setDual(dj);
                setReaderGone(false);
                if (!preserveReading) {
                    const rd = r.reading;
                    if (rd) {
                        if (rd.mode) setMode(rd.mode);
                        if (rd.sync !== undefined) setSyncing(rd.sync);
                        if (rd.zoom) setZoom(rd.zoom);
                        if (rd.active) setActive(rd.active);
                        if (typeof rd.swapped === "boolean")
                            setSwapped(rd.swapped);
                    }
                    if (
                        !rd?.mode &&
                        typeof window.matchMedia === "function" &&
                        window.matchMedia("(max-width: 640px)").matches
                    ) {
                        setMode("translated");
                    }
                }
            });
        } catch (e) {
            if (!alive || epoch !== loadEpoch) return;
            inFlightRevKey = null;
            const s = task()?.status;
            if (
                e instanceof ApiError &&
                e.status === 404 &&
                s &&
                isTerminal(s)
            ) {
                loadedRevKey = rk ?? "gone";
                setReaderGone(true);
            } else {
                setFatal(errText(e));
            }
        }
    };

    const boot = async () => {
        try {
            const snap = await api.snapshot(taskId());
            if (!alive) return;
            setTask(snap);
            if (isTerminal(snap.status)) {
                await loadReader({
                    preserveReading: false,
                    revKey: revKeyOf(snap),
                });
            } else {
                taskStore.watch(taskId());
            }
        } catch (e) {
            if (!alive) return;
            setFatal(errText(e));
        }
    };

    // ---------- 终态编排：分享 / 重试 / HTML 换链 ----------
    const share = createSharePack(taskId);
    const retry = createTaskRetry({
        taskId,
        nav: deps.nav,
        onAccepted: (status) => {
            loadEpoch++;
            loadedRevKey = null;
            inFlightRevKey = null;
            setInfo(null);
            setDual(undefined);
            setManifest(null);
            setReaderGone(false);
            setBannerFold(false);
            setTask((cur) =>
                cur
                    ? {
                          ...cur,
                          status,
                          stage: undefined,
                          message: undefined,
                          error: null,
                          progress: 0,
                      }
                    : cur,
            );
            share.reset();
        },
    });
    const html = createHtmlFallback({ task, nav: deps.nav });

    const cancelCurrent = () => {
        void api.cancel(taskId()).catch((e) => toast.err(apiErrText(e)));
    };

    const reload = () => {
        setFatal("");
        loadedRevKey = null;
        inFlightRevKey = null;
        void boot();
    };

    // ---------- P0 #4 Store 托管单段重译（try/finally + 原子 patch + PDF 版本刷新） ----------
    const retxPending = new Set<number>();
    const [retxTick, setRetxTick] = createSignal(0);

    const retranslateChunk = async (seq: number): Promise<void> => {
        if (retxPending.has(seq)) return;
        const id = taskId();
        const prevRow = dual()?.chunks?.find((c) => c.seq === seq);
        const prevZh = prevRow?.zh ?? "";
        const prevStatus = prevRow?.status;
        retxPending.add(seq);
        setRetxTick((n) => n + 1);
        try {
            await api.retranslateChunk(id, seq);
            let updated: { zh?: string; status?: string } | null = null;
            for (let i = 0; i < RETX_MAX_POLLS && alive; i++) {
                await new Promise((r) => window.setTimeout(r, RETX_POLL_MS));
                if (!alive) return;
                const page = await api
                    .taskChunksSeqs(id, [seq])
                    .catch(() => null);
                const row = page?.chunks?.find((c) => c.seq === seq);
                if (!row) continue;
                const changed =
                    (row.zh ?? "") !== prevZh ||
                    (row.status === "ok" && prevStatus !== "ok");
                if (changed) {
                    updated = row;
                    break;
                }
            }
            if (!alive) return;
            if (updated) {
                setDual((cur) => {
                    if (!cur?.chunks) return cur;
                    return {
                        ...cur,
                        chunks: cur.chunks.map((c) =>
                            c.seq === seq
                                ? {
                                      ...c,
                                      zh: updated!.zh ?? c.zh,
                                      status: updated!.status ?? c.status,
                                  }
                                : c,
                        ),
                    };
                });
                // PDF/DOM 视图同步刷新最新版本产物（保留当前阅读位与模式）
                if (view() === "pdf" || view() === "dom") {
                    void loadReader({ preserveReading: true });
                }
                toast.ok(t.live.retxDone);
            } else {
                toast.err(t.live.retxTimeout);
            }
        } catch (e) {
            if (alive) toast.err(apiErrText(e) || t.live.retxFail);
        } finally {
            retxPending.delete(seq);
            setRetxTick((n) => n + 1);
        }
    };

    // ---------- 生命周期与 SSE/published_rev 同步 ----------
    onMount(() => {
        void boot();
        void keptRefs.load(taskId());
        if (!settingsStore.loaded()) void settingsStore.refresh();
    });
    onCleanup(() => taskStore.unwatch(taskId()));

    createEffect(() => {
        const id = taskId();
        const done = taskStore.live(id)?.done;
        const snap = taskStore.task(id);
        if (snap) setTask(snap);
        const cur = snap ?? task();
        const rk = revKeyOf(cur);
        if (rk && rk !== loadedRevKey && rk !== inFlightRevKey) {
            void loadReader({
                preserveReading: loadedRevKey !== null,
                revKey: rk,
            });
        } else if (done && !info() && !inFlightRevKey) {
            void loadReader({ preserveReading: false });
        }
    });

    // ---------- 派生 memos（单一事实源） ----------
    const pdfTitle = () => docTitles().original || docTitles().translated || "";
    const title = () =>
        task()?.title || pdfTitle() || task()?.arxiv_id || taskId();
    const view = (): ReaderViewState =>
        resolveReaderView(info(), dual(), readerGone());
    const live = () => taskStore.live(taskId());
    const activeTask = () => {
        const s = task();
        return !!s && !isTerminal(s.status);
    };

    const seqposMap = createMemo(() => info()?.seqpos ?? {});
    const seqIndexEn = createMemo<SeqIndex>(() =>
        buildSeqIndex(seqposMap(), "en"),
    );
    const seqIndexZh = createMemo<SeqIndex>(() =>
        buildSeqIndex(seqposMap(), "zh"),
    );

    const seqOf = createMemo(() => {
        const m = new Map<string, number>();
        for (const c of dual()?.chunks ?? []) {
            if (c.chunk_id) m.set(c.chunk_id, c.seq);
            m.set(String(c.seq), c.seq);
        }
        return m;
    });

    const seqLenOf = createMemo(() => {
        const m = new Map<number, { en: number; zh: number }>();
        for (const c of dual()?.chunks ?? []) {
            if (typeof c.seq !== "number") continue;
            const strip = (s?: string) =>
                (s ?? "").replace(/\[\[[A-Z]+_\d+\]\]/g, "").length;
            m.set(c.seq, { en: strip(c.en), zh: strip(c.zh) });
        }
        return m;
    });

    const pageCounts = createMemo(() => {
        const i = info();
        const d = dual();
        if (!i) return { original: 1, translated: 1 };
        if (i.view === "html") {
            const n = Math.max(d?.chunks?.length ?? 1, 1);
            return { original: n, translated: n };
        }
        return {
            original: i.documents.original?.pages ?? 1,
            translated: i.documents.translated?.pages ?? 1,
        };
    });

    const mapper = createMemo(() => {
        const al = dual()?.alignment ?? info()?.alignment;
        const sp = seqPairs(seqposMap());
        if (!sp.length) return createPositionMapper(al, pageCounts());
        const merged: Alignment = {
            kind: al?.kind === "pages" || !al ? "landmarks" : al.kind,
            heights: al?.heights,
            regions: al?.regions,
            pairs: [...(al?.pairs ?? []), ...sp],
        };
        return createPositionMapper(merged, pageCounts());
    });

    const citeIndex = createMemo(() => buildCiteIndex(dual()));

    const downloads = createMemo<DownloadItem[]>(() => {
        const m = manifest();
        const arts: Record<string, string> = m
            ? Object.fromEntries(
                  Object.entries(m.artifacts).map(([k, e]) => [k, e.url]),
              )
            : (live()?.done?.artifacts ?? task()?.artifacts ?? {});
        const items = downloadItems(arts);
        if (citeIndex().size > 0 || keptRefs.count() > 0) {
            items.push({
                kind: "refs.bib" as FileKind,
                label: t.files["refs.bib"],
                url: api.refsBibUrl(taskId(), { download: true }),
            });
        }
        return items;
    });

    const resultStatus = () => {
        const s = task()?.status;
        return s && isTerminal(s) && s !== "done" ? s : null;
    };

    const doneWarnings = () => {
        const s = task();
        return s?.status === "done" && (s.warnings?.length ?? 0) > 0;
    };

    const resultStats = () =>
        mergeResultStats(live()?.done?.stats, task()?.counters, task()?.usage);

    const canShare = () => {
        const s = task();
        return (
            !!s &&
            (s.status === "done" || s.status === "partial") &&
            s.kind !== "share" &&
            s.kind !== "arxiv_html" &&
            !!s.arxiv_id
        );
    };

    const canRetranslate = () => {
        const st = task()?.status;
        return st === "done" || st === "partial";
    };

    const docUrl = (side: DocId) => {
        const i = info();
        const doc = i?.documents[side];
        if (!i || !doc) return "";
        const kind: FileKind =
            i.view === "dom"
                ? side === "original"
                    ? "en.html"
                    : "zh.html"
                : side === "original"
                  ? "en.pdf"
                  : "zh.pdf";
        return doc.url || api.fileUrl(taskId(), kind, { version: doc.version });
    };

    const isPdf = () => view() !== "html" && view() !== "dom";

    // ---------- 远端引用元数据批拉 ----------
    const [refMeta, setRefMeta] = createSignal<Record<string, RefMeta>>({});
    const citeMeta = (key: string) => refMeta()[key];

    createEffect(() => {
        const idx = citeIndex();
        setRefMeta({});
        const refs = idx
            .entries()
            .filter((e) => e.arxivId || e.doi)
            .map((e) => ({ key: e.key, arxivId: e.arxivId, doi: e.doi }));
        if (!refs.length) return;
        void api
            .refsLookup(refs)
            // eslint-disable-next-line solid/reactivity -- 异步回包判迟到
            .then((res) => {
                if (citeIndex() !== idx) return;
                setRefMeta(res.meta ?? {});
            })
            .catch(() => undefined);
    });

    // ---------- document.title（进度可见 + 后台完成闪烁） ----------
    const baseTitle = document.title;
    let flashTimer = 0;
    const stopFlash = () => {
        if (flashTimer) {
            window.clearInterval(flashTimer);
            flashTimer = 0;
        }
    };
    const computeTitle = () => {
        const s = task();
        if (!s) return baseTitle;
        return activeTask()
            ? `${Math.round(s.progress)}% · ${title()}`
            : title();
    };
    createEffect(() => {
        if (flashTimer) return;
        document.title = computeTitle();
    });

    let wasActive = false;
    const startFlash = () => {
        if (flashTimer) return;
        let on = false;
        flashTimer = window.setInterval(() => {
            on = !on;
            const name = title();
            document.title = on ? `【${t.status.done}】${name}` : name;
        }, 1000);
    };
    createEffect(() => {
        if (activeTask()) {
            wasActive = true;
            return;
        }
        if (
            wasActive &&
            task() &&
            isTerminal(task()!.status) &&
            document.hidden
        ) {
            startFlash();
        }
        wasActive = false;
    });

    onMount(() => {
        const onVis = () => {
            if (document.hidden) return;
            stopFlash();
            document.title = computeTitle();
        };
        document.addEventListener("visibilitychange", onVis);
        onCleanup(() =>
            document.removeEventListener("visibilitychange", onVis),
        );
    });
    onCleanup(() => {
        stopFlash();
        document.title = baseTitle;
    });

    return {
        taskId,
        nav: deps.nav,
        task,
        info,
        dual,
        manifest,
        mode,
        setMode,
        syncing,
        setSyncing,
        zoom,
        setZoom,
        active,
        setActive,
        swapped,
        setSwapped,
        fatal,
        bannerFold,
        setBannerFold,
        readerGone,
        docTitles,
        setDocTitles,
        handles,
        setHandles,
        restoredSides,
        setUsageIndex,
        usageIndexOf,
        sideOfHit,
        bodyOf,
        liveBodyEl,
        paneVisible,
        loadReader,
        reload,
        cancelCurrent,
        share,
        retry,
        html,
        retxPending,
        retxTick,
        retranslateChunk,
        title,
        view,
        live,
        activeTask,
        seqposMap,
        seqIndexEn,
        seqIndexZh,
        seqOf,
        seqLenOf,
        pageCounts,
        mapper,
        citeIndex,
        citeMeta,
        downloads,
        resultStatus,
        doneWarnings,
        resultStats,
        canShare,
        canRetranslate,
        docUrl,
        isPdf,
    };
}

export type ReaderStore = ReturnType<typeof createReaderStore>;
