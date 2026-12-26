// state/alignController —— 句级对位控制器（Strict DAG 第 4 层，依赖 readerStore + navController + commandBus）。
// 收拢原 host/sentAlignHost + features/sentalign，直接向 SentAlignSession 喂入
// readerStore 已缓存的 SeqIndex（O(1) idxBySeq/colsByPage + O(log M) containingSeqIn）。

import { createEffect, onCleanup } from "solid-js";
import { settingsStore } from "../../stores/settings";
import { capturePos } from "../logic/sync";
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
import type { Pos } from "../logic/alignment";

interface AlignPaneDesc {
    kind: string;
    side: SaSide;
    bodyEl?: HTMLElement;
    scroller?: HTMLElement;
    capture?(): Pos;
    clickEl?: HTMLElement;
    posAtPoint?(x: number, y: number): Pos | null;
    seqAtPoint?(x: number, y: number): number | null;
}

export function createAlignController(
    store: ReaderStore,
    nav: NavController,
    cmd: CommandBus,
) {
    const seqIdxOf = (side: SaSide) =>
        side === "zh" ? store.seqIndexZh() : store.seqIndexEn();

    const deps: SentAlignDeps = {
        navBegin: () => nav.onNavBegin(),
        recordJump: (dst, pre, post) => {
            if (!pre || !post || nav.samePos(pre, post)) return;
            nav.navStacks[dst === "zh" ? "translated" : "original"].recordJump(
                pre,
                post,
                nav.nextNavPair(),
            );
        },
        mapPos: (pos, from) =>
            store.mapper()(pos, from === "zh" ? "translated" : "original"),
        pdfDest: (dst, pos) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            return h && "posDest" in h
                ? (h.posDest?.(pos) ?? Promise.resolve(null))
                : Promise.resolve(null);
        },
        pdfJump: (dst, dest) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            return Promise.resolve(
                h && "mirrorDest" in h ? (h.mirrorDest?.(dest) ?? null) : null,
            );
        },
        pdfFlash: (dst, pos) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            return h && "flashAtPos" in h ? h.flashAtPos?.(pos) : undefined;
        },
        seqPos: (seq, side) => seqPos(store.seqposMap(), seq, side),
        seqLands: (side) => seqLands(store.seqposMap(), side),
        seqIndex: (side) => seqIdxOf(side),
        seqOfChunk: (key) => store.seqOf().get(key) ?? null,
        chunkLen: (seq, side) => store.seqLenOf().get(seq)?.[side] ?? 0,
        pdfFlashSeq: (dst, seq, pos) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            if (h && "flashSeq" in h) return h.flashSeq?.(seq, pos);
            if (h && "flashAtPos" in h && pos) return h.flashAtPos?.(pos);
            return undefined;
        },
        pdfSeqLeaves: (dst, seq) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            return h && "seqLeaves" in h ? h.seqLeaves?.(seq) : undefined;
        },
        pdfFlashEls: (dst, els) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            if (h && "flashEls" in h) h.flashEls?.(els);
        },
        pdfHover: (dst, seq, pos, cls) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            if (h && "hoverSeq" in h) h.hoverSeq?.(seq, pos, cls);
        },
        pdfTintEls: (dst, els, cls) => {
            const h = store.handles()[dst === "zh" ? "translated" : "original"];
            if (h && "tintEls" in h) h.tintEls?.(els, cls);
        },
        anim: {
            press: (x, y) => saPress(x, y),
            land: (from, els) => saLand(from, els),
        },
    };

    const session = new SentAlignSession(deps);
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
                    seqAtPoint: (x, y) => {
                        if ("seqAtPoint" in h) {
                            const s = h.seqAtPoint?.(x, y);
                            if (s != null) return s;
                        }
                        const p =
                            "posAtPoint" in h ? h.posAtPoint?.(x, y) : null;
                        return p ? containingSeqIn(seqIdxOf(saSide), p) : null;
                    },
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
                    if (p.seqAtPoint) {
                        session.mountPdfHoverSource(
                            side,
                            p.clickEl,
                            p.seqAtPoint,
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
        session.destroy();
        mounted.clear();
        mountedPdf.clear();
        cmd.reg.unregister("sent.gotoPeer");
        saCancelLand();
    });

    return { session, syncPanes };
}

export type AlignController = ReturnType<typeof createAlignController>;
