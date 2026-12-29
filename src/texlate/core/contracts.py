"""L0 跨层共享契约常量与纯计量函数（``core/contracts.py``）。"""

from __future__ import annotations

from typing import Final

__all__ = [
    "DB_TO_PIPE",
    "FAILED_DB",
    "FRONT_MATTER_NAMES",
    "PIPE_TO_DB",
    "TARGET_LANGS",
    "TERMINAL_STATUSES",
    "usage_cache_hit_rate",
]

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
