import { createEffect, createMemo, createSignal, onMount } from "solid-js";
import {
    api,
    apiErrText,
    type LibraryAction,
    type LibraryGroup,
    type LibraryResponse,
    type TaskSnapshot,
} from "../api/client";
import { groupPapers } from "../library";
import { settingsStore } from "../stores/settings";
import { toast } from "../stores/toastStore";

// 同一阅读窗口内从阅读器返回时，保留所选的研究分组。
const [selected, select] = createSignal("");
export function createLibrary(tasks: () => TaskSnapshot[]) {
    const [data, setData] = createSignal<LibraryResponse>({
        groups: [],
        papers: {},
    });
    const [busy, setBusy] = createSignal(false);
    const [failure, setFailure] = createSignal("");
    const [editor, setEditor] = createSignal<{
        group?: LibraryGroup;
        task?: string;
    }>();
    const paper = (id: string) => data().papers[id];
    const groups = () => data().groups;
    const groupName = (id: string | null) =>
        groups().find((g) => g.id === id)?.name;
    const matches = (id: string, filter: string) => {
        const item = paper(id);
        if (!filter) return true;
        if (filter === "unfiled") return !item?.group_id;
        if (filter === "suggestions") return !!item?.suggestion;
        return item?.group_id === filter;
    };
    const visible = createMemo(() =>
        tasks().filter((row) => matches(row.task_id, selected())),
    );
    const counts = createMemo(() => {
        const counts = new Map<string, number>();
        for (const rows of groupPapers(tasks()).values()) {
            const group = paper(rows[0].task_id)?.group_id ?? "unfiled";
            counts.set(group, (counts.get(group) ?? 0) + 1);
            if (rows.some((r) => paper(r.task_id)?.suggestion))
                counts.set("suggestions", (counts.get("suggestions") ?? 0) + 1);
        }
        return counts;
    });
    const searchable = createMemo(() => {
        const result = new Map<string, string>();
        for (const [id, p] of Object.entries(data().papers)) {
            result.set(
                id,
                [
                    groupName(p.group_id),
                    ...p.keywords,
                    p.summary,
                    p.abstract,
                    p.abstract_original,
                    ...p.sections.map((s) => s.title + " " + s.original),
                ]
                    .join(" ")
                    .toLowerCase(),
            );
        }
        return result;
    });
    let revision = 0;
    async function load() {
        const request = ++revision;
        try {
            const next = await api.library();
            if (request !== revision) return;
            setData(next);
            if (
                selected() &&
                !["unfiled", "suggestions"].includes(selected()) &&
                !groupName(selected())
            )
                select("");
            setFailure("");
        } catch (e) {
            if (request === revision) setFailure(apiErrText(e));
        }
    }
    // 新任务或新译稿发布时刷新。进度和计时变化不需要重新取目录。
    createEffect(() => {
        const rows = tasks();
        if (rows.length) {
            for (const row of rows) void row.published_rev;
            void load();
        }
    });
    onMount(() => {
        if (!settingsStore.loaded()) void settingsStore.refresh();
        if (!tasks().length) void load();
    });
    async function edit(action: LibraryAction) {
        if (busy()) return false;
        setBusy(true);
        try {
            const next = await api.editLibrary(action);
            ++revision;
            setData(next);
            setFailure("");
            if (
                (action.action === "delete" &&
                    selected() === action.group_id) ||
                (selected() === "suggestions" && !counts().get("suggestions"))
            )
                select("");
            return true;
        } catch (e) {
            toast.err(apiErrText(e));
            return false;
        } finally {
            setBusy(false);
        }
    }
    return {
        selected,
        select,
        visible,
        paper,
        groups,
        groupName,
        counts,
        busy,
        edit,
        editor,
        setEditor,
        failure,
        load,
        searchText: (id: string) => searchable().get(id) ?? "",
    };
}
export type LibraryController = ReturnType<typeof createLibrary>;
