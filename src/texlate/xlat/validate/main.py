"""``xlat.validate.main`` — 规则校验主入口。

汇总全量规则检查表 ``_CHECKERS``（按序执行）、缓存否决规则集
``CACHE_VETO_RULES``（与 ``xlat.validate.veto.VETO_NETS`` 对齐），并对外暴露
``validate_pair`` 与 ``pair_feedback``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from texlate.xlat.validate.cs import (
    _check_bare_cs,
    _check_dangerous_cs,
    _check_item_glue,
    _check_macro,
    _check_ph_in_cs,
)
from texlate.xlat.validate.guard import (
    _check_comment_eof,
    _check_protocol_echo,
)
from texlate.xlat.validate.lex import _Ctx
from texlate.xlat.validate.literal import _check_unsafe_literal
from texlate.xlat.validate.ph import _check_placeholder
from texlate.xlat.validate.prose import (
    _check_length,
    _check_residual_en,
    _check_same_source,
)
from texlate.xlat.validate.report import RulesReport
from texlate.xlat.validate.struct import (
    _check_brace,
    _check_env,
    _check_key,
    _check_math,
)

if TYPE_CHECKING:
    from collections.abc import Callable

#: 缓存否决级规则 ID 集合，与 ``xlat.validate.veto.VETO_NETS`` 对应：
#: 当段级缓存命中或断点续跑绕过 ``validate_pair`` 时，由这些 error 级规则
#: 拦截异常译文交付（``placeholder`` 仅检查译文净多出的占位符，缺失与锚定
#: 问题由重试阶梯处理）。
CACHE_VETO_RULES: Final = frozenset(
    {
        "placeholder",
        "ph_in_cs",
        "bare_cs",
        "residual_en",
        "dangerous_cs",
        "unsafe_literal",
    }
)


#: ``validate_pair`` 全量检查表（序即执行序）——新增/移除检查只动本表
#: 一条目，调用点迭代驱动自动并入，不再逐名点名。入参 ``_Ctx`` 携
#: 共享预处理视图，各 checker 按需取用不再重复推导。
_CHECKERS: Final[tuple[Callable[[_Ctx], None], ...]] = (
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


def validate_pair(src: str, zh: str) -> RulesReport:
    """对 ``(src_chunk, zh_chunk)`` 跑 ``_CHECKERS`` 全表检查，返回结构化 verdict。

    ``report.ok`` 为 True 即可送 cst/拼回；False 时 ``report.feedback()``
    的文本可直接进 corrector 的 ``previous_validation_error`` 字段。
    """
    rep = RulesReport(src_len=len(src), zh_len=len(zh))
    ctx = _Ctx(src, zh, rep.issues)
    for check in _CHECKERS:
        check(ctx)
    return rep


def pair_feedback(src: str, zh: str) -> str:
    """``validate_pair(src, zh).feedback()``——pipeline.validator 签名对齐版。

    多个调用分支（pipeline / server runner）曾各手写同一 RulesReport→str lambda
    适配；反馈文本语义归本层。
    """
    return validate_pair(src, zh).feedback()
