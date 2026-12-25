"""Unified L2 ``pipeline.tex`` — THE single TeX translation & compilation pipeline.

Shared by CLI, Server, and Bench with zero semantic drift:

1. Immutable engine-agnostic ``base/``: runs ONLY ``compile.prepare.prepare_common()``
   — never bakes engine-specific ``fontspec``/``xeCJK``/``ctex`` or anchor patches into ``base/``.
2. Stable ``latex.api.scan_tex_tree`` parse -> engine-independent chunks.
3. ``xlat.pipeline.XlatPipeline`` translation (with ``validate``, ``glossary``/``autogloss``,
   ``StateStore`` ``state.jsonl``).
4. Isolated revision builds ``builds/rev-<N>-<eng>/``:
   - Materializes from immutable ``base/`` with per-engine anchors
     (``pdfliteral`` for ``hjfy-pdflatex``, ``xdvipdfmx`` for ``xelatex``).
   - Runs ``prepare_build``, ``compile``, ``precheck_pass``, ``pipeline.logfix``, ``run_fixloop``.
   - Captures applied fixes into ``builds/rev-<N>-<eng>/fix-overlay/``.
   - **Zero-retranslation cross-engine fallback**: if ``hjfy-pdflatex`` hits ``fontspec`` /
     missing CJK glyph / SIGSEGV / unrecoverable failure, builds ``builds/rev-<N>-xelatex/``
     from the exact same ``base/`` + translated chunks with ZERO re-translation.
   - Computes ``dual.json`` and ``seqpos.json`` (via ``compile.align.seqpos_for_build``)
     inside the build directory.
   - Invokes atomic ``callbacks.on_publish(rev, engine, artifacts)``.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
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
from texlate.compile.mainfile import classify_no_main, find_main_tex
from texlate.compile.prepare import prepare_common
from texlate.compile.probe import deps_diff, target_probe
from texlate.core.config import (
    ENV_AUTO_GLOSSARY,
    ENV_ENV_JUDGE,
    ENV_NO_RESID_SWEEP,
    ENV_NO_SEQ_MARKS,
    env_flag,
    env_switch,
)
from texlate.core.fs import safe_resolve
from texlate.core.texlog import log_text_of
from texlate.latex.api import scan_tex_tree
from texlate.pipeline._artifacts import (
    build_dual_and_seqpos,
    build_md_zip,
    compile_en_pdf,
    ph_frag_map_for_scans,
    splice_zh_tree,
    zip_zh_sources,
)
from texlate.pipeline._overlay import (
    apply_fix_overlay,
    capture_fix_overlay,
    snapshot_sources,
)
from texlate.pipeline.config import (
    BuildArtifacts,
    PipelineCallbacks,
    RepairPolicy,
    RouteRejectError,
    RunConfig,
    RunResult,
    StageError,
    auto_glossary_fn,
    chunk_db_id,
    default_front_matter,
    delivered,
    load_glossary,
    precheck_reject,
    reject_verdict,
    tgt_lang_name,
)
from texlate.pipeline.logfix import (
    VERDICT_RANK,
    TreeRun,
    alogfix_round,
    fixloop_cell_parts,
    judge_unknown_envs,
    merge_flags,
)
from texlate.xlat.pipeline import (
    ChunkIn,
    ChunkResult,
    MockTranslator,
    PipelineConfig,
    XlatPipeline,
    chunk_to_in,
)
from texlate.xlat.prompts import normalize_kind
from texlate.xlat.resid import sweep_tree
from texlate.xlat.state import StateStore
from texlate.xlat.validate import pair_feedback

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.latex.model import ScanResult
    from texlate.latex.reconstruct import AnchorStyle
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- helpers


def _check_cancelled(cb: PipelineCallbacks) -> None:
    if cb.cancelled():
        raise asyncio.CancelledError


def _make_engine(config: RunConfig, name: str) -> Engine:
    if config.engine_factory is not None:
        return config.engine_factory(name)
    return engine_for(name)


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


# ---------------------------------------------------------------- stage 1: engine-agnostic base/


def prepare_base(
    src_dir: Path,
    base_dir: Path,
    *,
    main_override: str = "",
    callbacks: PipelineCallbacks | None = None,
) -> tuple[str, dict[str, Any]]:
    """Create immutable engine-agnostic ``base/`` from ``src_dir``.

    Runs ONLY ``compile.prepare.prepare_common()`` — NEVER bakes engine-specific
    ``fontspec``/``xeCJK``/``ctex``/anchor patches into ``base/``.
    """
    cb = callbacks or PipelineCallbacks()
    _check_cancelled(cb)
    if base_dir.exists():
        shutil.rmtree(base_dir)
    shutil.copytree(src_dir, base_dir)
    if main_override:
        base_r = base_dir.resolve()
        cand = safe_resolve(base_dir / main_override)
        if cand is None or not cand.is_relative_to(base_r):
            code = "parse"
            msg = f"main override 越出工程目录: {main_override}"
            raise StageError(code, msg, retryable=False, stage="parsing")
        if not cand.is_file():
            code = "parse"
            msg = f"main override 不存在: {main_override}"
            raise StageError(code, msg, retryable=False, stage="parsing")
        main_rel = cand.relative_to(base_r).as_posix()
    else:
        main = find_main_tex(base_dir)
        if main is None:
            sub = classify_no_main(base_dir)
            msg = f"no main tex:{sub}" if sub else "no main tex"
            raise RouteRejectError(msg)
        main_rel = main.relative_to(base_dir).as_posix()

    stats = prepare_common(base_dir, main_rel).to_dict()
    cb.log(f"normalize: {stats}")
    cb.sink_event("stage", {"stage": "normalize"})
    return main_rel, stats


# ---------------------------------------------------------------- stage 2: parse base/


@dataclass(slots=True)
class ParseOutcome:
    """Engine-agnostic scan output over immutable ``base/``."""

    scans: dict[str, ScanResult]
    chunk_rows: list[dict[str, Any]]
    support_files: list[str]
    fault_files: list[str]
    unreachable: list[str]


def parse_base(
    base_dir: Path,
    main_rel: str,
    *,
    front_matter: frozenset[str] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> ParseOutcome:
    """Parse immutable ``base/`` into stable engine-agnostic chunks."""
    cb = callbacks or PipelineCallbacks()
    fm = default_front_matter() if front_matter is None else front_matter
    tree = scan_tex_tree(
        base_dir,
        main=(base_dir / main_rel) if main_rel else None,
        on_file=lambda _p: _check_cancelled(cb),
        front_matter=fm,
    )
    for rel in tree.unreachable:
        cb.log(f"parse skip {rel}: unreachable from main")
    fault_files: list[str] = []
    for rel, exc in tree.fault:
        fault_files.append(rel)
        cb.log(f"parse skip {rel}: {exc}")
    rows: list[dict[str, Any]] = []
    scans: dict[str, ScanResult] = {}
    for _f, rel, res in tree.parsed:
        scans[rel] = res
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            rows.append(
                {
                    "seq": len(rows),
                    "chunk_id": cid,
                    "src_file": rel,
                    "byte_start": c.span.start,
                    "byte_end": c.span.end,
                    "kind": normalize_kind(c.context),
                    "src_text": c.content,
                    "status": "pending",
                    "translation": None,
                }
            )
    return ParseOutcome(
        scans=scans,
        chunk_rows=rows,
        support_files=list(tree.support),
        fault_files=fault_files,
        unreachable=list(tree.unreachable),
    )


# ---------------------------------------------------------------- probe helpers


def _safe_probe(
    work: Path,
    main_rel: str,
    cb: PipelineCallbacks,
    *,
    engine_name: str = "",
    deps_index: Any = None,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    try:
        rep = target_probe(work, main_rel, deps_index=deps_index)
    except Exception as e:  # noqa: BLE001
        cb.log(f"probe crashed: {e}")
        return None
    n_tl = sum(1 for d in rep.deps if d.resolved == "tl_pkg")
    n_miss = len(rep.missing)
    parts = [f"deps={len(rep.deps)}", f"tl_pkg={n_tl}", f"missing={n_miss}"]
    if rep.flags:
        parts.append(f"flags={','.join(rep.flags)}")
    if rep.prefer_engine:
        parts.append(f"prefer_engine={rep.prefer_engine}")
    cb.log("probe: " + " ".join(parts))
    if rep.missing:
        cb.log("probe missing: " + ", ".join(rep.missing))
    if rep.tl_packages:
        cb.log("probe tl_pkg: " + ", ".join(rep.tl_packages))
    if rep.prefer_engine and engine_name and rep.prefer_engine != engine_name:
        cb.log(
            f"probe prefer_engine={rep.prefer_engine} 与当前引擎 {engine_name} 不一致"
        )
    return rep


def _log_probe_diff(probe_rep: Any, res: CompRes, cb: PipelineCallbacks) -> None:  # noqa: ANN401
    if probe_rep is None:
        return
    diff = deps_diff(probe_rep.inputs, res.deps)
    if not diff.authoritative:
        cb.log("probe diff: 差分不可判（引擎未产出依赖集）")
        return
    cb.log(
        f"probe diff: seen={len(diff.seen)} unread={len(diff.unseen)}"
        f" undeclared={len(diff.extra)}"
    )
    if probe_rep.missing:
        status = [
            f"{m}={'recorded' if diff.saw(m) else 'unseen'}"
            for m in probe_rep.missing
        ]
        cb.log("probe missing check: " + ", ".join(status))


# ---------------------------------------------------------------- single-engine build attempt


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
    en_err_sigs: set[str] = field(default_factory=set)
    updated_translations: dict[str, str] = field(default_factory=dict)


def _should_fallback_to_xelatex(
    attempt: _EngineBuildOutcome, candidate_engines: Sequence[str]
) -> bool:
    if attempt.engine != "hjfy-pdflatex" or "xelatex" not in candidate_engines:
        return False
    if attempt.inject_rejected is not None:
        return False
    return bool(
        (attempt.fix_outcome is not None and attempt.fix_outcome.fallback_engine == "xelatex")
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
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
) -> _EngineBuildOutcome:
    """Build isolated ``builds/rev-<rev>-<engine_name>/`` from immutable ``base/``."""
    build_dir = work_dir / "builds" / f"rev-{rev}-{engine_name}"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    zh_dir = build_dir / "zh"
    eng = _make_engine(config, engine_name)
    seq_marks = _seq_marks_enabled(config)
    cur_trans = dict(translations)

    eng_mark_style: AnchorStyle = (
        "xdvipdfmx" if getattr(eng, "mark_style", "pdfliteral") == "xdvipdfmx" else "pdfliteral"
    )
    _n_files, leftover_ph, spans_by_fidx = await asyncio.to_thread(
        splice_zh_tree,
        base_dir,
        zh_dir,
        scans,
        cur_trans,
        mark_style=eng_mark_style,
        seq_marks=seq_marks,
        callbacks=callbacks,
    )

    if _resid_sweep_enabled(config) and translator is not None and not isinstance(
        translator, MockTranslator
    ):
        try:
            metrics = await sweep_tree(zh_dir, translator)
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
            prepare_build, zh_dir, main_rel, engine_name, expect_cjk=expect_cjk
        )
        callbacks.log(f"inject({engine_name}): {inject_info}")
    except InjectRejectError as e:
        return _EngineBuildOutcome(
            engine=engine_name,
            build_dir=build_dir,
            zh_dir=zh_dir,
            res=None,
            verdict=None,
            inject_rejected=e.reason,
            leftover_ph=leftover_ph,
            updated_translations=cur_trans,
        )

    pre_snapshot = await asyncio.to_thread(snapshot_sources, zh_dir)

    en_pdf: Path | None = None
    en_sigs: set[str] = set(existing_en_sigs or ())
    if existing_en_pdf is not None and await asyncio.to_thread(existing_en_pdf.is_file):
        en_pdf = build_dir / "en.pdf"
        await asyncio.to_thread(shutil.copyfile, existing_en_pdf, en_pdf)
    elif config.compile_en:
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

    def _compile_once(extra_flags: Sequence[str] | None = None) -> tuple[CompRes, Verdict]:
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
        )
        trun = TreeRun(
            scans=scan_list,
            trans=trans_by_fidx,
            chunk_ins=chunk_ins,
            pipe=lf_pipe,
            engine_name=engine_name,
            mark_style=eng.mark_style,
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
        callbacks.sink_event("logfix", logfix_rep)
        if v_lf is not None:
            verdict = v_lf
        # Sync any retranslated or reverted chunks back to cur_trans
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
        callbacks.sink_event("fixloop", fixloop_summary)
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
        en_err_sigs=en_sigs,
        updated_translations=cur_trans,
    )


# ---------------------------------------------------------------- stage 4: compile, fallback, align & publish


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
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
) -> RunResult:
    """Compile isolated ``builds/rev-<rev>-<eng>/`` with zero-retranslation cross-engine fallback.

    If primary ``hjfy-pdflatex`` hits ``fontspec`` / missing CJK glyph / SIGSEGV / unrecoverable
    compile failure and ``xelatex`` is in route candidates, immediately builds
    ``builds/rev-<rev>-xelatex/`` from the exact same immutable ``base/`` and already-translated
    chunks (ZERO re-translation!).
    """
    cb = callbacks or PipelineCallbacks()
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
        existing_en_pdf=existing_en_pdf,
        existing_en_sigs=existing_en_sigs,
    )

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
            translations=translations,  # Exact same translations — ZERO re-translation!
            chunk_rows=chunk_rows,
            config=config,
            callbacks=cb,
            translator=translator,
            glossary=glossary,
            policy=pol,
            existing_en_pdf=attempt.en_pdf if existing_en_pdf is None else existing_en_pdf,
            existing_en_sigs=attempt.en_err_sigs or existing_en_sigs,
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
        ):
            winner = xe_attempt
            fallback_used = True
            if winner.fixloop_summary is None:
                winner.fixloop_summary = {}
            winner.fixloop_summary["cross_engine"] = {
                "from": primary_engine,
                "to": "xelatex",
                "adopted": True,
                "status": xe_attempt.verdict.status if xe_attempt.verdict else "fail",
            }

    if winner.fixloop_summary is not None:
        cb.fixloop(winner.fixloop_summary)

    if winner.inject_rejected is not None:
        zh_zip = await asyncio.to_thread(
            zip_zh_sources,
            winner.zh_dir,
            winner.build_dir / "zh-src.zip",
            should_cancel=cb.should_cancel,
        )
        dual_path, _ = await asyncio.to_thread(
            build_dual_and_seqpos,
            winner.build_dir,
            en_pdf=winner.en_pdf,
            zh_pdf=None,
            chunk_rows=chunk_rows,
            scans=scans,
            zh_dir=winner.zh_dir,
            callbacks=cb,
        )
        md_zip = await asyncio.to_thread(build_md_zip, winner.build_dir, chunk_rows)
        files_map: dict[str, Path] = {"zh_src_zip": zh_zip, "dual_json": dual_path}
        if winner.en_pdf is not None:
            files_map["en_pdf"] = winner.en_pdf
        if md_zip is not None:
            files_map["md_zip"] = md_zip
        artifacts = BuildArtifacts(
            rev=rev,
            engine=winner.engine,
            build_dir=winner.build_dir,
            en_pdf=winner.en_pdf,
            zh_src_zip=zh_zip,
            dual_json=dual_path,
            md_zip=md_zip,
            fix_overlay_dir=winner.fix_overlay_dir,
            files=files_map,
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

    # Package final build artifacts inside winner.build_dir
    zh_zip = await asyncio.to_thread(
        zip_zh_sources,
        winner.zh_dir,
        winner.build_dir / "zh-src.zip",
        should_cancel=cb.should_cancel,
    )
    compile_log: Path | None = None
    if winner.res is not None:
        compile_log = winner.build_dir / "compile.log"
        compile_log.write_text(log_text_of(winner.res), encoding="utf-8", newline="")

    # Update chunk_rows view with any logfix retranslations/reverts before dual.json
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

    dual_path, seqpos_path = await asyncio.to_thread(
        build_dual_and_seqpos,
        winner.build_dir,
        en_pdf=winner.en_pdf,
        zh_pdf=winner.zh_pdf,
        chunk_rows=effective_rows,
        scans=scans,
        zh_dir=winner.zh_dir,
        callbacks=cb,
    )
    md_zip: Path | None = None
    if winner.zh_pdf is None:
        md_zip = await asyncio.to_thread(build_md_zip, winner.build_dir, effective_rows)

    files_map = {"zh_src_zip": zh_zip, "dual_json": dual_path}
    if winner.en_pdf is not None:
        files_map["en_pdf"] = winner.en_pdf
    if winner.zh_pdf is not None:
        files_map["zh_pdf"] = winner.zh_pdf
    if compile_log is not None:
        files_map["compile_log"] = compile_log
    if md_zip is not None:
        files_map["md_zip"] = md_zip

    artifacts = BuildArtifacts(
        rev=rev,
        engine=winner.engine,
        build_dir=winner.build_dir,
        en_pdf=winner.en_pdf,
        zh_pdf=winner.zh_pdf,
        zh_src_zip=zh_zip,
        dual_json=dual_path,
        seqpos_json=seqpos_path,
        compile_log=compile_log,
        md_zip=md_zip,
        fix_overlay_dir=winner.fix_overlay_dir,
        files=files_map,
    )

    # Atomic publish callback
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


# ---------------------------------------------------------------- full TeX pipeline entrypoint


def _load_glossary(base_dir: Path, config: RunConfig, cb: PipelineCallbacks) -> Glossary | None:
    if config.glossary is not None:
        return config.glossary
    return load_glossary(
        base_dir,
        gpath=config.glossary_path,
        gdir=config.glossary_dir,
        categories=config.categories,
        on_warning=cb.warning,
        on_error=lambda e: cb.log(f"glossary load failed: {e}"),
    )


async def run_tex_pipeline(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- full L2 TeX pipeline
    src_dir: Path,
    config: RunConfig,
    *,
    translator: Translator | None = None,
    callbacks: PipelineCallbacks | None = None,
    rev: int = 1,
    state: Any = None,  # noqa: ANN401 -- StateStore or DBStateBridge duck type
    cache: Any = None,  # noqa: ANN401 -- MutableMapping or SegmentCache duck type
    pre_translations: Mapping[str, str] | None = None,
) -> RunResult:
    """Full unified L2 TeX pipeline: ``src -> base/ -> parse -> translate -> builds/rev-N-eng/ -> publish``."""
    cb = callbacks or PipelineCallbacks()
    work_dir = config.work_dir
    work_dir.mkdir(parents=True, exist_ok=True)
    base_dir = work_dir / "base"

    # 1. Immutable engine-agnostic base/
    cb.stage("parsing", "规范化源工程", 10)
    try:
        main_rel, norm_stats = await asyncio.to_thread(
            prepare_base,
            src_dir,
            base_dir,
            main_override=config.main_override,
            callbacks=cb,
        )
    except RouteRejectError as e:
        return RunResult(
            status="partial",
            reject_at="route",
            reject_code="route_reject",
            reject_reason=str(e),
            report={"work": str(work_dir), "status": "partial", "reject_at": "route", "reason": str(e)},
        )

    # 2. Engine-agnostic parse
    parsed = await asyncio.to_thread(
        parse_base,
        base_dir,
        main_rel,
        front_matter=config.front_matter,
        callbacks=cb,
    )
    cb.stage("parsing", "解析完成", 25)

    # 3. Translate (or adopt pre_translations for share-sourced runs)
    tr = translator if translator is not None else MockTranslator()
    glossary = _load_glossary(base_dir, config, cb)
    translations: dict[str, str] = {}
    chunk_rows = parsed.chunk_rows

    if pre_translations is not None:
        for r in chunk_rows:
            cid = str(r["chunk_id"])
            if cid in pre_translations:
                translations[cid] = pre_translations[cid]
                r["status"] = "ok"
                r["translation"] = pre_translations[cid]
            else:
                r["status"] = "fallback_orig"
                r["translation"] = r["src_text"]
    elif chunk_rows:
        cb.stage("translating", "翻译中", 25)
        cb.sink_event("stage", {"stage": "translate"})
        frag_of = ph_frag_map_for_scans(parsed.scans)
        inputs = [
            ChunkIn(
                chunk_id=str(r["chunk_id"]),
                content=str(r["src_text"]),
                kind=str(r["kind"]),
                ph_fragments=frag_of.get(str(r["chunk_id"])),
            )
            for r in chunk_rows
        ]
        state_store = state
        if state_store is None:
            model_name = (
                config.model
                or getattr(tr, "model", None)
                or getattr(tr, "_model", None)
                or type(tr).__name__
            )
            state_store = StateStore(
                work_dir / "state",
                model=str(model_name),
                pipeline_version="pipeline-v2",
            )
        ag_on = env_switch(ENV_AUTO_GLOSSARY, explicit=config.auto_glossary, default=False)
        client = getattr(tr, "client", None)
        ag_fn = (
            auto_glossary_fn(client, config.model or getattr(tr, "model", ""))
            if ag_on and client is not None
            else None
        )
        pipe = XlatPipeline(
            tr,
            config=PipelineConfig(
                concurrency=config.concurrency,
                tgt_lang=tgt_lang_name(config.target_lang),
                auto_glossary_fn=ag_fn,
            ),
            glossary=glossary,
            state=state_store,
            validator=pair_feedback,
            cache=cache,
            on_result=cb.on_chunk_result,
        )
        results: list[ChunkResult] = await pipe.run(inputs)
        by_cid = {r.chunk_id: r for r in results}
        for row in chunk_rows:
            cid = str(row["chunk_id"])
            res_c = by_cid.get(cid)
            if res_c is not None and delivered(res_c.status, res_c.translation):
                translations[cid] = res_c.translation
                row["status"] = "ok"
                row["translation"] = res_c.translation
            elif res_c is not None:
                row["status"] = "fallback_orig" if res_c.status == "skipped" else "failed"
                row["translation"] = res_c.translation or row["src_text"]
        cb.sink_event(
            "translate",
            {
                "chunks": len(chunk_rows),
                "ok": len(translations),
                "failed": len(chunk_rows) - len(translations),
            },
        )
        cb.stage("translating", "翻译完成", 85)

        # Optional env_judge filter for unknown envs
        ej_on = env_switch(ENV_ENV_JUDGE, explicit=config.env_judge, default=False)
        if ej_on and not isinstance(tr, MockTranslator) and translations:
            samples: dict[str, str] = {}
            for res in parsed.scans.values():
                for c in res.chunks:
                    if c.env and c.env not in samples:
                        samples[c.env] = c.content
            if samples:
                verdicts = await judge_unknown_envs(samples, tr)
                blocked_envs = {e for e, ok in verdicts.items() if not ok}
                if blocked_envs:
                    for rel, sres in parsed.scans.items():
                        for c in sres.chunks:
                            if c.env in blocked_envs:
                                translations.pop(chunk_db_id(rel, c.span.start, c.span.end), None)

    # 4. Isolated per-engine revision build + zero-retranslation fallback + align + atomic publish
    cb.stage("compiling", "编译", 90)
    result = await compile_and_align_revision(
        base_dir=base_dir,
        work_dir=work_dir,
        rev=rev,
        main_rel=main_rel,
        scans=parsed.scans,
        translations=translations,
        chunk_rows=chunk_rows,
        config=config,
        callbacks=cb,
        translator=tr,
        glossary=glossary,
    )
    result.stats["normalize"] = norm_stats
    result.stats["support_files"] = parsed.support_files
    result.stats["fault_files"] = parsed.fault_files
    result.report["work"] = str(work_dir)
    result.report["normalize"] = norm_stats
    result.report["translate"] = {
        "chunks": len(chunk_rows),
        "ok": len(translations),
        "failed": len(chunk_rows) - len(translations),
    }
    return result


def run_tex_pipeline_sync(  # noqa: PLR0913 -- clean sync CLI/bench entrypoint
    work: Path,
    engine_opt: str = "auto",
    timeout: float = 240.0,
    *,
    translator: Translator | None = None,
    env_judge: bool | None = None,
    logfix_on: bool | None = None,
    fixloop_on: bool | None = None,
    logfix_max_chunks: int = 10,
    front_matter: frozenset[str] | None = None,
    engine_factory: Callable[[str], Engine] | None = None,
    sink: Any = None,  # noqa: ANN401 -- ReportSink
) -> dict[str, Any]:
    """Run the unified TeX pipeline synchronously for CLI ``texlate run`` and bench.

    Drives ``run_tex_pipeline`` with immutable ``base/``, isolated ``builds/rev-1-<eng>/``,
    and zero-retranslation cross-engine fallback.
    """
    src_copy = work / "_src_input"
    if not src_copy.exists():
        src_copy.mkdir(parents=True, exist_ok=True)
        for item in list(work.iterdir()):
            if item.name in ("_src_input", "base", "builds", "state"):
                continue
            dst = src_copy / item.name
            if item.is_dir():
                shutil.copytree(item, dst)
            else:
                shutil.copy2(item, dst)
    cfg = RunConfig(
        work_dir=work,
        engine=engine_opt,
        compile_timeout=timeout,
        env_judge=env_judge,
        logfix_on=logfix_on,
        fixloop_on=fixloop_on,
        logfix_max_chunks=logfix_max_chunks,
        front_matter=front_matter,
        compile_en=False,
        engine_factory=engine_factory,
    )
    cb = PipelineCallbacks(sink=sink) if sink is not None else PipelineCallbacks()
    res = asyncio.run(run_tex_pipeline(src_copy, cfg, translator=translator, callbacks=cb))
    return res.report


def base_condition(
    work: Path,
    eng_name: str,
    main_rel: str,
    timeout: float,
    *,
    engine_factory: Callable[[str], Engine] | None = None,
) -> dict[str, Any]:
    """Compile untranslated source tree directly (bench attribution baseline)."""
    eng = engine_factory(eng_name) if engine_factory is not None else engine_for(eng_name)
    probe_rep = _safe_probe(work, main_rel, PipelineCallbacks())
    flags = [str(f) for f in (probe_rep.flags if probe_rep else [])]
    res = eng.compile(
        work, main_rel, timeout=timeout, sandbox=True, flags=flags or None
    )
    v = judge(res, expect_cjk=False, log_text=log_text_of(res))
    return {
        "engine": eng_name,
        "status": v.status,
        "verdict": {
            "status": v.status,
            "category": v.category,
            "n_errors": v.n_errors,
            "reasons": list(v.reasons),
            "notes": list(v.notes),
        },
        "pdf": res.has_pdf,
        "seconds": round(res.seconds, 2),
    }


__all__ = [
    "ParseOutcome",
    "apply_fix_overlay",
    "base_condition",
    "build_dual_and_seqpos",
    "build_md_zip",
    "capture_fix_overlay",
    "compile_and_align_revision",
    "engine_for",
    "parse_base",
    "ph_frag_map_for_scans",
    "prepare_base",
    "run_tex_pipeline",
    "run_tex_pipeline_sync",
    "splice_zh_tree",
    "zip_zh_sources",
]
