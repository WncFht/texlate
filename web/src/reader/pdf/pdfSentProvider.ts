// pdfSentProvider —— 统一封装原生 tlxs.*（PdfDestIndex）与 sentmap.json（SentMapIndex）双源句级对位。
// 指针交互按原生优先、sentmap 回退；键盘游标按 sentmap 优先（保留句级 eo/zo 偏移）、当前页 tlxs.* 回退。

import type { DualChunk } from "../../api/client";
import { unmaskText } from "../cite/usagesIndex";
import type { Pos } from "../logic/alignment";
import { TLXS_SEQ_STRIDE, type PdfDestIndex } from "./pdfDestIndex";
import type {
    OverlaySide,
    PagePoint,
    SentBead,
    SentMapIndex,
    SentRect,
} from "./pdfSentOverlay";

export interface PdfSentProviderDeps {
    destIndexOf(side: OverlaySide): PdfDestIndex | undefined;
    sentmapIndex(): SentMapIndex | null;
}

export interface PdfSentHit {
    /** 跨后端唯一标识（如 "tlxs:5001" / "sentmap:3"），供悬停去重。 */
    readonly key: string;
    readonly id: number;
    readonly seq: number;
    readonly srcRects: readonly SentRect[];
    /** 对侧当前已就绪的同步矩形，仅供悬停伴显，不触发异步扫描。 */
    readonly peerRects: readonly SentRect[];
    /** true 表示跳转前需异步解析对侧目标（原生 tlxs.*）。 */
    readonly asyncPeer: boolean;
}

export type PdfSentClickLookup =
    | { readonly kind: "hit"; readonly hit: PdfSentHit }
    | { readonly kind: "whitespace" }
    | { readonly kind: "empty" }
    | { readonly kind: "fallback" };

export interface PdfSentPeerTarget {
    readonly srcRects: readonly SentRect[];
    readonly dstPos: Pos;
    readonly dstRects: readonly SentRect[];
    /** 跳转后按需补扫目标页（及跨页句下一页）并返回最新对侧行框。 */
    loadDstRects?(): Promise<readonly SentRect[]>;
}

export interface PdfSentCursorSource {
    readonly count: number;
    seqOf(idx: number): number;
    ownRectsOf(idx: number): readonly SentRect[];
    peerRectsOf(idx: number): readonly SentRect[];
    anchorPosOf(idx: number): Pos | null;
    textOf(idx: number): string;
    peerTextOf(idx: number): string;
}

export type PdfSentCursorMode =
    | {
          readonly kind: "doc";
          /** 索引实例不变时复用常驻游标，避免重建误清活跃高亮。 */
          readonly token: object;
          build(
              dualChunkOf?: (seq: number) => DualChunk | undefined,
          ): PdfSentCursorSource;
      }
    | {
          readonly kind: "page";
          load(
              page: number,
              dualChunkOf?: (seq: number) => DualChunk | undefined,
          ): PdfSentCursorSource | null | Promise<PdfSentCursorSource | null>;
      };

export interface PdfSentProvider {
    hitHover(side: OverlaySide, pt: PagePoint): PdfSentHit | null;
    lookupClick(
        side: OverlaySide,
        pt: PagePoint | null,
    ): PdfSentClickLookup | Promise<PdfSentClickLookup>;
    resolvePeer(
        side: OverlaySide,
        hit: PdfSentHit,
        pt: PagePoint | null,
    ): PdfSentPeerTarget | null | Promise<PdfSentPeerTarget | null>;
    cursorMode(side: OverlaySide): PdfSentCursorMode | null;
}

const peerOf = (side: OverlaySide): OverlaySide =>
    side === "en" ? "zh" : "en";

const clamp01 = (v: number): number => (v < 0 ? 0 : v > 1 ? 1 : v);

const firstRectPos = (rects: readonly SentRect[]): Pos | null => {
    const first = rects[0];
    if (!first) return null;
    return {
        page: first[0],
        fraction: clamp01(first[2] / 10000),
        x: clamp01(first[1] / 10000),
    };
};

const unmaskIfNeeded = (raw: string, chunk: DualChunk): string =>
    chunk.ph && raw.includes("[[") ? unmaskText(raw, chunk.ph) : raw.trim();

/** 从 SentBead 的 eo/zo 字符区间提取对应 chunk 文本，必要时展开 [[PH]] 占位符。 */
export function beadTextOf(
    bead: SentBead,
    overlaySide: OverlaySide,
    chunk: DualChunk | undefined,
): string {
    if (!chunk) return "";
    const raw = overlaySide === "en" ? chunk.en : chunk.zh;
    const span = overlaySide === "en" ? bead.eo : bead.zo;
    if (!raw || !span) return "";
    const start = Math.max(0, span[0]);
    const end = Math.min(raw.length, span[1]);
    if (end <= start) return "";
    return unmaskIfNeeded(raw.slice(start, end), chunk);
}

const chunkTextOf = (
    chunk: DualChunk | undefined,
    overlaySide: OverlaySide,
): string => {
    if (!chunk) return "";
    const raw = overlaySide === "en" ? chunk.en : chunk.zh;
    return raw ? unmaskIfNeeded(raw, chunk) : "";
};

export function createSentmapCursorSource(
    side: OverlaySide,
    index: SentMapIndex,
    dualChunkOf?: (seq: number) => DualChunk | undefined,
): PdfSentCursorSource {
    const peer = peerOf(side);
    // 仅收录本侧具有几何矩形的 bead，确保游标项与 .sa-overlay 一一对应
    const items: { beadId: number; bead: SentBead }[] = [];
    for (let beadId = 0; beadId < index.map.beads.length; beadId++) {
        if (index.rectsOf(side, beadId).length > 0) {
            items.push({ beadId, bead: index.map.beads[beadId]! });
        }
    }
    return {
        count: items.length,
        seqOf: (idx) => items[idx]!.bead.s,
        ownRectsOf: (idx) => index.rectsOf(side, items[idx]!.beadId),
        peerRectsOf: (idx) => index.rectsOf(peer, items[idx]!.beadId),
        anchorPosOf: (idx) => index.anchorPosOf(side, items[idx]!.beadId),
        textOf: (idx) => {
            const it = items[idx];
            return it && dualChunkOf
                ? beadTextOf(it.bead, side, dualChunkOf(it.bead.s))
                : "";
        },
        peerTextOf: (idx) => {
            const it = items[idx];
            return it && dualChunkOf
                ? beadTextOf(it.bead, peer, dualChunkOf(it.bead.s))
                : "";
        },
    };
}

export function createTlxsCursorSource(
    side: OverlaySide,
    destIndex: PdfDestIndex,
    ids: readonly number[],
    otherDestIndex?: () => PdfDestIndex | undefined,
    dualChunkOf?: (seq: number) => DualChunk | undefined,
): PdfSentCursorSource {
    const peer = peerOf(side);
    return {
        count: ids.length,
        seqOf: (idx) => Math.floor(ids[idx]! / TLXS_SEQ_STRIDE),
        ownRectsOf: (idx) => destIndex.tlxsRectsOf(ids[idx]!),
        peerRectsOf: (idx) => otherDestIndex?.()?.tlxsRectsOf(ids[idx]!) ?? [],
        anchorPosOf: (idx) => firstRectPos(destIndex.tlxsRectsOf(ids[idx]!)),
        textOf: (idx) =>
            chunkTextOf(
                dualChunkOf?.(Math.floor(ids[idx]! / TLXS_SEQ_STRIDE)),
                side,
            ),
        peerTextOf: (idx) =>
            chunkTextOf(
                dualChunkOf?.(Math.floor(ids[idx]! / TLXS_SEQ_STRIDE)),
                peer,
            ),
    };
}

export function createPdfSentProvider(
    deps: PdfSentProviderDeps,
): PdfSentProvider {
    const sentmapHitAt = (
        side: OverlaySide,
        pt: PagePoint,
    ): PdfSentHit | null => {
        const idx = deps.sentmapIndex();
        const hit = idx ? idx.hitAt(side, pt.page, pt.nx, pt.ny) : null;
        if (!hit || !idx) return null;
        return {
            key: `sentmap:${hit.beadId}`,
            id: hit.beadId,
            seq: hit.seq,
            srcRects: idx.rectsOf(side, hit.beadId),
            peerRects: idx.rectsOf(peerOf(side), hit.beadId),
            asyncPeer: false,
        };
    };

    const tlxsHitAt = (
        srcDestIdx: PdfDestIndex,
        dst: OverlaySide,
        pt: PagePoint,
    ): PdfSentHit | null => {
        const hit = srcDestIdx.hitTlxsAt(pt.page, pt.nx, pt.ny);
        if (!hit) return null;
        return {
            key: `tlxs:${hit.id}`,
            id: hit.id,
            seq: hit.seq,
            srcRects: srcDestIdx.tlxsRectsOf(hit.id),
            peerRects: deps.destIndexOf(dst)?.tlxsRectsOf(hit.id) ?? [],
            asyncPeer: true,
        };
    };

    const resolveSentmapPeer = (
        side: OverlaySide,
        beadId: number,
    ): PdfSentPeerTarget | null => {
        const idx = deps.sentmapIndex();
        if (!idx) return null;
        const dst = peerOf(side);
        const dstPos = idx.anchorPosOf(dst, beadId);
        if (!dstPos) return null;
        return {
            srcRects: idx.rectsOf(side, beadId),
            dstPos,
            dstRects: idx.rectsOf(dst, beadId),
        };
    };

    const trySyncTlxsLookup = (
        side: OverlaySide,
        srcDestIdx: PdfDestIndex,
        pt: PagePoint,
    ): PdfSentClickLookup | null => {
        const hit = tlxsHitAt(srcDestIdx, peerOf(side), pt);
        if (hit) return { kind: "hit", hit };
        // 原生 tlxs 页的空白处不回退 sentmap，避免错配旧框
        if (srcDestIdx.hasTlxsOnPage(pt.page)) return { kind: "whitespace" };
        return null;
    };

    const lookupSentmapOrFallback = (
        side: OverlaySide,
        pt: PagePoint | null,
    ): PdfSentClickLookup => {
        const idx = deps.sentmapIndex();
        if (!idx) return { kind: "fallback" };
        const hit = pt ? sentmapHitAt(side, pt) : null;
        return hit ? { kind: "hit", hit } : { kind: "empty" };
    };

    const hitHover = (side: OverlaySide, pt: PagePoint): PdfSentHit | null => {
        const srcDestIdx = deps.destIndexOf(side);
        if (srcDestIdx?.hasTlxsOnPage(pt.page)) {
            return tlxsHitAt(srcDestIdx, peerOf(side), pt);
        }
        return sentmapHitAt(side, pt);
    };

    const lookupClick = (
        side: OverlaySide,
        pt: PagePoint | null,
    ): PdfSentClickLookup | Promise<PdfSentClickLookup> => {
        const srcDestIdx = deps.destIndexOf(side);
        if (srcDestIdx && pt) {
            const sync = trySyncTlxsLookup(side, srcDestIdx, pt);
            if (sync) return sync;
            return (async () => {
                await srcDestIdx.ensureTlxsPage(pt.page);
                const liveIdx = deps.destIndexOf(side);
                if (!liveIdx) return lookupSentmapOrFallback(side, pt);
                return (
                    trySyncTlxsLookup(side, liveIdx, pt) ??
                    lookupSentmapOrFallback(side, pt)
                );
            })();
        }
        return lookupSentmapOrFallback(side, pt);
    };

    const resolvePeer = (
        side: OverlaySide,
        hit: PdfSentHit,
        pt: PagePoint | null,
    ): PdfSentPeerTarget | null | Promise<PdfSentPeerTarget | null> => {
        if (!hit.asyncPeer) return resolveSentmapPeer(side, hit.id);

        const dst = peerOf(side);
        const dstDestIdx = deps.destIndexOf(dst);
        const sentmapFallback = () => {
            const smHit = pt ? sentmapHitAt(side, pt) : null;
            return smHit ? resolveSentmapPeer(side, smHit.id) : null;
        };
        if (!dstDestIdx) return sentmapFallback();

        return (async () => {
            const dstDest = await dstDestIdx.resolveDest(`tlxs.${hit.id}`);
            const liveDstIdx = deps.destIndexOf(dst);
            if (!dstDest || !liveDstIdx) return sentmapFallback();
            return {
                srcRects: hit.srcRects,
                dstPos: {
                    page: dstDest.page,
                    fraction: dstDest.frac,
                    x: dstDest.fx ?? undefined,
                },
                dstRects: [],
                loadDstRects: async () => {
                    const scanIdx = deps.destIndexOf(dst);
                    if (!scanIdx) return [];
                    const tasks = [scanIdx.ensureTlxsPage(dstDest.page)];
                    // 跨页句常从当前页下半部延伸至下一页，并行预扫避免截断高亮
                    if (dstDest.frac > 0.65) {
                        tasks.push(scanIdx.ensureTlxsPage(dstDest.page + 1));
                    }
                    await Promise.all(tasks);
                    return deps.destIndexOf(dst)?.tlxsRectsOf(hit.id) ?? [];
                },
            };
        })();
    };

    const cursorMode = (side: OverlaySide): PdfSentCursorMode | null => {
        const idx = deps.sentmapIndex();
        if (idx) {
            return {
                kind: "doc",
                token: idx,
                build: (dualChunkOf) =>
                    createSentmapCursorSource(side, idx, dualChunkOf),
            };
        }
        const destIndex = deps.destIndexOf(side);
        if (!destIndex) return null;
        const dst = peerOf(side);
        return {
            kind: "page",
            load: (page, dualChunkOf) => {
                const ids = destIndex.tlxsIdsOnPage(page);
                if (ids.length > 0) {
                    return createTlxsCursorSource(
                        side,
                        destIndex,
                        ids,
                        () => deps.destIndexOf(dst),
                        dualChunkOf,
                    );
                }
                return destIndex.ensureTlxsPage(page).then(() => {
                    const loaded = destIndex.tlxsIdsOnPage(page);
                    if (!loaded.length) return null;
                    return createTlxsCursorSource(
                        side,
                        destIndex,
                        loaded,
                        () => deps.destIndexOf(dst),
                        dualChunkOf,
                    );
                });
            },
        };
    };

    return { hitHover, lookupClick, resolvePeer, cursorMode };
}
