r"""确定性公式锚点编号、``\TlxMB``/``\TlxME``/``\TlxDE``/``\TlxDM`` 标记正则与内锚注入。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.core.models import PH_RX
from texlate.latex.model import SiteFlags
from texlate.latex.placeholder import CHUNK_RX
from texlate.latex.segmenter.surface import dmath_inner_mark_pos

if TYPE_CHECKING:
    from texlate.latex.model import PhMeta, ScanResult

MATH_PH_RX: Final = re.compile(r"\[\[(?:MATH|DMATH)_\d+\]\]")
TLXM_OPEN_RX: Final = re.compile(r"\\TlxMB\{(\d+)\}")
TLXM_CLOSE_RX: Final = re.compile(r"\\Tlx(?:ME|DE)\{(\d+)\}")
TLXM_INNER_RX: Final = re.compile(r"\\TlxDM\{(\d+)\}")


@dataclass(frozen=True, slots=True)
class MathMark:
    """单个公式占位符的跨双语稳定编号、归属与展开源码。"""

    mid: int
    seq: int
    tok: str
    display: int
    tex: str

    def as_row(self) -> tuple[int, int, str, int, str]:
        """导出可 JSON 序列化的五元组 ``(mid, seq, tok, display, tex)``。"""
        return (self.mid, self.seq, self.tok, self.display, self.tex)


def inject_display_inner_mark(
    expanded_dmath: str, mid: int, *, meta: PhMeta | None = None
) -> str:
    r"""在标准展示公式首行安全位置注入单枚 ``\TlxDM{mid}``；优先 O(1) 直读 ``PhMeta``。"""
    if meta is not None:
        if meta.is_subequations or meta.inner_start < 0:
            return expanded_dmath
        pos = meta.inner_start
    else:
        pos = dmath_inner_mark_pos(expanded_dmath)
        if pos < 0:
            return expanded_dmath
    return f"{expanded_dmath[:pos]}\\TlxDM{{{mid}}}{expanded_dmath[pos:]}"


def _expand_plain(
    res: ScanResult,
    tok: str,
    memo: dict[str, str],
    active: set[str],
) -> str:
    if tok in memo:
        return memo[tok]
    if tok in active:
        return tok
    body = res.ph_map.get(tok)
    if body is None:
        cm = CHUNK_RX.fullmatch(tok)
        idx = int(cm.group(1)) if cm is not None else -1
        if 0 <= idx < len(res.chunks):
            body = res.chunks[idx].content
        else:
            return tok
    active.add(tok)
    out = PH_RX.sub(lambda m: _expand_plain(res, m.group(0), memo, active), body)
    active.discard(tok)
    memo[tok] = out
    return out


def _follow_math_child(
    res: ScanResult,
    tok: str,
    cur_seq: int,
    mark_seq0: int,
) -> tuple[str, int] | None:
    cm = CHUNK_RX.fullmatch(tok)
    if cm is not None:
        idx = int(cm.group(1))
        if 0 <= idx < len(res.chunks):
            return res.chunks[idx].content, mark_seq0 + idx
        return None
    sub = res.ph_map.get(tok)
    return (sub, cur_seq) if sub is not None else None


def collect_math_marks(
    res: ScanResult,
    *,
    mark_seq0: int = 0,
    start_id: int = 1,
) -> tuple[list[MathMark], dict[tuple[int, str], int], int]:
    r"""按源 AST 顺序为 ``MATH``/``DMATH`` 分配双侧共享的单调整数 ``mid`` 并展开源码。

    直读 ``ScanResult.doc_begin`` 与 ``Piece.flags``（零循环导入、零全文正则重扫）。
    """
    entries: list[MathMark] = []
    mid_map: dict[tuple[int, str], int] = {}
    memo: dict[str, str] = {}
    active: set[str] = set()
    walk_active: set[str] = set()
    next_id = start_id

    def visit(body: str, cur_seq: int) -> None:
        nonlocal next_id
        for mm in PH_RX.finditer(body):
            tok = mm.group(0)
            if MATH_PH_RX.fullmatch(tok) is not None:
                key = (cur_seq, tok)
                if key not in mid_map:
                    mid_map[key] = next_id
                    entries.append(
                        MathMark(
                            mid=next_id,
                            seq=cur_seq,
                            tok=tok,
                            display=1 if tok.startswith("[[DMATH_") else 0,
                            tex=_expand_plain(res, tok, memo, active).strip(),
                        )
                    )
                    next_id += 1
                continue
            if tok in walk_active:
                continue
            nxt = _follow_math_child(res, tok, cur_seq, mark_seq0)
            if nxt is not None:
                walk_active.add(tok)
                visit(*nxt)
                walk_active.discard(tok)

    doc_begin = res.doc_begin
    for piece in res.pieces:
        if doc_begin >= 0 and (
            piece.flags & SiteFlags.IN_PREAMBLE or piece.span.end <= doc_begin
        ):
            continue
        visit(piece.text, -1)
    return entries, mid_map, next_id


__all__ = [
    "MATH_PH_RX",
    "TLXM_CLOSE_RX",
    "TLXM_INNER_RX",
    "TLXM_OPEN_RX",
    "MathMark",
    "collect_math_marks",
    "inject_display_inner_mark",
]
