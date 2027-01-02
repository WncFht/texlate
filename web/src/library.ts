import {
    isFailed,
    isTerminal,
    type TaskRow,
    type TaskStage,
    type TaskStatus,
} from "./api/client";
import { arxivVersionTag, canonArxivKey, canonStrip } from "./arxivId";
import type { TaskLive } from "./stores/liveFrames";
import { t } from "./i18n";
import { isDocKind } from "./taskFiles";

/** 列表默认隐藏的引擎与目标语言，仅在偏离默认时展示。 */
export const DEFAULT_ENGINE = "hjfy-pdflatex";
export const DEFAULT_LANG = "zh-CN";

/** 列表只取后端的交付标志。详情和实时完成事件带有实际文件清单。 */
export function canRead(task: TaskRow): boolean {
    if (isDocKind(task.kind)) return false;
    if (task.readable != null) return task.readable;
    const files = "artifacts" in task ? task.artifacts : undefined;
    if (files && Object.keys(files).length)
        return !!(files.dual_json && (files.zh_pdf || files.zh_html));
    return task.status === "done" || task.status === "partial";
}

export type RefPhase = "idle" | "queued" | "running" | "done" | "failed";
/** chip 视图相：五态机 + needs_auth 单列（输 key CTA 不交状态机） */
export type RefChipPhase = RefPhase | "needsAuth";

export interface RefView {
    phase: RefChipPhase;
    /** 0-100；行路直读 progress 列（服务端同 band 口径，无需本地插值） */
    pct: number;
    taskId: string | undefined;
    status: TaskStatus | undefined;
    queuePos: number | undefined;
    /** partial 徽标——chunk 帧/live.done stats/行 counters 三路取失败数 */
    failedChunks: number;
    /** running 细分（编译中 vs 翻译中粗相标签用） */
    stage: TaskStage | undefined;
}

/**
 * 论文任务行状态单一投影（RefTaskChip 与 citeTranslate 共用）：复用 canRead，
 * 无 live 帧时直读行快照 status/progress/counters。
 */
export function refViewOf(
    row: TaskRow | undefined,
    live?: TaskLive | undefined,
): RefView {
    if (!row) {
        return {
            phase: "idle",
            pct: 0,
            taskId: undefined,
            status: undefined,
            queuePos: undefined,
            failedChunks: 0,
            stage: undefined,
        };
    }
    const st = row.status;
    const stage = row.stage ?? live?.stage?.stage ?? undefined;
    const failedChunks =
        live?.done?.stats?.chunks_failed ??
        live?.chunk?.failed ??
        row.counters?.failed ??
        0;
    const base = {
        taskId: row.task_id,
        status: st,
        queuePos:
            st === "queued" && "queue_position" in row
                ? row.queue_position
                : undefined,
        failedChunks,
        stage,
    };
    if (st === "queued") return { ...base, phase: "queued", pct: 0 };
    if (canRead(row)) return { ...base, phase: "done", pct: 100 };
    if (st === "needs_auth") return { ...base, phase: "needsAuth", pct: 0 };
    if (isFailed(st))
        return { ...base, phase: "failed", pct: row.progress ?? 0 };
    return { ...base, phase: "running", pct: row.progress ?? 0 };
}

/**
 * canonArxivKey → 最佳任务行索引（taskStore 与 citeTranslate.preflight 共用）。
 * 优先级：可读终态(done|partial) > 在跑 > 败终态，同档取 updated_at 最新。
 */
export function indexBestByArxiv<T extends TaskRow>(
    rows: readonly T[],
): Map<string, T> {
    const rankOf = (row: T) =>
        canRead(row) ? 2 : isTerminal(row.status) ? 0 : 1;
    const out = new Map<string, T>();
    for (const row of rows) {
        if (!row?.arxiv_id) continue;
        const key = canonArxivKey(row.arxiv_id);
        if (!key) continue;
        const prev = out.get(key);
        if (!prev) {
            out.set(key, row);
            continue;
        }
        const rank = rankOf(row);
        const prevRank = rankOf(prev);
        if (
            rank > prevRank ||
            (rank === prevRank &&
                (row.updated_at ?? 0) > (prev.updated_at ?? 0))
        ) {
            out.set(key, row);
        }
    }
    return out;
}

export const paperLabel = (task: TaskRow) =>
    task.title || task.arxiv_id || task.source_name || task.task_id;

const taskRank = (status: TaskStatus): number =>
    isTerminal(status) ? 2 : status === "queued" ? 1 : 0;

/** 列表与首页活动行共享排序：运行中 > 排队中 > 终态，同档按创建时间倒序。 */
export function compareTasks(a: TaskRow, b: TaskRow): number {
    return (
        taskRank(a.status) - taskRank(b.status) || b.created_at - a.created_at
    );
}

export function searchWords(query: string): string[] {
    const trimmed = query.trim();
    if (!trimmed) return [];
    const tokens = trimmed.split(/\s+/).filter(Boolean);
    if (tokens.length === 1) {
        const stripped = canonStrip(trimmed, true);
        if (stripped.base) {
            const ver =
                stripped.ver != null && stripped.ver >= 1
                    ? `v${stripped.ver}`
                    : "";
            const norm = `${stripped.base}${ver}`.toLowerCase();
            if (norm !== trimmed.toLowerCase()) return [norm];
        }
    }
    return tokens.map((tok) => tok.toLowerCase());
}

export function matchesPaper(task: TaskRow, words: string[]): boolean {
    const text = [
        task.title,
        task.arxiv_id,
        canonArxivKey(task.arxiv_id),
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

/** 只有能直接阅读且具有 arXiv 标识的记录共用一张卡。运行中、失败和上传任务各自留行。 */
export function groupPapers<T extends TaskRow>(rows: readonly T[]) {
    const groups = new Map<string, T[]>();
    for (const row of rows) {
        const key = canRead(row) && canonArxivKey(row.arxiv_id);
        const id = key ? "paper:" + key : "task:" + row.task_id;
        const group = groups.get(id);
        if (group) group.push(row);
        else groups.set(id, [row]);
    }
    return groups;
}

function editionVersion(task: TaskRow): number {
    const { ver } = canonStrip(task.arxiv_id ?? "");
    return ver != null && ver >= 1 ? ver : 0;
}

/**
 * 同篇多译本中选出主行：优先最近读过的可读译本，再优先可读、
 * 完整译文（done）；双方均带显式 arXiv 版本号时取更高版本，否则取最新创建。
 */
export function primaryEdition<T extends TaskRow>(group: readonly T[]): T {
    return [...group].sort((a, b) => {
        const aRead = canRead(a) ? (a.last_read_at ?? 0) : 0;
        const bRead = canRead(b) ? (b.last_read_at ?? 0) : 0;
        if (aRead !== bRead) return bRead - aRead;
        const aReadable = Number(canRead(a));
        const bReadable = Number(canRead(b));
        if (aReadable !== bReadable) return bReadable - aReadable;
        const aDone = Number(a.status === "done");
        const bDone = Number(b.status === "done");
        if (aDone !== bDone) return bDone - aDone;
        const aVer = editionVersion(a);
        const bVer = editionVersion(b);
        if (aVer >= 1 && bVer >= 1 && aVer !== bVer) return bVer - aVer;
        return b.created_at - a.created_at;
    })[0];
}

export function nonDefaultEngine(task: TaskRow): string | null {
    const eng = task.published_engine;
    if (!eng || eng === DEFAULT_ENGINE) return null;
    if (task.kind === "arxiv_html" && eng === "html") return null;
    return eng;
}

export function editionLabel(task: TaskRow): string {
    const v = arxivVersionTag(task.arxiv_id);
    const model = task.model || t.home.modelUnknown;
    const html = task.kind === "arxiv_html" ? t.kind.arxiv_html : "";
    const eng = nonDefaultEngine(task) ?? "";
    const lang =
        task.target_lang && task.target_lang !== DEFAULT_LANG
            ? task.target_lang
            : "";
    const partial =
        canRead(task) && task.status === "partial" ? t.home.partialRead : "";
    return [v, model, html, eng, lang, partial].filter(Boolean).join(" · ");
}

export function editionsOf<T extends TaskRow>(
    tasks: readonly T[],
    arxivId?: string | null,
): T[] {
    const key = canonArxivKey(arxivId);
    return key
        ? tasks
              .filter(
                  (row) => canRead(row) && canonArxivKey(row.arxiv_id) === key,
              )
              .sort((a, b) => b.created_at - a.created_at)
        : [];
}

export function editionInfo(task: TaskRow) {
    const date = new Date(
        task.created_at < 1e12 ? task.created_at * 1000 : task.created_at,
    );
    return date.toLocaleString();
}
