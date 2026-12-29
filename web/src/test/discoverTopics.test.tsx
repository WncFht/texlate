// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { render } from "solid-js/web";
import { api, type DiscoverCategory } from "../api/client";
import { readFeedCache } from "../discover/feed";
import TopicPicker, { setSelectedTopics } from "../discover/TopicPicker";
import { t } from "../i18n";
import Discover from "../pages/Discover";

const catalog: DiscoverCategory[] = [
    {
        label: "computer-science",
        value: "Computer Science",
        subcategories: [
            {
                label: "computer-vision-and-pattern-recognition",
                value: "cs.CV",
            },
            { label: "computation-and-language", value: "cs.CL" },
            { label: "machine-learning", value: "stat.ML" },
        ],
        custom_categories: [
            {
                label: "vision-language-models",
                value: "vision-language-models",
            },
        ],
    },
];

afterEach(() => {
    vi.restoreAllMocks();
    setSelectedTopics([]);
    localStorage.clear();
    sessionStorage.clear();
});

const btn = (q: string) => document.querySelector<HTMLButtonElement>(q)!;

it("默认沿用全学科榜单，CS / AI 快捷筛选与细分方向互斥，清除后恢复原榜", async () => {
    vi.spyOn(api, "discoverTopics").mockResolvedValue(catalog);
    vi.spyOn(api, "library").mockResolvedValue({ groups: [], papers: {} });
    const requests: string[][] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = new URL(String(input), "http://localhost");
        const topics = url.searchParams.getAll("topic");
        requests.push(topics);
        const title = topics.join(" + ") || "Physics";
        return Response.json({ papers: [{ id: "paper", title }] });
    });
    const shortcut = (label: string) =>
        [
            ...document.querySelectorAll<HTMLButtonElement>(
                ".topic-shortcuts button",
            ),
        ].find((b) => b.textContent === label)!;
    const active = () =>
        btn('.topic-shortcuts [aria-pressed="true"]').textContent;
    const dispose = render(() => <Discover />, document.body);
    try {
        await vi.waitFor(() =>
            expect(readFeedCache("Hot|7 Days")?.[0].title).toBe("Physics"),
        );
        expect(active()).toBe(t.topics.scope);
        shortcut(t.topics.csAi).click();
        expect(active()).toBe(t.topics.csAi);
        expect(document.querySelector(".selected-topics")).toBeNull();
        await vi.waitFor(() =>
            expect(document.querySelector(".ax-card")?.textContent).toContain(
                "Computer Science + stat.ML",
            ),
        );
        btn(".topics-open").click();
        expect(
            document.querySelector(".topic-option input:checked"),
        ).toBeNull();
        btn(".topics-modal .btn-primary").click();
        expect(active()).toBe(t.topics.csAi);

        shortcut("LLM / NLP").click();
        expect(active()).toBe("LLM / NLP");
        shortcut(t.topics.scope).click();
        expect(active()).toBe(t.topics.scope);
        expect(document.querySelector(".ax-card")?.textContent).toContain(
            "Physics",
        );
        expect(requests).toEqual([
            [],
            ["Computer Science", "stat.ML"],
            ["cs.CL"],
            [],
        ]);
        await vi.waitFor(() =>
            expect(
                document.querySelector(".ax-grid")?.getAttribute("aria-busy"),
            ).toBe("false"),
        );
    } finally {
        dispose();
    }
});

it("按缩写搜索，选中多个方向并固定常用方向，取消不覆盖上次选择", () => {
    const onPick = vi.fn((keys: string[]) => {
        setSelectedTopics(keys);
    });
    const dispose = render(
        () => (
            <TopicPicker
                categories={catalog}
                onPick={onPick}
                personalized={false}
                canPersonalize={false}
                failed={false}
                onPersonal={vi.fn()}
                retry={vi.fn()}
            />
        ),
        document.body,
    );
    const find = (term: string) => {
        const input = document.querySelector<HTMLInputElement>(
            ".topic-search input",
        )!;
        input.value = term;
        input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    try {
        btn(".topics-open").click();
        find("llm");
        expect(document.querySelectorAll(".topic-option")).toHaveLength(1);
        btn(".topic-option input").click();
        find("cs.CV");
        btn(".topic-option input").click();
        btn(".topic-option .icon-action").click();
        btn(".topics-modal .btn-primary").click();
        expect(onPick).toHaveBeenCalledWith(["cs.CL", "cs.CV"]);
        expect(
            JSON.parse(localStorage.getItem("texlate.followed-topics")!),
        ).toEqual(["cs.CV"]);
        btn(".topics-open").click();
        btn(".topics-modal .btn-ghost").click();
        btn(`.topics-modal button[aria-label="${t.workspace.cancel}"]`).click();
        expect(onPick).toHaveBeenCalledTimes(1);
    } finally {
        dispose();
    }
});

it("榜单向上游请求所选主题的并集，不附带本地分组或阅读历史", async () => {
    const fake = vi.spyOn(globalThis, "fetch").mockResolvedValue(
        new Response('{"papers":[]}', {
            headers: { "Content-Type": "application/json" },
        }),
    );
    await api.discoverFeed({
        page: 2,
        topics: ["cs.AI", "agent-based-systems"],
    });
    const url = new URL(String(fake.mock.calls[0][0]), "http://localhost");
    expect(url.searchParams.getAll("topic")).toEqual([
        "cs.AI",
        "agent-based-systems",
    ]);
    expect(url.searchParams.get("page")).toBe("2");
    expect([...url.searchParams.keys()]).toEqual([
        "compact",
        "topic",
        "topic",
        "page",
    ]);
});
