r"""L0 TeX 词法与结构扫描单源 —— 遮盖视图、文档声明与 cite/bib 键。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

# ================================================================ mask


def _mask_comments(text: str) -> str:
    r"""等长空格遮盖 ``%`` 注释，跳过转义字符。"""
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

#: 逐字环境基名（内容按字面处理）。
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
VERBATIM_ENVS: Final = frozenset(
    e for base in _VERBATIM_BASE for e in (base, base + "*")
)
#: comment.sty 失活环境（内容对 TeX 不可见）。
DEAD_ENVS: Final = frozenset({"comment", "comment*"})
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
#: 排除外层编号容器 ``subequations``，避免整组公式被一口吞掉。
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
    r"""``text[pos]`` 前是否有奇数个连续反斜杠。"""
    cnt = 0
    j = pos - 1
    while j >= 0 and text[j] == "\\":
        cnt += 1
        j -= 1
    return (cnt % 2) == 1


def match_brace(  # noqa: C901, PLR0913 -- 栈配四参数平铺即规格
    tex: str,
    i: int,
    *,
    verbatim: bool = False,
    openers: str = "{",
    nest: str | None = None,
    cap: int | None = None,
    eol: re.Pattern[str] | None = None,
) -> int | None:
    r"""返回 ``tex[i]`` 对应闭符的后一位；未闭或越 ``cap`` 返回 ``None``。"""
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
    r"""返回 ``tex[i]=='['`` 匹配 ``']'`` 的后一位（支持内嵌 ``{..}`` 组）。"""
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


_BARE_CS_SCAN_RX: Final = re.compile(r"\\[a-zA-Z][a-zA-Z@]*|\\.|\$")


def cs_events_spans(
    masked: str,
) -> tuple[list[tuple[str, int]], list[tuple[int, int]]]:
    r"""单遍扫描控制序列事件与配对数学区间。"""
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
    r"""将定界符事件配对为数学区间。"""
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


#: 排除孤立 ``\@``（非字母结尾控制词）。
_CS_LETTER_TAIL_RX: Final = re.compile(r"\\[a-zA-Z@]*[a-zA-Z]\Z")


def _starts_letter(s: str) -> bool:
    r"""首字符是否为 ASCII 字母（TeX 控制词续名条件）。"""
    return bool(s) and s[0].isascii() and s[0].isalpha()


def needs_seam_space(prev: str, nxt: str) -> bool:
    r"""``prev`` 结尾控制词与 ``nxt`` ASCII 字母之间是否需补空格防熔合。"""
    return _starts_letter(nxt) and _CS_LETTER_TAIL_RX.search(prev) is not None


#: ``re.escape`` 防止 ``verbatim*`` 的 ``*`` 变成量词。
_VERBATIM_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(VERBATIM_ENVS)) + r")\}"
)
_DEAD_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(DEAD_ENVS)) + r")\}"
)
_COMMAND_RX: Final = re.compile(r"\\(?:[a-zA-Z@]+\*?|.)", re.DOTALL)
_INLINE_VERB_RX: Final = re.compile(r"\\(verb\*?|lstinline\*?)(?![A-Za-z@])")
#: 仅跳水平空白，避免跨行 ``\s*`` 桥接二遍遮盖后的空格破坏幂等。
_LSTINLINE_OPT_RX: Final = re.compile(r"[ \t]*(?:\[[^\]\n]*\][ \t]*)?")
_NL_RX: Final = re.compile(r"[\r\n]")


def _env_stop(text: str, env: str, pos: int, *, dead: bool) -> int:
    r"""从 ``pos`` 查找 ``\end{env}`` 结束偏移；未找到返回 ``len(text)``。"""
    if dead:
        ending = _dead_end_rx(env).search(text, pos)
    elif env.startswith("filecontents"):
        # filecontents 须行首独占，防体内诱饵截短。
        ending = re.compile(rf"(?m)^[ \t]*\\end\{{{re.escape(env)}\}}").search(
            text, pos
        )
    else:
        ending = re.compile(r"\\end\{" + re.escape(env) + r"\}").search(text, pos)
    return ending.end() if ending else len(text)


def _dead_end_rx(env: str) -> re.Pattern[str]:
    r"""comment.sty 行锚 ``\end{env}`` 正则。"""
    return re.compile(r"(?<=[\r\n])\\end\{" + re.escape(env) + r"\} *(?=[\r\n]|\Z)")


def dead_env_end(text: str, env: str, pos: int) -> int:
    r"""返回 ``pos`` 起首个行锚 ``\end{env}`` 起点；未命中返回 ``-1``。"""
    m = _dead_end_rx(env).search(text, pos)
    return -1 if m is None else m.start()


def dead_end_anchored(text: str, env: str, a: int, e: int) -> bool:
    r"""校验 ``[a, e)`` 为行锚 ``\end{env}``（行首无缩进，行尾仅允许空格）。"""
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
    r"""返回 ``\verb``/``\lstinline`` 的 ``(content_a, content_b, end)``；仅遮内容以保幂等。"""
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
        # 跳过空白后落行尾不定界，防二遍遮盖产生的空格桥接行间换行吞掉同行正文。
        off = 2 if text[start : start + 2] == "\r\n" else 1
        nl = None if skipped else _NL_RX.search(text, start + off)
        return None if nl is None else (start + off, nl.start(), nl.start() + 1)
    end = text.find("}" if delimiter == "{" else delimiter, start + 1)
    nl = _NL_RX.search(text, start)
    newline = -1 if nl is None else nl.start()
    if end < 0 or (newline >= 0 and newline < end):
        return None
    return (start + 1, end, end + 1)


_MEMO_MAXSIZE: Final = 512
_MEMO_MAX_INPUT: Final = 2 << 20


def mask_tex(text: str, *, mask_dead: bool = True, keep_verbatim: bool = False) -> str:
    r"""逐字/失活环境、行内 verb 与 ``%`` 注释的等长遮盖视图。"""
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
        # 仅在深度 0 开环境，防宏定义体内的字面 \begin{comment} 吞到 EOF。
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
        # match.end() 是绝对偏移，赋值而非累加。
        i = command.end() if command else i + 1
    return "".join(chars)


_mask_tex_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_mask_tex)


def mask_comments(text: str) -> str:
    r"""等长空格遮盖 ``%`` 注释（跳过转义字符，带输入大小上界 memo）。"""
    if len(text) > _MEMO_MAX_INPUT:
        return _mask_comments(text)
    return _mask_comments_memo(text)


_mask_comments_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_mask_comments)


def _find_math_end(
    masked: str, start: int, close: str, *, unclosed_to_eol: bool = False
) -> int:
    """从 ``start`` 扫描到闭合定界符结尾；``unclosed_to_eol`` 时未闭合截于行尾。"""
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
    r"""从 ``body_start`` 扫描到配对 ``\end{env}`` 结尾；未闭合则返回 EOF。"""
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


def _mask_math_from_masked(masked: str, *, unclosed_to_eol: bool = False) -> str:
    r"""在已遮盖注释/逐字环境的视图上额外等长遮盖行内/显示数学与 ``MATH_ENVS``。"""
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


def mask_tex_and_math(s: str, *, unclosed_to_eol: bool = False) -> str:
    r"""在 ``mask_tex`` 基础上额外等长遮盖行内/显示数学与 ``MATH_ENVS``。"""
    return _mask_math_from_masked(mask_tex(s), unclosed_to_eol=unclosed_to_eol)


@dataclass(frozen=True, slots=True)
class TexMask:
    r"""单遍 TeX 遮盖视图缓存（按需惰性构建数学遮罩）。"""

    raw: str
    masked: str
    mask_dead: bool = True
    _math_masked: str | None = field(
        default=None, init=False, repr=False, compare=False
    )

    @classmethod
    def build(cls, raw: str, *, mask_dead: bool = True) -> TexMask:
        """基于 ``raw`` 构建基础注释/逐字/可选失活环境遮盖视图。"""
        return cls(
            raw=raw,
            masked=mask_tex(raw, mask_dead=mask_dead),
            mask_dead=mask_dead,
        )

    @property
    def math_masked(self) -> str:
        """惰性单次构建并缓存数学等长遮盖视图。"""
        if self._math_masked is None:
            base = self.masked if self.mask_dead else mask_tex(self.raw)
            val = _mask_math_from_masked(base)
            object.__setattr__(self, "_math_masked", val)
            return val
        return self._math_masked


# ---------------------------------------------------------------- 文件末尾截断

#: 首个 ``\end{document}`` 或 ``\endinput`` 之后引擎不再读取。
DEAD_TAIL_RX: Final = re.compile(r"\\end\s*\{document\}|\\endinput\b")


def dead_tail_view(view: str) -> str:
    r"""截断遮盖视图在 ``\end{document}``/``\endinput`` 之后的死尾。"""
    dead = DEAD_TAIL_RX.search(view)
    return view[: dead.start()] if dead is not None else view


def live_tex(src: str) -> str:
    r"""返回 ``mask_tex`` 等长遮盖并截断死尾后的扫描视图。"""
    return dead_tail_view(mask_tex(src))


def iter_depth(rx: re.Pattern[str], vis: str) -> Iterator[tuple[re.Match[str], int]]:
    r"""产出 ``rx`` 在遮盖视图上的 ``(match, 起始 brace 深度)``；``rx`` 不得匹配失衡花括号。"""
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
                depth = max(depth - 1, 0)
            pos += 1
        if pos > m.start():
            continue
        pos = m.end()
        yield m, depth


def iter_depth0(rx: re.Pattern[str], vis: str) -> Iterator[re.Match[str]]:
    r"""产出 ``rx`` 在遮盖视图上 brace 深度为 0 的命中。"""
    for m, depth in iter_depth(rx, vis):
        if depth == 0:
            yield m


# ================================================================ decls

BEGIN_DOC_RX: Final = re.compile(r"\\begin\s*\{document\}")
END_DOC_RX: Final = re.compile(r"\\end\s*\{document\}")

#: 排除 ``@`` 以免在 ``\makeatletter`` 下把 ``\documentclass@foo`` 误判为声明。
CMD_BOUNDARY: Final = r"(?![a-zA-Z@])"

DOCCLASS_NAMES: Final = frozenset({"documentclass", "documentstyle"})
DOCCLASS_RX: Final = re.compile(r"\\(documentclass|documentstyle)" + CMD_BOUNDARY)
DOCSTYLE_RX: Final = re.compile(r"\\documentstyle" + CMD_BOUNDARY)
DOCCLASS_ONLY_RX: Final = re.compile(r"\\documentclass" + CMD_BOUNDARY)
DECL_TAIL: Final = r"\s*(?:\[([^\]]*)\])?\s*\{([^}]*)\}"
DOCCLASS_DECL_RX: Final = re.compile(
    r"\\(documentclass|documentstyle)" + CMD_BOUNDARY + DECL_TAIL
)
DOCSTYLE_DECL_RX: Final = re.compile(r"\\documentstyle" + CMD_BOUNDARY + DECL_TAIL)
DOCCLASS_OPTS_RX: Final = re.compile(
    r"\\documentclass" + CMD_BOUNDARY + r"\s*(?:\[([^\]]*)\])?\s*\{"
)

#: 子文档类声明（母档拉入时子件前导会被吞）。
SUBDOC_CHILD_RX: Final = re.compile(
    r"\\documentclass"
    + CMD_BOUNDARY
    + r"\s*(?:\[[^\]]*\])?\s*\{\s*(?:subfiles|standalone)\s*\}"
)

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


INPUT_BRACED_RX: Final = re.compile(
    r"\\(?P<verb>input|include|InputIfFileExists)\b\s*\{(?P<arg>[^}]+)\}"
)
INPUT_BARE_RX: Final = re.compile(r"\\input\s+(?P<arg>[^\s{}%\\]+)")


def iter_input_args(vis: str) -> Iterator[tuple[re.Match[str], str | None]]:
    r"""产出 ``\input`` 族 braced/bare 命中 ``(match, clean_decl_name(arg))``。"""
    for match in (
        *INPUT_BRACED_RX.finditer(vis),
        *INPUT_BARE_RX.finditer(vis),
    ):
        yield match, clean_decl_name(match["arg"])


DECL_NAME_RX: Final = re.compile(r"^[\w./+-]+$")


def clean_decl_name(raw: str) -> str | None:
    """清洗声明文件名；含控制序列/括号/注释符等噪声时返回 ``None``。"""
    name = raw.strip().strip('"').strip()
    if not name or not DECL_NAME_RX.match(name):
        return None
    return name


# ================================================================ cite

CITE_FAMILY_RE = re.compile(
    r"\\[a-zA-Z@]*cite[a-zA-Z@]*\*?\s*(?:\[[^\]\n]*\]\s*)*\{([^}]*)\}"
)
BIBITEM_KEY_RE = re.compile(r"\\bibitem\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}")
AUX_CITEKEY_RE = re.compile(r"\\(?:bibcite|citation)\s*\{([^}]*)\}")
