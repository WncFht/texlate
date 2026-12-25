r"""Clean-Slate 纯 Python 修复算子与规则表（0 YAML、0 条件 DSL）。"""

from __future__ import annotations

from texlate.compile.fixops.gates import GATE_RULES
from texlate.compile.fixops.loop import LOOP_RULES
from texlate.compile.fixops.precheck import PRECHECK_RULES
from texlate.compile.fixops.shims import (
    JOURNAL_CS_POLYFILL,
    LEGACY_JOURNAL_SHIMS,
    LegacyShim,
    legacy_journal_shim,
)
from texlate.compile.fixops.types import (
    FixActionResult,
    FixContext,
    FixOutcome,
    FixRule,
    LlmHook,
)

__all__ = [
    "GATE_RULES",
    "JOURNAL_CS_POLYFILL",
    "LEGACY_JOURNAL_SHIMS",
    "LOOP_RULES",
    "PRECHECK_RULES",
    "FixActionResult",
    "FixContext",
    "FixOutcome",
    "FixRule",
    "LegacyShim",
    "LlmHook",
    "legacy_journal_shim",
]
