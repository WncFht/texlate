"""L1 PDF 双语对位收口包（named-dest 锚点链 + seq 级精确位置对位）。

合并原顶层 ``texlate.align`` 与 ``texlate.server.seqpos`` 至 ``compile`` 层，
静态导出；CLI 与 Server 共用同一实现。
"""

from __future__ import annotations

from texlate.compile.align.assemble import (
    SEQPOS_CACHE_VERSION,
    BuildAlignResult,
    align_for_build,
    compute_seqpos,
    sentmap_absent_in_fresh_cache,
)
from texlate.compile.align.landmarks import (
    build_alignment,
    extract_landmarks,
)
from texlate.compile.align.native import pdf_has_native_tlxs
from texlate.compile.align.sentmap import (
    SENTMAP_VERSION,
    align_chunk_sentences,
    build_sentmap,
    split_en_source,
    split_zh_source,
)
from texlate.compile.align.stream import (
    CharStream,
    CharStreamGeom,
    LineGeom,
    RawChar,
)

__all__ = [
    "SENTMAP_VERSION",
    "SEQPOS_CACHE_VERSION",
    "BuildAlignResult",
    "CharStream",
    "CharStreamGeom",
    "LineGeom",
    "RawChar",
    "align_chunk_sentences",
    "align_for_build",
    "build_alignment",
    "build_sentmap",
    "compute_seqpos",
    "extract_landmarks",
    "pdf_has_native_tlxs",
    "sentmap_absent_in_fresh_cache",
    "split_en_source",
    "split_zh_source",
]
