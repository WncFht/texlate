// cleanCopyText —— PDF 纯文本复制清洗与占位符展开纯函数单元测试。

import { describe, expect, it } from "vitest";
import {
    cleanPdfCopyText,
    unmaskPlainChunk,
} from "../reader/logic/cleanCopyText";

describe("cleanPdfCopyText", () => {
    it("handles empty input, NUL stripping, and CRLF normalization", () => {
        expect(cleanPdfCopyText("")).toBe("");
        expect(cleanPdfCopyText("a\0b\r\nc\rd")).toBe("ab c d");
    });

    it("joins English hyphenated line wraps without merging normal wraps", () => {
        expect(cleanPdfCopyText("architec-\nture")).toBe("architecture");
        expect(cleanPdfCopyText("state-of-the-art\nmodel")).toBe(
            "state-of-the-art model",
        );
        expect(cleanPdfCopyText("trans- \n former\nnetwork")).toBe(
            "transformer network",
        );
    });

    it("joins CJK line wraps and iteratively collapses spurious CJK spaces", () => {
        expect(cleanPdfCopyText("深\n度\n学\n习")).toBe("深度学习");
        expect(cleanPdfCopyText("深度 学习 模型")).toBe("深度学习模型");
        expect(cleanPdfCopyText("深 度 学 习")).toBe("深度学习");
        expect(cleanPdfCopyText("实验 结果 。")).toBe("实验结果。");
        expect(cleanPdfCopyText("（ 测试 ）， 然后\n继续 。")).toBe(
            "（测试），然后继续。",
        );
    });

    it("preserves ASCII word spacing, math spacing, and smart-quoted prose", () => {
        expect(cleanPdfCopyText("deep learning model")).toBe(
            "deep learning model",
        );
        expect(cleanPdfCopyText("当 x = 1 时，计算 a + b 的值。")).toBe(
            "当 x = 1 时，计算 a + b 的值。",
        );
        expect(cleanPdfCopyText("使用 Transformer 模型\n进行训练。")).toBe(
            "使用 Transformer 模型进行训练。",
        );
        expect(cleanPdfCopyText("使用 Transformer\n模型进行训练。")).toBe(
            "使用 Transformer 模型进行训练。",
        );
        expect(cleanPdfCopyText("He said “foo” “bar” — ok")).toBe(
            "He said “foo” “bar” — ok",
        );
    });

    it("preserves paragraph breaks while cleaning inside each paragraph", () => {
        expect(
            cleanPdfCopyText(
                "First para-\ngraph line.\n\n第二 段 测试\n内容 。\n   \nThird\nline.",
            ),
        ).toBe("First paragraph line.\n\n第二段测试内容。\n\nThird line.");
    });
});

describe("unmaskPlainChunk", () => {
    it("expands [[PH_n]] recursively and cleans [[SL]] / [[PL]] markers", () => {
        const ph = {
            "[[MATH_1]]": "$x + y$",
            "[[CITE_2]]": "\\cite{vaswani2017}",
            "[[CMD_3]]": "\\textbf{[[MATH_1]]}",
        };
        expect(
            unmaskPlainChunk(
                "We use [[CITE_2]] with [[MATH_1]][[SL]]and [[CMD_3]].[[PL]]Next para.",
                ph,
            ),
        ).toBe(
            "We use \\cite{vaswani2017} with $x + y$\nand \\textbf{$x + y$}.\n\nNext para.",
        );
    });

    it("drops unresolved placeholders without leaking literals or double spaces", () => {
        expect(unmaskPlainChunk("Value [[MATH_1]] is [[FOO_BAR_2]].", {})).toBe(
            "Value is.",
        );
        expect(unmaskPlainChunk("Start [[UNKNOWN_9]] end")).toBe("Start end");
        expect(
            unmaskPlainChunk("Keep [[CITE_1]]", {
                "[[CITE_1]]": "[1]",
            }),
        ).toBe("Keep [1]");
    });
});
