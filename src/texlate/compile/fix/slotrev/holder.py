r"""自定义列格式 spec-holder 宏探测。"""

from __future__ import annotations

import re

from texlate.compile.fix.slotrev.lex import _ARGB, _COLSPEC_HOLDER_ENVS
from texlate.core.texscan import (
    CMD_BOUNDARY,
    live_tex,
)

__all__ = [
    "_HOLDER_CAP",
    "_HOLDER_DEF_RX",
    "_HOLDER_TAIL_RX",
    "_holder_rxs",
    "live_tex",
]

# 排除带 [n] 形参宏（{} 实参被 #n 消费不进 token 流）
_HOLDER_DEF_RX = re.compile(
    r"\\(?:newcommand\*?|renewcommand\*?|providecommand\*?|"
    r"DeclareRobustCommand\*?|def|gdef|edef|xdef)"
    r"\s*\{?\\([A-Za-z@]+)\}?\s*"
    r"\{((?:[^{}]|\{[^{}]*\})*)\}"
)
_HOLDER_TAIL_RX = re.compile(
    r"\\begin\s*\{(?:" + "|".join(_COLSPEC_HOLDER_ENVS) + r")\*?\}"
    r"\s*(?:\[[^\]\n]*\]\s*)?$"
)
_HOLDER_CAP = 8


def _holder_rxs(src: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    view = live_tex(src)
    out: list[tuple[str, re.Pattern[str]]] = []
    seen: set[str] = set()
    for m in _HOLDER_DEF_RX.finditer(view):
        name, body = m.group(1), m.group(2)
        if name in seen or not _HOLDER_TAIL_RX.search(body):
            continue
        seen.add(name)
        rx = re.compile(
            r"\\" + re.escape(name) + CMD_BOUNDARY + r"\s*(?:\[[^\]\n]*\]\s*)?" + _ARGB
        )
        out.append((f"colspec_holder:{name}", rx))
        if len(out) >= _HOLDER_CAP:
            break
    return tuple(out)
