r"""LL(1) 确定性尾参解析器（取代 130 KB 巨型尾参正则，原生支持 ``\dimexpr``/``\glueexpr``）。"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import TYPE_CHECKING

from texlate.latex.chars import (
    has_par_break,
    is_escaped_bs,
    match_brace,
    match_bracket,
    read_cmd_name,
    strip_brace_comments,
    ws_skip_arg,
)
from texlate.latex.tables import (
    BOUNDARY_NAMES,
    BOX_TAIL_NAMES,
    CHUNK_ARG_NAMES,
    CITE_NAMES,
    DEF_NAMES,
    FONT_SWITCHES,
    INLINE_LITERAL_CMDS,
    INPUT_CMDS,
    PAIR_BLOCK_ALL,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    REF_NAMES,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
)

from .util import _tok_surface

if TYPE_CHECKING:
    from texlate.latex.cursor import TokCursor

__all__ = [
    "FOREACH_NAMES",
    "TAIL_CAP",
    "is_bsbs_opt_content",
    "is_operand_cs",
    "scan_bsbs_opt",
    "scan_foreach_tail",
    "scan_foreach_tail_cursor",
    "scan_tex_tail",
    "scan_tex_tail_cursor",
    "scan_tikz_tail",
    "scan_tikz_tail_cursor",
]

TAIL_CAP = 512
_GRP_TAIL_CAP = 96
FOREACH_NAMES: frozenset[str] = frozenset({"foreach", "pgfplotsforeachungrouped"})
_EXPR_NAMES = frozenset({"dimexpr", "glueexpr", "numexpr", "muexpr"})
_DIMEN_UNITS = (
    "filll",
    "fill",
    "fil",
    "pt",
    "pc",
    "in",
    "bp",
    "cm",
    "mm",
    "dd",
    "cc",
    "sp",
    "em",
    "ex",
    "mu",
    "zw",
    "zh",
    "px",
    "Q",
    "H",
)
_FONT_NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-"
)
_OCT_CHARS = frozenset("01234567")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_END_CS_RX = re.compile(r"\\end(?![A-Za-z@])")

_OPERAND_SCAN_STOP: frozenset[str] = frozenset(
    INPUT_CMDS
    | DEF_NAMES
    | BOUNDARY_NAMES
    | PROTECT_NAMES
    | CITE_NAMES
    | REF_NAMES
    | CHUNK_ARG_NAMES
    | PROTECT_BLOCK_NAMES
    | TRANSPARENT_NAMES
    | PAIR_BLOCK_ALL
    | INLINE_LITERAL_CMDS
    | FONT_SWITCHES
    | BOX_TAIL_NAMES
    | set(TRANSPARENT_HEAD_SPEC)
    | {
        "endinput",
        "advance",
        "multiply",
        "divide",
        "setbox",
        "chardef",
        "mathchardef",
        "countdef",
        "dimendef",
        "skipdef",
        "muskipdef",
        "toksdef",
        "let",
        "futurelet",
        "afterassignment",
        "aftergroup",
        "expandafter",
        "noexpand",
        "global",
        "long",
        "outer",
        "protected",
        "newif",
        "kern",
        "mkern",
        "mskip",
        "vglue",
        "hglue",
        "hfil",
        "vfil",
        "hss",
        "vss",
        "hfilneg",
        "filneg",
        "moveleft",
        "moveright",
        "raise",
        "lower",
        "unskip",
        "unpenalty",
        "unkern",
        "removelastskip",
        "penalty",
        "break",
        "nobreak",
        "allowbreak",
        "eject",
        "supereject",
        "goodbreak",
        "smallbreak",
        "medbreak",
        "bigbreak",
        "filbreak",
        "hrule",
        "vrule",
        "leaders",
        "cleaders",
        "xleaders",
        "halign",
        "valign",
        "ialign",
        "cr",
        "crcr",
        "omit",
        "span",
        "hidewidth",
        "noalign",
        "multispan",
        "insert",
        "vadjust",
        "topinsert",
        "midinsert",
        "pageinsert",
        "endinsert",
        "shipout",
        "dump",
        "bye",
        "openin",
        "openout",
        "closein",
        "closeout",
        "read",
        "readline",
        "write",
        "immediate",
        "message",
        "errmessage",
        "wlog",
        "typeout",
        "special",
        "mark",
        "marks",
        "topmark",
        "firstmark",
        "botmark",
        "splitfirstmark",
        "splitbotmark",
        "show",
        "showthe",
        "showbox",
        "showlists",
        "showgroups",
        "showifs",
        "showtokens",
        "meaning",
        "string",
        "jobname",
        "fontname",
        "pdfliteral",
        "pdfobj",
        "pdfdest",
        "pdfannot",
        "pdfoutline",
        "pdfxform",
        "pdfsavepos",
        "savepos",
        "pdfcolorstack",
        "pdfstartlink",
        "pdfendlink",
        "pdfthread",
        "pdfaction",
        "pdffontattr",
        "pdfform",
        "pdfrefxform",
        "pdfximage",
        "pdfrefximage",
        "pdfincludechars",
        "pdfglyphtounicode",
        "pdfprimitive",
        "pdfextension",
        "pdfnames",
        "pdfcatalog",
        "pdftrailer",
        "pdfinfo",
        "pdfescapestring",
        "pdfmatch",
        "directlua",
        "latelua",
        "luaescapestring",
        "unexpanded",
        "detokenize",
        "scantokens",
        "expanded",
        "uppercase",
        "lowercase",
        "csname",
        "endcsname",
        "magstep",
        "magstephalf",
        "par",
        "indent",
        "noindent",
        "leavevmode",
        "end",
        "begin",
        "item",
        "else",
        "or",
        "fi",
        "begingroup",
        "endgroup",
        "bgroup",
        "egroup",
        "discretionary",
        "hyphenation",
        "patterns",
        "noboundary",
        "verb",
        "lstinline",
        "eqno",
        "leqno",
        "over",
        "atop",
        "above",
        "overwithdelims",
        "atopwithdelims",
        "abovewithdelims",
        "choose",
        "mathchoice",
        "mathpalette",
        "mathop",
        "mathrel",
        "mathbin",
        "mathord",
        "mathopen",
        "mathclose",
        "mathpunct",
        "mathinner",
        "limits",
        "nolimits",
        "displaylimits",
        "displaystyle",
        "textstyle",
        "scriptstyle",
        "scriptscriptstyle",
        "nonscript",
        "phantom",
        "hphantom",
        "vphantom",
        "smash",
        "sqrt",
        "root",
        "matrix",
        "pmatrix",
        "bordermatrix",
        "cases",
        "eqalign",
        "eqalignno",
        "leqalignno",
        "displaylines",
        "left",
        "right",
        "middle",
        "big",
        "Big",
        "bigg",
        "Bigg",
        "bigl",
        "bigr",
        "Bigl",
        "Bigr",
        "bigm",
        "Bigm",
        "biggl",
        "biggr",
        "Biggl",
        "Biggr",
        "frac",
        "dfrac",
        "tfrac",
        "binom",
        "dbinom",
        "tbinom",
        "cfrac",
        "overline",
        "overbrace",
        "underbrace",
        "overset",
        "underset",
        "stackrel",
        "mathrm",
        "mathbf",
        "mathit",
        "mathsf",
        "mathtt",
        "mathcal",
        "mathbb",
        "mathfrak",
        "mathscr",
        "mathnormal",
        "boldsymbol",
        "bm",
        "pmb",
        "text",
        "intertext",
        "operatorname",
        "char",
        "mathchar",
        "accent",
        "symbol",
        "unhbox",
        "unvbox",
        "unhcopy",
        "unvcopy",
        "rlap",
        "llap",
        "line",
        "rule",
        "newlength",
        "newfont",
        "DeclareRobustCommand",
        "DeclareTextCommand",
        "DeclareTextSymbol",
        "DeclareTextAccent",
        "DeclareMathSymbol",
        "DeclareMathDelimiter",
        "DeclareOption",
        "ProcessOptions",
        "LoadClass",
        "PassOptionsToPackage",
        "ProvidesPackage",
        "ProvidesFile",
        "ProvidesClass",
        "NeedsTeXFormat",
        "CheckCommand",
        "IfFileExists",
        "AtBeginDocument",
        "AtEndDocument",
        "AtEndOfPackage",
        "selectfont",
        "fontencoding",
        "fontfamily",
        "fontseries",
        "fontshape",
        "fontsize",
        "usefont",
        "definecolor",
        "color",
        "pagecolor",
        "fcolorbox",
        "epsfig",
        "psfig",
        "multicolumn",
        "multirow",
        "sloppy",
        "fussy",
        "raggedright",
        "raggedleft",
        "raggedbottom",
        "flushbottom",
        "enlargethispage",
        "addpenalty",
        "addvspace",
        "protect",
        "value",
        "arabic",
        "roman",
        "Roman",
        "alph",
        "Alph",
        "fnsymbol",
        "thepage",
        "baselinestretch",
        "arraystretch",
        "textfraction",
        "topfraction",
        "bottomfraction",
        "floatpagefraction",
        "dbltopfraction",
        "dblfloatpagefraction",
    }
)


def is_operand_cs(name: str) -> bool:
    """判断控制序列名是否可作为 TeX 数值/维度操作数。"""
    return bool(name) and name not in _OPERAND_SCAN_STOP and not name.startswith("if")


def _skip_ws_nopar(tex: str, i: int, limit: int) -> int:
    while i < limit:
        c = tex[i]
        if c in {" ", "\t", "\r", "\f"}:
            i += 1
            continue
        if c == "%":
            nl = tex.find("\n", i, limit)
            if nl < 0:
                return limit
            i = nl + 1
            continue
        if c == "\n":
            k = i + 1
            while k < limit and tex[k] in " \t":
                k += 1
            if k < limit and tex[k] == "\n":
                return i
            i += 1
            continue
        return i
    return i


def _skip_ht(tex: str, i: int, limit: int) -> int:
    while i < limit and tex[i] in " \t":
        i += 1
    return i


def _match_kw(tex: str, i: int, limit: int, kw: str) -> int | None:
    end = i + len(kw)
    if end <= limit and tex.startswith(kw, i):
        if end < limit and tex[end].isalpha():
            return None
        return end
    return None


def _match_relax(tex: str, i: int, limit: int) -> int:
    j = _skip_ws_nopar(tex, i, limit)
    if j < limit and tex[j] == "\\":
        name, k = read_cmd_name(tex, j)
        if name == "relax":
            return k
    return i


def _scan_num(tex: str, i: int, limit: int) -> int | None:
    if i >= limit:
        return None
    c = tex[i]
    if c.isdigit():
        j = i + 1
        while j < limit and tex[j].isdigit():
            j += 1
        if j + 1 < limit and tex[j] in ".," and tex[j + 1].isdigit():
            j += 1
            while j < limit and tex[j].isdigit():
                j += 1
        return j
    if c in ".," and i + 1 < limit and tex[i + 1].isdigit():
        j = i + 1
        while j < limit and tex[j].isdigit():
            j += 1
        return j
    return None


def _scan_unit(tex: str, i: int, limit: int) -> int | None:
    j = _skip_ht(tex, i, limit)
    if j + 4 <= limit and tex.startswith("true", j):
        j = _skip_ht(tex, j + 4, limit)
    for u in _DIMEN_UNITS:
        end = j + len(u)
        # 仅拦小写后继（如 10 true insight），保留 TeX 10ptReceived 定长无词界行为
        if (
            end <= limit
            and tex.startswith(u, j)
            and not (end < limit and tex[end].islower())
        ):
            return end
    return None


def _scan_expr_factor(
    tex: str, i: int, limit: int, *, is_glue: bool, depth: int
) -> int | None:
    j = _skip_ws_nopar(tex, i, limit)
    if j >= limit or depth > 8:  # noqa: PLR2004 -- expr nesting bound
        return None
    if tex[j] == "(":
        end = _scan_tex_expr(tex, j + 1, limit, is_glue=is_glue, depth=depth + 1)
        if end is None:
            return None
        end = _skip_ws_nopar(tex, end, limit)
        return end + 1 if end < limit and tex[end] == ")" else None
    return _scan_operand(tex, j, limit, expr_depth=depth + 1)


def _scan_expr_term(
    tex: str, i: int, limit: int, *, is_glue: bool, depth: int
) -> int | None:
    end = _scan_expr_factor(tex, i, limit, is_glue=is_glue, depth=depth)
    if end is None:
        return None
    while True:
        j = _skip_ws_nopar(tex, end, limit)
        if j >= limit or tex[j] not in "*/":
            return end
        nxt = _scan_expr_factor(tex, j + 1, limit, is_glue=is_glue, depth=depth)
        if nxt is None:
            return end
        end = nxt


def _scan_tex_expr(
    tex: str, i: int, limit: int, *, is_glue: bool, depth: int = 0
) -> int | None:
    end = _scan_expr_term(tex, i, limit, is_glue=is_glue, depth=depth)
    if end is None:
        return None
    while True:
        j = _skip_ws_nopar(tex, end, limit)
        if j >= limit:
            break
        if tex[j] in "+-":
            nxt = _scan_expr_term(tex, j + 1, limit, is_glue=is_glue, depth=depth)
            if nxt is None:
                break
            end = nxt
            continue
        if is_glue:
            kw_end = _match_kw(tex, j, limit, "plus") or _match_kw(
                tex, j, limit, "minus"
            )
            if kw_end is not None:
                nxt = _scan_expr_term(tex, kw_end, limit, is_glue=False, depth=depth)
                if nxt is not None:
                    end = nxt
                    continue
        break
    return _match_relax(tex, end, limit) if depth == 0 else end


def _scan_operand(  # noqa: C901, PLR0912 -- LL(1) TeX operand atom chain
    tex: str, i: int, limit: int, *, expr_depth: int = 0, allow_unit: bool = True
) -> int | None:
    j = _skip_ws_nopar(tex, i, limit)
    if j >= limit:
        return None
    if tex[j] in "+-":
        j = _skip_ws_nopar(tex, j + 1, limit)
    start = j
    last_was_num = False
    while j < limit:
        c = tex[j]
        if c == "\\":
            name, k = read_cmd_name(tex, j)
            if name in _EXPR_NAMES:
                end_e = _scan_tex_expr(
                    tex, k, limit, is_glue=name == "glueexpr", depth=expr_depth
                )
                if end_e is None:
                    break
                j = end_e
                last_was_num = False
                continue
            if not is_operand_cs(name):
                break
            j = k
            last_was_num = False
            continue
        if c.isdigit() or c in ".,":
            num_end = _scan_num(tex, j, limit)
            if num_end is None:
                # TeX missing-number 实证形 \hskip.pt（1511.02686）：仅 allow_unit 且紧接合法单位时放行
                if (
                    allow_unit
                    and j == start
                    and c == "."
                    and (u_end := _scan_unit(tex, j + 1, limit)) is not None
                ):
                    j, last_was_num = u_end, False
                break
            j = num_end
            last_was_num = True
            continue
        if c == "'" and j + 1 < limit and tex[j + 1] in _OCT_CHARS:
            j += 1
            while j < limit and tex[j] in _OCT_CHARS:
                j += 1
            last_was_num = False
            break
        if c == '"' and j + 1 < limit and tex[j + 1] in _HEX_CHARS:
            j += 1
            while j < limit and tex[j] in _HEX_CHARS:
                j += 1
            last_was_num = False
            break
        break
    if j == start:
        return None
    if allow_unit and last_was_num:
        u_end = _scan_unit(tex, j, limit)
        if u_end is not None:
            j = u_end
    return j


def _scan_glue_cont(tex: str, i: int, limit: int) -> int:
    cur = i
    while True:
        j = _skip_ws_nopar(tex, cur, limit)
        kw = _match_kw(tex, j, limit, "plus") or _match_kw(tex, j, limit, "minus")
        if kw is None:
            return cur
        nxt = _scan_operand(tex, kw, limit)
        if nxt is None:
            return cur
        cur = nxt


def _scan_spec_kw(tex: str, i: int, limit: int) -> int | None:
    j = _skip_ws_nopar(tex, i, limit)
    kw = _match_kw(tex, j, limit, "to") or _match_kw(tex, j, limit, "spread")
    return _scan_operand(tex, kw, limit) if kw is not None else None


def scan_tex_tail(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- 7-kind LL(1) tail dispatcher
    tex: str, pos: int, kind: str
) -> int | None:
    """LL(1) 扫描 7 类 TeX 非文本尾参；无匹配返 ``None``。"""
    limit = min(len(tex), pos + TAIL_CAP)
    i = _skip_ws_nopar(tex, pos, limit)
    if kind == "dimen":
        if i < limit and tex[i] == "=":
            i += 1
        end = _scan_operand(tex, i, limit)
        if end is None:
            return None
        end = _scan_glue_cont(tex, end, limit)
        return _match_relax(tex, end, limit)
    if kind == "count":
        if i < limit and tex[i] == "=":
            i += 1
        end = _scan_operand(tex, i, limit, allow_unit=False)
        return _match_relax(tex, end, limit) if end is not None else None
    if kind == "assign":
        if i >= limit or tex[i] != "=":
            return None
        end = _scan_operand(tex, i + 1, limit)
        return _match_relax(tex, end, limit) if end is not None else None
    if kind == "boxspec":
        end = _scan_spec_kw(tex, i, limit)
        return _match_relax(tex, end, limit) if end is not None else None
    if kind == "rule":
        cur = i
        found = False
        while True:
            j = _skip_ws_nopar(tex, cur, limit)
            kw = (
                _match_kw(tex, j, limit, "width")
                or _match_kw(tex, j, limit, "height")
                or _match_kw(tex, j, limit, "depth")
            )
            if kw is None:
                break
            k = _skip_ws_nopar(tex, kw, limit)
            if k < limit and tex[k] == "=":
                k += 1
            nxt = _scan_operand(tex, k, limit)
            if nxt is None:
                break
            cur = nxt
            found = True
        return _match_relax(tex, cur, limit) if found else None
    if kind == "font":
        if i >= limit or tex[i] != "\\":
            return None
        name, k = read_cmd_name(tex, i)
        if not name or not (name[0].isalpha() or name[0] == "@"):
            return None
        k = _skip_ht(tex, k, limit)
        if k < limit and tex[k] == "=":
            k = _skip_ht(tex, k + 1, limit)
        f0 = k
        while k < limit and tex[k] in _FONT_NAME_CHARS:
            k += 1
        if k == f0:
            return None
        cur = k
        j = _skip_ht(tex, cur, limit)
        if j > cur:
            at_end = _match_kw(tex, j, limit, "at")
            sc_end = _match_kw(tex, j, limit, "scaled")
            if at_end is not None:
                op_end = _scan_operand(tex, _skip_ht(tex, at_end, limit), limit)
                if op_end is not None:
                    cur = op_end
            elif sc_end is not None:
                s0 = _skip_ht(tex, sc_end, limit)
                if s0 < limit and tex[s0] in "+-":
                    s0 += 1
                n_end = _scan_num(tex, s0, limit)
                if n_end is not None:
                    cur = n_end
        return _match_relax(tex, cur, limit)
    if kind == "arith":
        end = _scan_operand(tex, i, limit)
        if end is None:
            return None
        j = _skip_ws_nopar(tex, end, limit)
        by_end = _match_kw(tex, j, limit, "by")
        if by_end is not None:
            nxt = _scan_operand(tex, by_end, limit)
            if nxt is not None:
                end = _scan_glue_cont(tex, nxt, limit)
        elif j < limit and tex[j] == "=":
            nxt = _scan_operand(tex, j + 1, limit)
            end = _scan_glue_cont(tex, nxt, limit) if nxt is not None else j + 1
        sp = _scan_spec_kw(tex, end, limit)
        if sp is not None:
            end = sp
        return _match_relax(tex, end, limit)
    return None


def scan_bsbs_opt(tex: str, pos: int) -> int | None:
    r"""扫描 ``\\[dimen]`` / ``\\*[dimen]`` 可选行距参数。"""
    limit = min(len(tex), pos + TAIL_CAP)
    i = pos + 1 if pos < limit and tex[pos] == "*" else pos
    i = _skip_ws_nopar(tex, i, limit)
    if i >= limit or tex[i] != "[":
        return None
    end = _scan_operand(tex, i + 1, limit)
    if end is None:
        return None
    end = _skip_ws_nopar(tex, end, limit)
    return end + 1 if end < limit and tex[end] == "]" else None


def is_bsbs_opt_content(content: str) -> bool:
    r"""校验 ``\\[content]`` 内部是否为合法维度操作数。"""
    n = len(content)
    end = _scan_operand(content, 0, n)
    if end is None:
        return False
    return _skip_ws_nopar(content, end, n) == n


def _skip_ws_nopar_nl(tex: str, i: int, limit: int) -> int | None:
    j = ws_skip_arg(tex, i)
    return None if j >= limit or tex[j] == "\n" else j


def _scan_nopar_group(
    tex: str, i: int, *, brace: bool, cap: int | None = None
) -> int | None:
    if brace:
        end = match_brace(tex, i, cap=cap)
    elif cap is not None:
        rel = match_bracket(tex[i:cap], 0)
        end = None if rel is None else i + rel
    else:
        end = match_bracket(tex, i)
    if end is None or (cap is not None and end > cap):
        return None
    body = tex[i:end]
    if has_par_break(body):
        return None
    clean = strip_brace_comments(body)
    if any(not is_escaped_bs(clean, m.start()) for m in _END_CS_RX.finditer(clean)):
        return None
    return end


def scan_tikz_tail(  # noqa: C901, PLR0911 -- tikz bare-path LL(1) scan
    tex: str, pos: int
) -> int | None:
    r"""扫描裸 ``\tikz`` 路径至 ``;`` 止（避免误伤 ``\tikz{...}`` 与 ``\tikz[opt]{...}`` 短形）。"""
    n = len(tex)
    i = _skip_ht(tex, pos, n)
    if i >= n or tex[i] not in "\\([":
        return None
    if tex[i] == "[":
        opt_end = _scan_nopar_group(tex, i, brace=False)
        if opt_end is None:
            return None
        after_opt = _skip_ws_nopar_nl(tex, opt_end, n)
        if after_opt is not None and tex[after_opt] == "{":
            return None
        i = opt_end
    while i < n:
        c = tex[i]
        if c == ";":
            return i + 1
        if c == "\\":
            name, k = read_cmd_name(tex, i)
            nxt = k if name and name != "end" else None
        elif c in "%\n":
            nxt = _skip_ws_nopar_nl(tex, i, n)
        elif c in "{[":
            nxt = _scan_nopar_group(tex, i, brace=c == "{")
        elif c in "}]":
            return None
        else:
            nxt = i + 1
        if nxt is None:
            return None
        i = nxt
    return None


def _foreach_scan_arg(tex: str, i: int, n: int) -> int | None:
    arg_i = _skip_ws_nopar_nl(tex, i, n)
    if arg_i is None:
        return None
    if tex[arg_i] == "{":
        return _scan_nopar_group(tex, arg_i, brace=True)
    if tex[arg_i] == "\\":
        name, k = read_cmd_name(tex, arg_i)
        if name and name != "end" and (name[0].isalpha() or name[0] == "@"):
            return k
    return None


def scan_foreach_tail(tex: str, pos: int) -> int | None:
    r"""仅扫描 ``\foreach`` 循环头，保留循环体 ``{...}`` 供主流继续扫描。"""
    n = len(tex)
    cap = min(n, pos + 2048)
    i = pos
    has_var = False
    while i < cap:
        next_i = _skip_ws_nopar_nl(tex, i, cap)
        if next_i is None:
            return None
        i = next_i
        c = tex[i]
        if c == "\\":
            name, k = read_cmd_name(tex, i)
            nxt = k if name and name != "end" else None
            has_var = True
        elif c == "[":
            nxt = _scan_nopar_group(tex, i, brace=False, cap=cap)
        elif (
            has_var
            and tex.startswith("in", i)
            and (i == pos or not (tex[i - 1].isalpha() or tex[i - 1] == "@"))
            and (i + 2 >= n or not (tex[i + 2].isalpha() or tex[i + 2] == "@"))
        ):
            return _foreach_scan_arg(tex, i + 2, n)
        elif c in "/,():.":
            nxt = i + 1
        else:
            return None
        if nxt is None:
            return None
        i = nxt
    return None


def _collect_cursor_text(cur: TokCursor, cap: int) -> tuple[str, list[int]]:
    parts: list[str] = []
    bounds = [0]
    total = 0
    k = 0
    prev = ""
    while total < cap:
        x = cur.peek(k)
        if x is None or x.kind == "eol_par":
            break
        s = _tok_surface(x)
        # \letters 后紧邻字母须补 seam space，防控制词与后词粘连（如 \y in -> \yin）
        if prev.startswith("\\") and prev[-1:].isalpha() and s[:1].isalpha():
            parts.append(" ")
            total += 1
        parts.append(s)
        total += len(s)
        bounds.append(total)
        prev = s
        k += 1
    return "".join(parts), bounds


def _advance_by_bound(cur: TokCursor, bounds: list[int], end: int | None) -> bool:
    if not end:
        return False
    idx = bisect_left(bounds, end)
    if idx >= len(bounds) or bounds[idx] != end:
        return False
    for _ in range(idx):
        cur.next()
    return True


def scan_tex_tail_cursor(cur: TokCursor, fid: int, pos: int, kind: str) -> int | None:
    """统一游标尾参扫描（主流走零拷贝字节切，展开组走表面对齐）。"""
    if cur.is_stream:
        end = scan_tex_tail(cur.file_texts[fid], pos, kind)
        if end is not None and end > pos:
            cur.skip_to_byte(fid, end)
            return end
        return None
    text, bounds = _collect_cursor_text(cur, _GRP_TAIL_CAP)
    end = scan_tex_tail(text, 0, kind)
    return pos if _advance_by_bound(cur, bounds, end) else None


def scan_tikz_tail_cursor(cur: TokCursor, fid: int, pos: int) -> int | None:
    r"""统一游标 ``\tikz`` 裸路径扫描。"""
    if cur.is_stream:
        end = scan_tikz_tail(cur.file_texts[fid], pos)
        if end is not None:
            cur.skip_to_byte(fid, end)
        return end
    text, bounds = _collect_cursor_text(cur, 2048)
    end = scan_tikz_tail(text, 0)
    return pos if _advance_by_bound(cur, bounds, end) else None


def scan_foreach_tail_cursor(cur: TokCursor, fid: int, pos: int) -> int | None:
    r"""统一游标 ``\foreach`` 循环头扫描。"""
    if cur.is_stream:
        end = scan_foreach_tail(cur.file_texts[fid], pos)
        if end is not None:
            cur.skip_to_byte(fid, end)
        return end
    text, bounds = _collect_cursor_text(cur, 2048)
    end = scan_foreach_tail(text, 0)
    return pos if _advance_by_bound(cur, bounds, end) else None
