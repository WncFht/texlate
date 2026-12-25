"""L2 统一 TeX 翻译与编译编排入口（``pipeline/tex.py``）。

供 CLI、Server 与基准测试共享的唯一 TeX 管线编排入口：

1. ``prepare_base`` / ``parse_base``（见 ``tex_base.py``）：准备不可变、引擎无关的 ``base/``
   并解析稳定分块；
2. 经 ``xlat.pipeline.XlatPipeline`` 异步翻译，支持校验、术语表与断点续跑；
3. ``compile_and_align_revision``（见 ``tex_compile.py``）：构建隔离目录
   ``builds/rev-<N>-<eng>/``，支持跨引擎零重译回退、双语对齐与原子发布。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from texlate.compile.engine import Engine, engine_for
from texlate.compile.judge import judge
from texlate.compile.probe import target_probe
from texlate.core.config import ENV_AUTO_GLOSSARY, ENV_ENV_JUDGE, env_switch
from texlate.core.texlog import log_text_of
from texlate.pipeline._artifacts import (
    build_dual_and_seqpos,
    build_md_zip,
    ph_frag_map_for_scans,
    splice_zh_tree,
    zip_zh_sources,
)
from texlate.pipeline._overlay import apply_fix_overlay, capture_fix_overlay
from texlate.pipeline.config import (
    PipelineCallbacks,
    RouteRejectError,
    RunConfig,
    RunResult,
    auto_glossary_fn,
    chunk_db_id,
    delivered,
    load_glossary,
    tgt_lang_name,
)
from texlate.pipeline.logfix import judge_unknown_envs
from texlate.pipeline.tex_base import (
    ParseOutcome,
    _safe_probe,
    parse_base,
    prepare_base,
)
from texlate.pipeline.tex_compile import (
    compile_and_align_revision,
)
from texlate.xlat.pipeline import (
    ChunkIn,
    ChunkResult,
    MockTranslator,
    PipelineConfig,
    XlatPipeline,
)
from texlate.xlat.state import StateStore
from texlate.xlat.validate import pair_feedback

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)


def _load_glossary(
    base_dir: Path, config: RunConfig, cb: PipelineCallbacks
) -> Glossary | None:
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
            report={
                "work": str(work_dir),
                "status": "partial",
                "reject_at": "route",
                "reason": str(e),
            },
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
        ag_on = env_switch(
            ENV_AUTO_GLOSSARY, explicit=config.auto_glossary, default=False
        )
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
                row["status"] = (
                    "fallback_orig" if res_c.status == "skipped" else "failed"
                )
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
                                translations.pop(
                                    chunk_db_id(rel, c.span.start, c.span.end), None
                                )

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


def base_condition(
    work: Path,
    eng_name: str,
    main_rel: str,
    timeout: float,
    *,
    engine_factory: Callable[[str], Engine] | None = None,
) -> dict[str, Any]:
    """Compile untranslated source tree directly (bench attribution baseline)."""
    eng = (
        engine_factory(eng_name) if engine_factory is not None else engine_for(eng_name)
    )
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
    "splice_zh_tree",
    "target_probe",
    "zip_zh_sources",
]
