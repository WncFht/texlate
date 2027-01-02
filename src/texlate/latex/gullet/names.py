r"""``latex/gullet`` 原语、内建与数学常量名表（直读 ``REGISTRY``，零副本）。"""

from __future__ import annotations

from texlate.latex.tables import MATH_ENVS, REGISTRY, CmdFlags

_PRIMS = REGISTRY.cmds_with(CmdFlags.PRIMITIVE)
_EAGER_PRIMS = REGISTRY.cmds_with(CmdFlags.EAGER_PRIM)
_MATH_CS = REGISTRY.cmds_with(CmdFlags.MATH)

_BUILTIN_MASK = (
    CmdFlags.CITE
    | CmdFlags.REF
    | CmdFlags.PROTECT
    | CmdFlags.TRANSPARENT
    | CmdFlags.HEAD_SPEC
    | CmdFlags.BOUNDARY
    | CmdFlags.INLINE_LITERAL
    | CmdFlags.FONT_SWITCH
    | CmdFlags.CHUNK_ARG
    | CmdFlags.DEF
    | CmdFlags.INPUT
    | CmdFlags.PRIMITIVE
)
_BUILTINS = frozenset(
    name for name, entry in REGISTRY.commands.items() if entry.flags & _BUILTIN_MASK
) | frozenset({"begin", "end", "verb", "lstinline", "href", "multicolumn"})

# 不含 env_begin/env_end，避免展开后的 \begin/\end 被包进 [[EXPAND]]
_EXPAND_KINDS = {"transparent_expand"}

_MATH_OPEN_CS = MATH_ENVS | {"(", "["}
_DIGITS = frozenset("0123456789")
_REL_CHARS = {"<", ">", "="}
