r"""译文规则校验层（``texlate.llm.validate``）：单表 ``RULES`` 注册 + 否决网。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.llm.validate.base import (
    Issue,
    RulesReport,
    Severity,
    _Ctx,
    _lex,
    est_tokens,
    prose_text,
)
from texlate.llm.validate.prose import (
    _check_comment_eof,
    _check_length,
    _check_protocol_echo,
    _check_residual_en,
    _check_same_source,
    ident_list_run,
    keep_verbatim_run,
    name_list_prose,
    residual_en_net,
)
from texlate.llm.validate.tables import (
    _ECHO_SIGS,
    CS_OR_SYM_RX,
    DANGEROUS_CS,
    ECHO_SIGS,
    FRAGILE_BS,
    FRAGILE_CHARS,
    MATH_CS,
    PH_ANY_LIKE_RX,
    PH_FUZZY_RX,
    RESID_EN_MIN_LATIN,
    RESID_EN_MIN_WORDS,
    RESID_EN_WORD_RX,
    STRUCT_CMDS,
    lev_capped,
)
from texlate.llm.validate.tex import (
    KEY_CMD_RX,
    _brace_profile,
    _check_bare_cs,
    _check_brace,
    _check_dangerous_cs,
    _check_env,
    _check_item_glue,
    _check_key,
    _check_macro,
    _check_math,
    _check_ph_in_cs,
    _check_placeholder,
    _check_unsafe_literal,
    _cs_names,
    _env_signature,
    _key_multiset,
    _math_profile,
    bare_cs_net,
    dangerous_cs_net,
    ph_in_cs_net,
    unsafe_literal,
)

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import Callable

    from texlate.llm.types import ChunkResult


@dataclass(frozen=True, slots=True)
class VetoNet[H]:
    """单条缓存/升格否决网定义。"""

    name: str
    detect: Callable[[str, str], H]
    fmt: Callable[[H], tuple[str, str]]
    mirror_rule: str
    tex_only: bool = False


def _placeholder_errors(src: str, zh: str) -> list[str]:
    ctx = _Ctx(src, zh, [])
    _check_placeholder(ctx)
    return [i.message for i in ctx.issues if i.severity is Severity.ERROR]


def _fmt_leftover_ph(hits: list[str]) -> tuple[str, str]:
    shown = "; ".join(hits[:8])
    return f"leftover_ph:{len(hits)}", f"placeholder mismatch: {shown}"


def _fmt_cs_bomb(name: str, verb: str, hits: Counter[str]) -> tuple[str, str]:
    n = sum(hits.values())
    shown = ", ".join(sorted(hits)[:8])
    return f"{name}:{n}", f"{verb} x{n}: {shown}"


def _fmt_ph_in_cs(hits: Counter[str]) -> tuple[str, str]:
    return _fmt_cs_bomb("ph_in_cs", "placeholder fused into cs name", hits)


def _fmt_bare_cs(hits: Counter[str]) -> tuple[str, str]:
    return _fmt_cs_bomb("bare_cs", "bare cs injected", hits)


def _fmt_residual_en(hits: list[str]) -> tuple[str, str]:
    shown = ", ".join(run[:40] for run in hits[:3])
    return (
        f"residual_en:{len(hits)}",
        f"untranslated english run(s) in zh x{len(hits)}: {shown}",
    )


def _fmt_dangerous_cs(hits: Counter[str]) -> tuple[str, str]:
    return _fmt_cs_bomb("dangerous_cs", "dangerous cs injected", hits)


#: 唯一枚举面：各条升格/缓存否决网（成员 ``mirror_rule`` ≡ ``CACHE_VETO_RULES``）。
VETO_NETS: Final[tuple[VetoNet, ...]] = (
    VetoNet(
        name="leftover_ph",
        detect=_placeholder_errors,
        fmt=_fmt_leftover_ph,
        mirror_rule="placeholder",
    ),
    VetoNet(
        name="ph_in_cs",
        detect=ph_in_cs_net,
        fmt=_fmt_ph_in_cs,
        mirror_rule="ph_in_cs",
        tex_only=True,
    ),
    VetoNet(
        name="bare_cs",
        detect=bare_cs_net,
        fmt=_fmt_bare_cs,
        mirror_rule="bare_cs",
        tex_only=True,
    ),
    VetoNet(
        name="residual_en",
        detect=residual_en_net,
        fmt=_fmt_residual_en,
        mirror_rule="residual_en",
    ),
    VetoNet(
        name="dangerous_cs",
        detect=dangerous_cs_net,
        fmt=_fmt_dangerous_cs,
        mirror_rule="dangerous_cs",
        tex_only=True,
    ),
    VetoNet(
        name="unsafe_literal",
        detect=unsafe_literal,
        fmt=lambda reason: ("unsafe_literal", reason),
        mirror_rule="unsafe_literal",
        tex_only=True,
    ),
)

PROSE_VETO_NETS: Final[tuple[VetoNet, ...]] = tuple(
    n for n in VETO_NETS if not n.tex_only
)
CACHE_VETO_RULES: Final = frozenset(n.mirror_rule for n in VETO_NETS)

#: ``validate_pair`` 全量规则注册表（序即执行序）。
RULES: Final[tuple[Callable[[_Ctx], None], ...]] = (
    _check_placeholder,
    _check_brace,
    _check_env,
    _check_key,
    _check_math,
    _check_same_source,
    _check_length,
    _check_residual_en,
    _check_macro,
    _check_item_glue,
    _check_ph_in_cs,
    _check_bare_cs,
    _check_dangerous_cs,
    _check_protocol_echo,
    _check_comment_eof,
    _check_unsafe_literal,
)
PROSE_RULES: Final[tuple[Callable[[_Ctx], None], ...]] = (
    _check_placeholder,
    _check_same_source,
    _check_length,
    _check_residual_en,
    _check_protocol_echo,
)


def veto_nets_for(domain: str = "latex") -> tuple[VetoNet, ...]:
    """按翻译域返回启用的否决网（``prose`` 跳过 TeX 专属词法网）。"""
    return PROSE_VETO_NETS if domain == "prose" else VETO_NETS


def validate_pair(src: str, zh: str, *, domain: str = "latex") -> RulesReport:
    """对 ``(src_chunk, zh_chunk)`` 跑对应域规则检查，返回结构化 verdict。"""
    rep = RulesReport(src_len=len(src), zh_len=len(zh))
    ctx = _Ctx(src, zh, rep.issues)
    rules = PROSE_RULES if domain == "prose" else RULES
    for check in rules:
        check(ctx)
    return rep


def pair_feedback(src: str, zh: str, *, domain: str = "latex") -> str:
    """``validate_pair(src, zh, domain=domain).feedback()`` 的便捷入口。"""
    return validate_pair(src, zh, domain=domain).feedback()


def has_veto(src: str, zh: str, *, domain: str = "latex") -> bool:
    """``zh`` 命中对应域任一否决网返回 ``True``（段级缓存写拒与旧毒清除共用口径）。"""
    return any(net.detect(src, zh) for net in veto_nets_for(domain))


def check_veto(
    src: str, zh: str, *, domain: str = "latex"
) -> tuple[str, str, str] | None:
    """按表序检查对应域否决网，首条命中返回 ``(net_name, warn, reason)``，否则 ``None``。"""
    for net in veto_nets_for(domain):
        hits = net.detect(src, zh)
        if hits:
            warn, reason = net.fmt(hits)
            return net.name, warn, reason
    return None


def apply_veto(r: ChunkResult, *, domain: str = "latex") -> bool:
    """对 ``ok``/``partial`` 结果执行否决检查；命中即降 ``fault`` + 回退原文。"""
    if r.status not in ("ok", "partial"):
        return False
    hit = check_veto(r.source, r.translation, domain=domain)
    if hit is None:
        return False
    _name, warn, reason = hit
    r.warnings.append(warn)
    r.status = "fault"
    r.translation = r.source
    r.skip_reason = reason
    if r.attempts > 0:
        r.error_kind = r.error_kind or "validate"
    return True


__all__ = [
    "CACHE_VETO_RULES",
    "CS_OR_SYM_RX",
    "DANGEROUS_CS",
    "ECHO_SIGS",
    "FRAGILE_BS",
    "FRAGILE_CHARS",
    "KEY_CMD_RX",
    "MATH_CS",
    "PH_ANY_LIKE_RX",
    "PH_FUZZY_RX",
    "PROSE_RULES",
    "PROSE_VETO_NETS",
    "RESID_EN_MIN_LATIN",
    "RESID_EN_MIN_WORDS",
    "RESID_EN_WORD_RX",
    "RULES",
    "STRUCT_CMDS",
    "VETO_NETS",
    "_ECHO_SIGS",
    "Issue",
    "RulesReport",
    "Severity",
    "VetoNet",
    "_brace_profile",
    "_cs_names",
    "_env_signature",
    "_key_multiset",
    "_lex",
    "_math_profile",
    "apply_veto",
    "bare_cs_net",
    "check_veto",
    "dangerous_cs_net",
    "est_tokens",
    "has_veto",
    "ident_list_run",
    "keep_verbatim_run",
    "lev_capped",
    "name_list_prose",
    "pair_feedback",
    "ph_in_cs_net",
    "prose_text",
    "residual_en_net",
    "validate_pair",
    "veto_nets_for",
]
