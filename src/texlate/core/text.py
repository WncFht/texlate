r"""L0 文本工具单源 —— CJK 码点判定、JSONL 串行追加、技术负载判定与 Secret 脱敏。"""

from __future__ import annotations

import json
import re
from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

try:
    import fcntl
except ImportError:  # 无 fcntl 平台（win 等）→ 追加写退化为无锁
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "CJK_RANGES",
    "CJK_RX",
    "JSON_FENCE_RX",
    "SECRET_LOG_PATTERNS",
    "SECRET_PATTERNS",
    "TECH_CHAR_RX",
    "append_jsonl",
    "apply_edits",
    "apply_edits_mapped",
    "in_ranges",
    "is_cjk_cp",
    "merge_intervals",
    "scrub",
    "technical_payload",
]


# ---------------------------------------------------------------- 排序区间与编辑回放
def merge_intervals(
    intervals: Iterable[tuple[int, int]],
    *,
    gap: int = 0,
) -> list[tuple[int, int]]:
    """合并排序后的重叠/相邻区间（半开区间用 ``gap=0``，闭整数区间用 ``gap=1``）。"""
    ivs = sorted(intervals)
    if not ivs:
        return []
    out = [ivs[0]]
    for a, b in ivs[1:]:
        pa, pb = out[-1]
        if a <= pb + gap:
            out[-1] = (pa, max(pb, b))
        else:
            out.append((a, b))
    return out


def in_ranges(
    cp: int, los: tuple[int, ...], merged: tuple[tuple[int, int], ...]
) -> bool:
    """``any(lo <= cp <= hi)`` 的 bisect 版——``merged`` 须排序不相交。"""
    i = bisect_right(los, cp) - 1
    return i >= 0 and cp <= merged[i][1]


def apply_edits(
    text: str,
    edits: Sequence[tuple[int, int, str]],
    *,
    preserve_lines: bool = False,
) -> str:
    """逆序回放 ``(start, end, replacement)`` 编辑列表；``preserve_lines=True`` 时补回被删换行以保行号。"""
    if not edits:
        return text
    for start, end, repl in sorted(edits, reverse=True):
        out = repl
        if preserve_lines:
            newlines = text[start:end].count("\n") - repl.count("\n")
            if newlines > 0:
                out += "\n" * newlines
        text = text[:start] + out + text[end:]
    return text


def _replay_edits_indexed(
    text: str,
    edits: Sequence[tuple[int, int, str]],
    *,
    preserve_lines: bool,
) -> tuple[str, list[int], list[int], list[int]]:
    """顺序回放不重叠编辑，返回输出串与 bisect 坐标映射数组。"""
    parts: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    deltas: list[int] = []
    cursor = 0
    out_len = 0
    n = len(text)
    for start, end, repl in sorted(edits, key=lambda e: (e[0], e[1])):
        if start < cursor or end < start or end > n:
            msg = (
                f"overlapping or invalid edit range: ({start}, {end}) "
                f"after {cursor} (len={n})"
            )
            raise ValueError(msg)
        if start > cursor:
            parts.append(text[cursor:start])
            out_len += start - cursor
        out = repl
        if preserve_lines:
            newlines = text[start:end].count("\n") - repl.count("\n")
            if newlines > 0:
                out += "\n" * newlines
        if out:
            parts.append(out)
            out_len += len(out)
        starts.append(start)
        ends.append(end)
        deltas.append(out_len - end)
        cursor = end
    if cursor < n:
        parts.append(text[cursor:])
    return "".join(parts), starts, ends, deltas


def apply_edits_mapped(
    text: str,
    edits: Sequence[tuple[int, int, str]],
    spans: Mapping[int, tuple[int, int]],
    *,
    preserve_lines: bool = False,
) -> tuple[str, dict[int, tuple[int, int]]]:
    """排序回放不重叠编辑列表，并通过 ``bisect`` 将区间精确投影至输出坐标。"""
    if not edits:
        return text, dict(spans)
    result, starts, ends, deltas = _replay_edits_indexed(
        text, edits, preserve_lines=preserve_lines
    )

    def _map_start(pos: int) -> int:
        idx = bisect_right(starts, pos) - 1
        if idx < 0:
            return pos
        if pos < ends[idx]:
            return starts[idx] + (deltas[idx - 1] if idx else 0)
        return pos + deltas[idx]

    def _map_end(pos: int) -> int:
        idx = bisect_left(starts, pos) - 1
        return pos if idx < 0 else max(pos, ends[idx]) + deltas[idx]

    mapped: dict[int, tuple[int, int]] = {}
    for key, (s, e) in spans.items():
        ns = _map_start(s)
        ne = _map_end(e)
        mapped[key] = (ns, max(ns, ne))
    return result, mapped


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

_CJK_MERGED: Final = tuple(merge_intervals(CJK_RANGES, gap=1))
_CJK_LOS: Final = tuple(lo for lo, _ in _CJK_MERGED)


def is_cjk_cp(cp: int) -> bool:
    """码点是否落在 ``CJK_RANGES``（``Missing character:`` 码点判定用）。"""
    return in_ranges(cp, _CJK_LOS, _CJK_MERGED)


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


#: LLM JSON 应答的 ```json fence 剥皮（``xlat.pipeline`` 与 ``pipeline.llmfix`` 共用）。
JSON_FENCE_RX: Final = re.compile(
    r"^\s*```[A-Za-z]*\s*\n(?P<body>.*?)\n?\s*```\s*$", re.DOTALL
)

#: 「技术负载 token」字符特征（数字/=<>_{}\/.()[]:*+）。
TECH_CHAR_RX: Final = re.compile(r"[\d=<>_{}\\/.()\[\]:*+]")
_TECH_SHARE: Final = 0.5
_ENUM_MARKER_RX: Final = re.compile(r"[(\[]?[a-z0-9]{1,4}[)\]]")


def technical_payload(core: str) -> bool:
    """Run 是否技术负载（命令行/XML/代码/查询 payload）而非英文散句。"""
    toks = core.split()
    if not toks:
        return False
    tech = sum(
        1
        for t in toks
        if (TECH_CHAR_RX.search(t) or t.startswith("-"))
        and _ENUM_MARKER_RX.fullmatch(t) is None
    )
    return tech / len(toks) >= _TECH_SHARE


# ---------------------------------------------------------------- Secret 脱敏表
_BEARER_RX: Final = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_AIZA_RX: Final = re.compile(r"AIza[0-9A-Za-z_-]{10,}")
_API_KEY_RX: Final = re.compile(
    r"(?:api[_-]?key|x-api-key|token)[=:]\s*[\"']?\S+", re.IGNORECASE
)

_SK_STRICT_RX: Final = re.compile(r"sk-[A-Za-z0-9_-]{8,}")
_SK_WIDE_RX: Final = re.compile(r"sk-[A-Za-z0-9._-]{4,}")
_KEY_WIDE_RX: Final = re.compile(r"key-[A-Za-z0-9._-]{4,}")

#: 严档——错误文本脱敏（``scrub(..., strict=True)``）。
SECRET_PATTERNS: Final = [
    _BEARER_RX,
    _SK_STRICT_RX,
    _AIZA_RX,
    _API_KEY_RX,
]

#: 宽档——日志脱敏（``scrub(..., strict=False)`` / ``RedactFilter``）。
SECRET_LOG_PATTERNS: Final = [
    _BEARER_RX,
    _SK_WIDE_RX,
    _KEY_WIDE_RX,
    _AIZA_RX,
    _API_KEY_RX,
]


def scrub(text: str, api_key: str = "", *, strict: bool = False) -> str:
    """显式 key 值 + 已知 secret 形态抹除（``strict=True`` 走严档表，默认宽档日志表）。"""
    out = text
    if api_key:
        out = out.replace(api_key, "***")
    patterns = SECRET_PATTERNS if strict else SECRET_LOG_PATTERNS
    for rx in patterns:
        out = rx.sub("***", out)
    return out
