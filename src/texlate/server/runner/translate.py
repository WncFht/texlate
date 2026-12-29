"""翻译阶段执行器：块级并发翻译、共享包对账、未知环境判定与日志修复同步。"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any, Final, cast

from texlate.core.config import ENV_ENV_JUDGE, env_flag, opt_switch
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.mock import MockTranslator
from texlate.llm.protocol.adapters import adapter_for
from texlate.llm.types import ChunkResult, PipelineConfig
from texlate.llm.validate import pair_feedback
from texlate.pipeline.config import (
    PROMPT_PREFIX_FILE,
    chunk_error_code,
    context_guidance_of,
    save_prompt_prefix,
    tgt_lang_name,
)
from texlate.pipeline.share import reconcile_share_chunks
from texlate.pipeline.tex.base import build_chunk_inputs, collect_blocked_env_cids
from texlate.server.runner.state import (
    PROGRESS,
    DBStateBridge,
    NullSegmentCache,
    RunContext,
    Secrets,
    SegmentCache,
    flush_chunk_updates,
    make_segment_cache,
)
from texlate.server.runner.translators import (
    aclose_translator,
    attach_usage_sinks,
    drain_usage_meter,
    new_usage_meter,
    resolve_translator,
)
from texlate.server.store import FAILED_DB, PIPE_TO_DB, row_json

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.llm.gateway.client import UsageRecord
    from texlate.llm.protocol.prompts import PaperPromptPrefix
    from texlate.llm.translator import Translator
    from texlate.server.runner.core import TaskRunner
    from texlate.server.runner.state import WorkingChunks

_FLUSH_N: Final = 8
_FLUSH_MS: Final = 0.5
_RETRY_REPORT_SECONDS: Final = 15


async def apply_env_judge(  # noqa: PLR0913, PLR0917 -- 未知环境判定与持久化
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    scans: Mapping[str, Any],
    translator: Translator,
    opts: Mapping[str, Any],
    *,
    working: WorkingChunks | None = None,
) -> set[str]:
    """在翻译前按需判定未知 LaTeX 环境是否为非正文，将拦截块标为 ``fallback_orig/env_judge`` 并返回其 ``chunk_id`` 集合。"""
    ej_on = opt_switch(
        opts, "env_judge", lambda: env_flag(ENV_ENV_JUDGE, default=False)
    )
    if (
        not ej_on
        or not adapter_for(getattr(translator, "model", "") or "").supports_system
    ):
        return set()
    blocked_cids = await collect_blocked_env_cids(scans, translator)
    if not blocked_cids:
        return set()
    db_rows = working.rows if working is not None else runner.store.all_chunks(task_id)
    updates: list[tuple[str, dict[str, Any]]] = []
    status_by_cid: dict[str, str] = {}
    for r in db_rows:
        cid = str(r["chunk_id"])
        st = str(r["status"])
        if cid in blocked_cids and st in ("pending", "ok"):
            updates.append(
                (
                    cid,
                    {
                        "status": "fallback_orig",
                        "translation": str(r["src_text"]),
                        "error_code": "env_judge",
                        "sent_groups": None,
                    },
                )
            )
            st = "fallback_orig"
        status_by_cid[cid] = st
    if not updates:
        return blocked_cids
    if working is not None:
        working.apply(updates)
        return blocked_cids
    fresh = runner.store.get(task_id) or row
    counters = {
        "total": len(status_by_cid),
        "done": sum(
            v in ("ok", "fallback_orig", "failed") for v in status_by_cid.values()
        ),
        "cached": int(fresh.get("cached_chunks") or 0),
        "failed": sum(v in ("fallback_orig", "failed") for v in status_by_cid.values()),
        "progress": int(fresh.get("progress") or PROGRESS["translating"][0]),
    }
    runner.store.flush_chunk_batch(task_id, updates, [], counters)
    return blocked_cids


async def run_translate_stage(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- 翻译阶段主循环与落盘桥接
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    task_root: Path,
    scans: Mapping[str, Any],
    glossary: Any,  # noqa: ANN401 -- 兼容 Glossary 或测试替身
    cancel_flag: threading.Event,
    *,
    working: WorkingChunks | None = None,
    extra_ph_frags: Mapping[str, dict[str, str]] | None = None,
    translator: Translator | None = None,
    usage_meter: tuple[dict[str, Any], Callable[[UsageRecord], None]] | None = None,
) -> tuple[PaperPromptPrefix | None, SegmentCache | NullSegmentCache]:
    """驱动 ``XlatPipeline`` 翻译待译块，周期性刷新进度与用量，返回冻结前缀与段级缓存供后续阶段复用。"""
    rows = working.rows if working is not None else runner.store.all_chunks(task_id)
    if not rows:
        runner.emit_stage(
            task_id, "translating", "无可译块", PROGRESS["translating"][1]
        )
        return None, NullSegmentCache()
    progress = PROGRESS["translating"][0]

    def report(message: str) -> None:
        runner.emit_stage(task_id, "translating", message, progress)

    report("准备翻译，检查文档和缓存")
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    served_by: dict[str, int] = {}

    def _on_served(label: str) -> None:
        served_by[label] = served_by.get(label, 0) + 1

    own_translator = translator is None
    usage, usage_sink = usage_meter if usage_meter is not None else new_usage_meter()
    if translator is None:
        translator = resolve_translator(
            data_dir=runner.data_dir,
            run_ctx=RunContext(task_id, row, secrets, task_root),
            options=opts,
            settings_store=runner.settings_store,
            channels_store=runner.channels_store,
            translator_factory=runner.translator_factory,
            sink=usage_sink,
            on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
            on_served=_on_served,
        )
    if isinstance(translator, MockTranslator):
        if working is not None:
            opts["mock_run"] = 1
        elif not opts.get("mock_run") or not row.get("is_mock"):
            opts = runner.merge_options(
                task_id, row, extra_fields={"is_mock": 1}, mock_run=1
            )
        runner.emit_warning(
            task_id,
            "mock_translator",
            "本任务译文由 MockTranslator 产出——占位译文而非真实翻译",
            secrets.api_key,
        )

    attach_usage_sinks(translator, usage_sink)

    blocked_cids = await apply_env_judge(
        runner, task_id, row, scans, translator, opts, working=working
    )
    if blocked_cids and working is None:
        rows = runner.store.all_chunks(task_id)

    inputs = build_chunk_inputs(
        rows,
        scans,
        blocked_cids=blocked_cids,
        extra_ph_frags=extra_ph_frags,
    )
    seq_map = {str(r["chunk_id"]): int(r["seq"]) for r in rows}
    status_map = {str(r["chunk_id"]): str(r["status"]) for r in rows}
    state = DBStateBridge(
        runner.store,
        task_id,
        rows=rows,
        state_dir=task_root / "export-state",
        working=working,
    )
    effort = runner.reasoning_effort_for(secrets)
    seg_cache = make_segment_cache(
        runner.store,
        base_dir=task_root / "base",
        model=str(row["model"]),
        target_lang=str(row["target_lang"]),
        secrets=secrets,
        cfg=cfg_json,
        options=opts,
        reasoning_effort=effort,
        tenant=str(row.get("tenant") or "local"),
    )
    is_mock = isinstance(translator, MockTranslator)
    sse_items: list[dict[str, Any]] = []
    tokens_est = int(row.get("tokens") or 0)
    prior_usage = runner.store.usage.usage_for(task_id)
    prior_prompt = int(prior_usage["prompt_tokens"]) if prior_usage is not None else 0
    prior_completion = (
        int(prior_usage["completion_tokens"]) if prior_usage is not None else 0
    )
    prior_cached = int(prior_usage["cached_tokens"]) if prior_usage is not None else 0
    prior_real_tokens = prior_prompt + prior_completion
    last_flush = time.monotonic()

    def on_result(r: ChunkResult) -> None:
        nonlocal tokens_est
        item: dict[str, Any] = {
            "seq": seq_map.get(r.chunk_id, -1),
            "status": PIPE_TO_DB.get(r.status, "failed"),
        }
        code = chunk_error_code(r)
        if code is not None:
            item["error_code"] = code
        sse_items.append(item)
        if is_mock:
            tokens_est += (len(r.source) + len(r.translation)) // 4

    concurrency = max(
        1,
        min(16, int(opts.get("concurrency") or cfg_json.get("concurrency") or 10)),
    )
    config = PipelineConfig(
        concurrency=concurrency,
        tgt_lang=tgt_lang_name(str(row["target_lang"])),
        context_guidance=context_guidance_of(opts, cfg_json),
        auto_glossary_fn=getattr(translator, "auto_glossary_fn", None),
    )
    prefix = None
    plain_only = not adapter_for(getattr(translator, "model", "") or "").supports_system
    if isinstance(seg_cache, SegmentCache) and not plain_only:
        prefix = seg_cache.bind_document(inputs, config, glossary)
    # bind_document 可能已包好词表缓存写入；只在流水线实际抽词时计时。
    extract = config.auto_glossary_fn
    sticky_gloss_notice = False
    if extract is not None and prefix is None and not plain_only:

        async def extract_with_progress(texts: list[str]) -> dict[str, str]:
            nonlocal sticky_gloss_notice
            report("正在提取全文术语")
            try:
                terms = await extract(texts)
            except TimeoutError:
                sticky_gloss_notice = True
                report("术语提取超时，继续翻译正文")
                raise
            except Exception:
                sticky_gloss_notice = True
                report("术语提取失败，继续翻译正文")
                raise
            finally:
                # 这时才确定实际使用的提示前缀。空表或超时也能复用同前缀的正文。
                seg_cache.prewarm(pipe.seg_key(c) for c in inputs)
            report(
                f"已提取 {len(terms)} 个术语，正在翻译正文"
                if terms
                else "未提取到术语，继续翻译正文"
            )
            return terms

        config.auto_glossary_fn = extract_with_progress
    elif inputs:
        report("正在翻译正文")
    pipe = XlatPipeline(
        translator,
        config=config,
        prefix=prefix,
        glossary=glossary,
        state=cast("Any", state),
        validator=pair_feedback,
        cache=cast("Any", seg_cache),
        on_result=on_result,
    )
    if extract is None or prefix is not None or plain_only:
        seg_cache.prewarm(pipe.seg_key(c) for c in inputs)

    reported_retries = 0
    next_report = 0.0

    def _flush_now(*, emit_stage: bool = True) -> None:
        nonlocal progress, reported_retries, next_report, sticky_gloss_notice
        cur_prompt = int(usage.get("prompt_tokens", 0) or 0)
        cur_completion = int(usage.get("completion_tokens", 0) or 0)
        cur_cached = int(usage.get("cached_tokens", 0) or 0)
        live_real = cur_prompt + cur_completion
        live_prompt = prior_prompt + cur_prompt
        live_completion = prior_completion + cur_completion
        live_cached = prior_cached + cur_cached
        live_tokens: int | None
        if is_mock:
            live_tokens = tokens_est
        elif live_real > 0:
            live_tokens = prior_real_tokens + live_real
        else:
            live_tokens = None
        counts = flush_chunk_updates(
            runner.store, task_id, state, seg_cache, status_map, live_tokens
        )
        if counts is not None:
            progress = counts["progress"]
        calls = usage.get("by_stage", {}).get("retry", {}).get("calls", 0)
        if emit_stage and calls > reported_retries and time.monotonic() >= next_report:
            reported_retries = calls
            next_report = time.monotonic() + _RETRY_REPORT_SECONDS
            sticky_gloss_notice = False
            report(f"正在翻译正文，累计 {calls} 次修复请求")
        elif emit_stage and sticky_gloss_notice and counts is not None:
            sticky_gloss_notice = False
            report("正在翻译正文")
        if working is not None:
            sse_items.clear()
            if counts is not None:
                runner.emit_progress(task_id, counts["progress"])
            return
        if counts is not None or sse_items:
            c = counts or {
                "done": sum(1 for v in status_map.values() if v != "pending"),
                "total": len(status_map),
                "cached": seg_cache.hits,
                "failed": sum(
                    1 for v in status_map.values() if v in ("fallback_orig", "failed")
                ),
            }
            items_now = list(sse_items)
            sse_items.clear()
            payload: dict[str, Any] = {
                "done": c["done"],
                "total": c["total"],
                "cached": c["cached"],
                "failed": c["failed"],
                "items": items_now,
            }
            if not is_mock and (live_prompt > 0 or live_completion > 0):
                payload["prompt_tokens"] = live_prompt
                payload["completion_tokens"] = live_completion
                payload["cached_tokens"] = live_cached
            runner.bus.publish(task_id, "chunk", payload)

    frozen_prefix: PaperPromptPrefix | None = None
    run_task = asyncio.create_task(pipe.run(inputs)) if inputs else None
    try:
        if run_task is not None:
            while not run_task.done():
                await asyncio.wait({run_task}, timeout=0.5)
                if cancel_flag.is_set() or runner.status_of(task_id) == "cancelled":
                    cancel_flag.set()
                    raise asyncio.CancelledError
                if (
                    len(state.buffer) >= _FLUSH_N
                    or time.monotonic() - last_flush >= _FLUSH_MS
                ):
                    _flush_now()
                    last_flush = time.monotonic()
            await run_task
            frozen_prefix = pipe.prefix
        _flush_now()
        doc_gloss = pipe.doc_glossary
        if doc_gloss:
            with contextlib.suppress(Exception):
                state.save_maps(term_dict=doc_gloss)
        if frozen_prefix is not None:
            with contextlib.suppress(OSError):
                save_prompt_prefix(
                    task_root / "export-state" / PROMPT_PREFIX_FILE, frozen_prefix
                )
    finally:
        if run_task is not None and not run_task.done():
            run_task.cancel()
            await asyncio.wait({run_task})
        with contextlib.suppress(Exception):
            _flush_now(emit_stage=False)
        snap = drain_usage_meter(usage)
        if snap["calls"] > 0:
            runner.store.usage.record_usage(task_id, model=str(row["model"]), **snap)
        if served_by:
            runner.merge_options(task_id, row, served_by=served_by)
        if own_translator:
            await aclose_translator(translator)

    retries = snap["by_stage"].get("retry", {}).get("calls", 0)
    progress = PROGRESS["translating"][1]
    report(f"翻译完成，累计 {retries} 次修复请求" if retries else "翻译完成")
    failed = sum(v in FAILED_DB for v in status_map.values())
    if failed:
        runner.emit_warning(
            task_id,
            "chunks_failed",
            f"{failed} 块回退原文（fallback_orig/failed）",
            secrets.api_key,
        )
    return frozen_prefix, seg_cache


async def apply_share_reconcile(
    runner: TaskRunner,
    task_id: str,
    task_root: Path,
    cancel_flag: threading.Event,
    *,
    working: WorkingChunks | None = None,
) -> dict[str, int]:
    """将解包后的共享 ``dual.json`` 译文与本地 SQLite 分块逐条对账并落库。"""
    runner.emit_stage(
        task_id, "translating", "共享译文对账", PROGRESS["translating"][0]
    )
    rows = working.rows if working is not None else runner.store.all_chunks(task_id)
    updates, stats = await asyncio.to_thread(
        reconcile_share_chunks,
        task_root / "share" / "dual.json",
        rows,
        should_cancel=cancel_flag.is_set,
    )
    counts = {
        "total": stats["total"],
        "done": stats["total"],
        "cached": 0,
        "failed": stats["dropped"] + stats["missed"],
        "tokens": 0,
        "progress": PROGRESS["translating"][1],
    }
    if working is None:
        db_updates = [
            (
                cid,
                {**fields, "sent_groups": None}
                if "translation" in fields and "sent_groups" not in fields
                else fields,
            )
            for cid, fields in updates
        ]
        runner.store.flush_chunk_batch(task_id, db_updates, [], counts)
    else:
        working.apply(updates)
    runner.emit_stage(task_id, "translating", "对账完成", PROGRESS["translating"][1])
    return stats


__all__ = [
    "apply_env_judge",
    "apply_share_reconcile",
    "run_translate_stage",
]
