r"""``latex.segmenter.common.fams``: 分派族表与行判据谓词。"""

from __future__ import annotations

from texlate.latex.model import PhType
from texlate.latex.tables import (
    ACCENT_CHARS,
    CITE_NAMES,
    FONT_SWITCHES,
    INLINE_LITERAL_CMDS,
    REF_NAMES,
    TRANSPARENT_NAMES,
)

# 不含 parbox 等多参命令（正文非首参）
_MATH_TEXTARG_OPT_CAP = 2
_MATH_TEXTARG = frozenset(
    {
        "text",
        "intertext",
        "shortintertext",
        "mbox",
        "hbox",
        "fbox",
        "makebox",
        "framebox",
        "emph",
        "textnormal",
        "textrm",
        "textit",
        "textbf",
        "textsf",
        "texttt",
        "textsc",
        "textsl",
        "textup",
        "textmd",
    }
)


def _cite_ref_type(name: str) -> PhType | None:
    # 排除 href/hyperref，避免 *ref 后缀规则把其可译 text 参吞进 [[REF]]
    if name in CITE_NAMES or name.startswith("cite"):
        return PhType.CITE
    if name in REF_NAMES or (
        name.endswith("ref")
        and name not in TRANSPARENT_NAMES
        and name not in ("href", "hyperref")
    ):
        return PhType.REF
    return None


def _accent_cs(name: str) -> bool:
    return len(name) == 1 and name in ACCENT_CHARS


def _inline_lit_cs(name: str) -> bool:
    return (
        name in INLINE_LITERAL_CMDS
        or name in FONT_SWITCHES
        or (len(name) == 1 and not name.isalpha())
    )


_VERB_LIKE = ("verb", "verb*", "lstinline")
_ENV_CS = ("begin", "end")
_MATH_OPEN_CS = ("[", "(")
_MATH_CLOSE_CS = ("]", ")")
_MATH_DELIM_CS = ("[", "(", "]", ")")
