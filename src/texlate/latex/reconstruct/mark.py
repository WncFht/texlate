r"""引擎无关 ``\TLXCB``/``\TLXCE{}`` 锚点发射、五闸安全判定、参数型签推导与失衡诊断。

底层引擎分发（pdfTeX/XeTeX）与书签防污染由导言区注入的 TeX 宏负责。
"""

from __future__ import annotations

import re
from collections import Counter
from functools import cache
from typing import TYPE_CHECKING

from texlate.core.texscan import mask_tex
from texlate.latex.macro_table import parse_argspec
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

# ---------------------------------------------------------------- seq 锚标记
#: PDF 页面 content stream marked-content 标签与 MCID 基址（避开文档自有 tagpdf MCID）。
SEQ_MARK_TAG = "TLXC"
SEQ_MARK_BASE = 50000


def emit_anchor(seq: int) -> tuple[str, str]:
    r"""产出引擎无关的成对 ``(\TLXCB{mcid}, \TLXCE{})`` 锚点宏。

    ``\TLXCE{}`` 带空参 ``{}`` 以将 TeX 词法状态复位为 State M，确保紧随其后的空格
    不被控制字吞食；pdfTeX（``\pdfliteral page``）与 XeTeX（``\special{pdf:code ...}``）
    的底层分发由导言区注入的宏定义在 TeX 编译期自动完成，跨引擎回退无需重拼。
    """
    mcid = SEQ_MARK_BASE + seq
    return (f"\\TLXCB{{{mcid}}}", "\\TLXCE{}")


#: 原生 PDF 句级跳转宏（与 ``hjfy-pdflatex`` 及 ``ANCHOR_PREAMBLE`` 契约逐字节一致）。
TLXS_OPEN_RX = re.compile(r"\\TlxSB\{(\d+)\}")
_TLXS_CLOSE_RX = re.compile(r"\\TlxSE\{\}")

#: 锚点完整性检查与剥离正则（含前置 ``\leavevmode`` 与 ``\TlxSB``/``\TlxSE``，剥离后逐字节还原原文）。
SEQ_MARK_OPEN_RX = re.compile(r"(?:\\leavevmode)?\\TLXCB\{(\d+)\}")
_SEQ_MARK_EMC_RX = re.compile(r"\\TLXCE\{\}")
SEQ_MARK_RX = re.compile(
    r"(?:(?:\\leavevmode)?\\TLXCB\{\d+\}|\\TLXCE\{\}|\\TlxSB\{\d+\}|\\TlxSE\{\})"
)

#: soul/ulem 族逐 token 重扫参数——whatsit 进参会触发 "Reconstruction failed" 编译错。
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

#: 仅在锚点侧保护、不在 ``CITE_NAMES | REF_NAMES | PROTECT_NAMES`` 内的结构参命令。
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

#: 结构参族——锚点落在其 ``{...}`` 参内会破坏 cite key / ref 标签 / url / 文件名 / 长度。
#: 直接由 ``CITE_NAMES | REF_NAMES | PROTECT_NAMES`` 派生并统一小写（与 ``_open_cs``/
#: ``_piece_site_map`` 的小写集合对齐，防两处清单漂移与大小写漏配）。
_MARK_NONTEXT_CS = frozenset(
    name.lower()
    for name in (CITE_NAMES | REF_NAMES | PROTECT_NAMES | _MARK_NONTEXT_EXTRA)
)

#: 对齐族环境（小写且去除 ``*`` 后的规范名）：行间或 ``\noalign``/``\omit`` 前瞻位严禁落锚。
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

#: 移动参数上下文（目录/页眉/图题/书签等）：默认 ``mark_moving=False`` 不注锚，
#: 避免污染 ``.aux``/``.toc``/页眉并在书签中产生冗余警告。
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

#: 写流/书签类上下文：始终免注。
_MARK_SKIP_CTX = frozenset(
    {"intertext", "shortintertext", "pdfbookmark", "index", "glossary"}
)

#: 块尾紧贴 ``\\`` 或行规族命令 = 行间位，whatsit 会破坏 ``\noalign`` 前瞻。
_MARK_ROW_HEAD_RX = re.compile(
    r"^\s*(?:\\\\|\\(?:hline|noalign|midrule|cline|cmidrule|toprule|bottomrule"
    r"|specialrule|morecmidrules|rowcolor|cellcolor|rowfont|rowstyle"
    r"|hdashline|cdashline|Xhline|addlinespace)\b)"
)

#: 块前紧贴 ``\\``（可带 ``[..]`` 垂直距参）——开锚落 ``\\`` 与行间材料间同样破 ``\noalign``。
_MARK_ROW_TAIL_RX = re.compile(r"\\\\(?:\[[^\]]*\])?\s*$")

#: 行首限定命令（``\omit`` 前瞻族 + ``\noalign`` 行规/配色/表头控制族）——对齐环境内严禁插锚。
_MARK_RULE_HEAD_RX = re.compile(
    r"^\s*\\(?:omit|span|multicolumn|hline|noalign|midrule|cline|cmidrule"
    r"|toprule|bottomrule|specialrule|morecmidrules"
    r"|rowcolor|cellcolor|rowfont|rowstyle|hdashline|cdashline|Xhline"
    r"|addlinespace|cr|crcr|tabularnewline"
    r"|endhead|endfirsthead|endfoot|endlastfoot|kill)\b"
)

#: 展开体尾贴 ``\\``/行规命令 = 闭锚落下行首/行间——对齐环境内拒注。
_MARK_RULE_TAIL_RX = re.compile(
    r"(?:\\\\|\\(?:hline|noalign|midrule|cline|cmidrule|toprule|bottomrule"
    r"|specialrule|morecmidrules|hdashline|cdashline|Xhline"
    r"|addlinespace|cr|crcr|tabularnewline)\b(?:\s*\{[^{}]*\})?)\s*$"
)

#: ``\begin{env}`` 锚——对齐序言区与环境头参区判定共用。
_MARK_BEGIN_RX = re.compile(r"\\begin\s*\{[^{}]*\}")


def _scan_brace_group(s: str, i: int) -> int | None:
    """从 ``i`` 处的 ``{`` 扫描平衡 ``}``，返回闭合后索引；未闭合返回 ``None``。"""
    n = len(s)
    depth = 1
    j = i + 1
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _scan_bracket_group(s: str, i: int) -> int | None:
    """从 ``i`` 处的 ``[`` 扫描平衡 ``]``（内部跟踪嵌套 ``{...}``），返回闭合后索引。"""
    n = len(s)
    b_depth = 1
    g_depth = 0
    j = i + 1
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            g_depth += 1
        elif c == "}" and g_depth > 0:
            g_depth -= 1
        elif g_depth == 0:
            if c == "[":
                b_depth += 1
            elif c == "]":
                b_depth -= 1
                if b_depth == 0:
                    return j + 1
        j += 1
    return None


def _scan_balanced_group(s: str, i: int) -> int | None:
    r"""从 ``i`` 处的 ``{`` 或 ``[`` 扫描平衡闭合位置，返回闭界后索引；未闭合返回 ``None``。

    正确跳过反斜杠转义（``\{``、``\}`` 等），并在 ``[...]`` 内跟踪嵌套 ``{...}``。
    """
    ch = s[i]
    if ch == "{":
        return _scan_brace_group(s, i)
    if ch == "[":
        return _scan_bracket_group(s, i)
    return None


def _scan_arg_prefix(s: str, pos: int = 0) -> tuple[list[str], int]:
    """从 ``pos`` 起连续扫描空白、``*``、平衡 ``[...]`` 与平衡 ``{...}``。

    返回 ``(kinds, end_pos)``，``kinds`` 仅记录每个参数组的开界符（``"["`` 或 ``"{"``）。
    """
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
    r"""引用点在 ``\begin{env}[opt]{preamble}`` 序言区——whatsit 进参非法。

    末次 ``\begin{…}`` 之后的尾段若无 ``}``/``&``/``\\`` 之一，说明仍在环境头参或
    列格式括号内（尚未进入单元格正文）→ 拒注。
    """
    hits = list(_MARK_BEGIN_RX.finditer(tail))
    if not hits:
        return False
    seg = tail[hits[-1].end() :]
    return not any(t in seg for t in ("}", "&", "\\\\"))


def in_env_args(tail: str) -> bool:
    r"""引用点在 ``\begin{env}`` 头参扫描区——环境参数未扫完，锚须挪至参数串尾。"""
    hits = list(_MARK_BEGIN_RX.finditer(tail))
    if not hits:
        return False
    _kinds, end = _scan_arg_prefix(tail, hits[-1].end())
    return end == len(tail)


def _split_arg_head(body: str) -> tuple[str, str]:
    """展开体前导环境参数串切分——``{arg}[opt]`` 前缀与后续正文（支持嵌套花括号）。"""
    _kinds, end = _scan_arg_prefix(body, 0)
    return body[:end], body[end:]


#: TeX 原语、数学宏与已从 ``argspec.json`` 裁剪的硬编码族锚点参数型签补充表（键小写）。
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
    # 从 argspec.json 裁剪的硬编码族非默认型签（与裁剪前逐名一致）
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

#: ``TRANSPARENT_HEAD_SPEC`` 中无尾随正文参数的纯结构命令。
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

#: ``TRANSPARENT_NAMES`` 中原 ``argspec.json`` 无签名（返回 ``None``）的条目。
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
    """小写化 ``argspec.json`` 宏索引缓存，供 ``_mark_arg_spec`` 复用。"""
    macros, _envs = argspec_tables()
    return {k.lower(): v for k, v in macros.items()}


def _spec_from_argspec_list(
    specs: list, text_indices: set[int]
) -> tuple[str, ...] | None:
    """将 ``ArgSpec`` 列表投影为锚点参数型签元组（``opt`` / ``text`` / ``nontext``）。"""
    out: list[str] = []
    for i, s in enumerate(specs):
        if s.kind in ("o", "O"):
            out.append("opt")
        elif s.kind in ("m", "v", "n"):
            out.append("text" if i in text_indices else "nontext")
    return tuple(out) if out else None


@cache
def _mark_arg_spec(name: str) -> tuple[str, ...] | None:
    """自动推导控制序列的锚点参数型签（``opt`` / ``nontext`` / ``text``）。

    按固定优先级综合原语补充表、``TRANSPARENT_HEAD_SPEC``、``CHUNK_ARG_SPEC``、
    ``argspec.json`` 与重音单参族，确保重建锚点判定与分段器签名表零漂移。
    """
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


#: 参区尾端控制序列扫描（控制字与单字符控制符同收）。
_MARK_CS_TAIL_RX = re.compile(r"\\(?:[a-zA-Z@]+\*?|[^\s])")

#: 参区尾端已发锚点剥除，确保前块 ``\TLXCE{}`` 不遮蔽其前悬宏。
_MARK_SPECIAL_TAIL_RX = re.compile(
    r"(?:(?:\\leavevmode)?\\TLXCB\{\d+\}|\\TLXCE\{\}|\\TlxSB\{\d+\}|\\TlxSE\{\}|\s)*$"
)


def _first_missing_arg(spec: tuple[str, ...], toks: list[str]) -> str | None:
    """按参数型签逐位匹配已消费括号序列，返回首个未填参型或 ``None``。"""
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
    """按参数型签逐位匹配已消费括号序列，返回下一个可接受槽型（含 ``opt``）。"""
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
    r"""判定尾端是否处于宏参数扫描区，返回 ``(待填槽型, 宏起点)`` 或 ``None``。

    使用平衡括号扫描器消费 ``*`` / ``[...]`` / ``{...}``（支持 ``\multicolumn{2}
    {>{\centering}p{3cm}}`` 等嵌套花括号），再按 ``_mark_arg_spec`` 逐参匹配；
    ``include_opt=True`` 时同时识别下一个可接受的可选参数槽 ``opt``（如 ``\item`` 后的 ``[label]``）。
    """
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
    r"""判定尾端宏的下一个未填槽位是否为可选参数 ``opt``（如 ``\item`` 后的 ``[label]``）。"""
    hit = _pending_slot(text, include_opt=True)
    return hit is not None and hit[0] == "opt"


def _split_trailing_comment(s: str) -> tuple[str, str]:
    r"""若 ``s`` 末行含未转义 ``%`` 注释，将 ``%...`` 切到尾段以避免吞掉 ``\TLXCE{}``。"""
    line_start = s.rfind("\n") + 1
    i = line_start
    n = len(s)
    while i < n:
        if s[i] == "%":
            bs = 0
            j = i - 1
            while j >= 0 and s[j] == "\\":
                bs += 1
                j -= 1
            if bs % 2 == 0:
                return s[:i], s[i:]
        i += 1
    return s, ""


def _pending_arg(text: str) -> tuple[str, int] | None:
    r"""判定尾端是否处于必选宏参数扫描区，返回 ``(待填参型, 宏起点)`` 或 ``None``。"""
    return _pending_slot(text, include_opt=False)


_PH_EDGE_HEAD_RX = re.compile(r"^\s*(\[\[[A-Z]+_\d+\]\])")
_PH_EDGE_TAIL_RX = re.compile(r"(\[\[[A-Z]+_\d+\]\])\s*$")

#: 前导空白与 ``\noindent``/``\indent`` 识别。
_LEAD_SPACE_RX = re.compile(r"^([ \t\r\n]+)")
_NOINDENT_HEAD_RX = re.compile(r"^(\\(?:noindent|indent)(?![a-zA-Z@])[ \t]*)")
#: 尾部换行或 ``\par`` 识别——闭锚必须置于其前以留在水平模式内。
_TRAIL_VMODE_RX = re.compile(r"(?:[ \t]*\\par(?![a-zA-Z@])|[ \t]*\r?\n)\s*$")
#: 前文已显式进入水平模式的尾缀识别（避免重复发射 ``\leavevmode``）。
_PREV_HMODE_TAIL_RX = re.compile(
    r"\\(?:noindent|indent|leavevmode)(?![a-zA-Z@])[ \t]*$"
)
#: 安全行内起手宏白名单（仅允许确定在水平模式渲染的行内字体/引用宏前置 ``\leavevmode``）。
_SAFE_INLINE_MACRO_RX = re.compile(
    r"^\\(?:textbf|emph|textit|textrm|textsf|texttt|textsc|textsl|textmd"
    r"|textup|textnormal|underline|mbox|fbox|textcolor|colorbox|fcolorbox"
    r"|enquote|textquote|mkbibquote|textsuperscript|textsubscript"
    r"|href|hyperref|cite[a-zA-Z]*|ref|eqref|autoref|cref|Cref|pageref"
    r"|nameref|url|nolinkurl)(?![a-zA-Z@])"
)
_SAFE_OPEN_PUNCT = frozenset("(\"'`“‘（【《〈「『—–")


def _is_safe_prose_head(s: str) -> bool:
    r"""判定块首是否适合前置 ``\leavevmode`` 进入水平模式。

    仅对 ASCII 字母/数字、CJK 汉字、开引号/括号或白名单行内宏返回 ``True``；
    绝不对 ``\[``、``$$``、``\vspace``、``\smallskip``、``\medskip``、``\bigskip``、
    ``\par``、``\begin{``、``\end{``、``\\``、``\item``、``\multicolumn``、``\hline``、
    ``\toprule``、``\rowcolor`` 等垂直或对齐命令发射 ``\leavevmode``。
    """
    if not s:
        return False
    # 窥视 \TlxSB{id} 后的真实首字符，保证段落起手仍发射 \leavevmode 让 \TLXCB 落在 hmode
    if (m_tlxs := TLXS_OPEN_RX.match(s)) is not None:
        s = s[m_tlxs.end() :]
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


def _wrap_body_with_hmode(
    seg: str,
    open_tok: str,
    close_tok: str,
    *,
    in_align: bool,
    already_hmode: bool,
) -> str | None:
    r"""对单段展开体执行前导空白/``\noindent`` 推进与安全 ``\leavevmode`` 包裹。"""
    m_ls = _LEAD_SPACE_RX.match(seg)
    ls_pre, rest = (m_ls.group(1), seg[m_ls.end() :]) if m_ls else ("", seg)
    m_no = _NOINDENT_HEAD_RX.match(rest)
    if m_no is not None:
        no_pre, body = m_no.group(1), rest[m_no.end() :]
        if not body.strip():
            return None
        # \noindent / \indent 本身即合法进入水平模式，开锚紧随其后且不加 \leavevmode
        return ls_pre + no_pre + open_tok + body + close_tok
    if not rest.strip():
        return None
    open_use = (
        "\\leavevmode" + open_tok
        if (not in_align and not already_hmode and _is_safe_prose_head(rest))
        else open_tok
    )
    return ls_pre + open_use + rest + close_tok


def _split_tail_vmode_and_comment(core: str) -> tuple[str, str]:
    r"""剥离尾部的未转义 ``%`` 注释、换行与 ``\par``，确保 ``\TLXCE{}`` 落于其前。"""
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


def _wrap_seq_mark(
    exp: str,
    seq: int,
    prev_out: str,
    *,
    arg_zone: bool,
    in_align: bool = False,
) -> str:
    r"""安全包裹 ``\TLXCB{mcid}…\TLXCE{}`` 锚点。

    规则：
    - 展开体尾悬宏 → 闭锚截在悬宏前，保留尾悬宏供后续字面补参；
    - 前缘尾悬宏 → 若待填参为 ``text`` 且展开体以 ``{`` 起头，则将开锚挪入 ``{`` 内；
    - 前缘宏下一槽为 ``opt``（如 ``\item``）且展开体以 ``[`` 起头 → 跳过平衡 ``[...]`` 后再包裹正文；
    - ``arg_zone`` → 跳过前导环境参数串再包裹正文；
    - 前导 ``\noindent``/``\indent`` 推至开锚前；仅非对齐环境的安全正文首字符前发
      ``\leavevmode\TLXCB{mcid}``，其余发普通 ``\TLXCB{mcid}``；
    - 闭锚 ``\TLXCE{}`` 置于尾部未转义 ``%`` 注释、换行与 ``\par`` 之前，保证在水平模式内闭合。
    """
    open_tok, close_tok = emit_anchor(seq)
    pend_prev = _pending_arg(prev_out)
    pend_exp = _pending_arg(exp)
    emc_at = len(exp) if pend_exp is None else pend_exp[1]
    core, tail_seg = exp[:emc_at], exp[emc_at:]

    core_body, ws_tail = _split_tail_vmode_and_comment(core)
    if not core_body.strip():
        return exp

    if pend_prev is not None:
        lead = re.match(r"\s*\{", core_body)
        if pend_prev[0] == "text" and lead is not None:
            i = lead.end()
            return (
                core_body[:i]
                + open_tok
                + core_body[i:]
                + close_tok
                + ws_tail
                + tail_seg
            )
        return exp  # nontext/数学参或无 ``{`` 参头 → 裸发不注

    already_hmode = bool(_PREV_HMODE_TAIL_RX.search(prev_out))
    prefix_head = ""
    target_body = core_body
    if arg_zone:
        prefix_head, target_body = _split_arg_head(core_body)
    elif target_body.lstrip().startswith("[") and _pending_opt_arg(prev_out):
        ws_len = len(target_body) - len(target_body.lstrip())
        end_b = _scan_bracket_group(target_body, ws_len)
        if end_b is None:
            return exp
        prefix_head = target_body[:end_b]
        target_body = target_body[end_b:]

    wrapped = _wrap_body_with_hmode(
        target_body, open_tok, close_tok, in_align=in_align, already_hmode=already_hmode
    )
    if wrapped is None:
        return exp
    return prefix_head + wrapped + ws_tail + tail_seg


_BRACE_TOK_RX = re.compile(r"\\([a-zA-Z@]+\*?)[ \t]*\{|[{}]")


def _brace_events(text: str) -> Iterator[tuple[str, str | None]]:
    r"""``\cs{``/``{``/``}`` 事件流（``\{`` 字面豁免——前驱奇数个 ``\``）。"""
    for m in _BRACE_TOK_RX.finditer(text):
        g = m.group(0)
        if g == "}":
            yield ("close", None)
            continue
        i = m.end() - 1  # '{' 位置
        bs = 0
        while i - bs - 1 >= 0 and text[i - bs - 1] == "\\":
            bs += 1
        if bs % 2:
            continue  # \{ 字面花括号
        yield ("open", m.group(1))


def _open_cs(text: str) -> frozenset[str]:
    r"""扫描末尾仍开放的 ``\cs{`` 名集（小写、去星、无名组不记名）。"""
    stack: list[str | None] = []
    for ev, name in _brace_events(text):
        if ev == "open":
            stack.append(name)
        elif stack:
            stack.pop()
    return frozenset(n.rstrip("*").lower() for n in stack if n is not None)


def _piece_site_map(res: ScanResult) -> dict[int, frozenset[str]]:
    r"""``piece.span.start`` → 该点包围 ``\cs{`` 名集（``mask_tex`` 单遍快照）。"""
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
        g = m.group(0)
        if g == "}":
            if stack:
                stack.pop()
            continue
        i = m.end() - 1
        bs = 0
        while i - bs - 1 >= 0 and masked[i - bs - 1] == "\\":
            bs += 1
        if bs % 2:
            continue
        stack.append(m.group(1))
    while start is not None:
        out[start] = snap()
        start = next(starts, None)
    return out


def seq_mark_issues(text: str) -> list[str]:
    r"""注锚失衡诊断（经 ``mask_tex`` 屏蔽注释与逐字区）：``\TLXCB``/``\TLXCE{}`` 与 ``\TlxSB``/``\TlxSE{}`` 配对及 ID 唯一性（``[]`` 表示干净）。"""
    vis = mask_tex(text)
    opens = SEQ_MARK_OPEN_RX.findall(vis)
    emc = len(_SEQ_MARK_EMC_RX.findall(vis))
    issues: list[str] = []
    if len(opens) != emc:
        issues.append(f"bdc={len(opens)} emc={emc}")
    dup = sorted(m for m, n in Counter(opens).items() if n > 1)
    if dup:
        issues.append("dup_mcid=" + ",".join(dup[:5]))
    tlxs_opens = TLXS_OPEN_RX.findall(vis)
    tlxs_closes = len(_TLXS_CLOSE_RX.findall(vis))
    if len(tlxs_opens) != tlxs_closes:
        issues.append(f"tlxs_b={len(tlxs_opens)} tlxs_e={tlxs_closes}")
    dup_tlxs = sorted(m for m, n in Counter(tlxs_opens).items() if n > 1)
    if dup_tlxs:
        issues.append("dup_tlxs=" + ",".join(dup_tlxs[:5]))
    return issues


def strip_seq_marks(text: str) -> str:
    r"""剥除全部注锚宏（含前置 ``\leavevmode``），用于失衡降级或原文比对。"""
    return SEQ_MARK_RX.sub("", text)
