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
    type TaskSnapshot,
} from "../../api/client";
import { keptRefs } from "../../stores/keptRefs";
import { settingsStore } from "../../stores/settings";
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
import { capturePos } from "../logic/sync";
import { resolveReaderView, type ReaderViewState } from "../logic/paneUtils";
import { buildCiteIndex, type RefMeta } from "../cite/citations";
import type { UsageIndex } from "../cite/usages";
import { buildSeqIndex, seqPairs, type SeqIndex } from "../pdf/pdfSeq";
import {
    buildSentMapIndex,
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
export function revKeyOf(
    snap: TaskSnapshot | null | undefined,
): string | null {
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

const RETX_POLL_MS = 1500;
const RETX_MAX_POLLS = 45;

export interface ReaderStoreDeps {
    taskId(): string;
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
    const [sentmap, setSentmap] = createSignal<SentMap | null>(null);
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
    const pendingRestorePos = new Map<DocId, Pos>();
    const consumePendingRestorePos = (side: DocId): Pos | null => {
        const p = pendingRestorePos.get(side) ?? null;
        pendingRestorePos.delete(side);
        return p;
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
        pendingRestorePos.clear();
        paneUsageIndexes.clear();
    });

    const loadReader = async (opts?: {
        preserveReading?: boolean;
        revKey?: string | null;
        skipSnapshot?: boolean;
    }) => {
        if (!alive) return;
        const preserveReading = opts?.preserveReading ?? false;
        const rk = opts?.revKey ?? revKeyOf(task());
        if (rk && (rk === loadedRevKey || rk === inFlightRevKey) && !preserveReading)
            return;
        const epoch = ++loadEpoch;
        inFlightRevKey = rk;
        const id = taskId();
        let streamAFailed = false;
        if (!preserveReading) setSentmap(null);
        const snapPromise = opts?.skipSnapshot
            ? Promise.resolve(null)
            : api.snapshot(id).catch(() => null);

        // dual.json 竞速：reader（经 r.dual_url）与 files（经 dual_json.sha256）谁先返回就立即开拉，
        // 避免冷 reader 阻塞 dual.json 或 files 阻塞已返回 dual_url 的 reader；
        // manifest 暂存在本地，待 streamA 校验通过后再落盘。
        let pendingManifest: FileManifest | null = null;
        let hasPendingManifest = false;
        let dualStarted = false;
        let resolveDual!: (dj: DualJson | null) => void;
        const dualPromise = new Promise<DualJson | null>((resolve) => {
            resolveDual = resolve;
        });
        const startDual = (url: string) => {
            if (dualStarted || !alive || epoch !== loadEpoch || streamAFailed)
                return;
            dualStarted = true;
            void fetch(url, {
                signal: AbortSignal.timeout?.(REQUEST_TIMEOUT_MS) ?? null,
            })
                .then((res) =>
                    res.ok ? (res.json() as Promise<DualJson>) : null,
                )
                .catch(() => null)
                .then((dj) => {
                    try {
                        if (alive && epoch === loadEpoch && !streamAFailed) {
                            setDual((cur) =>
                                dj !== null
                                    ? dj
                                    : preserveReading
                                      ? (cur ?? null)
                                      : null,
                            );
                        }
                    } finally {
                        resolveDual(dj);
                    }
                });
        };

        // 流 A：优先取 reader 元信息并立即挂载 PdfPane/DomPane，同时并行启动 dual.json 与 sentmap.json（均不阻塞首屏）
        const streamA = (async () => {
            const r = await api.reader(id);
            if (!alive || epoch !== loadEpoch) return;
            if (r.dual_url) startDual(r.dual_url);
            const sentmapUrl = r.sentmap_url;
            if (sentmapUrl) {
                void fetch(sentmapUrl, {
                    signal: AbortSignal.timeout?.(REQUEST_TIMEOUT_MS) ?? null,
                })
                    .then((res) =>
                        res.ok ? (res.json() as Promise<SentMap>) : null,
                    )
                    .catch(() => null)
                    .then((sm) => {
                        if (!alive || epoch !== loadEpoch || streamAFailed)
                            return;
                        setSentmap((cur) =>
                            sm && Array.isArray(sm.beads)
                                ? sm
                                : preserveReading
                                  ? (cur ?? null)
                                  : null,
                        );
                    });
            } else if (!preserveReading) {
                setSentmap(null);
            }
            // 版本号变化会导致 PdfPane/DomPane 通过 keyed 重挂，提前快照各侧滚动位以便恢复
            if (preserveReading) {
                const prevInfo = info();
                for (const side of ["original", "translated"] as const) {
                    const h = handles()[side];
                    if (!h) continue;
                    const prevVer = prevInfo?.documents[side]?.version;
                    const nextVer = r.documents[side]?.version;
                    if (prevVer !== nextVer) {
                        try {
                            pendingRestorePos.set(side, capturePos(h));
                        } catch {
                            /* 拆解期跳过 */
                        }
                    }
                }
            }
            batch(() => {
                setInfo(r);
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
        })();

        // 流 B：并行拉取文件清单；若含 dual_json.sha256 则立即竞速启动 dual.json
        const filesStream = (async () => {
            const m = await api.files(id).catch(() => null);
            if (!alive || epoch !== loadEpoch || streamAFailed) return;
            pendingManifest = m;
            hasPendingManifest = true;
            const dualSha = m?.artifacts["dual_json"]?.sha256;
            if (dualSha) {
                startDual(api.fileUrl(id, "dual.json", { version: dualSha }));
            }
        })();

        try {
            const [, , freshSnap] = await Promise.all([
                streamA,
                filesStream,
                snapPromise,
            ]);
            if (!alive || epoch !== loadEpoch) return;
            // 若 reader 未给 dual_url 且 files 也无 dual_json.sha256，兜底发起无版本请求避免 dualPromise 挂起
            if (!dualStarted) startDual(api.fileUrl(id, "dual.json"));
            await dualPromise;
            if (!alive || epoch !== loadEpoch) return;
            const freshRk = revKeyOf(freshSnap);
            // 先落 loadedRevKey 与 inFlightRevKey，再写 taskStore/task：
            // 若 freshSnap 携带更新的终态 rev，按本次实际加载的 rk 标记，
            // 让响应式 effect 正常触发新一轮重载而非误盖成新 rev。
            if (freshSnap && !isTerminal(freshSnap.status)) {
                inFlightRevKey = null;
                taskStore.upsert(freshSnap);
                setTask((cur) =>
                    cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                );
                taskStore.watch(id);
                return;
            }
            if (hasPendingManifest) setManifest(pendingManifest);
            loadedRevKey = rk ?? freshRk ?? revKeyOf(task()) ?? "loaded";
            inFlightRevKey = null;
            if (freshSnap) {
                taskStore.upsert(freshSnap);
                setTask((cur) =>
                    cur ? mergeRichTask(cur, freshSnap) : freshSnap,
                );
            }
        } catch (e) {
            streamAFailed = true;
            if (!alive || epoch !== loadEpoch) return;
            inFlightRevKey = null;
            if (!preserveReading) setSentmap(null);
            if (e instanceof ApiError && e.status === 404) {
                const freshSnap = await snapPromise;
                if (!alive || epoch !== loadEpoch) return;
                const s = freshSnap?.status ?? task()?.status;
                const isTerminalGone = !!s && isTerminal(s);
                if (isTerminalGone) {
                    loadedRevKey = rk ?? "gone";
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
            }
            setFatal(errText(e));
        }
    };

    const boot = async () => {
        const id = taskId();
        const cached = taskStore.task(id);
        if (cached && isTerminal(cached.status)) {
            setTask((cur) => (cur ? mergeRichTask(cur, cached) : cached));
            await loadReader({
                preserveReading: false,
                revKey: revKeyOf(cached),
                skipSnapshot: false,
            });
            return;
        }
        try {
            const snap = await api.snapshot(id);
            if (!alive) return;
            taskStore.upsert(snap);
            setTask(snap);
            if (isTerminal(snap.status)) {
                await loadReader({
                    preserveReading: false,
                    revKey: revKeyOf(snap),
                    skipSnapshot: true,
                });
            } else {
                taskStore.watch(id);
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
        onAccepted: (status) => {
            loadEpoch++;
            loadedRevKey = null;
            inFlightRevKey = null;
            setInfo(null);
            setDual(undefined);
            setSentmap(null);
            setManifest(null);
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
        loadedRevKey = null;
        inFlightRevKey = null;
        void boot();
    };

    // ---------- P0 #4 Store 托管单段重译（try/finally + 原子 patch + PDF 版本刷新） ----------
    const retxPending = new Set<number>();
    const [retxTick, setRetxTick] = createSignal(0);
    const isRetxPending = (seq: number): boolean => {
        retxTick();
        return retxPending.has(seq);
    };

    const retranslateChunk = async (seq: number): Promise<void> => {
        if (retxPending.has(seq)) return;
        const id = taskId();
        const prevRow = dual()?.chunks?.find((c) => c.seq === seq);
        retxPending.add(seq);
        setRetxTick((n) => n + 1);
        try {
            const updated = await pollChunkRetranslate({
                taskId: id,
                seq,
                prevZh: prevRow?.zh ?? "",
                prevStatus: prevRow?.status,
                pollMs: RETX_POLL_MS,
                maxPolls: RETX_MAX_POLLS,
                alive: () => alive,
                fetchRow: async () => {
                    const page = await api.taskChunksSeqs(id, [seq]);
                    return page.chunks?.find((c) => c.seq === seq);
                },
            });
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
                                      zh: updated.zh ?? c.zh,
                                      status: updated.status ?? c.status,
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
        if (snap) setTask((cur) => mergeRichTask(cur, snap));
        const cur = snap ?? task();
        const rk = revKeyOf(cur);
        if (rk && rk !== loadedRevKey && rk !== inFlightRevKey) {
            void loadReader({
                preserveReading: loadedRevKey !== null,
                revKey: rk,
            });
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

    const seqposMap = createMemo(() => info()?.seqpos ?? {});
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
        void api
            .refsLookup(refs)
            // eslint-disable-next-line solid/reactivity -- 异步回包判迟到
            .then((res) => {
                if (refsSig() !== sig) return;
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
        consumePendingRestorePos,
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
        isRetxPending,
        retranslateChunk,
        title,
        view,
        live,
        activeTask,
        seqposMap,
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
