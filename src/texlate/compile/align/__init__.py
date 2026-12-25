"""L1 PDF 双语对位收口包（named-dest 锚点链 + seq 级精确位置对位）。

合并原顶层 ``texlate.align`` 与 ``texlate.server.seqpos`` 至 ``compile`` 层，
静态导出零 PEP 562 门面；CLI 与 Server 共用同一实现。
"""

from __future__ import annotations

from texlate.compile.align.assemble import (
    SEQPOS_CACHE_VERSION,
    _interp_t,
    compute_seqpos,
    seqpos_for_build,
    seqpos_for_task,
)
from texlate.compile.align.landmarks import (
    build_alignment,
    extract_landmarks,
)
from texlate.compile.align.match import (
    _match_side,
    _offset_at,
    _sm_cov,
)
from texlate.compile.align.stream import (
    _bdc_seq,
    _char_stream,
    _font_cache_ctx,
    _norm_chars,
    _reading_order,
    _tex_strip,
)

__all__ = [
    "SEQPOS_CACHE_VERSION",
    "_bdc_seq",
    "_char_stream",
    "_font_cache_ctx",
    "_interp_t",
    "_match_side",
    "_norm_chars",
    "_offset_at",
    "_reading_order",
    "_sm_cov",
    "_tex_strip",
    "build_alignment",
    "compute_seqpos",
    "extract_landmarks",
    "seqpos_for_build",
    "seqpos_for_task",
]
