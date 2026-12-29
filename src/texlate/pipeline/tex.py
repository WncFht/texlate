"""L2 统一 TeX 翻译与编译编排入口（``pipeline/tex.py``）。

供 CLI、Server 与基准测试共享的唯一 TeX 管线编排入口：

1. ``prepare_base`` / ``parse_base``（见 ``tex_base.py``）：准备不可变、引擎无关的 ``base/``
   并解析稳定分块；
2. 经 ``xlat.pipeline.XlatPipeline`` 异步翻译，支持校验、术语表与断点续跑；
3. ``compile_and_align_revision``（见 ``tex_revision.py``）：构建隔离目录
   ``builds/rev-<N>-<eng>-<token>/``，支持跨引擎零重译回退、双语对齐与原子发布。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from texlate.compile.engine import Engine, engine_for
from texlate.compile.judge import judge
from texlate.compile.probe import target_probe
from texlate.compile.texlog import log_text_of
from texlate.core.config import ENV_AUTO_GLOSSARY, ENV_ENV_JUDGE, env_switch
from texlate.pipeline._artifacts import (
    build_dual_and_seqpos,
    build_md_zip,
    ph_frag_map_for_scans,
    splice_zh_tree,
    zip_zh_sources,
)
from texlate.pipeline._overlay import apply_fix_overlay, capture_fix_overlay
from texlate.pipeline.config import (
    PROMPT_PREFIX_FILE,
    PipelineCallbacks,
    RouteRejectError,
    RunConfig,
    RunResult,
    auto_glossary_fn,
    chunk_error_code,
    delivered,
    load_glossary,
    new_usage_meter,
    save_prompt_prefix,
    tgt_lang_name,
    usage_cache_hit_rate,
)
from texlate.pipeline.tex_base import (
    ParseOutcome,
    _safe_probe,
    build_chunk_inputs,
    collect_blocked_env_cids,
    parse_base,
    prepare_base,
)
from texlate.pipeline.tex_revision import (
    compile_and_align_revision,
)
from texlate.xlat.client import ChatClient
from texlate.xlat.hymt import is_hymt
from texlate.xlat.pipeline import (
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

    from texlate.xlat.client import UsageRecord
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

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


def _translator_clients(tr: object) -> list[ChatClient]:
    """收集翻译器下挂的全部 ``ChatClient`` 实例（用于 CLI 用量计量挂载）。"""
    raw = getattr(tr, "clients", None)
    if raw is not None:
        return [c for c in raw if isinstance(c, ChatClient)]
    single = getattr(tr, "client", None)
    return [single] if isinstance(single, ChatClient) else []


def _attach_usage_meter(
    tr: object,
) -> tuple[
    dict[str, Any], list[tuple[ChatClient, Callable[[UsageRecord], None] | None]]
]:
    """向真实翻译器的 ``ChatClient`` 挂载组合 ``usage_sink``，返回计量字典与恢复清单。"""
    usage, sink = new_usage_meter()
    saved: list[tuple[ChatClient, Callable[[UsageRecord], None] | None]] = []
    for client in _translator_clients(tr):
        prev = client.usage_sink
        saved.append((client, prev))
        if prev is None:
            client.usage_sink = sink
        else:

            def _chained(
                rec: UsageRecord,
                _p: Callable[[UsageRecord], None] = prev,
                _s: Callable[[UsageRecord], None] = sink,
            ) -> None:
                _p(rec)
                _s(rec)

            client.usage_sink = _chained
    return usage, saved


def _usage_report_dict(model: str, usage: Mapping[str, Any]) -> dict[str, Any]:
    """将计量字典投影为 CLI JSON 报告的 ``usage`` 摘要对象。"""
    prompt = int(usage.get("prompt_tokens", 0) or 0)
    cached = int(usage.get("cached_tokens", 0) or 0)
    by_stage_raw = usage.get("by_stage")
    by_stage: dict[str, dict[str, Any]] = {}
    if isinstance(by_stage_raw, dict):
        for st, vals in by_stage_raw.items():
            if isinstance(vals, dict):
                by_stage[str(st)] = {
                    **vals,
                    "latency_s": round(float(vals.get("latency_s", 0.0) or 0.0), 3),
                }
    return {
        "model": model,
        "calls": int(usage.get("calls", 0) or 0),
        "prompt_tokens": prompt,
        "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
        "cached_tokens": cached,
        "cache_write_tokens": int(usage.get("cache_write_tokens", 0) or 0),
        "reasoning_tokens": int(usage.get("reasoning_tokens", 0) or 0),
        "truncated_calls": int(usage.get("truncated_calls", 0) or 0),
        "cache_hit_rate": usage_cache_hit_rate(prompt, cached),
        "latency_s": round(float(usage.get("latency_s", 0.0) or 0.0), 3),
        "by_stage": by_stage,
    }


async def run_tex_pipeline(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 完整 L2 TeX 管线编排
    src_dir: Path,
    config: RunConfig,
    *,
    translator: Translator | None = None,
    callbacks: PipelineCallbacks | None = None,
    rev: int = 1,
    state: Any = None,  # noqa: ANN401 -- 兼容 StateStore 或 DBStateBridge 鸭子类型
    cache: Any = None,  # noqa: ANN401 -- 兼容 MutableMapping 或 SegmentCache 鸭子类型
    pre_translations: Mapping[str, str] | None = None,
) -> RunResult:
    """L2 统一 TeX 全流程：``src -> base/ -> parse -> translate -> builds/rev-N-eng/ -> publish``。"""
    cb = callbacks or PipelineCallbacks()
    work_dir = config.work_dir
    work_dir.mkdir(parents=True, exist_ok=True)
    base_dir = work_dir / "base"

    # 1. 准备不可变、引擎无关的 base/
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

    # 2. 引擎无关源码解析
    parsed = await asyncio.to_thread(
        parse_base,
        base_dir,
        main_rel,
        front_matter=config.front_matter,
        callbacks=cb,
    )
    cb.stage("parsing", "解析完成", 25)

    # 3. 翻译阶段（共享缓存命中时直接复用 pre_translations）
    tr = translator if translator is not None else MockTranslator()
    usage, saved_sinks = (
        _attach_usage_meter(tr)
        if not isinstance(tr, MockTranslator)
        else (new_usage_meter()[0], [])
    )
    glossary = _load_glossary(base_dir, config, cb)
    translations: dict[str, str] = {}
    chunk_rows = parsed.chunk_rows
    frozen_prefix: PaperPromptPrefix | None = None

    try:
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

            # 译前未知环境判定：被拦截环境直接跳过翻译，不白烧 token
            specialized = is_hymt(getattr(tr, "model", "") or config.model or "")
            ej_on = not specialized and env_switch(
                ENV_ENV_JUDGE, explicit=config.env_judge, default=False
            )
            blocked_cids = (
                await collect_blocked_env_cids(parsed.scans, tr) if ej_on else set()
            )
            inputs = build_chunk_inputs(
                chunk_rows, parsed.scans, blocked_cids=blocked_cids
            )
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
                    target_lang=config.target_lang,
                )
            ag_on = not specialized and env_switch(
                ENV_AUTO_GLOSSARY, explicit=config.auto_glossary, default=False
            )
            client = getattr(tr, "client", None)
            ag_fn = (
                auto_glossary_fn(
                    client,
                    config.model or getattr(tr, "model", ""),
                    reasoning_effort=str(getattr(tr, "reasoning_effort", "") or ""),
                )
                if ag_on and client is not None
                else None
            )
            done_count = 0

            def _on_chunk_result(res_c: ChunkResult) -> None:
                nonlocal done_count
                done_count += 1
                cb.sink_event(
                    "translate",
                    {"phase": "chunk", "done": done_count, "status": res_c.status},
                )
                if cb.on_chunk_result is not None:
                    cb.on_chunk_result(res_c)

            pipe = XlatPipeline(
                tr,
                config=PipelineConfig(
                    concurrency=config.concurrency,
                    tgt_lang=tgt_lang_name(config.target_lang),
                    auto_glossary_fn=ag_fn,
                    context_guidance=config.context_guidance,
                ),
                glossary=glossary,
                state=state_store,
                validator=pair_feedback,
                cache=cache,
                on_result=_on_chunk_result,
            )
            cb.sink_event("translate", {"phase": "start", "total": len(inputs)})
            results: list[ChunkResult] = await pipe.run(inputs) if inputs else []
            frozen_prefix = pipe.prefix
            if frozen_prefix is not None:
                with contextlib.suppress(OSError):
                    save_prompt_prefix(
                        work_dir / "export-state" / PROMPT_PREFIX_FILE, frozen_prefix
                    )
            by_cid = {r.chunk_id: r for r in results}
            for row in chunk_rows:
                cid = str(row["chunk_id"])
                if cid in blocked_cids:
                    row["status"] = "fallback_orig"
                    row["translation"] = row["src_text"]
                    row["error_code"] = "env_judge"
                    continue
                res_c = by_cid.get(cid)
                if res_c is not None and delivered(res_c.status, res_c.translation):
                    translations[cid] = res_c.translation
                    row["status"] = "ok"
                    row["translation"] = res_c.translation
                    if res_c.sent_groups is not None:
                        row["sent_groups"] = res_c.sent_groups
                elif res_c is not None:
                    row["status"] = (
                        "fallback_orig" if res_c.status == "skipped" else "failed"
                    )
                    row["translation"] = res_c.translation or row["src_text"]
                    row["error_code"] = chunk_error_code(res_c)
            cb.sink_event(
                "translate",
                {
                    "phase": "done",
                    "chunks": len(chunk_rows),
                    "ok": len(translations),
                    "failed": len(chunk_rows) - len(translations),
                },
            )
            cb.stage("translating", "翻译完成", 85)

        # 4. 隔离修订版编译 + 跨引擎零重译回退 + 对齐 + 原子发布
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
            prefix=frozen_prefix,
            cache=cache,
        )
    finally:
        for client, prev_sink in saved_sinks:
            client.usage_sink = prev_sink

    result.stats["normalize"] = norm_stats
    result.stats["support_files"] = parsed.support_files
    result.stats["fault_files"] = parsed.fault_files
    result.report["work"] = str(work_dir)
    result.report["normalize"] = norm_stats
    translations = result.stats.get("updated_translations", translations)
    result.report["translate"] = {
        "chunks": len(chunk_rows),
        "ok": len(translations),
        "failed": len(chunk_rows) - len(translations),
    }
    if usage["calls"] > 0:
        usage_model = str(config.model or getattr(tr, "model", "") or "")
        usage_summary = _usage_report_dict(usage_model, usage)
        result.stats["usage"] = usage_summary
        result.report["usage"] = usage_summary
    return result


def base_condition(
    work: Path,
    eng_name: str,
    main_rel: str,
    timeout: float,
    *,
    engine_factory: Callable[[str], Engine] | None = None,
) -> dict[str, Any]:
    """直接编译未翻译源码树（用于基准测试归因对照）。"""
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
