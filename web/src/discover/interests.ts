// 仅用已加载的榜单和本地论文库匹配，阅读记录和分组名称不发送给上游。
import type {
    DiscoverPaper,
    LibraryResponse,
    TaskSnapshot,
} from "../api/client";
import { canonArxivKey } from "../arxivId";
import { currentLang, listJoin } from "../i18n";
import { cardId } from "./feed";

// 一个概念的中英文、缩写和话题 slug 只计算一次。宽泛方向须有第二个独立线索。
const broad = [
    ["Agents", "智能体", /\bagent(?:ic|s)?\b|智能体/],
    [
        "Reinforcement learning",
        "强化学习",
        /\b(?:rl|reinforcement learning)\b|强化学习/,
    ],
    ["Post-training", "后训练", /\bpost training\b|后训练/],
    [
        "KV cache",
        "KV 缓存",
        /\bkv (?:cache|transfer|compression|caching)\b|kv 缓存/,
    ],
    [
        "Vision-language models",
        "视觉语言模型",
        /\b(?:vlms?|vision language)\b|视觉语言模型/,
    ],
    ["Multimodal learning", "多模态", /\bmulti ?modal\b|多模态/],
] as const;
const specific = [
    [
        "Agent harnesses",
        "智能体框架",
        /\bagent(?:ic)? (?:harness(?:es)?|frameworks?)\b|智能体(?:运行)?框架/,
    ],
    [
        "Speculative decoding",
        "推测解码",
        /\bspeculative decoding\b|推测解码|投机解码/,
    ],
    [
        "Mixture of experts",
        "混合专家",
        /\b(?:moe|mixture of experts)\b|混合专家/,
    ],
    [
        "Recursive language models",
        "递归语言模型",
        /\b(?:rlms?|recursive language models?)\b|递归语言模型/,
    ],
    ["Diffusion models", "扩散模型", /\bdiffusion models?\b|扩散模型/],
    ["Video understanding", "视频理解", /\bvideo understanding\b|视频理解/],
    [
        "Visual token compression",
        "视觉令牌压缩",
        /\bvisual token (?:compression|pruning)\b|视觉令牌压缩/,
    ],
    ["Policy distillation", "策略蒸馏", /\bpolicy distillation\b|策略蒸馏/],
    ["Frame selection", "视频帧选择", /\bframe selection\b|视频帧选择/],
] as const;
const generic = new Set(
    "a an and are as at be by can for from how in into is of on or our that the their this to using use we what which with without new learning training model models deep large language data paper report technical study results analysis method methods approach framework system performance evaluation computer science machine artificial intelligence agent agents agentic rl reinforcement post vision reasoning task tasks open weight weights fine tuning real world long term time test future challenges scientific state art only fixed reduce trade off via both while more other such show based across low high these those then when where there do does did not was were will would may should could has have had than also".split(
        " ",
    ),
);

function signals(fields: string[], zh: boolean, conceptsOnly = false) {
    const lines = fields.map((s) => s.toLowerCase().replace(/[-_–—]+/g, " "));
    const text = lines.join("\n");
    const labels = new Set<string>();
    for (const [en, cn, rx] of specific)
        if (rx.test(text)) labels.add(zh ? cn : en);
    // 直接由论文用语形成短语，例如 solar forecasting。不要跨越标题、标签或标点拼词。
    if (!conceptsOnly)
        for (const line of lines) {
            for (const phrase of line.split(/[^a-z ]+/)) {
                const words = phrase.trim().split(/\s+/);
                for (let i = 1; i < words.length; i++) {
                    const a = words[i - 1],
                        b = words[i];
                    if (
                        a.length > 2 &&
                        b.length > 2 &&
                        !generic.has(a) &&
                        !generic.has(b)
                    )
                        labels.add(a + " " + b);
                }
            }
            for (const phrase of line.split(
                /[^\u4e00-\u9fff]+|基于|用于|研究|方法|分析|[的与和在对中]/,
            )) {
                if (
                    phrase.length >= 4 &&
                    phrase.length <= 12 &&
                    !broad.some(([, cn]) => cn === phrase)
                )
                    labels.add(phrase);
            }
        }
    const directions = new Set<string>();
    for (const [en, cn, rx] of broad)
        if (rx.test(text)) directions.add(zh ? cn : en);
    return { labels, directions };
}

/** 手工分组优先，未分组时只参考最近读过的三篇不同论文。其余按上游顺序保留。 */
export function recommendations(
    papers: DiscoverPaper[],
    tasks: TaskSnapshot[],
    library: LibraryResponse,
    catalog: ReadonlyMap<string, unknown>,
): { paper: DiscoverPaper; reason: string }[] {
    const zh = currentLang() === "zh";
    const groups = new Map(library.groups.map((g) => [g.id, g.name]));
    const seen = new Set(
        tasks.map((t) => canonArxivKey(t.arxiv_id)).filter(Boolean),
    );
    const works = new Set<string>();
    const profiles = [];
    let recent = 0;
    for (const task of [...tasks].sort(
        (a, b) => (b.last_read_at ?? 0) - (a.last_read_at ?? 0),
    )) {
        const item = library.papers[task.task_id];
        const key = canonArxivKey(task.arxiv_id) || task.task_id;
        if (!item || works.has(key)) continue;
        const group = groups.get(item.group_id ?? "");
        if (!group && (!task.last_read_at || recent >= 3)) continue;
        works.add(key);
        if (!group) recent++;
        const main = signals(
            [group ?? "", task.title ?? "", ...item.keywords],
            zh,
        );
        // 摘要和小节的普通短语容易偶合，只补充能明确识别的研究概念。
        const abstract = signals(
            [
                item.abstract_original,
                item.abstract,
                ...item.sections.flatMap((s) => [s.original, s.title]),
            ],
            zh,
            true,
        );
        profiles.push({
            group,
            labels: new Set([...main.labels, ...abstract.labels]),
            directions: new Set([...main.directions, ...abstract.directions]),
        });
    }
    if (!profiles.length) return [];
    profiles.sort((a, b) => Number(!!b.group) - Number(!!a.group));
    const hits = [];
    for (const paper of papers) {
        const id = canonArxivKey(cardId(paper)) || paper.id;
        if (id && seen.has(id)) continue;
        if (id) seen.add(id);
        const topics = (paper.topics ?? []).filter(
            (t) => !t.includes(".") && catalog.has(t),
        );
        const heading = signals([paper.title ?? "", ...topics], zh);
        const description = signals(
            [paper.feed_description ?? "", paper.abstract ?? ""],
            zh,
        );
        const primary = [...heading.labels];
        const body = [...description.labels];
        for (const source of profiles) {
            const hit = primary.find((s) => source.labels.has(s));
            const directions = [...heading.directions].filter((s) =>
                source.directions.has(s),
            );
            if (directions.length) {
                for (const d of description.directions)
                    if (source.directions.has(d) && !directions.includes(d))
                        directions.push(d);
            }
            // 标题中的具体短语最优。普通方向至少要两项重合，且有一项来自标题或细分标签。
            const exact =
                hit ??
                (directions.length < 2
                    ? body.find((s) => source.labels.has(s))
                    : undefined);
            if (!exact && directions.length < 2) continue;
            const terms = exact ? [exact] : directions;
            const prefix = source.group
                ? zh
                    ? `与「${source.group}」相关`
                    : `Related to “${source.group}”`
                : zh
                  ? "最近阅读"
                  : "Recent reading";
            hits.push({
                paper,
                reason:
                    prefix +
                    " · " +
                    listJoin(terms.slice(0, 2), "comma", zh ? "zh" : "en"),
                grouped: !!source.group,
            });
            break;
        }
    }
    return hits
        .sort((a, b) => Number(b.grouped) - Number(a.grouped))
        .map(({ paper, reason }) => ({ paper, reason }));
}
