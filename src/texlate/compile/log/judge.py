r"""基于 ``CompRes.parsed_log`` 的编译终态裁决。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from texlate.compile.contracts import CompRes, driver_fatal_of
from texlate.compile.log.taxonomy import (
    DIRTY_FIRST_CATEGORIES,
    classify_head,
    classify_parsed_log,
)
from texlate.compile.log.texlog import (
    ParsedLog,
    WarningKind,
    is_runaway_output,
    parse_comp_log,
    parse_log_text,
)
from texlate.compile.project.slot_audit import machine_slot_audit
from texlate.core.sandbox import find_tool, run_process
from texlate.core.text import CJK_RX

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "CJK_MIN_CHARS",
    "CLEAN_ERR_MAX",
    "DEAD_GLYPH_MIN",
    "DIRTY_FIRST_CATEGORIES",
    "Verdict",
    "judge",
    "judge_compile",
    "log_died_mid_doc",
    "pdf_text_stats",
]

CLEAN_ERR_MAX: Final = 3
CJK_MIN_CHARS: Final = 20
DEAD_GLYPH_MIN: Final = 20

# 对外 verdict 理由串契约（bench/py/verbs/triage.py 等消费）
_MISSCHAR_REASON: Final = "missing_character"
_MISSCHAR_ENGINE_NAME: Final = "missing_chars"
_MISSCHAR_NULLFONT_NOTE: Final = "missing_character_nullfont"
_MISSCHAR_SWEEP_NOTE: Final = "missing_character_sweep"

_DIED_MID_DOC_RX: Final = re.compile(
    r"Emergency stop|cannot \\read|Fatal error|job aborted|makes \d+ errors"
)


@dataclass
class Verdict:
    """``judge_compile`` 产物：终态 + 判据明细（落盘可审计）。"""

    status: str  # "clean" | "partial" | "fail"
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    n_errors: int = 0
    category: str | None = None
    payload: str | None = None
    error_cats: dict[str, int] = field(default_factory=dict)
    error_pay: dict[str, str] = field(default_factory=dict)
    cjk_chars: int = -1
    dead_chars: int = -1
    missing_chars: int = 0
    warnings_hit: list[str] = field(default_factory=list)


def pdf_text_stats(pdf: Path, *, timeout: float = 60.0) -> tuple[int, int] | None:
    """``pdftotext`` 一趟抽取 ``(CJK 字符数, U+FFFD 死字形数)``；缺席/失败 → ``None``。"""
    tool = find_tool("pdftotext")
    if tool is None or not pdf.is_file():
        return None
    rc, out, _, to = run_process(
        [tool, "-enc", "UTF-8", str(pdf), "-"],
        cwd=pdf.parent,
        env={},
        timeout=timeout,
        merge_stderr=False,
    )
    if to or rc != 0:
        return None
    return len(CJK_RX.findall(out)), out.count("\ufffd")


def log_died_mid_doc(full_log: str) -> str | None:
    """Log 全文查致命中止标记 → 命中词素或 ``None``。"""
    m = _DIED_MID_DOC_RX.search(full_log)
    return m.group(0) if m else None


def _signal_attribution(res: CompRes) -> int | None:
    if res.killed_signal is not None:
        return res.killed_signal
    if res.rc is not None and res.rc < 0:
        return -res.rc
    return None


def _error_composition(
    v: Verdict,
    pl: ParsedLog,
    first_cat: str | None,
    first_pay: str | None,
) -> None:
    if not pl.errors:
        return
    cats: dict[str, int] = {}
    pays: dict[str, str] = {}
    for i, rec in enumerate(pl.errors):
        if i == 0:
            cat, pay = first_cat, first_pay
        else:
            cat, pay = classify_head(rec.head, rec.ctx_text) or ("other", None)
        if not cat or cat == "clean":
            cat = "other"
        cats[cat] = cats.get(cat, 0) + 1
        if pay and cat not in pays:
            pays[cat] = str(pay)
    v.error_cats = cats
    v.error_pay = pays


def _timeout_verdict(v: Verdict, res: CompRes, pl: ParsedLog) -> Verdict:
    v.reasons.append("timeout")
    sentry_reason = res.sentry_reason
    if sentry_reason is None and isinstance(res.timed_out, str):
        sentry_reason = res.timed_out
    if sentry_reason is not None:
        v.notes.append(f"sentry:{sentry_reason}")
        v.category = "runaway_output"
        if pl.errors:
            fcat, fpay = classify_parsed_log(pl, timed_out=False)
            _error_composition(v, pl, fcat, fpay)
        return v
    cat, _pay = classify_parsed_log(pl, timed_out=True)
    if cat == "timeout" and (pl.runaway_output or is_runaway_output(res.stdout_tail)):
        cat = "runaway_output"
    v.category = cat
    return v


def _cjk_render_check(v: Verdict, res: CompRes, *, net_missing: int) -> None:
    st = pdf_text_stats(res.pdf) if res.pdf else None
    cjk = -1 if st is None else st[0]
    dead = -1 if st is None else st[1]
    v.cjk_chars = cjk
    if dead >= 0:
        v.dead_chars = dead
        if dead >= DEAD_GLYPH_MIN:
            v.reasons.append(f"dead_glyphs:ufffd×{dead}")
    if cjk == 0:
        v.reasons.append("cjk_chars=0")
    elif 0 < cjk < CJK_MIN_CHARS:
        v.reasons.append(f"cjk_chars<{CJK_MIN_CHARS} ({cjk})")
    elif cjk < 0:
        if net_missing > 0:
            v.reasons.append("cjk_unverified+missing_chars")
        else:
            v.notes.append("cjk_unverified(pdftotext absent)")


def _apply_log_probes(  # noqa: PLR0913 -- 终审日志探针显式参数
    v: Verdict,
    res: CompRes,
    pl: ParsedLog,
    *,
    expect_cjk: bool,
    baseline_missing_chars: int = 0,
    audit_slots: bool = True,
) -> int:
    ws = pl.warnings
    v.missing_chars = ws.misschar_gate
    net_missing = max(0, ws.misschar_gate - max(0, baseline_missing_chars))
    if ws.misschar_nullfont:
        v.notes.append(f"{_MISSCHAR_NULLFONT_NOTE}×{ws.misschar_nullfont}")
    if ws.misschar_sweep:
        v.notes.append(f"{_MISSCHAR_SWEEP_NOTE}×{ws.misschar_sweep}")
    if expect_cjk and net_missing > 0:
        v.reasons.append(f"{_MISSCHAR_REASON}×{net_missing}")
    elif expect_cjk and ws.misschar_gate > 0 and baseline_missing_chars > 0:
        v.notes.append(
            f"baseline_missing_chars_exempt:{ws.misschar_gate}<={baseline_missing_chars}"
        )
    if WarningKind.THM_RESTATE in ws.kinds:
        v.notes.append(WarningKind.THM_RESTATE.value)
    if audit_slots and res.workdir is not None:
        v.notes.extend(machine_slot_audit(res.workdir))
    if res.has_pdf and pl.died_mid_doc is not None:
        v.reasons.append("died_mid_doc")
        v.notes.append(f"died:{pl.died_mid_doc}")
    return net_missing


def judge_compile(  # noqa: C901, PLR0912, PLR0913 -- 判定分支顺序直铺
    res: CompRes,
    *,
    expect_cjk: bool = False,
    log_text: str = "",
    baseline_pdf_bytes: int | None = None,
    baseline_missing_chars: int = 0,
    audit_slots: bool = True,
) -> Verdict:
    """``CompRes`` → 唯一终态裁决 ``Verdict``（零二次日志解析）。"""
    if log_text and not isinstance(res.parsed_log, ParsedLog):
        pl = parse_log_text(log_text, project_root=res.workdir)
    else:
        pl = parse_comp_log(res)

    net_missing = max(0, pl.warnings.misschar_gate - max(0, baseline_missing_chars))
    exempt_misschar = baseline_missing_chars > 0 and net_missing == 0
    v = Verdict(status="fail", n_errors=pl.n_errors)
    v.warnings_hit = [
        hit
        for hit in pl.warnings.engine_hits
        if not (exempt_misschar and hit in {_MISSCHAR_REASON, _MISSCHAR_ENGINE_NAME})
    ]
    if res.timed_out:
        return _timeout_verdict(v, res, pl)

    sig = _signal_attribution(res)
    if sig is not None:
        v.notes.append(f"engine_killed:SIG{sig}")
        v.reasons.append(f"killed_by_signal:{sig}")

    fatal = driver_fatal_of(res)
    if fatal is not None:
        v.reasons.append(f"driver_fatal:{fatal}")

    if not res.has_pdf:
        v.reasons.append("no_pdf")
        cat, pay = classify_parsed_log(pl, timed_out=False)
        v.category, v.payload = ("other", None) if cat == "clean" else (cat, pay)
        if fatal is not None and v.category in (None, "other"):
            v.category = "driver_fatal"
        _error_composition(v, pl, v.category, v.payload)
        return v

    cat, pay = classify_parsed_log(pl, timed_out=False)
    v.category, v.payload = cat, pay
    if fatal is not None and cat in (None, "clean", "other"):
        v.category = "driver_fatal"
    _error_composition(v, pl, cat, pay)

    if pl.n_errors > CLEAN_ERR_MAX:
        v.reasons.append(f"errors>{CLEAN_ERR_MAX} ({pl.n_errors})")
    if res.log_truncated:
        v.reasons.append("log_truncated")
    if baseline_pdf_bytes and res.pdf_bytes < baseline_pdf_bytes * 0.5:
        v.reasons.append(f"content_regressed:{res.pdf_bytes / baseline_pdf_bytes:.3f}")
    if cat in DIRTY_FIRST_CATEGORIES:
        v.reasons.append(f"first_error={cat}:{pay}")
    v.reasons.extend(f"warn:{hit}" for hit in v.warnings_hit)
    v.notes.extend(f"sys_warn:{hit}" for hit in pl.warnings.sys_hits)

    net_missing = _apply_log_probes(
        v,
        res,
        pl,
        expect_cjk=expect_cjk,
        baseline_missing_chars=baseline_missing_chars,
        audit_slots=audit_slots,
    )

    if expect_cjk:
        _cjk_render_check(v, res, net_missing=net_missing)
        if v.cjk_chars == 0:
            v.notes.append("tofu_veto")
            v.status = "fail"
            return v

    v.status = "clean" if not v.reasons else "partial"
    return v


judge = judge_compile
