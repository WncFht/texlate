"""TeX、共享缓存与单块重译任务的端到端编排器。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import threading
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine import RouteDecision, engine_for, route_project
from texlate.core.config import (
    ENV_NO_RESID_SWEEP,
    ENV_NO_SEQ_MARKS,
    env_flag,
    opt_switch,
)
from texlate.pipeline._artifacts import compile_en_pdf
from texlate.pipeline.config import (
    PROMPT_PREFIX_FILE,
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    ShareRejectError,
    delivered_db,
    front_matter_of,
    load_prompt_prefix,
    row_json,
)
from texlate.pipeline.logfix import make_llm_hook
from texlate.pipeline.retranslate import retranslate_chunk
from texlate.pipeline.tex import compile_and_align_revision, parse_base, prepare_base
from texlate.pipeline.tex_base import _safe_probe
from texlate.server.runner.fetch import (
    fetch_tex_source,
    maybe_share_pack,
    try_implicit_share_lookup,
)
from texlate.server.runner.state import (
    PROGRESS,
    NullSegmentCache,
    RunContext,
    Secrets,
    SegmentCache,
    make_resid_segment_cache,
    make_segment_cache,
)
from texlate.server.runner.translate import (
    apply_share_reconcile,
    run_translate_stage,
    sync_logfix_chunks,
)
from texlate.server.runner.translators import (
    aclose_translator,
    drain_usage_meter,
    load_task_glossary,
    new_usage_meter,
    resolve_translator,
    translator_clients,
)
from texlate.xlat.client import AuthError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from texlate.pipeline.config import RunResult
    from texlate.server.runner.core import TaskRunner
    from texlate.xlat.pipeline import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

_DEFAULT_COMPILE_AND_ALIGN: Final = compile_and_align_revision


def _should_prefetch_en(
    runner: TaskRunner,
    *,
    is_share_import: bool,
    route: RouteDecision,
) -> bool:
    """判定当前任务是否应在译期并行预编译 ``en.pdf``（跳过单测 mock 编排路径）。"""
    _ = runner
    if is_share_import or route.reject or not route.engines:
        return False
    if route.engines[0] not in ("hjfy-pdflatex", "xelatex"):
        return False
    return compile_and_align_revision is _DEFAULT_COMPILE_AND_ALIGN


def _delivered_translations(db_rows: list[dict[str, Any]]) -> dict[str, str]:
    """提取已交付译文映射 ``{chunk_id: translation}``。"""
    return {
        str(r["chunk_id"]): str(r["translation"])
        for r in db_rows
        if delivered_db(str(r["status"]), r["translation"])
        and isinstance(r["translation"], str)
    }


def _record_usage_delta(
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    usage: Mapping[str, Any],
) -> None:
    """将阶段用量单源写入 ``task_usage``（同事务自动同步 ``tasks.tokens``）。"""
    if int(usage.get("calls", 0) or 0) <= 0:
        return
    runner.store.usage.record_usage(
        task_id,
        model=str(row["model"]),
        calls=int(usage.get("calls", 0) or 0),
        prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
        completion_tokens=int(usage.get("completion_tokens", 0) or 0),
        cached_tokens=int(usage.get("cached_tokens", 0) or 0),
        cache_write_tokens=int(usage.get("cache_write_tokens", 0) or 0),
        reasoning_tokens=int(usage.get("reasoning_tokens", 0) or 0),
        truncated_calls=int(usage.get("truncated_calls", 0) or 0),
        by_stage=usage.get("by_stage")
        if isinstance(usage.get("by_stage"), dict)
        else None,
        latency_s=float(usage.get("latency_s", 0.0) or 0.0),
    )


def _flush_seg_cache(
    runner: TaskRunner,
    seg_cache: SegmentCache | NullSegmentCache | None,
) -> None:
    """将编译/重译阶段新写入的段级缓存条目落盘。"""
    if seg_cache is None:
        return
    puts = seg_cache.drain()
    if puts:
        try:
            runner.store.cache.flush_puts(puts)
        except Exception:
            seg_cache.repend(puts)
            raise


def _make_stage_translator(
    runner: TaskRunner,
    ctx: RunContext,
    opts: Mapping[str, Any],
    *,
    sink: Any = None,  # noqa: ANN401 -- UsageSink 回调
) -> Translator:
    """按统一依赖注入参数构造阶段翻译器（禁用跨渠道重试）。"""
    return resolve_translator(
        data_dir=runner.data_dir,
        run_ctx=ctx,
        options=opts,
        settings_store=runner.settings_store,
        channels_store=runner.channels_store,
        translator_factory=runner.translator_factory,
        sink=sink,
        retry=False,
    )


def _record_fixloop_case(data_dir: Path, task_id: str, fl_cell: dict[str, Any]) -> None:
    """将修复循环诊断样本追加写入 ``fixloop-cases.jsonl``。"""
    with contextlib.suppress(OSError):
        cases_path = data_dir / "fixloop-cases.jsonl"
        cases_path.parent.mkdir(parents=True, exist_ok=True)
        with cases_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps({"corpus": task_id, "cell": fl_cell}, ensure_ascii=False)
                + "\n"
            )


def _finalize_tex_result(  # noqa: PLR0913 -- 终态判定所需显式上下文
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    secrets: Secrets,
    result: RunResult,
    *,
    share_sourced: bool,
    share_stats: dict[str, int] | None,
    fixloop_emitted: bool,
) -> None:
    """根据编译结果、修复记录与块失败数推进任务终态并落盘修复样本。"""
    if result.reject_at is not None:
        runner.finish_terminal(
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
        return

    fl_cell = result.stats.get("fixloop")
    if fl_cell:
        if not fixloop_emitted:
            runner.emit_fixloop(task_id, fl_cell, secrets.api_key)
        _record_fixloop_case(runner.data_dir, task_id, fl_cell)

    has_zh_pdf = bool(result.artifacts and result.artifacts.zh_pdf is not None)
    failed = runner.store.chunks.chunk_counts(task_id)["failed"]
    stats_extra: dict[str, Any] = {
        **({"share": share_stats} if share_stats is not None else {}),
        **({"fixloop": fl_cell.get("verdict")} if fl_cell else {}),
    }

    if result.status == "clean" and failed == 0:
        runner.finish_terminal(task_id, row, "done", stats_extra=stats_extra)
    elif result.status != "fail" or has_zh_pdf:
        err: dict[str, Any] = {
            "code": "compile",
            "message": "有 pdf 但判据未全绿或块级失败",
            "retryable": True,
            **({"share": share_stats} if share_stats is not None else {}),
            **({"fixloop": fl_cell} if fl_cell else {}),
        }
        runner.finish_terminal(
            task_id, row, "partial", err=err, stats_extra=stats_extra
        )
    elif share_sourced:
        runner.finish_terminal(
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
        fault_err: dict[str, Any] = {
            "code": "fixloop_exhausted" if fl_cell else "compile",
            "message": "zh compile: no pdf",
            "retryable": True,
            **({"fixloop": fl_cell} if fl_cell else {}),
        }
        runner.finish_terminal(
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


async def run_tex_or_share(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- TeX 端到端阶段编排
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
    *,
    is_share_import: bool,
) -> None:
    """端到端执行 ``arxiv``、``upload_tex`` 或 ``share`` 类型任务。"""
    task_root = runner.task_dir(task_id)
    task_root.mkdir(parents=True, exist_ok=True)
    if await fetch_tex_source(runner, task_id, row, secrets, task_root, cancel_flag):
        return

    base_dir = task_root / "base"
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    fm = front_matter_of(opts)
    cb = PipelineCallbacks(
        on_log=lambda ln: runner.emit_log(task_id, ln, secrets.api_key),
        on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
        should_cancel=cancel_flag.is_set,
    )

    main_rel = str(row.get("main_tex") or "")
    if not runner.store.chunks.has_chunks(task_id):
        runner.emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])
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
        opts = runner.merge_options(
            task_id,
            row,
            extra_fields={"main_tex": main_rel},
            front_matter={k: k in fm for k in ("abstract", "title", "author")},
        )
        runner.store.chunks.insert_chunks(task_id, parsed.chunk_rows)
        runner.emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])
    else:
        parsed = await asyncio.to_thread(
            parse_base, base_dir, main_rel, front_matter=fm, callbacks=cb
        )
        _total_c, reset_c = runner.store.chunks.reconcile_parsed_chunks(
            task_id, parsed.chunk_rows
        )
        if reset_c > 0:
            runner.emit_log(
                task_id,
                f"解析占位符更新：重置 {reset_c} 个变动分块为待译（保留其余已译分块）",
                secrets.api_key,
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
        on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
    )
    if share_sourced:
        try:
            share_stats = await apply_share_reconcile(
                runner, task_id, task_root, cancel_flag
            )
        except ShareRejectError as e:
            if is_share_import:
                raise
            runner.emit_warning(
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
            opts = runner.merge_options(task_id, row, remove=rem)

    task_translator: Translator | None = None
    task_usage, task_usage_sink = new_usage_meter()
    served_by: dict[str, int] = {}
    prefix: PaperPromptPrefix | None = None
    seg_cache: SegmentCache | NullSegmentCache | None = None
    resid_cache: SegmentCache | NullSegmentCache | None = None
    en_abort = threading.Event()
    en_cleanup_lock = threading.Lock()
    en_thread_done = threading.Event()
    en_outer_left = False
    en_cleaned = False
    en_task: asyncio.Task[tuple[Path | None, set[str]]] | None = None
    en_prefetch_dir: Path | None = None

    def _on_served(label: str) -> None:
        served_by[label] = served_by.get(label, 0) + 1

    try:
        if not share_sourced and runner.store.chunks.has_chunks(task_id):
            task_translator = resolve_translator(
                data_dir=runner.data_dir,
                run_ctx=RunContext(task_id, row, secrets, task_root),
                options=opts,
                settings_store=runner.settings_store,
                channels_store=runner.channels_store,
                translator_factory=runner.translator_factory,
                sink=task_usage_sink,
                on_warning=lambda c, m: runner.emit_warning(
                    task_id, c, m, secrets.api_key
                ),
                on_served=_on_served,
            )
            for c in translator_clients(task_translator):
                c.usage_sink = task_usage_sink

        # 在译前启动隔离的 en.pdf 预编译，使 LLM 等待期与 TeX 编译充分重叠
        if not is_share_import:
            route_prefer = str(opts.get("engine") or cfg_json.get("engine") or "auto")
            prefetch_route = route_project(base_dir, prefer=route_prefer)
            if _should_prefetch_en(
                runner, is_share_import=is_share_import, route=prefetch_route
            ):
                prefetch_rev = int(row.get("published_rev") or 0) + 1
                en_prefetch_dir = (
                    task_root / "builds" / f"rev-{prefetch_rev}-en-prefetch"
                )
                primary_eng_name = prefetch_route.engines[0]
                en_eng = (
                    runner.engine_factory(primary_eng_name)
                    if runner.engine_factory is not None
                    else engine_for(primary_eng_name)
                )
                prefetch_seq_marks = opt_switch(
                    opts,
                    "seq_marks",
                    lambda: not env_flag(ENV_NO_SEQ_MARKS, default=False),
                )
                prefetch_policy = RepairPolicy.resolve(opts)
                en_cb = PipelineCallbacks(
                    on_log=lambda ln: runner.emit_log(task_id, ln, secrets.api_key),
                    on_warning=lambda c, m: runner.emit_warning(
                        task_id, c, m, secrets.api_key
                    ),
                    should_cancel=lambda: cancel_flag.is_set() or en_abort.is_set(),
                )

                def _run_en_prefetch() -> tuple[Path | None, set[str]]:
                    nonlocal en_cleaned
                    assert en_prefetch_dir is not None  # noqa: S101
                    try:
                        if en_abort.is_set() or cancel_flag.is_set():
                            return None, set()
                        return compile_en_pdf(
                            base_dir,
                            en_prefetch_dir / "en",
                            en_prefetch_dir / "en.pdf",
                            main_rel,
                            en_eng,
                            scans,
                            seq_marks=prefetch_seq_marks,
                            timeout=runner.compile_timeout,
                            fixloop_on=prefetch_policy.fixloop,
                            callbacks=en_cb,
                            probe_fn=_safe_probe,
                        )
                    finally:
                        should_clean = False
                        with en_cleanup_lock:
                            en_thread_done.set()
                            if (en_outer_left or en_abort.is_set()) and not en_cleaned:
                                en_cleaned = True
                                should_clean = True
                        if should_clean:
                            with contextlib.suppress(OSError):
                                shutil.rmtree(en_prefetch_dir, ignore_errors=True)

                en_task = asyncio.create_task(asyncio.to_thread(_run_en_prefetch))

        if not share_sourced:
            tr_out = await run_translate_stage(
                runner,
                task_id,
                row,
                secrets,
                task_root,
                scans,
                glossary,
                cancel_flag,
                translator=task_translator,
                usage_meter=(task_usage, task_usage_sink),
            )
            if isinstance(tr_out, tuple) and len(tr_out) == 2:  # noqa: PLR2004 -- (prefix, seg_cache)
                prefix, seg_cache = tr_out

        runner.emit_stage(task_id, "compiling", "编译", PROGRESS["compiling"][0])
        opts = row_json(runner.store.get(task_id) or row, "options_json")
        db_rows = runner.store.all_chunks(task_id)
        translations = _delivered_translations(db_rows)
        next_rev = int(row.get("published_rev") or 0) + 1
        policy = RepairPolicy.resolve(opts)
        resid_sweep_enabled = opt_switch(
            opts, "resid_sweep", lambda: not env_flag(ENV_NO_RESID_SWEEP, default=False)
        )
        if not share_sourced and resid_sweep_enabled:
            resid_cache = make_resid_segment_cache(
                runner.store,
                model=str(row["model"]),
                target_lang=str(row["target_lang"]),
                secrets=secrets,
                options=opts,
            )

        # 若编译期需 LLM 但译前未建翻译器（例如 0 块工程开启 fixloop_llm），按需补建单实例
        need_compile_llm = not share_sourced and (
            policy.logfix
            or resid_sweep_enabled
            or opt_switch(opts, "fixloop_llm", lambda: False)
        )
        if task_translator is None and need_compile_llm:
            with contextlib.suppress(AuthError):
                task_translator = _make_stage_translator(
                    runner,
                    RunContext(task_id, row, secrets, task_root),
                    opts,
                    sink=task_usage_sink,
                )
                for c in translator_clients(task_translator):
                    c.usage_sink = task_usage_sink

        llm_hook = None
        if (
            not share_sourced
            and task_translator is not None
            and opt_switch(opts, "fixloop_llm", lambda: False)
            and (runner.translator_factory is not None or secrets.api_key)
        ):
            llm_hook = make_llm_hook(
                translator=task_translator,
                loop=asyncio.get_running_loop(),
                model=secrets.model or str(row["model"]),
            )

        run_cfg = RunConfig(
            work_dir=task_root,
            engine=str(opts.get("engine") or cfg_json.get("engine") or "auto"),
            target_lang=str(row["target_lang"]),
            model=str(row["model"]),
            front_matter=fm,
            compile_timeout=runner.compile_timeout,
            concurrency=int(
                opts.get("concurrency") or cfg_json.get("concurrency") or 10
            ),
            seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
            resid_sweep=opts.get("resid_sweep") if "resid_sweep" in opts else None,
            logfix_on=policy.logfix,
            fixloop_on=policy.fixloop,
            glossary=glossary,
            share_sourced=share_sourced,
            compile_en=True,
            engine_factory=runner.engine_factory,
            llm_hook=llm_hook,
        )

        fixloop_emitted = False

        def _on_fixloop(cell: dict[str, Any]) -> None:
            nonlocal fixloop_emitted
            fixloop_emitted = True
            runner.emit_fixloop(task_id, cell, secrets.api_key)

        publish_cb = PipelineCallbacks(
            on_log=lambda ln: runner.emit_log(task_id, ln, secrets.api_key),
            on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
            on_fixloop=_on_fixloop,
            on_logfix=lambda rep: runner.emit_logfix(task_id, rep, secrets.api_key),
            on_publish=lambda rev, eng, arts: runner.publish_artifacts_atomic(
                task_id, rev, eng, arts
            ),
            should_cancel=cancel_flag.is_set,
        )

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
            translator=task_translator if not share_sourced else None,
            glossary=glossary,
            policy=policy,
            prefix=prefix,
            cache=seg_cache,
            resid_cache=resid_cache,
            en_prefetch_task=en_task,
        )
    finally:
        if en_task is not None and not en_task.done():
            en_abort.set()
            en_task.cancel()
            await asyncio.gather(en_task, return_exceptions=True)
        if en_prefetch_dir is not None:
            should_clean_outer = False
            with en_cleanup_lock:
                en_outer_left = True
                if (en_task is None or en_thread_done.is_set()) and not en_cleaned:
                    en_cleaned = True
                    should_clean_outer = True
            if should_clean_outer:
                with contextlib.suppress(OSError):
                    shutil.rmtree(en_prefetch_dir, ignore_errors=True)
        with contextlib.suppress(Exception):
            _flush_seg_cache(runner, seg_cache)
        with contextlib.suppress(Exception):
            _flush_seg_cache(runner, resid_cache)
        _record_usage_delta(runner, task_id, row, drain_usage_meter(task_usage))
        if served_by:
            runner.merge_options(task_id, row, served_by=served_by)
        await aclose_translator(task_translator)

    sync_logfix_chunks(
        runner,
        task_id,
        row,
        db_rows,
        translations,
        result.stats.get("updated_translations"),
    )
    _finalize_tex_result(
        runner,
        task_id,
        row,
        secrets,
        result,
        share_sourced=share_sourced,
        share_stats=share_stats,
        fixloop_emitted=fixloop_emitted,
    )
    await maybe_share_pack(
        runner, task_id, task_root, secrets, share_sourced=share_sourced
    )


async def execute_retranslate(  # noqa: PLR0913, PLR0917 -- 单块重译显式任务参数
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    seq: int,
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """基于不可变 ``base/`` 执行单块重译并原子发布新修订版。"""
    task_root = runner.task_dir(task_id)
    base_dir = task_root / "base"
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    engine_name = str(row.get("published_engine") or "hjfy-pdflatex")
    files = runner.store.files.list_files(task_id)
    prior_build_dir = (
        (task_root / str(files["dual_json"]["path"])).parent
        if "dual_json" in files
        else None
    )

    usage, usage_sink = new_usage_meter()
    try:
        translator = _make_stage_translator(
            runner, RunContext(task_id, row, secrets, task_root), opts, sink=usage_sink
        )
    except AuthError as e:
        runner.emit_log(
            task_id, f"retranslate skipped（无 BYOK）: {e}", secrets.api_key, force=True
        )
        return
    for c in translator_clients(translator):
        c.usage_sink = usage_sink

    db_rows = runner.store.all_chunks(task_id)
    glossary = load_task_glossary(base_dir, cfg_json, opts)
    loaded_prefix = load_prompt_prefix(task_root / "export-state" / PROMPT_PREFIX_FILE)
    seg_cache = make_segment_cache(
        runner.store,
        base_dir=base_dir,
        model=str(row["model"]),
        target_lang=str(row["target_lang"]),
        secrets=secrets,
        cfg=cfg_json,
        options=opts,
        reasoning_effort=runner.reasoning_effort_for(secrets),
    )
    run_cfg = RunConfig(
        work_dir=task_root,
        engine=engine_name,
        target_lang=str(row["target_lang"]),
        model=str(row["model"]),
        front_matter=front_matter_of(opts),
        compile_timeout=runner.compile_timeout,
        seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
        engine_factory=runner.engine_factory,
    )
    cb = PipelineCallbacks(
        on_log=lambda ln: runner.emit_log(task_id, ln, secrets.api_key, force=True),
        on_warning=lambda c, m: runner.emit_warning(
            task_id, c, m, secrets.api_key, force=True
        ),
        on_publish=lambda rev, eng, arts: runner.publish_artifacts_atomic(
            task_id, rev, eng, arts, force=True
        ),
        should_cancel=cancel_flag.is_set,
    )

    try:
        res = await retranslate_chunk(
            work_dir=task_root,
            base_dir=base_dir,
            main_rel=str(row.get("main_tex") or ""),
            target_seq=seq,
            chunk_rows=db_rows,
            translations=_delivered_translations(db_rows),
            published_rev=int(row.get("published_rev") or 0),
            engine_name=engine_name,
            translator=translator,
            config=run_cfg,
            prior_build_dir=prior_build_dir,
            prior_had_zh_pdf="zh_pdf" in files,
            glossary=glossary,
            prefix=loaded_prefix,
            cache=seg_cache,
            callbacks=cb,
        )
    finally:
        with contextlib.suppress(Exception):
            _flush_seg_cache(runner, seg_cache)
        _record_usage_delta(runner, task_id, row, drain_usage_meter(usage))
        await aclose_translator(translator)

    fresh_row = runner.store.get(task_id) or row
    cached = int(fresh_row.get("cached_chunks") or 0)
    progress = int(fresh_row.get("progress") or 100)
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
            cached=cached,
            progress=progress,
        )
        runner.bus.publish(
            task_id,
            "chunk",
            {
                "done": counts["done"],
                "total": counts["total"],
                "cached": cached,
                "failed": counts["failed"],
                "items": [{"seq": seq, "status": "ok"}],
            },
        )
    elif res.chunk_id and res.error_code:
        runner.store.update_chunk_and_recount(
            task_id,
            res.chunk_id,
            {"error_code": res.error_code},
            cached=cached,
            progress=progress,
        )
    runner.emit_log(task_id, f"retranslate: {res.message}", secrets.api_key, force=True)
    runner.store.tasks.heartbeat(task_id)


__all__ = [
    "execute_retranslate",
    "run_tex_or_share",
]
