r"""``latex.reconstruct.sent_mark`` — 原生 PDF ``tlxs.<id>`` 句级跳转宏注入。

与 ``hjfy-pdflatex`` 及前端共享契约：
- ID 公式：``id = seq * 1000 + group_idx``（``seq >= 0``，``1 <= group_idx <= 999``）；
- 双侧对称：给定同一 ``(en_text, zh_text, sent_groups, seq)`` 与双侧展开器，
  ``en.pdf`` 与 ``zh.pdf`` 严格合并相同的花括号失衡邻组并发射相同的 ``\TlxSB{id}...\TlxSE{}`` 集合。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal

from texlate.core.sent_split import (
    MAX_SENT_GROUPS,
    TLXS_SEQ_STRIDE,
    normalize_sent_groups,
    trim_span,
)
from texlate.core.texscan import mask_tex
from texlate.latex.reconstruct.mark import (
    _NOINDENT_HEAD_RX,
    _is_safe_prose_head,
    _pending_arg,
    _split_tail_vmode_and_comment,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

MAX_TLXS_GROUPS: Final = MAX_SENT_GROUPS

_ESCAPE_OR_BRACE_RX: Final = re.compile(r"\\.|[{}]")
#: 组内禁止跨 TeX 段落、展示数学或块环境边界（``\par``、空行、``\[``/``\]``、``$$``、``\begin{``），
#: 以免 ``\pdfstartlink`` 被切入多段水平列表而导致 ``\pdfendlink`` 失配。
_INTERNAL_VMODE_RX: Final = re.compile(
    r"\\par(?![a-zA-Z@])|\n[ \t\r]*\n|\\\[|\\\]|\$\$|\\begin\{"
)


def tlxs_id(seq: int, group_idx: int) -> int:
    """计算全局唯一句组 ID：``seq * 1000 + group_idx``（``group_idx`` 1-based，上限 999）。"""
    return seq * TLXS_SEQ_STRIDE + group_idx


def _brace_delta_and_min(s: str) -> tuple[int, int]:
    r"""返回 ``mask_tex`` 后文本的 ``(净花括号深度, 最低运行深度)``（跳过转义 ``\\{``/``\\}``）。"""
    depth = 0
    min_depth = 0
    for m in _ESCAPE_OR_BRACE_RX.finditer(mask_tex(s)):
        tok = m.group(0)
        if tok == "{":
            depth += 1
        elif tok == "}":
            depth -= 1
            min_depth = min(min_depth, depth)
    return depth, min_depth


def _is_safe_tlxs_head(expanded_head: str) -> bool:
    r"""在 ``_is_safe_prose_head`` 基础上额外放行行内数学 ``$...$`` / ``\(...\)``（排除 ``$$`` 与 ``\[``）。"""
    if not expanded_head:
        return False
    if expanded_head.startswith("$"):
        return not expanded_head.startswith("$$")
    if expanded_head.startswith(r"\("):
        return True
    return _is_safe_prose_head(expanded_head)


def _valid_raw_groups(
    groups: Sequence[Sequence[int]] | None,
    en_len: int,
    zh_len: int,
) -> list[tuple[int, int, int, int]]:
    """校验传入句组边界单调且落在文本内；否则退回整块单组 ``[(0, en_len, 0, zh_len)]``。"""
    norm = normalize_sent_groups(groups, en_len=en_len, zh_len=zh_len, max_groups=None)
    if norm is not None:
        return [(ea, eb, za, zb) for ea, eb, za, zb in norm]
    return [(0, en_len, 0, zh_len)]


def _safe_span(
    text: str,
    lo: int,
    hi: int,
    expand_fn: Callable[[str], str],
) -> tuple[int, int] | None:
    r"""剥离首尾空白、前导 ``\\noindent``/``\\indent`` 与尾注/``\\par`` 并做安全起手校验。"""
    bounds = trim_span(text, lo, hi)
    if bounds is None:
        return None
    lo, hi = bounds
    if (m_no := _NOINDENT_HEAD_RX.match(text[lo:hi])) is not None:
        bounds = trim_span(text, lo + m_no.end(), hi)
        if bounds is None:
            return None
        lo, hi = bounds
    _core, ws_tail = _split_tail_vmode_and_comment(text[lo:hi])
    if ws_tail:
        bounds = trim_span(text, lo, hi - len(ws_tail))
        if bounds is None:
            return None
        lo, hi = bounds
    sub = text[lo:hi]
    if _pending_arg(sub) is not None:
        return None
    expanded = expand_fn(sub)
    if _INTERNAL_VMODE_RX.search(mask_tex(expanded)) or not _is_safe_tlxs_head(
        expanded.lstrip()
    ):
        return None
    return (lo, hi)


def compute_tlxs_groups(  # noqa: PLR0913, PLR0917 -- 双侧文本与展开器显式对称传入
    en_text: str,
    zh_text: str,
    sent_groups: Sequence[Sequence[int]] | None,
    seq: int,
    expand_en: Callable[[str], str],
    expand_zh: Callable[[str], str],
) -> list[tuple[int, int, int, int, int]]:
    """计算双侧共用的安全句组表 ``[(id, en_s, en_e, zh_s, zh_e), ...]``。

    展开后任一侧花括号失衡（或运行深度跌破 0）即与后续邻组自动合并；
    块尾仍失衡则放弃本块注标以保证 pdfTeX 零组错配；组数封顶 ``MAX_TLXS_GROUPS``。
    """
    raw = _valid_raw_groups(sent_groups, len(en_text), len(zh_text))
    merged: list[tuple[int, int, int, int]] = []
    cur_start: tuple[int, int] | None = None
    en_dep = zh_dep = 0
    en_min = zh_min = 0

    for ea, eb, za, zb in raw:
        if cur_start is None:
            cur_start = (ea, za)
        d_en, m_en = _brace_delta_and_min(expand_en(en_text[ea:eb]))
        d_zh, m_zh = _brace_delta_and_min(expand_zh(zh_text[za:zb]))
        en_min = min(en_min, en_dep + m_en)
        zh_min = min(zh_min, zh_dep + m_zh)
        en_dep += d_en
        zh_dep += d_zh
        if en_dep == 0 and zh_dep == 0:
            if en_min < 0 or zh_min < 0:
                return []
            merged.append((cur_start[0], eb, cur_start[1], zb))
            cur_start = None
            en_min = zh_min = 0

    if cur_start is not None or en_dep != 0 or zh_dep != 0:
        return []

    if len(merged) > MAX_TLXS_GROUPS:
        tail = merged[MAX_TLXS_GROUPS - 1 :]
        merged = [
            *merged[: MAX_TLXS_GROUPS - 1],
            (tail[0][0], tail[-1][1], tail[0][2], tail[-1][3]),
        ]

    out: list[tuple[int, int, int, int, int]] = []
    for ea, eb, za, zb in merged:
        en_sp = _safe_span(en_text, ea, eb, expand_en)
        zh_sp = _safe_span(zh_text, za, zb, expand_zh)
        if en_sp is None or zh_sp is None:
            continue
        out.append((tlxs_id(seq, len(out) + 1), en_sp[0], en_sp[1], zh_sp[0], zh_sp[1]))
    return out


def apply_tlxs_marks(
    text: str,
    groups: Sequence[tuple[int, int, int, int, int]],
    *,
    side: Literal["en", "zh"],
) -> str:
    r"""按逆序将 ``\\TlxSB{id}...\\TlxSE{}`` 写入指定语言侧的源串。"""
    if not groups:
        return text
    lo_idx, hi_idx = (1, 2) if side == "en" else (3, 4)
    out = text
    for g in reversed(groups):
        gid, lo, hi = g[0], g[lo_idx], g[hi_idx]
        out = f"{out[:lo]}\\TlxSB{{{gid}}}{out[lo:hi]}\\TlxSE{{}}{out[hi:]}"
    return out


__all__ = [
    "MAX_TLXS_GROUPS",
    "TLXS_SEQ_STRIDE",
    "apply_tlxs_marks",
    "compute_tlxs_groups",
    "tlxs_id",
]
