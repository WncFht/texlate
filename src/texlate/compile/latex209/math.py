r"""LaTeX 2.09 数学域字体开关归一与裸 ``\cite`` 的 ``\mbox`` 包裹。"""

from __future__ import annotations

import re
from typing import Final

from texlate.compile.project.mask import apply_edits, group_end, visible_tex
from texlate.core.texscan import CMD_BOUNDARY, cs_events_spans
from texlate.latex.model import ws_skip

# \sl/\sc/\slshape/\scshape 无单义数学字母对应，保守不转
_MATH_SWITCH_209: Final = {
    "em": "mathit",
    "it": "mathit",
    "bf": "mathbf",
    "bfseries": "mathbf",
    "itshape": "mathit",
    "rmfamily": "mathrm",
    "sffamily": "mathsf",
    "ttfamily": "mathtt",
}

_MATH_SWITCH_RE: Final = re.compile(
    r"(?<!\\)\{[^\S\n]*\\(bfseries|itshape|rmfamily|sffamily|ttfamily|em|it|bf)"
    + CMD_BOUNDARY
)

# natbib 未定义引用标记含裸 \bfseries，数学域须裹 \mbox{}
_MATH_CITE_CS_209: Final = (
    "citefullauthor",
    "citeyearpar",
    "citeauthor",
    "Citeauthor",
    "citetalias",
    "citepalias",
    "citeyear",
    "citealt",
    "citealp",
    "citenum",
    "Citealt",
    "Citealp",
    "citep",
    "citet",
    "Citep",
    "Citet",
    "cite",
)

_MATH_CITE_RE: Final = re.compile(
    r"\\(" + "|".join(_MATH_CITE_CS_209) + r")" + CMD_BOUNDARY
)

_MATH_ENVS_209: Final = frozenset(
    {
        "math",
        "displaymath",
        "mathdisplay",
        "equation",
        "equation*",
        "eqnarray",
        "eqnarray*",
        "gather",
        "gather*",
        "align",
        "align*",
        "flalign",
        "flalign*",
        "multline",
        "multline*",
        "alignat",
        "alignat*",
        "xalignat",
        "xalignat*",
        "xxalignat",
        "gathered",
        "aligned",
        "alignedat",
        "split",
        "multlined",
        "IEEEeqnarray",
        "IEEEeqnarray*",
        "dmath",
        "dmath*",
        "dgroup",
        "dgroup*",
    }
)

_MATH_ENV_RE: Final = re.compile(
    r"\\(begin|end)\{("
    + "|".join(re.escape(n) for n in sorted(_MATH_ENVS_209, key=len, reverse=True))
    + r")\}"
)

_TEXTARG_CS_209: Final = {
    "mbox": 1,
    "fbox": 1,
    "makebox": 1,
    "framebox": 1,
    "raisebox": 2,
    "parbox": 2,
    "sbox": 1,
    "savebox": 1,
    "hbox": 1,
    "vbox": 1,
    "vtop": 1,
    "text": 1,
    "textrm": 1,
    "textsf": 1,
    "texttt": 1,
    "textmd": 1,
    "textbf": 1,
    "textup": 1,
    "textit": 1,
    "textsl": 1,
    "textsc": 1,
    "textnormal": 1,
    "emph": 1,
    "intertext": 1,
    "shortintertext": 1,
}

_TEXTARG_CS_RE: Final = re.compile(
    r"\\("
    + "|".join(sorted(_TEXTARG_CS_209, key=len, reverse=True))
    + r")"
    + CMD_BOUNDARY
)

_BOXREG_CS_209: Final = frozenset({"sbox", "savebox"})
_BOXREG_RE: Final = re.compile(r"\s*\\[a-zA-Z@]+\*?")
_BOXSPEC_CS_209: Final = frozenset({"hbox", "vbox", "vtop"})
_BOXSPEC_RE: Final = re.compile(
    r"\s*(?:to|spread)(?![a-zA-Z])\s*"
    r"(?:\\[a-zA-Z@]+\*?|[-+]?(?:\d+\.?\d*|\.\d+)\s*[a-zA-Z]{1,3})"
)


def _math_env_spans(vis: str) -> list[tuple[int, int]]:
    stack: dict[str, list[int]] = {}
    spans: list[tuple[int, int]] = []
    for m in _MATH_ENV_RE.finditer(vis):
        kind, name = m.group(1), m.group(2)
        if kind == "begin":
            stack.setdefault(name, []).append(m.start())
        elif stack.get(name):
            spans.append((stack[name].pop(), m.end()))
    return spans


def _textarg_spans(vis: str, pos: int, name: str) -> list[tuple[int, int]]:
    i = pos
    if name in _BOXREG_CS_209:
        m = _BOXREG_RE.match(vis, i)
        if m is not None:
            i = m.end()
    if name in _BOXSPEC_CS_209:
        m = _BOXSPEC_RE.match(vis, i)
        if m is not None:
            i = m.end()
    spans: list[tuple[int, int]] = []
    while len(spans) < _TEXTARG_CS_209[name]:
        i = ws_skip(vis, i)
        if i >= len(vis) or vis[i] not in "[{":
            break
        e = group_end(vis, i)
        if e <= i:
            break
        if vis[i] == "{":
            spans.append((i, e))
        i = e
    return spans


def _innermost(
    regions: list[tuple[int, int, str]], pos: int
) -> tuple[int, int, str] | None:
    best: tuple[int, int, str] | None = None
    for a, b, mode in regions:
        if a <= pos < b and (best is None or b - a < best[1] - best[0]):
            best = (a, b, mode)
    return best


def _cite_call_end(vis: str, pos: int) -> int:
    i = pos
    n = len(vis)
    for _ in range(3):
        i = ws_skip(vis, i)
        if i < n and vis[i] == "*":
            i += 1
            continue
        if i < n and vis[i] == "[":
            e = group_end(vis, i)
            if e <= i:
                return -1
            i = e
            continue
        break
    i = ws_skip(vis, i)
    if i >= n or vis[i] != "{":
        return -1
    e = group_end(vis, i)
    return e if e > i else -1


def _math_regions(vis: str) -> list[tuple[int, int, str]]:
    _, dollar_spans = cs_events_spans(vis)
    spans = dollar_spans + _math_env_spans(vis)
    if not spans:
        return []
    regions: list[tuple[int, int, str]] = [(a, b, "m") for a, b in spans]
    for m in _TEXTARG_CS_RE.finditer(vis):
        regions.extend((a, b, "t") for a, b in _textarg_spans(vis, m.end(), m.group(1)))
    return regions


def _cite_mbox_edits(
    vis: str, regions: list[tuple[int, int, str]]
) -> tuple[list[tuple[int, int, str]], int]:
    # 同位插入按生成序预拼，防相邻 \cite{a}\cite{b} 的 '}' 与 '\mbox{' 乱序
    inserts: dict[int, list[str]] = {}
    n = 0
    for m in _MATH_CITE_RE.finditer(vis):
        inner = _innermost(regions, m.start())
        if inner is None or inner[2] != "m":
            continue
        end = _cite_call_end(vis, m.end())
        if end < 0 or end > inner[1]:
            continue
        inserts.setdefault(m.start(), []).append("\\mbox{")
        inserts.setdefault(end, []).append("}")
        n += 1
    return [(pos, pos, "".join(strs)) for pos, strs in inserts.items()], n


def wrap_math_cites(tex: str) -> tuple[str, int]:
    r"""将数学域内裸 ``\cite`` 族调用包裹为 ``\mbox{...}``（幂等）。"""
    vis = visible_tex(tex)
    edits, n = _cite_mbox_edits(vis, _math_regions(vis))
    if not edits:
        return tex, 0
    return apply_edits(tex, edits), n


def _fix_math_209(tex: str) -> tuple[str, int, int]:
    vis = visible_tex(tex)
    regions = _math_regions(vis)
    if not regions:
        return tex, 0, 0
    edits: list[tuple[int, int, str]] = []
    n_switch = 0
    for m in _MATH_SWITCH_RE.finditer(vis):
        inner = _innermost(regions, m.start())
        if (
            inner is not None
            and inner[2] == "m"
            and group_end(vis, m.start()) <= inner[1]
        ):
            edits.append(
                (m.start(), m.end(), "\\" + _MATH_SWITCH_209[m.group(1)] + "{")
            )
            n_switch += 1
    cite_edits, n_cite = _cite_mbox_edits(vis, regions)
    edits.extend(cite_edits)
    if not edits:
        return tex, 0, 0
    return apply_edits(tex, edits), n_switch, n_cite
