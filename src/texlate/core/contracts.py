"""L0 跨层共享契约常量与纯计量函数（``core/contracts.py``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "DB_TO_PIPE",
    "DEFAULT_AUTO_GLOSSARY",
    "FAILED_DB",
    "FRONT_MATTER_NAMES",
    "PIPE_TO_DB",
    "TARGET_LANGS",
    "TERMINAL_STATUSES",
    "format_usage_summary",
    "usage_cache_hit_rate",
]

#: 自动全文术语抽取默认开关（全仓单源）。
DEFAULT_AUTO_GLOSSARY: Final[bool] = True

#: 跨管线目标语言有序白名单（TeX / HTML / DOCX / EPUB / PDF）。
TARGET_LANGS: Final[tuple[str, ...]] = ("zh-CN", "zh-TW", "en")

#: 前言要素开关白名单（供 ``options.front_matter`` 与 ``TEXLATE_FRONT_MATTER`` 使用）。
FRONT_MATTER_NAMES: Final[frozenset[str]] = frozenset({"abstract", "title", "author"})

#: 任务终态有序枚举（11 态机终端集合；``server.store`` 转 ``frozenset`` 作集合运算）。
TERMINAL_STATUSES: Final[tuple[str, ...]] = (
    "done",
    "partial",
    "fault",
    "cancelled",
    "interrupted",
    "needs_auth",
)

#: 数据库分块状态与 XlatPipeline 状态的双向映射。
DB_TO_PIPE: Final[dict[str, str]] = {
    "ok": "ok",
    "fallback_orig": "skipped",
    "failed": "fault",
}
PIPE_TO_DB: Final[dict[str, str]] = {
    "ok": "ok",
    "partial": "ok",
    "skipped": "fallback_orig",
    "fault": "failed",
}
FAILED_DB: Final[frozenset[str]] = frozenset({"fallback_orig", "failed"})


def usage_cache_hit_rate(prompt_tokens: int, cached_tokens: int) -> float:
    """计算输入缓存命中率（范围 ``0.0..1.0``，保留 4 位小数）。"""
    if prompt_tokens <= 0 or cached_tokens <= 0:
        return 0.0
    return round(min(1.0, max(0.0, cached_tokens / prompt_tokens)), 4)


def format_usage_summary(
    model: str,
    usage: Mapping[str, Any],
    *,
    by_stage: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """将计量字典投影为统一的 11 字段 ``usage`` 摘要（``latency_s`` 保留 3 位小数）。"""
    prompt = int(usage.get("prompt_tokens", 0) or 0)
    cached = int(usage.get("cached_tokens", 0) or 0)
    if by_stage is None:
        raw_stage = usage.get("by_stage")
        by_stage = {}
        if isinstance(raw_stage, dict):
            for st, vals in raw_stage.items():
                if isinstance(vals, dict):
                    by_stage[str(st)] = {
                        **vals,
                        "latency_s": round(float(vals.get("latency_s", 0.0) or 0.0), 3),
                    }
    return {
        "model": model,
        "calls": int(usage.get("calls", 0) or 0),
        "prompt_tokens": prompt,
        "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
        "cached_tokens": cached,
        "cache_write_tokens": int(usage.get("cache_write_tokens", 0) or 0),
        "reasoning_tokens": int(usage.get("reasoning_tokens", 0) or 0),
        "truncated_calls": int(usage.get("truncated_calls", 0) or 0),
        "cache_hit_rate": usage_cache_hit_rate(prompt, cached),
        "latency_s": round(float(usage.get("latency_s", 0.0) or 0.0), 3),
        "by_stage": by_stage,
    }
