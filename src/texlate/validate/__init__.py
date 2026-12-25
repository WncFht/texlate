"""译文校验层：rules 自写规则 always-on / logattr 编译 log 回灌（规格 docs/spec/compile.md）。

- ``rules.validate_pair``/``pair_feedback``：``_CHECKERS`` 全表 src↔zh 相对
  判定（条数不手维护——表序即执行序），stdlib 零依赖 always-on；
- ``logattr.parse_log``：编译 log 双格式错误计数 + warning 分类 + 首错定位。
"""

from texlate.validate.logattr import (
    LogError,
    LogVerdict,
    WarningSummary,
    parse_log,
    parse_log_text,
)
from texlate.validate.rules import (
    Issue,
    RulesReport,
    Severity,
    pair_feedback,
    validate_pair,
)

__all__ = [
    "Issue",
    "LogError",
    "LogVerdict",
    "RulesReport",
    "Severity",
    "WarningSummary",
    "pair_feedback",
    "parse_log",
    "parse_log_text",
    "validate_pair",
]
