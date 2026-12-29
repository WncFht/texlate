r"""等长遮盖视图与 TeX 括号配对/回放编辑原语。"""

from __future__ import annotations

from texlate.core.texscan import (
    _NL_RX,
    mask_comments,
    mask_tex,
)
from texlate.core.text import apply_edits as _apply_edits
from texlate.latex.chars import match_brace

TEX_SOURCE_SUFFIXES = {".tex", ".sty", ".cls", ".cfg", ".def", ".clo", ".fd", ".ltx"}


def without_comments(text: str) -> str:
    r"""等长剥除行内 ``%`` 注释（不处理 verbatim 环境）。"""
    return mask_comments(text)


def visible_tex(text: str, *, mask_comment_environments: bool = True) -> str:
    r"""返回注释与逐字环境的等长空格遮盖视图（保持行号与 offset）。"""
    return mask_tex(text, mask_dead=mask_comment_environments)


def group_end(s: str, pos: int) -> int:
    r"""返回 ``s[pos]`` 处 ``{``/``[`` 配对闭符后一位；未配对返回 ``len(s)``。"""
    if pos >= len(s) or s[pos] not in "[{":
        return pos
    e = match_brace(s, pos, openers="[{", nest="{", eol=_NL_RX)
    return len(s) if e is None else e


def apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    """逆序回放 `(start, end, replacement)` 编辑列表；删除类编辑补回换行保行号。"""
    return _apply_edits(text, edits, preserve_lines=True)
