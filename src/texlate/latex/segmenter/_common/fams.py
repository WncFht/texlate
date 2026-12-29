r"""``latex.segmenter._common.fams``: 分派族表与行判据谓词。"""

from __future__ import annotations

from texlate.latex.model import PhType
from texlate.latex.tables import (
    ACCENT_CHARS,
    BOUNDARY_NAMES,
    BOX_TAIL_NAMES,
    CHUNK_ARG_NAMES,
    CITE_NAMES,
    COND_RX,
    DIMEN_TAIL_KIND,
    FONT_SWITCHES,
    INLINE_LITERAL_CMDS,
    INPUT_SCAN_CMDS,
    PAIR_BLOCK_ALL,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    REF_NAMES,
    TRANSPARENT_HEAD_SPEC,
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

# None 表示动态行（由宏表/argspec/探针裁决）
_FAM_BIND: dict[str, object] = {
    "verb": _VERB_LIKE,
    "env": _ENV_CS,
    "cite-ref": _cite_ref_type,
    "protect": PROTECT_NAMES,
    "href": "href",
    "hyperref": "hyperref",
    "input-scan": INPUT_SCAN_CMDS,
    "chunk-arg": CHUNK_ARG_NAMES,
    "protect-block": PROTECT_BLOCK_NAMES,
    "transparent-head": TRANSPARENT_HEAD_SPEC,
    "box-tail": BOX_TAIL_NAMES,
    "transparent": TRANSPARENT_NAMES,
    "boundary": BOUNDARY_NAMES,
    "endinput": "endinput",
    "cond": COND_RX.match,
    "math-open": _MATH_OPEN_CS,
    "math-close": _MATH_CLOSE_CS,
    "math-delim": _MATH_DELIM_CS,
    "bsbs": "\\",
    "accent": _accent_cs,
    "inline-literal": _inline_lit_cs,
    "macro": None,
    "env-macro": None,
    "opaque": None,
    "pair-block": PAIR_BLOCK_ALL,
    "argspec": None,
    "keyarg": None,
    "tail": DIMEN_TAIL_KIND,
    "unknown": None,
    "probe": None,
}


def _fams(*order: str) -> tuple[tuple[str, object], ...]:
    return tuple((tag, _FAM_BIND[tag]) for tag in order)
