r"""Gullet: 回压式不动点展开器。"""

from __future__ import annotations

from texlate.latex.tables import (
    BUDGET as BUDGET,
)

from .args import (
    _Args,
)
from .classify import (
    _Classify,
)
from .cond import (
    _Cond,
)
from .core import (
    _Core,
)
from .decls import (
    _Decls,
)
from .defcmd import (
    _DefCmd,
)
from .entries import (
    Alias,
    Arg,
    ArgMismatch,
    EnvDef,
    IfCond,
    IfSetter,
    MacroDef,
    ScopeMacroTable,
)
from .expand import (
    _Expand,
)
from .input import (
    _Input,
)
from .tokutil import (
    _tok_eq as _tok_eq,
)
from .tokutil import (
    expand_def,
)

__all__ = [
    "Alias",
    "Arg",
    "ArgMismatch",
    "EnvDef",
    "Gullet",
    "IfCond",
    "IfSetter",
    "MacroDef",
    "ScopeMacroTable",
    "expand_def",
]


class Gullet(_Core, _Args, _DefCmd, _Decls, _Input, _Expand, _Cond, _Classify):
    r"""回压式不动点展开器。"""

    def _budget(self) -> int:
        # 经模块全局读取以支持 monkeypatch
        return BUDGET
