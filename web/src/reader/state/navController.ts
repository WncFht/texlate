// state/navController —— 导航与同步控制器（Strict DAG 第 2 层，仅依赖 readerStore）。
// 收拢原 host/navPosition + host/syncZoom + host/modeSwitch：
// 单一统一配对 NavStack + 跨 PDF 目标坐标/引用安全映射 + 历史感知的 returnToSrc。

import {
    createEffect,
    createMemo,
    createSignal,
    on,
    onCleanup,
    onMount,
    untrack,
} from "solid-js";
import { api, type ReadingState } from "../../api/client";
import {
    currentHistoryFrom,
    currentHistoryIdx,
    hrefOf,
    navigate,
    route,
} from "../../router";
import { taskStore } from "../../stores/tasks";
import type { Mode } from "../chrome/Toolbar";
import { other, type DocId, type Pos } from "../logic/alignment";
import { clamp, zoomToFontPx } from "../logic/paneUtils";
import {
    capturePos,
    jumpTo,
    NavStack,
    scrollTopFor,
    SyncEngine,
    type NavEntry,
    type NavJumpSource,
} from "../logic/sync";
import type { PaneHandle } from "../pdf/pdfAnchors";
import { seqPos } from "../pdf/pdfSeq";
import type { HtmlPaneHandle } from "../panes/HtmlPane";
import type { DomPaneHandle } from "../panes/DomPane";
import type { AnyHandle, ReaderStore } from "./readerStore";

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

    let engine: SyncEngine | null = null;
    let navHolds = 0;
    let muteUntilAt = 0;
    let navEpoch = 0;
    let saveTimer = 0;
    let driftRaf = 0;
    let modeJumpRaf = 0;
    let pendingJump: { from: DocId; pos: Pos } | null = null;
    let guideReturn: { from: DocId; pos: Pos } | null = null;

    interface PendingMirrorItem {
        dest: unknown;
        srcSide?: DocId;
        epoch: number;
        source: NavJumpSource;
        hasBase: boolean;
    }

    const pendingMirror = new Map<DocId, PendingMirrorItem>();
    const mirrorTimers = new Map<DocId, number>();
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
    const scrolledSides = new Set<DocId>();

    const bumpMute = (ms: number) => {
        const next = performance.now() + ms;
        if (next > muteUntilAt) muteUntilAt = next;
    };

    const navMuteUntil = () => muteUntilAt;
    const consumePendingJump = () => {
        const j = pendingJump;
        pendingJump = null;
        return j;
    };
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
        window.setTimeout(() => {
            navHolds = Math.max(0, navHolds - 1);
        }, 600);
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
        const state: ReadingState = {
            positions,
            active: store.active(),
            mode: store.mode(),
            zoom: store.zoom(),
            sync: store.syncing(),
            swapped: store.swapped(),
            document_version: store.info()?.documents.translated?.version,
        };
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
            saveNow();
        }
    };

    // ---------- 漂移与跳回 ----------
    const updateDrift = () => {
        if (store.mode() !== "split" || store.syncing()) {
            setDrift({});
            return;
        }
        const next: Partial<Record<DocId, boolean>> = {};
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
        setDrift(next);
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
        const r = route();
        if (r.page !== "reader" || r.taskId !== store.taskId()) return null;
        return r.from && r.from !== store.taskId() ? r.from : null;
    });
    const deepSeq = createMemo<number | null>(() => {
        const r = route();
        if (r.page !== "reader" || r.taskId !== store.taskId()) return null;
        return r.seq ?? null;
    });

    const returnToSrc = () => {
        const f = fromTask();
        if (!f) return;
        // 站内从来源任务跳转而来时优先走浏览器后退，完整保留 A → B → C 回程链
        if (currentHistoryIdx() > 0 && currentHistoryFrom() === f) {
            window.history.back();
            return;
        }
        navigate(hrefOf({ page: "reader", taskId: f }), { replace: true });
    };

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

    const applyZoomTo = (h: AnyHandle | undefined, z: string) => {
        if (!h || !z) return;
        const ph = h as PaneHandle;
        if (ph.setScaleValue) {
            if (z.endsWith("%")) ph.setScale(Number(z.slice(0, -1)) / 100);
            else ph.setScaleValue(z);
            return;
        }
        (h as HtmlPaneHandle | DomPaneHandle).setFontSize?.(zoomToFontPx(z));
    };

    createEffect(() => {
        const z = store.zoom();
        for (const side of ["original", "translated"] as const) {
            applyZoomTo(store.handles()[side], z);
        }
    });

    const applyZoom = (z: string) => {
        store.setZoom(z);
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

    const onDividerDown = (e: PointerEvent, panesEl: HTMLDivElement) => {
        e.preventDefault();
        const bar = e.currentTarget as HTMLElement;
        bar.setPointerCapture(e.pointerId);
        const r = panesEl.getBoundingClientRect();
        const move = (ev: PointerEvent) => {
            if (r.width <= 0) return;
            const frac = (ev.clientX - r.left) / r.width;
            const logical = store.swapped() ? 1 - frac : frac;
            setSplitPct(clamp(logical, SPLIT_PCT_MIN, SPLIT_PCT_MAX));
        };
        const up = () => {
            bar.removeEventListener("pointermove", move);
            bar.removeEventListener("pointerup", up);
            bar.removeEventListener("pointercancel", up);
        };
        bar.addEventListener("pointermove", move);
        bar.addEventListener("pointerup", up);
        bar.addEventListener("pointercancel", up);
    };

    // ---------- 模式切换保位置 ----------
    const closeHiddenOverlays = (next: Mode) => {
        for (const s of ["original", "translated"] as const) {
            if (next === "split" || next === s) continue;
            const h = store.handles()[s] as
                PaneHandle | DomPaneHandle | undefined;
            for (const layer of ["cite", "find", "info"] as const) {
                try {
                    if (h?.escOpen?.(layer)) h.escClose?.(layer);
                } catch {
                    /* 拆解期跳过 */
                }
            }
        }
    };

    const planModeChange = (next: Mode, opts?: { skipAutoJump?: boolean }) => {
        if (next === store.mode()) return;
        closeHiddenOverlays(next);
        if (modeJumpRaf) {
            window.cancelAnimationFrame(modeJumpRaf);
            modeJumpRaf = 0;
        }
        if (next === "guide") {
            if (!store.task()?.arxiv_id) return;
            const src =
                store.handles()[store.active()] ??
                store.handles().original ??
                store.handles().translated;
            guideReturn =
                src && store.paneVisible(src.side)
                    ? { from: src.side, pos: capturePos(src) }
                    : null;
            pendingJump = null;
            saveNow();
            clearSaveTimer();
            store.setMode(next);
            return;
        }
        const ticket = store.mode() === "guide" ? guideReturn : null;
        guideReturn = null;
        if (opts?.skipAutoJump) {
            pendingJump = null;
        } else {
            const src = ticket
                ? null
                : (store.handles()[store.active()] ??
                  store.handles().original ??
                  store.handles().translated);
            const from = ticket?.from ?? src?.side;
            const pos = ticket?.pos ?? (src ? capturePos(src) : null);
            if (from && pos) {
                const target: DocId = next === "split" ? other(from) : next;
                const dst = store.handles()[target];
                if (dst) {
                    const to =
                        from === target ? pos : store.mapper()(pos, from);
                    const wasHidden = !store.paneVisible(target);
                    const runJump = () => {
                        modeJumpRaf = 0;
                        if (store.handles()[target] !== dst) return;
                        try {
                            onNavBegin();
                            dst.jump(to);
                            engine?.holdAfterJump();
                        } catch {
                            /* 窗格已卸载，跳过迟到跳转 */
                        }
                    };
                    if (wasHidden) {
                        // 等待双帧 rAF：让 PdfPane 的 ResizeObserver 先完成 wasHidden -> reapplyFit + invalidateGeom
                        modeJumpRaf = requestAnimationFrame(() => {
                            modeJumpRaf = requestAnimationFrame(runJump);
                        });
                    } else {
                        modeJumpRaf = requestAnimationFrame(runJump);
                    }
                } else {
                    pendingJump = { from, pos };
                }
            }
        }
        onNavBegin();
        store.setMode(next);
        if (next === "split") engine?.holdAfterJump();
        if (next !== "split") store.setActive(next as DocId);
        persistPosition();
    };

    // 切换任务时清空上一篇的跳转返回栈与待发镜像
    createEffect(
        on(
            () => store.taskId(),
            () => clearNav(),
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
        if (modeJumpRaf) window.cancelAnimationFrame(modeJumpRaf);
        clearAllMirrorTimers();
        flushSave();
    });

    return {
        engine: () => engine,
        pageNums,
        setPageNums,
        drift,
        splitPct,
        setSplitPct,
        navStack,
        navMuteUntil,
        consumePendingJump,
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
        returnToSrc,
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
