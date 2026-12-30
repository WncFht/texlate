// state/navController —— 导航与同步控制器（Strict DAG 第 2 层，仅依赖 readerStore）。
// 收拢原 host/navPosition + host/syncZoom + host/modeSwitch：
// 单一统一配对 NavStack + 跨 PDF 目标坐标/引用安全映射。

import {
    batch,
    createEffect,
    createMemo,
    createSignal,
    on,
    onCleanup,
    onMount,
    untrack,
} from "solid-js";
import { api, type ReadingState } from "../../api/client";
import { currentHistoryFrom, navSeq, route } from "../../router";
import { taskStore } from "../../stores/tasks";
import type { Mode } from "../chrome/Toolbar";
import { other, type DocId, type Pos } from "../logic/alignment";
import { clamp } from "../logic/paneUtils";
import {
    capturePos,
    jumpTo,
    NavStack,
    scrollTopFor,
    SyncEngine,
    type NavEntry,
    type NavJumpSource,
} from "../logic/sync";
import { seqPos } from "../pdf/pdfSeq";
import {
    readReadingCache,
    writeReadingCache,
    type AnyHandle,
    type ReaderStore,
} from "./readerStore";

const JUMPBACK_PX = 500;
const SAVE_DEBOUNCE_MS = 1000;
export const SPLIT_PCT_MIN = 0.25;
export const SPLIT_PCT_MAX = 0.75;

export function createNavController(store: ReaderStore) {
    const [pageNums, setPageNums] = createSignal<Record<DocId, number>>({
        original: 1,
        translated: 1,
    });
    const [drift, setDrift] = createSignal<Partial<Record<DocId, boolean>>>({});
    const [splitPct, setSplitPct] = createSignal(0.5);
    const [dividerDragging, setDividerDragging] = createSignal(false);

    let engine: SyncEngine | null = null;
    let navHolds = 0;
    let muteUntilAt = 0;
    let navEpoch = 0;
    let saveTimer = 0;
    let driftRaf = 0;
    let modeSyncRaf = 0;
    let pendingHoldAfterJump = false;

    interface PendingMirrorItem {
        dest: unknown;
        srcSide?: DocId;
        epoch: number;
        source: NavJumpSource;
        hasBase: boolean;
    }

    const pendingMirror = new Map<DocId, PendingMirrorItem>();
    const mirrorTimers = new Map<DocId, number>();
    const navHoldTimers = new Set<number>();
    const clearNavHoldTimers = () => {
        for (const id of navHoldTimers) window.clearTimeout(id);
        navHoldTimers.clear();
        navHolds = 0;
    };
    const clearMirrorTimer = (side: DocId) => {
        const id = mirrorTimers.get(side);
        if (id != null) {
            window.clearTimeout(id);
            mirrorTimers.delete(side);
        }
    };
    const clearAllMirrorTimers = () => {
        for (const id of mirrorTimers.values()) window.clearTimeout(id);
        mirrorTimers.clear();
        pendingMirror.clear();
    };
    const navStack = new NavStack();
    const initCache = readReadingCache(untrack(store.taskId));
    if (initCache?.navEntries?.length) {
        navStack.restore(initCache.navEntries, initCache.navIdx ?? -1);
    }
    const scrolledSides = new Set<DocId>();

    const bumpMute = (ms: number) => {
        const next = performance.now() + ms;
        if (next > muteUntilAt) muteUntilAt = next;
    };

    const navMuteUntil = () => muteUntilAt;
    const consumePendingMirror = (side: DocId) => {
        clearMirrorTimer(side);
        const pd = pendingMirror.get(side);
        if (pd !== undefined) pendingMirror.delete(side);
        return pd;
    };

    const holdAfterJump = () => {
        engine?.holdAfterJump();
    };

    const onNavBegin = () => {
        navHolds++;
        bumpMute(600);
        engine?.holdAfterJump();
        const id = window.setTimeout(() => {
            navHoldTimers.delete(id);
            navHolds = Math.max(0, navHolds - 1);
        }, 600);
        navHoldTimers.add(id);
    };

    const samePos = (a: Pos, b: Pos): boolean =>
        a.page === b.page &&
        Math.abs(a.fraction - b.fraction) < 0.002 &&
        Math.abs((a.viewport ?? 0) - (b.viewport ?? 0)) < 0.01;

    // ---------- 位置持久化 ----------
    const saveNow = (opts?: { keepalive?: boolean }) => {
        const positions: Partial<Record<DocId, Pos>> = {};
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (!h || !store.paneVisible(side)) continue;
            try {
                positions[side] = capturePos(h);
            } catch {
                /* 拆解期跳过 */
            }
        }
        if (Object.keys(positions).length === 0) return;
        const docVer = store.info()?.documents.translated?.version;
        const prevCached = readReadingCache(store.taskId());
        const prevPos =
            prevCached && prevCached.reading.document_version === docVer
                ? prevCached.reading.positions
                : undefined;
        const state: ReadingState = {
            positions,
            active: store.active(),
            mode: store.mode(),
            zoom: store.zoom(),
            sync: store.syncing(),
            swapped: store.swapped(),
            document_version: docVer,
        };
        const snap = navStack.snapshot();
        writeReadingCache(store.taskId(), {
            reading: { ...state, positions: { ...prevPos, ...positions } },
            navEntries: snap.entries,
            navIdx: snap.idx,
        });
        void api
            .putPosition(store.taskId(), state, opts)
            .catch(() => undefined);
    };

    const persistPosition = () => {
        window.clearTimeout(saveTimer);
        saveTimer = window.setTimeout(saveNow, SAVE_DEBOUNCE_MS);
    };

    const clearSaveTimer = () => {
        window.clearTimeout(saveTimer);
        saveTimer = 0;
    };

    const flushSave = () => {
        if (saveTimer) {
            window.clearTimeout(saveTimer);
            saveTimer = 0;
        }
        saveNow({ keepalive: true });
    };

    // ---------- 漂移与跳回 ----------
    const updateDrift = () => {
        const next: Partial<Record<DocId, boolean>> = {};
        if (store.mode() === "split" && !store.syncing()) {
            for (const side of ["original", "translated"] as const) {
                const me = store.handles()[side];
                const otherSide = other(side);
                const src = store.handles()[otherSide];
                if (!me || !src) continue;
                try {
                    const expected = scrollTopFor(
                        me,
                        store.mapper()(capturePos(src), otherSide),
                    );
                    next[side] =
                        expected !== null &&
                        Math.abs(me.el.scrollTop - expected) > JUMPBACK_PX;
                } catch {
                    /* 窗格拆解期跳过 */
                }
            }
        }
        setDrift((prev) =>
            Boolean(prev.original) === Boolean(next.original) &&
            Boolean(prev.translated) === Boolean(next.translated)
                ? prev
                : next,
        );
    };

    const jumpBack = (side: DocId) => {
        const me = store.handles()[side];
        const otherSide = other(side);
        const src = store.handles()[otherSide];
        if (!me || !src) return;
        jumpTo(me, store.mapper()(capturePos(src), otherSide));
        setDrift((d) => ({ ...d, [side]: false }));
        persistPosition();
    };

    const onUserScroll = (side: DocId) => {
        persistPosition();
        scrolledSides.add(side);
        if (driftRaf) return;
        driftRaf = window.requestAnimationFrame(() => {
            driftRaf = 0;
            const sides = [...scrolledSides];
            scrolledSides.clear();
            for (const s of sides) {
                const h = store.handles()[s];
                if (!h) continue;
                try {
                    const p = capturePos(h).page;
                    if (p !== pageNums()[s]) {
                        setPageNums((prev) => ({ ...prev, [s]: p }));
                    }
                } catch {
                    /* ignore */
                }
            }
            if (navHolds === 0) updateDrift();
        });
    };

    // ---------- 双栏镜像与统一配对跳回栈 ----------
    const resolveMappedJump = async (
        dstSide: DocId,
        dh: AnyHandle,
        dest: unknown,
        srcSide: DocId,
        epoch: number,
    ): Promise<{ pre: Pos; post: Pos; mappedPos: Pos } | null> => {
        const sh = store.handles()[srcSide];
        if (!sh || !("resolveDestPos" in sh) || !sh.resolveDestPos) {
            return null;
        }
        let srcPos: Pos | null;
        try {
            srcPos = await sh.resolveDestPos(dest);
        } catch {
            return null;
        }
        if (!srcPos) return null;
        if (epoch !== navEpoch || store.handles()[dstSide] !== dh) {
            return null;
        }
        const mappedPos = store.mapper()(srcPos, srcSide);
        const pre = capturePos(dh);
        dh.jump(mappedPos);
        return { pre, post: capturePos(dh), mappedPos };
    };

    const commitNavResult = (
        dstSide: DocId,
        pre: Pos,
        post: Pos,
        source: NavJumpSource,
        hasBase: boolean,
    ) => {
        if (samePos(pre, post)) return;
        if (hasBase && navStack.canBack()) {
            navStack.patchTop(dstSide, { pre, post });
        } else {
            navStack.push({ [dstSide]: { pre, post }, source });
        }
    };

    const mirrorTo = (
        dstSide: DocId,
        dest: unknown,
        tries = 2,
        opts?: {
            srcSide?: DocId;
            epoch?: number;
            source?: NavJumpSource;
            hasBase?: boolean;
        },
    ): void => {
        const srcSide = opts?.srcSide ?? other(dstSide);
        const epoch = opts?.epoch ?? navEpoch;
        const source = opts?.source ?? "link";
        const hasBase = opts?.hasBase ?? false;
        clearMirrorTimer(dstSide);
        pendingMirror.delete(dstSide);
        const dh = store.handles()[dstSide];
        if (!dh) {
            pendingMirror.set(dstSide, {
                dest,
                srcSide,
                epoch,
                source,
                hasBase,
            });
            return;
        }
        onNavBegin();
        void (async () => {
            let r: { pre: Pos; post: Pos } | null | undefined;
            let mappedPos: Pos | null = null;
            const isExplicitArray = Array.isArray(dest);
            try {
                // 显式 PDF 目标数组（含间接引用或源坐标系坐标）绝不直接传给对侧 PDF，须先在源 PDF 解析后走 mapper
                if (!isExplicitArray) {
                    if ("mirrorDest" in dh && dh.mirrorDest) {
                        r = await dh.mirrorDest(dest);
                    } else if (
                        "gotoAnchor" in dh &&
                        dh.gotoAnchor &&
                        typeof dest === "string"
                    ) {
                        r = dh.gotoAnchor(dest);
                    }
                }
                if (!r && (isExplicitArray || typeof dest === "string")) {
                    const mapped = await resolveMappedJump(
                        dstSide,
                        dh,
                        dest,
                        srcSide,
                        epoch,
                    );
                    if (mapped) {
                        r = { pre: mapped.pre, post: mapped.post };
                        mappedPos = mapped.mappedPos;
                    }
                }
            } catch {
                r = null;
            }
            if (epoch !== navEpoch || store.handles()[dstSide] !== dh) return;
            if (r) {
                clearMirrorTimer(dstSide);
                pendingMirror.delete(dstSide);
                commitNavResult(dstSide, r.pre, r.post, source, hasBase);
                if (mappedPos && "flashAtPos" in dh) {
                    dh.flashAtPos?.(mappedPos);
                } else if ("flashDest" in dh) {
                    dh.flashDest?.(dest);
                }
                bumpMute(250);
                return;
            }
            if (store.mode() === "split" && tries > 0) {
                clearMirrorTimer(dstSide);
                const item: PendingMirrorItem = {
                    dest,
                    srcSide,
                    epoch,
                    source,
                    hasBase,
                };
                pendingMirror.set(dstSide, item);
                const timer = window.setTimeout(() => {
                    if (mirrorTimers.get(dstSide) === timer) {
                        mirrorTimers.delete(dstSide);
                    }
                    if (
                        epoch !== navEpoch ||
                        pendingMirror.get(dstSide) !== item
                    ) {
                        return;
                    }
                    pendingMirror.delete(dstSide);
                    mirrorTo(dstSide, dest, tries - 1, {
                        srcSide,
                        epoch,
                        source,
                        hasBase,
                    });
                }, 1200);
                mirrorTimers.set(dstSide, timer);
            }
        })();
    };

    const recordJump = (
        side: DocId,
        pre: Pos,
        post: Pos,
        source: NavJumpSource = "sentence",
    ) => {
        if (samePos(pre, post)) return;
        clearAllMirrorTimers();
        navEpoch++;
        navStack.push({ [side]: { pre, post }, source });
    };

    const onDestJump = (
        side: DocId,
        dest: unknown,
        pre: Pos,
        post: Pos,
        source: NavJumpSource = "link",
    ) => {
        clearAllMirrorTimers();
        const epoch = ++navEpoch;
        const moved = !samePos(pre, post);
        if (moved) {
            navStack.push({ [side]: { pre, post }, source });
        }
        if (store.mode() !== "split") return;
        mirrorTo(other(side), dest, 2, {
            srcSide: side,
            epoch,
            source,
            hasBase: moved,
        });
    };

    const clearNav = () => {
        clearAllMirrorTimers();
        navEpoch++;
        navStack.clear();
    };

    const fromTask = createMemo<string | null>(() => {
        route();
        navSeq();
        const f = currentHistoryFrom();
        return f && f !== store.taskId() ? f : null;
    });
    const deepSeq = createMemo<number | null>(() => {
        const r = route();
        if (r.page !== "reader" || r.taskId !== store.taskId()) return null;
        return r.seq ?? null;
    });

    const applyNavEntry = (entry: NavEntry, field: "pre" | "post") => {
        onNavBegin();
        let jumpedVisible = false;
        for (const side of ["original", "translated"] as const) {
            const sidePos = entry[side];
            if (!sidePos || !store.paneVisible(side)) continue;
            const h = store.handles()[side];
            if (!h) continue;
            try {
                h.jump(sidePos[field]);
                jumpedVisible = true;
            } catch {
                /* 窗格拆解期跳过 */
            }
        }
        // 单栏切换后当前可见窗格可能缺少记录时，将隐藏侧坐标经 mapper 映射到可见窗格
        if (!jumpedVisible) {
            for (const dstSide of [store.active(), other(store.active())]) {
                if (!store.paneVisible(dstSide)) continue;
                const th = store.handles()[dstSide];
                const srcSide = other(dstSide);
                const srcPos = entry[srcSide]?.[field];
                if (!th || !srcPos) continue;
                try {
                    th.jump(store.mapper()(srcPos, srcSide));
                    break;
                } catch {
                    /* 窗格拆解期跳过 */
                }
            }
        }
        persistPosition();
    };

    const navBack = () => {
        clearAllMirrorTimers();
        navEpoch++;
        const entry = navStack.back();
        if (!entry) return;
        applyNavEntry(entry, "pre");
    };

    const navFwd = () => {
        clearAllMirrorTimers();
        navEpoch++;
        const entry = navStack.fwd();
        if (!entry) return;
        applyNavEntry(entry, "post");
    };

    const deepSeqTarget = (
        side: DocId = store.active(),
        seqOverride?: number | null,
    ): Pos | null => {
        const seq = seqOverride !== undefined ? seqOverride : deepSeq();
        if (seq == null) return null;
        if (store.view() === "pdf") {
            const map = store.seqposMap();
            const direct = seqPos(
                map,
                seq,
                side === "translated" ? "zh" : "en",
            );
            if (direct) return direct;
            const otherSide = other(side);
            const peer = seqPos(
                map,
                seq,
                otherSide === "translated" ? "zh" : "en",
            );
            return peer ? store.mapper()(peer, otherSide) : null;
        }
        const chunks = store.dual()?.chunks ?? [];
        const i = chunks.findIndex((c) => c.seq === seq);
        return i >= 0 ? { page: i + 1, fraction: 0 } : null;
    };

    // ---------- 同步引擎 + 缩放 + 页码 + 分栏拖拽 ----------
    createEffect(() => {
        engine?.dispose();
        engine = null;
        if (store.mode() !== "split") return;
        const a = store.handles().original;
        const b = store.handles().translated;
        if (!a || !b) return;
        const e = new SyncEngine(a, b, store.mapper(), navMuteUntil);
        e.syncing = untrack(store.syncing);
        if (pendingHoldAfterJump) {
            pendingHoldAfterJump = false;
            e.holdAfterJump();
        }
        engine = e;
        onCleanup(() => e.dispose());
    });

    createEffect(() => {
        if (engine) engine.syncing = store.syncing();
    });

    const setSync = (on: boolean) => {
        store.setSyncing(on);
        if (engine) {
            engine.syncing = on;
            if (on) {
                const src =
                    store.handles()[store.active()] ?? store.handles().original;
                if (src) engine.alignNow(src);
            }
        }
        if (!on) updateDrift();
        persistPosition();
    };

    const applyZoom = (z: string, srcSide?: DocId) => {
        batch(() => {
            store.setZoom(z);
            if (srcSide && store.mode() === "split" && store.syncing()) {
                const peerSide = other(srcSide);
                const src = store.handles()[srcSide];
                const peer = store.handles()[peerSide];
                if (src && peer && store.paneVisible(peerSide)) {
                    try {
                        const mapped = store.mapper()(capturePos(src), srcSide);
                        if ("syncLayout" in peer && peer.syncLayout) {
                            peer.syncLayout(mapped, z);
                        } else {
                            peer.jump(mapped);
                        }
                    } catch {
                        /* 窗格拆解期跳过 */
                    }
                }
            }
        });
        bumpMute(250);
        persistPosition();
    };

    const gotoPageInternal = (n: number, keepNav: boolean) => {
        if (!keepNav) clearNav();
        engine?.releaseJumpHold();
        store.handles()[store.active()]?.gotoPage?.(n);
    };

    const gotoPage = (n: number) => gotoPageInternal(n, false);

    const jumpToSeq = (seq: number, page?: number): void => {
        clearAllMirrorTimers();
        navEpoch++;
        onNavBegin();
        let jumpedAny = false;
        for (const side of ["original", "translated"] as const) {
            if (!store.paneVisible(side)) continue;
            const h = store.handles()[side];
            if (!h) continue;
            const pos = deepSeqTarget(side, seq);
            if (!pos) continue;
            try {
                h.jump(pos);
                if ("flashAtPos" in h) h.flashAtPos?.(pos);
                jumpedAny = true;
            } catch {
                /* 窗格拆解期跳过 */
            }
        }
        if (!jumpedAny && page != null && page >= 1) {
            gotoPageInternal(page, true);
        }
        persistPosition();
    };

    const stepPage = (d: number) => {
        const cur = pageNums()[store.active()] ?? 1;
        const total = store.pageCounts()[store.active()] || 1;
        gotoPageInternal(Math.min(total, Math.max(1, cur + d)), true);
    };

    const syncVisibleLayouts = () => {
        for (const side of ["original", "translated"] as const) {
            if (!store.paneVisible(side)) continue;
            const h = store.handles()[side];
            if (h && "syncLayout" in h && h.syncLayout) {
                h.syncLayout();
            }
        }
    };

    const scheduleModeSync = () => {
        if (modeSyncRaf) window.cancelAnimationFrame(modeSyncRaf);
        modeSyncRaf = window.requestAnimationFrame(() => {
            modeSyncRaf = 0;
            syncVisibleLayouts();
        });
    };

    const onDividerDown = (
        e: PointerEvent,
        panesEl: HTMLDivElement,
        onCommit?: (pct: number) => void,
    ) => {
        e.preventDefault();
        const bar = e.currentTarget as HTMLElement;
        bar.setPointerCapture?.(e.pointerId);
        const r = panesEl.getBoundingClientRect();
        let ended = false;
        setDividerDragging(true);
        const move = (ev: PointerEvent) => {
            if (r.width <= 0) return;
            const frac = (ev.clientX - r.left) / r.width;
            const logical = store.swapped() ? 1 - frac : frac;
            setSplitPct(clamp(logical, SPLIT_PCT_MIN, SPLIT_PCT_MAX));
        };
        const up = () => {
            if (ended) return;
            ended = true;
            setDividerDragging(false);
            bar.removeEventListener("pointermove", move);
            bar.removeEventListener("pointerup", up);
            bar.removeEventListener("pointercancel", up);
            bar.removeEventListener("lostpointercapture", up);
            onCommit?.(splitPct());
            syncVisibleLayouts();
        };
        bar.addEventListener("pointermove", move);
        bar.addEventListener("pointerup", up);
        bar.addEventListener("pointercancel", up);
        bar.addEventListener("lostpointercapture", up);
    };

    // ---------- 模式切换保位置 ----------
    const closeHiddenOverlays = (next: Mode) => {
        for (const s of ["original", "translated"] as const) {
            if (next === "split" || next === s) continue;
            const h = store.handles()[s];
            if (!h || !("escOpen" in h) || !("escClose" in h)) continue;
            try {
                if (h.escOpen?.("cite")) h.escClose?.("cite");
            } catch {
                /* 拆解期跳过 */
            }
        }
    };

    const planModeChange = (next: Mode, opts?: { skipAutoJump?: boolean }) => {
        if (next === store.mode()) return;
        closeHiddenOverlays(next);
        const curMode = store.mode();
        if (curMode === "original" || curMode === "translated") {
            store.setActive(curMode);
        }
        if (next === "guide") {
            if (!store.task()?.arxiv_id) return;
            saveNow();
            clearSaveTimer();
            store.setMode(next);
            return;
        }
        const fromGuide = curMode === "guide";
        let srcSide: DocId | undefined;
        let pos: Pos | null = null;
        if (!opts?.skipAutoJump) {
            if (fromGuide) {
                srcSide = store.active();
                const cached = readReadingCache(store.taskId());
                pos =
                    cached?.reading.positions?.[srcSide] ??
                    store.info()?.reading?.positions?.[srcSide] ??
                    null;
            } else {
                const src =
                    store.handles()[store.active()] ??
                    store.handles().original ??
                    store.handles().translated;
                srcSide = src?.side;
                if (src) {
                    try {
                        pos = capturePos(src);
                    } catch {
                        pos = null;
                    }
                }
            }
        }
        onNavBegin();
        if (srcSide && pos) {
            const targetSide: DocId = next === "split" ? other(srcSide) : next;
            const targetPos =
                srcSide === targetSide ? pos : store.mapper()(pos, srcSide);
            store.setPendingPos(targetSide, targetPos);
            pendingHoldAfterJump = next === "split";
            store.setMode(next);
            const dst = store.handles()[targetSide];
            if (dst && store.paneVisible(targetSide)) {
                const pending = store.takePendingPos(targetSide);
                if (pending) {
                    if ("syncLayout" in dst && dst.syncLayout) {
                        if (!dst.syncLayout(pending)) {
                            store.setPendingPos(targetSide, pending);
                        }
                    } else {
                        try {
                            dst.jump(pending);
                            engine?.holdAfterJump();
                        } catch {
                            /* 窗格已卸载，跳过迟到跳转 */
                        }
                    }
                }
            }
            if (next === "split") engine?.holdAfterJump();
            scheduleModeSync();
            persistPosition();
            return;
        }
        pendingHoldAfterJump = next === "split";
        store.setMode(next);
        if (next === "split") engine?.holdAfterJump();
        scheduleModeSync();
        persistPosition();
    };

    // 切换任务时清空上一篇的跳转返回栈与待发镜像，并按 readingCache 恢复新任务栈
    createEffect(
        on(
            () => store.taskId(),
            (id) => {
                clearNav();
                const c = readReadingCache(id);
                if (c?.navEntries?.length) {
                    navStack.restore(c.navEntries, c.navIdx ?? -1);
                }
            },
            { defer: true },
        ),
    );

    // 同任务切换 ?seq=N 时立即跳转已挂载窗格（初始挂载交由 paneReady 处理）
    let prevDeepSeq = untrack(deepSeq);
    createEffect(
        on(
            deepSeq,
            (nextSeq) => {
                const prevSeq = prevDeepSeq;
                prevDeepSeq = nextSeq;
                if (nextSeq == null || nextSeq === prevSeq) return;
                clearAllMirrorTimers();
                navEpoch++;
                onNavBegin();
                for (const side of ["original", "translated"] as const) {
                    if (!store.paneVisible(side)) continue;
                    const ph = store.handles()[side];
                    if (!ph) continue;
                    const pos = deepSeqTarget(side, nextSeq);
                    if (!pos) continue;
                    try {
                        ph.jump(pos);
                    } catch {
                        /* 窗格拆解期忽略 */
                    }
                }
            },
            { defer: true },
        ),
    );

    // ---------- 浏览器事件与清理 ----------
    onMount(() => {
        const onHide = () => saveNow({ keepalive: true });
        const onVis = () => {
            if (!document.hidden) void taskStore.ensureFresh();
        };
        window.addEventListener("pagehide", onHide);
        document.addEventListener("visibilitychange", onVis);
        onCleanup(() => {
            window.removeEventListener("pagehide", onHide);
            document.removeEventListener("visibilitychange", onVis);
        });
    });

    onCleanup(() => {
        engine?.dispose();
        engine = null;
        if (driftRaf) window.cancelAnimationFrame(driftRaf);
        if (modeSyncRaf) window.cancelAnimationFrame(modeSyncRaf);
        clearAllMirrorTimers();
        clearNavHoldTimers();
        flushSave();
    });

    return {
        engine: () => engine,
        pageNums,
        setPageNums,
        drift,
        splitPct,
        setSplitPct,
        dividerDragging,
        navStack,
        navMuteUntil,
        consumePendingMirror,
        holdAfterJump,
        onNavBegin,
        samePos,
        mirrorTo,
        recordJump,
        onDestJump,
        clearNav,
        navBack,
        navFwd,
        deepSeqTarget,
        fromTask,
        saveNow,
        persistPosition,
        clearSaveTimer,
        flushSave,
        updateDrift,
        jumpBack,
        onUserScroll,
        setSync,
        applyZoom,
        gotoPage,
        jumpToSeq,
        stepPage,
        onDividerDown,
        planModeChange,
    };
}

export type NavController = ReturnType<typeof createNavController>;
