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
    untrack,
} from "solid-js";
import {
    api,
    ApiError,
    apiErrText,
    errText,
    isTerminal,
    REQUEST_TIMEOUT_MS,
    type DualJson,
    type FileKind,
    type FileManifest,
    type ReaderInfo,
    type ReadingState,
    type TaskSnapshot,
} from "../../api/client";
import { keptRefs } from "../../stores/keptRefs";
import { consumePreloadedReader } from "../../prefetch";
import { mergeTaskError, taskStore } from "../../stores/tasks";
import { toast } from "../../stores/toastStore";
import { downloadItems } from "../../taskFiles";
import { mergeResultStats } from "../../taskStats";
import { bracketTag, t } from "../../i18n";
import {
    createPositionMapper,
    type Alignment,
    type DocId,
    type Pos,
} from "../logic/alignment";
import { capturePos, type NavEntry } from "../logic/sync";
import { resolveReaderView, type ReaderViewState } from "../logic/paneUtils";
import { buildCiteIndex, type RefMeta } from "../cite/citations";
import type { UsageIndex } from "../cite/usages";
import { buildSeqIndex, seqPairs, type SeqIndex } from "../pdf/pdfSeq";
import {
    buildSentMapIndex,
    parseSentMap,
    type SentMap,
    type SentMapIndex,
} from "../pdf/pdfSentOverlay";
import type { PaneHandle } from "../pdf/pdfAnchors";
import type { HtmlPaneHandle } from "../panes/HtmlPane";
import type { DomPaneHandle } from "../panes/DomPane";
import type { DownloadItem, Mode } from "../chrome/Toolbar";
import type { HitCtx } from "../cmd/hitContext";
import {
    createHtmlFallback,
    createSharePack,
    createTaskRetry,
    pollChunkRetranslate,
    type RetryError,
    type ShareError,
} from "./terminalActions";

export {
    createHtmlFallback,
    createSharePack,
    createTaskRetry,
    type RetryError,
    type ShareError,
};

/** 三种窗格上报的 handle 联合 */
export type AnyHandle = PaneHandle | HtmlPaneHandle | DomPaneHandle;

/** 计算终态任务的版本指纹，用于原子重载 reader 视图。 */
export function revKeyOf(snap: TaskSnapshot | null | undefined): string | null {
    if (!snap || !isTerminal(snap.status)) return null;
    return `rev:${snap.published_rev}:${snap.status}`;
}

/**
 * 合并 taskStore.task(id) → 本地 task：保护富 TaskSnapshot 字段
 * （usage / warnings / artifacts / options / glossary），避免稀疏
 * /api/tasks 列表刷新（缺席这些键）抹掉已有字段；显式传键的完整快照
 * 可正常更新/清空；终态→非终态重跑时绝不继承旧轮次的 usage / warnings / artifacts。
 */
export function mergeRichTask(
    cur: TaskSnapshot | null,
    incoming: TaskSnapshot,
): TaskSnapshot {
    if (!cur || cur.task_id !== incoming.task_id) return incoming;
    const isRerun = isTerminal(cur.status) && !isTerminal(incoming.status);
    return {
        ...incoming,
        error: mergeTaskError(incoming, cur, isRerun),
        usage: isRerun
            ? incoming.usage
            : Object.hasOwn(incoming, "usage")
              ? incoming.usage
              : cur.usage,
        warnings: isRerun
            ? incoming.warnings
            : Object.hasOwn(incoming, "warnings")
              ? incoming.warnings
              : cur.warnings,
        artifacts: isRerun
            ? incoming.artifacts
            : Object.hasOwn(incoming, "artifacts")
              ? incoming.artifacts
              : cur.artifacts,
        options: Object.hasOwn(incoming, "options")
            ? incoming.options
            : cur.options,
        glossary: Object.hasOwn(incoming, "glossary")
            ? incoming.glossary
            : cur.glossary,
    };
}

const docSides = ["original", "translated"] as const;
const EMPTY_SEQPOS: NonNullable<ReaderInfo["seqpos"]> = Object.freeze({});

function sameEdition(prev: ReaderInfo, next: ReaderInfo): boolean {
    return (
        prev.view === next.view &&
        prev.dual_url === next.dual_url &&
        docSides.every((side) => {
            const a = prev.documents[side];
            const b = next.documents[side];
            return a?.version === b?.version && a?.url === b?.url;
        })
    );
}

async function fetchIndex<T>(
    url: string,
    signal?: AbortSignal,
): Promise<T | null> {
    try {
        const timeout = AbortSignal.timeout?.(REQUEST_TIMEOUT_MS);
        const sig =
            signal && timeout && typeof AbortSignal.any === "function"
                ? AbortSignal.any([signal, timeout])
                : (signal ?? timeout);
        const res = await fetch(url, { signal: sig });
        return res.ok ? ((await res.json()) as T) : null;
    } catch {
        return null;
    }
}

const RETX_POLL_MS = 1500;
const RETX_MAX_POLLS = 45;
const READING_CACHE_MAX = 20;

export interface ReadingCacheEntry {
    reading: ReadingState;
    navEntries?: NavEntry[];
    navIdx?: number;
}

const readingCache = new Map<string, ReadingCacheEntry>();

export function readReadingCache(
    taskId: string,
): ReadingCacheEntry | undefined {
    const hit = readingCache.get(taskId);
    if (!hit) return undefined;
    readingCache.delete(taskId);
    readingCache.set(taskId, hit);
    return hit;
}

export function writeReadingCache(
    taskId: string,
    entry: ReadingCacheEntry,
): void {
    readingCache.delete(taskId);
    readingCache.set(taskId, entry);
    if (readingCache.size > READING_CACHE_MAX) {
        const oldest = readingCache.keys().next().value;
        if (oldest !== undefined) readingCache.delete(oldest);
    }
}

export function clearReadingCacheForTest(): void {
    readingCache.clear();
}

export interface ReaderStoreDeps {
    taskId(): string;
}

export function createReaderStore(deps: ReaderStoreDeps) {
    const taskId = () => deps.taskId();

    // ---------- 核心数据与阅读态信号 ----------
    const [task, setTask] = createSignal<TaskSnapshot | null>(null);
    const [info, setInfo] = createSignal<ReaderInfo | null>(null);
    const [seqpos, setSeqpos] =
        createSignal<NonNullable<ReaderInfo["seqpos"]>>(EMPTY_SEQPOS);
    const [sentmapUrl, setSentmapUrl] = createSignal<string | null>(null);
    const [alignPending, setAlignPending] = createSignal(false);
    // undefined = dual.json 未拉完；null = 无文件/拉取失败
    const [dual, setDual] = createSignal<DualJson | null | undefined>(
        undefined,
    );
    const [sentmap, setSentmap] = createSignal<SentMap | null>(null);
    const [manifest, setManifest] = createSignal<FileManifest | null>(null);

    const [mode, setMode] = createSignal<Mode>("split");
    const [syncing, setSyncing] = createSignal(true);
    const [zoom, setZoom] = createSignal("page-width");
    const [activePref, setActivePref] = createSignal<DocId>("original");
    const active = createMemo<DocId>(() => {
        const m = mode();
        return m === "original" || m === "translated" ? m : activePref();
    });
    const [swapped, setSwapped] = createSignal(false);
    const [fatal, setFatal] = createSignal("");
    const [bannerFold, setBannerFold] = createSignal(false);
    const [readerGone, setReaderGone] = createSignal(false);
    const [pdfSettled, setPdfSettled] = createSignal(false);
    const [wantSecondary, setWantSecondary] = createSignal(false);
    const [docTitles, setDocTitles] = createSignal<
        Partial<Record<DocId, string>>
    >({});

    // ---------- 窗格注册表 + per-instance UsageIndex（取代全局 paneIndexes） ----------
    const [handles, setHandles] = createSignal<
        Partial<Record<DocId, AnyHandle>>
    >({});
    const restoredSides = new Set<DocId>();
    const pendingPos: Partial<Record<DocId, Pos>> = {};
    const setPendingPos = (side: DocId, pos: Pos | undefined) => {
        if (pos) pendingPos[side] = pos;
        else delete pendingPos[side];
    };
    const takePendingPos = (side: DocId): Pos | undefined => {
        const p = pendingPos[side];
        delete pendingPos[side];
        return p;
    };
    const clearPendingPos = () => {
        delete pendingPos.original;
        delete pendingPos.translated;
    };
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

    const paneVisible = (side: DocId) => mode() === "split" || mode() === side;

    // ---------- 原子版本装载（P0 #4：revKeyOf + loadEpoch + preserveReading） ----------
    let alive = true;
    let loadEpoch = 0;
    let inFlightEpoch = 0;
    let loadedRevKey: string | null = null;
    let inFlightRevKey: string | null = null;
    let secondaryGen = 0;
    let deferredSnapshot = false;
    let secondaryDualKey: string | null = null;
    let secondarySentmapKey: string | null = null;
    let keptLoadedFor: string | null = null;
    let manifestReqId = 0;
    let manifestInFlightKey: string | null = null;
    let manifestTriedKey: string | null = null;

    const resetManifest = () => {
        manifestReqId++;
        manifestInFlightKey = null;
        manifestTriedKey = null;
        setManifest(null);
    };

    const ensureManifest = () => {
        const id = taskId();
        const key = `${id}:${loadedRevKey ?? ""}`;
        if (
            manifestInFlightKey === key ||
            (manifest() !== null && manifestTriedKey === key)
        )
            return;
        const reqId = ++manifestReqId;
        manifestInFlightKey = key;
        manifestTriedKey = key;
        void api
            .files(id)
            .then((m) => {
                if (reqId === manifestReqId && alive && taskId() === id) {
                    setManifest(m);
                }
            })
            .catch(() => {
                if (reqId === manifestReqId && manifestTriedKey === key) {
                    manifestTriedKey = null;
                }
            })
            .finally(() => {
                if (reqId === manifestReqId) manifestInFlightKey = null;
            });
    };

    onCleanup(() => {
        alive = false;
        loadEpoch++;
        inFlightEpoch = 0;
        manifestReqId++;
        manifestInFlightKey = null;
        clearPendingPos();
        paneUsageIndexes.clear();
    });

    const loadReader = async (opts?: {
        preserveReading?: boolean;
        revKey?: string | null;
        skipSnapshot?: boolean;
        snapPromise?: Promise<TaskSnapshot | null>;
    }) => {
        if (!alive) return;
        const preserveReading = opts?.preserveReading ?? false;
        const rk = opts?.revKey ?? revKeyOf(task());
        if (
            rk &&
            (rk === loadedRevKey || rk === inFlightRevKey) &&
            !preserveReading
        )
            return;
        const epoch = ++loadEpoch;
        inFlightEpoch = epoch;
        inFlightRevKey = rk;
        const id = taskId();
        const current = () => alive && epoch === loadEpoch;
        const snapPromise =
            opts?.snapPromise ??
            (opts?.skipSnapshot
                ? Promise.resolve(null)
                : api.snapshot(id).catch(() => null));

        const reader =
            (!preserveReading ? consumePreloadedReader(id) : null) ??
            api.reader(id);
        const awaitSnap = !!opts?.snapPromise || !opts?.skipSnapshot;

        try {
            const r = await reader;
            if (!current()) return;
            const prev = info();
            const reuse = preserveReading && prev && sameEdition(prev, r);
            const cached = !preserveReading ? readReadingCache(id) : undefined;
            const effectiveReading =
                cached &&
                cached.reading.document_version ===
                    r.documents.translated?.version
                    ? cached.reading
                    : r.reading;
            const nextInfo =
                effectiveReading !== r.reading
                    ? { ...r, reading: effectiveReading }
                    : r;
            // 版本号变化会导致 PdfPane/DomPane 通过 keyed 重挂，提前快照各侧滚动位以便恢复
            if (preserveReading) {
                for (const side of docSides) {
                    const h = handles()[side];
                    if (!h) continue;
                    const prevVer = prev?.documents[side]?.version;
                    const nextVer = r.documents[side]?.version;
                    if (prevVer !== nextVer) {
                        try {
                            setPendingPos(side, capturePos(h));
                        } catch {
                            /* 拆解期跳过 */
                        }
                    }
                }
            }
            batch(() => {
                // 允许 PDF 先显示，但不能让旧句框、译块跟着新页面挂载。
                // html 无独立文档版本号，preserveReading 重载须重拉 dual.json（不提前清空防闪烁）
                if (!reuse || r.view === "html") {
                    secondaryDualKey = null;
                }
                if (!reuse) {
                    setDual(undefined);
                    resetManifest();
                }
                if (
                    !reuse ||
                    !r.sentmap_url ||
                    sentmapUrl() !== r.sentmap_url
                ) {
                    setSentmap(null);
                    secondarySentmapKey = null;
                }
                setSeqpos(r.seqpos ?? EMPTY_SEQPOS);
                setSentmapUrl(r.sentmap_url ?? null);
                setAlignPending(!!r.align_pending);
                setInfo(nextInfo);
                setReaderGone(false);
                if (!preserveReading) {
                    if (r.documents.translated)
                        taskStore.patch(id, {
                            last_read_at: Date.now() / 1000,
                        });
                    const rd = effectiveReading;
                    if (rd) {
                        if (rd.mode) setMode(rd.mode);
                        if (rd.sync !== undefined) setSyncing(rd.sync);
                        if (rd.zoom) setZoom(rd.zoom);
                        if (rd.active) setActivePref(rd.active);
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
                if (!awaitSnap) {
                    loadedRevKey = rk ?? revKeyOf(task()) ?? "loaded";
                    inFlightEpoch = 0;
                    inFlightRevKey = null;
                }
            });

            if (!awaitSnap) return;
            const freshSnap = await snapPromise;
            if (!current()) return;
            const freshRk = revKeyOf(freshSnap);
            // 先落 loadedRevKey 与 inFlightRevKey，再写 taskStore/task：
            // 若 freshSnap 携带更新的终态 rev，按本次实际加载的 rk 标记，
            // 让响应式 effect 正常触发新一轮重载而非误盖成新 rev。
            if (freshSnap && !isTerminal(freshSnap.status)) {
                inFlightEpoch = 0;
                inFlightRevKey = null;
                taskStore.upsert(freshSnap);
                setTask((cur) =>
                    cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                );
                taskStore.watch(id);
                return;
            }
            const claimedRk = inFlightEpoch === epoch ? inFlightRevKey : null;
            loadedRevKey =
                rk ?? claimedRk ?? freshRk ?? revKeyOf(task()) ?? "loaded";
            inFlightEpoch = 0;
            inFlightRevKey = null;
            if (freshSnap) {
                taskStore.upsert(freshSnap);
                setTask((cur) =>
                    cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                );
            }
        } catch (e) {
            if (!alive || epoch !== loadEpoch) return;
            inFlightEpoch = 0;
            inFlightRevKey = null;
            if (!preserveReading) setSentmap(null);
            if (e instanceof ApiError && e.status === 404) {
                if (opts?.skipSnapshot) deferredSnapshot = false;
                const freshSnap = opts?.skipSnapshot
                    ? await api.snapshot(id).catch(() => null)
                    : await snapPromise;
                if (!alive || epoch !== loadEpoch) return;
                const s = freshSnap?.status ?? task()?.status;
                const isTerminalGone = !!s && isTerminal(s);
                if (isTerminalGone) {
                    loadedRevKey = rk ?? revKeyOf(freshSnap) ?? "gone";
                    setReaderGone(true);
                }
                if (freshSnap) {
                    taskStore.upsert(freshSnap);
                    setTask((cur) =>
                        cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                    );
                    if (!isTerminal(freshSnap.status)) {
                        taskStore.watch(id);
                    }
                }
                if (isTerminalGone || (s && !isTerminal(s))) return;
            } else if (opts?.snapPromise) {
                // 冷启动并行探测期间若任务尚未终态或 snapshot 自身失败，交由 boot() 接管
                const freshSnap = await snapPromise;
                if (!alive || epoch !== loadEpoch) return;
                if (!freshSnap || !isTerminal(freshSnap.status)) return;
            }
            setFatal(errText(e));
        }
    };

    const boot = async () => {
        const id = taskId();
        const cached = taskStore.task(id);
        if (cached && isTerminal(cached.status)) {
            setTask((cur) => (cur ? mergeRichTask(cur, cached) : cached));
            // 富快照已在内存则跳过 snapshot；/api/tasks 列表稀疏行延后至次级资源门控补拉
            deferredSnapshot = !taskStore.isRich(id);
            await loadReader({
                preserveReading: false,
                revKey: revKeyOf(cached),
                skipSnapshot: true,
            });
            return;
        }
        if (cached) {
            // 已知未终态任务不推测拉取 reader，避免触发 404 或提前刷入旧版 published_rev
            setTask((cur) => (cur ? mergeRichTask(cur, cached) : cached));
            taskStore.watch(id);
            const bootEpoch = loadEpoch;
            try {
                const snap = await api.snapshot(id);
                if (!alive || loadEpoch !== bootEpoch) return;
                taskStore.upsert(snap);
                setTask((cur) => (cur ? mergeRichTask(cur, snap) : snap));
                if (isTerminal(snap.status)) {
                    deferredSnapshot = false;
                    await loadReader({
                        preserveReading: false,
                        revKey: revKeyOf(snap),
                        skipSnapshot: true,
                    });
                }
            } catch (e) {
                if (!alive || loadEpoch !== bootEpoch) return;
                setFatal(errText(e));
            }
            return;
        }
        const snapPromise = api.snapshot(id);
        const readerEpoch = loadEpoch + 1;
        const readerTask = loadReader({
            preserveReading: false,
            revKey: null,
            snapPromise: snapPromise.catch(() => null),
        });
        try {
            const snap = await snapPromise;
            if (!alive) return;
            if (isTerminal(snap.status)) {
                const snapRev = revKeyOf(snap);
                // 在 upsert 触发响应式 effect 前认领仍在途的并行 loadReader 版本键，防同版本重发
                if (inFlightEpoch === readerEpoch && inFlightRevKey === null) {
                    inFlightRevKey = snapRev;
                }
                taskStore.upsert(snap);
                setTask((cur) => (cur ? mergeRichTask(cur, snap) : snap));
                await readerTask;
                return;
            }
            if (inFlightEpoch === readerEpoch) {
                loadEpoch++;
                inFlightEpoch = 0;
                inFlightRevKey = null;
                setInfo(null);
                setSeqpos(EMPTY_SEQPOS);
                setSentmapUrl(null);
                setAlignPending(false);
                setDual(undefined);
                setSentmap(null);
                resetManifest();
                setReaderGone(false);
            }
            taskStore.upsert(snap);
            setTask((cur) => (cur ? mergeRichTask(cur, snap) : snap));
            taskStore.watch(id);
        } catch (e) {
            if (
                !alive ||
                (loadEpoch !== readerEpoch && inFlightEpoch !== readerEpoch)
            ) {
                return;
            }
            if (inFlightEpoch === readerEpoch) {
                loadEpoch++;
                inFlightEpoch = 0;
                inFlightRevKey = null;
            }
            setFatal(errText(e));
        }
    };

    // ---------- 终态编排：分享 / 重试 / HTML 换链 ----------
    const share = createSharePack(taskId);
    // 整任务重试才废弃在途重译。另一段发布新版时会临时清空并整体替换 dual。
    let retryEpoch = 0;
    const retxPending = new Set<number>();
    const [retxTick, setRetxTick] = createSignal(0);
    const retry = createTaskRetry({
        taskId,
        onAccepted: (status) => {
            retryEpoch++;
            secondaryGen++;
            deferredSnapshot = false;
            secondaryDualKey = null;
            secondarySentmapKey = null;
            retxPending.clear();
            setRetxTick((n) => n + 1);
            loadEpoch++;
            loadedRevKey = null;
            inFlightEpoch = 0;
            inFlightRevKey = null;
            clearPendingPos();
            setPdfSettled(false);
            setWantSecondary(false);
            setInfo(null);
            setSeqpos(EMPTY_SEQPOS);
            setSentmapUrl(null);
            setAlignPending(false);
            setDual(undefined);
            setSentmap(null);
            resetManifest();
            setReaderGone(false);
            setBannerFold(false);
            setTask((cur) =>
                cur
                    ? {
                          ...cur,
                          status,
                          stage: undefined,
                          message: "",
                          error: null,
                          progress: 0,
                          warnings: [],
                          usage: undefined,
                          artifacts: {},
                      }
                    : cur,
            );
            share.reset();
        },
    });
    const html = createHtmlFallback({ task });

    const cancelCurrent = () => {
        void api.cancel(taskId()).catch((e) => toast.err(apiErrText(e)));
    };

    const reload = () => {
        setFatal("");
        secondaryGen++;
        deferredSnapshot = false;
        secondaryDualKey = null;
        secondarySentmapKey = null;
        setPdfSettled(false);
        setWantSecondary(false);
        loadedRevKey = null;
        inFlightEpoch = 0;
        inFlightRevKey = null;
        void boot();
    };

    // ---------- P0 #4 Store 托管单段重译（try/finally + 原子 patch + PDF 版本刷新） ----------
    const isRetxPending = (seq: number): boolean => {
        retxTick();
        return retxPending.has(seq);
    };

    const retranslateChunk = async (seq: number): Promise<void> => {
        if (retxPending.has(seq)) return;
        const id = taskId();
        const initialRow = dual()?.chunks?.find((c) => c.seq === seq);
        const dualUrl = info()?.dual_url;
        const dualVersion = dualUrl
            ? (new URL(dualUrl, document.baseURI).searchParams.get("version") ??
              undefined)
            : undefined;
        const epoch = retryEpoch;
        const current = () => alive && taskId() === id && retryEpoch === epoch;
        retxPending.add(seq);
        setRetxTick((n) => n + 1);
        try {
            const updated = await pollChunkRetranslate({
                taskId: id,
                seq,
                chunkId: initialRow?.chunk_id,
                dualVersion,
                prevZh: initialRow?.zh ?? "",
                prevStatus: initialRow?.status,
                pollMs: RETX_POLL_MS,
                maxPolls: RETX_MAX_POLLS,
                alive: current,
            });
            if (!current()) return;
            if (updated) {
                const currentId = dual()?.chunks?.find(
                    (c) => c.seq === seq,
                )?.chunk_id;
                if (currentId && currentId !== updated.chunk_id) return;
                // 版本化 HTML 也要换新 dual_url，为下一次提交提供已发布身份。
                if (dualVersion || view() === "pdf" || view() === "dom") {
                    void loadReader({ preserveReading: true });
                } else {
                    setDual((cur) => {
                        if (!cur?.chunks) return cur;
                        return {
                            ...cur,
                            chunks: cur.chunks.map((c) =>
                                c.seq === seq
                                    ? {
                                          ...c,
                                          zh: updated.zh,
                                          status: updated.status,
                                      }
                                    : c,
                            ),
                        };
                    });
                }
                toast.ok(t.live.retxDone);
            } else {
                toast.err(t.live.retxTimeout);
            }
        } catch (e) {
            if (current()) toast.err(apiErrText(e) || t.live.retxFail);
        } finally {
            if (retryEpoch === epoch) {
                retxPending.delete(seq);
                setRetxTick((n) => n + 1);
            }
        }
    };

    // ---------- 生命周期与 SSE/published_rev 同步 ----------
    onMount(() => {
        void boot();
    });
    onCleanup(() => taskStore.unwatch(taskId()));

    // ---------- 单一声明式首屏门控：首屏 PDF 落地或用户主动打开查找/引用后再拉次级资源 ----------
    const visibleHasPdf = createMemo(() => {
        const r = info();
        if (!r || r.view !== "pdf") return false;
        const m = mode();
        if (m === "guide") return false;
        if (m === "split") {
            return Boolean(
                r.documents.original?.version ||
                r.documents.translated?.version,
            );
        }
        return Boolean(r.documents[m]?.version);
    });

    const shouldLoadSecondary = createMemo(() => {
        const r = info();
        return (
            !!r &&
            (r.view !== "pdf" ||
                mode() === "guide" ||
                !visibleHasPdf() ||
                pdfSettled() ||
                wantSecondary())
        );
    });

    createEffect(() => {
        const r = info();
        if (!r || !shouldLoadSecondary()) return;
        const id = taskId();
        const gen = secondaryGen;
        const ac = new AbortController();
        const isCurrent = () => alive && !ac.signal.aborted && taskId() === id;

        if (keptLoadedFor !== id) {
            keptLoadedFor = id;
            void keptRefs.load(id);
        }

        let snapInFlight = false;
        if (deferredSnapshot) {
            deferredSnapshot = false;
            snapInFlight = true;
            void api
                .snapshot(id)
                .then((freshSnap) => {
                    snapInFlight = false;
                    if (!isCurrent()) return;
                    if (!isTerminal(freshSnap.status)) {
                        inFlightEpoch = 0;
                        inFlightRevKey = null;
                        taskStore.upsert(freshSnap);
                        setTask((cur) =>
                            cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                        );
                        taskStore.watch(id);
                        return;
                    }
                    taskStore.upsert(freshSnap);
                    setTask((cur) =>
                        cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                    );
                })
                .catch(() => {
                    snapInFlight = false;
                });
        }

        const sentKey = `${id}:${r.sentmap_url ?? (r.align_pending ? "align" : "")}`;
        let sentInFlight = false;
        if (r.align_pending && secondarySentmapKey !== sentKey) {
            secondarySentmapKey = sentKey;
            sentInFlight = true;
            void api
                .align(id)
                .then((al) => {
                    if (!isCurrent()) {
                        sentInFlight = false;
                        return;
                    }
                    batch(() => {
                        setAlignPending(false);
                        if (al.seqpos) setSeqpos(al.seqpos);
                        if (al.sentmap_url) setSentmapUrl(al.sentmap_url);
                    });
                    if (al.sentmap_url) {
                        void fetchIndex<unknown>(
                            al.sentmap_url,
                            ac.signal,
                        ).then((raw) => {
                            sentInFlight = false;
                            const sm = parseSentMap(raw);
                            if (isCurrent() && sm) setSentmap(sm);
                        });
                    } else {
                        sentInFlight = false;
                    }
                })
                .catch(() => {
                    sentInFlight = false;
                });
        } else if (r.sentmap_url && secondarySentmapKey !== sentKey) {
            secondarySentmapKey = sentKey;
            sentInFlight = true;
            void fetchIndex<unknown>(r.sentmap_url, ac.signal).then((raw) => {
                sentInFlight = false;
                const sm = parseSentMap(raw);
                if (isCurrent() && sm) setSentmap(sm);
            });
        }

        const dualUrl = r.dual_url ?? api.fileUrl(id, "dual.json");
        const dualKey = `${id}:${dualUrl}:${r.documents.original?.version ?? ""}:${r.documents.translated?.version ?? ""}`;
        let dualInFlight = false;
        if (secondaryDualKey !== dualKey) {
            secondaryDualKey = dualKey;
            dualInFlight = true;
            void fetchIndex<DualJson>(dualUrl, ac.signal).then((dj) => {
                dualInFlight = false;
                if (!isCurrent()) return;
                // html 直接由 chunks 渲染。PDF/DOM 另有独立文件，版本须与双侧页面匹配。
                const mismatch =
                    r.view !== "html" &&
                    dj?.documents &&
                    docSides.some(
                        (side) =>
                            dj.documents[side]?.version !==
                            r.documents[side]?.version,
                    );
                setDual((cur) => (dj && !mismatch ? dj : (cur ?? null)));
            });
        }

        onCleanup(() => {
            ac.abort();
            if (gen === secondaryGen) {
                if (dualInFlight && secondaryDualKey === dualKey) {
                    secondaryDualKey = null;
                }
                if (sentInFlight && secondarySentmapKey === sentKey) {
                    secondarySentmapKey = null;
                }
                if (snapInFlight) {
                    deferredSnapshot = true;
                }
            }
        });
    });

    createEffect(() => {
        const id = taskId();
        const done = taskStore.live(id)?.done;
        const snap = taskStore.task(id);
        if (snap) setTask((cur) => mergeRichTask(cur, snap));
        const cur = snap ?? task();
        const rk = revKeyOf(cur);
        if (rk && rk !== loadedRevKey && rk !== inFlightRevKey) {
            if (
                loadedRevKey === null &&
                inFlightEpoch !== 0 &&
                inFlightEpoch === loadEpoch &&
                inFlightRevKey === null
            ) {
                // 认领 boot() 并行预发的 reader 请求，避免 /api/tasks 先返回时重复发第 2 次
                inFlightRevKey = rk;
            } else {
                void loadReader({
                    preserveReading: loadedRevKey !== null,
                    revKey: rk,
                    skipSnapshot: true,
                });
            }
        } else if (done && !info() && !inFlightRevKey && !readerGone()) {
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

    const seqposMap = () => seqpos();
    const seqIndexEn = createMemo<SeqIndex>(() =>
        buildSeqIndex(seqposMap(), "en"),
    );
    const seqIndexZh = createMemo<SeqIndex>(() =>
        buildSeqIndex(seqposMap(), "zh"),
    );
    const sentmapIndex = createMemo<SentMapIndex | null>(() => {
        const m = sentmap();
        return m ? buildSentMapIndex(m) : null;
    });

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

    const pageCounts = createMemo(
        () => {
            const i = info();
            if (!i) return { original: 1, translated: 1 };
            if (i.view === "html") {
                const d = dual();
                const n = Math.max(d?.chunks?.length ?? 1, 1);
                return { original: n, translated: n };
            }
            return {
                original: i.documents.original?.pages ?? 1,
                translated: i.documents.translated?.pages ?? 1,
            };
        },
        undefined,
        {
            equals: (a, b) =>
                a.original === b.original && a.translated === b.translated,
        },
    );

    const mapper = createMemo(() => {
        const al = info()?.alignment;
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

    // 归一化引用签名（排序后的 key\0arxivId\0doi）：单段重译替换 chunks 数组时只要引用集未变，
    // 就不清空 refMeta、也不重打 POST /api/refs/lookup。
    const refsSig = createMemo(() =>
        citeIndex()
            .entries()
            .filter((e) => e.arxivId || e.doi)
            .map((e) => `${e.key}\0${e.arxivId ?? ""}\0${e.doi ?? ""}`)
            .sort()
            .join("\n"),
    );

    createEffect(() => {
        const sig = refsSig();
        setRefMeta({});
        if (!sig) return;
        const refs = untrack(() =>
            citeIndex()
                .entries()
                .filter((e) => e.arxivId || e.doi)
                .map((e) => ({ key: e.key, arxivId: e.arxivId, doi: e.doi })),
        );
        if (!refs.length) return;
        let cancelled = false;
        const run = () => {
            if (cancelled) return;
            void api
                .refsLookup(refs)
                // eslint-disable-next-line solid/reactivity -- 异步回包判迟到
                .then((res) => {
                    if (cancelled || refsSig() !== sig) return;
                    setRefMeta(res.meta ?? {});
                })
                .catch(() => undefined);
        };
        if (typeof window.requestIdleCallback === "function") {
            const id = window.requestIdleCallback(run, { timeout: 1000 });
            onCleanup(() => {
                cancelled = true;
                window.cancelIdleCallback?.(id);
            });
        } else {
            const id = window.setTimeout(run, 0);
            onCleanup(() => {
                cancelled = true;
                window.clearTimeout(id);
            });
        }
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
            document.title = on ? bracketTag(t.status.done, name) : name;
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
        task,
        info,
        dual,
        manifest,
        ensureManifest,
        mode,
        setMode,
        syncing,
        setSyncing,
        zoom,
        setZoom,
        active,
        setActive: setActivePref,
        swapped,
        setSwapped,
        fatal,
        bannerFold,
        setBannerFold,
        readerGone,
        pdfSettled,
        setPdfSettled,
        wantSecondary,
        setWantSecondary,
        shouldLoadSecondary,
        docTitles,
        setDocTitles,
        handles,
        setHandles,
        restoredSides,
        setPendingPos,
        takePendingPos,
        setUsageIndex,
        usageIndexOf,
        sideOfHit,
        bodyOf,
        paneVisible,
        loadReader,
        reload,
        cancelCurrent,
        share,
        retry,
        html,
        retxPending,
        isRetxPending,
        retranslateChunk,
        title,
        view,
        live,
        activeTask,
        seqposMap,
        sentmapUrl,
        alignPending,
        seqIndexEn,
        seqIndexZh,
        sentmap,
        sentmapIndex,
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
