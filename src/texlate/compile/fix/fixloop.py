r"""纯 Python 修复循环（``compile/fix/fixloop.py``）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine.base import (
    _RERUN_HINT_RX,
    CompRes,
    Engine,
    driver_fatal_of,
)
from texlate.compile.fix import (
    GATE_RULES,
    LOOP_RULES,
    PRECHECK_RULES,
    FixActionResult,
    FixContext,
    FixOutcome,
    FixRule,
    LlmHook,
)
from texlate.compile.log.cases import CaseSink
from texlate.compile.log.taxonomy import (
    DIRTY_FIRST_CATEGORIES,
    classify_parsed_log,
    err_candidates,
)
from texlate.compile.log.texlog import ParsedLog, WarningKind, parse_comp_log
from texlate.compile.project.mainfile import find_main_tex

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

__all__ = [
    "DIRTY_FIRST_CATEGORIES",
    "CaseSink",
    "FixActionResult",
    "FixContext",
    "FixOutcome",
    "FixRule",
    "LlmHook",
    "precheck_pass",
    "run_fixloop",
]

_CONV_WARN_CATS: Final[frozenset[str]] = frozenset(
    {
        "warn_utf8",
        "warn_bbl_version",
        "warn_undef_ref",
        "warn_overfull",
        "warn_float_big",
    }
)
_STUCK_STREAK: Final = 3
_FLOOR_SHRINK_RATIO: Final = 0.5


def _log_excerpt(pl: ParsedLog | None, limit: int = 1200) -> str:
    if pl is None:
        return ""
    if pl.first_error is not None:
        return (pl.first_error.head + "\n" + pl.first_error.ctx_text)[:limit]
    return "\n".join(pl.tail[-20:])[:limit]


def _rule_matches_engine(rule: FixRule, eng: Engine) -> bool:
    return not rule.engines or eng.family in rule.engines


def _run_precheck(ctx: FixContext, eng: Engine) -> None:
    for rule in PRECHECK_RULES:
        if not _rule_matches_engine(rule, eng):
            continue
        res = rule.fn(ctx, eng, None)
        if res.applied:
            ctx.actions.append({"round": 0, "rule": rule.id, "detail": res.detail})
            ctx.applied.add(f"{rule.id}:")


def _run_gates(
    ctx: FixContext, eng: Engine, comp_res: CompRes
) -> FixActionResult | None:
    ctx.last_res = comp_res
    for rule in GATE_RULES:
        if not _rule_matches_engine(rule, eng):
            continue
        out = rule.fn(ctx, eng, None)
        if out.fallback_engine or out.reject:
            ctx.actions.append({"round": -1, "rule": rule.id, "detail": out.detail})
            return out
    return None


def _dispatch_loop_rules(
    ctx: FixContext,
    eng: Engine,
    candidates: Sequence[tuple[str | None, str | None]],
    rnd: int,
) -> FixActionResult | None:
    for cat, pay in candidates:
        if cat is None:
            continue
        ctx.err_cat, ctx.err_pay = cat, pay
        for rule in LOOP_RULES:
            if not _rule_matches_engine(rule, eng):
                continue
            if rule.categories and cat not in rule.categories:
                continue
            if rule.requires_payload and not pay:
                continue
            dedup = f"{rule.id}:{pay or ''}"
            if dedup in ctx.applied:
                continue
            out = rule.fn(ctx, eng, pay)
            if out.applied:
                ctx.applied.add(dedup)
                ctx.actions.append(
                    {"round": rnd, "rule": rule.id, "detail": out.detail}
                )
                if out.needs_pass:
                    ctx.needs_pass = True
                return out
            ctx.declined.append(dedup)
    return None


def _resolve_main_rel(wdir: Path, main_rel: str | None) -> str | None:
    if main_rel:
        return main_rel
    found = find_main_tex(wdir)
    if found is None:
        return None
    try:
        return found.relative_to(wdir).as_posix()
    except ValueError:
        return found.name


def _is_converged(
    comp_res: CompRes,
    pl: ParsedLog,
    cat: str | None,
    clean_err_max: int,
) -> bool:
    if not comp_res.has_pdf or comp_res.timed_out:
        return False
    if pl.n_errors > clean_err_max:
        return False
    if driver_fatal_of(comp_res) is not None:
        return False
    return cat not in DIRTY_FIRST_CATEGORIES and cat not in _CONV_WARN_CATS


def _overlay_rels(wdir: Path, modified: set[Path]) -> list[str]:
    root = wdir.resolve()
    out: list[str] = []
    for p in sorted(modified):
        try:
            out.append(p.resolve().relative_to(root).as_posix())
        except ValueError:
            continue
    return out


def _snapshot_floor(wdir: Path, main_rel: str) -> tuple[bytes | None, int]:
    pdf = (wdir / main_rel).with_suffix(".pdf")
    if pdf.is_file():
        data = pdf.read_bytes()
        return data, len(data)
    return None, 0


def _restore_floor(wdir: Path, main_rel: str, data: bytes | None) -> bool:
    if data is None:
        return False
    pdf = (wdir / main_rel).with_suffix(".pdf")
    pdf.write_bytes(data)
    return True


def _tail_verdict(
    comp_res: CompRes | None,
    pl: ParsedLog | None,
    cat: str | None,
    clean_err_max: int,
    *,
    last_verdict: str | None,
) -> str:
    if last_verdict is not None:
        return last_verdict
    if comp_res is None or not comp_res.has_pdf:
        return f"unfixable:{cat or 'no_pdf'}"
    n_err = pl.n_errors if pl is not None else 0
    if n_err == 0 and driver_fatal_of(comp_res) is None:
        return "clean"
    if n_err <= clean_err_max and driver_fatal_of(comp_res) is None:
        return "acceptable_pdf"
    return "dirty_pdf"


def precheck_pass(
    wdir: Path,
    eng: Engine,
    *,
    main_rel: str | None = None,
    src_dir: Path | None = None,
) -> dict[str, Any]:
    """独立执行 Precheck 4 条规则（不启动 TeX 编译）。"""
    rel = _resolve_main_rel(wdir, main_rel)
    if not rel:
        return {"main": None, "actions": [], "overlay_files": []}
    ctx = FixContext(
        wdir=wdir,
        main_rel=rel,
        engine_name=eng.name if hasattr(eng, "name") else eng.family,
        engine_family=eng.family,
        src_dir=src_dir,
    )
    _run_precheck(ctx, eng)
    return {
        "main": rel,
        "actions": ctx.actions,
        "overlay_files": _overlay_rels(wdir, ctx.modified_files),
    }


def _compile_round(  # noqa: PLR0913 -- 编译回合参数面
    wdir: Path,
    eng: Engine,
    ctx: FixContext,
    *,
    timeout: float,
    should_cancel: Callable[[], bool] | None,
    best_effort: bool = False,
) -> tuple[CompRes, ParsedLog]:
    passes = None if (ctx.needs_pass or best_effort) else 1
    ctx.needs_pass = False
    res = eng.compile(
        wdir,
        ctx.main_rel,
        passes=passes,
        timeout=timeout,
        best_effort=best_effort,
        flags=ctx.engine_flags,
        should_cancel=should_cancel,
    )
    pl = parse_comp_log(res)
    ctx.last_log = pl
    ctx.err_head = pl.first_error.head if pl.first_error else ""
    ctx.err_ctx = pl.first_error.ctx_text if pl.first_error else ""
    return res, pl


def _make_outcome(  # noqa: PLR0913 -- 输出摘要字段组装
    ctx: FixContext,
    *,
    verdict: str,
    res: CompRes | None,
    rounds: list[dict[str, Any]],
    fallback_engine: str | None = None,
    gate_fired: list[str] | None = None,
    started_fail: bool = False,
    floor_restored: bool = False,
    project: str = "",
) -> FixOutcome:
    return FixOutcome(
        verdict=verdict,
        res=res,
        main=ctx.main_rel,
        engine=ctx.engine_name,
        fallback_engine=fallback_engine,
        rounds=rounds,
        actions=ctx.actions,
        installed=ctx.installed,
        engine_flags=ctx.engine_flags,
        overlay_files=_overlay_rels(ctx.wdir, ctx.modified_files),
        rules_declined=ctx.declined,
        gate_fired=gate_fired or [],
        advisories=ctx.advisories,
        started_fail=started_fail,
        floor_restored=floor_restored,
        project=project,
        log_excerpt=_log_excerpt(ctx.last_log),
    )


@dataclass(slots=True)
class _RunState:
    """``run_fixloop`` 运行态容器，消除尾段抢救函数长参表。"""

    ctx: FixContext
    eng: Engine
    floor_bytes: bytes | None
    floor_size: int
    clean_err_max: int
    compile_timeout: float
    should_cancel: Callable[[], bool] | None
    case_sink: CaseSink | None
    project: str
    cond: str | None = None
    rounds: list[dict[str, Any]] = field(default_factory=list)
    gate_fired: list[str] = field(default_factory=list)
    last_res: CompRes | None = None
    last_pl: ParsedLog | None = None
    last_cat: str | None = None
    last_verdict: str | None = None
    started_fail: bool = False


def _finalize_tail(state: _RunState) -> FixOutcome:
    verdict = state.last_verdict
    if (state.last_res is None or not state.last_res.has_pdf) and not (
        state.should_cancel and state.should_cancel()
    ):
        state.last_res, state.last_pl = _compile_round(
            state.ctx.wdir,
            state.eng,
            state.ctx,
            timeout=state.compile_timeout,
            should_cancel=state.should_cancel,
            best_effort=True,
        )
        if state.last_res.has_pdf:
            verdict = "best_effort_pdf"
    floor_restored = False
    if state.floor_bytes is not None and state.floor_size > 0:
        cur_size = state.last_res.pdf_bytes if state.last_res is not None else 0
        if cur_size < state.floor_size * _FLOOR_SHRINK_RATIO:
            floor_restored = _restore_floor(
                state.ctx.wdir, state.ctx.main_rel, state.floor_bytes
            )
    final_v = _tail_verdict(
        state.last_res,
        state.last_pl,
        state.last_cat,
        state.clean_err_max,
        last_verdict=verdict,
    )
    outcome = _make_outcome(
        state.ctx,
        verdict=final_v,
        res=state.last_res,
        rounds=state.rounds,
        gate_fired=state.gate_fired,
        started_fail=state.started_fail,
        floor_restored=floor_restored,
        project=state.project,
    )
    if state.case_sink is not None:
        state.case_sink.record(
            outcome.to_cell_dict(),
            corpus_id=state.project,
            cond=state.cond,
            engine=state.ctx.engine_name,
        )
    return outcome


_FINAL_PASS_SIDECAR_EXTS: Final[tuple[str, ...]] = (
    ".toc",
    ".lof",
    ".lot",
    ".out",
    ".nav",
    ".snm",
)


def _needs_final_pass(
    rnd: int,
    res: CompRes,
    pl: ParsedLog,
    *,
    wdir: Path | None = None,
    main_rel: str | None = None,
) -> bool:
    """首轮零错且无 rerun / 未定义引用 / 书目补跑 / 非空目录侧车提示时，跳过冗余终编趟。"""
    if rnd != 1 or pl.n_errors != 0 or res.bib_ran:
        return True
    if (
        WarningKind.UNDEF_REF in pl.warnings.kinds
        or WarningKind.RERUN in pl.warnings.kinds
    ):
        return True
    if wdir is not None and main_rel is not None:
        main_path = wdir / main_rel
        stem = Path(main_rel).stem
        for ext in _FINAL_PASS_SIDECAR_EXTS:
            for sidecar in (main_path.with_suffix(ext), wdir / f"{stem}{ext}"):
                if sidecar.is_file() and sidecar.stat().st_size > 0:
                    return True
    hay = (res.log_text or "\n".join(pl.lines)) + "\n" + (res.stdout_tail or "")
    return _RERUN_HINT_RX.search(hay) is not None


def run_fixloop(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 编译修复主状态机
    wdir: Path,
    eng: Engine,
    *,
    main_rel: str | None = None,
    src_dir: Path | None = None,
    max_rounds: int = 8,
    clean_err_max: int = 3,
    compile_timeout: float = 120.0,
    baseline_missing_chars: int = 0,
    llm_hook: LlmHook | None = None,
    case_sink: CaseSink | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_round: Callable[[dict[str, Any]], None] | None = None,
    project: str = "",
    corpus_id: str | None = None,
    cond: str | None = None,
    skip_precheck: bool = False,
) -> FixOutcome:
    """运行纯 Python 编译修复循环（3 Gate + 4 Precheck + 41 Loop 规则）。"""
    proj_id = corpus_id or project
    rel = _resolve_main_rel(wdir, main_rel)
    if not rel:
        return FixOutcome(
            verdict="no_main_tex",
            engine=getattr(eng, "name", eng.family),
            project=proj_id,
        )
    ctx = FixContext(
        wdir=wdir,
        main_rel=rel,
        engine_name=getattr(eng, "name", eng.family),
        engine_family=eng.family,
        src_dir=src_dir,
        baseline_missing_chars=baseline_missing_chars,
        llm_hook=llm_hook,
    )
    floor_bytes, floor_size = _snapshot_floor(wdir, rel)
    if not skip_precheck:
        _run_precheck(ctx, eng)

    state = _RunState(
        ctx=ctx,
        eng=eng,
        floor_bytes=floor_bytes,
        floor_size=floor_size,
        clean_err_max=clean_err_max,
        compile_timeout=compile_timeout,
        should_cancel=should_cancel,
        case_sink=case_sink,
        project=proj_id,
        cond=cond,
    )
    prev_sig: tuple[str | None, str | None] | None = None
    streak = 0

    for rnd in range(1, max_rounds + 1):
        if should_cancel and should_cancel():
            state.last_verdict = "cancelled"
            break
        res, pl = _compile_round(
            wdir, eng, ctx, timeout=compile_timeout, should_cancel=should_cancel
        )
        cat, pay = classify_parsed_log(pl, timed_out=res.timed_out)
        ctx.err_cat, ctx.err_pay = cat, pay
        if rnd == 1:
            state.started_fail = not res.has_pdf or pl.n_errors > clean_err_max
        entry: dict[str, Any] = {
            "round": rnd,
            "category": cat,
            "payload": pay,
            "pdf": res.has_pdf,
            "n_errors": pl.n_errors,
            "warnings": [],
        }
        state.rounds.append(entry)
        if on_round is not None:
            on_round(entry)
        state.last_res, state.last_pl, state.last_cat = res, pl, cat

        gate = _run_gates(ctx, eng, res)
        if gate is not None:
            state.gate_fired.append(gate.detail or "gate")
            v = (
                f"fallback:{gate.fallback_engine}"
                if gate.fallback_engine
                else f"reject:{gate.reject}"
            )
            out = _make_outcome(
                ctx,
                verdict=v,
                res=res,
                rounds=state.rounds,
                fallback_engine=gate.fallback_engine,
                gate_fired=state.gate_fired,
                started_fail=state.started_fail,
                project=proj_id,
            )
            if case_sink is not None:
                case_sink.record(
                    out.to_cell_dict(),
                    corpus_id=proj_id,
                    cond=cond,
                    engine=ctx.engine_name,
                )
            return out

        if _is_converged(res, pl, cat, clean_err_max):
            if _needs_final_pass(rnd, res, pl, wdir=wdir, main_rel=rel):
                # 自适应终编收敛趟（解齐交叉引用与书目）
                ctx.needs_pass = True
                state.last_res, state.last_pl = _compile_round(
                    wdir, eng, ctx, timeout=compile_timeout, should_cancel=should_cancel
                )
            state.last_verdict = (
                "clean" if state.last_pl.n_errors == 0 else "acceptable_pdf"
            )
            break

        cands: list[tuple[str | None, str | None]] = [(cat, pay)]
        for c_cat, c_pay, *_ in err_candidates(pl)[1:]:
            pair = (c_cat, c_pay)
            if pair not in cands:
                cands.append(pair)
        applied = _dispatch_loop_rules(ctx, eng, cands, rnd)
        if applied is None and llm_hook is not None:
            llm_out = llm_hook(ctx, pl)
            if llm_out.applied:
                ctx.actions.append(
                    {"round": rnd, "rule": "llm_hook", "detail": llm_out.detail}
                )
                if llm_out.needs_pass:
                    ctx.needs_pass = True
                applied = llm_out
        if applied is None:
            state.last_verdict = f"unfixable:{cat or 'other'}"
            break

        sig = (cat, pay)
        streak = streak + 1 if sig == prev_sig else 1
        prev_sig = sig
        if streak >= _STUCK_STREAK and not applied.needs_pass:
            state.last_verdict = "stuck"
            break
    else:
        if state.last_verdict is None:
            state.last_verdict = "max_rounds"

    return _finalize_tail(state)
