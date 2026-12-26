"""翻译阶段执行器：块级并发翻译、共享包对账、未知环境判定与日志修复同步。"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any, Final, cast

from texlate.core.config import ENV_ENV_JUDGE, env_flag, opt_switch
from texlate.pipeline.config import (
    PIPE_TO_DB,
    chunk_db_id,
    chunk_error_code,
    row_json,
    tgt_lang_name,
)
from texlate.pipeline.logfix import judge_unknown_envs
from texlate.pipeline.share import reconcile_share_chunks
from texlate.pipeline.tex import ph_frag_map_for_scans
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
    drain_usage_meter,
    make_auto_glossary_fn,
    new_usage_meter,
    resolve_translator,
    translator_clients,
)
from texlate.xlat.pipeline import (
    ChunkIn,
    ChunkResult,
    MockTranslator,
    PipelineConfig,
    XlatPipeline,
)
from texlate.xlat.validate import pair_feedback

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.server.runner.core import TaskRunner
    from texlate.xlat.client import UsageRecord
    from texlate.xlat.pipeline import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

_FLUSH_N: Final = 8
_FLUSH_MS: Final = 0.5


def sync_logfix_chunks(  # noqa: PLR0913, PLR0917 -- 显式同步参数
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    db_rows: list[dict[str, Any]],
    prior_translations: Mapping[str, str],
    updated_translations: object,
) -> None:
    """将 ``logfix`` 重译与原文回退结果同步持久化回 SQLite ``chunks`` 表。"""
    if not isinstance(updated_translations, dict):
        return
    by_cid = {str(r["chunk_id"]): r for r in db_rows}
    updates: list[tuple[str, dict[str, Any]]] = [
        (str(cid), {"status": "ok", "translation": new_zh, "error_code": None})
        for cid, new_zh in updated_translations.items()
        if isinstance(new_zh, str)
        and prior_translations.get(str(cid)) != new_zh
        and str(cid) in by_cid
    ]
    updates.extend(
        (
            cid_s,
            {
                "status": "fallback_orig",
                "translation": str(by_cid[cid_s]["src_text"]),
                "error_code": "logfix_reverted",
            },
        )
        for cid_s in prior_translations
        if cid_s not in updated_translations and cid_s in by_cid
    )
    if not updates:
        return
    status_by_cid = {str(r["chunk_id"]): str(r["status"]) for r in db_rows}
    for cid_s, fields in updates:
        status_by_cid[cid_s] = str(fields["status"])
    n_done = sum(v in ("ok", "fallback_orig", "failed") for v in status_by_cid.values())
    n_failed = sum(v in ("fallback_orig", "failed") for v in status_by_cid.values())
    fresh = runner.store.get(task_id) or row
    counters = {
        "total": len(status_by_cid),
        "done": n_done,
        "cached": int(fresh.get("cached_chunks") or 0),
        "failed": n_failed,
        "progress": int(fresh.get("progress") or PROGRESS["compiling"][0]),
    }
    runner.store.flush_chunk_batch(task_id, updates, [], counters)


async def apply_env_judge(  # noqa: C901, PLR0913, PLR0917 -- 未知环境判定与持久化
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    scans: Mapping[str, Any],
    translator: Translator,
    opts: Mapping[str, Any],
) -> set[str]:
    """在翻译前按需判定未知 LaTeX 环境是否为非正文，将拦截块标为 ``fallback_orig/env_judge`` 并返回其 ``chunk_id`` 集合。"""
    ej_on = opt_switch(
        opts, "env_judge", lambda: env_flag(ENV_ENV_JUDGE, default=False)
    )
    if not ej_on or isinstance(translator, MockTranslator) or not scans:
        return set()
    samples: dict[str, str] = {}
    for sres in scans.values():
        for c in sres.chunks:
            if c.env and c.env not in samples:
                samples[c.env] = c.content
    if not samples:
        return set()
    verdicts = await judge_unknown_envs(samples, translator)
    blocked_envs = {e for e, ok in verdicts.items() if not ok}
    if not blocked_envs:
        return set()
    blocked_cids = {
        chunk_db_id(rel, c.span.start, c.span.end)
        for rel, sres in scans.items()
        for c in sres.chunks
        if c.env in blocked_envs
    }
    if not blocked_cids:
        return set()
    db_rows = runner.store.all_chunks(task_id)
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
                    },
                )
            )
            st = "fallback_orig"
        status_by_cid[cid] = st
    if not updates:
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
    glossary: Any,  # noqa: ANN401
    cancel_flag: threading.Event,
    *,
    extra_ph_frags: Mapping[str, dict[str, str]] | None = None,
    translator: Translator | None = None,
    usage_meter: tuple[dict[str, Any], Callable[[UsageRecord], None]] | None = None,
) -> tuple[PaperPromptPrefix | None, SegmentCache | NullSegmentCache]:
    """驱动 ``XlatPipeline`` 翻译待译块，周期性刷新进度与用量，返回冻结前缀与段级缓存供后续阶段复用。"""
    rows = runner.store.all_chunks(task_id)
    if not rows:
        runner.emit_stage(
            task_id, "translating", "无可译块", PROGRESS["translating"][1]
        )
        return None, NullSegmentCache()
    runner.emit_stage(task_id, "translating", "翻译中", PROGRESS["translating"][0])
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
        if not opts.get("mock_run") or not row.get("is_mock"):
            opts = runner.merge_options(
                task_id, row, extra_fields={"is_mock": 1}, mock_run=1
            )
        runner.emit_warning(
            task_id,
            "mock_translator",
            "本任务译文由 MockTranslator 产出——占位译文而非真实翻译",
            secrets.api_key,
        )

    clients = translator_clients(translator)
    for c in clients:
        c.usage_sink = usage_sink

    # 译前未知环境判定：拦截环境直接跳过翻译，不送入 XlatPipeline
    blocked_cids = await apply_env_judge(runner, task_id, row, scans, translator, opts)
    if blocked_cids:
        rows = runner.store.all_chunks(task_id)

    frag_of = (
        dict(extra_ph_frags)
        if extra_ph_frags is not None
        else (ph_frag_map_for_scans(scans) if scans else {})
    )
    inputs = [
        ChunkIn(
            chunk_id=str(r["chunk_id"]),
            content=str(r["src_text"]),
            kind=str(r["kind"]),
            ph_fragments=frag_of.get(str(r["chunk_id"])),
        )
        for r in rows
        if str(r["chunk_id"]) not in blocked_cids
    ]
    seq_map = {str(r["chunk_id"]): int(r["seq"]) for r in rows}
    status_map = {str(r["chunk_id"]): str(r["status"]) for r in rows}
    state = DBStateBridge(
        runner.store, task_id, rows=rows, state_dir=task_root / "export-state"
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
    )
    is_mock = isinstance(translator, MockTranslator)
    sse_items: list[dict[str, Any]] = []
    tokens_est = int(row.get("tokens") or 0)
    prior_usage = runner.store.usage.usage_for(task_id)
    prior_real_tokens = (
        int(prior_usage["prompt_tokens"]) + int(prior_usage["completion_tokens"])
        if prior_usage is not None
        else 0
    )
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
    memo: dict[str, Any] = {}
    pipe = XlatPipeline(
        translator,
        config=PipelineConfig(
            concurrency=concurrency,
            tgt_lang=tgt_lang_name(str(row["target_lang"])),
            auto_glossary_fn=make_auto_glossary_fn(
                opts, clients, str(row["model"]), memo, reasoning_effort=effort
            ),
        ),
        glossary=glossary,
        state=cast("Any", state),
        validator=pair_feedback,
        cache=cast("Any", seg_cache),
        on_result=on_result,
    )
    seg_cache.prewarm(pipe.seg_key(c) for c in inputs)

    def _flush_now() -> None:
        live_real = int(usage.get("prompt_tokens", 0) or 0) + int(
            usage.get("completion_tokens", 0) or 0
        )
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
            runner.bus.publish(
                task_id,
                "chunk",
                {
                    "done": c["done"],
                    "total": c["total"],
                    "cached": c["cached"],
                    "failed": c["failed"],
                    "items": items_now,
                },
            )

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
    finally:
        if run_task is not None and not run_task.done():
            run_task.cancel()
            await asyncio.wait({run_task})
        with contextlib.suppress(Exception):
            _flush_now()
        snap = drain_usage_meter(usage)
        if snap["calls"] > 0:
            runner.store.usage.record_usage(
                task_id,
                model=str(row["model"]),
                calls=snap["calls"],
                prompt_tokens=snap["prompt_tokens"],
                completion_tokens=snap["completion_tokens"],
                cached_tokens=snap["cached_tokens"],
                cache_write_tokens=snap["cache_write_tokens"],
                reasoning_tokens=snap["reasoning_tokens"],
                truncated_calls=snap["truncated_calls"],
                by_stage=snap["by_stage"],
                latency_s=snap["latency_s"],
            )
        if served_by:
            runner.merge_options(task_id, row, served_by=served_by)
        if own_translator:
            await aclose_translator(translator)

    runner.emit_stage(task_id, "translating", "翻译完成", PROGRESS["translating"][1])
    counts = runner.store.chunks.chunk_counts(task_id)
    if counts["failed"]:
        runner.emit_warning(
            task_id,
            "chunks_failed",
            f"{counts['failed']} 块回退原文（fallback_orig/failed）",
            secrets.api_key,
        )
    return frozen_prefix, seg_cache


async def apply_share_reconcile(
    runner: TaskRunner, task_id: str, task_root: Path, cancel_flag: threading.Event
) -> dict[str, int]:
    """将解包后的共享 ``dual.json`` 译文与本地 SQLite 分块逐条对账并落库。"""
    runner.emit_stage(
        task_id, "translating", "共享译文对账", PROGRESS["translating"][0]
    )
    rows = runner.store.all_chunks(task_id)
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
    runner.store.flush_chunk_batch(task_id, updates, [], counts)
    runner.emit_stage(task_id, "translating", "对账完成", PROGRESS["translating"][1])
    return stats


__all__ = [
    "apply_env_judge",
    "apply_share_reconcile",
    "run_translate_stage",
    "sync_logfix_chunks",
]
