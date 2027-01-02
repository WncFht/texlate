r"""译文侧预处理与 splice 后确定性修复链及 ``seg_join`` 接缝守卫。

仅在有译文时启用；identity 路径保持逐字节不变。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.core.texscan import mask_tex, mask_tex_and_math, needs_seam_space
from texlate.core.text import CJK_RANGES, apply_edits, is_cjk_cp
from texlate.latex.chars import is_escaped_bs, match_brace, match_bracket, ws_skip
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import DISPLAY_MATH_ENVS, REGISTRY, CmdFlags

if TYPE_CHECKING:
    from texlate.latex.model import ScanResult, Span

_CJK_RX = re.compile(
    r"(\\[a-zA-Z@]+\*?)(?=["
    + "".join(f"{chr(lo)}-{chr(hi)}" if lo != hi else chr(lo) for lo, hi in CJK_RANGES)
    + "])"
)


def _insert_masked(s: str, rx: re.Pattern[str], piece: str) -> str:
    # 在等长 mask_tex 视图定位，逆序回放原串以避开 verbatim/comment 且不错位
    hits = [(m.end(), m.end(), piece) for m in rx.finditer(mask_tex(s))]
    return apply_edits(s, hits)


def cjk_glue_fix(s: str) -> str:
    r"""在控制字紧接 CJK 字符时插入空格。"""
    return _insert_masked(s, _CJK_RX, " ")


_CJK_PUNCT_RIGHT = "，。、；：？！’”）】》〉」』〕〗"
# 断 xeCJK CheckFullRight 前瞻，防展开伪环境 \end<env> 报错；排除 \n\n 段界
_CJK_PUNCT_CLOSE_RX = re.compile(
    r"[" + _CJK_PUNCT_RIGHT + r"](?=[ \t]*(?:\n[ \t]*)?\\(?:end\{|\)|\]))"
)


def cjk_punct_close_guard(s: str) -> str:
    r"""在 CJK 右标点紧贴 ``\end{``/``\)``/``\]`` 前插入 ``{}`` 断前瞻链。"""
    return _insert_masked(s, _CJK_PUNCT_CLOSE_RX, "{}")


_DBL_BRACE_ARG_RX = re.compile(
    r"\\(citealp|citep|citet|autoref|eqref|pageref|nameref|footref"
    r"|footnote|label|cref|Cref|cite|ref)(\*?)[ \t]*\{\s*\{([^{}]*)\}\s*\}"
)


def dblbrace_arg_fix(s: str) -> str:
    r"""折叠引用/标签族命令的双层花括号 ``\ref{{key}}`` → ``\ref{key}``。"""
    masked = mask_tex(s)
    edits = [
        (
            m.start(),
            m.end(),
            "\\" + m.group(1) + (m.group(2) or "") + "{" + m.group(3) + "}",
        )
        for m in _DBL_BRACE_ARG_RX.finditer(masked)
    ]
    return apply_edits(s, edits)


_CJK_MACRO_RX = re.compile(
    r"\\(?:cite[a-z*]*|mbox|(?:cref|Cref|ref|eqref)\*?)(?![a-zA-Z@])"
)


def _scan_macro_end(masked: str, start: int) -> int | None:
    """从宏名结尾位置跳过可选 ``[...]`` 与必需 ``{...}``（支持任意花括嵌套）。"""
    i, n = start, len(masked)
    while i < n and masked[i] == "[":
        nxt = match_bracket(masked, i, verbatim=True)
        if nxt is None:
            return None
        i = nxt
    if i >= n or masked[i] != "{":
        return None
    return match_brace(masked, i, verbatim=True)


def _space_run_before(s: str, masked: str, pos: int) -> tuple[int, int] | None:
    r"""若 ``pos`` 之前是紧跟 CJK 的未遮盖 ``[ \t~]+``，返回该空白区间。"""
    start = pos
    while start > 0 and masked[start - 1] == s[start - 1] and s[start - 1] in " \t~":
        start -= 1
    if (
        start < pos
        and start > 0
        and masked[start - 1] == s[start - 1]
        and is_cjk_cp(ord(s[start - 1]))
    ):
        return (start, pos)
    return None


def _space_run_after(s: str, masked: str, pos: int) -> tuple[int, int] | None:
    r"""若 ``pos`` 之后是紧接 CJK 的未遮盖 ``[ \t~]+``，返回该空白区间。"""
    end, n = pos, len(masked)
    while end < n and masked[end] == s[end] and s[end] in " \t~":
        end += 1
    if end > pos and end < n and masked[end] == s[end] and is_cjk_cp(ord(s[end])):
        return (pos, end)
    return None


def _find_matching_open(
    masked: str, body_start: int, close_pos: int, open_ch: str, close_ch: str
) -> int | None:
    """从 ``close_pos``（指向 ``close_ch``）向左查找配对的 ``open_ch``。"""
    depth = 1
    j = close_pos - 1
    while j >= body_start:
        ch = masked[j]
        if ch in (open_ch, close_ch) and not is_escaped_bs(masked, j):
            if ch == close_ch:
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return j
        j -= 1
    return None


# 排除 subequations 容器
_DMATH_BASE_ENVS = sorted(
    {e.rstrip("*") for e in DISPLAY_MATH_ENVS if e.rstrip("*") != "subequations"},
    key=len,
    reverse=True,
)
_DMATH_ENV_NAMES = "|".join(re.escape(e) for e in _DMATH_BASE_ENVS)
_DISPLAY_MATH_TOK_RX = re.compile(
    rf"\\(?P<kind>begin|end)\{{(?P<env>(?:{_DMATH_ENV_NAMES})\*?)\}}"
    r"|\\(?P<brk>[\[\]])"
    r"|(?P<dd>\$\$)"
)
_POST_DMATH_PUNCT_RX = re.compile(r"([ \t]*(?:\n[ \t]*)?)([，。；：、,.;:]+)")
_TLXM_END_SKIP_RX = re.compile(r"\\Tlx(?:ME|DE)\{\d+\}")
_DMATH_TRAILING_PUNCT = frozenset({",", ".", ";", ":"})
_DMATH_PUNCT_MAP: dict[str, str] = {
    "。": ".",
    "，": ",",
    "；": ";",
    ".": ".",
    ",": ",",
    ";": ";",
}
_DMATH_INNER_ENV_ALL_RX = re.compile(
    r"\\end\{(?P<inner>aligned|split|gathered|alignedat|cases|dcases|rcases)\}$"
)
_DMATH_INNER_ENV_FOLD_NAMES = frozenset({"aligned", "split", "gathered", "alignedat"})
_DMATH_TRIVIAL_CS_RX = re.compile(
    r"\\(?:nonumber|notag|quad|qquad|hfill)(?![a-zA-Z@])$"
)
_DMATH_BRACED_SKIP_RX = re.compile(r"\\(?:label|tag|hspace|[hv]?phantom)\*?[ \t]*$")
_DMATH_TEXT_WRAP_RX = re.compile(r"\\(?:text|mbox|textrm|mathrm)[ \t]*$")
_DMATH_RIGHT_NULL_RX = re.compile(r"\\right[ \t]*\.$")
_DMATH_SHORT_TAILS: tuple[tuple[str, int], ...] = (
    (r"\\*", 3),
    (r"\\", 2),
    (r"\,", 2),
    (r"\;", 2),
    (r"\:", 2),
    (r"\!", 2),
)


def _skip_dmath_linebreak_opt(masked: str, body_start: int, pos: int) -> int | None:
    r"""若 ``pos`` 之前是 ``\\[opt]`` 或 ``\\*[opt]``（允许空白间距），返回其起始偏移。"""
    lb = _find_matching_open(masked, body_start, pos - 1, "[", "]")
    if lb is None:
        return None
    before_lb = lb
    while before_lb > body_start and masked[before_lb - 1] in " \t":
        before_lb -= 1
    for tok, width in ((r"\\*", 3), (r"\\", 2)):
        start = before_lb - width
        if (
            start >= body_start
            and masked[start:before_lb] == tok
            and not is_escaped_bs(masked, start)
        ):
            return start
    return None


def _skip_dmath_braced_skip(masked: str, body_start: int, pos: int) -> int | None:
    r"""若 ``pos`` 之前是 ``\label``/``\tag``/``\hspace``/``\phantom`` 族，返回起点。"""
    lb = _find_matching_open(masked, body_start, pos - 1, "{", "}")
    if lb is None:
        return None
    if (m := _DMATH_BRACED_SKIP_RX.search(masked, body_start, lb)) is not None:
        start = m.start()
        if not is_escaped_bs(masked, start):
            return start
    return None


def _skip_dmath_tail_atom(
    masked: str, body_start: int, pos: int
) -> tuple[int | None, bool]:
    """尝试在 ``pos`` 之前剥离一个显示数学尾随噪声项。

    返回 ``(new_pos, update_insert_pos)``；未命中返回 ``(None, False)``。
    """
    if (m := _DMATH_INNER_ENV_ALL_RX.search(masked, body_start, pos)) is not None:
        return m.start(), m.group("inner") in _DMATH_INNER_ENV_FOLD_NAMES
    if (m := _DMATH_TRIVIAL_CS_RX.search(masked, body_start, pos)) is not None:
        start = m.start()
        if not is_escaped_bs(masked, start):
            return start, True
    for tok, width in _DMATH_SHORT_TAILS:
        start = pos - width
        if (
            start >= body_start
            and masked[start:pos] == tok
            and not is_escaped_bs(masked, start)
        ):
            return start, True
    last_ch = masked[pos - 1]
    if last_ch == "~" and not is_escaped_bs(masked, pos - 1):
        return pos - 1, True
    if last_ch in ("]", "}") and not is_escaped_bs(masked, pos - 1):
        nxt = (
            _skip_dmath_linebreak_opt(masked, body_start, pos)
            if last_ch == "]"
            else _skip_dmath_braced_skip(masked, body_start, pos)
        )
        if nxt is not None:
            return nxt, True
    return None, False


def _unwrap_dmath_text_tail(
    s: str, masked: str, body_start: int, pos: int
) -> tuple[str, int | None]:
    r"""解析末尾 ``\text{...}`` / ``\mbox{...}`` / ``\textrm{...}`` / ``\mathrm{...}``。

    返回 ``("skip", start)``（空文本或纯间距继续回退）、``("hit", ord)``（命中末字符）
    或 ``("none", None)``（非文本包裹或末字符为转义标点）。
    """
    lb = (
        _find_matching_open(masked, body_start, pos - 1, "{", "}")
        if masked[pos - 1] == "}" and not is_escaped_bs(masked, pos - 1)
        else None
    )
    m = _DMATH_TEXT_WRAP_RX.search(masked, body_start, lb) if lb is not None else None
    start = m.start() if m is not None else -1
    if lb is None or start < 0 or is_escaped_bs(masked, start):
        return "none", None
    inner = masked[lb + 1 : pos - 1].strip()
    if not inner or inner in (r"\,", r"\:", r"\;", r"\!"):
        return "skip", start
    eff_ch = inner[-1]
    if is_escaped_bs(inner, len(inner) - 1):
        return "none", None
    if eff_ch == "\\" and not is_escaped_bs(inner, len(inner) - 1):
        return "none", None
    if s[lb + 1 : pos - 1].strip()[-1:] == eff_ch:
        return "hit", ord(eff_ch)
    return "none", None


def _rstrip_dmath_ws_and_ctrl_space(masked: str, body_start: int, pos: int) -> int:
    r"""向左剥离末尾空白及 ``\ `` / ``\<tab>`` / ``\<nl>`` 控制空格。"""
    while pos > body_start:
        skipped_ws = False
        while pos > body_start and masked[pos - 1] in " \t\r\n":
            pos -= 1
            skipped_ws = True
        if (
            skipped_ws
            and pos > body_start
            and masked[pos - 1] == "\\"
            and not is_escaped_bs(masked, pos - 1)
        ):
            pos -= 1
            continue
        break
    return pos


def _scan_dmath_tail(
    s: str, masked: str, body_start: int, close_start: int
) -> tuple[str | None, int]:
    pos = close_start
    insert_pos: int | None = None
    while pos > body_start:
        pos = _rstrip_dmath_ws_and_ctrl_space(masked, body_start, pos)
        if pos <= body_start:
            break
        nxt, upd_ins = _skip_dmath_tail_atom(masked, body_start, pos)
        if nxt is not None:
            if not upd_ins and insert_pos is None:
                # cases 族外层包装在 \end{cases} 后折入标点
                insert_pos = pos
            pos = nxt
            continue
        kind, val = _unwrap_dmath_text_tail(s, masked, body_start, pos)
        if kind == "skip" and val is not None:
            pos = val
            continue
        if kind == "hit" and val is not None:
            return chr(val), (insert_pos if insert_pos is not None else pos)
        if (
            m := _DMATH_RIGHT_NULL_RX.search(masked, body_start, pos)
        ) is not None and not is_escaped_bs(masked, m.start()):
            return ")", (insert_pos if insert_pos is not None else pos)
        eff_idx = pos - 1
        if masked[eff_idx] != s[eff_idx] or (
            masked[eff_idx] == "\\" and not is_escaped_bs(masked, eff_idx)
        ):
            return None, body_start
        return s[eff_idx], (insert_pos if insert_pos is not None else pos)
    return None, body_start


def _pop_matching_env(stack: list[tuple[str, str, int]], env: str) -> int | None:
    """在栈顶向下查找匹配的显示数学环境并弹栈，返回其 ``body_start``。"""
    for idx in range(len(stack) - 1, -1, -1):
        if stack[idx][0] == "env" and stack[idx][1] == env:
            body_start = stack[idx][2]
            del stack[idx:]
            return body_start
    return None


def _step_dmath_stack(
    stack: list[tuple[str, str, int]], m: re.Match[str], start: int, end: int
) -> tuple[int, int, int] | None:
    """用单枚显示数学定界符推进配对栈，闭合时返回区间三元组。"""
    kind = m.group("kind")
    if kind == "begin":
        stack.append(("env", m.group("env"), end))
        return None
    if kind == "end":
        bs = _pop_matching_env(stack, m.group("env"))
        return (bs, start, end) if bs is not None else None
    brk = m.group("brk")
    if brk == "[":
        if not (stack and stack[-1][0] == "dd"):
            stack.append(("brk", "", end))
        return None
    if brk == "]":
        return (stack.pop()[2], start, end) if stack and stack[-1][0] == "brk" else None
    if stack and stack[-1][0] == "dd":
        return (stack.pop()[2], start, end)
    if not stack:
        stack.append(("dd", "", end))
    return None


def _iter_display_math_spans(masked: str, s: str) -> list[tuple[int, int, int]]:
    """配对扫描显示数学区间，返回 ``(body_start, close_start, close_end)`` 列表。"""
    spans: list[tuple[int, int, int]] = []
    stack: list[tuple[str, str, int]] = []
    for m in _DISPLAY_MATH_TOK_RX.finditer(masked):
        start, end = m.start(), m.end()
        if masked[start:end] != s[start:end] or is_escaped_bs(masked, start):
            continue
        if (closed := _step_dmath_stack(stack, m, start, end)) is not None:
            spans.append(closed)
    return spans


def _dmath_span_edits(
    s: str, masked: str, body_start: int, close_start: int, close_end: int
) -> list[tuple[int, int, str]]:
    """计算单个显示数学闭合符后的标点修复编辑列表。"""
    after_end = close_end
    if (tm := _TLXM_END_SKIP_RX.match(masked, after_end)) is not None:
        after_end = tm.end()
    am = _POST_DMATH_PUNCT_RX.match(masked, after_end)
    if am is None:
        return []
    p_start, p_end = am.start(2), am.end(2)
    post_run = s[p_start:p_end]
    ws = s[after_end:p_start]
    if (
        masked[p_start:p_end] != post_run
        or masked[after_end:p_start] != ws
        or ".." in post_run
    ):
        return []
    del_start = after_end + ws.rfind("\n") + 1 if "\n" in ws else after_end
    tail_ch, insert_pos = _scan_dmath_tail(s, masked, body_start, close_start)
    if tail_ch is None:
        return []
    if tail_ch in _DMATH_TRAILING_PUNCT:
        return [(del_start, p_end, "")]
    mapped = _DMATH_PUNCT_MAP.get(post_run[0])
    return (
        [(insert_pos, insert_pos, mapped), (del_start, p_end, "")]
        if mapped is not None
        else []
    )


def post_display_math_punct_fix(s: str) -> str:
    r"""清理显示数学块闭合符后的孤立标点。"""
    if not any(ch in s for ch in "，。；：、,.;:"):
        return s
    masked = mask_tex(s)
    edits: list[tuple[int, int, str]] = []
    for body_start, close_start, close_end in _iter_display_math_spans(masked, s):
        edits.extend(_dmath_span_edits(s, masked, body_start, close_start, close_end))
    return apply_edits(s, edits)


_CJK_MIXED_PAREN_RX = re.compile(
    r"\(([A-Za-z0-9][A-Za-z0-9.,\-\u2013\u2014~ ]{0,15})）"
    r"|（([A-Za-z0-9][A-Za-z0-9.,\-\u2013\u2014~ ]{0,15})\)"
)


def cjk_mixed_paren_fix(s: str) -> str:
    r"""统一短 ASCII 标签的半全角混配括号。"""
    if "（" not in s and "）" not in s:
        return s
    masked = mask_tex_and_math(s)
    edits: list[tuple[int, int, str]] = []
    for m in _CJK_MIXED_PAREN_RX.finditer(masked):
        start, end = m.start(), m.end()
        if masked[start:end] != s[start:end]:
            continue
        if is_escaped_bs(s, start):
            continue
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        edits.append((start, end, f"({inner})"))
    return apply_edits(s, edits)


def cjk_macro_space_fix(s: str) -> str:
    r"""清除 CJK 汉字与常见引用/``\mbox`` 宏间的多余 ``[ \t~]+``。"""
    if "\\" not in s or (" " not in s and "\t" not in s and "~" not in s):
        return s
    masked = mask_tex_and_math(s)
    edits: list[tuple[int, int, str]] = []
    for m in _CJK_MACRO_RX.finditer(masked):
        if (before := _space_run_before(s, masked, m.start())) is not None:
            edits.append((*before, ""))
        arg_end = _scan_macro_end(masked, m.end())
        if (
            arg_end is not None
            and (after := _space_run_after(s, masked, arg_end)) is not None
        ):
            edits.append((*after, ""))
    return apply_edits(s, edits)


# \relax 防 TeX 继续向前扫描 plus/minus
_CJK_PUNCT_BREAK_GLUE = r"\hskip 0pt\relax"
_CJK_PUNCT_MACRO_BREAK_RX = re.compile(
    r"[、；，。：](?=\\(?:texttt|textbf|textit|emph|url|nolinkurl|path|code|textsf|textsc)(?![a-zA-Z@]))"
)
# 书签/PDF 字符串参数区跳过零宽胶水注入，防 hyperref 报错
_PDFSTRING_MACRO_BRACES: dict[str, int] = {
    "shorttitle": 1,
    "titlerunning": 1,
    "authorrunning": 1,
    **{
        n: max(
            1,
            sum(1 for p in e.spec if p.kind.value in ("m", "v")),
        )
        for n in (
            REGISTRY.cmds_with(CmdFlags.MOVING_CTX)
            | {
                "paragraph",
                "subparagraph",
                "hypersetup",
                "texorpdfstring",
                "pdfbookmark",
            }
        )
        if (e := REGISTRY.lookup_cmd(n)) is not None
        and n
        not in (
            "caption",
            "subcaption",
            "subcaptionbox",
            "captionof",
            "tablecaption",
            "thanks",
        )
    },
}
_PDFSTRING_MACRO_RX = re.compile(
    r"\\(?P<name>"
    + "|".join(sorted(_PDFSTRING_MACRO_BRACES, key=len, reverse=True))
    + r"|pdfstringdef)\*?(?![a-zA-Z@])"
)


def _skip_delimited_seq(masked: str, pos: int, open_ch: str, count: int | None) -> int:
    """从 ``pos`` 起连续跳过可选 ``[...]``（``count=None``）或最多 ``count`` 个 ``{...}`` 参数。"""
    n = len(masked)
    done = 0
    while pos < n and masked[pos] == open_ch and (count is None or done < count):
        nxt = (
            match_bracket(masked, pos, verbatim=True)
            if open_ch == "["
            else match_brace(masked, pos, verbatim=True)
        )
        if nxt is None:
            return n
        pos = ws_skip(masked, nxt)
        done += 1
    return pos


def _scan_pdfstring_args_end(masked: str, name: str, start: int) -> int | None:
    """从宏名结尾起扫描可选与必选参数，返回遮盖结束位置（无参数返回 ``None``）。"""
    n = len(masked)
    pos = ws_skip(masked, start)
    if name == "pdfstringdef" and pos < n and masked[pos] == "\\":
        pos += 1
        while pos < n and (masked[pos].isalpha() or masked[pos] == "@"):
            pos += 1
        pos = ws_skip(masked, pos)
    n_braces = 1 if name == "pdfstringdef" else _PDFSTRING_MACRO_BRACES[name]
    arg_start = pos
    pos = _skip_delimited_seq(masked, pos, "[", None)
    pos = _skip_delimited_seq(masked, pos, "{", n_braces)
    return min(pos, n) if pos > arg_start else None


def _mask_pdfstring_args(masked: str, s: str) -> str:
    r"""在 ``masked`` 副本上将章节标题/书签/``\texorpdfstring`` 等宏的参数区等长遮盖为 ``\x00``。"""
    out: list[str] | None = None
    for m in _PDFSTRING_MACRO_RX.finditer(masked):
        if masked[m.start() : m.end()] != s[m.start() : m.end()]:
            continue
        end = _scan_pdfstring_args_end(masked, m.group("name"), m.end())
        if end is None:
            continue
        if out is None:
            out = list(masked)
        out[m.start() : end] = ["\x00"] * (end - m.start())
    return "".join(out) if out is not None else masked


def cjk_punct_macro_break_fix(s: str) -> str:
    r"""在 CJK 标点与紧随内联文本宏间插入零宽可断胶水 ``\hskip 0pt\relax``。"""
    if "\\" not in s or not any(ch in s for ch in "、；，。："):
        return s
    masked = _mask_pdfstring_args(mask_tex_and_math(s), s)
    edits = [
        (m.end(), m.end(), _CJK_PUNCT_BREAK_GLUE)
        for m in _CJK_PUNCT_MACRO_BREAK_RX.finditer(masked)
        if masked[m.start()] == s[m.start()] and masked[m.end()] == s[m.end()]
    ]
    return apply_edits(s, edits)


POST_FIXES = (
    cjk_glue_fix,
    post_display_math_punct_fix,
    cjk_mixed_paren_fix,
    cjk_punct_close_guard,
    dblbrace_arg_fix,
    cjk_macro_space_fix,
    cjk_punct_macro_break_fix,
)


def apply_post_fixes(text: str) -> str:
    """按 ``POST_FIXES`` 顺序执行全部译文后处理修复。"""
    for fn in POST_FIXES:
        text = fn(text)
    return text


LATIN_ITEM_RX = re.compile(r"\\item(?=[A-Z])")
_LINESTART_CS_RX = re.compile(r"(?m)^[ \t]*\\([a-zA-Z@]+)")


def _restore_linestarts(vtex: str, span: Span, zh: str) -> str:
    # 仅复位 text␣\X → text\n\X，避免在已有空白前拆出空行变成 \par
    names = {m.group(1) for m in _LINESTART_CS_RX.finditer(vtex, span.start, span.end)}
    if not names:
        return zh
    rx = re.compile(
        r"(?m)(?<=\S)[ \t]+(\\(?:"
        + "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
        + r")(?![a-zA-Z@]))"
    )
    return rx.sub(r"\n\g<1>", zh)


def seg_join(segs: list[str]) -> str:
    r"""拼接展开段，在 ``\cs`` 尾与字母头接缝处补空格。"""
    out: list[str] = []
    for seg in segs:
        if not seg:
            continue
        if out and needs_seam_space(out[-1], seg):
            out.append(" ")
        out.append(seg)
    return "".join(out)


# fmt: off
_TEXT_TO_MATH: dict[str, str] = {
    # 希腊小写
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ε": r"\epsilon", "ϵ": r"\varepsilon", "ζ": r"\zeta", "η": r"\eta",
    "θ": r"\theta", "ϑ": r"\vartheta", "ι": r"\iota", "κ": r"\kappa",
    "ϰ": r"\varkappa", "λ": r"\lambda", "μ": r"\mu", "µ": r"\mu",
    "ν": r"\nu", "ξ": r"\xi", "ο": r"\mathrm{o}", "π": r"\pi",
    "ϖ": r"\varpi", "ρ": r"\rho", "ϱ": r"\varrho", "σ": r"\sigma",
    "ς": r"\varsigma", "τ": r"\tau", "υ": r"\upsilon", "φ": r"\phi",
    "ϕ": r"\varphi", "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega",
    # 希腊大写（与拉丁同形的归 \mathrm，避免 \Alpha 等非标准命令）
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda",
    "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma", "Υ": r"\Upsilon",
    "Φ": r"\Phi", "Χ": r"\Chi", "Ψ": r"\Psi", "Ω": r"\Omega",
    "Α": r"\mathrm{A}", "Β": r"\mathrm{B}", "Ε": r"\mathrm{E}",
    "Ζ": r"\mathrm{Z}", "Η": r"\mathrm{H}", "Ι": r"\mathrm{I}",
    "Κ": r"\mathrm{K}", "Μ": r"\mathrm{M}", "Ν": r"\mathrm{N}",
    "Ο": r"\mathrm{O}", "Ρ": r"\mathrm{P}", "Τ": r"\mathrm{T}",
    "Ϝ": r"\digamma", "ϝ": r"\digamma",
    # 数学算子/关系/箭头/界符（文本字体必缺）
    "−": "-", "′": "'", "″": "''", "‴": "'''", "⁗": "''''",
    "∂": r"\partial", "∇": r"\nabla", "∈": r"\in", "∉": r"\notin",
    "∋": r"\ni", "∏": r"\prod", "∐": r"\coprod", "∑": r"\sum",
    "√": r"\surd", "∞": r"\infty", "∫": r"\int", "∬": r"\iint",
    "∭": r"\iiint", "∮": r"\oint", "∧": r"\wedge", "∨": r"\vee",
    "∩": r"\cap", "∪": r"\cup", "⊂": r"\subset", "⊃": r"\supset",
    "⊆": r"\subseteq", "⊇": r"\supseteq", "⊄": r"\nsubseteq",
    "⊈": r"\nsubseteq", "⊊": r"\subsetneq", "⊋": r"\supsetneq",
    "∀": r"\forall", "∃": r"\exists", "∄": r"\nexists", "∅": r"\emptyset",
    "∝": r"\propto", "∼": r"\sim", "≃": r"\simeq", "≅": r"\cong",
    "≡": r"\equiv", "≈": r"\approx", "≤": r"\leq", "≥": r"\geq",
    "≠": r"\neq", "≪": r"\ll", "≫": r"\gg", "⊗": r"\otimes",
    "⊕": r"\oplus", "⊖": r"\ominus", "⊙": r"\odot", "⊘": r"\oslash",
    "∘": r"\circ", "∗": r"\ast", "⋅": r"\cdot", "⋆": r"\star",
    "→": r"\to", "←": r"\leftarrow", "↑": r"\uparrow", "↓": r"\downarrow",
    "↔": r"\leftrightarrow", "↕": r"\updownarrow", "⇐": r"\Leftarrow",
    "⇒": r"\Rightarrow", "⇑": r"\Uparrow", "⇓": r"\Downarrow",
    "⇔": r"\Leftrightarrow", "↦": r"\mapsto", "⟨": r"\langle",
    "⟩": r"\rangle", "⌈": r"\lceil", "⌉": r"\rceil", "⌊": r"\lfloor",
    "⌋": r"\rfloor", "∥": r"\parallel", "∤": r"\nmid", "ℏ": r"\hbar",
    "ℓ": r"\ell", "ℜ": r"\Re", "ℑ": r"\Im", "ℵ": r"\aleph",
    "⊥": r"\perp", "≺": r"\prec", "≻": r"\succ", "⪯": r"\preceq",
    "⪰": r"\succeq", "⊢": r"\vdash", "⊣": r"\dashv", "⊨": r"\models",
    "◦": r"\circ",
}
# fmt: on

_UNICODE_MATH_RX = re.compile("[" + "".join(re.escape(c) for c in _TEXT_TO_MATH) + "]")
PAR_RUN_RX = re.compile(r"\n(?:[ \t\r]*\n)+")
# 同时跳过 typed [[X_n]] 与裸 [[NAME]] 占位符
_TRANS_PH_RX = re.compile(rf"((?:{PH_RX.pattern})|(?:\[\[[A-Z][A-Z_]*\]\]))")


def unicode_math_fix(zh: str) -> str:
    r"""将译文非占位符段内的游离 Unicode 数学字符包为 ``$...$``。"""
    parts = _TRANS_PH_RX.split(zh)
    out: list[str] = []
    for i, seg in enumerate(parts):
        if i % 2:
            out.append(seg)
        else:
            out.append(
                _UNICODE_MATH_RX.sub(lambda m: f"${_TEXT_TO_MATH[m.group(0)]}$", seg)
            )
    return "".join(out)


def transform_zh_chunk(vtex: str, span: Span, zh: str) -> str:
    r"""执行单条译文预处理链。"""
    return LATIN_ITEM_RX.sub(
        r"\\item ",
        unicode_math_fix(_restore_linestarts(vtex, span, zh)),
    )


def translation_tokens(
    res: ScanResult, translations: dict[int, str] | None
) -> dict[str, str]:
    r"""构造 ``{"[[CHUNK_k]]": 预处理后译文}`` 映射。"""
    if translations is None:
        return {}
    return {
        f"[[CHUNK_{k}]]": (
            transform_zh_chunk(res.vtex, res.chunks[k].span, v)
            if isinstance(k, int) and 0 <= k < len(res.chunks)
            else LATIN_ITEM_RX.sub(r"\\item ", unicode_math_fix(v))
        )
        for k, v in translations.items()
    }
