r"""L0 TeX 词法与结构扫描单源 —— 遮盖视图、文档声明与 cite/bib 键。"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

# ================================================================ mask


def _mask_comments(text: str) -> str:
    r"""``%`` 到行尾等长空格遮盖；``\`` 后随字符整体跳过。保位不保内容。"""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "%":
            j = i
            while j < n and text[j] not in "\r\n":
                out[j] = " "
                j += 1
            i = j
            continue
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- 逐字/失活环境注册表

#: 逐字族环境基名（三处旧清单的并集）：内容按字面处理，不解析不手术不翻译。
_VERBATIM_BASE: Final = (
    "verbatim",
    "Verbatim",
    "BVerbatim",
    "LVerbatim",
    "lstlisting",
    "lstpython",
    "minted",
    "filecontents",
    "filecontents+",
    "filecontentsheader",
)
#: 逐字族环境全枚举（含 ``*`` 变体）。
VERBATIM_ENVS: Final = frozenset(
    e for base in _VERBATIM_BASE for e in (base, base + "*")
)
#: 失活环境（comment.sty）——内容对 TeX 不可见，遮盖口径同逐字。
DEAD_ENVS: Final = frozenset({"comment", "comment*"})
#: 数学环境基名与 ``*`` 变体全集（``latex.tables.names.MATH_ENVS`` 与 ``mask_tex_and_math`` 单源）。
_MATH_ENV_BASE: Final = (
    "equation",
    "align",
    "gather",
    "multline",
    "flalign",
    "alignat",
    "eqnarray",
    "subequations",
    "IEEEeqnarray",
    "dmath",
    "empheq",
    "math",
    "displaymath",
    "cases",
    "split",
    "gathered",
    "aligned",
    "alignedat",
    "array",
    "matrix",
    "pmatrix",
    "bmatrix",
    "vmatrix",
    "Bmatrix",
    "smallmatrix",
    "equationarray",
    "xxalignat",
)
MATH_ENVS: Final = frozenset(e for base in _MATH_ENV_BASE for e in (base, base + "*"))
#: 遮盖视图使用的数学环境名（排除外层编号容器 ``subequations``）。
_MASK_MATH_ENV_BASE: Final = sorted(
    {e.rstrip("*") for e in MATH_ENVS if e.rstrip("*") != "subequations"},
    key=len,
    reverse=True,
)
_MASK_MATH_BEGIN_RX: Final = re.compile(
    rf"\\begin\s*\{{\s*((?:{'|'.join(re.escape(e) for e in _MASK_MATH_ENV_BASE)})\*?)\s*\}}"
)
_MATH_ENV_TAG_RX: Final = re.compile(r"\\(begin|end)\s*\{\s*([A-Za-z@*]+)\s*\}")


def is_escaped_bs(text: str, pos: int) -> bool:
    r"""判断 ``text[pos]`` 之前是否有奇数个连续反斜杠（偶数个表示未转义）。"""
    cnt = 0
    j = pos - 1
    while j >= 0 and text[j] == "\\":
        cnt += 1
        j -= 1
    return (cnt % 2) == 1


def match_brace(  # noqa: C901, PLR0913 — 栈配四旋钮（openers/nest/cap/eol）参数化面即规格，逐支平铺
    tex: str,
    i: int,
    *,
    verbatim: bool = False,
    openers: str = "{",
    nest: str | None = None,
    cap: int | None = None,
    eol: re.Pattern[str] | None = None,
) -> int | None:
    r"""``tex[i]`` ∈ ``openers`` → 匹配闭符的后一位；未闭/越 ``cap`` → None。

    ``nest`` = 体内可嵌套的开符集（缺省 = ``openers``——``{`` 组内
    ``[`` 是字面，``[`` 组内 ``{`` 是否配对由 nest 决定）。
    ``%..EOL`` 内括号不计（``verbatim=True`` 关闭——``%`` 按字面过）；
    EOL 定界缺省 ``\n``，``eol`` 给正则可扩到 ``\r``（``core.texscan``
    的 ``[\r\n]`` 口径）。``\X`` 跳两字符。
    """
    if i >= len(tex) or tex[i] not in openers:
        return None
    if nest is None:
        nest = openers
    closers = ["}" if tex[i] == "{" else "]"]
    j, n = i + 1, (min(len(tex), cap) if cap is not None else len(tex))
    while j < n:
        c = tex[j]
        if c == "\\":
            j += 2
            continue
        if c == "%" and not verbatim:
            if eol is not None:
                m = eol.search(tex, j)
                k = -1 if m is None else m.start()
            else:
                k = tex.find("\n", j)
            j = n if k < 0 else k + 1
            continue
        if c == "{" and "{" in nest:
            closers.append("}")
        elif c == "[" and "[" in nest:
            closers.append("]")
        elif c == closers[-1]:
            closers.pop()
            if not closers:
                return j + 1
        j += 1
    return None


def match_bracket(tex: str, i: int, *, verbatim: bool = False) -> int | None:
    r"""``tex[i]=='['`` → 匹配 ``']'`` 的后一位；允许内嵌 ``{..}`` 组。

    ``verbatim=True`` 时 ``%`` 按字面处理（与 ``match_brace`` 同口径）；
    内嵌 ``{`` 未闭合时返回 ``None``。迭代实现，深嵌套不爆栈。
    """
    if i >= len(tex) or tex[i] != "[":
        return None
    j, n = i + 1, len(tex)
    depth = 1
    while j < n:
        c = tex[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            e = match_brace(tex, j, verbatim=verbatim)
            if e is None:
                return None
            j = e
            continue
        if c == "[":
            depth += 1
            j += 1
            continue
        if c == "%" and not verbatim:
            k = tex.find("\n", j)
            j = n if k < 0 else k + 1
            continue
        if c == "]":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


#: 控制序列与数学定界符单遍扫描正则。
_BARE_CS_SCAN_RX: Final = re.compile(r"\\[a-zA-Z][a-zA-Z@]*|\\.|\$")


def cs_events_spans(
    masked: str,
) -> tuple[list[tuple[str, int]], list[tuple[int, int]]]:
    r"""``(cs 名+pos 事件, 配对数学 span 表)``——单遍扫描产物。"""
    css: list[tuple[str, int]] = []
    evs: list[tuple[str, int]] = []
    for m in _BARE_CS_SCAN_RX.finditer(masked):
        t, p = m.group(0), m.start()
        if t[0] == "\\" and len(t) > 1 and t[1].isalpha():
            css.append((t[1:], p))
        elif t == "$" or t in ("\\(", "\\)", "\\[", "\\]"):
            evs.append((t, p))
    return css, _math_spans(evs)


def _math_spans(evs: list[tuple[str, int]]) -> list[tuple[int, int]]:
    r"""定界符事件 → 配对数学区间（``$..$``/``$$..$$``/``\\(..\\)``/``\\[..\\]``）。"""
    closer = {"\\(": "\\)", "\\[": "\\]"}
    spans: list[tuple[int, int]] = []
    open_: tuple[str, int] | None = None
    i = 0
    while i < len(evs):
        d, p = evs[i]
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        pair = nxt is not None and nxt[0] == "$" and nxt[1] == p + 1
        if open_ is None:
            if d == "$":
                open_ = ("$$", p) if pair else ("$", p)
                i += pair
            elif d in closer:
                open_ = (d, p)
        elif open_[0] == "$$":
            if d == "$" and pair:
                spans.append((open_[1], p + 2))
                open_ = None
                i += 1
        elif open_[0] == "$":
            if d == "$":
                spans.append((open_[1], p + 1))
                open_ = None
        elif d == closer[open_[0]]:
            spans.append((open_[1], p + len(d)))
            open_ = None
        i += 1
    return spans


#: 严格接缝控制词尾正则（孤 ``\@`` 不算控制词尾）。
_CS_LETTER_TAIL_RX: Final = re.compile(r"\\[a-zA-Z@]*[a-zA-Z]\Z")


def _starts_letter(s: str) -> bool:
    r"""首字符是 ASCII 字母（TeX 控制词名续名判据——``\\foo``+``中`` 不算熔合）。"""
    return bool(s) and s[0].isascii() and s[0].isalpha()


def needs_seam_space(prev: str, nxt: str) -> bool:
    r"""``prev`` 尾落 ``\letters`` 控制词形 + ``nxt`` ASCII 字母头 → 接缝补 ``" "`` 判据。"""
    return _starts_letter(nxt) and _CS_LETTER_TAIL_RX.search(prev) is not None


#: ``\begin{env}`` 识别：环境名需 ``re.escape``——名单含 ``*`` 字面，
#: 直接进 alternation 会把 ``verbatim*`` 解析成 ``verbat``+``im*``。
_VERBATIM_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(VERBATIM_ENVS)) + r")\}"
)
_DEAD_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(DEAD_ENVS)) + r")\}"
)
#: TeX 控制序列：`\word*` 或单个非字母字符（DOTALL 让 `\.` 能吃 `\`+换行）。
_COMMAND_RX: Final = re.compile(r"\\(?:[a-zA-Z@]+\*?|.)", re.DOTALL)
_INLINE_VERB_RX: Final = re.compile(r"\\(verb\*?|lstinline\*?)(?![A-Za-z@])")
#: ``\lstinline`` 的 ``[opt]`` 前缀段——前导空白只跳水平空白，不跨换行：
#: 跨行 ``\s*`` 会把二遍遮盖产生的空白当真实空白吃，桥到别的 ``\`` 上
#: 产出假 verb span，破坏 ``mask_tex`` 幂等。
_LSTINLINE_OPT_RX: Final = re.compile(r"[ \t]*(?:\[[^\]\n]*\][ \t]*)?")
_NL_RX: Final = re.compile(r"[\r\n]")


def _env_stop(text: str, env: str, pos: int, *, dead: bool) -> int:
    r"""从 pos 找 ``\end{env}``，返回其结束后 offset；找不到返回 len(text)。

    verbatim 族终结是**逐字 token 序列** ``\end{env}``（kernel ``\@xverbatim``
    定界字串 / listings 逐 ``\`` 探测）——行内出现即终，但 ``\end {env}`` 空白
    断序列真实 TeX 不终结。
    filecontents 族终结须**行首独占**（与 ``flatten.py`` / ``segmenter/env.py``
    同口径）：``(?m)^[ \t]*\end{env}``，防体内 PostScript/注释行中诱饵截短。
    comment 族终结是**行锚定整行比对**（comment.sty ``\ifx`` 比行内容 ==
    ``\end{env}``）——行首空格是 catcode-12 字面符不匹配、行尾空格被输入
    层剥除故容许；行内 ``x\end{comment}`` 与 ``\end {comment}`` 均不终结。
    """
    # 锚定 pos 搜索零切片——env 集有界，re 内部编译缓存兜住逐次 compile。
    if dead:
        ending = _dead_end_rx(env).search(text, pos)
    elif env.startswith("filecontents"):
        ending = re.compile(rf"(?m)^[ \t]*\\end\{{{re.escape(env)}\}}").search(
            text, pos
        )
    else:
        ending = re.compile(r"\\end\{" + re.escape(env) + r"\}").search(text, pos)
    return ending.end() if ending else len(text)


def _dead_end_rx(env: str) -> re.Pattern[str]:
    r"""``\\end{env}`` 行锚式（comment.sty ``\ifx`` 行比对单一事实源）。"""
    return re.compile(r"(?<=[\r\n])\\end\{" + re.escape(env) + r"\} *(?=[\r\n]|\Z)")


def dead_env_end(text: str, env: str, pos: int) -> int:
    r"""``pos`` 起首个行锚 ``\\end{env}`` 的 ``\\`` 起点；无命中 ``-1``。

    ``_env_stop`` 忽略分支同一式——scan 视图（flatten/scanner/segmenter）
    三消费点共用；返回值给的是 ``\\`` 起点（``\\end{env}`` 段长调用方自加）。
    """
    m = _dead_end_rx(env).search(text, pos)
    return -1 if m is None else m.start()


def dead_end_anchored(text: str, env: str, a: int, e: int) -> bool:
    r"""核验 ``[a, e)`` 恰为行锚 ``\\end{env}``——``_env_stop`` 忽略分支的 token 侧等价。

    ``a`` = ``\\`` 起点、``e`` = ``}`` 后一字符。字面段须逐字节 ==
    ``\\end{env}``（``\\end {env}``/``\\end{ env }`` 断序列不终结）；
    ``a`` 前列须换行（文件头不算，``(?<=[\r\n])`` 同式）、``e`` 后仅
    `` *`` 到行尾/EOF。
    """
    if text[a:e] != "\\end{" + env + "}":
        return False
    if a == 0 or text[a - 1] not in "\r\n":
        return False
    i = e
    n = len(text)
    while i < n and text[i] == " ":
        i += 1
    return i == n or text[i] in "\r\n"


def _inline_verb_span(text: str, i: int, n: int) -> tuple[int, int, int] | None:
    r"""``\verb``/``\lstinline`` 行内区段 ``(content_a, content_b, end)``。

    不合法形态返回 None（交回主循环逐字符扫）。返回值三分量：只遮
    ``[content_a, content_b)`` 定界符间内容——``\verb`` 本体与定界符原样
    保留（残形 ``\verb`` 也要求可见，test_edge_boundary_semantics 钉），
    ``end`` 是整个 verb 结构消费完的 resume offset。

    ``\lstinline`` 允许 ``[opt]`` 前缀，定界符取首个非空白字符。
    ``\verb``/``\verb*`` 定界符扫描跳过水平空白 token（``\verb |x|`` ≡
    ``\verb|x|``）；紧跟换行时换行本身为定界符、下一整行是
    逐字内容（如 ``\verb\n|x| after`` 整行逐字）。但跳过空白后
    落行尾则**不**定界——等长遮盖下被遮区段留下的空格会桥到行间 ``\r\n``
    上产出假 span、吞掉同一行真实内容，破坏 ``mask_tex`` 幂等。
    ``{`` 定界时配 ``}``；未闭合或跨行不算。

    只遮内容不遮 ``\verb``/定界符是幂等性的结构来源：二遍扫描在同一
    ``\verb`` 上拿到同一定界符与收尾位置，content 已是空格 → 再遮为
    no-op；若连定界符也遮，``\verb``+空格串可桥到任意真定界符对上。
    """
    inline = _INLINE_VERB_RX.match(text, i)
    if not inline:
        return None
    start = inline.end()
    skipped = False
    if inline[1].startswith("lstinline"):
        options = cast("re.Match[str]", _LSTINLINE_OPT_RX.match(text, start))
        start = options.end()
        if start >= n or text[start].isspace():
            return None
    else:
        while start < n and text[start] in " \t":
            start += 1
            skipped = True
        if start >= n:
            return None
    delimiter = text[start]
    if delimiter in "\r\n":
        # ``\r\n`` 对是一个行尾——``\r`` 定界 + 紧邻 ``\n`` 时跨过整个 eol，
        # 逐字内容从下个字开始、到下一行尾终结。但空白跳过
        # 后落行尾则不定界：被遮区段留下的空格会桥到行间 ``\r\n`` 上产出
        # 假 span 吞掉同行真实内容，破坏 ``mask_tex`` 幂等。
        off = 2 if text[start : start + 2] == "\r\n" else 1
        nl = None if skipped else _NL_RX.search(text, start + off)
        return None if nl is None else (start + off, nl.start(), nl.start() + 1)
    end = text.find("}" if delimiter == "{" else delimiter, start + 1)
    nl = _NL_RX.search(text, start)
    newline = -1 if nl is None else nl.start()
    if end < 0 or (newline >= 0 and newline < end):
        return None
    return (start + 1, end, end + 1)


#: memo 上界：normalize 一次工程内同份文本会被 13+ pass 复扫，
#: 内容键 lru_cache 消重——键即输入对象，改写管线 pass 间文本
#: 一旦变动自然换新键，无陈旧命中面。条数封顶 + 单件输入阈值防巨型件
#: pin 双份内存；超阈直调实现，行为不变仅失加速。
_MEMO_MAXSIZE: Final = 512
_MEMO_MAX_INPUT: Final = 2 << 20


def mask_tex(text: str, *, mask_dead: bool = True, keep_verbatim: bool = False) -> str:
    r"""逐字环境 + 失活环境 + ``\verb``/``\lstinline`` + 行内 ``%`` 的等长遮盖视图。

    offset/行号与原文字节级对齐（``\n`` 保留）。顺序敏感：先吃逐字环境
    （``\verb|%|`` 里的 ``%`` 不是注释），再遮行内 ``%``。

    ``\begin{env}`` 只在花括号深度 0 开环境——宏定义体/参数内的字面
    ``\begin{comment}``/``\begin{verbatim}`` 不执行（``\bc``/``\ec`` 别名
    形态），误开会吞到 EOF。

    ``mask_dead=False`` 供 comment.sty 手术自身——``\end{comment}`` 行尾
    空白修复需要看见 comment 环境内部。
    ``keep_verbatim=True`` 供检测类消费（arxiv 定位/嗅探）——逐字环境体
    原样保留（其中 ``%`` 仍不算注释），不遮盖；计数场景需要这些字面量。
    """
    if len(text) > _MEMO_MAX_INPUT:
        return _mask_tex(text, mask_dead=mask_dead, keep_verbatim=keep_verbatim)
    return _mask_tex_memo(text, mask_dead=mask_dead, keep_verbatim=keep_verbatim)


def _mask_tex(  # noqa: C901 -- 深度门新增两分支即语义面
    text: str, *, mask_dead: bool = True, keep_verbatim: bool = False
) -> str:
    chars = list(text)

    def mask(start: int, stop: int) -> None:
        chars[start:stop] = [c if c in "\r\n" else " " for c in text[start:stop]]

    i = 0
    n = len(text)
    depth = 0
    while i < n:
        if text[i] == "%":
            nl = _NL_RX.search(text, i)
            stop = n if nl is None else nl.start()
            mask(i, stop)
            i = stop
            continue
        if text[i] == "{":
            depth += 1
            i += 1
            continue
        if text[i] == "}":
            depth = max(depth - 1, 0)
            i += 1
            continue
        if text[i] != "\\":
            i += 1
            continue
        env = _VERBATIM_BEGIN_RX.match(text, i)
        is_verbatim = env is not None
        if env is None and mask_dead:
            env = _DEAD_BEGIN_RX.match(text, i)
        # 花括号内 ``\begin{env}`` 不是活环境开——宏定义/参数体内的字面
        # 序列（verbatim 本就不能进参；``\newcommand{\bc}{\begin{comment}}``
        # 别名形态若误开环境且无行锚 ``\end{comment}`` 会吞到 EOF）。
        if env is not None and depth == 0:
            stop = _env_stop(text, env[1], env.end(), dead=not is_verbatim)
            if not (keep_verbatim and is_verbatim):
                mask(i, stop)
            i = stop
            continue
        verb = _inline_verb_span(text, i, n)
        if verb is not None:
            content_a, content_b, verb_end = verb
            mask(content_a, content_b)
            i = verb_end
            continue
        command = _COMMAND_RX.match(text, i)
        # match.end() 是绝对 offset——必须赋值而非累加，防止注释逃逸遮盖。
        i = command.end() if command else i + 1
    return "".join(chars)


_mask_tex_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_mask_tex)


def mask_comments(text: str) -> str:
    r"""``%`` 到行尾等长空格遮盖；``\`` 后随字符整体跳过。保位不保内容。

    纯函数走 ``mask_tex`` 同一 memo 口径——nets 三网逐段对各调
    ``mask_comments(src)``/``mask_comments(zh)`` 共 6 次 O(n) 复扫，
    内容键 lru_cache 消重；超 ``_MEMO_MAX_INPUT`` 直调实现，行为不变
    仅失加速。
    """
    if len(text) > _MEMO_MAX_INPUT:
        return _mask_comments(text)
    return _mask_comments_memo(text)


_mask_comments_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_mask_comments)


def _find_math_end(
    masked: str, start: int, close: str, *, unclosed_to_eol: bool = False
) -> int:
    """从数学定界符之后起扫描到对应闭合定界符结尾（尊重反斜杠转义；``unclosed_to_eol`` 时未闭合截于行尾）。"""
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
    if unclosed_to_eol:
        nl = masked.find("\n", start)
        return n if nl == -1 else nl
    return n


def _find_math_env_end(masked: str, body_start: int, env: str) -> int:
    r"""从 ``\begin{env}`` 之后扫描到配对 ``\end{env}`` 结尾（容忍空白，支持同名嵌套，未闭合则到 EOF）。"""
    depth = 1
    j, n = body_start, len(masked)
    while j < n:
        if masked[j] == "\\":
            if not is_escaped_bs(masked, j) and (
                tm := _MATH_ENV_TAG_RX.match(masked, j)
            ):
                if tm.group(2) == env:
                    depth += 1 if tm.group(1) == "begin" else -1
                    if depth == 0:
                        return tm.end()
                j = tm.end()
                continue
            j += 2
            continue
        j += 1
    return n


def mask_tex_and_math(s: str, *, unclosed_to_eol: bool = False) -> str:
    r"""在 ``mask_tex`` 基础上额外等长遮盖 ``$...$`` / ``$$...$$`` / ``\(...\)`` / ``\[...\]`` 与 ``MATH_ENVS``。

    ``unclosed_to_eol=True`` 时未闭合行内/显示数学定界符仅遮盖到行尾，避免吞掉后续正文。
    """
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
                masked.startswith("\\begin", i)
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
        end = _find_math_end(masked, body_start, close, unclosed_to_eol=unclosed_to_eol)
        out[i:end] = "\x00" * (end - i)
        i = end
    return "".join(out)


# ---------------------------------------------------------------- 文件末尾截断

#: 文档终止边界：首个 ``\end{document}`` 或 ``\endinput`` 之后引擎不再读取，
#: 扫描阶段需截断后续内容以避免误报缺失或误命中。
DEAD_TAIL_RX: Final = re.compile(r"\\end\s*\{document\}|\\endinput\b")


def dead_tail_view(view: str) -> str:
    r"""遮盖视图死尾截断 → ``\end{document}``/``\endinput`` 起前缀即活面。

    等长遮盖视图的前缀切片——截断后 ``m.start()/end()`` 仍可直接回切原文。
    """
    dead = DEAD_TAIL_RX.search(view)
    return view[: dead.start()] if dead is not None else view


def live_tex(src: str) -> str:
    r"""``mask_tex`` 等长视图 + 死尾截断——活 slot 扫描面单源。

    遮盖视图与原文字节 offset 对齐，截断后 ``m.start()/end()`` 仍可直接
    回切 ``src``。
    """
    return dead_tail_view(mask_tex(src))


def iter_depth(rx: re.Pattern[str], vis: str) -> Iterator[tuple[re.Match[str], int]]:
    r"""``rx`` 在遮盖视图上的全部命中 ``(match, 起始位 brace 深度)``。

    花括号配对走查随 finditer 游标推进；``\\`` 双字符跳过不吃配对。
    ``\bgroup``/``[..]`` 非字符花括号不计深度——与 TeX 语义一致。
    depth-0 过滤（``iter_depth0``）与逐深度分派
    （``inject.find_docclass_ends``）共用本走查。

    契约：命中体内部不走配对走查（``pos = m.end()`` 直接越过），故
    ``rx`` 不得匹配含未配对 ``{``/``}`` 的文本——一枚失衡花括号会
    静默偏移其后全部命中的深度。现存消费方正则（``BEGIN_DOC_RX``/
    ``DOCCLASS_RX``/``SUBDOC_CHILD_RX``/``DOCSTYLE_DECL_RX`` 族）皆
    花括号自平衡；``builtins.common`` 类接受调用方 anchor 的入口
    须自行保证同契约。
    """
    depth = 0
    pos = 0
    for m in rx.finditer(vis):
        while pos < m.start():
            c = vis[pos]
            if c == "\\":
                pos += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            pos += 1
        pos = m.end()
        yield m, depth


def iter_depth0(rx: re.Pattern[str], vis: str) -> Iterator[re.Match[str]]:
    r"""``rx`` 在遮盖视图上、起始位置 brace 深度 0 的全部命中。

    ``iter_depth`` 的 depth-0 过滤件——``inject.find_docclass_ends`` 与
    ``latex209._primary_docstyle`` 共用（原逐字复抄，单源后落本模块——
    两层都不能反依赖 compile 层）。
    """
    for m, depth in iter_depth(rx, vis):
        if depth == 0:
            yield m


# ================================================================ decls

#: ``\begin{document}`` 探测（``\begin {document}`` 空白合法）。消费侧一律
#: 在遮盖/剥注释视图上判定——注释/verbatim 内的字面命中不算数。
BEGIN_DOC_RX: Final = re.compile(r"\\begin\s*\{document\}")
#: ``\end{document}`` 探测——``BEGIN_DOC_RX`` 的对端，同视图约定。
END_DOC_RX: Final = re.compile(r"\\end\s*\{document\}")

# ------------------------------------------------------------------
# ``\documentclass``/``\documentstyle`` 声明探测族。边界统一 ``@`` 排外——
# ``\makeatletter`` 语境的 ``\documentclass@foo`` 是异名 cs 而非声明命令；
# ``\b``/``(?![a-zA-Z])`` 分别会误吞 ``@`` 后随或误拒 ``_``/数字后随。
#: 视图归调用方（visible_tex/mask_tex/剥注释面），本族只管 pattern。
CMD_BOUNDARY: Final = r"(?![a-zA-Z@])"

#: 探测用 cs 名集——token 层（segmenter mainloop）与正则层同源。
DOCCLASS_NAMES: Final = frozenset({"documentclass", "documentstyle"})

#: ``\documentclass``/``\documentstyle`` 命令名探测（无实参约束）。group(1)
#: 为命中命令名。
DOCCLASS_RX: Final = re.compile(r"\\(documentclass|documentstyle)" + CMD_BOUNDARY)
#: ``\documentstyle`` 单名版（209 检出/升级面专用）。
DOCSTYLE_RX: Final = re.compile(r"\\documentstyle" + CMD_BOUNDARY)
#: ``\documentclass`` 单名版。
DOCCLASS_ONLY_RX: Final = re.compile(r"\\documentclass" + CMD_BOUNDARY)

#: 声明实参尾形 ``[opts]{name}``——命令集不同的复合探测（probe/shadow 的
#: ``LoadClass`` 族）拿本片段拼自己的交替，尾形唯一事实源。自带两捕：
#: ``(opts, name)``——拼接方按 offset 读组。
DECL_TAIL: Final = r"\s*(?:\[([^\]]*)\])?\s*\{([^}]*)\}"
#: 完整声明形：``(cmd, opts, name)`` 三组。
DOCCLASS_DECL_RX: Final = re.compile(
    r"\\(documentclass|documentstyle)" + CMD_BOUNDARY + DECL_TAIL
)
DOCSTYLE_DECL_RX: Final = re.compile(r"\\documentstyle" + CMD_BOUNDARY + DECL_TAIL)
#: ``\documentclass`` 选项→``{`` 锚定形（opts 一捕）——svjour stub 与
#: legacy-latin 注入锚同形。
DOCCLASS_OPTS_RX: Final = re.compile(
    r"\\documentclass" + CMD_BOUNDARY + r"\s*(?:\[([^\]]*)\])?\s*\{"
)

#: ``\documentclass[..]{subfiles|standalone}`` —— 子档类标记。母档
#: ``\subfile``/standalone 包补丁下的 ``\input``/``\includestandalone`` 拉入
#: 时子件 ``\documentclass`` 起至 ``\begin{document}`` 区间被吞（standalone
#: 包 subpreambles 收集或跳过），声明行**之前**的文本却在母档 body 语境
#: 执行——前置块里 preamble-only cs（``\PassOptionsTo*``）落 body 即
#: "Can be used only in preamble"。standalone 类
#: 独立编译件会因此失去前导块——图件作主档罕见，代价可受。消费侧同族
#: 约定：遮盖/剥注释视图判定。
SUBDOC_CHILD_RX: Final = re.compile(
    r"\\documentclass"
    + CMD_BOUNDARY
    + r"\s*(?:\[[^\]]*\])?\s*\{\s*(?:subfiles|standalone)\s*\}"
)

#: 宏包与文档类加载命令集合（``documentclass``/``documentstyle`` 归 ``DOCCLASS_NAMES``）。
LOADER_CMDS: Final = frozenset(
    {
        "usepackage",
        "RequirePackage",
        "RequirePackageWithOptions",
        "LoadClass",
        "LoadClassWithOptions",
        "PassOptionsToPackage",
        "PassOptionsToClass",
    }
)


#: ``\input`` 族目标扫描（compile probe/inject 同源口径：braced/bare 两形；
#: ``\b`` 词界使 ``\includegraphics`` 不误命中 ``\include``）。named
#: groups——``verb`` 给 ``\InputIfFileExists`` 的 optional 判定，``arg``
#: 是声明文件名；消费方按名取组、位序脱钩。
INPUT_BRACED_RX: Final = re.compile(
    r"\\(?P<verb>input|include|InputIfFileExists)\b\s*\{(?P<arg>[^}]+)\}"
)
INPUT_BARE_RX: Final = re.compile(r"\\input\s+(?P<arg>[^\s{}%\\]+)")
# 更宽的 ``\input`` 族谱系（subfile/import/subimport/includestandalone/
#: CatchFileBetweenTags/bibliography）刻意不单源成一枚 ``*_RX``——import 系
#: 双参（dir+file）、CatchFileBetweenTags 前导 token 参、bibliography 逗号
#: 分片，per-command 参数组语义单正则承载不了；超集口径仍在
#: ``arxiv.locate._REF_RES``。


def iter_input_args(vis: str) -> Iterator[tuple[re.Match[str], str | None]]:
    r"""``\input`` 族 braced+bare 两形命中流：``(match, clean_decl_name(arg))``。

    ``_walk_inputs``/probe ``_scan_inputs``/inject ``_input_hop_targets``
    同款扫描——``match["verb"]`` 留给消费方判 ``\InputIfFileExists``
    optional 与 ``\include`` 分流；噪声名（控制序列/括号/注释符）以
    ``None`` 原样 yield，由消费方跳过。
    """
    for match in (
        *INPUT_BRACED_RX.finditer(vis),
        *INPUT_BARE_RX.finditer(vis),
    ):
        yield match, clean_decl_name(match["arg"])


#: 声明名噪声过滤：``\w./+-`` 白名单字符集——含控制序列/括号/注释符的
#: 噪声 token 一律拒（``\input`` 巨参、``\@tempb`` 类误捕；fixloop
#: static_precheck 同款口径）。
DECL_NAME_RX: Final = re.compile(r"^[\w./+-]+$")


def clean_decl_name(raw: str) -> str | None:
    """声明参数 → 干净文件名；含控制序列/括号/注释符的噪声 token → ``None``。"""
    name = raw.strip().strip('"').strip()
    if not name or not DECL_NAME_RX.match(name):
        return None
    return name


# ================================================================ cite

#: ``\cite`` 族命令（\cite/\citet/\citep/\nocite/\citeauthor…）可选参后键表组。
CITE_FAMILY_RE = re.compile(
    r"\\[a-zA-Z@]*cite[a-zA-Z@]*\*?\s*(?:\[[^\]\n]*\]\s*)*\{([^}]*)\}"
)
#: ``\bibitem[<opt>]{key}`` —— .bbl 键定义点。
BIBITEM_KEY_RE = re.compile(r"\\bibitem\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}")
#: .aux 残留 ``\bibcite{key}{..}``/``\citation{keys}`` —— 陈旧键同源改写。
AUX_CITEKEY_RE = re.compile(r"\\(?:bibcite|citation)\s*\{([^}]*)\}")
