r"""原生 PDF ``tlxs.<id>`` 句级跳转宏注入。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal

from texlate.core.models import PH_RX, normalize_kind
from texlate.core.sent_split import (
    MAX_SENT_GROUPS,
    TLXS_SEQ_STRIDE,
    normalize_sent_groups,
    split_en_source,
    trim_span,
)
from texlate.core.texscan import TexMask, is_escaped_bs
from texlate.latex.reconstruct.mark import (
    _MARK_MOVING_CTX,
    _MARK_SKIP_CTX,
    _NOINDENT_HEAD_RX,
    _is_safe_prose_head,
    _pending_arg,
    _split_tail_vmode_and_comment,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

MAX_TLXS_GROUPS: Final = MAX_SENT_GROUPS
#: ``tlxs.*`` 句级锚点禁标上下文单源集合（``resolve_chunk_tlxs_groups`` 与 ``core.py`` 共用）。
TLXS_NON_PROSE_CTX: Final[frozenset[str]] = (
    _MARK_MOVING_CTX | _MARK_SKIP_CTX | frozenset({"table_text"})
)

_BRACE_CHAR_RX: Final = re.compile(r"[{}]")
# 组内禁跨段落/展示数学/块环境界，防 \pdfstartlink 与 \pdfendlink 失配
_INTERNAL_VMODE_RX: Final = re.compile(
    r"\\par(?![a-zA-Z@])|\n[ \t\r]*\n|\\\[|\\\]|\$\$|\\begin\{"
)


def tlxs_id(seq: int, group_idx: int) -> int:
    """计算全局句组 ID。"""
    return seq * TLXS_SEQ_STRIDE + group_idx


def _brace_delta_and_min(s: str) -> tuple[int, int]:
    masked = TexMask.build(s).masked
    depth = min_depth = 0
    for m in _BRACE_CHAR_RX.finditer(masked):
        if is_escaped_bs(masked, m.start()):
            continue
        depth += 1 if m.group(0) == "{" else -1
        min_depth = min(min_depth, depth)
    return depth, min_depth


def _is_safe_tlxs_head(expanded_head: str) -> bool:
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
    if _INTERNAL_VMODE_RX.search(
        TexMask.build(expanded).masked
    ) or not _is_safe_tlxs_head(expanded.lstrip()):
        return None
    return (lo, hi)


def compute_tlxs_groups(  # noqa: PLR0913, PLR0917 -- symmetric EN/ZH inputs and expanders
    en_text: str,
    zh_text: str,
    sent_groups: Sequence[Sequence[int]] | None,
    seq: int,
    expand_en: Callable[[str], str],
    expand_zh: Callable[[str], str],
) -> list[tuple[int, int, int, int, int]]:
    """计算双侧共用的安全句组表；任一侧失衡则合并邻组，块尾仍失衡则放弃注标。"""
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


def expand_ph_map(text: str, ph_map: Mapping[str, str]) -> str:
    """递归展开占位符映射（带环检测与展开预算，防止嵌套爆破）。"""
    if not ph_map or "[[" not in text:
        return text
    rem = len(ph_map) * 2 + 16

    def _sub(seg: str, seen: frozenset[str]) -> str:
        def _repl(m: re.Match[str]) -> str:
            nonlocal rem
            tok = m.group(0)
            if rem <= 0 or tok in seen or tok not in ph_map:
                return tok
            rem -= 1
            return _sub(ph_map[tok], seen | {tok})

        return PH_RX.sub(_repl, seg)

    return _sub(text, frozenset())


def compute_en_atomic_groups(
    en_text: str,
    kind: str,
    seq: int,
    expand_en: Callable[[str], str],
) -> list[tuple[int, int, int]]:
    """计算原文按句确定性 ``tlxs.<id>`` 区间（零译文依赖，超上限尾折并，序号固定为 1-based）。"""
    raw = split_en_source(en_text, kind)
    if not raw:
        return []
    merged: list[tuple[int, int]] = []
    cur_start: int | None = None
    dep = min_dep = 0
    for ea, eb in raw:
        if cur_start is None:
            cur_start = ea
        d_en, m_en = _brace_delta_and_min(expand_en(en_text[ea:eb]))
        min_dep = min(min_dep, dep + m_en)
        dep += d_en
        if dep == 0:
            if min_dep < 0:
                return []
            merged.append((cur_start, eb))
            cur_start = None
            min_dep = 0
    if cur_start is not None or dep != 0:
        return []
    if len(merged) > MAX_TLXS_GROUPS:
        tail = merged[MAX_TLXS_GROUPS - 1 :]
        merged = [*merged[: MAX_TLXS_GROUPS - 1], (tail[0][0], tail[-1][1])]
    out: list[tuple[int, int, int]] = []
    for ea, eb in merged:
        en_sp = _safe_span(en_text, ea, eb, expand_en)
        if en_sp is None:
            continue
        out.append((tlxs_id(seq, len(out) + 1), en_sp[0], en_sp[1]))
    return out


def resolve_chunk_tlxs_groups(  # noqa: PLR0913, PLR0917 -- symmetric EN/ZH inputs and expanders
    en_text: str,
    zh_text: str | None,
    ctx: str,
    sent_groups: Sequence[Sequence[int]] | None,
    seq: int,
    expand_en: Callable[[str], str],
    expand_zh: Callable[[str], str] | None = None,
) -> list[tuple[int, int, int, int, int]]:
    """无状态单源解析分块 ``tlxs.<id>`` 句组（供 ``reconstruct`` 与 ``artifacts`` 共用）。

    - 非散文上下文或空源串返回 ``[]``；
    - ``zh_text is None`` 表示原文回退块，复用 ``compute_en_atomic_groups`` 发射稠密 1-based 原子句标；
    - ``zh_text == ""`` 返回 ``[]``；缺 ``sent_groups`` 的译块直接回落整块单组。
    """
    if not en_text or ctx.lower() in TLXS_NON_PROSE_CTX:
        return []
    if zh_text is None:
        atoms = compute_en_atomic_groups(en_text, normalize_kind(ctx), seq, expand_en)
        return [(gid, lo, hi, lo, hi) for gid, lo, hi in atoms]
    if not zh_text:
        return []
    return compute_tlxs_groups(
        en_text, zh_text, sent_groups, seq, expand_en, expand_zh or expand_en
    )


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
    "TLXS_NON_PROSE_CTX",
    "TLXS_SEQ_STRIDE",
    "apply_tlxs_marks",
    "compute_en_atomic_groups",
    "compute_tlxs_groups",
    "expand_ph_map",
    "resolve_chunk_tlxs_groups",
    "tlxs_id",
]
