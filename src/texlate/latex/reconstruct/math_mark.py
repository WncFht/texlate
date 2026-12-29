r"""确定性公式锚点编号与 ``\TlxMB`` / ``\TlxME`` 标记正则。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.core.models import PH_RX
from texlate.core.texscan import BEGIN_DOC_RX, mask_tex
from texlate.latex.placeholder import CHUNK_RX

if TYPE_CHECKING:
    from texlate.latex.model import ScanResult

MATH_PH_RX: Final = re.compile(r"\[\[(?:MATH|DMATH)_\d+\]\]")
TLXM_OPEN_RX: Final = re.compile(r"\\TlxMB\{(\d+)\}")
TLXM_CLOSE_RX: Final = re.compile(r"\\TlxME\{(\d+)\}")


@dataclass(frozen=True, slots=True)
class MathMark:
    """单个公式占位符的跨双语稳定编号与归属元数据。"""

    mid: int
    seq: int
    tok: str
    display: int

    def as_row(self) -> tuple[int, int, str, int]:
        """导出可 JSON 序列化的四元组 ``(mid, seq, tok, display)``。"""
        return (self.mid, self.seq, self.tok, self.display)


def has_begin_document(vtex: str) -> bool:
    r"""判断源码在注释与 verbatim 遮盖后是否包含 ``\begin{document}``。"""
    return bool(vtex) and BEGIN_DOC_RX.search(mask_tex(vtex)) is not None


class _MathCollector:
    def __init__(self, res: ScanResult, *, mark_seq0: int, start_id: int) -> None:
        self.res = res
        self.mark_seq0 = mark_seq0
        self.next_id = start_id
        self.in_doc = not has_begin_document(res.vtex)
        self.entries: list[MathMark] = []
        self.mid_map: dict[tuple[int, str], int] = {}
        self.active: set[str] = set()

    def _register(self, cur_seq: int, tok: str) -> None:
        key = (cur_seq, tok)
        if key in self.mid_map:
            return
        self.mid_map[key] = self.next_id
        self.entries.append(
            MathMark(
                mid=self.next_id,
                seq=cur_seq,
                tok=tok,
                display=1 if tok.startswith("[[DMATH_") else 0,
            )
        )
        self.next_id += 1

    def _visit_token(self, tok: str, cur_seq: int) -> None:
        if MATH_PH_RX.fullmatch(tok) is not None:
            self._register(cur_seq, tok)
            return
        if tok in self.active:
            return
        cm = CHUNK_RX.fullmatch(tok)
        if cm is not None:
            idx = int(cm.group(1))
            if 0 <= idx < len(self.res.chunks):
                self.active.add(tok)
                self.walk(
                    self.res.chunks[idx].content, self.mark_seq0 + idx, check_doc=False
                )
                self.active.discard(tok)
            return
        sub = self.res.ph_map.get(tok)
        if sub is not None:
            self.active.add(tok)
            self.walk(sub, cur_seq, check_doc=False)
            self.active.discard(tok)

    def _advance_doc(self, literal: str) -> None:
        if not self.in_doc and BEGIN_DOC_RX.search(mask_tex(literal)) is not None:
            self.in_doc = True

    def walk(self, body: str, cur_seq: int, *, check_doc: bool) -> None:
        pos = 0
        for mm in PH_RX.finditer(body):
            if check_doc:
                self._advance_doc(body[pos : mm.start()])
            pos = mm.end()
            if not check_doc or self.in_doc:
                self._visit_token(mm.group(0), cur_seq)
        if check_doc:
            self._advance_doc(body[pos:])


def collect_math_marks(
    res: ScanResult,
    *,
    mark_seq0: int = 0,
    start_id: int = 1,
) -> tuple[list[MathMark], dict[tuple[int, str], int], int]:
    r"""按源 AST 顺序为 ``MATH``/``DMATH`` 分配双侧共享的单调整数 ``mid``。

    ``seq`` 为所属分块全局序号（``mark_seq0 + chunk_id``），顶层独立展示公式记 ``-1``。
    仅在存在 ``\begin{document}`` 时跳过其前导定义区中的占位符。
    """
    collector = _MathCollector(res, mark_seq0=mark_seq0, start_id=start_id)
    for piece in res.pieces:
        collector.walk(piece.text, -1, check_doc=True)
    return collector.entries, collector.mid_map, collector.next_id


__all__ = [
    "MATH_PH_RX",
    "TLXM_CLOSE_RX",
    "TLXM_OPEN_RX",
    "MathMark",
    "collect_math_marks",
    "has_begin_document",
]
