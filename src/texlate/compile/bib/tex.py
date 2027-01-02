r"""TeX 词法原语、URL 保护注释剥离与纯文本转换（``compile/bib/tex.py``）。"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from texlate.core.texscan import match_brace

CMD_HEAD_RX: Final = re.compile(r"\\([A-Za-z@]+|[^A-Za-z\s])")
MULTI_WS_RX: Final = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RX: Final = re.compile(r"\s+([,.;:?!])")
_URL_WRAP_RX: Final = re.compile(r"%\r?\n[ \t]*")
_URL_ESC_RX: Final = re.compile(r"\\([_%#&${}~^])")
_PROVIDECMD_RX: Final = re.compile(
    r"\\(?:provide|re|new)command\s*\*?\s*\{?\\[A-Za-z@]+\}?\s*(?:\[\d+\])?\s*"
)

_ACCENT_COMBINING: Final[dict[str, str]] = {
    "`": "\u0300",
    "'": "\u0301",
    "^": "\u0302",
    "~": "\u0303",
    "=": "\u0304",
    "u": "\u0306",
    ".": "\u0307",
    '"': "\u0308",
    "r": "\u030a",
    "H": "\u030b",
    "v": "\u030c",
    "d": "\u0323",
    "c": "\u0327",
    "k": "\u0328",
    "b": "\u0331",
}
_SPECIAL_TEX_CHARS: Final[dict[str, str]] = {
    "ss": "ß",
    "SS": "ẞ",
    "o": "ø",
    "O": "Ø",
    "l": "ł",
    "L": "Ł",
    "aa": "å",
    "AA": "Å",
    "ae": "æ",
    "AE": "Æ",
    "oe": "œ",
    "OE": "Œ",
    "i": "ı",
    "j": "ȷ",
    "dj": "đ",
    "DJ": "Đ",
    "dh": "ð",
    "DH": "Ð",
    "th": "þ",
    "TH": "Þ",
    "ng": "ŋ",
    "NG": "Ŋ",
}
_SIMPLE_CMD_TEXT: Final[dict[str, str]] = {
    "bibnamedelima": " ",
    "and": " and ",
    "textasciitilde": "~",
    "textunderscore": "_",
    "textendash": "–",
    "textemdash": "—",
    "textquotesingle": "'",
    "textquoteright": "'",
    "textquoteleft": "‘",
    "textquotedblleft": "“",
    "textquotedblright": "”",
}
_DOTLESS_MAP: Final[dict[str, str]] = {"\\i": "i", "\\j": "j", "ı": "i", "ȷ": "j"}
_ESCAPED_PUNCT: Final[dict[str, str]] = {
    "\\": " ",
    "&": "&",
    "%": "%",
    "_": "_",
    "$": "$",
    "#": "#",
    "{": "\x00LBRACE\x00",
    "}": "\x00RBRACE\x00",
    ",": " ",
    ";": " ",
    "!": "",
    " ": " ",
    "/": "",
    "-": "",
}
_UNWRAP_1ARG: Final[frozenset[str]] = frozenset(
    {
        "showarticletitle",
        "emph",
        "textit",
        "textbf",
        "textrm",
        "texttt",
        "textsc",
        "textsf",
        "textnormal",
        "textup",
        "textsl",
        "textmd",
        "underline",
        "enquote",
        "mkbibquote",
        "mkbibemph",
        "mkbibbold",
        "mkbibitalic",
        "mkbibparens",
        "mkbibbrackets",
        "mkbibacro",
        "natexlab",
        "mbox",
        "hbox",
        "operatorname",
        "mathrm",
        "mathbf",
        "mathit",
        "mathcal",
        "mathsf",
        "mathtt",
        "mathbb",
        "text",
        "firstchoice",
        "noopsort",
        "bibstring",
        "capitalisewords",
        "capitalisefmtwords",
        "sortname",
    }
)
_DROP_1ARG: Final[frozenset[str]] = frozenset(
    {"hspace", "vspace", "phantom", "hphantom"}
)
_DROP_SWITCH_RX: Final = re.compile(
    r"\\(?:penalty\s*-?\d+|newblock|relax|protect|allowbreak|sloppy|newline|"
    r"linebreak(?:\[\d+\])?|nopagebreak(?:\[\d+\])?|goodbreak|break|"
    r"bibinitperiod|bibinithyphendelim|bibinitdelim|bibnamedelim[a-z]*|"
    r"bibpagespunct|bibsentence|isdot|printfield|addperiod|addcomma|addspace|"
    r"addcolon|addsemicolon|em|it|bf|rm|tt|sc|sf|sl|itshape|bfseries|"
    r"scshape|ttfamily|rmfamily|sffamily|slshape|mdseries|upshape|normalfont|"
    r"small|footnotesize|scriptsize|tiny|large|Large|LARGE|huge|Huge|"
    r"noindent|centering|raggedright|raggedleft|ignorespaces|unskip|"
    r"hskip\s*[-+]?[\d.]+\s*(?:pt|em|ex|cm|mm|in|bp|sp|pc)|"
    r"vskip\s*[-+]?[\d.]+\s*(?:pt|em|ex|cm|mm|in|bp|sp|pc)|"
    r"kern\s*[-+]?[\d.]+\s*(?:pt|em|ex|cm|mm|in|bp|sp|pc)|"
    r"expandafter|csname|endcsname|urlstyle)\b"
)


def skip_ws(s: str, i: int) -> int:
    """跳过空白字符并返回首个非空白下标。"""
    n = len(s)
    while i < n and s[i] in " \t\r\n":
        i += 1
    return i


def read_braced_arg(
    s: str, i: int, *, verbatim: bool = False
) -> tuple[str, int] | None:
    """从 ``i`` 跳过空白后读取平衡 ``{...}`` 参数内容与结束下标。"""
    j = skip_ws(s, i)
    if j >= len(s) or s[j] != "{":
        return None
    end = match_brace(s, j, verbatim=verbatim)
    return None if end is None else (s[j + 1 : end - 1], end)


def read_bracket_arg(s: str, i: int) -> tuple[str, int] | None:
    """从 ``i`` 跳过空白后读取平衡 ``[...]`` 参数（嵌套 ``[...]``/``{...}`` 安全）。"""
    j = skip_ws(s, i)
    if j >= len(s) or s[j] != "[":
        return None
    k, n, b_depth, c_depth = j + 1, len(s), 1, 0
    while k < n:
        ch = s[k]
        if ch == "\\":
            k += 2
            continue
        if ch == "{":
            c_depth += 1
        elif ch == "}":
            c_depth = max(0, c_depth - 1)
        elif c_depth == 0:
            if ch == "[":
                b_depth += 1
            elif ch == "]":
                b_depth -= 1
                if b_depth == 0:
                    return s[j + 1 : k], k + 1
        k += 1
    return None


def split_top_braced_groups(s: str) -> list[str]:
    """拆分连续顶层 ``{...}`` 分组（遇非花括号残件返回空列表）。"""
    groups: list[str] = []
    i, n = 0, len(s)
    while i < n:
        i = skip_ws(s, i)
        if i >= n:
            break
        if s[i] != "{":
            return []
        end = match_brace(s, i)
        if end is None:
            return []
        groups.append(s[i + 1 : end - 1])
        i = end
    return groups


def advance_quoted(s: str, quote_idx: int) -> int:
    """从开引号 ``"`` 扫至闭引号后一位，跳过转义与嵌套 ``{...}``。"""
    j, n = quote_idx + 1, len(s)
    while j < n:
        ch = s[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            end = match_brace(s, j)
            if end is not None:
                j = end
                continue
        if ch == '"':
            return j + 1
        j += 1
    return n


def unescape_url(u: str) -> str:
    r"""还原 ``\url`` / ``\path`` 内部常见转义字符并消除折行空白。"""
    u = _URL_WRAP_RX.sub("", u)
    u = _URL_ESC_RX.sub(r"\1", u)
    u = u.replace("\\textasciitilde", "~").replace("\\textunderscore", "_")
    return re.sub(r"\s+", "", u).strip()


def _read_accent_arg(s: str, i: int) -> tuple[str, int] | None:
    j = skip_ws(s, i)
    if j >= len(s):
        return None
    if s[j] == "{":
        return read_braced_arg(s, j)
    if s[j] == "\\" and j + 1 < len(s):
        return s[j : j + 2], j + 2
    return s[j], j + 1


def _consume_accent(
    s: str, cmd: str, end_cmd: int, *, require_brace_or_ws: bool
) -> tuple[str, int] | None:
    if require_brace_or_ws:
        j = skip_ws(s, end_cmd)
        if j >= len(s) or not (
            s[j] == "{"
            or (j > end_cmd and (s[j].isalpha() or s[j : j + 2] in ("\\i", "\\j")))
        ):
            return None
    arg = _read_accent_arg(s, end_cmd)
    if arg is None:
        return None
    val, end = arg
    if val in _DOTLESS_MAP:
        val = _DOTLESS_MAP[val]
    plain = _tex_to_plain_once(val).strip()
    if not plain:
        return "", end
    base = _DOTLESS_MAP.get(plain, plain)
    comb = _ACCENT_COMBINING[cmd]
    return unicodedata.normalize("NFC", base[0] + comb + base[1:]), end


def _dispatch_cmd(s: str, i: int, cmd: str, end_cmd: int) -> tuple[str, int]:  # noqa: C901, PLR0911, PLR0912 -- 单层命令派发
    n = len(s)
    if cmd == "href":
        a1 = read_braced_arg(s, end_cmd, verbatim=True)
        a2 = read_braced_arg(s, a1[1]) if a1 is not None else None
        if a1 is not None and a2 is not None:
            return _tex_to_plain_once(a2[0]).strip() or unescape_url(a1[0]), a2[1]
    if cmd in ("url", "path"):
        a1 = read_braced_arg(s, end_cmd, verbatim=True)
        if a1 is not None:
            return unescape_url(a1[0]), a1[1]
    if cmd == "doi":
        a1 = read_braced_arg(s, end_cmd)
        if a1 is not None:
            d = unescape_url(a1[0])
            return (f"doi:{d}" if d else ""), a1[1]
    if cmd == "bibinfo":
        a1 = read_braced_arg(s, end_cmd)
        a2 = read_braced_arg(s, a1[1]) if a1 is not None else None
        if a1 is not None and a2 is not None:
            return _tex_to_plain_once(a2[0]), a2[1]
    if cmd in _UNWRAP_1ARG:
        a1 = read_braced_arg(s, end_cmd)
        if a1 is not None:
            return _tex_to_plain_once(a1[0]), a1[1]
    if cmd in _DROP_1ARG:
        j = end_cmd + 1 if end_cmd < n and s[end_cmd] == "*" else end_cmd
        a1 = read_braced_arg(s, j)
        if a1 is not None:
            return "", a1[1]
    if cmd in ("providecommand", "renewcommand", "newcommand"):
        pm = _PROVIDECMD_RX.match(s, i)
        body = read_braced_arg(s, pm.end()) if pm is not None else None
        if body is not None:
            return "", body[1]
    if cmd in _ACCENT_COMBINING:
        acc = _consume_accent(s, cmd, end_cmd, require_brace_or_ws=True)
        if acc is not None:
            return acc
    if cmd in _SPECIAL_TEX_CHARS:
        end = end_cmd + 2 if s[end_cmd : end_cmd + 2] == "{}" else end_cmd
        return _SPECIAL_TEX_CHARS[cmd], end
    if cmd in _SIMPLE_CMD_TEXT:
        return _SIMPLE_CMD_TEXT[cmd], end_cmd
    dm = _DROP_SWITCH_RX.match(s, i)
    if dm is not None:
        return "", dm.end()
    if end_cmd < n and s[end_cmd] == "{":
        a1 = read_braced_arg(s, end_cmd)
        if a1 is not None:
            return _tex_to_plain_once(a1[0]), a1[1]
    return "", end_cmd


_PLAIN_CHAR_MAP: Final[dict[str, str]] = {"{": "", "}": "", "~": " "}
_PLAIN_LIGATURES: Final[tuple[tuple[str, str], ...]] = (
    ("---", "—"),
    ("--", "–"),
    ("``", "“"),
    ("''", "”"),
)


def _tex_to_plain_once(s: str) -> str:
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = s[i + 1]
            if nxt in _ACCENT_COMBINING and not nxt.isalpha():
                acc = _consume_accent(s, nxt, i + 2, require_brace_or_ws=False)
                if acc is not None:
                    out.append(acc[0])
                    i = acc[1]
                    continue
            if nxt in _ESCAPED_PUNCT:
                out.append(_ESCAPED_PUNCT[nxt])
                i += 2
                continue
            m = CMD_HEAD_RX.match(s, i)
            if m is None:
                i += 1
                continue
            text, i = _dispatch_cmd(s, i, m.group(1), m.end())
            out.append(text)
            continue
        if (rep := _PLAIN_CHAR_MAP.get(ch)) is not None:
            out.append(rep)
            i += 1
            continue
        lig = next(
            (pair for pair in _PLAIN_LIGATURES if s.startswith(pair[0], i)), None
        )
        if lig is not None:
            out.append(lig[1])
            i += len(lig[0])
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def tex_to_plain(raw: str) -> str:
    """将 TeX/BibTeX 文本转为干净可读 Unicode 纯文本（须先调用 ``extract_ref_ids``）。"""
    if not raw:
        return ""
    s = _tex_to_plain_once(strip_tex_comments_protect_urls(raw))
    s = s.replace("\x00LBRACE\x00", "{").replace("\x00RBRACE\x00", "}")
    return _SPACE_BEFORE_PUNCT_RX.sub(r"\1", MULTI_WS_RX.sub(" ", s)).strip()


def _strip_comments_plain(seg: str) -> str:
    out: list[str] = []
    i, n = 0, len(seg)
    while i < n:
        ch = seg[i]
        if ch == "\\" and i + 1 < n:
            out.append(seg[i : i + 2])
            i += 2
            continue
        if ch == "%":
            j = seg.find("\n", i + 1)
            if j < 0:
                break
            j += 1
            while j < n and seg[j] in " \t":
                j += 1
            if i > 0 and seg[i - 1] in " \t\n":
                out.append(" ")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def strip_tex_comments_protect_urls(src: str) -> str:
    r"""保护 ``\url{...}``/``\href{arg1}{...}``/``\path{...}`` 后剥离 TeX ``%`` 注释与 ``%\n`` 续行。"""
    if "%" not in src:
        return src
    out: list[str] = []
    pos, n = 0, len(src)
    while pos < n:
        idx = src.find("\\", pos)
        if idx < 0:
            out.append(_strip_comments_plain(src[pos:]))
            break
        if idx > pos:
            out.append(_strip_comments_plain(src[pos:idx]))
        m = CMD_HEAD_RX.match(src, idx)
        if m is not None and m.group(1) in ("url", "path", "href"):
            a1 = read_braced_arg(src, m.end(), verbatim=True)
            if a1 is not None:
                out.append(f"\\{m.group(1)}{{{_URL_WRAP_RX.sub('', a1[0])}}}")
                pos = a1[1]
                continue
        if idx + 1 < n and src[idx + 1] == "%":
            out.append("\\%")
            pos = idx + 2
        else:
            out.append("\\")
            pos = idx + 1
    return "".join(out)
