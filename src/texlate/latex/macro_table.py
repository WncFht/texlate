r"""宏体分类与 xparse argspec 编译。"""

from __future__ import annotations

import re
from typing import NamedTuple

from texlate.latex.chars import match_brace, ws_skip
from texlate.latex.model import ArgSpec, MacroKind
from texlate.latex.mouth import Mouth
from texlate.latex.tables import CS_RX, NONALPHA_RX, PROTECTED_PARAM_CMDS, WORD_RX

_ENV_BEGIN_RX = re.compile(r"\\begin\{([^}]*)\}")
_ENV_END_TAIL_RX = re.compile(r"\\end\{([^}]*)\}\s*$")
# 尾锚定 \csname endX\endcsname 视为 env_end 端点
_CSNAME_END_TAIL_RX = re.compile(r"\\csname\s*end([a-zA-Z@*]+)\s*\\endcsname\s*$")
_STRIP_PARAM_RX = re.compile(r"#[1-9]?")
_PARAM_TOK_RX = re.compile(r"\\[a-zA-Z@]+\*?|#[1-9]|[{}\[\]]")


def body_has_text(body: str) -> bool:
    """宏体是否含自然文本（去命令/参数记号后 ≥2 连续字母）。"""
    s = _STRIP_PARAM_RX.sub(" ", body)
    s = CS_RX.sub(" ", s)
    s = NONALPHA_RX.sub(" ", s)
    return bool(WORD_RX.search(s))


def protected_param_positions(body: str, nargs: int) -> tuple[bool, ...]:  # noqa: C901 -- token 流状态机
    r"""标记落在保护命令参数位（组界内或裸单 token）的 ``#i``。"""
    flags = [False] * nargs
    if nargs == 0:
        return ()
    armed = False
    bracket = 0
    gprot: list[bool] = []
    for m in _PARAM_TOK_RX.finditer(body):
        tok = m.group(0)
        if tok == "{":
            gprot.append(armed)
            armed = False
        elif tok == "}":
            if gprot:
                gprot.pop()
            armed = False
        elif tok == "[":
            # 仅 armed 时计可选参嵌套，避免游离 '[' 卡住消费
            if armed:
                bracket += 1
        elif tok == "]":
            bracket = max(bracket - 1, 0)
        elif tok[0] == "#":
            idx = int(tok[1]) - 1
            if idx < nargs and (armed or any(gprot)):
                flags[idx] = True
            if armed and not bracket:
                armed = False
        else:
            armed = tok.lstrip("\\").rstrip("*") in PROTECTED_PARAM_CMDS
    return tuple(flags)


def classify_body(body: str) -> tuple[MacroKind, str]:
    r"""``\begin{X}`` 全匹配或无文本前缀的 ``\end{X}``/``\csname endX\endcsname`` 尾匹配 → 端点宏。"""
    stripped = body.strip()
    b = _ENV_BEGIN_RX.fullmatch(stripped)
    if b:
        return MacroKind.ENV_BEGIN, b.group(1).strip()
    e = _ENV_END_TAIL_RX.search(stripped)
    if e is not None and not body_has_text(stripped[: e.start()]):
        return MacroKind.ENV_END, e.group(1).strip()
    c = _CSNAME_END_TAIL_RX.search(stripped)
    if c is not None and not body_has_text(stripped[: c.start()]):
        return MacroKind.ENV_END, c.group(1).strip()
    return MacroKind.TRANSPARENT, ""


# ---------------------------------------------------------------- argspec


class SpecItem(NamedTuple):
    r"""Xparse spec 单项（语义角色表示，载荷保持源串）。"""

    role: str
    open_c: str = ""
    close_c: str = ""
    default: str | None = None
    char: str = ""
    toks: str | None = None


def scan_xparse(spec_str: str) -> list[SpecItem]:  # noqa: C901, PLR0912, PLR0915 -- spec 字母平铺分派
    r"""扫描 xparse 参数签名串为 ``SpecItem`` 列表（未知字符跳过）。"""
    out: list[SpecItem] = []
    i, n = 0, len(spec_str)
    while i < n:
        ch = spec_str[i]
        i += 1
        if ch in _WS_OR_PLUS:
            continue
        if ch == "m":
            out.append(SpecItem("mand"))
        elif ch == "o":
            out.append(SpecItem("opt"))
        elif ch == "O":
            d, i = _spec_braced(spec_str, i, "{", "}")
            out.append(SpecItem("opt_dft", default=d))
        elif ch == "s":
            out.append(SpecItem("star", char="*"))
        elif ch == "t":
            pos = ws_skip(spec_str, i)
            if pos < n:
                out.append(SpecItem("test", char=spec_str[pos]))
                i = pos + 1
            else:
                out.append(SpecItem("test"))
        elif ch in "dD":
            pair, i = _spec_delim(spec_str, i)
            dft = None
            if ch == "D":
                dft, i = _spec_braced(spec_str, i, "{", "}")
            out.append(
                SpecItem(
                    "dopt_dft" if ch == "D" else "dopt",
                    open_c=pair[:1],
                    close_c=pair[1:],
                    default=dft,
                )
            )
        elif ch in "rR":
            pair, i = _spec_delim(spec_str, i)
            dft = None
            if ch == "R":
                dft, i = _spec_braced(spec_str, i, "{", "}")
            out.append(
                SpecItem(
                    "dreq_dft" if ch == "R" else "dreq",
                    open_c=pair[:1],
                    close_c=pair[1:],
                    default=dft,
                )
            )
        elif ch == "v":
            out.append(SpecItem("verb"))
        elif ch == "n":
            out.append(SpecItem("name"))
        elif ch == "e":
            d, i = _spec_braced(spec_str, i, "{", "}")
            out.append(SpecItem("embel", toks=d))
        elif ch == "E":
            d, i = _spec_braced(spec_str, i, "{", "}")
            # dfts 为嵌套花括组列，必须平衡读取
            d2, i = _spec_group(spec_str, i)
            out.append(SpecItem("embel_dft", toks=d, default=d2))
        elif ch == "u":
            d, i = _spec_braced(spec_str, i, "{", "}")
            out.append(SpecItem("until", toks=d))
        elif ch == "g":
            out.append(SpecItem("ogrp"))
        elif ch == "l":
            out.append(SpecItem("ugrp"))
        elif ch == "b":
            out.append(SpecItem("body"))
        elif ch == "x":
            out.append(SpecItem("xexp"))
    return out


def parse_argspec(spec_str: str) -> list[ArgSpec]:  # noqa: C901, PLR0912 -- spec 角色平铺分派
    r"""将 xparse 签名串降级为 ``ArgSpec`` 列表（``g``→``G`` 占位，``l``→``g``）。"""
    out: list[ArgSpec] = []
    for it in scan_xparse(spec_str):
        role = it.role
        if role == "mand":
            out.append(ArgSpec("m"))
        elif role == "opt":
            out.append(ArgSpec("o"))
        elif role == "opt_dft":
            out.append(ArgSpec("O", default=it.default))
        elif role == "star":
            out.append(ArgSpec("s"))
        elif role == "test":
            out.append(ArgSpec("t", delim=it.char))
        elif role in ("dopt", "dopt_dft"):
            out.append(
                ArgSpec(
                    "d" if role == "dopt" else "D",
                    delim=it.open_c + it.close_c,
                    default=it.default,
                )
            )
        elif role in ("dreq", "dreq_dft"):
            out.append(
                ArgSpec(
                    "r" if role == "dreq" else "R",
                    delim=it.open_c + it.close_c,
                    default=it.default,
                )
            )
        elif role == "verb":
            out.append(ArgSpec("v"))
        elif role == "name":
            out.append(ArgSpec("n"))
        elif role == "embel":
            out.append(ArgSpec("e", delim=it.toks or ""))
        elif role == "until":
            toks = tuple(Mouth(it.toks, -1)) if it.toks is not None else ()
            out.append(ArgSpec("u", delim_toks=toks))
        elif role == "ogrp":
            out.append(ArgSpec("G"))
        elif role == "ugrp":
            out.append(ArgSpec("g"))
        elif role == "body":
            out.append(ArgSpec("b"))
    return out


_WS_OR_PLUS = " \t\n+"


def _spec_braced(spec: str, i: int, op: str, cl: str) -> tuple[str | None, int]:
    pos = ws_skip(spec, i)
    if pos < len(spec) and spec[pos] == op:
        e = spec.find(cl, pos + 1)
        if e >= 0:
            return spec[pos + 1 : e], e + 1
    return None, i


def _spec_group(spec: str, i: int) -> tuple[str | None, int]:
    pos = ws_skip(spec, i)
    end = match_brace(spec, pos, verbatim=True)
    if end is not None:
        return spec[pos + 1 : end - 1], end
    return None, i


def _spec_delim(spec: str, i: int) -> tuple[str, int]:
    pos = ws_skip(spec, i)
    if pos + 1 < len(spec):
        return spec[pos] + spec[pos + 1], pos + 2
    return "", i
