r"""``\TlxSB`` / ``\TlxSE{}`` 与 ``\TlxMB`` / ``\TlxME`` 锚点安全判定与完整性校验。"""

from __future__ import annotations

import re
from collections import Counter
from functools import cache
from typing import TYPE_CHECKING

from texlate.core.texscan import mask_tex
from texlate.latex.chars import is_escaped_bs, match_brace, match_bracket
from texlate.latex.macro_table import parse_argspec
from texlate.latex.reconstruct.math_mark import (
    TLXM_CLOSE_RX,
    TLXM_INNER_RX,
    TLXM_OPEN_RX,
)
from texlate.latex.tables import (
    ACCENT_CHARS,
    CHUNK_ARG_NAMES,
    CHUNK_ARG_SPEC,
    CITE_NAMES,
    PROTECT_NAMES,
    REF_NAMES,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
    argspec_tables,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from texlate.latex.model import ArgspecEntry, ScanResult

TLXS_OPEN_RX = re.compile(r"\\TlxSB\{(\d+)\}")
_TLXS_CLOSE_RX = re.compile(r"\\TlxSE\{\}")

SEQ_MARK_RX = re.compile(
    r"(?:\\TlxSB\{\d+\}|\\TlxSE\{\}|\\TlxMB\{\d+\}|\\Tlx(?:ME|DE)\{\d+\}|\\TlxDM\{\d+\})"
)

# soul/ulem 族逐 token 重扫参数，whatsit 进参会编译失败
_MARK_SOUL_CS = frozenset(
    {
        "ul",
        "hl",
        "sout",
        "xout",
        "dashuline",
        "dotuline",
        "uline",
        "uwave",
        "st",
        "caps",
        "so",
        "letterspace",
        "markoverwith",
    }
)

_MARK_NONTEXT_EXTRA = frozenset(
    {
        "addvspace",
        "documentclass",
        "email",
        "glossary",
        "hspace",
        "hyphenation",
        "include",
        "includeonly",
        "input",
        "nolinkurl",
        "RequirePackage",
        "usepackage",
        "vspace",
    }
)

_MARK_NONTEXT_CS = frozenset(
    name.lower()
    for name in (CITE_NAMES | REF_NAMES | PROTECT_NAMES | _MARK_NONTEXT_EXTRA)
)

_MARK_ALIGN_ENVS = frozenset(
    {
        "tabular",
        "tabularx",
        "tabulary",
        "tabu",
        "longtabu",
        "tblr",
        "longtblr",
        "talltblr",
        "longtable",
        "xltabular",
        "deluxetable",
        "planotable",
        "tabbing",
        "supertabular",
        "xtabular",
        "ltablex",
        "nicetabular",
        "nicetabularx",
        "nicearray",
        "sidewaystable",
        "ctable",
        "array",
        "matrix",
        "pmatrix",
        "bmatrix",
        "vmatrix",
        "smallmatrix",
        "cases",
        "dcases",
        "rcases",
        "drcases",
        "blockarray",
        "aligned",
        "alignedat",
        "gathered",
        "split",
        "flalign",
        "alignat",
        "ieeeeqnarray",
        "dmath",
    }
)

_MARK_MOVING_CTX = frozenset(
    {
        "section",
        "subsection",
        "subsubsection",
        "paragraph",
        "subparagraph",
        "chapter",
        "part",
        "sect",
        "subsect",
        "caption",
        "subcaption",
        "subcaptionbox",
        "captionof",
        "tablecaption",
        "addcontentsline",
        "title",
        "subtitle",
        "author",
        "thanks",
        "markboth",
        "markright",
    }
)

_MARK_SKIP_CTX = frozenset(
    {"intertext", "shortintertext", "pdfbookmark", "index", "glossary"}
)

_MARK_ROW_HEAD_RX = re.compile(
    r"^\s*(?:\\\\|\\(?:hline|noalign|midrule|cline|cmidrule|toprule|bottomrule"
    r"|specialrule|morecmidrules|rowcolor|cellcolor|rowfont|rowstyle"
    r"|hdashline|cdashline|Xhline|addlinespace)\b)"
)

_MARK_ROW_TAIL_RX = re.compile(r"\\\\(?:\[[^\]]*\])?\s*$")

_MARK_BEGIN_RX = re.compile(r"\\begin\s*\{[^{}]*\}")


def _scan_balanced_group(s: str, i: int) -> int | None:
    ch = s[i]
    if ch == "{":
        return match_brace(s, i, verbatim=True)
    if ch == "[":
        return match_bracket(s, i, verbatim=True)
    return None


def _scan_arg_prefix(s: str, pos: int = 0) -> tuple[list[str], int]:
    n = len(s)
    i = pos
    kinds: list[str] = []
    while i < n:
        c = s[i]
        if c.isspace() or c == "*":
            i += 1
            continue
        if c in "{[":
            end = _scan_balanced_group(s, i)
            if end is None:
                break
            kinds.append(c)
            i = end
            continue
        break
    return kinds, i


def _in_align_preamble(tail: str) -> bool:
    hits = list(_MARK_BEGIN_RX.finditer(tail))
    if not hits:
        return False
    seg = tail[hits[-1].end() :]
    return not any(t in seg for t in ("}", "&", "\\\\"))


def in_env_args(tail: str) -> bool:
    r"""判断引用点是否仍在 ``\begin{env}`` 的头参扫描区内。"""
    hits = list(_MARK_BEGIN_RX.finditer(tail))
    if not hits:
        return False
    _kinds, end = _scan_arg_prefix(tail, hits[-1].end())
    return end == len(tail)


_MARK_PRIMITIVE_SPECS: dict[str, tuple[str, ...]] = {
    "begin": ("nontext",),
    "end": ("nontext",),
    "dfrac": ("nontext", "nontext"),
    "tfrac": ("nontext", "nontext"),
    "binom": ("nontext", "nontext"),
    "dbinom": ("nontext", "nontext"),
    "tbinom": ("nontext", "nontext"),
    "overset": ("nontext", "nontext"),
    "underset": ("nontext", "nontext"),
    "substack": ("nontext",),
    "bm": ("nontext",),
    "glossary": ("nontext",),
    "addvspace": ("nontext",),
    "addcontentsline": ("nontext", "nontext", "text"),
    "addtocontents": ("nontext", "text"),
    "includepdf": ("opt", "nontext"),
    "include": ("opt", "nontext"),
    "address": ("opt", "nontext"),
    "addtocounter": ("nontext", "nontext"),
    "addtolength": ("nontext", "nontext"),
    "affiliation": ("nontext",),
    "author": ("opt", "text"),
    "date": ("opt", "text"),
    "documentclass": ("opt", "nontext"),
    "email": ("opt", "nontext"),
    "footnotemark": ("opt",),
    "hspace": ("nontext",),
    "inst": ("nontext",),
    "institute": ("nontext",),
    "item": ("opt",),
    "linebreak": ("opt",),
    "markboth": ("nontext",),
    "markright": ("nontext",),
    "newcounter": ("nontext", "opt"),
    "newtheorem": ("nontext", "opt", "nontext", "opt"),
    "nopagebreak": ("opt",),
    "orcid": ("nontext",),
    "pagebreak": ("opt",),
    "pagenumbering": ("nontext",),
    "pagestyle": ("nontext",),
    "preprintnumber": ("nontext",),
    "publishedin": ("nontext",),
    "recdate": ("nontext",),
    "requirepackage": ("opt", "nontext"),
    "setcounter": ("nontext", "nontext"),
    "setlength": ("nontext", "nontext"),
    "tableofcontents": ("opt",),
    "thispagestyle": ("nontext",),
    "usepackage": ("opt", "nontext"),
    "vspace": ("nontext",),
}

_TRANSPARENT_HEAD_NO_TEXT = frozenset(
    {
        "titleformat",
        "titlespacing",
        "titlelabel",
        "titleclass",
        "titlecontents",
        "usebox",
    }
)

_TRANSPARENT_NO_SPEC = frozenset(
    {
        "noindent",
        "textcircled",
        "textquote",
        "textsubscript",
        "textsuperscript",
    }
)

_ACCENT_LOWER = frozenset(c.lower() for c in ACCENT_CHARS)


@cache
def _argspec_lower() -> dict[str, ArgspecEntry]:
    macros, _envs = argspec_tables()
    return {k.lower(): v for k, v in macros.items()}


def _spec_from_argspec_list(
    specs: list, text_indices: set[int]
) -> tuple[str, ...] | None:
    out: list[str] = []
    for i, s in enumerate(specs):
        if s.kind in ("o", "O"):
            out.append("opt")
        elif s.kind in ("m", "v", "n"):
            out.append("text" if i in text_indices else "nontext")
    return tuple(out) if out else None


@cache
def _mark_arg_spec(name: str) -> tuple[str, ...] | None:
    key = name.rstrip("*").lower()
    result: tuple[str, ...] | None = None
    if key in _MARK_PRIMITIVE_SPECS:
        result = _MARK_PRIMITIVE_SPECS[key]
    elif key in TRANSPARENT_HEAD_SPEC:
        head = _spec_from_argspec_list(TRANSPARENT_HEAD_SPEC[key], set()) or ()
        out = (*head, "text") if key not in _TRANSPARENT_HEAD_NO_TEXT else head
        result = out or None
    elif key in CHUNK_ARG_NAMES:
        spec_s, tidx = CHUNK_ARG_SPEC.get(key, ("om", 1))
        result = _spec_from_argspec_list(parse_argspec(spec_s), {tidx})
    elif key in TRANSPARENT_NAMES and key not in _TRANSPARENT_NO_SPEC:
        result = ("text",)
    elif (entry := _argspec_lower().get(key)) is not None and entry.signature:
        text_idx = {i for i, r in enumerate(entry.arg_roles) if r == "text"}
        result = _spec_from_argspec_list(parse_argspec(entry.signature), text_idx)
    elif key in _ACCENT_LOWER:
        result = ("nontext",)
    return result


_MARK_CS_TAIL_RX = re.compile(r"\\(?:[a-zA-Z@]+\*?|[^\s])")
_MARK_SPECIAL_TAIL_RX = re.compile(
    r"(?:\\TlxSB\{\d+\}|\\TlxSE\{\}|\\TlxMB\{\d+\}|\\Tlx(?:ME|DE)\{\d+\}|\\TlxDM\{\d+\}|\s)*$"
)


def _first_missing_arg(spec: tuple[str, ...], toks: list[str]) -> str | None:
    i = 0
    for kind in spec:
        tok = toks[i] if i < len(toks) else None
        if kind == "opt":
            if tok == "[":
                i += 1
            continue
        if tok == "{":
            i += 1
            continue
        return kind
    return None


def _first_next_slot(spec: tuple[str, ...], toks: list[str]) -> str | None:
    i = 0
    for kind in spec:
        tok = toks[i] if i < len(toks) else None
        if kind == "opt":
            if tok == "[":
                i += 1
                continue
            if i == len(toks):
                return "opt"
            continue
        if tok == "{":
            i += 1
            continue
        return kind
    return None


def _pending_slot(text: str, *, include_opt: bool = False) -> tuple[str, int] | None:
    win = text[-4096:]
    seg = _MARK_SPECIAL_TAIL_RX.sub("", win)
    stripped = seg.rstrip()
    matches = list(_MARK_CS_TAIL_RX.finditer(seg)) if stripped else []
    if not matches or (stripped[-1] not in "}*]" and matches[-1].end() < len(stripped)):
        return None
    base = len(text) - len(win)
    for m in reversed(matches):
        toks, end = _scan_arg_prefix(seg, m.end())
        if end != len(seg):
            continue
        spec = _mark_arg_spec(m.group(0)[1:])
        if spec is None:
            return None
        slot = (
            _first_next_slot(spec, toks)
            if include_opt
            else _first_missing_arg(spec, toks)
        )
        return (slot, base + m.start()) if slot is not None else None
    return None


def _pending_opt_arg(text: str) -> bool:
    hit = _pending_slot(text, include_opt=True)
    return hit is not None and hit[0] == "opt"


def _pending_arg(text: str) -> tuple[str, int] | None:
    return _pending_slot(text, include_opt=False)


_NOINDENT_HEAD_RX = re.compile(r"^(\\(?:noindent|indent)(?![a-zA-Z@])[ \t]*)")
_TRAIL_VMODE_RX = re.compile(r"(?:[ \t]*\\par(?![a-zA-Z@])|[ \t]*\r?\n)\s*$")
_SAFE_INLINE_MACRO_RX = re.compile(
    r"^\\(?:textbf|emph|textit|textrm|textsf|texttt|textsc|textsl|textmd"
    r"|textup|textnormal|underline|mbox|fbox|textcolor|colorbox|fcolorbox"
    r"|enquote|textquote|mkbibquote|textsuperscript|textsubscript"
    r"|href|hyperref|cite[a-zA-Z]*|ref|eqref|autoref|cref|Cref|pageref"
    r"|nameref|url|nolinkurl)(?![a-zA-Z@])"
)
_SAFE_OPEN_PUNCT = frozenset("(\"'`“‘（【《〈「『—–")


def _split_trailing_comment(s: str) -> tuple[str, str]:
    i = s.rfind("\n") + 1
    while (i := s.find("%", i)) != -1:
        if not is_escaped_bs(s, i):
            return s[:i], s[i:]
        i += 1
    return s, ""


def _split_tail_vmode_and_comment(core: str) -> tuple[str, str]:
    core_body, ws_tail = core, ""
    while True:
        changed = False
        m_tw = _TRAIL_VMODE_RX.search(core_body)
        if m_tw is not None:
            ws_tail = core_body[m_tw.start() :] + ws_tail
            core_body = core_body[: m_tw.start()]
            changed = True
        head_c, comment_tail = _split_trailing_comment(core_body)
        if comment_tail:
            ws_tail = comment_tail + ws_tail
            core_body = head_c
            changed = True
        if not changed:
            break
    return core_body, ws_tail


def _is_safe_prose_head(s: str) -> bool:
    if not s:
        return False
    while True:
        if (m_tlxs := TLXS_OPEN_RX.match(s)) is not None:
            s = s[m_tlxs.end() :]
        elif (m_tlxm := TLXM_OPEN_RX.match(s)) is not None:
            s = s[m_tlxm.end() :]
        else:
            break
        if not s:
            return False
    ch = s[0]
    if ch == "\\":
        return _SAFE_INLINE_MACRO_RX.match(s) is not None
    if ch.isascii() and ch.isalnum():
        return True
    if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
        return True
    return ch in _SAFE_OPEN_PUNCT


_BRACE_TOK_RX = re.compile(r"\\([a-zA-Z@]+\*?)[ \t]*\{|[{}]")


def _brace_events(text: str) -> Iterator[tuple[str, str | None]]:
    for m in _BRACE_TOK_RX.finditer(text):
        if m.group(0) == "}":
            yield ("close", None)
            continue
        if is_escaped_bs(text, m.end() - 1):
            continue
        yield ("open", m.group(1))


def _open_cs(text: str) -> frozenset[str]:
    stack: list[str | None] = []
    for ev, name in _brace_events(text):
        if ev == "open":
            stack.append(name)
        elif stack:
            stack.pop()
    return frozenset(n.rstrip("*").lower() for n in stack if n is not None)


def _piece_site_map(res: ScanResult) -> dict[int, frozenset[str]]:
    masked = mask_tex(res.vtex)
    out: dict[int, frozenset[str]] = {}
    stack: list[str | None] = []
    starts = iter(sorted(p.span.start for p in res.pieces))
    start = next(starts, None)

    def snap() -> frozenset[str]:
        return frozenset(n.rstrip("*").lower() for n in stack if n is not None)

    for m in _BRACE_TOK_RX.finditer(masked):
        while start is not None and start <= m.start():
            out[start] = snap()
            start = next(starts, None)
        if m.group(0) == "}":
            if stack:
                stack.pop()
            continue
        if is_escaped_bs(masked, m.end() - 1):
            continue
        stack.append(m.group(1))
    while start is not None:
        out[start] = snap()
        start = next(starts, None)
    return out


def seq_mark_issues(text: str) -> list[str]:
    r"""检查 ``\TlxSB`` / ``\TlxSE{}`` 与 ``\TlxMB`` / ``\TlxME`` / ``\TlxDE`` 配对及 ID 唯一性。"""
    vis = mask_tex(text)
    issues: list[str] = []
    tlxs_opens = TLXS_OPEN_RX.findall(vis)
    tlxs_closes = len(_TLXS_CLOSE_RX.findall(vis))
    if len(tlxs_opens) != tlxs_closes:
        issues.append(f"tlxs_b={len(tlxs_opens)} tlxs_e={tlxs_closes}")
    dup_tlxs = sorted(m for m, n in Counter(tlxs_opens).items() if n > 1)
    if dup_tlxs:
        issues.append("dup_tlxs=" + ",".join(dup_tlxs[:5]))
    tlxm_opens = TLXM_OPEN_RX.findall(vis)
    tlxm_closes = TLXM_CLOSE_RX.findall(vis)
    if Counter(tlxm_opens) != Counter(tlxm_closes):
        issues.append(f"tlxm_b={len(tlxm_opens)} tlxm_e={len(tlxm_closes)}")
    dup_tlxm = sorted(m for m, n in Counter(tlxm_opens).items() if n > 1)
    if dup_tlxm:
        issues.append("dup_tlxm=" + ",".join(dup_tlxm[:5]))
    dup_tlxdm = sorted(
        m for m, n in Counter(TLXM_INNER_RX.findall(vis)).items() if n > 1
    )
    if dup_tlxdm:
        issues.append("dup_tlxdm=" + ",".join(dup_tlxdm[:5]))
    return issues


def strip_seq_marks(text: str) -> str:
    r"""剥除全部注锚宏（含前置 ``\leavevmode``）。"""
    return SEQ_MARK_RX.sub("", text)
