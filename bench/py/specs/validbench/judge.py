"""specs.validbench.judge — 单 case rules 判定叶 (validbench 拆分叶).

``_rules_one`` 跑产品 ``validate_pair`` → 紧凑判定行。
"""

from __future__ import annotations

import time
from pathlib import Path

from specs import _bootstrap

_bootstrap.ensure()

from texlate.xlat import validate as rules
from texlate.xlat.validate import Severity, validate_pair

REPO = Path(__file__).resolve().parents[4]


def _rules_one(cs: dict) -> dict:
    """单 case 跑 validate_pair → 紧凑判定行 (emit_case 负载)."""
    t0 = time.perf_counter_ns()
    rep = validate_pair(cs["src"], cs["zh"])
    ms = (time.perf_counter_ns() - t0) / 1e6
    return {
        "ok": rep.ok,
        "n_err": rep.n_error,
        "n_warn": rep.n_warn,
        "rules_err": sorted(
            {i.rule for i in rep.issues if i.severity is Severity.ERROR}
        ),
        "rules_warn": sorted(
            {i.rule for i in rep.issues if i.severity is Severity.WARN}
        ),
        "suggest": sum(1 for i in rep.issues if i.expected and i.found),
        "ms": round(ms, 4),
    }


def _expect_names(src: str) -> list[str]:
    """src 内 [[TYPE_n]] → expect 契约名 (剥括号)."""
    return [m[2:-2] for m in rules.PH_ANY_LIKE_RX.findall(src)]
