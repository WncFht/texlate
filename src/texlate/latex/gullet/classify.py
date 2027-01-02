r"""``latex/gullet`` 宏体分类（端点宏与 math/opaque 判定）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.latex.model import MacroKind
from texlate.latex.tables import CS_RX, NONALPHA_RX, WORD_RX

from .names import _MATH_CS
from .tokutil import _bare_cs, _has_at_cs, _surface

if TYPE_CHECKING:
    from texlate.latex.mouth import Tok

_ENV_BEGIN_RX = re.compile(r"\\begin\{([^}]*)\}")
_ENV_END_TAIL_RX = re.compile(r"\\end\{([^}]*)\}\s*$")
# 尾锚定 \csname endX\endcsname 视为 env_end 端点
_CSNAME_END_TAIL_RX = re.compile(r"\\csname\s*end([a-zA-Z@*]+)\s*\\endcsname\s*$")
_STRIP_PARAM_RX = re.compile(r"#[1-9]?")


def body_has_text(body: str) -> bool:
    """宏体是否含自然文本（去命令/参数记号后 ≥2 连续字母）。"""
    s = _STRIP_PARAM_RX.sub(" ", body)
    s = CS_RX.sub(" ", s)
    s = NONALPHA_RX.sub(" ", s)
    return bool(WORD_RX.search(s))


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


class _Classify:
    def _classify(self, body: list[Tok]) -> tuple[str, str]:
        surf = _surface(body)
        mk, target = classify_body(surf)
        if mk is MacroKind.ENV_BEGIN:
            return "env_begin", target
        if mk is MacroKind.ENV_END:
            return "env_end", target
        if _has_at_cs(body):
            return "opaque", ""
        if not body_has_text(surf):
            if _bare_cs(body) is not None:
                # 纯单 cs 别名不能标 opaque，否则目标宏/原语永不执行
                return "transparent_expand", ""
            return ("math" if self._has_math(body) else "opaque"), ""
        rest = _surface(self._strip_param_refs(body))
        kind = "transparent_expand" if body_has_text(rest) else "transparent_inline"
        return kind, ""

    @staticmethod
    def _has_math(body: list[Tok]) -> bool:
        for t in body:
            if t.kind == "mathshift":
                return True
            if t.kind == "cs" and t.text in _MATH_CS:
                return True
            if t.kind != "cs" and t.text in ("^", "_"):
                return True
        return False

    @staticmethod
    def _strip_param_refs(body: list[Tok]) -> list[Tok]:
        out: list[Tok] = []
        i, n = 0, len(body)
        while i < n:
            t = body[i]
            if t.kind == "param" and i + 1 < n and body[i + 1].text.isdigit():
                i += 2
                continue
            out.append(t)
            i += 1
        return out
