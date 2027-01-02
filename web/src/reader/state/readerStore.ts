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
    REQUEST_TIMEOUT_MS,
    type BibDoc,
    type DualChunk,
    type DualJson,
    type FileKind,
    type FileManifest,
    type ReaderInfo,
    type ReadingState,
    type TaskDetail,
    type TaskRow,
} from "../../api/client";
import { consumePreloadedReader } from "../../prefetch";
import { taskStore } from "../../stores/tasks";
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
import { createBibIndex, type BibEntry, type RefMeta } from "../cite/citations";
import type { UsageIndex } from "../cite/usages";
import { buildSeqIndex, seqPairs, type SeqIndex } from "../pdf/pdfSeq";
import {
    buildSentMapIndex,
    parseSentMap,
    type SentMap,
    type SentMapIndex,
} from "../pdf/pdfSentOverlay";
import type { AnyHandle } from "../panes/handles";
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
export type { AnyHandle };

/** 计算终态任务的版本指纹，用于原子重载 reader 视图。 */
export function revKeyOf(snap: TaskRow | null | undefined): string | null {
    if (!snap || !isTerminal(snap.status)) return null;
    return `rev:${snap.published_rev}:${snap.status}`;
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

type IndexFetchResult<T> =
    | { ok: true; data: T }
    | { ok: false; status: number };

async function fetchIndexResult<T>(
    url: string,
    signal?: AbortSignal,
): Promise<IndexFetchResult<T>> {
    try {
        const timeout = AbortSignal.timeout?.(REQUEST_TIMEOUT_MS);
        const sig =
            signal && timeout && typeof AbortSignal.any === "function"
                ? AbortSignal.any([signal, timeout])
                : (signal ?? timeout);
        const res = await fetch(url, { signal: sig });
        if (!res.ok) return { ok: false, status: res.status };
        return { ok: true, data: (await res.json()) as T };
    } catch {
        return { ok: false, status: 0 };
    }
}

async function fetchIndex<T>(
    url: string,
    signal?: AbortSignal,
): Promise<T | null> {
    const r = await fetchIndexResult<T>(url, signal);
    return r.ok ? r.data : null;
}

const EMPTY_NONE_BIB: BibDoc = {
    v: 1,
    source: "none",
    has_bib_src: false,
    entries: [],
};
const BIB_RETRY_BACKOFF_MS = 5_000;
const REF_META_DEGRADED_COOLDOWN_MS = 30_000;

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

    // ---------- 核心数据与阅读态信号（detail / summary / 唯一核心视图 core） ----------
    const detail = createMemo<TaskDetail | null>(
        () => taskStore.detail(taskId()) ?? null,
    );
    const summary = createMemo(() => taskStore.summary(taskId()) ?? null);
    const core = createMemo<TaskRow | null>(() => detail() ?? summary());
    const task = detail;
    const [info, setInfo] = createSignal<ReaderInfo | null>(null);
    const [seqpos, setSeqpos] =
        createSignal<NonNullable<ReaderInfo["seqpos"]>>(EMPTY_SEQPOS);
    const [sentmapUrl, setSentmapUrl] = createSignal<string | null>(null);
    const [alignPending, setAlignPending] = createSignal(false);
    // undefined = dual.json 未拉完；null = 无文件/拉取失败
    const [dual, setDual] = createSignal<DualJson | null | undefined>(
        undefined,
    );
    // undefined = bib.json 未拉完或瞬态失败；null/EMPTY_NONE_BIB = 确认无文献
    const [bib, setBib] = createSignal<BibDoc | null | undefined>(undefined);
    const [bibState, setBibState] = createSignal<
        "idle" | "loading" | "ready" | "absent" | "error"
    >("idle");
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
        return h && h.kind !== "pdf" ? h.bodyEl : null;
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
    let secondaryBibKey: string | null = null;
    let secondarySentmapKey: string | null = null;
    let keptLoadedFor: string | null = null;
    let keptSession = 0;
    const [keptKeys, setKeptKeys] = createSignal<ReadonlySet<string>>(
        new Set<string>(),
    );
    const keptKeySeq = new Map<string, number>();
    const pendingKeptToggles = new Map<string, boolean>();
    let keptTail: Promise<unknown> = Promise.resolve();
    const [refMeta, setRefMeta] = createSignal<Record<string, RefMeta>>({});
    let refMetaLoadedKey: string | null = null;
    let refMetaInFlightKey: string | null = null;
    let refMetaRetryAfter = 0;
    let refMetaWanted = false;
    let bibRetryAfter = 0;
    let bibRetryAc: AbortController | null = null;

    const clearBibRetryAc = () => {
        bibRetryAc?.abort();
        bibRetryAc = null;
    };
    onCleanup(clearBibRetryAc);

    const resetKeptFor = (id: string) => {
        if (keptLoadedFor === id) return;
        const switchingTask = keptLoadedFor !== null;
        keptSession++;
        if (switchingTask) {
            keptKeySeq.clear();
            pendingKeptToggles.clear();
            setKeptKeys(new Set<string>());
            refMetaLoadedKey = null;
            refMetaInFlightKey = null;
            refMetaRetryAfter = 0;
            refMetaWanted = false;
            bibRetryAfter = 0;
            clearBibRetryAc();
            setRefMeta({});
        }
    };

    const loadKept = async (id: string) => {
        const mySession = keptSession;
        try {
            const res = await api.refsKept(id);
            if (!alive || taskId() !== id || keptSession !== mySession) return;
            const merged = new Set<string>(res.keys ?? []);
            for (const [k, want] of pendingKeptToggles) {
                if (want) merged.add(k);
                else merged.delete(k);
            }
            setKeptKeys(merged);
        } catch {
            /* kept 失败不阻塞阅读器，保留乐观态 */
        }
    };

    const keptCount = () => keptKeys().size;
    const isKept = (key: string): boolean => keptKeys().has(key);

    const toggleKeep = (key: string): void => {
        if (!key) return;
        const id = taskId();
        if (keptLoadedFor !== null && keptLoadedFor !== id) {
            resetKeptFor(id);
        }
        const mySession = keptSession;
        const had = keptKeys().has(key);
        const next = !had;
        const my = (keptKeySeq.get(key) ?? 0) + 1;
        keptKeySeq.set(key, my);
        pendingKeptToggles.set(key, next);
        setKeptKeys((prev) => {
            const s = new Set(prev);
            if (next) s.add(key);
            else s.delete(key);
            return s;
        });
        keptTail = keptTail
            .then(() => api.refsKeepPut(id, key, next))
            .catch(() => {
                if (
                    !alive ||
                    taskId() !== id ||
                    keptSession !== mySession ||
                    keptKeySeq.get(key) !== my
                )
                    return;
                pendingKeptToggles.set(key, had);
                setKeptKeys((prev) => {
                    const s = new Set(prev);
                    if (had) s.add(key);
                    else s.delete(key);
                    return s;
                });
            });
    };
    let pendingTouchReadAt: string | null = null;
    const flushTouchReadAt = (id = pendingTouchReadAt) => {
        if (!id || pendingTouchReadAt !== id) return;
        pendingTouchReadAt = null;
        void api.putPosition(id, {}, { keepalive: true }).catch(() => {});
    };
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
        flushTouchReadAt();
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
        snapPromise?: Promise<TaskDetail | null>;
    }) => {
        if (!alive) return;
        const preserveReading = opts?.preserveReading ?? false;
        const rk = opts?.revKey ?? revKeyOf(core());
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
                    if (!h?.el) continue;
                    const prevVer = prev?.documents[side]?.version;
                    const nextVer = r.documents[side]?.version;
                    if (prevVer !== nextVer) {
                        setPendingPos(side, capturePos(h));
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
                if (!reuse || prev?.bib_url !== r.bib_url) {
                    secondaryBibKey = null;
                    bibRetryAfter = 0;
                    clearBibRetryAc();
                    setBib(r.bib_url ? undefined : EMPTY_NONE_BIB);
                    setBibState(r.bib_url ? "idle" : "absent");
                    refMetaLoadedKey = null;
                    refMetaInFlightKey = null;
                    refMetaRetryAfter = 0;
                    setRefMeta({});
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
                    if (
                        r.documents.translated ||
                        (r.view === "html" && r.dual_url)
                    ) {
                        taskStore.patchCore(id, {
                            last_read_at: Date.now() / 1000,
                        });
                        // 延后到 shouldLoadSecondary 门控后落盘，避免首屏 PDF 装载前抢占连接池
                        pendingTouchReadAt = id;
                    }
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
                    loadedRevKey = rk ?? revKeyOf(core()) ?? "loaded";
                    inFlightEpoch = 0;
                    inFlightRevKey = null;
                }
            });

            if (!awaitSnap) return;
            const freshSnap = await snapPromise;
            if (!current()) return;
            const freshRk = revKeyOf(freshSnap);
            if (freshSnap && !isTerminal(freshSnap.status)) {
                pendingTouchReadAt = null;
                inFlightEpoch = 0;
                inFlightRevKey = null;
                taskStore.upsertDetail(freshSnap);
                taskStore.watch(id);
                return;
            }
            const claimedRk = inFlightEpoch === epoch ? inFlightRevKey : null;
            loadedRevKey =
                rk ?? claimedRk ?? freshRk ?? revKeyOf(core()) ?? "loaded";
            inFlightEpoch = 0;
            inFlightRevKey = null;
            if (freshSnap) taskStore.upsertDetail(freshSnap);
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
                const s = freshSnap?.status ?? core()?.status;
                const isTerminalGone = !!s && isTerminal(s);
                if (isTerminalGone) {
                    loadedRevKey = rk ?? revKeyOf(freshSnap) ?? "gone";
                    setReaderGone(true);
                }
                if (freshSnap) {
                    taskStore.upsertDetail(freshSnap);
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
        const cachedDetail = taskStore.detail(id);
        const cached = cachedDetail ?? taskStore.summary(id);
        if (cached && isTerminal(cached.status)) {
            // 富详情已在内存则跳过 snapshot；仅有列表摘要时延后至次级资源门控补拉
            deferredSnapshot = !cachedDetail;
            await loadReader({
                preserveReading: false,
                revKey: revKeyOf(cached),
                skipSnapshot: true,
            });
            return;
        }
        if (cached) {
            // 已知未终态任务不推测拉取 reader，避免触发 404 或提前刷入旧版 published_rev
            taskStore.watch(id);
            const bootEpoch = loadEpoch;
            try {
                const snap = await api.snapshot(id);
                if (!alive || loadEpoch !== bootEpoch) return;
                taskStore.upsertDetail(snap);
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
                // 在 upsertDetail 触发响应式 effect 前认领仍在途的并行 loadReader 版本键，防同版本重发
                if (inFlightEpoch === readerEpoch && inFlightRevKey === null) {
                    inFlightRevKey = snapRev;
                }
                taskStore.upsertDetail(snap);
                await readerTask;
                return;
            }
            if (inFlightEpoch === readerEpoch) {
                pendingTouchReadAt = null;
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
            taskStore.upsertDetail(snap);
            taskStore.watch(id);
        } catch (e) {
            if (
                !alive ||
                (loadEpoch !== readerEpoch && inFlightEpoch !== readerEpoch)
            ) {
                return;
            }
            if (inFlightEpoch === readerEpoch) {
                pendingTouchReadAt = null;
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
            pendingTouchReadAt = null;
            secondaryDualKey = null;
            secondaryBibKey = null;
            secondarySentmapKey = null;
            bibRetryAfter = 0;
            refMetaRetryAfter = 0;
            clearBibRetryAc();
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
            setBib(undefined);
            setBibState("idle");
            setSentmap(null);
            refMetaLoadedKey = null;
            refMetaInFlightKey = null;
            refMetaWanted = false;
            setRefMeta({});
            resetManifest();
            setReaderGone(false);
            setBannerFold(false);
            const cur = taskStore.detail(taskId());
            if (cur) {
                taskStore.upsertDetail({
                    ...cur,
                    status,
                    stage: undefined,
                    message: "",
                    error: null,
                    progress: 0,
                    warnings: [],
                    usage: undefined,
                    artifacts: {},
                });
            }
            share.reset();
        },
    });
    const html = createHtmlFallback({ task: core });

    const cancelCurrent = () => {
        void api.cancel(taskId()).catch((e) => toast.err(apiErrText(e)));
    };

    const reload = () => {
        setFatal("");
        secondaryGen++;
        deferredSnapshot = false;
        pendingTouchReadAt = null;
        secondaryDualKey = null;
        secondaryBibKey = null;
        secondarySentmapKey = null;
        bibRetryAfter = 0;
        refMetaRetryAfter = 0;
        clearBibRetryAc();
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

    const applyBibResult = (
        bibKey: string,
        res: IndexFetchResult<BibDoc>,
    ) => {
        if (res.ok) {
            bibRetryAfter = 0;
            setBib(res.data);
            setBibState("ready");
            if (refMetaWanted && res.data.entries?.length) {
                triggerRefMetaFetch();
            }
            return;
        }
        if (res.status === 404) {
            bibRetryAfter = 0;
            setBib(EMPTY_NONE_BIB);
            setBibState("absent");
            return;
        }
        if (secondaryBibKey === bibKey) secondaryBibKey = null;
        bibRetryAfter = performance.now() + BIB_RETRY_BACKOFF_MS;
        setBibState("error");
    };

    const startBibFetch = (
        id: string,
        bibUrl: string,
        signal: AbortSignal,
        isValid: () => boolean,
        onDone?: () => void,
    ) => {
        const bibKey = `${id}:${bibUrl}`;
        secondaryBibKey = bibKey;
        setBibState("loading");
        void fetchIndexResult<BibDoc>(bibUrl, signal).then((res) => {
            onDone?.();
            if (!isValid()) return;
            applyBibResult(bibKey, res);
        });
    };

    createEffect(() => {
        const r = info();
        if (!r || !shouldLoadSecondary()) return;
        const id = taskId();
        const gen = secondaryGen;
        const ac = new AbortController();
        const isCurrent = () => alive && !ac.signal.aborted && taskId() === id;

        if (keptLoadedFor !== id) {
            resetKeptFor(id);
            keptLoadedFor = id;
            void loadKept(id);
        }

        flushTouchReadAt(id);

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
                        taskStore.upsertDetail(freshSnap);
                        taskStore.watch(id);
                        return;
                    }
                    taskStore.upsertDetail(freshSnap);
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

        const bibUrl = r.bib_url;
        const bibKey = `${id}:${bibUrl ?? "none"}`;
        let bibInFlight = false;
        if (!bibUrl) {
            if (secondaryBibKey !== bibKey) {
                secondaryBibKey = bibKey;
                setBib(EMPTY_NONE_BIB);
                setBibState("absent");
            }
        } else if (secondaryBibKey !== bibKey) {
            bibInFlight = true;
            startBibFetch(id, bibUrl, ac.signal, isCurrent, () => {
                bibInFlight = false;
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
                if (bibInFlight && secondaryBibKey === bibKey) {
                    secondaryBibKey = null;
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
        const d = detail();
        const cur = core();
        const rk = revKeyOf(cur);
        const needTerminalDetail = !!done && (!d || !isTerminal(d.status));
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
                    skipSnapshot: !needTerminalDetail,
                });
            }
        } else if (done && !info() && !inFlightRevKey && !readerGone()) {
            void loadReader({ preserveReading: false });
        } else if (needTerminalDetail && !inFlightRevKey && !deferredSnapshot) {
            // SSE done 帧不含 shareable / published_rev / usage / warnings：立即补拉终态 TaskDetail
            deferredSnapshot = true;
            setWantSecondary(true);
        }
    });

    // ---------- 派生 memos（单一事实源：核心标量统一读 core()，富字段读 detail()） ----------
    const pdfTitle = createMemo(
        () => docTitles().original || docTitles().translated || "",
    );
    const title = createMemo(
        () => core()?.title || pdfTitle() || core()?.arxiv_id || taskId(),
    );
    const view = createMemo<ReaderViewState>(() =>
        resolveReaderView(info(), dual(), readerGone()),
    );
    const live = createMemo(() => taskStore.live(taskId()));
    const activeTask = createMemo(() => {
        const s = core();
        return !!s && !isTerminal(s.status);
    });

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

    const dualByKey = createMemo(() => {
        const m = new Map<string, DualChunk>();
        for (const c of dual()?.chunks ?? []) {
            m.set(String(c.seq), c);
            if (c.chunk_id) m.set(c.chunk_id, c);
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

    const bibIndex = createMemo(() => createBibIndex(bib()));
    const bibSource = () =>
        bibState() === "absent" ? "none" : bib()?.source;

    const ensureBib = (force = false) => {
        if (!wantSecondary()) {
            setWantSecondary(true);
            return;
        }
        if (bibState() !== "error") return;
        if (!force && performance.now() < bibRetryAfter) return;
        const r = info();
        const bibUrl = r?.bib_url;
        if (!r || !bibUrl) return;
        const id = taskId();
        const bibKey = `${id}:${bibUrl}`;
        if (secondaryBibKey === bibKey) return;
        clearBibRetryAc();
        const ac = new AbortController();
        bibRetryAc = ac;
        const gen = secondaryGen;
        startBibFetch(
            id,
            bibUrl,
            ac.signal,
            () =>
                alive &&
                !ac.signal.aborted &&
                gen === secondaryGen &&
                taskId() === id &&
                (info()?.bib_url ?? "") === bibUrl,
            () => {
                if (bibRetryAc === ac) bibRetryAc = null;
            },
        );
    };

    const downloads = createMemo<DownloadItem[]>(() => {
        const m = manifest();
        const arts: Record<string, string> = m
            ? Object.fromEntries(
                  Object.entries(m.artifacts).map(([k, e]) => [k, e.url]),
              )
            : (live()?.done?.artifacts ?? task()?.artifacts ?? {});
        const items = downloadItems(arts);
        if (bibIndex().size > 0 || keptCount() > 0) {
            items.push({
                kind: "refs.bib" as FileKind,
                label: t.files["refs.bib"],
                url: api.refsBibUrl(taskId(), { download: true }),
            });
        }
        return items;
    });

    const resultStatus = createMemo(() => {
        const s = core()?.status;
        return s && isTerminal(s) && s !== "done" ? s : null;
    });

    const doneWarnings = createMemo(() => {
        const s = detail();
        return core()?.status === "done" && (s?.warnings?.length ?? 0) > 0;
    });

    const resultStats = createMemo(() =>
        mergeResultStats(
            live()?.done?.stats,
            core()?.counters,
            detail()?.usage,
        ),
    );

    // 后端单源能力位：直接读 core().shareable（detail 优先，缺省回退 summary）
    const canShare = createMemo(() => core()?.shareable ?? false);

    const canRetranslate = createMemo(() => {
        const st = core()?.status;
        return st === "done" || st === "partial";
    });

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

    const isPdf = createMemo(() => view() !== "html" && view() !== "dom");

    // ---------- 远端引用元数据懒加载（单飞，仅在首次开卡或 RefsPanel 触发，单段重译绝不重拉） ----------
    const citeMeta = (key: string) => refMeta()[key];

    const triggerRefMetaFetch = () => {
        const id = taskId();
        const bUrl = info()?.bib_url ?? "";
        if (!bUrl) return;
        const curBib = bib();
        if (!curBib || !curBib.entries.length) return;
        const metaKey = `${id}:${bUrl}`;
        if (refMetaLoadedKey === metaKey || refMetaInFlightKey === metaKey) {
            return;
        }
        if (performance.now() < refMetaRetryAfter) {
            return;
        }
        refMetaInFlightKey = metaKey;
        void api
            .refsMeta(id)
            .then((res) => {
                if (
                    !alive ||
                    taskId() !== id ||
                    (info()?.bib_url ?? "") !== bUrl
                ) {
                    return;
                }
                setRefMeta(res.meta ?? {});
                if (res.degraded) {
                    refMetaRetryAfter =
                        performance.now() + REF_META_DEGRADED_COOLDOWN_MS;
                } else {
                    refMetaRetryAfter = 0;
                    refMetaLoadedKey = metaKey;
                }
            })
            .catch(() => {
                refMetaRetryAfter =
                    performance.now() + REF_META_DEGRADED_COOLDOWN_MS;
            })
            .finally(() => {
                if (refMetaInFlightKey === metaKey) refMetaInFlightKey = null;
            });
    };

    const ensureRefMeta = () => {
        refMetaWanted = true;
        ensureBib();
        triggerRefMetaFetch();
    };

    const resolvedRef = (
        key: string,
    ): (BibEntry & Partial<RefMeta>) | undefined => {
        const local = bibIndex().lookup(key);
        const remote =
            (local ? refMeta()[local.key] : undefined) ?? refMeta()[key];
        if (!local && !remote) return undefined;
        if (!local) {
            return {
                key,
                order: 0,
                label: "",
                text: "",
                ...remote,
            };
        }
        if (!remote) return local;
        return {
            ...local,
            title: remote.title ?? local.title,
            authors: remote.authors?.length ? remote.authors : local.authors,
            year: remote.year ?? local.year,
            venue: remote.venue ?? local.venue,
            citationCount: remote.citationCount,
            tldr: remote.tldr,
            arxivId: remote.arxivId ?? local.arxivId,
            doi: remote.doi ?? local.doi,
        };
    };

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
        const s = core();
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
        const s = core();
        if (wasActive && s && isTerminal(s.status) && document.hidden) {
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
        core,
        task,
        summary,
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
        dualByKey,
        pageCounts,
        mapper,
        bib,
        bibState,
        bibIndex,
        bibSource,
        ensureBib,
        ensureRefMeta,
        citeMeta,
        resolvedRef,
        keptKeys,
        keptCount,
        isKept,
        toggleKeep,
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
