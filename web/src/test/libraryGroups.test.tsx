// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { api, type LibraryPaper, type LibraryResponse } from "../api/client";
import TaskList, { resetTaskListUiState } from "../components/TaskList";
import { t } from "../i18n";
import Groups from "../library/Groups";
import { createLibrary } from "../library/controller";
import { settingsStore } from "../stores/settings";
import { flush, snap } from "./_taskkit";
import { mountToBody } from "./helpers";

const group = { id: "rl", name: "训练方法" };
const first = snap("a", {
    title: "Technical Report",
    arxiv_id: "2412.00001v1",
});
const second = snap("b", { title: "Experiments", arxiv_id: "2412.00002" });
const paper = (over: Partial<LibraryPaper> = {}): LibraryPaper => ({
    group_id: null,
    abstract: "",
    abstract_original: "",
    summary: "",
    keywords: [],
    sections: [],
    enriched: false,
    suggestion: null,
    ...over,
});

async function openLibrary(data: LibraryResponse, tasks = [first, second]) {
    vi.spyOn(settingsStore, "loaded").mockReturnValue(true);
    vi.spyOn(api, "library").mockResolvedValue(data);
    const edit = vi.spyOn(api, "editLibrary").mockResolvedValue(data);
    mountToBody(() => {
        const catalog = createLibrary(() => tasks);
        catalog.select("");
        return (
            <>
                <Groups catalog={catalog} />
                <TaskList catalog={catalog} tasks={catalog.visible()} />
            </>
        );
    });
    await flush();
    return edit;
}

const groupButton = (label: string) =>
    [...document.querySelectorAll<HTMLButtonElement>(".group-choice")].find(
        (b) => b.querySelector("span")?.textContent === label,
    )!;
const rows = () =>
    [...document.querySelectorAll(".task-row")].map((a) =>
        a.getAttribute("href"),
    );
const input = (selector: string, value: string) => {
    const field = document.querySelector<HTMLInputElement>(selector)!;
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
};

afterEach(() => {
    resetTaskListUiState();
    vi.restoreAllMocks();
});

it("分组按论文计数，选中后能打开两个译本，切回未分组只剩另一篇", async () => {
    const edition = snap("a2", { arxiv_id: "2412.00001v2" });
    const assigned = paper({ group_id: group.id });
    const edit = await openLibrary(
        { groups: [group], papers: { a: assigned, a2: assigned, b: paper() } },
        [first, edition, second],
    );
    const item = groupButton(group.name);
    expect(item.querySelector("small")?.textContent).toBe("1");
    item.click();
    expect(item.getAttribute("aria-pressed")).toBe("true");
    expect(rows()).toEqual(["#/reader/a", "#/reader/a2"]);
    groupButton(t.workspace.unfiled).click();
    expect(rows()).toEqual(["#/reader/b"]);
    expect(edit).not.toHaveBeenCalled();
});

it("新建分组后可改名，解散前等待确认，解散后恢复论文列表", async () => {
    const empty = { groups: [], papers: { a: paper() } };
    const edit = await openLibrary(empty, [first]);
    const action = (label: string) =>
        document
            .querySelector<HTMLButtonElement>(
                `.library-groups button[aria-label="${label}"]`,
            )!
            .click();
    const confirm = async () => {
        document
            .querySelector<HTMLButtonElement>("dialog .btn-primary")!
            .click();
        await flush();
    };
    expect(document.querySelector(".library-groups")?.textContent).toContain(
        t.workspace.cold,
    );
    edit.mockResolvedValueOnce({ ...empty, groups: [group] });
    action(t.workspace.addGroup);
    input(".group-form input", group.name);
    await confirm();
    expect(edit).toHaveBeenLastCalledWith({
        action: "create",
        name: group.name,
    });
    groupButton(group.name).click();
    expect(rows()).toHaveLength(0);
    const renamed = { ...group, name: "训练笔记" };
    edit.mockResolvedValueOnce({ ...empty, groups: [renamed] });
    action(t.workspace.rename);
    expect(
        document.querySelector<HTMLInputElement>(".group-form input")?.value,
    ).toBe(group.name);
    input(".group-form input", renamed.name);
    await confirm();
    expect(edit).toHaveBeenLastCalledWith({
        action: "rename",
        group_id: group.id,
        name: renamed.name,
    });
    expect(groupButton(renamed.name).getAttribute("aria-pressed")).toBe("true");
    action(t.workspace.removeGroup);
    expect(edit).toHaveBeenCalledTimes(2);
    await confirm();
    expect(edit).toHaveBeenLastCalledWith({
        action: "delete",
        group_id: group.id,
    });
    expect(
        groupButton(t.workspace.allPapers).getAttribute("aria-pressed"),
    ).toBe("true");
    expect(rows()).toEqual(["#/reader/a"]);
});

const indexed = paper({
    keywords: ["强化学习"],
    sections: [
        { title: "轨迹采样", original: "Agent Rollouts", level: 2, seq: 17 },
        { title: "附录", original: "Appendix", level: 1, seq: null },
    ],
});

it("在中英文章节名和关键词间组合搜索，不调用模型", async () => {
    const edit = await openLibrary({
        groups: [],
        papers: { a: indexed, b: paper({ keywords: ["强化学习"] }) },
    });
    input(".task-search", "ROLLOUTS 强化学习");
    expect(rows()).toEqual(["#/reader/a"]);
    input(".task-search", "轨迹 agent");
    expect(rows()).toEqual(["#/reader/a"]);
    input(".task-search", "轨迹 量化");
    expect(rows()).toHaveLength(0);
    input(".task-search", "");
    expect(rows()).toHaveLength(2);
    expect(edit).not.toHaveBeenCalled();
});

it("用投机解码或推测解码都能搜索到两种译名的论文和目录", async () => {
    const section = {
        title: "投机解码",
        original: "Speculative decoding",
        level: 1,
        seq: 51,
    };
    await openLibrary({
        groups: [],
        papers: {
            a: paper({ sections: [section] }),
            b: paper({ keywords: ["推测解码"] }),
        },
    });
    for (const term of ["推测解码", "投机解码"]) {
        input(".task-search", term);
        expect(rows()).toHaveLength(2);
        expect(
            document.querySelector(".index-hits a")?.getAttribute("href"),
        ).toBe("#/reader/a?seq=51");
    }
});

it("待确认只显示有建议的论文，采纳最后一条后可在目标组找到它", async () => {
    const suggestion = {
        name: group.name,
        group_id: group.id,
        shared_topics: ["强化学习"],
        paper_count: null,
    };
    const assigned = paper({ group_id: group.id });
    const edit = await openLibrary({
        groups: [group],
        papers: { a: assigned, b: paper({ suggestion }) },
    });
    groupButton(t.workspace.smart).click();
    expect(rows()).toEqual(["#/reader/b"]);
    expect(document.querySelector(".suggest-group")?.textContent).toContain(
        suggestion.shared_topics[0],
    );
    expect(edit).not.toHaveBeenCalled();
    edit.mockResolvedValueOnce({
        groups: [group],
        papers: { a: assigned, b: assigned },
    });
    document
        .querySelector<HTMLButtonElement>(".suggest-group .accept")!
        .click();
    await flush();
    expect(edit).toHaveBeenCalledWith({
        action: "move",
        task_id: "b",
        group_id: group.id,
    });
    expect(document.querySelector(".suggest-group")).toBeNull();
    expect(rows()).toHaveLength(2);
    groupButton(group.name).click();
    expect(rows()).toEqual(["#/reader/a", "#/reader/b"]);
});

it("索引只链接有坐标的章节，用户确认渠道后才请求提炼", async () => {
    vi.spyOn(settingsStore, "routedModel").mockReturnValue("codex");
    const edit = await openLibrary({ groups: [], papers: { a: indexed } }, [
        first,
    ]);
    document.querySelector<HTMLButtonElement>(".paper-open-index")!.click();
    const links = document.querySelectorAll(".section-list a");
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("#/reader/a?seq=17");
    input(".section-tools input", "appendix");
    expect(document.querySelector(".section-list")?.textContent).toContain(
        "附录",
    );
    expect(document.querySelector(".section-list a")).toBeNull();
    document.querySelector<HTMLButtonElement>(".enrich-btn")!.click();
    expect(
        document.querySelector('[role="alertdialog"]')?.textContent,
    ).toContain("codex");
    expect(edit).not.toHaveBeenCalled();
    const summary = "分析轨迹采样。";
    edit.mockResolvedValueOnce({
        groups: [],
        papers: { a: { ...indexed, summary, enriched: true } },
    });
    document
        .querySelector<HTMLButtonElement>('[role="alertdialog"] .btn-primary')!
        .click();
    await flush();
    expect(edit).toHaveBeenCalledWith({ action: "enrich", task_id: "a" });
    expect(document.querySelector(".research-index")?.textContent).toContain(
        summary,
    );
});

it("编辑一篇论文后，保留其它论文的分组选择，并显示新组的名字", async () => {
    const other = { id: "video", name: "视频理解" };
    const a = paper({ group_id: group.id });
    const edit = await openLibrary({
        groups: [group, other],
        papers: { a, b: paper() },
    });
    const menus = () => [
        ...document.querySelectorAll<HTMLSelectElement>(".paper-group select"),
    ];
    expect(menus().map((m) => m.value)).toEqual(["rl", ""]);
    edit.mockResolvedValueOnce({
        groups: [{ ...group }, { ...other }],
        papers: { a: { ...a }, b: paper({ group_id: other.id }) },
    });
    const select = menus()[1];
    select.value = other.id;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    await flush();
    expect(menus().map((m) => m.value)).toEqual(["rl", "video"]);
    expect(menus().map((m) => m.selectedOptions[0].textContent)).toEqual([
        group.name,
        other.name,
    ]);
});
