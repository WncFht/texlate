r"""零依赖字符级扫描原语。"""

from __future__ import annotations

import re

from texlate.core.texscan import (
    is_escaped_bs as is_escaped_bs,  # noqa: PLC0414 -- re-export
)
from texlate.core.texscan import (
    match_brace as match_brace,  # noqa: PLC0414 -- re-export
)
from texlate.core.texscan import (
    match_bracket as match_bracket,  # noqa: PLC0414 -- re-export
)

_WS = " \t\n\r"
_PAR_BREAK_RX = re.compile(r"\n[ \t\r]*\n")


def ws_skip(tex: str, i: int) -> int:
    r"""跳过 `` \t\n\r``，返回下一个非空白位置。"""
    n = len(tex)
    while i < n and tex[i] in _WS:
        i += 1
    return i


def ws_skip_arg(tex: str, i: int) -> int:
    r"""跳过参数前空白与 ``%`` 注释，不越过 ``\par`` 空行（停止位重入幂等）。"""
    n = len(tex)
    while i < n:
        c = tex[i]
        if c == "%":
            k = tex.find("\n", i)
            if k < 0:
                return n
            i = k + 1
            continue
        if c not in _WS:
            return i
        if c == "\n":
            k = i + 1
            while k < n and tex[k] in " \t\r":
                k += 1
            if k < n and tex[k] == "\n":
                return i
            # 幂等：当前 \n 若为 par 对的后一个换行，同样停住
            k = i - 1
            while k >= 0 and tex[k] in " \t\r":
                k -= 1
            if k >= 0 and tex[k] == "\n":
                return i
        i += 1
    return i


def has_par_break(s: str) -> bool:
    r"""``s`` 是否含段落边界（空行）。"""
    return bool(_PAR_BREAK_RX.search(s))


def read_cmd_name(tex: str, i: int) -> tuple[str, int]:
    r"""从 ``tex[i]=='\\'`` 读取控制序列名与后一位（含 ``\@foo`` 整名）。"""
    j = i + 1
    n = len(tex)
    if j < n and tex[j] == "@" and j + 1 < n and tex[j + 1].isalpha():
        k = j + 1
        while k < n and (tex[k].isalpha() or tex[k] == "@"):
            k += 1
        return tex[j:k], k
    if j < n and tex[j].isalpha():
        k = j
        while k < n and (tex[k].isalpha() or tex[k] == "@"):
            k += 1
        return tex[j:k], k
    if j < n:
        return tex[j], j + 1
    return "", j


def strip_brace_comments(raw: str) -> str:
    r"""剥除花括号实参内的 ``%``→EOL 注释段（保留 ``\%``）。"""
    if "%" not in raw:
        return raw
    out: list[str] = []
    k = 0
    while k < len(raw):
        c = raw[k]
        if c == "\\":
            out.append(raw[k : k + 2])
            k += 2
            continue
        if c == "%":
            nl = raw.find("\n", k)
            k = len(raw) if nl < 0 else nl + 1
            continue
        out.append(c)
        k += 1
    return "".join(out)


def env_name_at(tex: str, i: int) -> tuple[str | None, int]:
    r"""读取不跨段落的 ``{name}`` 并剥除内部注释；失败返回 ``(None, i)``。"""
    pos = ws_skip_arg(tex, i)
    if pos < len(tex) and tex[pos] == "{":
        e = match_brace(tex, pos)
        if e:
            raw = strip_brace_comments(tex[pos + 1 : e - 1])
            return raw.strip(), e
    return None, i


def unescaped_dollar_odd(body: str) -> bool:
    r"""跳过转义与 ``%`` 注释后，``body`` 内 ``$`` 数是否为奇。"""
    odd = False
    i, n = 0, len(body)
    while i < n:
        c = body[i]
        if c == "\\":
            i += 2
            continue
        if c == "%":
            k = body.find("\n", i)
            i = n if k < 0 else k + 1
            continue
        if c == "$":
            odd = not odd
        i += 1
    return odd


def skip_verb_at(tex: str, name: str, j: int) -> int | None:
    r"""跳过 ``\verb``/``\lstinline`` 定界体（含 ``*``/``[opt]``/``{...}``），失败返回 ``None``。"""
    n = len(tex)
    k = j
    if name == "verb" and k < n and tex[k] == "*":
        k += 1
    if name == "lstinline":
        k = ws_skip(tex, k)
        if k < n and tex[k] == "[":
            e2 = match_bracket(tex, k)
            if e2:
                k = ws_skip(tex, e2)
    if k < n:
        d = tex[k]
        if d == "{":
            e = match_brace(tex, k, verbatim=True)
            if e:
                return e
        elif d not in _WS:
            eol = tex.find("\n", k + 1)
            limit = n if eol < 0 else eol
            e = tex.find(d, k + 1, limit)
            if e > 0:
                return e + 1
    return None
