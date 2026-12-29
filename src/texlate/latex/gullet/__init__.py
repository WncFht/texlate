r"""Gullet：回压式不动点展开。

宏展开的**唯一**发生地：拉取 Mouth 原始 token → 命中宏表/原语则按预编译
spec 读参 → 代入 → 推回流前端（不动点，不 return）。行为规格见
docs/spec/latex-pipeline.md。

关键实现约定：

- ``\def`` 参数文本**定义时**编译为 ``spec``，省去每次调用重解析。
- 定界参数支持**多 token** 定界序列（``#1 abc`` 的 ``abc`` 整体是 delim）。
- ``\if`` 两档：可求值 → ``process_if`` 只推回选中支；不可求值 →
  条件按语法消费 + ``\ifX`` 界标 token 直交分段器，**两分支都进**（召回优先）。
  ``\ifhmode/\ifvmode`` 常量取 True/False（与 ``tables.IF_CONST`` 同值）。
- 参数不匹配 → ``raise ArgMismatch`` + 全部已读 token 退回，不默吞参数字节。
- 三级限制：``gen>=MAX_GEN`` 不再展开 / ``steps>BUDGET`` 全停 /
  ``inputs>MAX_INPUTS`` 拒压栈。
"""

from __future__ import annotations

# ------------------------------------------------------------------ 兼容面
# 模块属性导出：``BUDGET``（tests monkeypatch 面——core 侧纯方法分派
# 无回指 import）、``_tok_eq``（bench 消费）；``__all__`` 即公共面。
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
    r"""回压式不动点展开器（``TeX.__iter__`` 移植）。

    用法：``Gullet(tex, root_dir=dir)`` 或 ``Gullet()`` + ``push_source``；
    ``next_expanded()`` 逐枚取展开后 token 直到 ``None``。
    """

    def _budget(self) -> int:
        """预算读位钉本模块全局 ``BUDGET``——``monkeypatch.setattr`` 的接缝面。"""
        return BUDGET
