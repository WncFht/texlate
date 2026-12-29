// 终态结果面板统计合成 —— done 帧 stats 优先、快照 counters/usage 兜底。
// usage（task_usage 聚合行）提供调用次数/输入/缓存/缓存写入/思考/截断/命中率/分阶段明细与 latency；
// 老任务无 usage 行时退回总 tokens，stat 行各自独立缺席。

import type {
    DoneStats,
    StageUsage,
    TaskCounters,
    TaskUsage,
} from "./api/client";

export interface ResultStats {
    tokens?: number;
    seconds?: number;
    failed?: number;
    calls?: number;
    prompt?: number;
    completion?: number;
    cached?: number;
    cacheWrite?: number;
    reasoning?: number;
    truncated?: number;
    cacheHitRate?: number;
    byStage?: Record<string, StageUsage>;
    latency?: number;
    /** 输出吞吐（优先 completion_tokens / latency_s，单位 tok/s） */
    throughput?: number;
    /** 分阶段耗时（done.stats.stage_seconds：fetch/parse/translate/compile → 秒） */
    stageSeconds?: Record<string, number>;
    /** fixloop 判定串（done.stats.fixloop = cell.verdict） */
    fixloop?: string;
    /** logfix 校验摘要（done.stats.logfix = {enabled,errors,retranslated,fallback}） */
    logfix?: {
        enabled?: boolean;
        errors?: number;
        retranslated?: number;
        fallback?: number;
    };
}

/** 固定展示顺序（其余未列出阶段按字典序追加） */
export const STAGE_USAGE_ORDER = [
    "autogloss",
    "translate",
    "resid",
    "logfix",
    "llmfix",
    "retranslate",
] as const;

/** 千分位整数格式化（如 1,428,391） */
export function fmtInt(n: number): string {
    if (!Number.isFinite(n)) return "0";
    return Math.round(n).toLocaleString("en-US");
}

/** 紧凑 token 计数（用于顶栏徽章：950 → "950"、42100 → "42.1k"、1428391 → "1.43M"） */
export function fmtCompactTokens(n: number): string {
    if (!Number.isFinite(n) || n < 0) return "0";
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
    if (n >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
    if (n >= 1_000) return `${(n / 1_000).toFixed(2)}k`;
    return String(Math.round(n));
}

/** 吞吐格式化（如 "42.5 tok/s" 或 "182 tok/s"） */
export function fmtThroughput(tps: number): string {
    if (!Number.isFinite(tps) || tps <= 0) return "";
    return `${tps >= 100 ? Math.round(tps) : tps.toFixed(1)} tok/s`;
}

/** 解析告警串前导 `[code]` 标签 */
export function parseWarningTag(raw: string): {
    code: string | null;
    body: string;
} {
    const m = /^\[([^\]]+)\]\s*(.*)$/s.exec(raw);
    if (!m) return { code: null, body: raw };
    return { code: m[1]!.trim() || null, body: m[2]!.trim() };
}

/** 按管线逻辑序返回 by_stage 行数组 */
export function orderedStageUsage(
    byStage: Record<string, StageUsage> | undefined,
): [string, StageUsage][] {
    if (!byStage) return [];
    const rank = new Map<string, number>(
        STAGE_USAGE_ORDER.map((k, i) => [k, i]),
    );
    return Object.entries(byStage).sort(([a], [b]) => {
        const ra = rank.get(a);
        const rb = rank.get(b);
        if (ra != null && rb != null) return ra - rb;
        if (ra != null) return -1;
        if (rb != null) return 1;
        return a.localeCompare(b);
    });
}

/** 缓存命中率钳位到 ``[0, 1]``（避免代理未计入缓存导致 >100% 或负数）。 */
export function clampCacheRate(rate: number): number {
    if (!Number.isFinite(rate)) return 0;
    return Math.min(1, Math.max(0, rate));
}

/** 计算缓存命中率（无有效输入时返回 ``undefined``）。 */
export function calcCacheHitRate(
    prompt?: number | null,
    cached?: number | null,
): number | undefined {
    if (prompt == null || prompt <= 0 || cached == null) return undefined;
    return clampCacheRate(cached / prompt);
}

/** 格式化缓存命中率百分比字符串（如 ``85%`` / ``85.3%``）。 */
export function fmtCachePct(rate: number, digits = 0): string {
    const pct = clampCacheRate(rate) * 100;
    return `${digits > 0 ? pct.toFixed(digits) : Math.round(pct)}%`;
}

/** 全字段缺席 → null（调用侧不渲染 stat-strip） */
export function mergeResultStats(
    stats?: DoneStats,
    counters?: TaskCounters,
    usage?: TaskUsage,
): ResultStats | null {
    const prompt = usage?.prompt_tokens;
    const completion = usage?.completion_tokens;
    const cached = usage?.cached_tokens;
    const latency = usage?.latency_s;
    const cacheHitRate =
        usage?.cache_hit_rate != null
            ? clampCacheRate(usage.cache_hit_rate)
            : calcCacheHitRate(prompt, cached);
    const tokens = stats?.tokens ?? counters?.tokens;
    const throughputBasis =
        completion != null && completion > 0
            ? completion
            : tokens != null && tokens > 0
              ? tokens
              : undefined;
    const throughput =
        latency != null && latency > 0 && throughputBasis != null
            ? throughputBasis / latency
            : undefined;
    const out: ResultStats = {
        tokens,
        seconds: stats?.seconds,
        failed: stats?.chunks_failed ?? counters?.failed,
        stageSeconds: stats?.stage_seconds as
            Record<string, number> | undefined,
        fixloop: typeof stats?.fixloop === "string" ? stats.fixloop : undefined,
        logfix: stats?.logfix as ResultStats["logfix"],
        calls: usage?.calls,
        prompt,
        completion,
        cached,
        cacheWrite: usage?.cache_write_tokens,
        reasoning: usage?.reasoning_tokens,
        truncated: usage?.truncated_calls,
        cacheHitRate,
        byStage: usage?.by_stage,
        latency,
        throughput,
    };
    return Object.values(out).every((v) => v == null) ? null : out;
}
