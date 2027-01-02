r"""全仓唯一声明式语法注册表（纯模型与零阴影构造，无循环导入）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Flag, auto
from typing import TYPE_CHECKING, NoReturn

from texlate.latex.argspec import EMPTY_SPEC, ArgRole, ArgSpecIR, compile_xparse

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "CmdEntry",
    "CmdFlags",
    "EnvEntry",
    "EnvFlags",
    "SemanticRegistry",
    "build_ctan_cmds",
    "build_ctan_envs",
    "build_registry",
    "cmd_policy",
    "env_policy",
]


class CmdFlags(Flag):
    """命令语义与消费者路由位标（全仓单源）。"""

    NONE = 0
    CHUNK_ARG = auto()
    PROTECT_BLOCK = auto()
    CITE = auto()
    REF = auto()
    PROTECT = auto()
    PROTECT_ZERO = auto()
    TRANSPARENT = auto()
    HEAD_SPEC = auto()
    BOUNDARY = auto()
    INLINE_LITERAL = auto()
    FONT_SWITCH = auto()
    DEF = auto()
    INPUT = auto()
    INPUT_SCAN = auto()
    BOX_TAIL = auto()
    PAIR_BLOCK = auto()
    PRIMITIVE = auto()
    EAGER_PRIM = auto()
    MATH = auto()
    VERBATIM = auto()
    LITERAL = auto()
    SOUL = auto()
    MOVING_CTX = auto()
    SKIP_MARK_CTX = auto()
    NONTEXT_MARK = auto()
    NO_SPEC_TRANS = auto()
    SLOT_BROADCAST = auto()
    SLOT_AUDIT = auto()
    SLOT_KEYLIST = auto()
    SLOT_PRIM_GAP = auto()
    SLOT_TCB_DEF = auto()
    SLOT_ADDPLOT = auto()


class EnvFlags(Flag):
    """环境语义与消费者路由位标（全仓单源）。"""

    NONE = 0
    MATH = auto()
    DISPLAY_MATH = auto()
    INNER_DMATH_MARK = auto()
    OPAQUE_BODY = auto()
    PROTECTED = auto()
    MANDATORY_ARG = auto()
    ARG_TRANSPARENT = auto()
    ALIGN = auto()
    FLOAT_P = auto()
    WRAP_FLOAT = auto()
    COLSPEC = auto()
    COLSPEC_HOLDER = auto()
    TCB_OPT = auto()
    TEXT_BODY = auto()
    VERB_BODY = auto()
    SLOT_AUDIT = auto()


@dataclass(frozen=True, slots=True)
class CmdEntry:
    """单个命令的统一声明项（无冗余 ``policy``/``package``/``ph_type``）。"""

    name: str
    flags: CmdFlags = CmdFlags.NONE
    spec: ArgSpecIR = EMPTY_SPEC
    slot_kind: str = ""
    chunk_arg_idx: int | None = None
    pair_end: str = ""
    tail_kind: str = ""

    @property
    def policy(self) -> str:
        """由 ``flags`` 与 ``spec`` 派生的兼容策略名。"""
        return cmd_policy(self)


@dataclass(frozen=True, slots=True)
class EnvEntry:
    """单个环境的统一声明项（无冗余 ``policy``/``package``）。"""

    name: str
    flags: EnvFlags = EnvFlags.NONE
    spec: ArgSpecIR = EMPTY_SPEC
    slot_kind: str = ""

    @property
    def body_role(self) -> str:
        """由 ``flags`` 派生的环境体角色名。"""
        if EnvFlags.MATH in self.flags:
            return "math"
        if EnvFlags.VERB_BODY in self.flags or EnvFlags.OPAQUE_BODY in self.flags:
            return "verbatim"
        if EnvFlags.TEXT_BODY in self.flags:
            return "text"
        return "protect"

    @property
    def policy(self) -> str:
        """由 ``flags`` 派生的兼容策略名。"""
        return env_policy(self)


def cmd_policy(entry: CmdEntry) -> str:  # noqa: PLR0911 -- 7 态策略派生表
    """由 ``CmdFlags`` 与 ``ArgSpecIR`` 确定性派生策略标签。"""
    f = entry.flags
    if CmdFlags.LITERAL in f:
        return "literal"
    if CmdFlags.BOUNDARY in f:
        return "boundary"
    if CmdFlags.CHUNK_ARG in f or any(
        p.role in (ArgRole.TEXT, ArgRole.OPT_TEXT) for p in entry.spec
    ):
        return "chunk-arg"
    if CmdFlags.VERBATIM in f or any(p.role is ArgRole.VERBATIM for p in entry.spec):
        return "verbatim"
    if CmdFlags.TRANSPARENT in f and not entry.spec:
        return "transparent"
    if CmdFlags.PROTECT not in f and any(
        p.role in (ArgRole.KEY, ArgRole.COLSPEC) for p in entry.spec
    ):
        return "key"
    return "protect"


def env_policy(entry: EnvEntry) -> str:
    """由 ``EnvFlags`` 确定性派生环境策略标签。"""
    return "text" if EnvFlags.TEXT_BODY in entry.flags else "protect"


_FALLBACK_FLAGS = (
    CmdFlags.LITERAL
    | CmdFlags.TRANSPARENT
    | CmdFlags.BOUNDARY
    | CmdFlags.PROTECT
    | CmdFlags.PROTECT_ZERO
)


@dataclass(slots=True)
class SemanticRegistry:
    """全仓唯一命令/环境语义注册表。"""

    commands: Mapping[str, CmdEntry]
    envs: Mapping[str, EnvEntry]
    _cmds_ci: dict[str, CmdEntry] = field(default_factory=dict, init=False, repr=False)
    _cmd_flag_cache: dict[CmdFlags, frozenset[str]] = field(
        default_factory=dict, init=False, repr=False
    )
    _env_flag_cache: dict[EnvFlags, frozenset[str]] = field(
        default_factory=dict, init=False, repr=False
    )
    _slot_specs_cache: dict[str, tuple[CmdEntry, tuple[int, ...]]] | None = field(
        default=None, init=False, repr=False
    )

    def __post_init__(self) -> None:  # noqa: D105
        ci: dict[str, CmdEntry] = {}
        for name, entry in self.commands.items():
            ci.setdefault(name.lower(), entry)
        self._cmds_ci = ci

    def lookup_cmd(self, name: str) -> CmdEntry | None:
        """按精确名称查命令条目。"""
        return self.commands.get(name)

    def lookup_cmd_ci(self, name: str) -> CmdEntry | None:
        """先精确再大小写不敏感查命令条目。"""
        return self.commands.get(name) or self._cmds_ci.get(name.lower())

    def fallback_cmd(self, name: str) -> CmdEntry | None:
        """分段器未知 cs 正交白名单查表（仅收有签名或显式策略位标的命令）。"""
        entry = self.commands.get(name)
        if entry is None:
            return None
        if entry.spec or (entry.flags & _FALLBACK_FLAGS):
            return entry
        return None

    def lookup_env(self, name: str) -> EnvEntry | None:
        """按精确名称查环境条目。"""
        return self.envs.get(name)

    def cmds_with(self, flag: CmdFlags) -> frozenset[str]:
        """返回携带指定全部 ``CmdFlags`` 位标的命令名集合。"""
        hit = self._cmd_flag_cache.get(flag)
        if hit is None:
            hit = frozenset(
                n for n, e in self.commands.items() if (e.flags & flag) == flag
            )
            self._cmd_flag_cache[flag] = hit
        return hit

    def envs_with(self, flag: EnvFlags) -> frozenset[str]:
        """返回携带指定全部 ``EnvFlags`` 位标的环境名集合。"""
        hit = self._env_flag_cache.get(flag)
        if hit is None:
            hit = frozenset(n for n, e in self.envs.items() if (e.flags & flag) == flag)
            self._env_flag_cache[flag] = hit
        return hit

    def slot_specs(self) -> Mapping[str, tuple[CmdEntry, tuple[int, ...]]]:
        """返回全部含机位槽或特殊扫描位标的命令规格索引。"""
        if self._slot_specs_cache is None:
            special = (
                CmdFlags.SLOT_PRIM_GAP | CmdFlags.SLOT_TCB_DEF | CmdFlags.SLOT_ADDPLOT
            )
            self._slot_specs_cache = {
                n: (e, e.spec.slot_indices)
                for n, e in self.commands.items()
                if e.spec.slot_indices or (e.flags & special)
            }
        return self._slot_specs_cache


def _shadow_fail(kind: str, name: str) -> NoReturn:
    msg = f"{kind}: {name!r}"
    raise ValueError(msg)


def _body_role_flags(body_role: str) -> EnvFlags:
    if body_role == "math":
        return EnvFlags.MATH
    if body_role == "verbatim":
        return EnvFlags.OPAQUE_BODY | EnvFlags.VERB_BODY
    if body_role == "text":
        return EnvFlags.TEXT_BODY
    return EnvFlags.NONE


def _put_unique[T](
    out: dict[str, T], builtins: Mapping[str, T], name: str, entry: T, kind: str
) -> None:
    if name in builtins:
        _shadow_fail(f"shadow {kind} vs builtin", name)
    if name in out:
        _shadow_fail(f"shadow {kind} vs {kind}", name)
    out[name] = entry


def build_ctan_cmds(
    builtins: Mapping[str, CmdEntry],
    literals: Mapping[str, frozenset[str]],
    macros: Mapping[str, str | tuple[str, tuple[str, ...]]],
    zero_protect: frozenset[str],
) -> dict[str, CmdEntry]:
    """零阴影装载 CTAN 补充命令（跨包重名与阴影一律抛 ``ValueError``）。"""
    out: dict[str, CmdEntry] = {}
    for pkg, names in literals.items():
        flags = CmdFlags.LITERAL | (
            CmdFlags.MATH if pkg == "math-literal" else CmdFlags.NONE
        )
        for name in names:
            _put_unique(
                out, builtins, name, CmdEntry(name=name, flags=flags), "cmd literal"
            )
    for name in zero_protect:
        _put_unique(
            out,
            builtins,
            name,
            CmdEntry(name=name, flags=CmdFlags.PROTECT_ZERO),
            "cmd protect",
        )
    for name, row in macros.items():
        sig, roles = (row, ()) if isinstance(row, str) else row
        spec = compile_xparse(sig, roles=roles)
        flags = (
            CmdFlags.VERBATIM
            if any(p.role is ArgRole.VERBATIM for p in spec)
            else CmdFlags.NONE
        )
        _put_unique(
            out,
            builtins,
            name,
            CmdEntry(name=name, flags=flags, spec=spec),
            "cmd macro",
        )
    return out


def build_ctan_envs(
    builtins: Mapping[str, EnvEntry],
    empty_envs: Mapping[str, frozenset[str]],
    envs: Mapping[str, str | tuple[str, str] | tuple[str, tuple[str, ...], str]],
) -> dict[str, EnvEntry]:
    """零阴影装载 CTAN 补充环境（``VERB_BODY`` 自动蕴含 ``OPAQUE_BODY``）。"""
    out: dict[str, EnvEntry] = {}
    for body_role, names in empty_envs.items():
        flags = _body_role_flags(body_role)
        for name in names:
            _put_unique(out, builtins, name, EnvEntry(name=name, flags=flags), "env")
    for name, row in envs.items():
        if isinstance(row, str):
            sig, roles, body_role = row, (), "text"
        elif len(row) == 2:  # noqa: PLR2004
            sig, roles, body_role = row[0], (), row[1]
        else:
            sig, roles, body_role = row
        _put_unique(
            out,
            builtins,
            name,
            EnvEntry(
                name=name,
                flags=_body_role_flags(body_role),
                spec=compile_xparse(sig, roles=roles),
            ),
            "env",
        )
    return out


def build_registry(  # noqa: PLR0913, PLR0917 -- 显式注入零循环导入
    builtin_cmds: Mapping[str, CmdEntry],
    builtin_envs: Mapping[str, EnvEntry],
    ctan_literals: Mapping[str, frozenset[str]],
    ctan_macros: Mapping[str, str | tuple[str, tuple[str, ...]]],
    ctan_zero_protect: frozenset[str],
    ctan_empty_envs: Mapping[str, frozenset[str]],
    ctan_envs: Mapping[str, str | tuple[str, str] | tuple[str, tuple[str, ...], str]],
) -> SemanticRegistry:
    """编译期零阴影构造全局 ``SemanticRegistry``。"""
    cmds = dict(builtin_cmds)
    cmds.update(
        build_ctan_cmds(builtin_cmds, ctan_literals, ctan_macros, ctan_zero_protect)
    )
    envs = dict(builtin_envs)
    envs.update(build_ctan_envs(builtin_envs, ctan_empty_envs, ctan_envs))
    return SemanticRegistry(commands=cmds, envs=envs)
