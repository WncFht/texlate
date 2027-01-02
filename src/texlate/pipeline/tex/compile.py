"""L2 TeX 管线单引擎构建原语、跨引擎回退与修订发布阶段（``pipeline/tex/compile.py``）。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.compile.engine import (
    CompRes,
    Engine,
    InjectRejectError,
    engine_for,
    prepare_build,
    route_project,
)
from texlate.compile.fix.fixloop import FixOutcome, precheck_pass, run_fixloop
from texlate.compile.log.judge import Verdict, judge
from texlate.compile.toolchain import (
    HJFY_PDFLATEX_SPEC,
    download_allowed,
    ensure_hjfy_pdflatex,
    has_prebuilt_asset,
)
from texlate.core.config import (
    ENV_NO_SEQ_MARKS,
    env_flag,
)
from texlate.core.fs import atomic_json, copytree_asset_links
from texlate.pipeline.config import (
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    RunResult,
    reject_verdict,
)
from texlate.pipeline.tex.artifacts import (
    compile_en_pdf,
    package_and_publish,
    splice_zh_tree,
)
from texlate.pipeline.tex.base import (
    _log_probe_diff,
    _safe_probe,
    parse_base,
)
from texlate.pipeline.tex.candidate import candidate_dir, candidate_write
from texlate.pipeline.tex.logfix import (
    VERDICT_RANK,
    fixloop_cell_parts,
    merge_flags,
)
from texlate.pipeline.tex.overlay import (
    apply_fix_overlay,
    capture_fix_overlay,
    snapshot_sources,
)
from texlate.pipeline.tex.pdf_refs import copy_build_pdf
from texlate.pipeline.tex.revision import load_revision

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.fix.types import LlmHook
    from texlate.latex.model import ScanResult
    from texlate.llm.protocol.prompts import PaperPromptPrefix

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
    "CandidateBuildOutcome",
    "build_candidate_once",
    "build_revision",
    "drop_sent_groups_for",
    "expects_cjk",
    "replay_revision",
    "seq_marks_enabled",
]


def _make_engine(config: RunConfig, name: str) -> Engine:
    if config.engine_factory is not None:
        return config.engine_factory(name)
    return engine_for(name)


def seq_marks_enabled(config: RunConfig) -> bool:
    """解析当前构建是否启用锚点标记（显式配置优先于 ``TEXLATE_NO_SEQ_MARKS``）。"""
    if config.seq_marks is not None:
        return config.seq_marks
    return not env_flag(ENV_NO_SEQ_MARKS, default=False)


@dataclass(slots=True)
class CandidateBuildOutcome:
    """``build_candidate_once`` 单候选目录构建的结构化结果。"""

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
    overlay_replay: dict[str, Any] = field(default_factory=dict)
    inject_rejected: str | None = None
    leftover_ph: int = 0
    en_attempted: bool = False
    en_err_sigs: set[str] = field(default_factory=set)
    updated_translations: dict[str, str] = field(default_factory=dict)

    @property
    def rank(self) -> int:
        """按 ``VERDICT_RANK`` 返回判定等级（无判定时为 ``-1``）。"""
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
    attempt: CandidateBuildOutcome, candidate_engines: Sequence[str]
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


def expects_cjk(
    translations: Mapping[str, str], chunk_rows: Sequence[Mapping[str, Any]]
) -> bool:
    """判定当前构建是否期望输出含 CJK 字符（与 ``build_candidate_once`` 同源）。"""
    return bool(translations) and len(chunk_rows) > 0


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


async def _prepare_candidate(  # noqa: PLR0913 -- 显式传入候选构建路径与开关
    base_dir: Path,
    zh_dir: Path,
    main_rel: str,
    engine_name: str,
    *,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None = None,
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    file_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None = None,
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
        file_math_starts=file_math_starts,
        file_math_maps=file_math_maps,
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
    callbacks.check_cancelled()
    v = judge(r, expect_cjk=expect_cjk)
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


async def build_candidate_once(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 首编与重译共用的单候选目录构建原语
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
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    file_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None = None,
    rescue: Rescue | None = None,
    llm_hook: LlmHook | None = None,
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
    en_attempted: bool = False,
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]] | None = None,
    compile_en: bool | None = None,
    replay_overlay_dir: Path | None = None,
    run_probe: bool = True,
) -> CandidateBuildOutcome:
    """在隔离候选目录内完成回填、可选 overlay 回放、``en.pdf`` 复用/编译、编译与按需修复。"""
    callbacks.check_cancelled()
    zh_dir = build_dir / "zh"
    eng = _make_engine(config, engine_name)
    if (
        config.engine_factory is None
        and engine_name == "hjfy-pdflatex"
        and eng.detect() is None
        and has_prebuilt_asset(HJFY_PDFLATEX_SPEC)
        and download_allowed()
    ):
        callbacks.log("正在按需下载编译引擎 hjfy-pdflatex…")
        installed = await asyncio.to_thread(ensure_hjfy_pdflatex)
        callbacks.check_cancelled()
        if installed is None:
            callbacks.log("hjfy-pdflatex 自动下载失败，将尝试回退引擎")
    seq_marks = seq_marks_enabled(config)
    cur_trans = dict(translations)
    sg_by_cid = _sent_groups_by_cid(chunk_rows)
    want_en = config.compile_en if compile_en is None else compile_en

    expect_cjk = expects_cjk(cur_trans, chunk_rows)
    leftover_ph, rejected = await _prepare_candidate(
        base_dir,
        zh_dir,
        main_rel,
        engine_name,
        scans=scans,
        translations=cur_trans,
        sent_groups=sg_by_cid,
        file_math_starts=file_math_starts,
        file_math_maps=file_math_maps,
        seq_marks=seq_marks,
        expect_cjk=expect_cjk,
        callbacks=callbacks,
    )
    if rejected is not None:
        return CandidateBuildOutcome(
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

    async def _ensure_pre_snapshot() -> dict[str, bytes]:
        nonlocal pre_snapshot
        if pre_snapshot is None:
            pre_snapshot = await asyncio.to_thread(snapshot_sources, zh_dir)
        return pre_snapshot

    overlay_replay: dict[str, Any] = {
        "applied_files": [],
        "applied_hunks": 0,
        "engine_flags": [],
    }
    overlay_dir: Path | None = None
    pre_snapshot: dict[str, bytes] | None = None
    if replay_overlay_dir is not None and await asyncio.to_thread(
        replay_overlay_dir.is_dir
    ):
        if policy.fixloop or policy.logfix:
            await _ensure_pre_snapshot()
        overlay_replay = await candidate_write(
            apply_fix_overlay,
            replay_overlay_dir,
            zh_dir,
            spliced_rels=set(scans),
        )
        overlay_dir = build_dir / "fix-overlay"
        await candidate_write(
            copytree_asset_links,
            replay_overlay_dir,
            overlay_dir,
            dirs_exist_ok=True,
        )
        callbacks.log(
            f"retranslate: replayed fix-overlay files={len(overlay_replay['applied_files'])} "
            f"hunks={overlay_replay['applied_hunks']}"
        )

    en_pdf: Path | None = None
    en_sigs: set[str] = set(existing_en_sigs or ())
    en_done = en_attempted
    pending_en_task = en_prefetch_task
    reuse_existing_en = existing_en_pdf is not None and await asyncio.to_thread(
        existing_en_pdf.is_file
    )
    if reuse_existing_en and existing_en_pdf is not None:
        if pending_en_task is not None:
            await _cancel_task_safely(pending_en_task)
            pending_en_task = None
        en_pdf = build_dir / "en.pdf"
        await candidate_write(copy_build_pdf, existing_en_pdf, en_pdf)
        en_done = True
    elif pending_en_task is None and not en_done and want_en:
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
            file_math_starts=file_math_starts,
            file_math_maps=file_math_maps,
        )

    callbacks.sink_event("stage", {"stage": "compile", "engine": engine_name})
    probe_rep = None
    probe_flags: list[str] = []
    if run_probe:
        probe_rep = await candidate_write(
            _safe_probe,
            zh_dir,
            main_rel,
            callbacks,
            engine_name=engine_name,
            deps_index=config.deps_index,
        )
        probe_flags = [str(f) for f in (probe_rep.flags if probe_rep else [])]
    base_flags = merge_flags(probe_flags, overlay_replay.get("engine_flags")) or []

    def _compile_once(
        extra_flags: Sequence[str] | None = None,
    ) -> tuple[CompRes, Verdict]:
        flags = merge_flags(base_flags, extra_flags)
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
    final_flags: list[str] = list(base_flags)

    if verdict.status != "clean" and policy.fixloop:
        await _ensure_pre_snapshot()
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
        and rescue is not None
    ):
        await _ensure_pre_snapshot()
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
        await _ensure_pre_snapshot()
        fix_outcome = await candidate_write(
            run_fixloop,
            zh_dir,
            eng,
            main_rel=main_rel,
            src_dir=base_dir,
            compile_timeout=config.compile_timeout,
            llm_hook=llm_hook if not config.share_sourced else None,
            should_cancel=callbacks.should_cancel,
            skip_precheck=precheck_rep is not None,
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
        final_flags = merge_flags(base_flags, fix_outcome.engine_flags) or []
        if fix_outcome.res is not None:
            res = fix_outcome.res
            verdict = judge(res, expect_cjk=expect_cjk)

    if pre_snapshot is not None:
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
    elif overlay_dir is None and final_flags:
        overlay_dir = build_dir / "fix-overlay"
        await candidate_write(
            atomic_json,
            overlay_dir / "manifest.json",
            {
                "version": 1,
                "engine": engine_name,
                "engine_flags": list(final_flags),
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
                "actions": [],
            },
        )

    if pending_en_task is not None:
        en_pdf, en_sigs = await _resolve_en_prefetch(pending_en_task, build_dir)
        pending_en_task = None
        en_done = True

    zh_pdf = await candidate_write(_accepted_pdf, build_dir, res, verdict)
    return CandidateBuildOutcome(
        engine=engine_name,
        build_dir=build_dir,
        zh_dir=zh_dir,
        res=res,
        verdict=verdict,
        en_pdf=en_pdf,
        zh_pdf=zh_pdf,
        fix_outcome=fix_outcome,
        precheck=precheck_rep,
        logfix=logfix_rep,
        fixloop_summary=fixloop_summary,
        fix_overlay_dir=overlay_dir,
        overlay_replay=overlay_replay,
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
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    file_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None = None,
    math_entries: Sequence[tuple[int, int, str, int, str]] | None = None,
    ph_frag_map: Mapping[str, Mapping[str, str]] | None = None,
) -> RunResult:
    """构建隔离修订目录，主引擎不可恢复失败时基于同一份译文回退 ``xelatex``。"""
    cb = callbacks or PipelineCallbacks()
    cb.check_cancelled()
    with ExitStack() as primary_stack, ExitStack() as xe_stack:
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
                    "message": "",
                },
            )

            candidates = list(route.engines)
            primary_engine = candidates[0]

            attempt = await build_candidate_once(
                base_dir=base_dir,
                build_dir=primary_stack.enter_context(candidate_dir(work_dir)),
                engine_name=primary_engine,
                main_rel=main_rel,
                scans=scans,
                translations=translations,
                chunk_rows=chunk_rows,
                config=config,
                callbacks=cb,
                policy=pol,
                file_math_starts=file_math_starts,
                file_math_maps=file_math_maps,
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
                xe_attempt = await build_candidate_once(
                    base_dir=base_dir,
                    build_dir=xe_stack.enter_context(candidate_dir(work_dir)),
                    engine_name="xelatex",
                    main_rel=main_rel,
                    scans=scans,
                    translations=attempt.updated_translations,
                    chunk_rows=xe_rows,
                    config=config,
                    callbacks=cb,
                    policy=pol,
                    file_math_starts=file_math_starts,
                    file_math_maps=file_math_maps,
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
                else:
                    # 败选 xelatex 立即退栈以严格 LIFO 恢复 primary_stack 的 _pending_writes
                    xe_stack.close()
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
            math_entries=math_entries,
            ph_frag_map=ph_frag_map,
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
        file_math_starts=parsed.file_math_starts,
        file_math_maps=parsed.file_math_maps,
        math_entries=parsed.math_entries,
        ph_frag_map=parsed.ph_frag_map,
    )
