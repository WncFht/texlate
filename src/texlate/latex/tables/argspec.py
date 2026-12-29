r"""``latex.tables.argspec`` — 静态参数签名表装载与查表。

``argspec_tables`` 懒构造 + 进程级缓存 → ``(macros, envs)`` 两张
``name → ArgspecEntry`` 表；``argspec_lookup``/``argspec_lookup_env``
宏/env 两路查表——均不按包门控。
"""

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
    r"""静态签名表 → ``(macros, envs)`` 两张 ``name → ArgspecEntry`` 表。

    懒构造 + 进程级缓存。``LITERAL_PACKAGES`` 物化为无签名
    ``policy="literal"`` 条目；``GUESSED_MACROS`` 标 ``guessed=True``
    （族规则推断签名，审计可回滚）；``ALSO_IN`` 收跨包重名登记。

    包门已退役：工程按 ``\\input`` 拆开后体文件查不到导言区包名，两侧查表
    均不按包过滤。
    """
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
    r"""未知控制序列查表——不按包门控（``argspec_lookup_env`` 同规）。

    用户 ``\\newcommand``/``\\def`` 撞名由调用方先短路：主流
    ``_handle_unknown_cs`` 仅 ``m is None`` 才查表（``_resolve_macro``
    命中 gullet 宏表即跳过；可展开用户宏 gullet 先行吃掉到不了分段
    器），cite/ref 词族按名先行、签名只决定保护参目。不吃签名会把
    key 参漏成散文送译（如 ``\\crefrange{a}{b}`` 第二参），导致 cleveref
    ``\\cref@resetstack`` 递归炸栈。``text``/``opt-text`` 角色参退回主流不受影响；
    最坏形态 = 未加载包同名 cs 按签名多吞若干组（有界少译，无腐蚀
    面）。
    """
    return argspec_tables()[0].get(name)


def argspec_lookup_env(name: str) -> ArgspecEntry | None:
    r"""``argspec_lookup`` 的环境侧同名物（``\\begin{X}`` 的 X）——不按包门控。

    ``\\begin{X}`` 出现本身即工程已供 X 的证据（X 无内核/恒激活族
    提供方；用户 ``\\newenvironment`` 撞名由调用方 ``_argspec_env``
    的 ``reg`` 先短路，到不了此层）。不吃签名会把 env-name/key 参
    漏成散文送译——例如 ``\\begin{restatable}{theorem}{main}`` 的前两参
    被译会导致 cleveref ``\\cref@resetstack`` 递归炸栈。``text``/``opt-text``
    角色参退回主流不受影响；
    最坏形态 = 未定义/撞名 env 按签名多吞若干组（有界少译，无腐蚀
    面）。
    """
    return argspec_tables()[1].get(name)
