r"""``latex/segmenter/util``: 扁平化纯工具、分派族谓词与账本数据类型。"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from texlate.core.texscan import BEGIN_DOC_RX, DOCCLASS_RX, mask_tex
from texlate.latex.argspec import ArgParam, ArgSpecIR, ParamKind, compile_xparse
from texlate.latex.model import PhType, SiteFlags, Span
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import (
    ACCENT_CHARS,
    CHUNK_MAX,
    CITE_NAMES,
    DISPLAY_MATH_ENVS,
    ENV_MANDATORY_ARG,
    FONT_SWITCHES,
    INLINE_LITERAL_CMDS,
    MATH_ENVS,
    OPAQUE_BODY_ENVS,
    PROTECTED_ENVS,
    REF_NAMES,
    REGISTRY,
    TRANSPARENT_NAMES,
    CmdFlags,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.latex.gullet import EnvDef
    from texlate.latex.mouth import Tok
    from texlate.latex.tables import EnvEntry

_LEAD_WS_RX = re.compile(r"\s*")
_TRAIL_WS_RX = re.compile(r"\s*$")
_COMMENT_GAP_RX = re.compile(r"%[^\n]*")
_ARG_COMMENT_RX = re.compile(r"\\.|%[^\n]*")

_GRP_SCAN_CAP = 4000
_GRP_FLOW_TAGS = ("input:", "endinput", "if:", "fi:")

_PROTECT_TYP = {
    "includegraphics": PhType.GRAPHICS,
    "url": PhType.URL,
    "path": PhType.URL,
    "label": PhType.LABEL,
    "bibliography": PhType.BIB,
    "bibliographystyle": PhType.BIB,
    "bibitem": PhType.BIB,
}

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

_VERB_LIKE = ("verb", "verb*", "lstinline")
_ENV_CS = ("begin", "end")
_MATH_OPEN_CS = ("[", "(")
_MATH_CLOSE_CS = ("]", ")")
_HYPERREF_BRACE_MAX = 4
_STAR_SPEC = compile_xparse("s")
_HYPERREF_BRACE_SPEC = ArgSpecIR((ArgParam(ParamKind.MAND),) * _HYPERREF_BRACE_MAX)
_KEYARG_TAIL_RX = re.compile(r"\\([a-zA-Z@]+)\s*$")
_KEYARG_TAIL_DEPTH = 4


def _build_cs_site_flags() -> dict[str, SiteFlags]:
    out: dict[str, SiteFlags] = {}
    for flag, site in (
        (CmdFlags.SOUL, SiteFlags.IN_SOUL_CS),
        (CmdFlags.NONTEXT_MARK, SiteFlags.IN_NONTEXT_CS),
        (CmdFlags.MOVING_CTX, SiteFlags.IN_MOVING_CTX),
    ):
        for name in REGISTRY.cmds_with(flag):
            key = name.rstrip("*").lower()
            out[key] = out.get(key, SiteFlags.NONE) | site
    return out


_CS_SITE_FLAG: dict[str, SiteFlags] = _build_cs_site_flags()


def _cmd_site_flag(name: str) -> SiteFlags:
    return _CS_SITE_FLAG.get(name.rstrip("*").lower(), SiteFlags.NONE)


_COND_GROUP_ARGS = {
    "iftoggle": 1,
    "ifbool": 1,
    "ifboolexpr": 1,
    "ifboolexpe": 1,
    "ifthenelse": 1,
    "ifcsdef": 1,
    "ifcsundef": 1,
    "ifcsempty": 1,
    "ifcsvoid": 1,
    "ifcsmacro": 1,
    "ifstrempty": 1,
    "ifblank": 1,
    "ifnumodd": 1,
    "ifundef": 1,
    "ifdefempty": 1,
    "ifdefvoid": 1,
    "iffieldundef": 1,
    "iflistundef": 1,
    "ifnameundef": 1,
    "ifentrytype": 1,
    "ifentryseen": 1,
    "ifkeyword": 1,
    "ifcategory": 1,
    "ifnodedefined": 1,
    "ifundefined": 1,
    "ifstrequal": 2,
    "ifcsstring": 2,
    "ifdefstring": 2,
    "ifdefequal": 2,
    "ifnumequal": 2,
    "ifnumgreater": 2,
    "ifnumless": 2,
    "ifdimequal": 2,
    "ifdimgreater": 2,
    "ifdimless": 2,
    "ifnumcomp": 3,
    "ifdimcomp": 3,
}


def _tok_surface(t: Tok) -> str:
    if t.kind == "cs":
        return "\\" + t.text
    if t.kind == "eol_par":
        return "\n\n"
    return t.text


def _cat_surf(out: list[str], s: str) -> None:
    if out and s[:1].isalpha() and out[-1].startswith("\\") and out[-1][-1:].isalpha():
        out.append(" ")
    out.append(s)


def _surfs(toks: list[Tok] | tuple[Tok, ...]) -> str:
    out: list[str] = []
    for t in toks:
        _cat_surf(out, _tok_surface(t))
    return "".join(out)


def _cite_ref_type(name: str) -> PhType | None:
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


def _verb_delim_tok(t: Tok) -> bool:
    return t.kind == "cs" or (
        len(t.text) == 1 and not t.text.isalnum() and t.text not in " \t\n\r%{}[]"
    )


def _hyperref_brace_split(n_groups: int) -> tuple[int, int]:
    if n_groups == _HYPERREF_BRACE_MAX:
        return 3, 4
    eff = 2 if n_groups == 3 else n_groups  # noqa: PLR2004 -- 三组时只取前两组（1 key + 1 text）
    return 1, eff


def _pick_cut(s: str, i: int, hard: int) -> int:  # noqa: C901 -- chunk cut-point priority chain
    window = s[i:hard]
    cut = -1
    for m in PH_RX.finditer(window):
        cut = m.end()
    if cut <= 0:
        ws = window.rfind("\n\n")
        if ws > 0:
            cut = ws + 2
    if cut <= 0:
        for ch in (". ", "} ", " "):
            ws = window.rfind(ch)
            if ws > CHUNK_MAX // 2:
                cut = ws + len(ch)
                break
    if cut <= 0:
        cut = hard - i
        for m in PH_RX.finditer(s, i):
            if m.start() >= hard:
                break
            if m.end() > hard:
                cut = m.end() - i
                break
    return cut


def _env_ph_type(
    env: str, ae: EnvEntry | None = None, reg: EnvDef | None = None
) -> PhType | None:
    roles = (
        ae.body_role if ae is not None else "",
        reg.body_role if reg is not None else "",
    )
    if env in OPAQUE_BODY_ENVS or "verbatim" in roles:
        return PhType.VERB
    if env in DISPLAY_MATH_ENVS:
        return PhType.DMATH
    if env in MATH_ENVS or "math" in roles:
        return PhType.MATH
    if env in PROTECTED_ENVS or "protect" in roles:
        return PhType.ENV
    return None


def _env_mand_count(env: str, reg: object | None) -> int:
    mand = 1 if env in ENV_MANDATORY_ARG else 0
    if reg is not None:
        mand = max(
            mand,
            sum(1 for a in getattr(reg, "spec", ()) if a.kind == "m"),
        )
    return mand


def _scan_envtag(
    pull: Callable[[], Tok | None],
    surf: Callable[[Tok], str] = _tok_surface,
    out: list[Tok] | None = None,
) -> tuple[str, Tok] | None:
    def _pull() -> Tok | None:
        tok = pull()
        if tok is not None and out is not None:
            out.append(tok)
        return tok

    open_t = _pull()
    while open_t is not None and open_t.kind in ("space", "eol_par"):
        open_t = _pull()
    if open_t is None or open_t.kind != "lbrace":
        return None
    depth = 1
    parts: list[str] = []
    while True:
        x = _pull()
        if x is None or x.kind == "eol_par":
            return None
        if x.kind == "lbrace":
            depth += 1
        elif x.kind == "rbrace":
            depth -= 1
            if depth == 0:
                return "".join(parts).strip(), x
        parts.append(surf(x))


def _doc_begin_of(tex0: str) -> int:
    masked = mask_tex(tex0)
    mdoc = BEGIN_DOC_RX.search(masked)
    mpream = DOCCLASS_RX.search(masked)
    return mdoc.start() if (mpream and mdoc) else -1


class _Vtex:
    r"""叙事序虚拟文本。"""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.base: list[int] = []

    def __len__(self) -> int:
        return self.base[-1] if self.base else 0

    def cover(self, text: str) -> Span:
        start = len(self)
        self.parts.append(text)
        self.base.append(start + len(text))
        return Span(start, start + len(text))

    def slice(self, a: int, b: int) -> str:
        if b <= a:
            return ""
        k = bisect_left(self.base, a + 1)
        out: list[str] = []
        while k < len(self.parts):
            lo = self.base[k - 1] if k else 0
            hi = self.base[k]
            if lo >= b:
                break
            out.append(self.parts[k][max(a, lo) - lo : min(b, hi) - lo])
            if hi >= b:
                break
            k += 1
        return "".join(out)

    def text(self) -> str:
        return "".join(self.parts)


@dataclass(slots=True)
class _RunItem:
    surface: str
    ident: str
    vstart: int
    vend: int


class _EnvDeadTok(NamedTuple):
    sig: frozenset
    begins: list[int]
    begin_pos: list[tuple[int, int, int]]
    bidx: dict[tuple[int, int, int], int]
    ends: list[int]
    end_tag: list[tuple[int, int, int]]
    s_end: list[int]
