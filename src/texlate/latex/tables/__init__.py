r"""全仓唯一声明式命令/环境语义注册表与派生视图。"""

from __future__ import annotations

import re

from texlate.latex.tables.builtins import (
    ACCENT_CHARS,
    BUILTIN_CMDS,
    BUILTIN_ENVS,
    COND_RX_PAT,
    FILENAME_CHARS,
    IMPORT2_CMDS,
)
from texlate.latex.tables.colspec import looks_like_colspec
from texlate.latex.tables.ctan_data import (
    CTAN_EMPTY_ENVS,
    CTAN_ENVS,
    CTAN_LITERALS,
    CTAN_MACROS,
    CTAN_ZERO_PROTECT,
)
from texlate.latex.tables.registry import (
    CmdEntry,
    CmdFlags,
    EnvEntry,
    EnvFlags,
    SemanticRegistry,
    build_registry,
    cmd_policy,
    env_policy,
)

REGISTRY: SemanticRegistry = build_registry(
    BUILTIN_CMDS,
    BUILTIN_ENVS,
    CTAN_LITERALS,
    CTAN_MACROS,
    CTAN_ZERO_PROTECT,
    CTAN_EMPTY_ENVS,
    CTAN_ENVS,
)

# 扫描预算与阈值
CHUNK_MIN = 20
CHUNK_MAX = 4000
BUDGET = 100_000
MAX_GEN = 32
MAX_INPUTS = 8

# 扫描层共享正则
CS_RX = re.compile(r"\\[a-zA-Z@]+\*?|\\[^a-zA-Z]")
NONALPHA_RX = re.compile(r"[^a-zA-Z]")
WORD_RX = re.compile(r"[a-zA-Z]{2,}")
COND_RX = re.compile(COND_RX_PAT)


def strip_fname_quotes(fname: str) -> str:
    r"""剥除一层成对双引号。"""
    if fname.startswith('"') and fname.endswith('"') and len(fname) > 1:
        return fname[1:-1]
    return fname


# 由 REGISTRY 位标直接派生的只读视图（零重复声明）
DISPLAY_MATH_ENVS = REGISTRY.envs_with(EnvFlags.DISPLAY_MATH)
MATH_ENVS = REGISTRY.envs_with(EnvFlags.MATH)
OPAQUE_BODY_ENVS = REGISTRY.envs_with(EnvFlags.OPAQUE_BODY)
PROTECTED_ENVS = REGISTRY.envs_with(EnvFlags.PROTECTED)
ENV_MANDATORY_ARG = REGISTRY.envs_with(EnvFlags.MANDATORY_ARG)
ARG_TRANSPARENT_ENVS = REGISTRY.envs_with(EnvFlags.ARG_TRANSPARENT)

CHUNK_ARG_NAMES = REGISTRY.cmds_with(CmdFlags.CHUNK_ARG)
PROTECT_BLOCK_NAMES = REGISTRY.cmds_with(CmdFlags.PROTECT_BLOCK)
CITE_NAMES = REGISTRY.cmds_with(CmdFlags.CITE)
REF_NAMES = REGISTRY.cmds_with(CmdFlags.REF)
PROTECT_NAMES = REGISTRY.cmds_with(CmdFlags.PROTECT)
TRANSPARENT_NAMES = REGISTRY.cmds_with(CmdFlags.TRANSPARENT)
BOUNDARY_NAMES = REGISTRY.cmds_with(CmdFlags.BOUNDARY)
INLINE_LITERAL_CMDS = REGISTRY.cmds_with(CmdFlags.INLINE_LITERAL)
FONT_SWITCHES = REGISTRY.cmds_with(CmdFlags.FONT_SWITCH)
DEF_NAMES = REGISTRY.cmds_with(CmdFlags.DEF)
INPUT_CMDS = REGISTRY.cmds_with(CmdFlags.INPUT)
INPUT_SCAN_CMDS = REGISTRY.cmds_with(CmdFlags.INPUT_SCAN)
BOX_TAIL_NAMES = REGISTRY.cmds_with(CmdFlags.BOX_TAIL)

PAIR_BLOCK_CMDS: dict[str, str] = {
    n: e.pair_end
    for n, e in REGISTRY.commands.items()
    if CmdFlags.PAIR_BLOCK in e.flags and e.pair_end
}
PAIR_BLOCK_ALL: frozenset[str] = frozenset(PAIR_BLOCK_CMDS) | frozenset(
    PAIR_BLOCK_CMDS.values()
)

_BOUNDARY_TAIL_SKIP = frozenset(
    {"begin", "end", "item", "newtheorem", "tableofcontents"}
)
BOUNDARY_TAIL = {
    n: e.spec
    for n, e in REGISTRY.commands.items()
    if CmdFlags.BOUNDARY in e.flags and e.spec and n not in _BOUNDARY_TAIL_SKIP
}
DIMEN_TAIL_KIND: dict[str, str] = {
    n: e.tail_kind for n, e in REGISTRY.commands.items() if e.tail_kind
}
TRANSPARENT_HEAD_SPEC = {
    n: e.spec
    for n, e in REGISTRY.commands.items()
    if CmdFlags.HEAD_SPEC in e.flags and e.spec
}
CHUNK_ARG_SPEC = {
    n: (e.spec, e.chunk_arg_idx)
    for n, e in REGISTRY.commands.items()
    if CmdFlags.CHUNK_ARG in e.flags and e.chunk_arg_idx is not None
}

__all__ = [
    "ACCENT_CHARS",
    "ARG_TRANSPARENT_ENVS",
    "BOUNDARY_NAMES",
    "BOUNDARY_TAIL",
    "BOX_TAIL_NAMES",
    "BUDGET",
    "CHUNK_ARG_NAMES",
    "CHUNK_ARG_SPEC",
    "CHUNK_MAX",
    "CHUNK_MIN",
    "CITE_NAMES",
    "COND_RX",
    "CS_RX",
    "DEF_NAMES",
    "DIMEN_TAIL_KIND",
    "DISPLAY_MATH_ENVS",
    "ENV_MANDATORY_ARG",
    "FILENAME_CHARS",
    "FONT_SWITCHES",
    "IMPORT2_CMDS",
    "INLINE_LITERAL_CMDS",
    "INPUT_CMDS",
    "INPUT_SCAN_CMDS",
    "MATH_ENVS",
    "MAX_GEN",
    "MAX_INPUTS",
    "NONALPHA_RX",
    "OPAQUE_BODY_ENVS",
    "PAIR_BLOCK_ALL",
    "PAIR_BLOCK_CMDS",
    "PROTECTED_ENVS",
    "PROTECT_BLOCK_NAMES",
    "PROTECT_NAMES",
    "REF_NAMES",
    "REGISTRY",
    "TRANSPARENT_HEAD_SPEC",
    "TRANSPARENT_NAMES",
    "WORD_RX",
    "CmdEntry",
    "CmdFlags",
    "EnvEntry",
    "EnvFlags",
    "SemanticRegistry",
    "build_registry",
    "cmd_policy",
    "env_policy",
    "looks_like_colspec",
    "strip_fname_quotes",
]
