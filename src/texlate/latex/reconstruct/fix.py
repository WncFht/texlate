r"""``latex.reconstruct.fix`` — splice 译文侧修正链。

``translations`` 落盘前的逐条/全局修正：``_restore_linestarts`` 行首
``\cs`` 归位 → ``unicode_math_fix`` → ``LATIN_ITEM_RX`` 保险丝（
``translation_tokens`` 逐条同序施加）；splice 后 ``cjk_glue_fix`` /
``post_display_math_punct_fix`` / ``cjk_mixed_paren_fix`` /
``cjk_punct_close_guard`` / ``dblbrace_arg_fix`` / ``cjk_macro_space_fix`` /
``cjk_punct_macro_break_fix``
全局修正；``seg_join`` 接缝守卫平铺/展开两级共用。全部只在有译文时启用
——identity 路径保持逐字节。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.core.nets import needs_seam_space
from texlate.core.texscan import mask_tex
from texlate.core.text import CJK_RANGES, is_cjk_cp
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import DISPLAY_MATH_ENVS, MATH_ENVS

if TYPE_CHECKING:
    from texlate.latex.model import ScanResult, Span

_CJK_RX = re.compile(
    r"(\\[a-zA-Z@]+\*?)(?=["
    + "".join(f"{chr(lo)}-{chr(hi)}" if lo != hi else chr(lo) for lo, hi in CJK_RANGES)
    + "])"
)


def _insert_masked(s: str, rx: re.Pattern[str], piece: str) -> str:
    r"""``mask_tex`` 视图命中点后插 ``piece``（verbatim/comment 体字面不可编辑，逆序回放）。

    命中位在等长遮盖视图上取——遮盖位与原串逐字节对齐，逆序回放使前序
    插入不扰后序命中位。``cjk_glue_fix``/``cjk_punct_close_guard`` 同骨架。
    """
    hits = [m.end() for m in rx.finditer(mask_tex(s))]
    for pos in reversed(hits):
        s = s[:pos] + piece + s[pos:]
    return s


def cjk_glue_fix(s: str) -> str:
    r"""``\cmd这是`` → ``\cmd 这是``：控制字后直接贴 CJK 时插空格。

    控制字后随空格在 TeX 里被吸收 → 源码语义不变，渲染更稳。
    命中点在 ``mask_tex`` 视图上找——verbatim/comment 体内的 ``\cmd中``
    是字面内容，不可编辑（等长遮盖位对齐，逆序回放）。
    """
    return _insert_masked(s, _CJK_RX, " ")


#: FullRight 类 CJK 标点（xeCJK punct 类右半族）——与暴露面普查口径一致。
_CJK_PUNCT_RIGHT = "，。、；：？！’”）】》〉」』〕〗"

#: CJK 标点前瞻护栏命中形：``。\end{sl}`` → ``。{}\end{sl}``。
#: xeCJK CheckFullRight（默认 on）对标点后 token 做 peek 前瞻，
#: ``\peek_remove_spaces`` 跳空格——``。 \end`` 同样踩。前瞻把
#: ``\end{env}`` 部分展开，fake env（``\end<env>`` 未定义，作者
#: 速记宏对产物）时 ``\endsl`` 上抛 undefined_cs（0806.2915
#: W157，pipe 11 err/base clean）。跟随者白名单只收 close-ish：
#: ``\end{``/``\)``/``\]``——``\(``（1623 良性 hits）、``\cite``
#: 类字母 cs（54k hits）前瞻不误伤，收入即过度改写。
#: ``[ \t]*(?:\n[ \t]*)?`` 容 ≤1 换行（单 ``\n``≡空格 token，前瞻
#: 照跳）；``\n\n``=``\par`` 天然断链，排除在匹配外。
_CJK_PUNCT_CLOSE_RX = re.compile(
    r"[" + _CJK_PUNCT_RIGHT + r"](?=[ \t]*(?:\n[ \t]*)?\\(?:end\{|\)|\]))"
)


def cjk_punct_close_guard(s: str) -> str:
    r"""CJK 标点后贴 close-ish token → 标点后插 ``{}`` 断前瞻链。

    ``{}`` 空组是恒等 token（无输出、非空格），peek 前瞻落在 ``{}``
    上即断链，不再吞 ``\end``/``\)``/``\]``——可对全部暴露点无条件
    适用，无需探测 ``\end<env>`` 是否有定义。命中点取 ``mask_tex``
    视图（verbatim/comment 体字面不可编辑），原串逆序回放——与
    ``cjk_glue_fix`` 同规。
    """
    return _insert_masked(s, _CJK_PUNCT_CLOSE_RX, "{}")


#: 引用/标签族 ``\cs{{key}}`` 双层花括形（译文侧偶发机械错——1003.0675
#: ``\ref{{key}}`` ×13 实证，内层组使 key 名带上 ``{}`` 即 undefined ref）。
#: 仅当外层组恰为单层内组时折叠（``{a{b}c}``/``{{a},{b}}`` 非机械形不收），
#: 名字长名在前免 ``cite`` 前缀吞 ``citep``/``citet`` 命中。
_DBL_BRACE_ARG_RX = re.compile(
    r"\\(citealp|citep|citet|autoref|eqref|pageref|nameref|footref"
    r"|footnote|label|cref|Cref|cite|ref)(\*?)[ \t]*\{\s*\{([^{}]*)\}\s*\}"
)


def dblbrace_arg_fix(s: str) -> str:
    r"""``\ref{{key}}`` → ``\ref{key}``：译文双层花括机械折叠（splice 后归一）。

    只在译文路径启用（identity 面保持逐字节）；命中点取 ``mask_tex``
    遮盖视图——verbatim/comment 体内的字面 ``{{}}`` 不动——原串逆序
    回放替换（``_insert_masked`` 同骨架，插换同位）。
    """
    masked = mask_tex(s)
    edits = [
        (
            m.start(),
            m.end(),
            "\\" + m.group(1) + (m.group(2) or "") + "{" + m.group(3) + "}",
        )
        for m in _DBL_BRACE_ARG_RX.finditer(masked)
    ]
    for start, end, repl in reversed(edits):
        s = s[:start] + repl + s[end:]
    return s


_CJK_MACRO_RX = re.compile(
    r"\\(?:cite[a-z*]*|mbox|(?:cref|Cref|ref|eqref)\*?)(?![a-zA-Z@])"
)


def _find_math_end(masked: str, start: int, close: str) -> int:
    """从数学定界符之后起扫描到对应闭合定界符结尾（尊重反斜杠转义）。"""
    j, n = start, len(masked)
    while j < n:
        if masked[j] == "\\":
            if masked.startswith(close, j):
                return j + len(close)
            j += 2
            continue
        if masked.startswith(close, j):
            return j + len(close)
        j += 1
    return n


#: 遮盖视图使用的数学环境名（单源取自 ``MATH_ENVS``，显式排除外层编号容器 ``subequations``）
_MASK_MATH_ENV_BASE = sorted(
    {e.rstrip("*") for e in MATH_ENVS if e.rstrip("*") != "subequations"},
    key=len,
    reverse=True,
)
_MASK_MATH_BEGIN_RX = re.compile(
    rf"\\begin\{{((?:{'|'.join(re.escape(e) for e in _MASK_MATH_ENV_BASE)})\*?)\}}"
)


def _find_math_env_end(masked: str, body_start: int, env: str) -> int:
    r"""从 ``\begin{env}`` 之后扫描到配对 ``\end{env}`` 结尾（支持同名嵌套，未闭合则到 EOF）。"""
    open_tok = f"\\begin{{{env}}}"
    close_tok = f"\\end{{{env}}}"
    depth = 1
    j, n = body_start, len(masked)
    while j < n:
        if masked[j] == "\\":
            if _count_backslashes(masked, j) % 2 == 0:
                if masked.startswith(open_tok, j):
                    depth += 1
                    j += len(open_tok)
                    continue
                if masked.startswith(close_tok, j):
                    depth -= 1
                    j += len(close_tok)
                    if depth == 0:
                        return j
                    continue
            j += 2
            continue
        j += 1
    return n


def _mask_tex_and_math(s: str) -> str:
    r"""在 ``mask_tex`` 基础上额外等长遮盖 ``$...$`` / ``$$...$$`` / ``\(...\)`` / ``\[...\]`` 与 ``MATH_ENVS``。"""
    masked = mask_tex(s)
    out = list(masked)
    i, n = 0, len(masked)
    while i < n:
        ch = masked[i]
        close: str | None = None
        body_start = i
        if ch == "\\":
            if i + 1 < n and masked[i + 1] in ("(", "["):
                close = "\\)" if masked[i + 1] == "(" else "\\]"
                body_start = i + 2
            elif (
                masked.startswith("\\begin{", i)
                and (em := _MASK_MATH_BEGIN_RX.match(masked, i)) is not None
            ):
                end = _find_math_env_end(masked, em.end(), em.group(1))
                out[i:end] = "\x00" * (end - i)
                i = end
                continue
            else:
                i += 2
                continue
        elif ch == "$":
            close = "$$" if i + 1 < n and masked[i + 1] == "$" else "$"
            body_start = i + len(close)
        if close is None:
            i += 1
            continue
        end = _find_math_end(masked, body_start, close)
        out[i:end] = "\x00" * (end - i)
        i = end
    return "".join(out)


def _skip_bracket_arg(masked: str, start: int) -> int | None:
    """跳过一个平衡 ``[...]`` 可选参数（内部跟踪花括深度 ``gdepth``）。"""
    j, n = start + 1, len(masked)
    bdepth, gdepth = 1, 0
    while j < n and bdepth > 0:
        ch = masked[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            gdepth += 1
        elif ch == "}":
            gdepth = max(0, gdepth - 1)
        elif gdepth == 0 and ch in "[]":
            bdepth += 1 if ch == "[" else -1
        j += 1
    return j if bdepth == 0 else None


def _skip_brace_arg(masked: str, start: int) -> int | None:
    """跳过一个平衡 ``{...}`` 必需参数（支持任意嵌套）。"""
    j, n = start + 1, len(masked)
    depth = 1
    while j < n and depth > 0:
        ch = masked[j]
        if ch == "\\":
            j += 2
            continue
        if ch in "{}":
            depth += 1 if ch == "{" else -1
        j += 1
    return j if depth == 0 else None


def _scan_macro_end(masked: str, start: int) -> int | None:
    """从宏名结尾位置跳过可选 ``[...]`` 与必需 ``{...}``（支持任意花括嵌套）。"""
    i, n = start, len(masked)
    while i < n and masked[i] == "[":
        nxt = _skip_bracket_arg(masked, i)
        if nxt is None:
            return None
        i = nxt
    if i >= n or masked[i] != "{":
        return None
    return _skip_brace_arg(masked, i)


def _apply_deletions(s: str, dels: list[tuple[int, int]]) -> str:
    """删除互不重叠的 ``[start, end)`` 区间（O(N) 切片拼接）。"""
    if not dels:
        return s
    dels.sort()
    parts: list[str] = []
    cursor = 0
    for start, end in dels:
        if start < cursor:
            continue
        parts.append(s[cursor:start])
        cursor = end
    parts.append(s[cursor:])
    return "".join(parts)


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


def _count_backslashes(s: str, pos: int) -> int:
    """统计 ``pos`` 之前紧邻的连续反斜杠数量。"""
    n = 0
    j = pos - 1
    while j >= 0 and s[j] == "\\":
        n += 1
        j -= 1
    return n


def _find_matching_open(
    masked: str, body_start: int, close_pos: int, open_ch: str, close_ch: str
) -> int | None:
    """从 ``close_pos``（指向 ``close_ch``）向左查找配对的 ``open_ch``。"""
    depth = 1
    j = close_pos - 1
    while j >= body_start:
        ch = masked[j]
        if ch in (open_ch, close_ch) and _count_backslashes(masked, j) % 2 == 0:
            if ch == close_ch:
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return j
        j -= 1
    return None


#: 参与后置标点修复的显示数学环境（源自 ``DISPLAY_MATH_ENVS`` 单源）：
#: 显式排除 ``subequations``（外层编号包装容器，包裹内部 equation/align，本身并非公式体）
_DMATH_BASE_ENVS = sorted(
    {e.rstrip("*") for e in DISPLAY_MATH_ENVS if e.rstrip("*") != "subequations"},
    key=len,
    reverse=True,
)
_DMATH_ENV_NAMES = "|".join(re.escape(e) for e in _DMATH_BASE_ENVS)
#: 显示数学开/闭定界符扫描正则（环境 / ``\[`` / ``\]`` / ``$$``）
_DISPLAY_MATH_TOK_RX = re.compile(
    rf"\\(?P<kind>begin|end)\{{(?P<env>(?:{_DMATH_ENV_NAMES})\*?)\}}"
    r"|\\(?P<brk>[\[\]])"
    r"|(?P<dd>\$\$)"
)
#: 紧随显示数学闭合符后的标点串（绝不跨空行 ``\n\n``；连续标点单次消费以保幂等）
_POST_DMATH_PUNCT_RX = re.compile(r"([ \t]*(?:\n[ \t]*)?)([，。；：、,.;:]+)")
#: 数学体末尾已有标点集合（分支 A：视为重复，直接删后置标点）
_DMATH_TRAILING_PUNCT = frozenset({",", ".", ";", ":"})
#: 分支 B：后置标点折入数学体时的 ASCII 映射（排除 ``：`` / ``、``）
_DMATH_PUNCT_MAP: dict[str, str] = {
    "。": ".",
    "，": ",",
    "；": ";",
    ".": ".",
    ",": ",",
    ";": ";",
}
#: 内层包裹环境闭合符（分支 A 全部剥离判重；分支 B 仅剥离前 4 类以将标点折入末行）
_DMATH_INNER_ENV_ALL_RX = re.compile(
    r"\\end\{(?P<inner>aligned|split|gathered|alignedat|cases|dcases|rcases)\}$"
)
_DMATH_INNER_ENV_FOLD_NAMES = frozenset({"aligned", "split", "gathered", "alignedat"})
#: 无参数尾随噪声命令（不含 ``\\`` / 间距单字符命令，后二者单独判反斜杠奇偶）
_DMATH_TRIVIAL_CS_RX = re.compile(
    r"\\(?:nonumber|notag|quad|qquad|hfill)(?![a-zA-Z@])$"
)
#: 可跳过带花括参数尾随命令（\label / \tag / \tag* / \hspace / \hspace* / \phantom 族）
_DMATH_BRACED_SKIP_RX = re.compile(r"\\(?:label|tag|hspace|[hv]?phantom)\*?[ \t]*$")
#: 末尾文本包裹命令（提取内部去除空白后的末字符判重）
_DMATH_TEXT_WRAP_RX = re.compile(r"\\(?:text|mbox|textrm|mathrm)[ \t]*$")
#: ``\right.`` 不可见空定界符（末尾的 ``.`` 不是句号）
_DMATH_RIGHT_NULL_RX = re.compile(r"\\right[ \t]*\.$")


#: 短控制序列尾随间距/换行（反斜杠 + 单符 / 双反斜杠 / 星形双反斜杠）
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
            and _count_backslashes(masked, start) % 2 == 0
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
        if _count_backslashes(masked, start) % 2 == 0:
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
        if _count_backslashes(masked, start) % 2 == 0:
            return start, True
    for tok, width in _DMATH_SHORT_TAILS:
        start = pos - width
        if (
            start >= body_start
            and masked[start:pos] == tok
            and _count_backslashes(masked, start) % 2 == 0
        ):
            return start, True
    last_ch = masked[pos - 1]
    if last_ch == "~" and _count_backslashes(masked, pos - 1) % 2 == 0:
        return pos - 1, True
    if last_ch in ("]", "}") and _count_backslashes(masked, pos - 1) % 2 == 0:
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
        if masked[pos - 1] == "}" and _count_backslashes(masked, pos - 1) % 2 == 0
        else None
    )
    m = _DMATH_TEXT_WRAP_RX.search(masked, body_start, lb) if lb is not None else None
    start = m.start() if m is not None else -1
    if lb is None or start < 0 or _count_backslashes(masked, start) % 2 == 1:
        return "none", None
    inner = masked[lb + 1 : pos - 1].strip()
    if not inner or inner in (r"\,", r"\:", r"\;", r"\!"):
        return "skip", start
    eff_ch = inner[-1]
    if _count_backslashes(inner, len(inner) - 1) % 2 == 1:
        return "none", None
    if eff_ch == "\\" and _count_backslashes(inner, len(inner) - 1) % 2 == 0:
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
            and _count_backslashes(masked, pos - 1) % 2 == 0
        ):
            pos -= 1
            continue
        break
    return pos


def _scan_dmath_tail(
    s: str, masked: str, body_start: int, close_start: int
) -> tuple[str | None, int]:
    r"""向左扫描显示数学体，返回 ``(有效末字符, 分支 B 安全插入点)``。

    ``masked`` 自动将 ``%...`` 注释与 verbatim 置为空格，向左跳空白即可
    同时跳过注释与空白；遇到末尾 ``\ `` / ``\<tab>`` / ``\<nl>`` 控制空格
    时一并跳过（绝不将 ``\`` 与插入标点融合成 ``\.``）；遇到 ``\right.``
    空定界符时返回非标点哨兵 ``")"`` 以便分支 B 折入标点；遇到末尾
    ``\text{...}`` / ``\mbox{...}`` / ``\textrm{...}`` / ``\mathrm{...}``
    时，若去除空白后为空或纯间距则继续跳过，若末字符为标点则视作数学体
    有效末字符。
    """
    pos = close_start
    insert_pos: int | None = None
    while pos > body_start:
        pos = _rstrip_dmath_ws_and_ctrl_space(masked, body_start, pos)
        if pos <= body_start:
            break
        nxt, upd_ins = _skip_dmath_tail_atom(masked, body_start, pos)
        if nxt is not None:
            if not upd_ins and insert_pos is None:
                # cases/dcases/rcases 等外层包装：分支 B 插在 \end{cases} 之后；
                # 其余可折入尾随项保持 insert_pos=None，最终落到有效末字符之后（注释/\label/\end{aligned} 之前）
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
        ) is not None and _count_backslashes(masked, m.start()) % 2 == 0:
            return ")", (insert_pos if insert_pos is not None else pos)
        eff_idx = pos - 1
        if masked[eff_idx] != s[eff_idx] or (
            masked[eff_idx] == "\\" and _count_backslashes(masked, eff_idx) % 2 == 0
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
        if masked[start:end] != s[start:end] or _count_backslashes(masked, start) % 2:
            continue
        if (closed := _step_dmath_stack(stack, m, start, end)) is not None:
            spans.append(closed)
    return spans


def _dmath_span_edits(
    s: str, masked: str, body_start: int, close_start: int, close_end: int
) -> list[tuple[int, int, str]]:
    """计算单个显示数学闭合符后的标点修复编辑列表。"""
    am = _POST_DMATH_PUNCT_RX.match(masked, close_end)
    if am is None:
        return []
    p_start, p_end = am.start(2), am.end(2)
    post_run = s[p_start:p_end]
    ws = s[close_end:p_start]
    if (
        masked[p_start:p_end] != post_run
        or masked[close_end:p_start] != ws
        or ".." in post_run
    ):
        return []
    del_start = close_end + ws.rfind("\n") + 1 if "\n" in ws else close_end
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
    r"""清理显示数学块闭合符后孤立的标点（分支 A 删重复，分支 B 折入公式体）。

    仅在 ``mask_tex`` 遮盖视图上配对 ``DISPLAY_MATH_ENVS``（排除外层
    ``subequations`` 容器）、``\[...\]`` 与 ``$$...$$``（开 ``$$`` 绝不
    误判为闭 ``$$``），且不跨空行、不碰省略号 ``..``/``...``、不改动注释
    与 verbatim 体内字面；连续标点单次消费以保证严格幂等。
    """
    if not any(ch in s for ch in "，。；：、,.;:"):
        return s
    masked = mask_tex(s)
    edits: list[tuple[int, int, str]] = []
    for body_start, close_start, close_end in _iter_display_math_spans(masked, s):
        edits.extend(_dmath_span_edits(s, masked, body_start, close_start, close_end))
    if not edits:
        return s
    edits.sort(key=lambda e: (e[0], e[1]), reverse=True)
    for start, end, repl in edits:
        s = s[:start] + repl + s[end:]
    return s


#: 半/全角混配短 ASCII 括号标签（如 ``(a）`` / ``（i)``）→ 统一半角 ``(a)`` / ``(i)``
_CJK_MIXED_PAREN_RX = re.compile(
    r"\(([A-Za-z0-9][A-Za-z0-9.,\-\u2013\u2014~ ]{0,15})）"
    r"|（([A-Za-z0-9][A-Za-z0-9.,\-\u2013\u2014~ ]{0,15})\)"
)


def cjk_mixed_paren_fix(s: str) -> str:
    r"""修复短 ASCII 标签的半全角混配括号（如 ``(a）`` → ``(a)``、``（i)`` → ``(i)``）。

    在 ``_mask_tex_and_math`` 遮盖视图上定位（注释/verbatim/数学体均不动），
    内容禁止包含括号字符，天然豁免 ``（图 1(b)）`` 等合法嵌套括号。
    """
    if "（" not in s and "）" not in s:
        return s
    masked = _mask_tex_and_math(s)
    edits: list[tuple[int, int, str]] = []
    for m in _CJK_MIXED_PAREN_RX.finditer(masked):
        start, end = m.start(), m.end()
        if masked[start:end] != s[start:end]:
            continue
        if _count_backslashes(s, start) % 2 == 1:
            continue
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        edits.append((start, end, f"({inner})"))
    if not edits:
        return s
    for start, end, repl in reversed(edits):
        s = s[:start] + repl + s[end:]
    return s


def cjk_macro_space_fix(s: str) -> str:
    r"""清除紧邻 CJK 汉字与 ``\cite*`` / ``\mbox`` / ``\cref`` / ``\Cref`` / ``\ref`` / ``\eqref`` 的多余 ``[ \t~]+``。

    只在 ``mask_tex`` + 数学定界遮盖视图上定位（注释/verbatim/数学均不动），
    且只删除原文 ``s`` 中本身就是未遮盖 ``[ \t~]`` 的字符，绝不误删行内公式或注释。
    """
    if "\\" not in s or (" " not in s and "\t" not in s and "~" not in s):
        return s
    masked = _mask_tex_and_math(s)
    dels: list[tuple[int, int]] = []
    for m in _CJK_MACRO_RX.finditer(masked):
        if (before := _space_run_before(s, masked, m.start())) is not None:
            dels.append(before)
        arg_end = _scan_macro_end(masked, m.end())
        if (
            arg_end is not None
            and (after := _space_run_after(s, masked, arg_end)) is not None
        ):
            dels.append(after)
    return _apply_deletions(s, dels)


#: CJK 标点与紧随内联文本宏之间注入的零宽可断胶水（``\relax`` 防止 TeX 继续向前扫描 ``plus``/``minus``）。
_CJK_PUNCT_BREAK_GLUE = r"\hskip 0pt\relax"
#: 仅匹配未遮盖 CJK 标点 ``[、；，。：]`` 紧邻内联文本格式化宏（自然排除已插入的 ``\hskip``/``\hspace``/``\allowbreak``，严格幂等）。
_CJK_PUNCT_MACRO_BREAK_RX = re.compile(
    r"[、；，。：](?=\\(?:texttt|textbf|textit|emph|url|nolinkurl|path|code|textsf|textsc)(?![a-zA-Z@]))"
)
#: 参数会进入标题/目录/PDF 书签等移动参数或 ``\pdfstringdef`` 的宏 → 必选 ``{...}`` 参数个数。
#: 在其参数内跳过 ``\hskip 0pt\relax`` 注入，避免旧版 hyperref 报 ``Token not allowed in a PDF string``。
_PDFSTRING_MACRO_BRACES: dict[str, int] = {
    "part": 1,
    "chapter": 1,
    "section": 1,
    "subsection": 1,
    "subsubsection": 1,
    "paragraph": 1,
    "subparagraph": 1,
    "title": 1,
    "author": 1,
    "shorttitle": 1,
    "titlerunning": 1,
    "authorrunning": 1,
    "markright": 1,
    "hypersetup": 1,
    "markboth": 2,
    "texorpdfstring": 2,
    "pdfbookmark": 2,
}
_PDFSTRING_MACRO_RX = re.compile(
    r"\\(?P<name>"
    + "|".join(sorted(_PDFSTRING_MACRO_BRACES, key=len, reverse=True))
    + r"|pdfstringdef)\*?(?![a-zA-Z@])"
)


def _skip_ws(s: str, pos: int) -> int:
    """跳过水平空白、回车与换行（用于扫描宏参数之间的间隙）。"""
    n = len(s)
    while pos < n and s[pos] in " \t\r\n":
        pos += 1
    return pos


def _skip_delimited_seq(masked: str, pos: int, open_ch: str, count: int | None) -> int:
    """从 ``pos`` 起连续跳过可选 ``[...]``（``count=None``）或最多 ``count`` 个 ``{...}`` 参数。"""
    n = len(masked)
    skip_fn = _skip_bracket_arg if open_ch == "[" else _skip_brace_arg
    done = 0
    while pos < n and masked[pos] == open_ch and (count is None or done < count):
        nxt = skip_fn(masked, pos)
        if nxt is None:
            return n
        pos = _skip_ws(masked, nxt)
        done += 1
    return pos


def _scan_pdfstring_args_end(masked: str, name: str, start: int) -> int | None:
    """从宏名结尾起扫描可选与必选参数，返回遮盖结束位置（无参数返回 ``None``）。"""
    n = len(masked)
    pos = _skip_ws(masked, start)
    if name == "pdfstringdef" and pos < n and masked[pos] == "\\":
        pos += 1
        while pos < n and (masked[pos].isalpha() or masked[pos] == "@"):
            pos += 1
        pos = _skip_ws(masked, pos)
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
    r"""在 CJK 标点 ``[、；，。：]`` 与紧邻 ``\texttt``/``\textbf``/``\emph``/``\url`` 等宏间插入 ``\hskip 0pt\relax``。

    ``hjfy-pdflatex`` 在 ``、；，。：`` 后紧接内联文本宏时不插入可断胶水（即使有
    ``\allowbreak`` 也可能在长链上严重溢出右页边距）；插入零宽纯胶水
    ``\hskip 0pt\relax`` 在不断行时零视觉变化，在需要断行时可彻底消除 overfull hbox。

    安全边界：
    - 使用 ``_mask_tex_and_math`` 跳过注释、verbatim 与行内/显示数学；
    - 额外跳过章节标题/``\title``/``\author``/``\pdfbookmark``/``\texorpdfstring`` 等
      PDF 字符串/书签宏参数区；
    - 仅当标点紧邻目标宏（前面不是 ``\hskip``/``\hspace``/``\allowbreak``）时触发，严格幂等。
    """
    if "\\" not in s or not any(ch in s for ch in "、；，。："):
        return s
    masked = _mask_pdfstring_args(_mask_tex_and_math(s), s)
    hits: list[int] = []
    for m in _CJK_PUNCT_MACRO_BREAK_RX.finditer(masked):
        pos = m.end()
        if masked[m.start()] == s[m.start()] and masked[pos] == s[pos]:
            hits.append(pos)
    if not hits:
        return s
    for pos in reversed(hits):
        s = s[:pos] + _CJK_PUNCT_BREAK_GLUE + s[pos:]
    return s


#: 段尾控制字（``\foo``/``\@foo``）：译文字母直接贴上即成更长 cs 名
#: （``\item FSU`` → ``\itemFSU``，realarm bug-B LLM 回显侧融合）。
#: 接缝判据 ``needs_seam_space`` 走 ``core.nets`` 单源——cs 尾形
#: ``cs_letter_tail_rx`` + ASCII 字母头（``\item\n`` 尾已自带分隔不算
#: 接缝命中；孤 ``\@`` 控制符号不收）。头字符 ASCII-only 是严口径：
#: 本处 TeX 吸收空格本无所谓，统一即消 ``isalpha`` 双侧漂移。
#: 有意分歧不复用：``xlat.batch._CS_TAIL_RX``（``\*?`` 星形 + ``$``
#: 收尾——cut retreat 的「尾落 cs token」安检，另一判据）。

#: 译文体内的 ``\itemFSU`` 保险丝（realarm spec）：模型回显把 ``\item``
#: 与大写首字母黏合。``\\item(?=[A-Z])`` 零误伤——``\item``+大写无合法
#: 先例（bfuse 普查），``\itemsep`` 类小写前缀撞名天然避开。只打译文体：
#: 源文侧 ``\cs<letter>`` 本就是一个 cs token，不构成该形。
LATIN_ITEM_RX = re.compile(r"\\item(?=[A-Z])")

#: 行首控制字采集：``\obeylines``/``^^M``-delimited 参数等换行语义域里
#: ``\X``-at-line-start 是定界 token（2009.11130 ``\GetTitle`` runaway——
#: para 段切把 `` \Title\n<text>\n \ShortTitle\n<text>`` 折成单行，
#: 译文回显后 ``^^M\X`` 定界符被吞，扫描奔到 EOF）。行首 ``\cs`` 归位
#: 在普通 catcode 下 ``\n``≡空格是恒等改写，只在换行语义域才兑现结
#: 构——所以无需识别 ``\obeylines`` 作用域，全量 chunk 统一适用。
_LINESTART_CS_RX = re.compile(r"(?m)^[ \t]*\\([a-zA-Z@]+)")


def _restore_linestarts(vtex: str, span: Span, zh: str) -> str:
    r"""行首 ``\cs`` 归位：源 span 内行首控制字若在译文里被压回行中，插 ``\n`` 复位。

    只在译文本面打 ``text␣\X`` → ``text\n\X``——``(?<=\S)`` 要求空白串
    前置非空白字符：已在行首（``\n ␣\X`` 形）的 ``\X`` 不动——其缩进
    空白串每个位置前都是 ``\n`` 或空白，匹配无从起步（旧 ``(?<=.)``
    能从空白串中段起步：``\n   ␣\X`` → ``\n ␣\n\X`` 孤儿空格行即
    ``\par``，2507.14695 ``\institute`` 104 err 实案）。占位符 token
    无 ``\`` 天然豁免，受保护体内部不进本层（ph 展开在其后）。行中
    无空格黏合的 ``text\X`` 不改——插 ``\n`` 会凭空多出一个空格
    token，语义不再恒等。
    """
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
    r"""相邻展开段接缝守卫：``\cs`` 尾 + 字母头 → 接缝插空格。

    源文 ``\cs`` 与后继字母之间恒有分隔（空格/换行/注释——缺省即单
    cs 名 ``\itemFSU``，segmenter 从不把 cs token 切进两段）——接缝
    两侧直接拼出 ``\cs<letter>`` 必是分隔被吞（译文回显/占位展开边
    界），补空格恢复名字边界。体内部的 ``\fooBar`` 用户宏不在接缝
    上，天然豁免——这也是它比平铺 ``\\item(?=[A-Z])`` 后处理安全
    的原因（``\itemsep``/``\parindent``/``\partial`` 语料万级存量，
    平铺即误伤）。
    """
    out: list[str] = []
    for seg in segs:
        if not seg:
            continue
        if out and needs_seam_space(out[-1], seg):
            out.append(" ")
        out.append(seg)
    return "".join(out)


# ---------------------------------------------------------------- unicode → math
#: 模型译文里游离的 Unicode 数学字符 → LaTeX 命令。文本字体（lmroman/Fandol）
#: 没有这些字形 → missing_character 丢字（e2e-real 实证：β U+03B2 被丢）。
#: 包 ``$\cdot$`` 走数学字体渲染——不依赖任何字体探测的确定解。
#: 只收**确定缺席**的字符（希腊字母全谱 + 数学算子/关系/箭头）；±§°–— 等
#: TU 文本字体常备字形不在表内——过度包裹反而改变原文排版语义。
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

#: 短参写回的 ``\par`` 折叠：命令参数位（``\caption``/``\section``/``\footnote``
#: 等 chunk-arg 语境，``Chunk.context`` 非 ``para``/``item``）里 ``\n\n``
#: 是 ``\par``——nameref ``\NR@gettitle``/``\@sect`` 等非 ``\long`` 读取宏
#: 遇之即 runaway（1109.5963 实证：译文自带 ``\n`` 叠 ph 体前导 ``\n  ``
#: 在 ``\caption`` 参数内合成 ``\n\n``）。译文内部与占位符边界合并出的
#: 段落断在展开后文本上统一压成单 ``\n``；正文段（``para``/``item``）
#: 的 ``\n\n`` 合法，不动。
PAR_RUN_RX = re.compile(r"\n(?:[ \t\r]*\n)+")

#: 译文侧的占位符切分（typed ``[[X_n]]`` + 裸 ``[[NAME]]`` 都算——模型可能
#: 把 [[SL]] 等编码 token 原样回显，其内部不许进 unicode→math 替换）。
#: 捕获组保留分隔符——``re.split`` 产出 [文本，token, 文本，...] 交错序列。
_TRANS_PH_RX = re.compile(rf"((?:{PH_RX.pattern})|(?:\[\[[A-Z][A-Z_]*\]\]))")


def unicode_math_fix(zh: str) -> str:
    r"""译文非占位符段内的 Unicode 数学字符 → ``$\alpha$`` 形式。

    占位符 token 整段豁免（``[[MATH_1]]`` 体内是原样回放的受保护原文，
    其内部 ``$\beta$`` 已是合法数学）。已写成 ``\beta``/``$..$`` 的不动。
    """
    parts = _TRANS_PH_RX.split(zh)
    out: list[str] = []
    for i, seg in enumerate(parts):
        if i % 2:
            out.append(seg)  # 占位符 token 原样
        else:
            out.append(
                _UNICODE_MATH_RX.sub(lambda m: f"${_TEXT_TO_MATH[m.group(0)]}$", seg)
            )
    return "".join(out)


def transform_zh_chunk(vtex: str, span: Span, zh: str) -> str:
    r"""单条译文预处理链：行首 ``\cs`` 归位 → ``unicode_math_fix`` → ``LATIN_ITEM_RX`` 保险丝。"""
    return LATIN_ITEM_RX.sub(
        r"\\item ",
        unicode_math_fix(_restore_linestarts(vtex, span, zh)),
    )


def translation_tokens(
    res: ScanResult, translations: dict[int, str] | None
) -> dict[str, str]:
    r"""``{chunk_id: 译文}`` → ``{"[[CHUNK_k]]": 落盘位译文本}`` token 映射。

    ``reconstruct``/``logfix`` 同一构造；``res.chunks`` 界外/非 int 键跳过行首归位。
    ``None`` → 空映射（identity 面无译文本）。
    """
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
