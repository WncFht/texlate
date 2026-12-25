r"""译文规则校验层（静态导出，无 PEP 562 门面）。

定位：``xlat`` 校验链第一层，LLM 每返回一个 chunk 立即运行 stdlib always-on
规则检查（src↔zh 相对判定，独立于任何 LaTeX 解析器），并直连 ``xlat.pipeline``
提供缓存/升格否决网（``VETO_NETS`` / ``has_veto`` / ``apply_veto``）。
"""

from __future__ import annotations

from texlate.xlat.validate.cs import (
    FRAGILE_BS,
    FRAGILE_CHARS,
    MATH_CS,
    STRUCT_CMDS,
    _cs_names,
)
from texlate.xlat.validate.guard import _ECHO_SIGS
from texlate.xlat.validate.lex import _lex
from texlate.xlat.validate.main import (
    _CHECKERS,
    CACHE_VETO_RULES,
    pair_feedback,
    validate_pair,
)
from texlate.xlat.validate.ph import PH_ANY_LIKE_RX
from texlate.xlat.validate.report import Issue, RulesReport, Severity
from texlate.xlat.validate.struct import (
    KEY_CMD_RX,
    _brace_profile,
    _env_signature,
    _key_multiset,
    _math_profile,
)
from texlate.xlat.validate.veto import (
    VETO_NETS,
    VetoNet,
    apply_veto,
    check_veto,
    has_veto,
)

__all__ = [
    "CACHE_VETO_RULES",
    "FRAGILE_BS",
    "FRAGILE_CHARS",
    "KEY_CMD_RX",
    "MATH_CS",
    "PH_ANY_LIKE_RX",
    "STRUCT_CMDS",
    "VETO_NETS",
    "_CHECKERS",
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
    "check_veto",
    "has_veto",
    "pair_feedback",
    "validate_pair",
]
