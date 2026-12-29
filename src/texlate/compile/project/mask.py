r"""``texlate.compile.contracts`` 遮盖与编辑原语的静态重导出入口。"""

from __future__ import annotations

from texlate.compile.contracts import (
    TEX_SOURCE_SUFFIXES,
    apply_edits,
    group_end,
    visible_tex,
    without_comments,
)

__all__ = [
    "TEX_SOURCE_SUFFIXES",
    "apply_edits",
    "group_end",
    "visible_tex",
    "without_comments",
]
