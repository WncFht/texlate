"""LaTeX 管线核心数据结构与扫描层共享常量。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntFlag, auto
from typing import TYPE_CHECKING

from texlate.latex.chars import (  # noqa: F401 -- re-export
    has_par_break,
    match_brace,
    match_bracket,
    read_cmd_name,
    ws_skip,
    ws_skip_arg,
)
from texlate.latex.tables import ARG_TRANSPARENT_ENVS

if TYPE_CHECKING:
    from texlate.latex.gullet import ScopeMacroTable
    from texlate.latex.placeholder import PlaceholderIssuer


@dataclass(slots=True)
class Span:
    """半开字节区间 ``[start, end)``。"""

    start: int
    end: int

    def __len__(self) -> int:
        """区间长度 ``end - start``。"""
        return self.end - self.start


class PieceKind(Enum):
    """Piece 三态。"""

    LITERAL = auto()  # 原文保留
    PROTECTED = auto()  # [[TYPE_n]] → ph_map
    CHUNK_REF = auto()  # [[CHUNK_n]] → chunks[i]


class SiteFlags(IntFlag):
    """物理源码位点确定的 7 位上下文掩码（由 Segmenter O(1) 写入）。"""

    NONE = 0
    IN_PREAMBLE = 1 << 0
    IN_ENV_ARGS = 1 << 1
    IN_ALIGN_PRE = 1 << 2
    IN_SOUL_CS = 1 << 3
    IN_NONTEXT_CS = 1 << 4
    IN_MOVING_CTX = 1 << 5
    IN_MATH = 1 << 6


@dataclass(frozen=True, slots=True)
class PhMeta:
    """``[[DMATH_n]]`` 扫描期预计算的标点与内锚偏移（相对原始占位符体）。"""

    inner_start: int
    body_start: int
    close_start: int
    tail_punct: str
    punct_insert_pos: int
    is_subequations: bool = False


@dataclass(slots=True)
class Piece:
    """无缝平铺 ``[0, n)`` 的输出片段。"""

    kind: PieceKind
    span: Span
    text: str
    env: str | None = None
    flags: SiteFlags = SiteFlags.NONE


class PhType(Enum):
    """``[[TYPE_n]]`` 占位符类型枚举。"""

    MATH = auto()
    DMATH = auto()
    VERB = auto()
    ENV = auto()
    CITE = auto()
    REF = auto()
    LABEL = auto()
    URL = auto()
    GRAPHICS = auto()
    BIB = auto()
    CMD = auto()
    HREF = auto()
    MACRO = auto()
    AUTHOR = auto()
    COMMENT = auto()
    COND = auto()
    ENVTAG = auto()
    EXPAND = auto()


@dataclass(slots=True)
class Chunk:
    """可译段（``content`` 可内嵌 ``[[TYPE_n]]``）。"""

    id: int
    content: str
    context: str = "para"
    span: Span = field(default_factory=lambda: Span(0, 0))
    env: str | None = None
    placeholders: list[str] = field(default_factory=list)
    flags: SiteFlags = SiteFlags.NONE


class MacroKind(Enum):
    """宏分类（登记时判定）。"""

    ENV_BEGIN = auto()
    ENV_END = auto()
    OPAQUE = auto()
    TRANSPARENT = auto()
    LITERAL = auto()


@dataclass(slots=True)
class ScanWarning:
    """扫描告警记录。"""

    kind: str
    pos: int
    detail: str
    path: str | None = None


@dataclass(slots=True)
class ScanResult:
    """扫描产物。"""

    protected_tex: str
    chunks: list[Chunk]
    ph_map: dict[str, str]
    macros: ScopeMacroTable
    pieces: list[Piece] = field(default_factory=list)
    inputs: list[tuple[int, str]] = field(default_factory=list)
    warnings: list[ScanWarning] = field(default_factory=list)
    vtex: str = ""
    ph_reserved: set[str] = field(default_factory=set)  # 源文自带 [[X_n]] 字面
    input_dyn: int = 0
    doc_begin: int = -1
    ph_meta: dict[str, PhMeta] = field(default_factory=dict)


@dataclass(slots=True)
class ScanState:
    r"""跨子扫描器共享的可变状态。"""

    issuer: PlaceholderIssuer
    ph_map: dict[str, str]
    chunks: list[Chunk]
    macros: ScopeMacroTable
    inputs: list[tuple[int, str]]
    warnings: list[ScanWarning]
    ph_reserved: set[str] = field(default_factory=set)
    front_matter: frozenset[str] = frozenset()
    input_dyn: int = 0
    ph_meta: dict[str, PhMeta] = field(default_factory=dict)


OPT_FMT_CHARS = frozenset("=*\\#|!~,()<>:;")
OPT_POS_LETTERS = frozenset("htbpHTBPclrmb")


def env_opt_is_format(env: str, content: str) -> bool:
    r"""判断 ``\begin{env}[opt]`` 是版式参（True）还是可译标题正文（False）。"""
    if env in ARG_TRANSPARENT_ENVS:
        return True
    s = content.strip()
    if not s:
        return True
    if s[0].isdigit():
        return True
    if all(ch in OPT_POS_LETTERS for ch in s):
        return True
    return any(ch in OPT_FMT_CHARS for ch in s)
