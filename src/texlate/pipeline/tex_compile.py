"""L2 TeX 管线单引擎构建、跨引擎回退与双语对齐阶段（``pipeline/tex_compile.py``）。

负责从不可变 ``base/`` 与已翻译文本块构建隔离目录 ``builds/rev-<N>-<eng>/``，
执行编译、预检、日志级修复与规则修复循环；当主力 ``hjfy-pdflatex`` 遇到不兼容或
不可恢复失败时，基于同一份译文零重译回退至 ``xelatex``，并产出 ``dual.json`` 与 ``seqpos.json``。
"""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.compile.align.assemble import pdf_has_native_tlxs
from texlate.compile.engine import (
    CompRes,
    Engine,
    InjectRejectError,
    engine_for,
    prepare_build,
    route_project,
)
from texlate.compile.fixloop import FixOutcome, precheck_pass, run_fixloop
from texlate.compile.judge import Verdict, judge
from texlate.core.config import (
    ENV_NO_SEQ_MARKS,
    env_flag,
)
from texlate.core.texlog import log_text_of
from texlate.pipeline._artifacts import (
    compile_en_pdf,
    package_and_publish,
    splice_zh_tree,
)
from texlate.pipeline._overlay import (
    capture_fix_overlay,
    snapshot_sources,
)
from texlate.pipeline._pdf_refs import copy_build_pdf
from texlate.pipeline._revision import load_revision
from texlate.pipeline.candidate import candidate_dir, candidate_write
from texlate.pipeline.config import (
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    RunResult,
    precheck_reject,
    reject_verdict,
)
from texlate.pipeline.logfix import (
    VERDICT_RANK,
    fixloop_cell_parts,
    merge_flags,
)
from texlate.pipeline.tex_base import (
    _check_cancelled,
    _log_probe_diff,
    _safe_probe,
    parse_base,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.fixops.types import LlmHook
    from texlate.latex.model import ScanResult
    from texlate.xlat.prompts import PaperPromptPrefix

    Rescue = Callable[
        [
            Path,
            str,
            dict[str, str],
            CompRes,
            Callable[[], tuple[CompRes, Verdict]],
            set[str],
        ],
        Awaitable[tuple[dict[str, Any], CompRes, Verdict | None]],
    ]

log = logging.getLogger(__name__)

__all__ = [
    "_EngineBuildOutcome",
    "_build_single_engine",
    "_make_engine",
    "_seq_marks_enabled",
    "_should_fallback_to_xelatex",
    "build_revision",
    "replay_revision",
]


def _make_engine(config: RunConfig, name: str) -> Engine:
    if config.engine_factory is not None:
        return config.engine_factory(name)
    tex_mod = sys.modules.get("texlate.pipeline.tex")
    factory = getattr(tex_mod, "engine_for", engine_for)
    return factory(name)


def _seq_marks_enabled(config: RunConfig) -> bool:
    if config.seq_marks is not None:
        return config.seq_marks
    return not env_flag(ENV_NO_SEQ_MARKS, default=False)


@dataclass(slots=True)
class _EngineBuildOutcome:
    engine: str
    build_dir: Path
    zh_dir: Path
    res: CompRes | None
    verdict: Verdict | None
    en_pdf: Path | None = None
    zh_pdf: Path | None = None
    fix_outcome: FixOutcome | None = None
    precheck: dict[str, Any] | None = None
    logfix: dict[str, Any] | None = None
    fixloop_summary: dict[str, Any] | None = None
    fix_overlay_dir: Path | None = None
    inject_rejected: str | None = None
    leftover_ph: int = 0
    en_attempted: bool = False
    en_err_sigs: set[str] = field(default_factory=set)
    updated_translations: dict[str, str] = field(default_factory=dict)

    @property
    def rank(self) -> int:
        return VERDICT_RANK.get(self.verdict.status, 0) if self.verdict else -1


async def _resolve_en_prefetch(
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]],
    build_dir: Path,
) -> tuple[Path | None, set[str]]:
    """等待预取的 ``en.pdf`` 任务完成并拷贝产物至 ``build_dir``；取消时透传 ``CancelledError``。"""
    try:
        pref_pdf, pref_sigs = await en_prefetch_task
    except Exception:
        log.warning("prefetched en.pdf compile failed", exc_info=True)
        return None, set()
    en_sigs = set(pref_sigs)
    if pref_pdf is not None and await asyncio.to_thread(pref_pdf.is_file):
        dst = build_dir / "en.pdf"
        await candidate_write(copy_build_pdf, pref_pdf, dst)
        return dst, en_sigs
    return None, en_sigs


async def _cancel_task_safely(task: asyncio.Task[Any]) -> None:
    """取消并回收尚未完成的后台任务，避免泄漏。"""
    if not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _should_fallback_to_xelatex(
    attempt: _EngineBuildOutcome, candidate_engines: Sequence[str]
) -> bool:
    if attempt.engine != "hjfy-pdflatex" or "xelatex" not in candidate_engines:
        return False
    if attempt.inject_rejected is not None:
        return False
    return bool(
        (
            attempt.fix_outcome is not None
            and attempt.fix_outcome.fallback_engine == "xelatex"
        )
        or attempt.res is None
        or not attempt.res.has_pdf
        or attempt.res.killed_signal is not None
        or (attempt.verdict is not None and attempt.verdict.status == "fail")
        or (
            attempt.verdict is not None
            and attempt.verdict.status != "clean"
            and bool(attempt.res.flags_dropped)
        )
    )


def _sent_groups_by_cid(
    chunk_rows: Sequence[Mapping[str, Any]],
) -> dict[str, list[list[int]]]:
    return {
        str(r["chunk_id"]): r["sent_groups"]
        for r in chunk_rows
        if r.get("sent_groups") is not None
    }


def drop_sent_groups_for(
    chunk_rows: Sequence[dict[str, Any]], mutated_cids: set[str]
) -> list[dict[str, Any]]:
    """对已改译或回退的分块剥离旧 ``sent_groups`` 偏移，未变行原样保留。"""
    if not mutated_cids:
        return list(chunk_rows)
    return [
        {k: v for k, v in r.items() if k != "sent_groups"}
        if str(r["chunk_id"]) in mutated_cids
        else r
        for r in chunk_rows
    ]


def need_native_en_pdf(
    sg_by_cid: Mapping[str, object], *, seq_marks: bool, engine_name: str
) -> bool:
    """``hjfy-pdflatex`` 启用注标且存在句级区间时，``en.pdf`` 必须带同构 ``tlxs.*`` 编译。"""
    return bool(sg_by_cid) and seq_marks and engine_name == "hjfy-pdflatex"


async def _prepare_candidate(  # noqa: PLR0913 -- 显式传入候选构建路径与开关
    base_dir: Path,
    zh_dir: Path,
    main_rel: str,
    engine_name: str,
    *,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None = None,
    seq_marks: bool,
    expect_cjk: bool,
    callbacks: PipelineCallbacks,
) -> tuple[int, str | None]:
    _n_files, leftover_ph, _ = await candidate_write(
        splice_zh_tree,
        base_dir,
        zh_dir,
        scans,
        translations,
        seq_marks=seq_marks,
        sent_groups=sent_groups,
        callbacks=callbacks,
    )
    callbacks.sink_event("stage", {"stage": "inject"})
    try:
        inject_info = await candidate_write(
            prepare_build,
            zh_dir,
            main_rel,
            engine_name,
            expect_cjk=expect_cjk,
            seq_marks=seq_marks,
        )
        callbacks.log(f"inject({engine_name}): {inject_info}")
    except InjectRejectError as exc:
        return leftover_ph, exc.reason
    return leftover_ph, None


def _compile_and_judge(  # noqa: PLR0913 -- 显式传入编译与判定参数
    eng: Engine,
    zh_dir: Path,
    main_rel: str,
    *,
    flags: Sequence[str] | None,
    expect_cjk: bool,
    config: RunConfig,
    callbacks: PipelineCallbacks,
) -> tuple[CompRes, Verdict]:
    r = eng.compile(
        zh_dir,
        main_rel,
        timeout=config.compile_timeout,
        sandbox=True,
        flags=flags,
        should_cancel=callbacks.should_cancel,
    )
    _check_cancelled(callbacks)
    v = judge(r, expect_cjk=expect_cjk, log_text=log_text_of(r))
    return r, v


def _accepted_pdf(build_dir: Path, res: CompRes, verdict: Verdict) -> Path | None:
    # page_flood 等中断会留下非空但缺少交叉引用表的 PDF。
    if (
        verdict.status != "fail"
        and res.has_pdf
        and res.pdf is not None
        and res.pdf.is_file()
    ):
        zh_pdf = build_dir / "zh.pdf"
        copy_build_pdf(res.pdf, zh_pdf, res)
        return zh_pdf
    return None


async def _build_single_engine(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 单引擎预检/编译/救援/fixloop/overlay 顺序编排
    *,
    base_dir: Path,
    build_dir: Path,
    engine_name: str,
    main_rel: str,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    chunk_rows: Sequence[dict[str, Any]],
    config: RunConfig,
    callbacks: PipelineCallbacks,
    policy: RepairPolicy,
    rescue: Rescue | None = None,
    llm_hook: LlmHook | None = None,
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
    en_attempted: bool = False,
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]] | None = None,
) -> _EngineBuildOutcome:
    """只在本次候选目录内回填和编译。"""
    _check_cancelled(callbacks)
    zh_dir = build_dir / "zh"
    eng = _make_engine(config, engine_name)
    seq_marks = _seq_marks_enabled(config)
    cur_trans = dict(translations)
    sg_by_cid = _sent_groups_by_cid(chunk_rows)

    expect_cjk = bool(cur_trans) and len(chunk_rows) > 0
    leftover_ph, rejected = await _prepare_candidate(
        base_dir,
        zh_dir,
        main_rel,
        engine_name,
        scans=scans,
        translations=cur_trans,
        sent_groups=sg_by_cid,
        seq_marks=seq_marks,
        expect_cjk=expect_cjk,
        callbacks=callbacks,
    )
    if rejected is not None:
        return _EngineBuildOutcome(
            engine=engine_name,
            build_dir=build_dir,
            zh_dir=zh_dir,
            res=None,
            verdict=None,
            inject_rejected=rejected,
            leftover_ph=leftover_ph,
            en_attempted=en_attempted,
            updated_translations=cur_trans,
        )

    pre_snapshot = await asyncio.to_thread(snapshot_sources, zh_dir)

    en_pdf: Path | None = None
    en_sigs: set[str] = set(existing_en_sigs or ())
    en_done = en_attempted
    pending_en_task = en_prefetch_task
    need_native_en = (
        need_native_en_pdf(sg_by_cid, seq_marks=seq_marks, engine_name=engine_name)
        and config.compile_en
    )
    reuse_existing_en = (
        existing_en_pdf is not None
        and await asyncio.to_thread(existing_en_pdf.is_file)
        and (
            not need_native_en
            or await asyncio.to_thread(pdf_has_native_tlxs, existing_en_pdf)
        )
    )
    if reuse_existing_en and existing_en_pdf is not None:
        en_pdf = build_dir / "en.pdf"
        await candidate_write(copy_build_pdf, existing_en_pdf, en_pdf)
        en_done = True
    elif not need_native_en and pending_en_task is not None:
        # 预取任务仍在后台执行：无原生句级锚需求时与 zh.pdf 并行编译
        pass
    elif need_native_en or (not en_done and config.compile_en):
        if pending_en_task is not None:
            # 丢弃未带 tlxs.* 句标的预编译任务，改用真实 sent_groups 重编对称 en.pdf
            await _cancel_task_safely(pending_en_task)
            pending_en_task = None
        en_done = True
        en_pdf, en_sigs = await candidate_write(
            compile_en_pdf,
            base_dir,
            build_dir / "en",
            build_dir / "en.pdf",
            main_rel,
            eng,
            scans,
            seq_marks=seq_marks,
            timeout=config.compile_timeout,
            fixloop_on=policy.fixloop,
            callbacks=callbacks,
            probe_fn=_safe_probe,
            deps_index=config.deps_index,
            translations=cur_trans if sg_by_cid else None,
            sent_groups=sg_by_cid or None,
        )

    callbacks.sink_event("stage", {"stage": "compile", "engine": engine_name})
    probe_rep = await candidate_write(
        _safe_probe,
        zh_dir,
        main_rel,
        callbacks,
        engine_name=engine_name,
        deps_index=config.deps_index,
    )
    probe_flags = [str(f) for f in (probe_rep.flags if probe_rep else [])]

    def _compile_once(
        extra_flags: Sequence[str] | None = None,
    ) -> tuple[CompRes, Verdict]:
        flags = merge_flags(probe_flags, extra_flags)
        return _compile_and_judge(
            eng,
            zh_dir,
            main_rel,
            flags=flags,
            expect_cjk=expect_cjk,
            config=config,
            callbacks=callbacks,
        )

    res, verdict = await candidate_write(_compile_once)
    _log_probe_diff(probe_rep, res, callbacks)
    precheck_rep: dict[str, Any] | None = None
    logfix_rep: dict[str, Any] | None = None
    fix_outcome: FixOutcome | None = None
    fixloop_summary: dict[str, Any] | None = None
    actions_all: list[dict[str, Any]] = []
    final_flags: list[str] = list(probe_flags)

    if verdict.status != "clean" and policy.fixloop:
        precheck_rep = await candidate_write(
            precheck_pass, zh_dir, eng, main_rel=main_rel, src_dir=base_dir
        )
        actions_all.extend(precheck_rep.get("actions") or [])
        if precheck_rep.get("actions"):
            res, verdict = await candidate_write(_compile_once)

    if (
        verdict.status != "clean"
        and policy.logfix
        and not config.share_sourced
        and not precheck_reject(precheck_rep)
        and rescue is not None
    ):
        if pending_en_task is not None:
            en_pdf, en_sigs = await _resolve_en_prefetch(pending_en_task, build_dir)
            pending_en_task = None
            en_done = True
        logfix_rep, res, v_lf = await rescue(
            zh_dir,
            engine_name,
            cur_trans,
            res,
            _compile_once,
            en_sigs,
        )
        if v_lf is not None:
            verdict = v_lf

    if verdict.status != "clean" and policy.fixloop:
        fix_outcome = await candidate_write(
            run_fixloop,
            zh_dir,
            eng,
            main_rel=main_rel,
            src_dir=base_dir,
            expect_cjk=expect_cjk,
            compile_timeout=config.compile_timeout,
            llm_hook=llm_hook if not config.share_sourced else None,
            should_cancel=callbacks.should_cancel,
        )
        cell = fix_outcome.to_cell_dict()
        rounds_s, setup_s = fixloop_cell_parts(cell)
        fixloop_summary = {
            "verdict": fix_outcome.verdict,
            "rounds": rounds_s,
            "setup": setup_s,
            "installed": list(fix_outcome.installed),
            "fallback_engine": fix_outcome.fallback_engine,
            "overlay_files": list(fix_outcome.overlay_files),
        }
        for round_info in cell.get("rounds") or ():
            callbacks.sink_event("fixloop", {"phase": "round", "round": round_info})
        callbacks.sink_event(
            "fixloop", {"phase": "done", "cell": cell, **fixloop_summary}
        )
        actions_all.extend(fix_outcome.actions)
        final_flags = merge_flags(probe_flags, fix_outcome.engine_flags) or []
        if fix_outcome.res is not None:
            res = fix_outcome.res
            verdict = judge(res, expect_cjk=expect_cjk, log_text=log_text_of(res))

    overlay_dir = await candidate_write(
        capture_fix_overlay,
        pre_snapshot,
        zh_dir,
        build_dir / "fix-overlay",
        engine=engine_name,
        engine_flags=final_flags,
        actions=actions_all,
        explicit_rels=fix_outcome.overlay_files if fix_outcome is not None else (),
    )

    if pending_en_task is not None:
        en_pdf, en_sigs = await _resolve_en_prefetch(pending_en_task, build_dir)
        pending_en_task = None
        en_done = True

    return _EngineBuildOutcome(
        engine=engine_name,
        build_dir=build_dir,
        zh_dir=zh_dir,
        res=res,
        verdict=verdict,
        en_pdf=en_pdf,
        zh_pdf=_accepted_pdf(build_dir, res, verdict),
        fix_outcome=fix_outcome,
        precheck=precheck_rep,
        logfix=logfix_rep,
        fixloop_summary=fixloop_summary,
        fix_overlay_dir=overlay_dir,
        leftover_ph=leftover_ph,
        en_attempted=en_done,
        en_err_sigs=en_sigs,
        updated_translations=cur_trans,
    )


# ---------------------------------------------------------------- 修订构建与重放


async def build_revision(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 主引擎构建、回退 xelatex 与产物发布编排
    *,
    base_dir: Path,
    work_dir: Path,
    rev: int,
    main_rel: str,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    chunk_rows: Sequence[dict[str, Any]],
    config: RunConfig,
    callbacks: PipelineCallbacks | None = None,
    prefix: PaperPromptPrefix | None = None,
    parent_build_dir: Path | None = None,
    policy: RepairPolicy | None = None,
    rescue: Rescue | None = None,
    llm_hook: LlmHook | None = None,
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
    en_attempted: bool = False,
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]] | None = None,
) -> RunResult:
    """构建隔离目录 ``builds/rev-<rev>-<eng>/``，支持跨引擎零重译回退与双语对齐。

    若主力引擎 ``hjfy-pdflatex`` 遇到 ``fontspec``、中文缺字、段错误或不可恢复编译失败，
    且路由候选包含 ``xelatex``，则直接复用同一不可变 ``base/`` 与已翻译分块构建
    ``builds/rev-<rev>-xelatex/``，无需重新翻译。
    """
    cb = callbacks or PipelineCallbacks()
    _check_cancelled(cb)
    with ExitStack() as staging:
        pending_en = en_prefetch_task
        try:
            pol = policy or RepairPolicy.resolve(
                fixloop_on=config.fixloop_on, logfix_on=config.logfix_on
            )
            route = route_project(base_dir, prefer=config.engine)
            for r in route.reasons:
                cb.log(f"route: {r}")
            cb.sink_event(
                "stage",
                {
                    "stage": "route",
                    "engines": list(route.engines),
                    "message": f"reject: {route.reject}" if route.reject else "",
                },
            )
            if route.reject:
                return RunResult(
                    status="partial",
                    main_rel=main_rel,
                    reject_at="route",
                    reject_code="route_reject",
                    reject_reason=route.reject,
                )

            candidates = list(route.engines)
            primary_engine = candidates[0]

            attempt = await _build_single_engine(
                base_dir=base_dir,
                build_dir=staging.enter_context(candidate_dir(work_dir)),
                engine_name=primary_engine,
                main_rel=main_rel,
                scans=scans,
                translations=translations,
                chunk_rows=chunk_rows,
                config=config,
                callbacks=cb,
                policy=pol,
                rescue=rescue,
                llm_hook=llm_hook,
                existing_en_pdf=existing_en_pdf,
                existing_en_sigs=existing_en_sigs,
                en_attempted=en_attempted,
                en_prefetch_task=pending_en,
            )
            if pending_en is not None and not attempt.en_attempted:
                await _cancel_task_safely(pending_en)
            pending_en = None

            fallback_used = False
            winner = attempt
            if _should_fallback_to_xelatex(attempt, candidates):
                cb.log(
                    f"cross-engine fallback: {primary_engine} -> xelatex (zero re-translation, reusing base/)"
                )
                mutated_for_xe = {
                    str(r["chunk_id"])
                    for r in chunk_rows
                    if attempt.updated_translations.get(str(r["chunk_id"]))
                    != translations.get(str(r["chunk_id"]))
                }
                xe_rows = drop_sent_groups_for(chunk_rows, mutated_for_xe)
                xe_attempt = await _build_single_engine(
                    base_dir=base_dir,
                    build_dir=staging.enter_context(candidate_dir(work_dir)),
                    engine_name="xelatex",
                    main_rel=main_rel,
                    scans=scans,
                    translations=attempt.updated_translations,
                    chunk_rows=xe_rows,
                    config=config,
                    callbacks=cb,
                    policy=pol,
                    existing_en_pdf=existing_en_pdf or attempt.en_pdf,
                    existing_en_sigs=attempt.en_err_sigs or existing_en_sigs,
                    en_attempted=attempt.en_attempted or en_attempted,
                )
                gate_forced = (
                    attempt.fix_outcome is not None
                    and attempt.fix_outcome.fallback_engine == "xelatex"
                )
                if (
                    xe_attempt.rank > attempt.rank
                    or (gate_forced and xe_attempt.zh_pdf is not None)
                    or (attempt.zh_pdf is None and xe_attempt.zh_pdf is not None)
                    or (
                        attempt.zh_pdf is None
                        and xe_attempt.inject_rejected is not None
                    )
                ):
                    winner = xe_attempt
                    fallback_used = True
                    if winner.fixloop_summary is None:
                        winner.fixloop_summary = {}
                    winner.fixloop_summary["cross_engine"] = {
                        "from": primary_engine,
                        "to": "xelatex",
                        "adopted": True,
                        "status": xe_attempt.verdict.status
                        if xe_attempt.verdict
                        else "fail",
                    }
        finally:
            if pending_en is not None:
                await _cancel_task_safely(pending_en)

        if winner.fixloop_summary is not None:
            cb.fixloop(winner.fixloop_summary)

        effective_rows = []
        for r in chunk_rows:
            cid = str(r["chunk_id"])
            row = dict(r)
            if cid in winner.updated_translations:
                text = winner.updated_translations[cid]
                if row.get("status") != "ok" or row.get("translation") != text:
                    row.update(status="ok", translation=text, error_code=None)
                    row.pop("sent_groups", None)
            elif row.get("status") == "ok" or cid in translations:
                row.update(
                    status="fallback_orig",
                    translation=row["src_text"],
                    error_code="logfix_reverted",
                )
                row.pop("sent_groups", None)
            effective_rows.append(row)
        # 在胜出构建目录 winner.build_dir 内统一打包最终产物
        artifacts = await package_and_publish(
            base_dir=base_dir,
            rev=rev,
            engine=winner.engine,
            build_dir=winner.build_dir,
            zh_dir=winner.zh_dir,
            en_pdf=winner.en_pdf,
            zh_pdf=winner.zh_pdf,
            chunk_rows=effective_rows,
            scans=scans,
            callbacks=cb,
            main_rel=main_rel,
            target_lang=config.target_lang,
            prefix=prefix,
            parent_build_dir=parent_build_dir,
            comp_res=winner.res,
            fix_overlay_dir=winner.fix_overlay_dir,
        )

    if winner.inject_rejected is not None:
        return RunResult(
            stats={
                "effective_rows": effective_rows,
                "updated_translations": winner.updated_translations,
            },
            status="partial",
            engine=winner.engine,
            rev=rev,
            main_rel=main_rel,
            artifacts=artifacts,
            reject_at="inject",
            reject_code="inject_reject",
            reject_reason=winner.inject_rejected,
            fallback_used=fallback_used,
            report={
                "status": "partial",
                "main": main_rel,
                "engine": winner.engine,
                "reject_at": "inject",
                "reason": winner.inject_rejected,
            },
        )

    fl_verdict = str((winner.fixloop_summary or {}).get("verdict") or "")
    cross_adopted = bool(
        (winner.fixloop_summary or {}).get("cross_engine", {}).get("adopted")
    )
    reject_at: str | None = None
    reject_code: str | None = None
    reject_reason: str | None = None
    if reject_verdict(fl_verdict) and not cross_adopted:
        status = "partial"
        reject_at = "fixloop"
        reject_code = "fixloop_reject"
        reject_reason = fl_verdict
    elif winner.verdict is not None:
        status = winner.verdict.status
    else:
        status = "fail"

    stats: dict[str, Any] = {
        "effective_rows": effective_rows,
        "leftover_ph": winner.leftover_ph,
        "precheck": winner.precheck,
        "logfix": winner.logfix,
        "fixloop": winner.fixloop_summary,
        "updated_translations": winner.updated_translations,
    }
    report: dict[str, Any] = {
        "engine": winner.engine,
        "rev": rev,
        "main": main_rel,
        "status": status,
        "fallback_used": fallback_used,
        "route": {
            "engines": candidates,
            "reject": route.reject,
            "reasons": list(route.reasons),
            "requires_xetex": route.requires_xetex,
        },
        "verdict": {
            "status": winner.verdict.status if winner.verdict else status,
            "category": winner.verdict.category if winner.verdict else "",
            "n_errors": winner.verdict.n_errors if winner.verdict else 0,
            "reasons": list(winner.verdict.reasons) if winner.verdict else [],
            "notes": list(winner.verdict.notes) if winner.verdict else [],
        },
    }
    if reject_at is not None:
        report["reject_at"] = reject_at
    if winner.logfix is not None:
        report["logfix"] = winner.logfix
    if winner.fixloop_summary is not None:
        report["fixloop"] = winner.fixloop_summary

    return RunResult(
        status=status,
        engine=winner.engine,
        rev=rev,
        main_rel=main_rel,
        verdict=winner.verdict,
        artifacts=artifacts,
        reject_at=reject_at,
        reject_code=reject_code,
        reject_reason=reject_reason,
        fallback_used=fallback_used,
        stats=stats,
        report=report,
    )


async def replay_revision(  # noqa: PLR0913 -- 显式传入封存修订重放参数
    *,
    base_dir: Path,
    prior_build_dir: Path,
    main_rel: str,
    rev: int,
    config: RunConfig,
    callbacks: PipelineCallbacks | None = None,
) -> RunResult:
    """从已封存修订重建。先核对完整计划，缺失或错版时不创建候选，也不加载翻译器。"""
    parsed = await asyncio.to_thread(
        parse_base,
        base_dir,
        main_rel,
        prior_build_dir=prior_build_dir,
        front_matter=config.front_matter,
        callbacks=callbacks,
    )
    rows, prefix = await asyncio.to_thread(
        load_revision,
        prior_build_dir,
        parsed.scans,
        base_dir=base_dir,
        main_rel=main_rel,
        target_lang=config.target_lang,
    )
    return await build_revision(
        base_dir=base_dir,
        work_dir=config.work_dir,
        rev=rev,
        main_rel=main_rel,
        scans=parsed.scans,
        chunk_rows=rows,
        translations={
            r["chunk_id"]: r["translation"] for r in rows if r["status"] == "ok"
        },
        config=config,
        callbacks=callbacks,
        prefix=prefix,
        parent_build_dir=prior_build_dir,
    )
