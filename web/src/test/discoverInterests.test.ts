import { afterEach, describe, expect, it, vi } from "vitest";
import type {
    DiscoverPaper,
    LibraryPaper,
    LibraryResponse,
} from "../api/client";
import { recommendations as matchInterests } from "../discover/interests";
import { snap } from "./fakes";

const topics = new Map(
    ["agents", "agentic-frameworks", "solar-forecasting"].map((v) => [v, v]),
);
const recommendations = (
    papers: DiscoverPaper[],
    tasks: Parameters<typeof matchInterests>[1],
    library: LibraryResponse,
) => matchInterests(papers, tasks, library, topics);
const recent = snap("report", {
    arxiv_id: "2412.00112v2",
    title: "Foundation Models: Technical Report",
    last_read_at: 5,
});
const report: LibraryPaper = {
    group_id: null,
    keywords: ["智能体", "强化学习", "混合专家模型"],
    summary: "",
    abstract: "",
    abstract_original:
        "We test agent harnesses and reinforcement learning (RL) for multi-step workflows on open-weight models.",
    sections: [
        {
            title: "双向 KV 传输",
            original: "Bidirectional KV transfer.",
            level: 4,
            seq: 35,
        },
    ],
    enriched: false,
    suggestion: null,
};
const library: LibraryResponse = { groups: [], papers: { report } };
const harness: DiscoverPaper = {
    canonical_id: "2412.00113v1",
    title: "The Harness: One Agent Harness for Anything that Acts",
    topics: ["agents", "agentic-frameworks", "cs.AI"],
};
const kv: DiscoverPaper = {
    canonical_id: "2412.00114v1",
    title: "Same Text, Different Cache: Characterizing KV Cache Interventions in LLM Agents",
    topics: ["Computer Science", "cs.CL"],
};

afterEach(() => vi.unstubAllGlobals());

describe("发现页本地兴趣匹配", () => {
    it("按真实榜单的短语和独立概念推荐，不因大类、缩写或两条摘要泛词相同误推", () => {
        vi.stubGlobal("navigator", { language: "zh-CN" });
        const got = recommendations(
            [
                {
                    canonical_id: "2412.00115v1",
                    title: "CAPO: Real-World Reinforcement Learning for VLA",
                    topics: ["cs.RO"],
                    abstract:
                        "Human-in-the-Loop Reinforcement Learning (HiL-RL)",
                },
                harness,
                kv,
                {
                    canonical_id: "2412.00116v1",
                    title: "Learning to Orchestrate ISAC Robots",
                    topics: ["cs.NI"],
                    abstract:
                        "A reinforcement learning agent for smart factories.",
                },
                {
                    title: "Continuous Relaxation of Trimmed Loss",
                    abstract: "Fine-tuning open-weight models.",
                },
                {
                    title: "Technical Report",
                    topics: ["Computer Science", "cs.LG"],
                },
            ],
            [recent],
            library,
        );
        expect(got.map((r) => r.paper)).toEqual([harness, kv]);
        expect(got[0].reason).toContain("智能体框架");
        expect(got[1].reason).toContain("KV");
    });
    it("已分组的具体短语优先，支持近期榜单的主题和短摘要", () => {
        vi.stubGlobal("navigator", { language: "en-US" });
        const grouped = snap("sun", {
            title: "Solar Forecasting from Satellite Images",
        });
        const other: DiscoverPaper = {
            title: "Future Trends",
            abstract: "We introduce solar forecasting for power grids.",
        };
        const slug: DiscoverPaper = { topics: ["solar-forecasting"] };
        const got = recommendations([harness, slug, other], [recent, grouped], {
            groups: [{ id: "g", name: "Energy" }],
            papers: {
                report,
                sun: {
                    ...report,
                    abstract_original: "",
                    sections: [],
                    keywords: [],
                    group_id: "g",
                },
            },
        });
        expect(got.map((r) => r.paper)).toEqual([slug, other, harness]);
        expect(got[0].reason).toContain("Energy");
        expect(got[2].reason).toContain("Agent harnesses");
    });
    it("两篇摘要里相同的一般短语不触发推荐", () => {
        const source = {
            ...report,
            abstract_original: "We compare several alternative methods.",
            sections: [
                {
                    title: "",
                    original: "Comparing recent benchmarks",
                    seq: 1,
                    level: 2,
                },
            ],
        };
        expect(
            recommendations(
                [
                    {
                        abstract:
                            "They compare several alternative procedures on recent benchmarks.",
                    },
                ],
                [recent],
                { groups: [], papers: { report: source } },
            ),
        ).toEqual([]);
    });
    it("交叉投稿的其他学科标签不参与兴趣匹配", () => {
        const source = snap("report", {
            last_read_at: 3,
            title: "Electrical engineering",
        });
        expect(
            recommendations(
                [
                    {
                        topics: [
                            "Electrical Engineering and Systems Science",
                            "cs.AI",
                        ],
                    },
                ],
                [source],
                library,
            ),
        ).toEqual([]);
    });
    it("没有阅读、手动归组或有效交集时只显示原榜，不补默认推荐", () => {
        expect(recommendations([harness], [], library)).toEqual([]);
        expect(recommendations([harness], [snap("report")], library)).toEqual(
            [],
        );
        expect(
            recommendations(
                [{ topics: ["hep-th"], title: "Physics" }],
                [recent],
                library,
            ),
        ).toEqual([]);
    });
    it("已入库的论文和重复候选按 arXiv 论文去版本，最近只参考三篇不同论文", () => {
        const duplicate = { ...harness, canonical_id: "2412.00113v2" };
        const known = { ...kv, universal_paper_id: "2412.00112" };
        const tasks = [
            recent,
            snap("copy", { arxiv_id: "2412.00112v1", last_read_at: 4 }),
            ...["x", "y", "z"].map((id, i) =>
                snap(id, { last_read_at: 3 - i }),
            ),
        ];
        const entry = {
            ...report,
            abstract_original: "",
            sections: [],
            keywords: [],
        };
        const got = recommendations(
            [
                known,
                harness,
                duplicate,
                { title: "Solar forecasting" },
                { title: "恒星测光研究" },
            ],
            tasks,
            {
                groups: [],
                papers: {
                    report,
                    copy: report,
                    x: entry,
                    y: { ...entry, keywords: ["恒星测光"] },
                    z: { ...entry, keywords: ["solar forecasting"] },
                },
            },
        );
        expect(got.map((r) => r.paper.title)).toEqual([
            harness.title,
            "恒星测光研究",
        ]);
    });
});
