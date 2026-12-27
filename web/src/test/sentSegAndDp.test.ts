// @vitest-environment jsdom
// 学术中英分句与单调 DP 锚点对位回归测试（PDF textLayer 抓取栈已由纯几何 sentmap 取代）。

import { describe, expect, it } from "vitest";
import { splitEn, splitZh, type SentSpan } from "../reader/align/sentSeg";
import { alignBeads, extractSentAnchors } from "../reader/align/sentAlignCore";

const texts = (t: string, spans: readonly SentSpan[]) =>
    spans.map(([s, e]) => t.slice(s, e));

describe("splitZh 学术分句增强", () => {
    it("不再无条件吞掉短英文词与句末数字后的 ASCII 句点", () => {
        const t1 = "我们广泛使用 AI. 下一句继续讨论。";
        expect(texts(t1, splitZh(t1))).toEqual([
            "我们广泛使用 AI. ",
            "下一句继续讨论。",
        ]);

        const t2 = "模型准确率达到 79.2. 下一句分析误差。";
        expect(texts(t2, splitZh(t2))).toEqual([
            "模型准确率达到 79.2. ",
            "下一句分析误差。",
        ]);

        const t3 = "详细数据见表 1. 下一句给出结论。";
        expect(texts(t3, splitZh(t3))).toEqual([
            "详细数据见表 1. ",
            "下一句给出结论。",
        ]);
    });

    it("保护小数/版本号、共享学术缩写词表、多点缩写与人名首字母", () => {
        const t1 =
            "误差为 3.14 且版本 v2.1 见 Figs. 1–2 与 Secs. 2–3。详见 Refs. [1,2] 和 Prop. 2。";
        expect(texts(t1, splitZh(t1))).toEqual([
            "误差为 3.14 且版本 v2.1 见 Figs. 1–2 与 Secs. 2–3。",
            "详见 Refs. [1,2] 和 Prop. 2。",
        ]);

        const t2 =
            "由 Prof. J. Smith 提出，耗时 approx. 5 秒，例如 e.g. BERT，即 i.e. 编码器，关于 w.r.t. 权重满足 i.i.d. 假设，又称 a.k.a. 基准，满足 s.t. 约束。完。";
        expect(texts(t2, splitZh(t2))).toEqual([
            "由 Prof. J. Smith 提出，耗时 approx. 5 秒，例如 e.g. BERT，即 i.e. 编码器，关于 w.r.t. 权重满足 i.i.d. 假设，又称 a.k.a. 基准，满足 s.t. 约束。",
            "完。",
        ]);
    });

    it("正确区分句中 ……、句末 …… 与 ASCII ...", () => {
        const mid = "方法覆盖文本、图像……等多种模态。下一句。";
        expect(texts(mid, splitZh(mid))).toEqual([
            "方法覆盖文本、图像……等多种模态。",
            "下一句。",
        ]);

        const endSp = "结果暂略…… 下一节展开讨论。";
        expect(texts(endSp, splitZh(endSp))).toEqual([
            "结果暂略…… ",
            "下一节展开讨论。",
        ]);

        const endQuote = "他说「到此为止……」然后离开。";
        expect(texts(endQuote, splitZh(endQuote))).toEqual([
            "他说「到此为止……」",
            "然后离开。",
        ]);

        const asciiDots = "序列包括 x_1, x_2, ... 等元素。下一句。";
        expect(texts(asciiDots, splitZh(asciiDots))).toEqual([
            "序列包括 x_1, x_2, ... 等元素。",
            "下一句。",
        ]);
    });

    it("句尾空白吸收覆盖 \\r、\\u00a0 与全角空格 \\u3000", () => {
        const t = "第一句。\r\u00a0\u3000第二句。";
        expect(texts(t, splitZh(t))).toEqual(["第一句。\r\u00a0\u3000", "第二句。"]);
    });

    it("单字母缩写仅合人名/连续首字母，不误并全大写缩略词（如 见附录 A. BERT）", () => {
        const t1 = "见附录 A. BERT 表现优于基线。";
        expect(texts(t1, splitZh(t1))).toEqual([
            "见附录 A. ",
            "BERT 表现优于基线。",
        ]);
        const t2 = "见 J. Smith 的分析。下一句。";
        expect(texts(t2, splitZh(t2))).toEqual([
            "见 J. Smith 的分析。",
            "下一句。",
        ]);
    });

    it("超长 10,000 字符词段在 < 20ms 内完成（无 O(N^2) 正则回溯）", () => {
        const longZh = `${"a".repeat(10000)}. 下一句。`;
        const t0 = performance.now();
        const spans = splitZh(longZh);
        const elapsed = performance.now() - t0;
        expect(spans).toHaveLength(2);
        expect(elapsed).toBeLessThan(20);
    });
});

describe("splitEn 学术分句增强", () => {
    it("不拆单字母人名首字母（J. Smith / A. B. C.），但不误并常见句首词", () => {
        const t1 = "J. Smith wrote this paper. Next sentence.";
        expect(texts(t1, splitEn(t1))).toEqual([
            "J. Smith wrote this paper. ",
            "Next sentence.",
        ]);

        const t2 = "Dr. A. B. C. wrote this. Next sentence.";
        expect(texts(t2, splitEn(t2))).toEqual([
            "Dr. A. B. C. wrote this. ",
            "Next sentence.",
        ]);

        const t3 = "See Appendix A. We prove the bound below.";
        expect(texts(t3, splitEn(t3))).toEqual([
            "See Appendix A. ",
            "We prove the bound below.",
        ]);
    });

    it("多点缩写：句内续接抑制切分，子句后接大写句首词允许切分", () => {
        const t1 = "We live in the U.S. We like it.";
        expect(texts(t1, splitEn(t1))).toEqual([
            "We live in the U.S. ",
            "We like it.",
        ]);

        const t2 = "The samples are i.i.d. The proof follows.";
        expect(texts(t2, splitEn(t2))).toEqual([
            "The samples are i.i.d. ",
            "The proof follows.",
        ]);

        const t3 =
            "In the U.S., samples are i.i.d. and bounded, e.g. ResNet-50, a.k.a. baseline. Next.";
        expect(texts(t3, splitEn(t3))).toEqual([
            "In the U.S., samples are i.i.d. and bounded, e.g. ResNet-50, a.k.a. baseline. ",
            "Next.",
        ]);
    });

    it("学术缩写与 [[...]] 占位符保持合句，非缩写不误并", () => {
        const t1 =
            "See Fig. [[REF_1]], Sec. [[REF_2]], and Eq. [[EQREF_3]] for details. Next.";
        expect(texts(t1, splitEn(t1))).toEqual([
            "See Fig. [[REF_1]], Sec. [[REF_2]], and Eq. [[EQREF_3]] for details. ",
            "Next.",
        ]);

        const t2 = "We evaluate Elo. [[CMD]] starts next.";
        expect(texts(t2, splitEn(t2))).toEqual([
            "We evaluate Elo. ",
            "[[CMD]] starts next.",
        ]);
    });

    it("闭括号/方括号句点后接数字开头的句子（3D / 2×）正确断句", () => {
        const t1 = "We follow (Liu et al., 2024a). 3D reconstruction improves.";
        expect(texts(t1, splitEn(t1))).toEqual([
            "We follow (Liu et al., 2024a). ",
            "3D reconstruction improves.",
        ]);

        const t2 = "We follow (Liu et al., 2024a). 2× speedups are observed.";
        expect(texts(t2, splitEn(t2))).toEqual([
            "We follow (Liu et al., 2024a). ",
            "2× speedups are observed.",
        ]);

        const t3 = "This follows from (1.2). 2× speedups appear.";
        expect(texts(t3, splitEn(t3))).toEqual([
            "This follows from (1.2). ",
            "2× speedups appear.",
        ]);

        const t4 = "See Eq. (1). 2× speedups appear.";
        expect(texts(t4, splitEn(t4))).toEqual([
            "See Eq. (1). ",
            "2× speedups appear.",
        ]);
    });

    it("回归：全大写缩略词、非编号缩写、no.、域名/文件名不误并；标签缩写按大小写与数字后缀判定", () => {
        const r1 = "We inspect the refs. BERT achieves 90%.";
        expect(texts(r1, splitEn(r1))).toEqual([
            "We inspect the refs. ",
            "BERT achieves 90%.",
        ]);

        const r2 = "We test vision, audio, etc. A new model emerges.";
        expect(texts(r2, splitEn(r2))).toEqual([
            "We test vision, audio, etc. ",
            "A new model emerges.",
        ]);

        const r2b = "We test vision, etc. and audio. Next.";
        expect(texts(r2b, splitEn(r2b))).toEqual([
            "We test vision, etc. and audio. ",
            "Next.",
        ]);

        const r3 = "The answer is no. I disagree.";
        expect(texts(r3, splitEn(r3))).toEqual([
            "The answer is no. ",
            "I disagree.",
        ]);

        const r4 = "Code is at github.com. BERT outperforms baselines.";
        expect(texts(r4, splitEn(r4))).toEqual([
            "Code is at github.com. ",
            "BERT outperforms baselines.",
        ]);

        const r5 = "Run train.py. Next step validates.";
        expect(texts(r5, splitEn(r5))).toEqual([
            "Run train.py. ",
            "Next step validates.",
        ]);

        // 标签类大写缩写 + 附录字母保留合句，小写 refs./app. 后接孤立大写字母不误并
        const r6 = "See App. A and Sec. B.1 for proofs. Next.";
        expect(texts(r6, splitEn(r6))).toEqual([
            "See App. A and Sec. B.1 for proofs. ",
            "Next.",
        ]);
        const r7 = "See app. A. Next.";
        expect(texts(r7, splitEn(r7))).toEqual(["See app. ", "A. ", "Next."]);
    });

    it("超长 10,000 字符词段在 < 20ms 内完成（无 O(N^2) 正则回溯）", () => {
        const longEn = `${"a".repeat(10000)}. Next sentence.`;
        const t0 = performance.now();
        const spans = splitEn(longEn);
        const elapsed = performance.now() - t0;
        expect(spans).toHaveLength(2);
        expect(elapsed).toBeLessThan(20);
    });
});

describe("extractSentAnchors 与单调 DP alignBeads", () => {
    it("跨语言锚点归一化：图/表/式/节/算法/附录 + 引用 + 年份 + 数字 + 公式占位", () => {
        const en = extractSentAnchors(
            "As shown in Fig. 2, Table 1, Eq. (3), Sec. 2.1, Alg. 4, and Appendix A, [1, 3-5] (Liu et al., 2024a) reach 79.2% with $x^2$ and [[MATH_1]].",
        );
        const zh = extractSentAnchors(
            "如图 2、表 1、公式（3）、第 2.1 节、算法 4 与附录 A 所示，[1, 3, 4, 5]（Liu 等，2024a）在 $x^2$ 与 [[MATH_1]] 上达到 79.2%。",
        );
        expect([...en.refs].sort()).toEqual([
            "alg:4",
            "app:a",
            "eq:3",
            "fig:2",
            "sec:2.1",
            "tab:1",
        ]);
        expect([...zh.refs].sort()).toEqual([...en.refs].sort());
        expect([...en.cites].sort()).toEqual([
            "c:1",
            "c:3",
            "c:4",
            "c:5",
            "y:2024a",
        ]);
        expect([...zh.cites].sort()).toEqual([...en.cites].sort());
        expect(en.nums.has("79.2%")).toBe(true);
        expect(zh.nums.has("79.2%")).toBe(true);
        expect(en.mathCount).toBe(2);
        expect(zh.mathCount).toBe(2);
    });

    it("mergePenalty 保证对称等长优先 1:1 而非 2:2；极端句数比不崩溃且全覆盖", () => {
        expect(alignBeads([10, 10], [10, 10], 1)).toEqual([
            { en0: 0, en1: 1, zh0: 0, zh1: 1 },
            { en0: 1, en1: 2, zh0: 1, zh1: 2 },
        ]);
        expect(alignBeads([5, 5, 5, 5, 5, 5], [25, 10], 1)).toEqual([
            { en0: 0, en1: 4, zh0: 0, zh1: 1 },
            { en0: 4, en1: 6, zh0: 1, zh1: 2 },
        ]);
        // m=6, n=1 超单次 MAXG=4 转移上限，仍完整覆盖 [0..6) ↔ [0..1)
        expect(alignBeads([5, 5, 5, 5, 5, 5], [30], 1)).toEqual([
            { en0: 0, en1: 6, zh0: 0, zh1: 1 },
        ]);
    });

    it("锚点加成纠正句长噪声下的误并，并能识别真实 2:2 语序互换", () => {
        const enSents = [
            "Fig. 1 shows the architecture.",
            "Table 2 reports accuracy of 79.2%.",
            "Eq. (3) defines the loss.",
        ];
        const zhSents = [
            "图 1 非常详细地展示了整体网络架构、所有模块连接方式以及跨层特征融合的具体实现细节。",
            "表 2 报告了 79.2% 的准确率。",
            "公式 (3) 定义了损失函数。",
        ];
        const beads = alignBeads(
            [26, 28, 20],
            [40, 14, 12],
            1,
            {
                enAnchors: enSents.map(extractSentAnchors),
                zhAnchors: zhSents.map(extractSentAnchors),
            },
        );
        expect(beads).toEqual([
            { en0: 0, en1: 1, zh0: 0, zh1: 1 },
            { en0: 1, en1: 2, zh0: 1, zh1: 2 },
            { en0: 2, en1: 3, zh0: 2, zh1: 3 },
        ]);

        // 真实 2:2 跨句倒装：长短与锚点双双交叉
        const swapEn = [
            "See Fig. 1.",
            "Table 2 lists all ablation results across five benchmarks.",
        ];
        const swapZh = [
            "表 2 详细列出了模型在五个基准测试集上的全部消融实验结果。",
            "详见图 1。",
        ];
        const swapBeads = alignBeads([10, 50], [50, 10], 1, {
            enAnchors: swapEn.map(extractSentAnchors),
            zhAnchors: swapZh.map(extractSentAnchors),
        });
        expect(swapBeads).toEqual([{ en0: 0, en1: 2, zh0: 0, zh1: 2 }]);
    });
});
