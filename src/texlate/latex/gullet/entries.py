r"""``latex/gullet`` 表项类型与 scope 宏表。"""

from __future__ import annotations

from dataclasses import (
    dataclass,
    field,
)
from typing import (
    TYPE_CHECKING,
)

if TYPE_CHECKING:
    from texlate.latex.mouth import (
        Tok,
    )


@dataclass(slots=True)
class Arg:
    """参数槽。"""

    kind: str
    delim: list[Tok] = field(default_factory=list)
    default: list[Tok] | None = None
    open: str = "["
    close: str = "]"
    char: str = "*"
    brace_after: bool = False


@dataclass(slots=True)
class MacroDef:
    r"""登记宏定义。"""

    name: str
    spec: list[Arg] = field(default_factory=list)
    body: list[Tok] = field(default_factory=list)
    kind: str = "opaque"
    target_env: str = ""
    protect_args: tuple[bool, ...] = ()
    scope: str = "local"
    src: tuple[int, int, int] = (-1, -1, -1)


@dataclass(slots=True)
class Alias:
    r"""``\let`` 快照目标。"""

    target: MacroDef | IfCond | IfSetter | Tok | str | None


@dataclass(slots=True)
class IfCond:
    r"""``\newif`` 注册的条件求值项。"""

    flag: str


@dataclass(slots=True)
class IfSetter:
    r"""``\Xtrue`` / ``\Xfalse`` 旗标写入项。"""

    flag: str
    value: bool


@dataclass(slots=True)
class EnvDef:
    r"""``\newenvironment`` / ``\newtheorem`` 环境登记。"""

    name: str
    spec: list[Arg] = field(default_factory=list)
    before: list[Tok] = field(default_factory=list)
    after: list[Tok] = field(default_factory=list)
    caption: list[Tok] = field(default_factory=list)
    kind: str = "transparent"
    body_role: str = ""


Entry = MacroDef | Alias | IfCond | IfSetter


class ArgMismatch(Exception):  # noqa: N818 -- control-flow signal, not an error type
    """调用点参数不匹配控制流信号。"""


class ScopeMacroTable:
    r"""命令与环境作用域链。"""

    def __init__(self) -> None:
        """初始化全局底帧。"""
        self.scopes: list[dict[str, Entry]] = [{}]
        self.env_scopes: list[dict[str, EnvDef]] = [{}]

    def push_scope(self) -> None:
        """压入一层局部作用域。"""
        self.scopes.append({})
        self.env_scopes.append({})

    def pop_scope(self) -> None:
        """弹出顶层作用域（保留底帧）。"""
        if len(self.scopes) > 1:
            self.scopes.pop()
            self.env_scopes.pop()

    def lookup(self, name: str) -> Entry | None:
        """自顶向下查找命令项。"""
        for s in reversed(self.scopes):
            e = s.get(name)
            if e is not None:
                return e
        return None

    def lookup_env(self, name: str) -> EnvDef | None:
        """自顶向下查找环境项。"""
        for s in reversed(self.env_scopes):
            e = s.get(name)
            if e is not None:
                return e
        return None

    def set(self, name: str, entry: Entry, scope: str = "local") -> None:
        """写入命令表；``global`` 写入底帧。"""
        self.scopes[0 if scope == "global" else -1][name] = entry

    def setdefault(self, name: str, entry: Entry) -> None:
        """全链未定义时写入顶帧。"""
        if self.lookup(name) is None:
            self.set(name, entry)

    def set_env(self, entry: EnvDef, scope: str = "local") -> None:
        """写入环境表；``global`` 写入底帧。"""
        self.env_scopes[0 if scope == "global" else -1][entry.name] = entry

    @staticmethod
    def resolve(entry: Entry | None) -> MacroDef | IfCond | IfSetter | Tok | str | None:
        """解引用 ``Alias``。"""
        return entry.target if isinstance(entry, Alias) else entry

    def env_sig(self, target: str) -> frozenset:
        """返回 target 环境端点宏的 ``(name, kind, depth)`` 快照集合。"""
        out = set()
        for depth_i, scope in enumerate(self.scopes):
            for name, entry in scope.items():
                m = self.resolve(entry)
                kind = getattr(m, "kind", "")
                if (
                    kind in ("env_begin", "env_end")
                    and getattr(m, "target_env", "").rstrip("*") == target
                ):
                    out.add((name, kind, depth_i))
        return frozenset(out)
