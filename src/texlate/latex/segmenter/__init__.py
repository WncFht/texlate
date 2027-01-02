r"""Segmenter: ``next_expanded()`` 统一游标单内核消费者。"""

from __future__ import annotations

from texlate.latex.gullet import Gullet
from texlate.latex.model import ScanResult, ScanState
from texlate.latex.placeholder import PlaceholderIssuer

from .core import _Core
from .dispatch import _Dispatch
from .env import _Env
from .prose_mine import _ProseMine
from .util import _doc_begin_of

__all__ = ["Segmenter", "parse_tex", "scan_tex"]


class Segmenter(_Core, _Dispatch, _Env, _ProseMine):
    r"""token 流 → pieces/chunks，单遍正向且不抛异常。"""


def scan_tex(g: Gullet, *, front_matter: frozenset[str] = frozenset()) -> ScanResult:
    r"""消费 ``g`` 的展开流并产 ``ScanResult``。"""
    state = ScanState(
        issuer=PlaceholderIssuer(),
        ph_map={},
        chunks=[],
        macros=g.macros,
        inputs=[],
        warnings=[],
        front_matter=front_matter,
    )
    seg = Segmenter(state)
    seg.scan(
        g,
        g.file_texts,
        doc_begin=_doc_begin_of(g.file_texts[0]) if g.file_texts else -1,
    )
    return ScanResult(
        protected_tex="".join(p.text for p in seg.pieces),
        chunks=state.chunks,
        ph_map=state.ph_map,
        macros=state.macros,
        pieces=seg.pieces,
        inputs=state.inputs,
        warnings=[*state.warnings, *g.warnings],
        vtex=seg.vt.text(),
        ph_reserved=state.ph_reserved,
        input_dyn=state.input_dyn,
        doc_begin=seg._doc_vpos,  # noqa: SLF001 -- 包内入口读取 Segmenter 扫描记录
        ph_meta=state.ph_meta,
    )


def parse_tex(tex: str, *, front_matter: frozenset[str] = frozenset()) -> ScanResult:
    r"""``tex`` 文本 → ``ScanResult``（无 root，不解析 ``\input``）。"""
    return scan_tex(Gullet(tex), front_matter=front_matter)
