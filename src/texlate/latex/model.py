"""LaTeX 管线核心数据结构与扫描层共享常量。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING

from texlate.latex.chars import (  # noqa: F401 -- re-export
    env_name_at,
    has_par_break,
    match_brace,
    match_bracket,
    read_cmd_name,
    skip_verb_at,
    unescaped_dollar_odd,
    ws_skip,
    ws_skip_arg,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import ScopeMacroTable
    from texlate.latex.mouth import Tok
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


@dataclass(slots=True)
class Piece:
    """无缝平铺 ``[0, n)`` 的输出片段。"""

    kind: PieceKind
    span: Span
    text: str
    env: str | None = None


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
    KEY = auto()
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


class MacroKind(Enum):
    """宏分类（登记时判定）。"""

    ENV_BEGIN = auto()
    ENV_END = auto()
    OPAQUE = auto()
    TRANSPARENT = auto()
    LITERAL = auto()


@dataclass(slots=True)
class ArgSpec:
    """xparse 参数签名项。"""

    kind: str  # 'm'|'o'|'O'|'s'|'d'|'D'|'r'|'R'|'v'|'e'|'t'|'b'|'n'|'u'|'g'
    delim: str = ""
    default: str | None = None
    delim_toks: tuple[Tok, ...] = ()  # 'u' 专用


@dataclass(frozen=True, slots=True)
class ArgspecEntry:
    r"""CTAN 宏/环境的包归属、xparse 签名与参数角色。"""

    name: str
    package: str
    signature: str = ""
    arg_roles: tuple[str, ...] = ()
    policy: str = "protect"
    body_role: str = ""
    guessed: bool = False
    also_in: frozenset[str] = frozenset()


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


ARG_TRANSPARENT_ENVS = {
    "itemize",
    "enumerate",
    "description",
    "center",
    "flushleft",
    "flushright",
    "quote",
    "quotation",
    "verse",
    "abstract",
    "minipage",
    "list",
    "trivlist",
    "sloppypar",
    "document",
}
ARG_TRANSPARENT_ENVS |= {e + "*" for e in list(ARG_TRANSPARENT_ENVS)}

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
