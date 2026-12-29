import { describe, expect, it } from "vitest";
import type { DualChunk } from "../api/client";
import { searchBilingualChunks } from "../reader/logic/bilingualSearch";

const mkChunk = (
    seq: number,
    en: string,
    zh: string,
    extra?: Partial<DualChunk>,
): DualChunk => ({
    seq,
    en,
    zh,
    status: "ok",
    ...extra,
});

describe("searchBilingualChunks", () => {
    it("EN query matches EN chunk and resolves ZH page when reading translated side", () => {
        const chunks = [
            mkChunk(0, "Introduction to optimization.", "优化方法简介。"),
            mkChunk(
                4,
                "We apply Nesterov momentum to accelerate convergence.",
                "我们使用涅斯捷罗夫动量来加速收敛。",
            ),
        ];
        const seqpos = {
            "4": {
                o: { page: 2, fraction: 0.4 },
                t: { page: 3, fraction: 0.25 },
            },
        };

        const hits = searchBilingualChunks(chunks, "nesterov", {
            seqpos,
            activeSide: "translated",
        });

        expect(hits).toHaveLength(1);
        expect(hits[0]).toMatchObject({
            seq: 4,
            side: "en",
            page: 3,
        });
        expect(
            hits[0]!.snippet
                .slice(hits[0]!.matchStart, hits[0]!.matchEnd)
                .toLowerCase(),
        ).toBe("nesterov");
    });

    it("ZH query matches ZH chunk across both views and maps page via seqpos", () => {
        const chunks = [
            mkChunk(
                2,
                "Reinforcement learning balances exploration.",
                "强化学习在探索与利用之间取得平衡。",
            ),
        ];
        const seqpos = {
            "2": {
                o: { page: 1, fraction: 0.5 },
                t: { page: 2, fraction: 0.1 },
            },
        };

        const hitsZh = searchBilingualChunks(chunks, "强化学习", {
            seqpos,
            activeSide: "translated",
        });
        expect(hitsZh).toHaveLength(1);
        expect(hitsZh[0]).toMatchObject({ seq: 2, side: "zh", page: 2 });
        expect(
            hitsZh[0]!.snippet.slice(
                hitsZh[0]!.matchStart,
                hitsZh[0]!.matchEnd,
            ),
        ).toBe("强化学习");

        const hitsEn = searchBilingualChunks(chunks, "强化学习", {
            seqpos,
            activeSide: "original",
        });
        expect(hitsEn).toHaveLength(1);
        expect(hitsEn[0]).toMatchObject({ seq: 2, side: "zh", page: 1 });
    });

    it("tolerates hyphenation, line wraps, and CJK whitespace", () => {
        const chunks = [
            mkChunk(
                1,
                "Convex optimi-\nzation with Nesterov\n  acceleration.",
                "凸 优\n化 与 强 化\n学 习 算法，使用 Nesterov 加速。",
            ),
        ];

        const optHits = searchBilingualChunks(chunks, "optimization");
        expect(optHits).toHaveLength(1);
        expect(optHits[0]!.side).toBe("en");
        expect(
            optHits[0]!.snippet.slice(
                optHits[0]!.matchStart,
                optHits[0]!.matchEnd,
            ),
        ).toContain("optimi");

        const accHits = searchBilingualChunks(chunks, "nesterov acceleration");
        expect(accHits).toHaveLength(1);
        expect(
            accHits[0]!.snippet
                .slice(accHits[0]!.matchStart, accHits[0]!.matchEnd)
                .toLowerCase(),
        ).toBe("nesterov acceleration");

        const cjkHits = searchBilingualChunks(chunks, "强化学习");
        expect(cjkHits).toHaveLength(1);
        expect(cjkHits[0]!.side).toBe("zh");
        expect(
            cjkHits[0]!.snippet
                .slice(cjkHits[0]!.matchStart, cjkHits[0]!.matchEnd)
                .replace(/\s+/g, ""),
        ).toBe("强化学习");

        const mixedHits = searchBilingualChunks(chunks, "使用Nesterov加速");
        expect(mixedHits).toHaveLength(1);
        expect(mixedHits[0]!.side).toBe("zh");
    });

    it("unmasks placeholders and strips [[SL]]/[[PL]] markers before matching", () => {
        const chunks = [
            mkChunk(
                3,
                "[[CMD_1]][[SL]]gradient descent",
                "[[CMD_1]][[PL]]梯度下降",
                { ph: { "[[CMD_1]]": "\\textbf{Stochastic}" } },
            ),
        ];
        const hits = searchBilingualChunks(chunks, "stochastic gradient");
        expect(hits).toHaveLength(1);
        expect(hits[0]!.snippet).not.toContain("[[");
        expect(
            hits[0]!.snippet
                .slice(hits[0]!.matchStart, hits[0]!.matchEnd)
                .toLowerCase(),
        ).toBe("stochastic gradient");
    });

    it("orders matches by seq and prefers activeSide when both sides match", () => {
        const chunks = [
            mkChunk(5, "Transformer block", "Transformer 模块"),
            mkChunk(1, "Transformer layer", "Transformer 层"),
        ];
        const hitsZh = searchBilingualChunks(chunks, "transformer", {
            activeSide: "translated",
        });
        expect(hitsZh.map((h) => [h.seq, h.side])).toEqual([
            [1, "zh"],
            [5, "zh"],
        ]);

        const hitsEn = searchBilingualChunks(chunks, "transformer", {
            activeSide: "original",
        });
        expect(hitsEn.map((h) => [h.seq, h.side])).toEqual([
            [1, "en"],
            [5, "en"],
        ]);
    });

    it("returns empty array for empty query, missing chunks, or no matches", () => {
        const chunks = [mkChunk(0, "Alpha", "甲")];
        expect(searchBilingualChunks(null, "alpha")).toEqual([]);
        expect(searchBilingualChunks([], "alpha")).toEqual([]);
        expect(searchBilingualChunks(chunks, "")).toEqual([]);
        expect(searchBilingualChunks(chunks, "   \n ")).toEqual([]);
        expect(searchBilingualChunks(chunks, "nonexistent")).toEqual([]);
    });

    it("skips duplicate fallback zh text when identical to en", () => {
        const chunks = [
            mkChunk(0, "Fallback paragraph", "Fallback paragraph", {
                status: "fallback_orig",
            }),
        ];
        const hits = searchBilingualChunks(chunks, "fallback", {
            activeSide: "translated",
        });
        expect(hits).toHaveLength(1);
        expect(hits[0]!.side).toBe("en");
    });
});
