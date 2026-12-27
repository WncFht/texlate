import type { TaskSnapshot } from "./api/client";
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

export function searchWords(query: string): string[] {
    return query
        .toLowerCase()
        .trim()
        .replace(
            /^(?:arxiv:\s*|https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/)/,
            "",
        )
        .replace(/\.pdf(?:[?#].*)?$/, "")
        .split(/\s+/)
        .filter(Boolean);
}

export function matchesPaper(task: TaskSnapshot, words: string[]): boolean {
    const text = [
        task.title,
        task.arxiv_id,
        task.task_id,
        task.source_name,
        task.model,
        task.published_engine,
    ]
        .join(" ")
        .toLowerCase();
    // 「模型 4」中的独立数字不能命中编号中的 40、14 等片段。
    return words.every((word) =>
        words.length > 1 && /^\d+$/.test(word)
            ? text.split(/\D+/).includes(word)
            : text.includes(word),
    );
}
