// @vitest-environment jsdom
// geomap v2 parsing, O(1) PDF formula/sentence Copy LaTeX, [data-ph] priority,
// legacy fallback fixes, and zero [[MATH_n]] / UI chrome leaks.

import { beforeEach, describe, expect, it, vi } from "vitest";
import {
    buildSentMapIndex,
    parseSentMap,
    type SentMapV1,
    type SentMapV2,
} from "../reader/pdf/pdfSentOverlay";
import {
    mathTexSync,
    pdfGeomapLatexForSelection,
    pdfSeqsForText,
    resolveGeomapMath,
    selectionEndPoints,
} from "../reader/cite/copyLatex";
import {
    cleanChunkElText,
    makeCmdCtx,
    registerCommands,
    Registry,
    type CmdCtx,
} from "../reader/cmd/commands";
import { unmaskPlainChunk } from "../reader/logic/cleanCopyText";
import { snapshotHit } from "../reader/cmd/hitContext";
import type { DualChunk } from "../api/client";

const V2_MAP: SentMapV2 = {
    v: 2,
    pdf_sha: { en: "sha-en", zh: "sha-zh" },
    dual_sha: "sha-dual",
    sents: [
        {
            s: 10,
            eo: [0, 26],
            zo: [0, 15],
            e: [[1, 1000, 1000, 4500, 1400]],
            z: [[1, 1000, 1050, 4500, 1450]],
        },
        {
            s: 10,
            eo: [27, 49],
            zo: [16, 26],
            e: [[1, 1000, 1500, 4500, 1900]],
            z: [[1, 1000, 1550, 4500, 1950]],
        },
        {
            s: 11,
            eo: [0, 27],
            zo: [0, 12],
            e: [[1, 1000, 2000, 4500, 2400]],
            z: [[2, 1000, 500, 4500, 900]],
        },
    ],
    maths: [
        {
            id: 7,
            s: 10,
            tok: "[[MATH_1]]",
            d: 0,
            t: "$\\alpha + \\beta$",
            e: [[1, 2000, 1050, 2600, 1350]],
            z: [[1, 1800, 1100, 2400, 1400]],
        },
        {
            id: 8,
            s: 11,
            tok: "[[DMATH_2]]",
            d: 1,
            t: "\\[E = mc^2\\]",
            e: [[1, 1500, 2500, 4000, 2900]],
            z: [[2, 1500, 1000, 4000, 1400]],
        },
    ],
};

const CHUNKS: DualChunk[] = [
    {
        seq: 10,
        en: "First part [[MATH_1]] end. Second [[CITE_1]] end.",
        zh: "第一部分 [[MATH_1]] 结束。第二句 [[CITE_1]] 结束。",
        ph: {
            "[[MATH_1]]": "$\\alpha + \\beta$",
            "[[CITE_1]]": "\\cite{smith2024}",
        },
    },
    {
        seq: 11,
        en: "Third sentence [[DMATH_2]].",
        zh: "第三句 [[DMATH_2]]。",
        ph: {
            "[[DMATH_2]]": "\\[E = mc^2\\]",
        },
    },
];

const chunkBySeq = (seq: number) => CHUNKS.find((c) => c.seq === seq);

beforeEach(() => {
    document.body.innerHTML = "";
});

describe("geomap v2 parsing & spatial hit testing", () => {
    it("parses both v: 1 beads and v: 2 sents + maths seamlessly", () => {
        const v1: SentMapV1 = {
            v: 1,
            beads: [{ s: 1, e: [[1, 0, 0, 100, 100]], z: [] }],
        };
        const p1 = parseSentMap(v1);
        expect(p1?.v).toBe(1);
        expect(p1?.beads).toHaveLength(1);
        expect(p1?.maths).toBeUndefined();

        const p2 = parseSentMap(V2_MAP);
        expect(p2?.v).toBe(2);
        expect(p2?.beads).toHaveLength(3);
        expect(p2?.sents).toHaveLength(3);
        expect(p2?.maths).toHaveLength(2);
        expect(p2?.dual_sha).toBe("sha-dual");
        expect(p2?.pdf_sha).toEqual({ en: "sha-en", zh: "sha-zh" });

        expect(parseSentMap(null)).toBeNull();
        expect(parseSentMap({ v: 2 })).toBeNull();
    });

    it("hitSentAt and hitMathAt hit EN/ZH rects independently with single-slice rect & displayOnly", () => {
        const idx = buildSentMapIndex(V2_MAP);
        expect(idx.hitSentAt("en", 1, 1500, 1200)).toMatchObject({
            id: 0,
            s: 10,
            eo: [0, 26],
        });
        expect(idx.hitSentAt("zh", 2, 1500, 700)).toMatchObject({
            id: 2,
            s: 11,
        });
        expect(idx.hitMathAt("en", 1, 2200, 1200)).toEqual({
            math: V2_MAP.maths[0],
            rect: [1, 2000, 1050, 2600, 1350],
        });
        expect(
            idx.hitMathAt("en", 1, 2200, 1200, { displayOnly: true }),
        ).toBeNull();
        expect(idx.hitMathAt("zh", 2, 2000, 1200)).toEqual({
            math: V2_MAP.maths[1],
            rect: [2, 1500, 1000, 4000, 1400],
        });
        // yGap = 0 rejects vertical miss even within old ±25 gap; xPad = 12 allows slight horizontal miss
        expect(idx.hitMathAt("en", 1, 2200, 1040)).toBeNull();
        expect(idx.hitMathAt("en", 1, 1990, 1200)?.math.id).toBe(7);
        expect(idx.hitMathAt("en", 1, 1985, 1200)).toBeNull();
        expect(idx.hitMathAt("en", 1, 500, 500)).toBeNull();
    });

    it("prefers pre-expanded m.t for s=-1 top-level equations and falls back to chunk.ph when absent", () => {
        const topMap: SentMapV2 = {
            v: 2,
            sents: [],
            maths: [
                {
                    id: 90,
                    s: -1,
                    tok: "[[DMATH_9]]",
                    d: 1,
                    t: "\\begin{equation}\\int_0^1 f(x)\\,dx\\end{equation}",
                    e: [[8, 1200, 3000, 8800, 3600]],
                    z: [[8, 1200, 3100, 8800, 3700]],
                },
                {
                    id: 91,
                    s: 10,
                    tok: "[[MATH_1]]",
                    d: 0,
                    e: [[1, 2000, 1050, 2600, 1350]],
                    z: [],
                },
            ],
        };
        const idx = buildSentMapIndex(topMap);
        expect(
            resolveGeomapMath(idx, chunkBySeq, "en", {
                page: 8,
                nx: 5000,
                ny: 3300,
            }),
        ).toMatchObject({
            tex: {
                tex: "\\begin{equation}\\int_0^1 f(x)\\,dx\\end{equation}",
                approx: false,
            },
            inline: false,
        });
        expect(
            pdfGeomapLatexForSelection(
                idx,
                chunkBySeq,
                "zh",
                { page: 8, nx: 2000, ny: 3300 },
                { page: 8, nx: 8000, ny: 3500 },
                "whole",
            ),
        ).toEqual({
            tex: "\\begin{equation}\\int_0^1 f(x)\\,dx\\end{equation}",
            approx: false,
            chunks: 1,
            seqs: [],
            mode: "sent",
        });
        // Legacy entry without m.t falls back to chunk.ph[tok]
        expect(
            resolveGeomapMath(idx, chunkBySeq, "en", {
                page: 1,
                nx: 2200,
                ny: 1200,
            })?.tex.tex,
        ).toBe("$\\alpha + \\beta$");
    });
});

describe("O(1) PDF formula & sentence Copy LaTeX", () => {
    it("resolveGeomapMath returns verbatim LaTeX and display/inline flag on EN & ZH", () => {
        const idx = buildSentMapIndex(V2_MAP);
        expect(
            resolveGeomapMath(idx, chunkBySeq, "en", {
                page: 1,
                nx: 2200,
                ny: 1200,
            }),
        ).toMatchObject({
            tex: { tex: "$\\alpha + \\beta$", approx: false },
            inline: true,
        });
        expect(
            resolveGeomapMath(idx, chunkBySeq, "zh", {
                page: 2,
                nx: 2000,
                ny: 1200,
            }),
        ).toMatchObject({
            tex: { tex: "\\[E = mc^2\\]", approx: false },
            inline: false,
        });
    });

    it("pdfGeomapLatexForSelection handles single formula (both modes), multi-sentence EN/ZH, backwards drag, and v1 fallback", () => {
        const idx = buildSentMapIndex(V2_MAP);

        // Single formula hit returns verbatim LaTeX even in "whole" mode
        expect(
            pdfGeomapLatexForSelection(
                idx,
                chunkBySeq,
                "zh",
                { page: 1, nx: 1900, ny: 1200 },
                { page: 1, nx: 2300, ny: 1300 },
                "whole",
            ),
        ).toEqual({
            tex: "$\\alpha + \\beta$",
            approx: false,
            chunks: 1,
            seqs: [10],
            mode: "sent",
        });

        // Two sentences in same chunk merge eo cleanly without duplicating whitespace
        const sameChunk = pdfGeomapLatexForSelection(
            idx,
            chunkBySeq,
            "en",
            { page: 1, nx: 1200, ny: 1200 },
            { page: 1, nx: 3000, ny: 1700 },
            "sent",
        );
        expect(sameChunk).toEqual({
            tex: "First part $\\alpha + \\beta$ end. Second \\cite{smith2024} end.",
            approx: false,
            chunks: 1,
            seqs: [10],
            mode: "sent",
        });

        // Cross-chunk backwards selection on ZH PDF reconstructs verbatim EN LaTeX
        const crossZh = pdfGeomapLatexForSelection(
            idx,
            chunkBySeq,
            "zh",
            { page: 2, nx: 1200, ny: 700 },
            { page: 1, nx: 1200, ny: 1700 },
            "sent",
        );
        expect(crossZh).toEqual({
            tex: "Second \\cite{smith2024} end.\n\nThird sentence \\[E = mc^2\\].",
            approx: false,
            chunks: 2,
            seqs: [10, 11],
            mode: "sent",
        });

        // whole mode returns null so caller uses backend /latex
        expect(
            pdfGeomapLatexForSelection(
                idx,
                chunkBySeq,
                "en",
                { page: 1, nx: 1200, ny: 1200 },
                { page: 1, nx: 3000, ny: 1700 },
                "whole",
            ),
        ).toBeNull();

        // v: 1 index returns null
        const v1Idx = buildSentMapIndex({
            v: 1,
            beads: V2_MAP.sents,
        });
        expect(
            pdfGeomapLatexForSelection(
                v1Idx,
                chunkBySeq,
                "en",
                { page: 1, nx: 1200, ny: 1200 },
                { page: 1, nx: 3000, ny: 1700 },
                "sent",
            ),
        ).toBeNull();
    });

    it("selectionEndPoints maps first/last non-empty client rects", () => {
        const range = document.createRange();
        const span = document.createElement("span");
        span.textContent = "hello";
        document.body.appendChild(span);
        range.selectNodeContents(span);
        Object.defineProperty(range, "getClientRects", {
            configurable: true,
            value: () => [
                {
                    left: 10,
                    top: 20,
                    right: 10,
                    bottom: 30,
                    width: 0,
                    height: 10,
                },
                {
                    left: 100,
                    top: 200,
                    right: 150,
                    bottom: 220,
                    width: 50,
                    height: 20,
                },
                {
                    left: 120,
                    top: 240,
                    right: 200,
                    bottom: 260,
                    width: 80,
                    height: 20,
                },
            ],
        });
        const pointFromClient = vi.fn((x: number, y: number) => ({
            page: 1,
            nx: x * 10,
            ny: y * 10,
        }));
        const { startPt, endPt } = selectionEndPoints(range, pointFromClient);
        expect(startPt).toEqual({ page: 1, nx: 1020, ny: 2100 });
        expect(endPt).toEqual({ page: 1, nx: 1980, ny: 2500 });
    });
});

describe("HTML [data-ph] priority & legacy pdfSeqsForText fixes", () => {
    it("mathTexSync prefers [data-ph] chunk.ph lookup before alttext/annotation", () => {
        document.body.innerHTML = `
          <section data-chunk="10">
            <span data-ph="[[MATH_1]]">
              <span class="katex" id="k">
                <math alttext="ALT_FALLBACK"><semantics>
                  <annotation encoding="application/x-tex">ANN_FALLBACK</annotation>
                </semantics></math>
              </span>
            </span>
          </section>`;
        const el = document.querySelector("#k")!;
        expect(
            mathTexSync(el, {
                phOf: (_phEl, key) =>
                    key === "[[MATH_1]]" ? "\\\\verbatim{x_1}" : undefined,
            }),
        ).toEqual({ tex: "\\\\verbatim{x_1}", approx: false });
        expect(mathTexSync(el)).toEqual({ tex: "ANN_FALLBACK", approx: false });
    });

    it("pdfSeqsForText falls back from empty c.zh to c.en and strips underscore placeholders", () => {
        const dual = {
            chunks: [
                {
                    seq: 3,
                    en: "We evaluate [[FOO_BAR_12]] the proposed sparse attention model carefully.",
                    zh: "   ",
                },
            ],
        };
        expect(
            pdfSeqsForText(
                dual,
                "evaluate the proposed sparse attention model",
                "zh",
            ),
        ).toEqual([3]);
    });
});

describe("zero [[MATH_n]] & UI chrome leaks in chunk copy", () => {
    it("cleanChunkElText strips badges, retx buttons, and doubled katex-mathml", () => {
        document.body.innerHTML = `
          <section class="chunk" data-chunk="10">
            <span class="chunk-badge">未译</span>
            <button class="chunk-retx">重译</button>
            <p>Value <span class="katex"><span class="katex-mathml"><math><annotation>x+1</annotation></math></span><span class="katex-html">x+1</span></span> end.</p>
          </section>`;
        const sec = document.querySelector("section")!;
        expect(cleanChunkElText(sec)?.replace(/\s+/g, " ")).toBe(
            "Value x+1 end.",
        );
    });

    it("sel.copyPair prefers deps.chunkText over noisy DOM textContent", async () => {
        document.body.innerHTML = `
          <div class="pane pane-html" data-side="translated">
            <div class="pane-html-body">
              <section class="chunk" data-chunk="10">
                <span class="chunk-badge">未译</span>
                <button class="chunk-retx">重译</button>
                <p>第一部分 [[MATH_1]]</p>
              </section>
            </div>
          </div>`;
        const sec = document.querySelector("section")!;
        const p = sec.querySelector("p")!;
        const sel = window.getSelection()!;
        const range = document.createRange();
        range.selectNodeContents(p);
        sel.removeAllRanges();
        sel.addRange(range);
        const copied: string[] = [];
        const reg = registerCommands(new Registry<CmdCtx>());
        const chunkText = (key: string, lang: "en" | "zh") => {
            if (key !== "10") return null;
            const row = CHUNKS[0]!;
            return unmaskPlainChunk(
                (lang === "en" ? row.en : row.zh) ?? "",
                row.ph,
            );
        };
        const hit = snapshotHit(p, sel, { chunkText });
        const ctx = makeCmdCtx(hit, {
            chunkText,
            writeText: (s) => {
                copied.push(s);
            },
        });
        await reg.run("sel.copyPair", ctx);
        expect(copied[0]).toBe(
            "First part $\\alpha + \\beta$ end. Second \\cite{smith2024} end.\n\n第一部分 $\\alpha + \\beta$ 结束。第二句 \\cite{smith2024} 结束。",
        );
        expect(copied[0]).not.toContain("[[MATH_1]]");
        expect(copied[0]).not.toContain("[[CITE_1]]");
        expect(copied[0]).not.toContain("重译");
    });
});
