import type { TaskSnapshot } from "./api/client";
import { canonArxivKey } from "./arxivId";
import { isDocKind } from "./taskFiles";

/** 列表只取后端的交付标志。详情和实时完成事件带有实际文件清单。 */
export function canRead(task: TaskSnapshot): boolean {
    if (isDocKind(task.kind)) return false;
    if (task.readable != null) return task.readable;
    const files = task.artifacts;
    if (files && Object.keys(files).length)
        return !!(files.dual_json && (files.zh_pdf || files.zh_html));
    return task.status === "done" || task.status === "partial";
}

export const paperLabel = (task: TaskSnapshot) =>
    task.title || task.arxiv_id || task.source_name || task.task_id;

// 同一术语在不同译文里有两种常见译名，检索时统一，显示仍保留原文。
export const searchText = (text: string) =>
    text.toLowerCase().replaceAll("投机解码", "推测解码");
export function searchWords(query: string): string[] {
    return searchText(query)
        .trim()
        .replace(
            /^(?:arxiv:\s*|https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/)/,
            "",
        )
        .replace(/\.pdf(?:[?#].*)?$/, "")
        .split(/\s+/)
        .filter(Boolean);
}

export function matchesPaper(
    task: TaskSnapshot,
    words: string[],
    extra = "",
): boolean {
    const text = searchText(
        [
            task.title,
            task.arxiv_id,
            task.task_id,
            task.source_name,
            task.model,
            task.published_engine,
            extra,
        ].join(" "),
    );
    // 「模型 4」中的独立数字不能命中编号中的 40、14 等片段。
    return words.every((word) =>
        words.length > 1 && /^\d+$/.test(word)
            ? text.split(/\D+/).includes(word)
            : text.includes(word),
    );
}

/** 只有能直接阅读且具有 arXiv 标识的记录共用一张卡。运行中、失败和上传任务各自留行。 */
export function groupPapers(rows: readonly TaskSnapshot[]) {
    const groups = new Map<string, TaskSnapshot[]>();
    for (const row of rows) {
        const key = canRead(row) && canonArxivKey(row.arxiv_id);
        const id = key ? "paper:" + key : "task:" + row.task_id;
        const group = groups.get(id);
        if (group) group.push(row);
        else groups.set(id, [row]);
    }
    return groups;
}

export function editionsOf(
    tasks: readonly TaskSnapshot[],
    arxivId?: string | null,
) {
    const key = canonArxivKey(arxivId);
    return key
        ? tasks
              .filter(
                  (row) => canRead(row) && canonArxivKey(row.arxiv_id) === key,
              )
              .sort((a, b) => b.created_at - a.created_at)
        : [];
}

export function editionInfo(task: TaskSnapshot) {
    const date = new Date(
        task.created_at < 1e12 ? task.created_at * 1000 : task.created_at,
    );
    return [task.target_lang, task.arxiv_id, date.toLocaleString()]
        .filter(Boolean)
        .join(" · ");
}
