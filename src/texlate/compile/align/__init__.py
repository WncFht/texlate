"""PDF 双语对位导出（named-dest 锚点链、``geomap v2`` 旁车装配与单调插值兜底）。"""

from __future__ import annotations

from texlate.compile.align.assemble import (
    SEQPOS_CACHE_VERSION,
    BuildAlignResult,
    align_for_build,
    read_align_cache_fast,
    read_sentmap_state,
    sentmap_absent_in_fresh_cache,
)
from texlate.compile.align.fallback import interpolate_seqpos
from texlate.compile.align.geomap import (
    GEOMAP_VERSION,
    POS_EN_ATOMIC_HEADER,
    PairedPos,
    assemble_geomap_v2,
    build_geomap_v2,
    load_paired_pos,
    pair_pos_rects,
    parse_pos_sidecar,
    parse_pos_sidecar_with_mode,
    pos_covers_chunks,
    seqpos_from_pos,
)
from texlate.compile.align.landmarks import (
    build_alignment,
    extract_landmarks,
)

__all__ = [
    "GEOMAP_VERSION",
    "POS_EN_ATOMIC_HEADER",
    "SEQPOS_CACHE_VERSION",
    "BuildAlignResult",
    "PairedPos",
    "align_for_build",
    "assemble_geomap_v2",
    "build_alignment",
    "build_geomap_v2",
    "extract_landmarks",
    "interpolate_seqpos",
    "load_paired_pos",
    "pair_pos_rects",
    "parse_pos_sidecar",
    "parse_pos_sidecar_with_mode",
    "pos_covers_chunks",
    "read_align_cache_fast",
    "read_sentmap_state",
    "sentmap_absent_in_fresh_cache",
    "seqpos_from_pos",
]
