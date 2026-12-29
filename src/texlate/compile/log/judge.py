r"""唯一编译结果裁决内核（``compile/log/judge.py``）。

直接消费 ``CompRes.parsed_log``（由 ``compile.log.texlog.parse_comp_log`` 单遍产出），
彻底消除二次日志重扫与 ``cjkmap`` 耦合：

    clean = ① 有非空 PDF ∧ 无超时/信号杀/驱动 fatal
          ∧ ② ``n_errors <= CLEAN_ERR_MAX`` 且首错非 ``DIRTY_FIRST_CATEGORIES``
          ∧ ③ 无工程源红线警告（``warnings.engine_hits``）与净缺字（``misschar_gate``）
          ∧ ④ 中文渲染验收通过（``expect_cjk=True`` 时经 ``pdftotext`` 验 CJK 与 U+FFFD）
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, cast

from texlate.compile.engine.base import CompRes, driver_fatal_of
from texlate.compile.log.taxonomy import (
    DIRTY_FIRST_CATEGORIES,
    classify_head,
    classify_parsed_log,
)
from texlate.compile.log.texlog import (
    REDLINES_BY_ID,
    LayerSpec,
    ParsedLog,
    is_runaway_output,
    log_text_of,
    name_pattern,
    parse_comp_log,
)
from texlate.compile.project.mainfile import _MAIN_TEX_SUFFIXES
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.sandbox import find_tool, run_process
from texlate.core.texscan import CITE_FAMILY_RE, CMD_BOUNDARY, live_tex
from texlate.core.text import CJK_RX

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = [
    "CJK_MIN_CHARS",
    "CLEAN_ERR_MAX",
    "DEAD_GLYPH_MIN",
    "DIRTY_FIRST_CATEGORIES",
    "Verdict",
    "count_missing_chars",
    "judge",
    "judge_compile",
    "log_died_mid_doc",
    "machine_slot_audit",
    "paired_slot_diff",
    "pdf_text_stats",
]

CLEAN_ERR_MAX: Final = 3
CJK_MIN_CHARS: Final = 20
DEAD_GLYPH_MIN: Final = 20

_MISSCHAR_GATE: Final = name_pattern(REDLINES_BY_ID["missing_char"].judge)
_MISSCHAR_ENGINE_NAME: Final = name_pattern(REDLINES_BY_ID["missing_char"].engine)[0]
_MISSCHAR_NULLFONT: Final = name_pattern(REDLINES_BY_ID["missing_char_nullfont"].judge)
_MISSCHAR_SWEEP: Final = cast(
    "LayerSpec", REDLINES_BY_ID["missing_char_sweep"].judge
).name
_THM_RESTATE: Final = name_pattern(REDLINES_BY_ID["restatable_loss"].judge)
_THM_RESTATE_RX: Final = re.compile(_THM_RESTATE[1])

_DIED_MID_DOC_RX: Final = re.compile(
    r"Emergency stop|cannot \\read|Fatal error|job aborted|makes \d+ errors"
)
_RESTATABLE_HDR_RX: Final = re.compile(
    r"\\begin\s*\{restatable\*?\}\s*(?:\[[^\]]*\])?\s*"
    r"\{([^{}]*)\}(?:\s*\{([^{}]*)\})?"
)
_HDR_NONASCII_RX: Final = re.compile(r"[^\x00-\x7f]")
_MACHINE_SLOT_RXS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("env", re.compile(r"\\(?:begin|end)\s*\{([^{}\n]*)\}")),
    ("restatable", _RESTATABLE_HDR_RX),
    (
        "ref",
        re.compile(r"\\(?:label|ref|eqref|pageref|autoref)\*?\s*\{([^{}\n]*)\}"),
    ),
    (
        "bib",
        re.compile(
            r"\\(?:bibliography|addbibresource)\s*"
            r"(?:\[[^\]\n]*\]\s*)?\{([^{}\n]*)\}"
        ),
    ),
    (
        "csname",
        re.compile(r"\\csname" + CMD_BOUNDARY + r"\s*(.*?)\\endcsname", re.DOTALL),
    ),
    (
        "path",
        re.compile(
            r"\\(?:include|includegraphics)\*?\s*"
            r"(?:\[[^\]\n]*\]\s*)*\{([^{}\n]*)\}"
        ),
    ),
    (
        "input",
        re.compile(
            r"\\input"
            + CMD_BOUNDARY
            + r"\s*(?:\{([^{}\n]*)\}|\"([^\"\n]*)\"|([^\s{}%\\]+))"
        ),
    ),
)
_MACHINE_SLOT_MAX: Final = 20
_SLOT_KEYLIST_KINDS: Final = frozenset({"cite", "bib"})
_AUDIT_SLOT_RXS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    *_MACHINE_SLOT_RXS,
    ("cite", CITE_FAMILY_RE),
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


def count_missing_chars(log_text: str) -> int:
    """通过单遍 ``parse_log_text`` 计算净缺字数（已扣 nullfont 与 C0 扫掠）。"""
    from texlate.compile.log.texlog import parse_log_text  # noqa: PLC0415

    return parse_log_text(log_text).warnings.misschar_gate


def log_died_mid_doc(full_log: str) -> str | None:
    """Log 全文查致命中止标记 → 命中词素或 ``None``。"""
    m = _DIED_MID_DOC_RX.search(full_log)
    return m.group(0) if m else None


def _iter_slot_groups(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> Iterator[tuple[str, re.Match[str], int]]:
    view = live_tex(src)
    for kind, rx in rxs:
        for m in rx.finditer(view):
            for i, g in enumerate(m.groups(), start=1):
                if g is not None:
                    yield kind, m, i


def _slot_scan(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    seen: re.Match[str] | None = None
    for kind, m, i in _iter_slot_groups(src, rxs):
        if m is not seen and _HDR_NONASCII_RX.search(m.group(i)):
            hits.append((kind, src[m.start(i) : m.end(i)]))
            seen = m
    return hits


def machine_slot_audit(workdir: Path) -> list[str]:
    """审计工作树 ``.tex/.ltx`` 中机位实参非 ASCII 污染 → note 列表。"""
    hits: list[str] = []
    for tex in sorted(iter_project_files(workdir, _MAIN_TEX_SUFFIXES)):
        src = read_tex_safe(tex)
        if src is None:
            continue
        hits.extend(
            f"machine_slot_nonascii:{kind}:{tex.name}:{arg!r}"
            for kind, arg in _slot_scan(src, _AUDIT_SLOT_RXS)
        )
        if len(hits) >= _MACHINE_SLOT_MAX:
            break
    notes = hits[:_MACHINE_SLOT_MAX]
    if len(hits) > _MACHINE_SLOT_MAX:
        notes.append(f"machine_slot_nonascii:capped@{_MACHINE_SLOT_MAX}")
    return notes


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
    if cat == "timeout" and (
        is_runaway_output(pl.raw_text) or is_runaway_output(res.stdout_tail)
    ):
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


def _apply_log_probes(
    v: Verdict,
    res: CompRes,
    pl: ParsedLog,
    *,
    expect_cjk: bool,
    baseline_missing_chars: int = 0,
) -> int:
    ws = pl.warnings
    v.missing_chars = ws.misschar_gate
    net_missing = max(0, ws.misschar_gate - max(0, baseline_missing_chars))
    if ws.misschar_nullfont:
        v.notes.append(f"{_MISSCHAR_NULLFONT[0]}×{ws.misschar_nullfont}")
    if ws.misschar_sweep:
        v.notes.append(f"{_MISSCHAR_SWEEP}×{ws.misschar_sweep}")
    if expect_cjk and net_missing > 0:
        v.reasons.append(f"{_MISSCHAR_GATE[0]}×{net_missing}")
    elif expect_cjk and ws.misschar_gate > 0 and baseline_missing_chars > 0:
        v.notes.append(
            f"baseline_missing_chars_exempt:{ws.misschar_gate}<={baseline_missing_chars}"
        )
    full_log = pl.raw_text or log_text_of(res)
    if _THM_RESTATE_RX.search(full_log):
        v.notes.append(_THM_RESTATE[0])
    if res.workdir is not None:
        v.notes.extend(machine_slot_audit(res.workdir))
    if res.has_pdf and (hit := log_died_mid_doc(full_log)):
        v.reasons.append("died_mid_doc")
        v.notes.append(f"died:{hit}")
    return net_missing


def judge_compile(  # noqa: C901, PLR0912 -- 判定分支顺序直铺
    res: CompRes,
    *,
    expect_cjk: bool = False,
    log_text: str = "",
    baseline_pdf_bytes: int | None = None,
    baseline_missing_chars: int = 0,
) -> Verdict:
    """``CompRes`` → 唯一终态裁决 ``Verdict``（零二次日志解析）。"""
    if log_text and res.parsed_log is None:
        from texlate.compile.log.texlog import parse_log_text  # noqa: PLC0415

        pl = parse_log_text(log_text, project_root=res.workdir)
    else:
        pl = parse_comp_log(res)

    net_missing = max(0, pl.warnings.misschar_gate - max(0, baseline_missing_chars))
    exempt_misschar = baseline_missing_chars > 0 and net_missing == 0
    v = Verdict(status="fail", n_errors=pl.n_errors)
    v.warnings_hit = [
        hit
        for hit in pl.warnings.engine_hits
        if not (exempt_misschar and hit in {_MISSCHAR_GATE[0], _MISSCHAR_ENGINE_NAME})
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
    if res.input_truncated:
        v.reasons.append("input_truncated")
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


# ================================================================ 配对机位 diff
def _slot_args(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> list[tuple[str, str]]:
    return [
        (kind, src[m.start(i) : m.end(i)]) for kind, m, i in _iter_slot_groups(src, rxs)
    ]


def _slot_arg_multiset(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> Counter[tuple[str, str]]:
    ms: Counter[tuple[str, str]] = Counter()
    for kind, arg in _slot_args(src, rxs):
        if kind in _SLOT_KEYLIST_KINDS:
            for raw in arg.split(","):
                key = raw.strip()
                if key:
                    ms[(kind, key)] += 1
        else:
            ms[(kind, arg)] += 1
    return ms


def paired_slot_diff(src_tex: str, zh_tex: str, rel: str) -> list[str]:
    """src/zh 机位实参配对 diff：splice 后逐文件对账 → note 列表。"""
    src_ms = _slot_arg_multiset(src_tex, _AUDIT_SLOT_RXS)
    zh_ms = _slot_arg_multiset(zh_tex, _AUDIT_SLOT_RXS)
    notes = [
        f"slot_arg_missing:{kind}:{rel}:{arg!r}"
        for (kind, arg), n in sorted((src_ms - zh_ms).items())
        for _ in range(n)
    ]
    notes.extend(
        f"slot_arg_extra:{kind}:{rel}:{arg!r}"
        for (kind, arg), n in sorted((zh_ms - src_ms).items())
        for _ in range(n)
    )
    if len(notes) > _MACHINE_SLOT_MAX:
        notes = notes[:_MACHINE_SLOT_MAX]
        notes.append(f"slot_arg_missing:capped@{_MACHINE_SLOT_MAX}")
    return notes
