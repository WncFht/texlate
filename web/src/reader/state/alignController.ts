// state/alignController —— 句级对位控制器（Strict DAG 第 4 层，依赖 readerStore + navController + commandBus）。
// 收拢原 host/sentAlignHost + features/sentalign，直接向 SentAlignSession 喂入
// readerStore 已缓存的 SeqIndex（O(1) idxBySeq/colsByPage + O(log M) containingSeqIn），
// 并负责单栏自动分栏、事件驱动 textLayer 等待、同步锁与配对跳回栈接线。

import { createEffect, onCleanup } from "solid-js";
import { settingsStore } from "../../stores/settings";
import { capturePos, raf } from "../logic/sync";
import { paneSide } from "../logic/paneUtils";
import { containingSeqIn, seqLands, seqPos } from "../pdf/pdfSeq";
import {
    SentAlignSession,
    type SaSide,
    type SentAlignDeps,
} from "../align/sentAlign";
import {
    cancelLand as saCancelLand,
    land as saLand,
    press as saPress,
} from "../align/anim";
import type { ReaderStore } from "./readerStore";
import type { NavController } from "./navController";
import type { CommandBus } from "./commandBus";
import type { DocId, Pos } from "../logic/alignment";

const docIdOf = (side: SaSide): DocId =>
    side === "zh" ? "translated" : "original";

const waitDoubleRaf = (): Promise<void> =>
    new Promise<void>((resolve) => {
        raf(() => raf(() => resolve()));
    });

interface AlignPaneDesc {
    kind: string;
    side: SaSide;
    bodyEl?: HTMLElement;
    scroller?: HTMLElement;
    capture?(): Pos;
    clickEl?: HTMLElement;
    posAtPoint?(x: number, y: number): Pos | null;
    seqAtPoint?(x: number, y: number): number | null;
    hoverSeqAtPoint?(x: number, y: number, target?: Element | null): number | null;
}

export function createAlignController(
    store: ReaderStore,
    nav: NavController,
    cmd: CommandBus,
) {
    const seqIdxOf = (side: SaSide) =>
        side === "zh" ? store.seqIndexZh() : store.seqIndexEn();

    const deps: SentAlignDeps = {
        handleEsc: false,
        navBegin: () => nav.onNavBegin(),
        onJumpSettled: () => nav.holdAfterJump(),
        ensureDstVisible: (dst) => {
            if (store.paneVisible(docIdOf(dst))) return;
            nav.planModeChange("split", { skipAutoJump: true });
            return waitDoubleRaf();
        },
        recordJump: (dst, pre, post) => {
            if (!pre || !post || nav.samePos(pre, post)) return;
            const dstDoc = docIdOf(dst);
            const srcDoc = docIdOf(dst === "zh" ? "en" : "zh");
            const pair = nav.nextNavPair();
            nav.navStacks[dstDoc].recordJump(pre, post, pair);
            // 同步向源侧压入配对锚点：无论焦点停留在源侧还是目标侧，按后退均能成对回弹
            const sh = store.handles()[srcDoc];
            if (sh && store.paneVisible(srcDoc)) {
                try {
                    const sp = capturePos(sh);
                    nav.navStacks[srcDoc].recordJump(sp, sp, pair);
                } catch {
                    /* 拆解期跳过 */
                }
            }
        },
        mapPos: (pos, from) => store.mapper()(pos, docIdOf(from)),
        pdfDest: (dst, pos, viewportFrac) => {
            const h = store.handles()[docIdOf(dst)];
            return h && "posDest" in h
                ? (h.posDest?.(pos, viewportFrac) ?? Promise.resolve(null))
                : Promise.resolve(null);
        },
        pdfJump: (dst, dest) => {
            const h = store.handles()[docIdOf(dst)];
            return Promise.resolve(
                h && "mirrorDest" in h ? (h.mirrorDest?.(dest) ?? null) : null,
            );
        },
        pdfScroller: (dst) => {
            const h = store.handles()[docIdOf(dst)];
            if (!h) return null;
            try {
                return h.el;
            } catch {
                return null;
            }
        },
        waitForPageTextLayer: (dst, page, timeoutMs) => {
            const h = store.handles()[docIdOf(dst)];
            return h && "waitForPageTextLayer" in h && h.waitForPageTextLayer
                ? h.waitForPageTextLayer(page, timeoutMs)
                : Promise.resolve(false);
        },
        pdfFlash: (dst, pos) => {
            const h = store.handles()[docIdOf(dst)];
            return h && "flashAtPos" in h ? h.flashAtPos?.(pos) : undefined;
        },
        seqPos: (seq, side) => seqPos(store.seqposMap(), seq, side),
        seqLands: (side) => seqLands(store.seqposMap(), side),
        seqIndex: (side) => seqIdxOf(side),
        seqOfChunk: (key) => store.seqOf().get(key) ?? null,
        chunkLen: (seq, side) => store.seqLenOf().get(seq)?.[side] ?? 0,
        pdfFlashSeq: (dst, seq, pos) => {
            const h = store.handles()[docIdOf(dst)];
            if (h && "flashSeq" in h) return h.flashSeq?.(seq, pos);
            if (h && "flashAtPos" in h && pos) return h.flashAtPos?.(pos);
            return undefined;
        },
        pdfSeqLeaves: (dst, seq) => {
            const h = store.handles()[docIdOf(dst)];
            return h && "seqLeaves" in h ? h.seqLeaves?.(seq) : undefined;
        },
        pdfFlashEls: (dst, els) => {
            const h = store.handles()[docIdOf(dst)];
            if (h && "flashEls" in h) h.flashEls?.(els);
        },
        pdfHover: (dst, seq, pos, cls) => {
            const h = store.handles()[docIdOf(dst)];
            if (h && "hoverSeq" in h) h.hoverSeq?.(seq, pos, cls);
        },
        pdfTintEls: (dst, els, cls) => {
            const h = store.handles()[docIdOf(dst)];
            if (h && "tintEls" in h) h.tintEls?.(els, cls);
        },
        anim: {
            press: (x, y) => saPress(x, y),
            land: (from, els) => saLand(from, els),
        },
    };

    const session = new SentAlignSession(deps);
    const unbindEsc = cmd.escStack.bind("sent", {
        isOpen: () => session.hasActive(),
        close: () => session.clearActive(),
    });
    const mounted = new Map<SaSide, HTMLElement>();
    const mountedPdf = new Map<SaSide, HTMLElement>();

    const collectPanes = (): AlignPaneDesc[] => {
        const out: AlignPaneDesc[] = [];
        const live = store.liveBodyEl();
        if (live) out.push({ kind: "live", side: "zh", bodyEl: live });
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (!h) continue;
            const saSide: SaSide = side === "translated" ? "zh" : "en";
            if ("bodyEl" in h && typeof h.bodyEl === "function") {
                out.push({
                    kind: store.view(),
                    side: saSide,
                    bodyEl: h.bodyEl(),
                    scroller: h.el,
                    capture: () => capturePos(h),
                });
            } else {
                const seqDirect = (x: number, y: number): number | null =>
                    "seqAtPoint" in h ? (h.seqAtPoint?.(x, y) ?? null) : null;
                const seqFallback = (x: number, y: number): number | null => {
                    const p =
                        "posAtPoint" in h ? h.posAtPoint?.(x, y) : null;
                    return p ? containingSeqIn(seqIdxOf(saSide), p) : null;
                };
                out.push({
                    kind: "pdf",
                    side: saSide,
                    clickEl: (() => {
                        try {
                            return h.el;
                        } catch {
                            return undefined;
                        }
                    })(),
                    posAtPoint: (x, y) =>
                        "posAtPoint" in h
                            ? (h.posAtPoint?.(x, y) ?? null)
                            : null,
                    // 点击保留 containingSeqIn 兜底（兼容无 /TLXC 标记的原文 PDF）
                    seqAtPoint: (x, y) =>
                        seqDirect(x, y) ?? seqFallback(x, y),
                    // 悬停仅在文本层 span 内回退 containingSeqIn，防止页眉/页边距/插图误亮上一段
                    hoverSeqAtPoint: (x, y, t) =>
                        seqDirect(x, y) ??
                        (t?.closest?.(".textLayer span")
                            ? seqFallback(x, y)
                            : null),
                });
            }
        }
        return out;
    };

    const syncPanes = (): void => {
        const enabled = settingsStore.sentAlign();
        const want = new Map<SaSide, AlignPaneDesc>();
        for (const p of collectPanes()) want.set(paneSide(p), p);

        for (const side of ["en", "zh"] as const) {
            const p = want.get(side);
            const body = p?.bodyEl ?? null;
            if (!enabled || !p) {
                session.unmountSide(side);
                mounted.delete(side);
                mountedPdf.delete(side);
                continue;
            }
            if (body) {
                mountedPdf.delete(side);
                if (mounted.get(side) === body) continue;
                mounted.set(side, body);
                void session.mountSide(side, body, {
                    scroller: p.scroller,
                    kind: p.kind,
                    capture: p.capture,
                });
            } else {
                mounted.delete(side);
                if (p.clickEl != null && mountedPdf.get(side) === p.clickEl)
                    continue;
                mountedPdf.delete(side);
                session.unmountSide(side);
                session.mountPdfSide(side);
                if (p.clickEl && p.posAtPoint) {
                    session.mountPdfClickSource(
                        side,
                        p.clickEl,
                        p.posAtPoint,
                        p.seqAtPoint,
                    );
                    const hoverSeq = p.hoverSeqAtPoint ?? p.seqAtPoint;
                    if (hoverSeq) {
                        session.mountPdfHoverSource(
                            side,
                            p.clickEl,
                            hoverSeq,
                            p.posAtPoint,
                        );
                    }
                    mountedPdf.set(side, p.clickEl);
                }
            }
        }
    };

    if (cmd.reg.get("sent.gotoPeer")) cmd.reg.unregister("sent.gotoPeer");
    cmd.reg.register({
        id: "sent.gotoPeer",
        title: "menu.sent.gotoPeer",
        sec: "sent",
        bar: true,
        when: "sent.bead",
        run: (c) => {
            const bead = c["sent.bead"];
            const side: SaSide = c.hit.paneSide === "zh" ? "zh" : "en";
            if (typeof bead === "string" && bead)
                session.jumpToPeer(bead, side);
        },
    });

    createEffect(() => {
        settingsStore.sentAlign();
        syncPanes();
    });

    onCleanup(() => {
        unbindEsc();
        session.destroy();
        mounted.clear();
        mountedPdf.clear();
        cmd.reg.unregister("sent.gotoPeer");
        saCancelLand();
    });

    return { session, syncPanes };
}

export type AlignController = ReturnType<typeof createAlignController>;
