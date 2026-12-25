"""TeX, shared-cache, and single-chunk retranslate task executors."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
from typing import TYPE_CHECKING, Any, Final, cast

from texlate.arxiv.acquire import acquire_source
from texlate.arxiv.fetch import AcquireStatus, Fetcher
from texlate.arxiv.meta import fetch_metadata
from texlate.arxiv.ratelimit import RateLimiter
from texlate.arxiv.unpack import unpack_sniffed
from texlate.core.config import (
    ENV_ENV_JUDGE,
    ENV_NO_RESID_SWEEP,
    env_flag,
    opt_switch,
)
from texlate.pipeline.config import (
    PIPE_TO_DB,
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    ShareRejectError,
    StageError,
    chunk_db_id,
    chunk_error_code,
    delivered_db,
    front_matter_of,
    row_json,
    tgt_lang_name,
)
from texlate.pipeline.logfix import judge_unknown_envs, make_llm_hook
from texlate.pipeline.retranslate import retranslate_chunk
from texlate.pipeline.share import (
    OPTION_FALSE_WORDS,
    ShareError,
    index_lookup,
    reconcile_share_chunks,
    share_key,
    share_pack_publish,
    unpack_share,
)
from texlate.pipeline.tex import (
    compile_and_align_revision,
    parse_base,
    ph_frag_map_for_scans,
    prepare_base,
)
from texlate.server.runner.state import (
    PROGRESS,
    DBStateBridge,
    RunContext,
    Secrets,
    file_meta,
    flush_chunk_updates,
    make_segment_cache,
    share_artifact_paths,
    share_pack_manifest_for_row,
)
from texlate.server.runner.translators import (
    aclose_translator,
    load_task_glossary,
    make_auto_glossary_fn,
    merge_usage_meters,
    new_usage_meter,
    resolve_translator,
    translator_clients,
)
from texlate.server.settings import share_dir
from texlate.server.upload import _classify_upload, _safe_name, unpack_zip
from texlate.xlat.client import AuthError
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
    from collections.abc import Mapping
    from pathlib import Path

    from texlate.server.runner.core import TaskRunner
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)

_FLUSH_N: Final = 8
_FLUSH_MS: Final = 0.5
_FETCH_NO_RETRY: Final = frozenset(
    {
        AcquireStatus.PDF_ONLY,
        AcquireStatus.UNKNOWN_FORMAT,
        AcquireStatus.TOO_LARGE,
        AcquireStatus.NOT_FOUND,
    }
)


async def fetch_tex_source(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- arxiv/upload acquisition
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    task_root: Path,
    cancel_flag: threading.Event,
) -> bool:
    """Fetch arXiv e-print or unpack uploaded TeX into ``src/``. Returns True if reused."""
    src_dir = task_root / "src"
    if (src_dir / ".fetch-done").is_file():
        return False
    runner._emit_stage(task_id, "fetching", "取源", PROGRESS["fetching"][0])  # noqa: SLF001
    if row["kind"] in ("arxiv", "share"):
        arxiv_id = str(row["arxiv_id"])

        def _do_arxiv() -> tuple[Any, list[str]]:
            own = runner._fetcher is None  # noqa: SLF001
            cache = runner._source_cache()  # noqa: SLF001
            fetcher = runner._fetcher or Fetcher(  # noqa: SLF001
                RateLimiter(cache.root / "ratelimit.json")
            )
            try:
                res = acquire_source(arxiv_id, fetcher=fetcher, cache=cache)
                cats: list[str] = []
                if res.status in (AcquireStatus.OK, AcquireStatus.HIT):
                    with contextlib.suppress(Exception):
                        meta = fetch_metadata(arxiv_id, fetcher=fetcher)
                        if meta is not None:
                            cats = [
                                c
                                for c in dict.fromkeys(
                                    [meta.primary_category, *meta.categories]
                                )
                                if c
                            ]
                return res, cats
            finally:
                if own:
                    fetcher.close()

        res, cats = await asyncio.to_thread(_do_arxiv)
        if cancel_flag.is_set():
            raise asyncio.CancelledError
        if res.status not in (AcquireStatus.OK, AcquireStatus.HIT):
            code = (
                "no_latex_source"
                if res.status in (AcquireStatus.PDF_ONLY, AcquireStatus.UNKNOWN_FORMAT)
                else "arxiv_fetch"
            )
            raise StageError(
                code,
                res.detail or res.status.value,
                retryable=res.status not in _FETCH_NO_RETRY,
                stage="fetching",
            )
        entry = res.entry
        assert entry is not None  # noqa: S101
        extra: dict[str, object] = {
            "arxiv_id": f"{entry.arxiv_id}v{entry.resolved_version}",
            "title": str(entry.meta.get("title") or ""),
        }
        if cats:
            runner._merge_options(  # noqa: SLF001
                task_id, row, extra_fields=extra, arxiv_categories=cats
            )
        else:
            runner.store.update_fields(task_id, **extra)
            row.update(extra)

        hit = runner._try_post_resolve_reuse(  # noqa: SLF001
            task_id, row, secrets, entry.arxiv_id, entry.resolved_version
        )
        if hit is not None:
            n = await asyncio.to_thread(
                runner._materialize_reuse,  # noqa: SLF001
                task_id,
                task_root,
                hit,
            )
            if n > 0:
                reuse_extra: dict[str, object] = {"progress": 100}
                if hit.get("main_tex"):
                    reuse_extra["main_tex"] = str(hit["main_tex"])
                if hit.get("title") and not row.get("title"):
                    reuse_extra["title"] = str(hit["title"])
                runner._merge_options(  # noqa: SLF001
                    task_id,
                    row,
                    extra_fields=reuse_extra,
                    reuse_hit=str(hit["id"]),
                )
                runner._finish_terminal(task_id, row, "done")  # noqa: SLF001
                return True

        if src_dir.exists():
            shutil.rmtree(src_dir)
        await asyncio.to_thread(shutil.copytree, entry.extracted_dir, src_dir)
        if entry.raw_path is not None and entry.raw_path.is_file():
            dst_tar = task_root / "src.tar"
            await asyncio.to_thread(shutil.copyfile, entry.raw_path, dst_tar)
            size, sha = await asyncio.to_thread(file_meta, dst_tar)
            runner.store.put_file(
                task_id, "src_tar", "src.tar", size=size, sha256=sha
            )
    else:
        uploads = sorted((task_root / "upload").glob("*"))
        if not uploads:
            code, msg = "internal", "upload payload missing"
            raise StageError(code, msg, stage="fetching")
        blob_path = uploads[0]

        def _do_upload() -> None:
            data = blob_path.read_bytes()
            src_dir.mkdir(parents=True, exist_ok=True)
            kind, s = _classify_upload(data, blob_path.name)
            if kind == "zip":
                unpack_zip(data, src_dir)
            elif kind in ("tar", "single_gz") and s is not None:
                unpack_sniffed(s, src_dir, stem_hint=blob_path.name)
            elif kind == "text":
                (src_dir / _safe_name(blob_path.name)).write_bytes(data)
            else:
                code = "unsupported_format"
                msg = f"unrecognized upload format: {blob_path.name}"
                raise StageError(code, msg, stage="fetching")

        await asyncio.to_thread(_do_upload)
        size, sha = await asyncio.to_thread(file_meta, blob_path)
        runner.store.put_file(
            task_id, "src_tar", f"upload/{blob_path.name}", size=size, sha256=sha
        )

    (src_dir / ".fetch-done").write_text("", encoding="utf-8", newline="")
    runner._emit_stage(task_id, "fetching", "取源完成", PROGRESS["fetching"][1])  # noqa: SLF001
    return False


def _sync_logfix_chunks(  # noqa: PLR0913, PLR0917 -- explicit sync inputs
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    db_rows: list[dict[str, Any]],
    prior_translations: Mapping[str, str],
    updated_translations: object,
) -> None:
    """Persist ``logfix`` retranslations and source reverts back to SQLite ``chunks``."""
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
        "tokens": int(fresh.get("tokens") or 0),
        "progress": int(fresh.get("progress") or PROGRESS["compiling"][0]),
    }
    runner.store.flush_chunk_batch(task_id, updates, [], counters)


async def _apply_env_judge(  # noqa: C901, PLR0913, PLR0917 -- env_judge SQLite persistence
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    scans: Mapping[str, Any],
    translator: Translator,
    opts: Mapping[str, Any],
) -> None:
    """Optionally drop non-prose unknown LaTeX environments via LLM judge and persist to SQLite."""
    ej_on = opt_switch(
        opts, "env_judge", lambda: env_flag(ENV_ENV_JUDGE, default=False)
    )
    if not ej_on or isinstance(translator, MockTranslator) or not scans:
        return
    samples: dict[str, str] = {}
    for sres in scans.values():
        for c in sres.chunks:
            if c.env and c.env not in samples:
                samples[c.env] = c.content
    if not samples:
        return
    verdicts = await judge_unknown_envs(samples, translator)
    blocked_envs = {e for e, ok in verdicts.items() if not ok}
    if not blocked_envs:
        return
    blocked_cids = {
        chunk_db_id(rel, c.span.start, c.span.end)
        for rel, sres in scans.items()
        for c in sres.chunks
        if c.env in blocked_envs
    }
    if not blocked_cids:
        return
    db_rows = runner.store.all_chunks(task_id)
    updates: list[tuple[str, dict[str, Any]]] = []
    status_by_cid: dict[str, str] = {}
    for r in db_rows:
        cid = str(r["chunk_id"])
        st = str(r["status"])
        if cid in blocked_cids and st == "ok":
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
        return
    fresh = runner.store.get(task_id) or row
    counters = {
        "total": len(status_by_cid),
        "done": sum(
            v in ("ok", "fallback_orig", "failed") for v in status_by_cid.values()
        ),
        "cached": int(fresh.get("cached_chunks") or 0),
        "failed": sum(v in ("fallback_orig", "failed") for v in status_by_cid.values()),
        "tokens": int(fresh.get("tokens") or 0),
        "progress": PROGRESS["translating"][1],
    }
    runner.store.flush_chunk_batch(task_id, updates, [], counters)


async def run_translate_stage(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- translate stage bridge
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
) -> Translator | None:
    """Translate pending chunks via ``XlatPipeline``, flushing progress and usage to SQLite."""
    rows = runner.store.all_chunks(task_id)
    if not rows:
        runner._emit_stage(task_id, "translating", "无可译块", PROGRESS["translating"][1])  # noqa: SLF001
        return None
    runner._emit_stage(task_id, "translating", "翻译中", PROGRESS["translating"][0])  # noqa: SLF001
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    served_by: dict[str, int] = {}

    def _on_served(label: str) -> None:
        served_by[label] = served_by.get(label, 0) + 1

    translator = resolve_translator(
        data_dir=runner.data_dir,
        run_ctx=RunContext(task_id, row, secrets, task_root),
        options=opts,
        translator_factory=runner._translator_factory,  # noqa: SLF001
        on_warning=lambda c, m: runner._emit_warning(task_id, c, m, secrets.api_key),  # noqa: SLF001
        on_served=_on_served,
    )
    if isinstance(translator, MockTranslator):
        if not opts.get("mock_run"):
            opts = runner._merge_options(task_id, row, mock_run=1)  # noqa: SLF001
        runner._emit_warning(  # noqa: SLF001
            task_id,
            "mock_translator",
            "本任务译文由 MockTranslator 产出——占位译文而非真实翻译",
            secrets.api_key,
        )

    clients = translator_clients(translator)
    usage, usage_sink = new_usage_meter()
    for c in clients:
        c.usage_sink = usage_sink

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
    sse_items: list[dict[str, Any]] = []
    tokens_est = int(row.get("tokens") or 0)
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
    seg_cache.prewarm(pipe._seg_key(c) for c in inputs)  # noqa: SLF001

    def _flush_now() -> None:
        counts = flush_chunk_updates(
            runner.store, task_id, state, seg_cache, status_map, tokens_est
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

    run_task = asyncio.create_task(pipe.run(inputs))
    try:
        while not run_task.done():
            await asyncio.wait({run_task}, timeout=0.5)
            if cancel_flag.is_set() or runner._status_of(task_id) == "cancelled":  # noqa: SLF001
                cancel_flag.set()
                raise asyncio.CancelledError
            if len(state.buffer) >= _FLUSH_N or time.monotonic() - last_flush >= _FLUSH_MS:
                _flush_now()
                last_flush = time.monotonic()
        await run_task
        _flush_now()
        doc_gloss = pipe._doc_glossary  # noqa: SLF001
        if doc_gloss:
            with contextlib.suppress(Exception):
                state.save_maps(term_dict=doc_gloss)
        await _apply_env_judge(runner, task_id, row, scans, translator, opts)
    finally:
        if not run_task.done():
            run_task.cancel()
            await asyncio.wait({run_task})
        if usage["calls"] > 0:
            real_tokens = usage["prompt_tokens"] + usage["completion_tokens"]
            if real_tokens > 0:
                tokens_est = real_tokens
            runner.store.record_usage(
                task_id,
                model=str(row["model"]),
                calls=usage["calls"],
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                cached_tokens=usage["cached_tokens"],
                latency_s=usage["latency_s"],
            )
            runner.store.update_fields(task_id, tokens=tokens_est)
        if served_by:
            runner._merge_options(task_id, row, served_by=served_by)  # noqa: SLF001
        with contextlib.suppress(Exception):
            _flush_now()
        await aclose_translator(translator)

    runner._emit_stage(task_id, "translating", "翻译完成", PROGRESS["translating"][1])  # noqa: SLF001
    counts = runner.store.chunk_counts(task_id)
    if counts["failed"]:
        runner._emit_warning(  # noqa: SLF001
            task_id,
            "chunks_failed",
            f"{counts['failed']} 块回退原文（fallback_orig/failed）",
            secrets.api_key,
        )
    return None


def try_implicit_share_lookup(  # noqa: PLR0911 -- early-exit validation guards
    runner: TaskRunner, task_id: str, task_root: Path, row: dict[str, Any]
) -> bool:
    """Lookup a matching verified share bundle in local ``share_dir``."""
    try:
        manifest = share_pack_manifest_for_row(task_root, row)
        if manifest is None:
            return False
        key = share_key(
            str(manifest["arxiv_id"]),
            str(manifest["version"]),
            str(manifest["model"]),
            str(manifest["prompt_ver"]),
            str(manifest["target_lang"]),
            str(manifest["glossary_hash"]),
            str(manifest["pipeline_ver"]),
            front_matter=str(manifest.get("front_matter") or ""),
        )
    except ShareError:
        return False
    out_dir = share_dir(runner.data_dir)
    try:
        hit = index_lookup(out_dir / "index.jsonl", key)
    except (OSError, UnicodeDecodeError):
        return False
    if hit is None:
        return False
    name = str(hit.get("url") or "")
    if "/" in name or "\\" in name or "\x00" in name or name in ("", ".", ".."):
        return False
    bundle = out_dir / name
    if not bundle.is_file():
        return False
    dest = task_root / "share"
    try:
        mf = unpack_share(bundle, dest)
    except (ShareError, OSError):
        shutil.rmtree(dest, ignore_errors=True)
        return False
    runner._on_loop(  # noqa: SLF001
        runner._merge_options,  # noqa: SLF001
        task_id,
        row,
        share={
            "share_key": mf.share_key,
            "contributor": mf.contributor,
            "created_at": mf.created_at,
            "key_parts": dict(mf.key_parts),
        },
        reuse_hit=f"share:{mf.share_key}",
    )
    return True


async def apply_share_reconcile(
    runner: TaskRunner, task_id: str, task_root: Path, cancel_flag: threading.Event
) -> dict[str, int]:
    """Reconcile unpacked share ``dual.json`` chunks against local SQLite chunks."""
    runner._emit_stage(task_id, "translating", "共享译文对账", PROGRESS["translating"][0])  # noqa: SLF001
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
    runner._emit_stage(task_id, "translating", "对账完成", PROGRESS["translating"][1])  # noqa: SLF001
    return stats


async def maybe_share_pack(  # noqa: PLR0911 -- early-exit guards
    runner: TaskRunner,
    task_id: str,
    task_root: Path,
    secrets: Secrets,
    *,
    share_sourced: bool,
) -> None:
    """Publish ``.share.zip`` bundle when ``options.share_pack`` is enabled."""
    row = runner.store.get(task_id)
    if row is None or share_sourced:
        return
    opts = row_json(row, "options_json")
    if opts.get("reuse_hit"):
        return
    opt_v = opts.get("share_pack")
    if opt_v is None:
        return
    if isinstance(opt_v, bool):
        if not opt_v:
            return
    elif str(opt_v).strip().lower() in OPTION_FALSE_WORDS:
        return
    if str(row["status"]) not in ("done", "partial", "fault"):
        return
    try:
        manifest = await asyncio.to_thread(share_pack_manifest_for_row, task_root, row)
        if manifest is None:
            return
        art_paths = share_artifact_paths(runner.store, task_id, task_root)
        out_dir = share_dir(runner.data_dir)
        bundle, _mf = await asyncio.to_thread(
            share_pack_publish,
            task_root,
            manifest,
            out_dir,
            artifact_paths=art_paths or None,
        )
        runner._emit_log(  # noqa: SLF001
            task_id,
            f"share pack: {bundle.name} -> {out_dir}",
            secrets.api_key,
            force=True,
        )
    except Exception as e:  # noqa: BLE001
        runner._emit_warning(  # noqa: SLF001
            task_id,
            "share_pack",
            f"共享打包失败（任务不受影响）: {e}",
            secrets.api_key,
            force=True,
        )


async def run_tex_or_share(  # noqa: C901, PLR0912, PLR0913, PLR0915
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
    *,
    is_share_import: bool,
) -> None:
    """Execute an ``arxiv``, ``upload_tex``, or ``share`` task end-to-end."""
    task_root = runner._task_dir(task_id)  # noqa: SLF001
    task_root.mkdir(parents=True, exist_ok=True)
    if await fetch_tex_source(runner, task_id, row, secrets, task_root, cancel_flag):
        return

    base_dir = task_root / "base"
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    fm = front_matter_of(opts)

    cb = PipelineCallbacks(
        on_log=lambda ln: runner._emit_log(task_id, ln, secrets.api_key),  # noqa: SLF001
        on_warning=lambda c, m: runner._emit_warning(task_id, c, m, secrets.api_key),  # noqa: SLF001
        should_cancel=cancel_flag.is_set,
    )

    main_rel = str(row.get("main_tex") or "")
    if not runner.store.has_chunks(task_id):
        runner._emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])  # noqa: SLF001
        if not (base_dir / ".base-done").is_file():
            main_rel, _norm = await asyncio.to_thread(
                prepare_base,
                task_root / "src",
                base_dir,
                main_override=str(opts.get("main") or ""),
                callbacks=cb,
            )
            (base_dir / ".base-done").write_text("", encoding="utf-8", newline="")
        parsed = await asyncio.to_thread(
            parse_base, base_dir, main_rel, front_matter=fm, callbacks=cb
        )
        opts = runner._merge_options(  # noqa: SLF001
            task_id,
            row,
            extra_fields={"main_tex": main_rel},
            front_matter={k: k in fm for k in ("abstract", "title", "author")},
        )
        runner.store.insert_chunks(task_id, parsed.chunk_rows)
        scans = parsed.scans
        runner._emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])  # noqa: SLF001
    else:
        parsed = await asyncio.to_thread(
            parse_base, base_dir, main_rel, front_matter=fm, callbacks=cb
        )
        scans = parsed.scans

    share_sourced = is_share_import or bool(opts.get("share"))
    share_stats: dict[str, int] | None = None
    if (
        not is_share_import
        and row["kind"] == "arxiv"
        and str(opts.get("prefer") or "reuse") != "fresh"
    ):
        share_sourced = await asyncio.to_thread(
            try_implicit_share_lookup, runner, task_id, task_root, row
        )

    glossary = load_task_glossary(
        base_dir,
        cfg_json,
        opts,
        on_warning=lambda c, m: runner._emit_warning(task_id, c, m, secrets.api_key),  # noqa: SLF001
    )
    translator: Translator | None = None
    if share_sourced:
        try:
            share_stats = await apply_share_reconcile(
                runner, task_id, task_root, cancel_flag
            )
        except ShareRejectError as e:
            if is_share_import:
                raise
            runner._emit_warning(  # noqa: SLF001
                task_id,
                "share_apply",
                f"共享包对账失败，回退自译：{e}",
                secrets.api_key,
            )
            share_sourced = False
            shutil.rmtree(task_root / "share", ignore_errors=True)
            rem = ["share"]
            cur_opts = row_json(runner.store.get(task_id) or row, "options_json")
            if str(cur_opts.get("reuse_hit") or "").startswith("share:"):
                rem.append("reuse_hit")
            opts = runner._merge_options(task_id, row, remove=rem)  # noqa: SLF001

    if not share_sourced:
        translator = await run_translate_stage(
            runner, task_id, row, secrets, task_root, scans, glossary, cancel_flag
        )

    runner._emit_stage(task_id, "compiling", "编译", PROGRESS["compiling"][0])  # noqa: SLF001
    opts = row_json(runner.store.get(task_id) or row, "options_json")
    db_rows = runner.store.all_chunks(task_id)
    translations = {
        str(r["chunk_id"]): str(r["translation"])
        for r in db_rows
        if delivered_db(str(r["status"]), r["translation"])
        and isinstance(r["translation"], str)
    }
    next_rev = int(row.get("published_rev") or 0) + 1
    policy = RepairPolicy.resolve(opts)
    resid_sweep_enabled = opt_switch(
        opts, "resid_sweep", lambda: not env_flag(ENV_NO_RESID_SWEEP, default=False)
    )

    compile_usage, _ = new_usage_meter()
    llm_tr: Translator | None = None
    llm_usage: dict[str, Any] | None = None
    llm_hook = None
    if (
        not share_sourced
        and opt_switch(opts, "fixloop_llm", lambda: False)
        and (runner._translator_factory is not None or secrets.api_key)  # noqa: SLF001
    ):
        llm_usage, llm_sink = new_usage_meter()
        llm_tr = resolve_translator(
            data_dir=runner.data_dir,
            run_ctx=RunContext(task_id, row, secrets, task_root),
            options=opts,
            translator_factory=runner._translator_factory,  # noqa: SLF001
            sink=llm_sink,
            retry=False,
        )
        for c in translator_clients(llm_tr):
            c.usage_sink = llm_sink
        llm_hook = make_llm_hook(
            translator=llm_tr, model=secrets.model or str(row["model"])
        )

    run_cfg = RunConfig(
        work_dir=task_root,
        engine=str(opts.get("engine") or cfg_json.get("engine") or "auto"),
        target_lang=str(row["target_lang"]),
        model=str(row["model"]),
        front_matter=fm,
        compile_timeout=runner._compile_timeout,  # noqa: SLF001
        concurrency=int(opts.get("concurrency") or cfg_json.get("concurrency") or 10),
        seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
        resid_sweep=opts.get("resid_sweep") if "resid_sweep" in opts else None,
        logfix_on=policy.logfix,
        fixloop_on=policy.fixloop,
        glossary=glossary,
        share_sourced=share_sourced,
        compile_en=True,
        engine_factory=runner._engine_factory,  # noqa: SLF001
        llm_hook=llm_hook,
    )

    fixloop_emitted = False

    def _on_fixloop(cell: dict[str, Any]) -> None:
        nonlocal fixloop_emitted
        fixloop_emitted = True
        runner._emit_fixloop(task_id, cell, secrets.api_key)  # noqa: SLF001

    publish_cb = PipelineCallbacks(
        on_log=lambda ln: runner._emit_log(task_id, ln, secrets.api_key),  # noqa: SLF001
        on_warning=lambda c, m: runner._emit_warning(task_id, c, m, secrets.api_key),  # noqa: SLF001
        on_fixloop=_on_fixloop,
        on_logfix=lambda rep: runner._emit_logfix(task_id, rep, secrets.api_key),  # noqa: SLF001
        on_publish=lambda rev, eng, arts: runner._publish_artifacts_atomic(  # noqa: SLF001
            task_id, rev, eng, arts
        ),
        should_cancel=cancel_flag.is_set,
    )

    lf_translator = translator
    lf_usage: dict[str, Any] | None = None
    if (
        lf_translator is None
        and not share_sourced
        and (policy.logfix or resid_sweep_enabled)
    ):
        with contextlib.suppress(AuthError):
            lf_usage, lf_sink = new_usage_meter()
            lf_translator = resolve_translator(
                data_dir=runner.data_dir,
                run_ctx=RunContext(task_id, row, secrets, task_root),
                options=opts,
                translator_factory=runner._translator_factory,  # noqa: SLF001
                retry=False,
            )
            for c in translator_clients(lf_translator):
                c.usage_sink = lf_sink

    try:
        result = await compile_and_align_revision(
            base_dir=base_dir,
            work_dir=task_root,
            rev=next_rev,
            main_rel=main_rel,
            scans=scans,
            translations=translations,
            chunk_rows=db_rows,
            config=run_cfg,
            callbacks=publish_cb,
            translator=lf_translator,
            glossary=glossary,
            policy=policy,
        )
    finally:
        merge_usage_meters(compile_usage, lf_usage)
        merge_usage_meters(compile_usage, llm_usage)
        if compile_usage["calls"] > 0:
            runner.store.record_usage(
                task_id,
                model=str(row["model"]),
                calls=compile_usage["calls"],
                prompt_tokens=compile_usage["prompt_tokens"],
                completion_tokens=compile_usage["completion_tokens"],
                cached_tokens=compile_usage["cached_tokens"],
                latency_s=compile_usage["latency_s"],
            )
            fresh_row = runner.store.get(task_id) or row
            added_tokens = (
                compile_usage["prompt_tokens"] + compile_usage["completion_tokens"]
            )
            if added_tokens > 0:
                runner.store.update_fields(
                    task_id, tokens=int(fresh_row.get("tokens") or 0) + added_tokens
                )
        await aclose_translator(lf_translator)
        await aclose_translator(llm_tr)

    # Sync any logfix retranslations / reverts back into SQLite chunks
    _sync_logfix_chunks(
        runner,
        task_id,
        row,
        db_rows,
        translations,
        result.stats.get("updated_translations"),
    )

    if result.engine:
        runner._merge_options(task_id, row, engine_resolved=result.engine)  # noqa: SLF001

    if result.reject_at is not None:
        runner._finish_terminal(  # noqa: SLF001
            task_id,
            row,
            "partial",
            err={
                "code": result.reject_code or "compile",
                "message": result.reject_reason or f"rejected at {result.reject_at}",
                "retryable": False,
                "reject_at": result.reject_at,
            },
            message="部分完成",
            progress=None,
        )
        await maybe_share_pack(
            runner, task_id, task_root, secrets, share_sourced=share_sourced
        )
        return

    fl_cell = result.stats.get("fixloop")
    if fl_cell:
        if not fixloop_emitted:
            runner._emit_fixloop(task_id, fl_cell, secrets.api_key)  # noqa: SLF001
        with contextlib.suppress(OSError):
            cases_path = runner.data_dir / "fixloop-cases.jsonl"
            cases_path.parent.mkdir(parents=True, exist_ok=True)
            with cases_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {"corpus": task_id, "cell": fl_cell},
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    has_zh_pdf = bool(result.artifacts and result.artifacts.zh_pdf is not None)
    failed = runner.store.chunk_counts(task_id)["failed"]
    stats_extra: dict[str, Any] = {}
    if share_stats is not None:
        stats_extra["share"] = share_stats
    if fl_cell:
        stats_extra["fixloop"] = fl_cell.get("verdict")

    if result.status == "clean" and failed == 0:
        runner._finish_terminal(task_id, row, "done", stats_extra=stats_extra)  # noqa: SLF001
    elif result.status != "fail" or has_zh_pdf:
        err: dict[str, Any] = {
            "code": "compile",
            "message": "有 pdf 但判据未全绿或块级失败",
            "retryable": True,
        }
        if share_stats is not None:
            err["share"] = share_stats
        if fl_cell:
            err["fixloop"] = fl_cell
        runner._finish_terminal(  # noqa: SLF001
            task_id, row, "partial", err=err, stats_extra=stats_extra
        )
    elif share_sourced:
        runner._finish_terminal(  # noqa: SLF001
            task_id,
            row,
            "partial",
            err={
                "code": "share_verify",
                "message": "share zh compile: no pdf",
                "retryable": False,
                "reject_at": "share_verify",
            },
            message="部分完成",
            progress=None,
        )
    else:
        fl_ran = bool(fl_cell)
        fault_err: dict[str, Any] = {
            "code": "fixloop_exhausted" if fl_ran else "compile",
            "message": "zh compile: no pdf",
            "retryable": True,
        }
        if fl_ran:
            fault_err["fixloop"] = {
                **fl_cell,
                "trace": fl_cell.get("rounds", []),
            }
        runner._finish_terminal(  # noqa: SLF001
            task_id,
            row,
            "fault",
            err=fault_err,
            message="zh compile: no pdf",
            emit_error=True,
            stage="compiling",
            progress=None,
            stats_extra=stats_extra,
        )

    await maybe_share_pack(
        runner, task_id, task_root, secrets, share_sourced=share_sourced
    )


async def execute_retranslate(  # noqa: PLR0913, PLR0917 -- explicit job inputs
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    seq: int,
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """Execute a single-chunk retranslation job against immutable ``base/``."""
    task_root = runner._task_dir(task_id)  # noqa: SLF001
    base_dir = task_root / "base"
    main_rel = str(row.get("main_tex") or "")
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    pub_rev = int(row.get("published_rev") or 0)
    engine_name = str(
        row.get("published_engine") or opts.get("engine_resolved") or "hjfy-pdflatex"
    )
    files = runner.store.files(task_id)
    prior_had_zh_pdf = "zh_pdf" in files
    prior_build_dir: Path | None = None
    if "dual_json" in files:
        prior_build_dir = (task_root / str(files["dual_json"]["path"])).parent

    usage, usage_sink = new_usage_meter()
    try:
        translator = resolve_translator(
            data_dir=runner.data_dir,
            run_ctx=RunContext(task_id, row, secrets, task_root),
            options=opts,
            translator_factory=runner._translator_factory,  # noqa: SLF001
            retry=False,
        )
    except AuthError as e:
        runner._emit_log(  # noqa: SLF001
            task_id, f"retranslate skipped（无 BYOK）: {e}", secrets.api_key, force=True
        )
        return

    for c in translator_clients(translator):
        c.usage_sink = usage_sink

    db_rows = runner.store.all_chunks(task_id)
    translations = {
        str(r["chunk_id"]): str(r["translation"])
        for r in db_rows
        if delivered_db(str(r["status"]), r["translation"])
        and isinstance(r["translation"], str)
    }
    glossary = load_task_glossary(base_dir, cfg_json, opts)
    run_cfg = RunConfig(
        work_dir=task_root,
        engine=engine_name,
        target_lang=str(row["target_lang"]),
        model=str(row["model"]),
        front_matter=front_matter_of(opts),
        compile_timeout=runner._compile_timeout,  # noqa: SLF001
        seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
        engine_factory=runner._engine_factory,  # noqa: SLF001
    )
    cb = PipelineCallbacks(
        on_log=lambda ln: runner._emit_log(task_id, ln, secrets.api_key, force=True),  # noqa: SLF001
        on_warning=lambda c, m: runner._emit_warning(  # noqa: SLF001
            task_id, c, m, secrets.api_key, force=True
        ),
        on_publish=lambda rev, eng, arts: runner._publish_artifacts_atomic(  # noqa: SLF001
            task_id, rev, eng, arts, force=True
        ),
        should_cancel=cancel_flag.is_set,
    )

    try:
        res = await retranslate_chunk(
            work_dir=task_root,
            base_dir=base_dir,
            main_rel=main_rel,
            target_seq=seq,
            chunk_rows=db_rows,
            translations=translations,
            published_rev=pub_rev,
            engine_name=engine_name,
            translator=translator,
            config=run_cfg,
            prior_build_dir=prior_build_dir,
            prior_had_zh_pdf=prior_had_zh_pdf,
            glossary=glossary,
            callbacks=cb,
        )
    finally:
        if usage["calls"] > 0:
            runner.store.record_usage(
                task_id,
                model=str(row["model"]),
                calls=usage["calls"],
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                cached_tokens=usage["cached_tokens"],
                latency_s=usage["latency_s"],
            )
        await aclose_translator(translator)

    if res.ok and res.published and res.translation is not None:
        upd_fields: dict[str, Any] = {
            "status": "ok",
            "translation": res.translation,
            "error_code": None,
        }
        if res.chunk_result and res.chunk_result.warnings:
            upd_fields["warnings"] = json.dumps(
                res.chunk_result.warnings, ensure_ascii=False
            )
        counts = runner.store.update_chunk_and_recount(
            task_id,
            res.chunk_id,
            upd_fields,
            cached=int(row.get("cached_chunks") or 0),
            tokens=int(row.get("tokens") or 0),
            progress=int(row.get("progress") or 100),
        )
        runner.bus.publish(
            task_id,
            "chunk",
            {
                "done": counts["done"],
                "total": counts["total"],
                "cached": int(row.get("cached_chunks") or 0),
                "failed": counts["failed"],
                "items": [{"seq": seq, "status": "ok"}],
            },
        )
    elif res.chunk_id and res.error_code:
        runner.store.update_chunk_and_recount(
            task_id,
            res.chunk_id,
            {"error_code": res.error_code},
            cached=int(row.get("cached_chunks") or 0),
            tokens=int(row.get("tokens") or 0),
            progress=int(row.get("progress") or 100),
        )
    runner._emit_log(task_id, f"retranslate: {res.message}", secrets.api_key, force=True)  # noqa: SLF001
    runner.store.heartbeat(task_id)


__all__ = [
    "apply_share_reconcile",
    "execute_retranslate",
    "fetch_tex_source",
    "maybe_share_pack",
    "run_tex_or_share",
    "run_translate_stage",
    "try_implicit_share_lookup",
]
