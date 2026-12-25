r"""L0 文本工具单源 —— CJK 码点判定、JSONL 串行追加与 Secret 脱敏模式表。"""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

try:
    import fcntl
except ImportError:  # 无 fcntl 平台（win 等）→ 追加写退化为无锁
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "CJK_RANGES",
    "CJK_RX",
    "SECRET_LOG_PATTERNS",
    "SECRET_PATTERNS",
    "_CJK_LOS",
    "_CJK_MERGED",
    "_in_ranges",
    "_merge_ranges",
    "append_jsonl",
    "is_cjk_cp",
]


# ---------------------------------------------------------------- 排序区间 bisect
def _merge_ranges(
    ranges: Iterable[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    """区间列 → 排序不相交面（相邻并入）——bisect 单候选判定前提。"""
    out: list[list[int]] = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return tuple((p[0], p[1]) for p in out)


def _in_ranges(
    cp: int, los: tuple[int, ...], merged: tuple[tuple[int, int], ...]
) -> bool:
    """``any(lo <= cp <= hi)`` 的 bisect 版——``merged`` 须排序不相交。"""
    i = bisect_right(los, cp) - 1
    return i >= 0 and cp <= merged[i][1]


# ---------------------------------------------------------------- CJK 码点面
#: CJK 统一表意码点面：扩 A + 基本区 + 兼容区 + 〇（U+3007）+ 扩 B~F（U+20000–2FA1F）。
CJK_RANGES: Final = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x3007, 0x3007),
    (0x20000, 0x2FA1F),
)

#: ``CJK_RANGES`` 的字符类形态（``findall`` 计数用）。
CJK_RX: Final = re.compile(
    "["
    + "".join(f"{chr(lo)}-{chr(hi)}" if lo != hi else chr(lo) for lo, hi in CJK_RANGES)
    + "]"
)

_CJK_MERGED: Final = _merge_ranges(CJK_RANGES)
_CJK_LOS: Final = tuple(lo for lo, _ in _CJK_MERGED)


def is_cjk_cp(cp: int) -> bool:
    """码点是否落在 ``CJK_RANGES``（``Missing character:`` 码点判定用）。"""
    return _in_ranges(cp, _CJK_LOS, _CJK_MERGED)


# ---------------------------------------------------------------- JSONL 串行追加
def append_jsonl(path: Path, obj: Mapping[str, Any]) -> None:
    r"""``jsonl`` 追加一行（UTF-8 单行 JSON + ``\n`` 结尾）；父目录缺席自建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.write(line)
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# ---------------------------------------------------------------- Secret 脱敏表
_BEARER_RX: Final = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_AIZA_RX: Final = re.compile(r"AIza[0-9A-Za-z_-]{10,}")
_API_KEY_RX: Final = re.compile(
    r"(?:api[_-]?key|x-api-key|token)[=:]\s*[\"']?\S+", re.IGNORECASE
)

_SK_STRICT_RX: Final = re.compile(r"sk-[A-Za-z0-9_-]{8,}")
_SK_ANT_RX: Final = re.compile(r"sk-ant-[A-Za-z0-9_-]{4,}")
_SK_WIDE_RX: Final = re.compile(r"sk-[A-Za-z0-9._-]{4,}")
_KEY_WIDE_RX: Final = re.compile(r"key-[A-Za-z0-9._-]{4,}")

#: 严档——错误文本脱敏（``xlat._errors.redact``）。
SECRET_PATTERNS: Final = [
    _BEARER_RX,
    _SK_STRICT_RX,
    _SK_ANT_RX,
    _AIZA_RX,
    _API_KEY_RX,
]

#: 宽档——日志脱敏（``core.logging.scrub``/``RedactFilter``）。
SECRET_LOG_PATTERNS: Final = [
    _BEARER_RX,
    _SK_WIDE_RX,
    _KEY_WIDE_RX,
    _AIZA_RX,
    _API_KEY_RX,
]
