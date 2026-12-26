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

/** 全字段缺席 → null（调用侧不渲染 stat-strip） */
export function mergeResultStats(
    stats?: DoneStats,
    counters?: TaskCounters,
    usage?: TaskUsage,
): ResultStats | null {
    const prompt = usage?.prompt_tokens;
    const cached = usage?.cached_tokens;
    const cacheHitRate =
        usage?.cache_hit_rate != null
            ? usage.cache_hit_rate
            : prompt && prompt > 0 && cached != null
              ? cached / prompt
              : undefined;
    const out: ResultStats = {
        tokens: stats?.tokens ?? counters?.tokens,
        seconds: stats?.seconds,
        failed: stats?.chunks_failed ?? counters?.failed,
        stageSeconds: stats?.stage_seconds as
            | Record<string, number>
            | undefined,
        fixloop: typeof stats?.fixloop === "string" ? stats.fixloop : undefined,
        logfix: stats?.logfix as ResultStats["logfix"],
        calls: usage?.calls,
        prompt,
        completion: usage?.completion_tokens,
        cached,
        cacheWrite: usage?.cache_write_tokens,
        reasoning: usage?.reasoning_tokens,
        truncated: usage?.truncated_calls,
        cacheHitRate,
        byStage: usage?.by_stage,
        latency: usage?.latency_s,
    };
    return Object.values(out).every((v) => v == null) ? null : out;
}
