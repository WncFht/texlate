// @vitest-environment jsdom
import { afterEach, expect, it } from "vitest";
import { topicLabel } from "../discover/topicLabels";

afterEach(() => localStorage.removeItem("texlate-lang"));

it("中文按 alphaXiv 的标签显示学科与研究方向，不改变筛选值", () => {
    localStorage.setItem("texlate-lang", "zh");
    const cs = { value: "Computer Science", label: "computer-science" };
    expect(topicLabel(cs)).toBe("计算机科学");
    expect(cs.value).toBe("Computer Science");
    for (const value of ["cs.LG", "stat.ML"]) {
        expect(topicLabel({ value, label: "machine-learning" })).toBe(
            "机器学习",
        );
    }
    expect(
        topicLabel({
            value: "cs.CV",
            label: "computer-vision-and-pattern-recognition",
        }),
    ).toBe("计算机视觉与模式识别");
    const vlm = "vision-language-models";
    expect(topicLabel({ value: vlm, label: vlm })).toBe("视觉语言模型");
});

it("英文展开标签并保留专业缩写和小写连接词", () => {
    localStorage.setItem("texlate-lang", "en");
    expect(
        topicLabel({ value: "cs.AI", label: "artificial-intelligence" }),
    ).toBe("Artificial Intelligence");
    expect(topicLabel({ value: "visual-qa", label: "visual-qa" })).toBe(
        "Visual QA",
    );
    expect(topicLabel({ value: "ml-systems", label: "ml-systems" })).toBe(
        "ML Systems",
    );
});

it("中文界面遇到新主题时显示可读英文，缺少标签时保留原始代码", () => {
    localStorage.setItem("texlate-lang", "zh");
    const label = "llms-and-vlms-for-cv";
    expect(topicLabel({ value: label, label })).toBe("LLMs and VLMs for CV");
    expect(topicLabel({ value: "cs.XY", label: " " })).toBe("cs.XY");
});
