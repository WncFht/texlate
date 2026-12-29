r"""``latex.segmenter._common.util``: 杂项常量与切点 helper。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.latex.macro_table import parse_argspec
from texlate.latex.model import PhType
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import CHUNK_MAX

if TYPE_CHECKING:
    from texlate.latex.model import ArgSpec

_LEAD_WS_RX = re.compile(r"\s*")
_TRAIL_WS_RX = re.compile(r"\s*$")

_PROTECT_TYP = {
    "includegraphics": PhType.GRAPHICS,
    "url": PhType.URL,
    "path": PhType.URL,
    "label": PhType.LABEL,
    "bibliography": PhType.BIB,
    "bibliographystyle": PhType.BIB,
    "bibitem": PhType.BIB,
}

_CHUNK_SPEC_CACHE: dict[str, list[ArgSpec]] = {}


def _chunk_spec_cached(spec_str: str) -> list[ArgSpec]:
    if spec_str not in _CHUNK_SPEC_CACHE:
        _CHUNK_SPEC_CACHE[spec_str] = parse_argspec(spec_str)
    return _CHUNK_SPEC_CACHE[spec_str]


_COMMENT_GAP_RX = re.compile(r"%[^\n]*")
_ARG_COMMENT_RX = re.compile(r"\\.|%[^\n]*")

_GRP_SCAN_CAP = 4000
# 仅纯控制流 marker 允许留在展开组内，其余改宏表的副作用 marker 会使整组回退 literal
_GRP_FLOW_TAGS = ("input:", "input_tag:", "endinput", "if:", "fi:")


def _pick_cut(s: str, i: int, hard: int) -> int:  # noqa: C901 -- chunk cut-point priority chain
    window = s[i:hard]
    cut = -1
    for m in PH_RX.finditer(window):
        cut = m.end()
    if cut <= 0:
        ws = window.rfind("\n\n")
        if ws > 0:
            cut = ws + 2
    if cut <= 0:
        for ch in (". ", "} ", " "):
            ws = window.rfind(ch)
            if ws > CHUNK_MAX // 2:
                cut = ws + len(ch)
                break
    if cut <= 0:
        # 切到横跨 hard 的占位符尾后，避免腰斩占位符
        cut = hard - i
        for m in PH_RX.finditer(s, i):
            if m.start() >= hard:
                break
            if m.end() > hard:
                cut = m.end() - i
                break
    return cut
