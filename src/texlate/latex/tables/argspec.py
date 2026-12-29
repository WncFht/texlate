r"""静态参数签名表装载与查表（不按包门控）。"""

from __future__ import annotations

from functools import cache

from texlate.latex.model import ArgspecEntry
from texlate.latex.tables.argspec_data import (
    ALSO_IN,
    ENVS,
    GUESSED_MACROS,
    LITERAL_PACKAGES,
    MACROS,
)


@cache
def argspec_tables() -> tuple[dict[str, ArgspecEntry], dict[str, ArgspecEntry]]:
    r"""懒构造并缓存 ``(macros, envs)`` 静态签名表。"""
    macros: dict[str, ArgspecEntry] = {}
    for pkg, names in LITERAL_PACKAGES.items():
        for name in names:
            macros[name] = ArgspecEntry(name=name, package=pkg, policy="literal")
    for name, (pkg, sig, roles, policy) in MACROS.items():
        macros[name] = ArgspecEntry(
            name=name,
            package=pkg,
            signature=sig,
            arg_roles=roles,
            policy=policy,
            guessed=name in GUESSED_MACROS,
            also_in=ALSO_IN.get(name, frozenset()),
        )
    envs: dict[str, ArgspecEntry] = {
        name: ArgspecEntry(
            name=name,
            package=pkg,
            signature=sig,
            arg_roles=roles,
            policy=policy,
            body_role=body_role,
        )
        for name, (pkg, sig, roles, policy, body_role) in ENVS.items()
    }
    return macros, envs


def argspec_lookup(name: str) -> ArgspecEntry | None:
    r"""按宏名查静态参数签名（不按包门控）。"""
    return argspec_tables()[0].get(name)


def argspec_lookup_env(name: str) -> ArgspecEntry | None:
    r"""按环境名查静态参数签名（不按包门控）。"""
    return argspec_tables()[1].get(name)
