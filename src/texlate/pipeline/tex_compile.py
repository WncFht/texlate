"""L2 TeX 管线单引擎构建、跨引擎回退与双语对齐阶段（``pipeline/tex_compile.py``）。

负责从不可变 ``base/`` 与已翻译文本块构建隔离目录 ``builds/rev-<N>-<eng>/``，
执行编译、预检、日志级修复与规则修复循环；当主力 ``hjfy-pdflatex`` 遇到不兼容或
不可恢复失败时，基于同一份译文零重译回退至 ``xelatex``，并产出 ``dual.json`` 与 ``seqpos.json``。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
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
from texlate.compile.fixloop import FixOutcome, precheck_pass, run_fixloop
from texlate.compile.judge import Verdict, judge
from texlate.core.config import (
    ENV_NO_RESID_SWEEP,
    ENV_NO_SEQ_MARKS,
    env_flag,
)
from texlate.core.texlog import log_text_of
from texlate.pipeline._artifacts import (
    compile_en_pdf,
    package_build_artifacts,
    splice_zh_tree,
)
from texlate.pipeline._overlay import (
    capture_fix_overlay,
    snapshot_sources,
)
from texlate.pipeline.config import (
    PROMPT_PREFIX_FILE,
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    RunResult,
    chunk_db_id,
    load_prompt_prefix,
    materialize_prompt_prefix,
    precheck_reject,
    reject_verdict,
    tgt_lang_name,
)
from texlate.pipeline.logfix import (
    VERDICT_RANK,
    TreeRun,
    alogfix_round,
    fixloop_cell_parts,
    merge_flags,
)
from texlate.pipeline.tex_base import (
    _check_cancelled,
    _log_probe_diff,
    _safe_probe,
)
from texlate.xlat.pipeline import (
    ChunkIn,
    MockTranslator,
    PipelineConfig,
    XlatPipeline,
    chunk_to_in,
)
from texlate.xlat.resid import sweep_tree
from texlate.xlat.validate import pair_feedback

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from texlate.latex.model import ScanResult
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

log = logging.getLogger(__name__)

__all__ = [
    "_EngineBuildOutcome",
    "_build_single_engine",
    "_make_engine",
    "_resid_sweep_enabled",
    "_seq_marks_enabled",
    "_should_fallback_to_xelatex",
    "compile_and_align_revision",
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


def _resid_sweep_enabled(config: RunConfig) -> bool:
    if config.share_sourced:
        return False
    if config.resid_sweep is not None:
        return config.resid_sweep
    return not env_flag(ENV_NO_RESID_SWEEP, default=False)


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


async def _resolve_en_prefetch(
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]],
    build_dir: Path,
) -> tuple[Path | None, set[str]]:
    """等待预取的 ``en.pdf`` 任务完成并拷贝产物至 ``build_dir``；取消时透传 ``CancelledError``。"""
    try:
        pref_pdf, pref_sigs = await en_prefetch_task
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("prefetched en.pdf compile failed", exc_info=True)
        return None, set()
    en_sigs = set(pref_sigs)
    if pref_pdf is not None and await asyncio.to_thread(pref_pdf.is_file):
        dst = build_dir / "en.pdf"
        await asyncio.to_thread(shutil.copyfile, pref_pdf, dst)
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


async def _build_single_engine(  # noqa: C901, PLR0912, PLR0913, PLR0915
    *,
    base_dir: Path,
    work_dir: Path,
    rev: int,
    engine_name: str,
    main_rel: str,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    chunk_rows: Sequence[dict[str, Any]],
    config: RunConfig,
    callbacks: PipelineCallbacks,
    translator: Translator | None,
    glossary: Glossary | None,
    policy: RepairPolicy,
    prefix: PaperPromptPrefix | None = None,
    cache: Any = None,  # noqa: ANN401 -- 兼容 MutableMapping 或 SegmentCache 鸭子类型
    resid_cache: Any = None,  # noqa: ANN401 -- 残英清扫独立段级缓存
    seen_none: set[str] | None = None,
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
    en_attempted: bool = False,
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]] | None = None,
) -> _EngineBuildOutcome:
    """基于不可变 ``base/`` 构建单引擎隔离目录 ``builds/rev-<rev>-<engine_name>/``。"""
    build_dir = work_dir / "builds" / f"rev-{rev}-{engine_name}"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    zh_dir = build_dir / "zh"
    eng = _make_engine(config, engine_name)
    seq_marks = _seq_marks_enabled(config)
    cur_trans = dict(translations)

    _n_files, leftover_ph, spans_by_fidx = await asyncio.to_thread(
        splice_zh_tree,
        base_dir,
        zh_dir,
        scans,
        cur_trans,
        seq_marks=seq_marks,
        callbacks=callbacks,
    )
    splice_lens: dict[int, int] = {
        fidx: len((zh_dir / rel).read_text(encoding="utf-8", errors="replace"))
        for fidx, rel in enumerate(scans)
        if fidx in spans_by_fidx and (zh_dir / rel).is_file()
    }

    eff_prefix = prefix
    if eff_prefix is None:
        eff_prefix = load_prompt_prefix(work_dir / "export-state" / PROMPT_PREFIX_FILE)
    if eff_prefix is None and translator is not None:
        eff_prefix = materialize_prompt_prefix(
            chunk_rows,
            tgt_lang=tgt_lang_name(config.target_lang),
            glossary=glossary,
        )

    if (
        _resid_sweep_enabled(config)
        and translator is not None
        and not isinstance(translator, MockTranslator)
    ):
        try:
            metrics = await sweep_tree(
                zh_dir,
                translator,
                cache=resid_cache if resid_cache is not None else cache,
                prefix=eff_prefix,
                seen_none=seen_none,
            )
            if metrics.get("spans"):
                callbacks.log(
                    f"resid_sweep: {metrics['replaced']}/{metrics['spans']} spans 补译"
                    f"（{metrics['kept_en']} 留原）"
                )
        except Exception:
            callbacks.log("resid_sweep 失败——残英段维持原文")
            log.warning("resid_sweep failed", exc_info=True)

    expect_cjk = bool(cur_trans) and len(chunk_rows) > 0
    callbacks.sink_event("stage", {"stage": "inject"})
    try:
        inject_info = await asyncio.to_thread(
            prepare_build,
            zh_dir,
            main_rel,
            engine_name,
            expect_cjk=expect_cjk,
            seq_marks=seq_marks,
        )
        callbacks.log(f"inject({engine_name}): {inject_info}")
        # prepare_build 会向主文件（及可能的前导/浮体文件）注入内容，立即失效主文件区间缓存
        for fidx, rel in enumerate(scans):
            if rel == main_rel:
                spans_by_fidx.pop(fidx, None)
    except InjectRejectError as e:
        return _EngineBuildOutcome(
            engine=engine_name,
            build_dir=build_dir,
            zh_dir=zh_dir,
            res=None,
            verdict=None,
            inject_rejected=e.reason,
            leftover_ph=leftover_ph,
            en_attempted=en_attempted,
            updated_translations=cur_trans,
        )

    pre_snapshot = await asyncio.to_thread(snapshot_sources, zh_dir)

    en_pdf: Path | None = None
    en_sigs: set[str] = set(existing_en_sigs or ())
    en_done = en_attempted
    pending_en_task = en_prefetch_task
    if existing_en_pdf is not None and await asyncio.to_thread(existing_en_pdf.is_file):
        en_pdf = build_dir / "en.pdf"
        await asyncio.to_thread(shutil.copyfile, existing_en_pdf, en_pdf)
        en_done = True
    elif pending_en_task is not None:
        # 预取任务仍在后台执行：暂不阻塞，让 zh.pdf 与 en.pdf 并行编译
        pass
    elif not en_done and config.compile_en:
        en_done = True
        en_pdf, en_sigs = await asyncio.to_thread(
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
        )

    callbacks.sink_event("stage", {"stage": "compile", "engine": engine_name})
    probe_rep = await asyncio.to_thread(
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

    res, verdict = await asyncio.to_thread(_compile_once)
    _log_probe_diff(probe_rep, res, callbacks)
    precheck_rep: dict[str, Any] | None = None
    logfix_rep: dict[str, Any] | None = None
    fix_outcome: FixOutcome | None = None
    fixloop_summary: dict[str, Any] | None = None
    actions_all: list[dict[str, Any]] = []
    final_flags: list[str] = list(probe_flags)

    if verdict.status != "clean" and policy.fixloop:
        precheck_rep = await asyncio.to_thread(
            precheck_pass, zh_dir, eng, main_rel=main_rel, src_dir=base_dir
        )
        actions_all.extend(precheck_rep.get("actions") or [])
        if precheck_rep.get("actions"):
            res, verdict = await asyncio.to_thread(_compile_once)

    if (
        verdict.status != "clean"
        and policy.logfix
        and not config.share_sourced
        and not precheck_reject(precheck_rep)
        and translator is not None
    ):
        if pending_en_task is not None:
            en_pdf, en_sigs = await _resolve_en_prefetch(pending_en_task, build_dir)
            pending_en_task = None
            en_done = True
        scan_list = [(zh_dir / rel, sres) for rel, sres in scans.items()]
        trans_by_fidx: dict[int, dict[int, str]] = {}
        chunk_ins: dict[str, ChunkIn] = {}
        db_of: dict[str, str] = {}
        for fidx, (rel, sres) in enumerate(scans.items()):
            fmap: dict[int, str] = {}
            for c in sres.chunks:
                db_cid = chunk_db_id(rel, c.span.start, c.span.end)
                key = f"{fidx}:{c.id}"
                db_of[key] = db_cid
                chunk_ins[key] = chunk_to_in(c, chunk_id=key, ph_map=sres.ph_map)
                if db_cid in cur_trans:
                    fmap[c.id] = cur_trans[db_cid]
            trans_by_fidx[fidx] = fmap
        lf_pipe = XlatPipeline(
            translator,
            config=PipelineConfig(
                concurrency=min(4, max(1, config.concurrency)),
                tgt_lang=tgt_lang_name(config.target_lang),
            ),
            glossary=glossary,
            validator=pair_feedback,
            cache=cache,
            prefix=eff_prefix,
        )
        # 若 resid_sweep / prepare_build / precheck_pass 改动了任意扫描文件长度，失效其区间缓存以强制 chunk_spans 重对齐
        for fidx, (rel, _sres) in enumerate(scans.items()):
            if fidx not in spans_by_fidx:
                continue
            p = zh_dir / rel
            if not p.is_file() or len(
                p.read_text(encoding="utf-8", errors="replace")
            ) != splice_lens.get(fidx):
                spans_by_fidx.pop(fidx, None)
        trun = TreeRun(
            scans=scan_list,
            trans=trans_by_fidx,
            chunk_ins=chunk_ins,
            pipe=lf_pipe,
            engine_name=engine_name,
            spans=spans_by_fidx,
        )
        logfix_rep, res, v_lf = await alogfix_round(
            trun,
            zh_dir,
            main_rel,
            res,
            config.logfix_max_chunks,
            recompile=_compile_once,
            checkpoint=lambda: _check_cancelled(callbacks),
            baseline_sigs=en_sigs or None,
            seq_marks=seq_marks,
        )
        callbacks.logfix(logfix_rep)
        callbacks.sink_event("logfix", {"phase": "done", **logfix_rep})
        if v_lf is not None:
            verdict = v_lf
        # 将 logfix 重译或回退的分块同步回 cur_trans
        for key, db_cid in db_of.items():
            fidx_s, ccid_s = key.split(":", 1)
            fidx_i, ccid_i = int(fidx_s), int(ccid_s)
            new_zh = trun.trans.get(fidx_i, {}).get(ccid_i)
            if new_zh is None:
                cur_trans.pop(db_cid, None)
            else:
                cur_trans[db_cid] = new_zh

    if verdict.status != "clean" and policy.fixloop:
        fix_outcome = await asyncio.to_thread(
            run_fixloop,
            zh_dir,
            eng,
            main_rel=main_rel,
            src_dir=base_dir,
            expect_cjk=expect_cjk,
            compile_timeout=config.compile_timeout,
            llm_hook=config.llm_hook if not config.share_sourced else None,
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

    overlay_dir = await asyncio.to_thread(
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

    zh_pdf: Path | None = None
    if res.has_pdf and res.pdf is not None and res.pdf.is_file():
        zh_pdf = build_dir / "zh.pdf"
        shutil.copyfile(res.pdf, zh_pdf)

    return _EngineBuildOutcome(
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
        leftover_ph=leftover_ph,
        en_attempted=en_done,
        en_err_sigs=en_sigs,
        updated_translations=cur_trans,
    )


# ---------------------------------------------------------------- 阶段 4：编译、回退、对齐与发布


async def compile_and_align_revision(  # noqa: C901, PLR0912, PLR0913, PLR0915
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
    translator: Translator | None = None,
    glossary: Glossary | None = None,
    policy: RepairPolicy | None = None,
    prefix: PaperPromptPrefix | None = None,
    cache: Any = None,  # noqa: ANN401 -- 兼容 MutableMapping 或 SegmentCache 鸭子类型
    resid_cache: Any = None,  # noqa: ANN401 -- 残英清扫独立段级缓存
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
        resid_seen_none: set[str] = set()

        attempt = await _build_single_engine(
            base_dir=base_dir,
            work_dir=work_dir,
            rev=rev,
            engine_name=primary_engine,
            main_rel=main_rel,
            scans=scans,
            translations=translations,
            chunk_rows=chunk_rows,
            config=config,
            callbacks=cb,
            translator=translator,
            glossary=glossary,
            policy=pol,
            prefix=prefix,
            cache=cache,
            resid_cache=resid_cache,
            seen_none=resid_seen_none,
            existing_en_pdf=existing_en_pdf,
            existing_en_sigs=existing_en_sigs,
            en_attempted=en_attempted,
            en_prefetch_task=pending_en,
        )
        if pending_en is not None and attempt.en_attempted:
            pending_en = None
        elif pending_en is not None:
            await _cancel_task_safely(pending_en)
            pending_en = None

        fallback_used = False
        winner = attempt
        if _should_fallback_to_xelatex(attempt, candidates):
            cb.log(
                f"cross-engine fallback: {primary_engine} -> xelatex (zero re-translation, reusing base/)"
            )
            xe_attempt = await _build_single_engine(
                base_dir=base_dir,
                work_dir=work_dir,
                rev=rev,
                engine_name="xelatex",
                main_rel=main_rel,
                scans=scans,
                translations=translations,  # 复用同一份译文，零重译
                chunk_rows=chunk_rows,
                config=config,
                callbacks=cb,
                translator=translator,
                glossary=glossary,
                policy=pol,
                prefix=prefix,
                cache=cache,
                resid_cache=resid_cache,
                seen_none=resid_seen_none,
                existing_en_pdf=attempt.en_pdf
                if existing_en_pdf is None
                else existing_en_pdf,
                existing_en_sigs=attempt.en_err_sigs or existing_en_sigs,
                en_attempted=attempt.en_attempted or en_attempted,
            )
            p_rank = (
                VERDICT_RANK.get(attempt.verdict.status, 0)
                if attempt.verdict is not None
                else -1
            )
            x_rank = (
                VERDICT_RANK.get(xe_attempt.verdict.status, 0)
                if xe_attempt.verdict is not None
                else -1
            )
            gate_forced = (
                attempt.fix_outcome is not None
                and attempt.fix_outcome.fallback_engine == "xelatex"
            )
            if (
                x_rank > p_rank
                or (gate_forced and xe_attempt.zh_pdf is not None)
                or (attempt.zh_pdf is None and xe_attempt.zh_pdf is not None)
                or (attempt.zh_pdf is None and xe_attempt.inject_rejected is not None)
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

    if winner.inject_rejected is not None:
        artifacts = await package_build_artifacts(
            rev=rev,
            engine=winner.engine,
            build_dir=winner.build_dir,
            zh_dir=winner.zh_dir,
            en_pdf=winner.en_pdf,
            zh_pdf=None,
            chunk_rows=chunk_rows,
            scans=scans,
            callbacks=cb,
            fix_overlay_dir=winner.fix_overlay_dir,
        )
        if cb.on_publish is not None:
            cb.on_publish(rev, winner.engine, artifacts)
        return RunResult(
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

    # 生成 dual.json 前同步 logfix 的重译与回退结果到分块视图
    effective_rows = []
    for r in chunk_rows:
        cid = str(r["chunk_id"])
        r_copy = dict(r)
        if cid in winner.updated_translations:
            r_copy["status"] = "ok"
            r_copy["translation"] = winner.updated_translations[cid]
        elif r_copy.get("status") == "ok" and cid not in winner.updated_translations:
            r_copy["status"] = "fallback_orig"
            r_copy["translation"] = r_copy.get("src_text")
        effective_rows.append(r_copy)

    # 在胜出构建目录 winner.build_dir 内统一打包最终产物
    artifacts = await package_build_artifacts(
        rev=rev,
        engine=winner.engine,
        build_dir=winner.build_dir,
        zh_dir=winner.zh_dir,
        en_pdf=winner.en_pdf,
        zh_pdf=winner.zh_pdf,
        chunk_rows=effective_rows,
        scans=scans,
        callbacks=cb,
        comp_res=winner.res,
        fix_overlay_dir=winner.fix_overlay_dir,
    )

    # 原子发布回调
    if cb.on_publish is not None:
        cb.on_publish(rev, winner.engine, artifacts)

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
