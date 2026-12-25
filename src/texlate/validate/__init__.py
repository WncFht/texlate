"""译文校验层：rules 自写规则 always-on（编译 log 解析统一归 ``core.texlog``）。

- ``rules.validate_pair``/``pair_feedback``：``_CHECKERS`` 全表 src↔zh 相对
  判定（条数不手维护——表序即执行序），stdlib 零依赖 always-on。
"""

from texlate.validate.rules import (
    Issue,
    RulesReport,
    Severity,
    pair_feedback,
    validate_pair,
)

__all__ = [
    "Issue",
    "RulesReport",
    "Severity",
    "pair_feedback",
    "validate_pair",
]
