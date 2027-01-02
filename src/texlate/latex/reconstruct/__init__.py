r"""splice 重建 + DAG 递归展开 + validate（14 个公开 API）。"""

from __future__ import annotations

from texlate.latex.reconstruct.core import (
    ReconstructResult,
    make_snippet_expander,
    reconstruct,
    reconstruct_doc,
    reconstruct_with_spans,
)
from texlate.latex.reconstruct.emit import splice_emit_issues
from texlate.latex.reconstruct.mark import seq_mark_issues, strip_seq_marks
from texlate.latex.reconstruct.math_mark import MathMark, collect_math_marks
from texlate.latex.reconstruct.sent_mark import resolve_chunk_tlxs_groups
from texlate.latex.reconstruct.validate import (
    TranslationVerdict,
    validate_result,
    validate_translation,
)

__all__ = [
    "MathMark",
    "ReconstructResult",
    "TranslationVerdict",
    "collect_math_marks",
    "make_snippet_expander",
    "reconstruct",
    "reconstruct_doc",
    "reconstruct_with_spans",
    "resolve_chunk_tlxs_groups",
    "seq_mark_issues",
    "splice_emit_issues",
    "strip_seq_marks",
    "validate_result",
    "validate_translation",
]
