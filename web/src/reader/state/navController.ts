// state/navController —— 导航与同步控制器（Strict DAG 第 2 层，仅依赖 readerStore）。
// 收拢原 host/navPosition + host/syncZoom + host/modeSwitch：
// 零 {at}/{n}/{cur} 共享可变箱，全部改用清晰方法（navMuteUntil/nextNavPair/consumePendingJump）。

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
import { hrefOf, navigate, route } from "../../router";
import { taskStore } from "../../stores/tasks";
import type { Mode } from "../chrome/Toolbar";
import { other, type DocId, type Pos } from "../logic/alignment";
import { zoomToFontPx } from "../logic/paneUtils";
import {
    capturePos,
    jumpTo,
    NavStack,
    scrollTopFor,
    SyncEngine,
} from "../logic/sync";
import type { PaneHandle } from "../pdf/pdfAnchors";
import { seqPos } from "../pdf/pdfSeq";
import type { HtmlPaneHandle } from "../panes/HtmlPane";
import type { DomPaneHandle } from "../panes/DomPane";
import type { AnyHandle, ReaderStore } from "./readerStore";

const JUMPBACK_PX = 500;
const SAVE_DEBOUNCE_MS = 1000;
const SPLIT_MIN = 0.15;
const SPLIT_MAX = 0.85;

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
    let pairSeq = 0;
    let saveTimer = 0;
    let driftRaf = 0;
    let modeJumpRaf = 0;
    let pendingJump: { from: DocId; pos: Pos } | null = null;
    let guideReturn: { from: DocId; pos: Pos } | null = null;

    const pendingMirror = new Map<DocId, { dest: unknown; pair: number }>();
    const mirrorTimers = new Map<DocId, number>();
    const clearMirrorTimer = (side: DocId) => {
        const id = mirrorTimers.get(side);
        if (id != null) {
            window.clearTimeout(id);
            mirrorTimers.delete(side);
        }
    };
    const navStacks: Record<DocId, NavStack> = {
        original: new NavStack(),
        translated: new NavStack(),
    };
    const scrolledSides = new Set<DocId>();

    const navMuteUntil = () => muteUntilAt;
    const nextNavPair = () => ++pairSeq;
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
        muteUntilAt = performance.now() + 600;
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
        void api.putPosition(store.taskId(), state, opts).catch(() => undefined);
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
            const expected = scrollTopFor(
                me,
                store.mapper()(capturePos(src), otherSide),
            );
            next[side] =
                expected !== null &&
                Math.abs(me.el.scrollTop - expected) > JUMPBACK_PX;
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

    // ---------- 双栏镜像与跳回栈 ----------
    const mirrorTo = (
        dstSide: DocId,
        dest: unknown,
        tries = 2,
        pair = nextNavPair(),
    ): void => {
        const dh = store.handles()[dstSide];
        if (!dh) {
            pendingMirror.set(dstSide, { dest, pair });
            return;
        }
        onNavBegin();
        void (async () => {
            let r: { pre: Pos; post: Pos } | null | undefined;
            try {
                if ("mirrorDest" in dh && dh.mirrorDest) {
                    r = await dh.mirrorDest(dest);
                } else if (
                    "gotoAnchor" in dh &&
                    dh.gotoAnchor &&
                    typeof dest === "string"
                ) {
                    r = dh.gotoAnchor(dest);
                }
            } catch {
                r = null;
            }
            if (r) {
                clearMirrorTimer(dstSide);
                pendingMirror.delete(dstSide);
                if (!samePos(r.pre, r.post)) {
                    navStacks[dstSide].recordJump(r.pre, r.post, pair);
                }
                if ("flashDest" in dh) dh.flashDest?.(dest);
                muteUntilAt = performance.now() + 250;
                return;
            }
            if (store.mode() === "split" && tries > 0) {
                clearMirrorTimer(dstSide);
                const item = { dest, pair };
                pendingMirror.set(dstSide, item);
                const timer = window.setTimeout(() => {
                    if (mirrorTimers.get(dstSide) === timer) {
                        mirrorTimers.delete(dstSide);
                    }
                    if (pendingMirror.get(dstSide) !== item) return;
                    pendingMirror.delete(dstSide);
                    mirrorTo(dstSide, dest, tries - 1, pair);
                }, 1200);
                mirrorTimers.set(dstSide, timer);
            }
        })();
    };

    const onDestJump = (side: DocId, dest: unknown, pre: Pos, post: Pos) => {
        const pair = nextNavPair();
        if (!samePos(pre, post)) navStacks[side].recordJump(pre, post, pair);
        if (store.mode() !== "split") return;
        mirrorTo(other(side), dest, 2, pair);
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
        navigate(hrefOf({ page: "reader", taskId: f }), { replace: true });
    };

    const navBack = (side: DocId) => {
        const h = store.handles()[side];
        if (!h) return;
        onNavBegin();
        const r = navStacks[side].back(capturePos(h));
        if (!r && fromTask()) {
            returnToSrc();
            return;
        }
        if (r) h.jump(r.pos);
        if (r?.pair !== undefined && store.mode() === "split") {
            const bs = other(side);
            const bh = store.handles()[bs];
            if (bh && navStacks[bs].topPair() === r.pair) {
                const rb = navStacks[bs].back(capturePos(bh));
                if (rb) bh.jump(rb.pos);
            }
        }
        persistPosition();
    };

    const navFwd = (side: DocId) => {
        const h = store.handles()[side];
        if (!h) return;
        onNavBegin();
        const r = navStacks[side].fwd(capturePos(h));
        if (r) h.jump(r.pos);
        if (r?.pair !== undefined && store.mode() === "split") {
            const bs = other(side);
            const bh = store.handles()[bs];
            if (bh && navStacks[bs].nextPair() === r.pair) {
                const rb = navStacks[bs].fwd(capturePos(bh));
                if (rb) bh.jump(rb.pos);
            }
        }
        persistPosition();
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

    const gotoPage = (n: number) => {
        engine?.releaseJumpHold();
        store.handles()[store.active()]?.gotoPage?.(n);
    };

    const stepPage = (d: number) => {
        const cur = pageNums()[store.active()] ?? 1;
        const total = store.pageCounts()[store.active()] || 1;
        gotoPage(Math.min(total, Math.max(1, cur + d)));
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
            setSplitPct(Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, logical)));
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
                | PaneHandle
                | DomPaneHandle
                | undefined;
            for (const layer of ["cite", "find", "info"] as const) {
                try {
                    if (h?.escOpen?.(layer)) h.escClose?.(layer);
                } catch {
                    /* 拆解期跳过 */
                }
            }
        }
    };

    const planModeChange = (
        next: Mode,
        opts?: { skipAutoJump?: boolean },
    ) => {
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

    // 同任务切换 ?seq=N 时立即跳转已挂载窗格（初始挂载交由 paneReady 处理）
    let prevDeepSeq = untrack(deepSeq);
    createEffect(
        on(
            deepSeq,
            (nextSeq) => {
                const prevSeq = prevDeepSeq;
                prevDeepSeq = nextSeq;
                if (nextSeq == null || nextSeq === prevSeq) return;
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
        if (driftRaf) window.cancelAnimationFrame(driftRaf);
        if (modeJumpRaf) window.cancelAnimationFrame(modeJumpRaf);
        for (const id of mirrorTimers.values()) window.clearTimeout(id);
        mirrorTimers.clear();
        pendingMirror.clear();
        flushSave();
    });

    return {
        engine: () => engine,
        pageNums,
        setPageNums,
        drift,
        splitPct,
        setSplitPct,
        navStacks,
        navMuteUntil,
        nextNavPair,
        consumePendingJump,
        consumePendingMirror,
        holdAfterJump,
        onNavBegin,
        samePos,
        mirrorTo,
        onDestJump,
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
        stepPage,
        onDividerDown,
        planModeChange,
    };
}

export type NavController = ReturnType<typeof createNavController>;
