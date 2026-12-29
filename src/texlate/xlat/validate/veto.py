"""译文交付否决网（``xlat.validate.veto``）。

``VETO_NETS`` 与 ``CACHE_VETO_RULES`` 一一对应：当段级缓存命中或断点续跑绕过
``validate_pair`` 时，由这些否决规则拦截异常译文（``has_veto`` 用于段级缓存
读写过滤，``apply_veto`` 用于结果账本与 ``retranslate_chunk`` 回退原文）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from texlate.xlat.validate._nets import (
    bare_cs_net,
    dangerous_cs_net,
    ph_in_cs_net,
    residual_en_net,
)
from texlate.xlat.validate.lex import _Ctx
from texlate.xlat.validate.literal import unsafe_literal
from texlate.xlat.validate.ph import _check_placeholder
from texlate.xlat.validate.report import Severity

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import Callable

    from texlate.xlat.pipeline.types import ChunkResult


def _placeholder_errors(src: str, zh: str) -> list[str]:
    """与新译共用占位符检查，合法换序等警告不影响复用。"""
    ctx = _Ctx(src, zh, [])
    _check_placeholder(ctx)
    return [i.message for i in ctx.issues if i.severity is Severity.ERROR]


@dataclass(frozen=True, slots=True)
class VetoNet[H]:
    """单条缓存/升格否决网定义。"""

    name: str
    detect: Callable[[str, str], H]
    fmt: Callable[[H], tuple[str, str]]
    mirror_rule: str


def _fmt_leftover_ph(hits: list[str]) -> tuple[str, str]:
    shown = "; ".join(hits[:8])
    return (
        f"leftover_ph:{len(hits)}",
        f"placeholder mismatch: {shown}",
    )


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
VETO_NETS: tuple[VetoNet, ...] = (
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
    ),
    VetoNet(
        name="bare_cs",
        detect=bare_cs_net,
        fmt=_fmt_bare_cs,
        mirror_rule="bare_cs",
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
    ),
    VetoNet(
        name="unsafe_literal",
        detect=unsafe_literal,
        fmt=lambda reason: ("unsafe_literal", reason),
        mirror_rule="unsafe_literal",
    ),
)


def has_veto(src: str, zh: str) -> bool:
    """``zh`` 命中任一否决网返回 ``True``（段级缓存写拒与旧毒清除共用口径）。"""
    return any(net.detect(src, zh) for net in VETO_NETS)


def check_veto(src: str, zh: str) -> tuple[str, str, str] | None:
    """按表序检查各条否决网，首条命中返回 ``(net_name, warn, reason)``，否则 ``None``。"""
    for net in VETO_NETS:
        hits = net.detect(src, zh)
        if hits:
            warn, reason = net.fmt(hits)
            return net.name, warn, reason
    return None


def apply_veto(r: ChunkResult) -> bool:
    """对 ``ok``/``partial`` 结果执行否决检查；命中即降 ``fault`` + 回退原文。

    ``attempts > 0`` 才记 ``error_kind="validate"``——缓存命中未发请求，
    不充当 auth 闸的非-auth 证据。
    """
    if r.status not in ("ok", "partial"):
        return False
    hit = check_veto(r.source, r.translation)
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
