"""PDF 双语对位导出（named-dest 锚点链与句/段级位置对位）。"""

from __future__ import annotations

from texlate.compile.align.assemble import (
    SEQPOS_CACHE_VERSION,
    BuildAlignResult,
    align_for_build,
    compute_seqpos,
    read_align_cache_fast,
    sentmap_absent_in_fresh_cache,
)
from texlate.compile.align.geomap import (
    GEOMAP_VERSION,
    build_geomap_v2,
    pair_pos_rects,
    parse_pos_sidecar,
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
    "GEOMAP_VERSION",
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
    "build_geomap_v2",
    "build_sentmap",
    "compute_seqpos",
    "extract_landmarks",
    "pair_pos_rects",
    "parse_pos_sidecar",
    "pdf_has_native_tlxs",
    "read_align_cache_fast",
    "sentmap_absent_in_fresh_cache",
    "split_en_source",
    "split_zh_source",
]
