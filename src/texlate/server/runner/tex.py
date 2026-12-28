"""TeX、共享缓存与单块重译任务的端到端编排器。"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.cases import CaseSink
from texlate.compile.engine import RouteDecision, engine_for, route_project
from texlate.core.config import (
    ENV_NO_RESID_SWEEP,
    ENV_NO_SEQ_MARKS,
    env_flag,
    opt_switch,
)
from texlate.pipeline._artifacts import compile_en_pdf
from texlate.pipeline._revision import RevisionMismatchError, same_rows
from texlate.pipeline.candidate import new_candidate_dir
from texlate.pipeline.config import (
    FAILED_DB,
    PROMPT_PREFIX_FILE,
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    ShareRejectError,
    StageError,
    context_guidance_of,
    delivered_db,
    front_matter_of,
    load_prompt_prefix,
    row_json,
)
from texlate.pipeline.logfix import make_llm_hook
from texlate.pipeline.retranslate import retranslate_chunk
from texlate.pipeline.tex import compile_and_align_revision, parse_base, prepare_base
from texlate.pipeline.tex_base import _safe_probe
from texlate.pipeline.tex_compile import replay_revision
from texlate.server._common import confine_task_path, published_input_root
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
    WorkingChunks,
    make_resid_segment_cache,
)
from texlate.server.runner.translate import (
    apply_share_reconcile,
    run_translate_stage,
)
from texlate.server.runner.translators import (
    aclose_translator,
    drain_usage_meter,
    load_task_glossary,
    new_usage_meter,
    resolve_translator,
    translator_clients,
)
from texlate.server.store import RevisionInput
from texlate.xlat.client import AuthError
from texlate.xlat.hymt import is_hymt
from texlate.xlat.pipeline import MockTranslator
from texlate.xlat.sent_groups import sent_groups_enabled

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from texlate.pipeline.config import BuildArtifacts, RunResult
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
    runner.store.usage.record_usage(task_id, model=str(row["model"]), **usage)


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


_PROVIDER_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {"provider_error", "provider_auth", "provider_rate", "provider_timeout"}
)
_VALIDATE_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {"validate", "placeholder_mismatch"}
)


def _partial_compile_message(
    chunk_rows: Sequence[Mapping[str, Any]],
    *,
    failed: int,
    compile_clean: bool,
) -> str:
    """将 ``partial`` 编译终态概括为面向用户的简洁中文说明。"""
    parts: list[str] = []
    if failed > 0:
        codes = {
            str(r.get("error_code") or "")
            for r in chunk_rows
            if r.get("status") in FAILED_DB
        }
        if codes and codes <= _PROVIDER_ERROR_CODES:
            parts.append(f"含 {failed} 段因接口异常保留原文")
        elif codes and codes <= _VALIDATE_ERROR_CODES:
            parts.append(f"含 {failed} 段校验未通过保留原文")
        else:
            parts.append(f"含 {failed} 段保留原文")
    if not compile_clean:
        parts.append("编译有警告")
    return "，".join(parts) or "部分完成"


def _finalize_tex_result(  # noqa: PLR0913 -- 终态判定所需显式上下文
    runner: TaskRunner,
    task_id: str,
    row: Mapping[str, Any],
    secrets: Secrets,
    result: RunResult,
    *,
    cancel_flag: threading.Event,
    rows: list[dict[str, Any]],
    share_sourced: bool,
    share_stats: dict[str, int] | None,
    fixloop_emitted: bool,
    revision_input: RevisionInput | None = None,
) -> None:
    """根据编译结果、修复记录与块失败数推进任务终态并落盘修复样本。"""
    if result.artifacts is not None:
        if not row["published_rev"] or (
            result.reject_at is None
            and result.status != "fail"
            and result.artifacts.zh_pdf is not None
        ):
            _publish_tex(
                runner,
                row,
                result.artifacts,
                rows,
                cancel_flag,
                revision_input=revision_input,
            )
        else:
            shutil.rmtree(result.artifacts.build_dir, ignore_errors=True)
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
        with contextlib.suppress(OSError):
            CaseSink(runner.data_dir / "fixloop-cases.jsonl").record(
                fl_cell, corpus_id=task_id
            )

    has_zh_pdf = bool(result.artifacts and result.artifacts.zh_pdf is not None)
    failed = runner.store.chunks.chunk_counts(task_id)["failed"]
    stats_extra: dict[str, Any] = {
        **({"share": share_stats} if share_stats is not None else {}),
        **({"fixloop": fl_cell.get("verdict")} if fl_cell else {}),
    }

    if result.status == "clean" and failed == 0:
        runner.finish_terminal(task_id, row, "done", stats_extra=stats_extra)
    elif result.status != "fail" or has_zh_pdf:
        msg = _partial_compile_message(
            runner.store.chunks.all_chunks(task_id) if failed > 0 else (),
            failed=failed,
            compile_clean=(result.status == "clean"),
        )
        err: dict[str, Any] = {
            "code": "compile",
            "message": msg,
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


def _publish_tex(  # noqa: PLR0913
    runner: TaskRunner,
    row: Mapping[str, Any],
    artifacts: BuildArtifacts,
    rows: list[dict[str, Any]],
    cancel_flag: threading.Event,
    *,
    retranslate: bool = False,
    revision_input: RevisionInput | None = None,
) -> None:
    """只接收本轮封存的新目录。提交失败时丢弃该候选。"""
    task_id = row["id"]
    if cancel_flag.is_set():
        shutil.rmtree(artifacts.build_dir, ignore_errors=True)
        raise asyncio.CancelledError
    try:
        runner.publish_artifacts_atomic(
            task_id,
            int(row["published_rev"]) + 1,
            artifacts.engine,
            artifacts,
            execution_no=row["execution_no"],
            chunk_rows=rows,
            force=retranslate,
            revision_input=revision_input,
        )
    except BaseException:
        if artifacts.build_dir.parent == runner.task_dir(task_id) / "builds":
            shutil.rmtree(artifacts.build_dir, ignore_errors=True)
        raise


async def _rebuild_only(
    runner: TaskRunner,
    row: Mapping[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
    callbacks: PipelineCallbacks,
) -> None:
    """换引擎时只使用已发布译稿，不运行取源、翻译或共享缓存阶段。"""
    tid = row["id"]
    root = runner.task_dir(tid)
    opts = row_json(row, "options_json")
    code = "compile"
    runner.emit_stage(tid, "compiling", "重建译稿", PROGRESS["compiling"][0])
    rec = runner.store.files.file_record(tid, "dual_json")
    dual = confine_task_path(root, rec["path"]) if rec else None
    if not rec or dual is None or rec["rev"] != row["published_rev"]:
        raise StageError(
            code, "已发布译稿缺少可核对的清单，保留旧版", stage="compiling"
        )
    try:
        result = await replay_revision(
            base_dir=published_input_root(root, row) / "base",
            prior_build_dir=dual.parent,
            main_rel=row["main_tex"],
            rev=row["published_rev"] + 1,
            config=RunConfig(
                work_dir=root,
                engine=opts["engine"],
                target_lang=row["target_lang"],
                front_matter=front_matter_of(opts),
                compile_timeout=runner.compile_timeout,
                seq_marks=opts.get("seq_marks"),
                engine_factory=runner.engine_factory,
                logfix_on=False,
                resid_sweep=False,
                fixloop_on=RepairPolicy.resolve(opts).fixloop,
            ),
            callbacks=callbacks,
        )
    except RevisionMismatchError as exc:
        raise StageError(code, f"无法重建，保留旧版。{exc}", stage="compiling") from exc
    rows = runner.store.all_chunks(tid)
    if result.artifacts is not None and not same_rows(
        rows, result.stats["effective_rows"]
    ):
        shutil.rmtree(result.artifacts.build_dir, ignore_errors=True)
        raise StageError(code, "重建与已发布译块不一致，保留旧版", stage="compiling")
    _finalize_tex_result(
        runner,
        tid,
        row,
        secrets,
        result,
        cancel_flag=cancel_flag,
        rows=rows,
        share_sourced=False,
        share_stats=None,
        fixloop_emitted=False,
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
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    fm = front_matter_of(opts)
    cb = PipelineCallbacks(
        on_log=lambda ln: runner.emit_log(task_id, ln, secrets.api_key),
        on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
        should_cancel=cancel_flag.is_set,
    )

    if opts.get("rebuild_only"):
        await _rebuild_only(runner, row, secrets, cancel_flag, cb)
        return
    await fetch_tex_source(runner, task_id, row, secrets, task_root, cancel_flag)
    main_rel = str(row.get("main_tex") or "")
    # 旧稿仍可被阅读与导出。候选输入未被提交时只归本轮所有，由终态瘦身回收。
    published = bool(row["published_rev"])
    input_root = (
        Path(tempfile.mkdtemp(dir=task_root, prefix="inputs-"))
        if published
        else task_root
    )
    base_dir = input_root / "base"
    working: WorkingChunks | None = None
    resume = not published and runner.store.chunks.has_chunks(task_id)
    runner.emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])
    marker = base_dir / ".base-done"
    if not marker.is_file():
        main_rel, _norm = await asyncio.to_thread(
            prepare_base,
            task_root / "src",
            base_dir,
            main_override=str(opts.get("main") or main_rel),
            callbacks=cb,
        )
        marker.touch()
    parsed = await asyncio.to_thread(
        parse_base, base_dir, main_rel, front_matter=fm, callbacks=cb
    )
    if not resume:
        if published:
            working = WorkingChunks(parsed.chunk_rows)
            if main_rel == row["main_tex"] and not row["is_mock"]:
                runner.store.chunks.restore_translations(
                    working.rows, runner.store.all_chunks(task_id)
                )
        else:
            opts = runner.merge_options(
                task_id,
                row,
                extra_fields={"main_tex": main_rel},
                front_matter={k: k in fm for k in ("abstract", "title", "author")},
            )
            runner.store.chunks.insert_chunks(task_id, parsed.chunk_rows)
        runner.emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])
    else:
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

    share_sourced = is_share_import or (not published and bool(opts.get("share")))
    share_stats: dict[str, int] | None = None
    if (
        not published
        and not is_share_import
        and row["kind"] == "arxiv"
        and secrets.pinned is None  # 公开共享包不带渠道，无法证明来自指定渠道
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
                runner, task_id, task_root, cancel_flag, working=working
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
        has_chunks = (
            bool(working.rows)
            if working is not None
            else runner.store.chunks.has_chunks(task_id)
        )
        if not share_sourced and has_chunks:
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

        # 译前预编译仅在无需译期原生 tlxs.* 句标时启动（避免白编后被丢弃重编）
        if not is_share_import:
            route_prefer = str(opts.get("engine") or cfg_json.get("engine") or "auto")
            prefetch_route = route_project(base_dir, prefer=route_prefer)
            prefetch_seq_marks = opt_switch(
                opts,
                "seq_marks",
                lambda: not env_flag(ENV_NO_SEQ_MARKS, default=False),
            )
            primary_eng_name = (
                prefetch_route.engines[0] if prefetch_route.engines else ""
            )
            skip_for_native_tlxs = (
                primary_eng_name == "hjfy-pdflatex"
                and prefetch_seq_marks
                and sent_groups_enabled(
                    translation_only=is_hymt(
                        getattr(task_translator, "model", "")
                        or secrets.model
                        or str(row["model"])
                    ),
                    prompt_domain="latex",
                )
            )
            if not skip_for_native_tlxs and _should_prefetch_en(
                runner, is_share_import=is_share_import, route=prefetch_route
            ):
                en_prefetch_dir = new_candidate_dir(task_root)
                en_eng = (
                    runner.engine_factory(primary_eng_name)
                    if runner.engine_factory is not None
                    else engine_for(primary_eng_name)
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
                input_root,
                scans,
                glossary,
                cancel_flag,
                working=working,
                translator=task_translator,
                usage_meter=(task_usage, task_usage_sink),
            )
            if isinstance(tr_out, tuple) and len(tr_out) == 2:  # noqa: PLR2004 -- (prefix, seg_cache)
                prefix, seg_cache = tr_out

        runner.emit_stage(task_id, "compiling", "编译", PROGRESS["compiling"][0])
        opts = row_json(runner.store.get(task_id) or row, "options_json")
        if isinstance(task_translator, MockTranslator):
            opts["mock_run"] = 1
        db_rows = (
            working.rows if working is not None else runner.store.all_chunks(task_id)
        )
        translations = _delivered_translations(db_rows)
        next_rev = int(row.get("published_rev") or 0) + 1
        if is_hymt(
            getattr(task_translator, "model", "") or secrets.model or row["model"]
        ):
            opts.update(resid_sweep=False, logfix=False, fixloop_llm=False)
        policy = RepairPolicy.resolve(opts)
        resid_sweep_enabled = opt_switch(
            opts, "resid_sweep", lambda: not env_flag(ENV_NO_RESID_SWEEP, default=False)
        )
        if not share_sourced and resid_sweep_enabled:
            resid_cache = make_resid_segment_cache(
                runner.store,
                tenant=str(row.get("tenant") or "local"),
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
            context_guidance=context_guidance_of(opts, cfg_json),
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

    _finalize_tex_result(
        runner,
        task_id,
        row,
        secrets,
        result,
        cancel_flag=cancel_flag,
        rows=result.stats.get("effective_rows", db_rows),
        share_sourced=share_sourced,
        share_stats=share_stats,
        fixloop_emitted=fixloop_emitted,
        revision_input=RevisionInput(
            input_root.name, main_rel, isinstance(task_translator, MockTranslator)
        )
        if published
        else None,
    )
    if (
        published
        and (runner.store.get(task_id) or {}).get("published_input") != input_root.name
    ):
        return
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
    input_root = published_input_root(task_root, row)
    base_dir = input_root / "base"
    opts = row_json(row, "published_options_json") or row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    engine_name = str(row.get("published_engine") or "hjfy-pdflatex")
    files = runner.store.files.list_files(task_id)
    rec = files.get("dual_json")
    dual = confine_task_path(task_root, rec["path"]) if rec else None
    if row["published_rev"] and (
        not rec or dual is None or rec["rev"] != row["published_rev"]
    ):
        runner.emit_log(
            task_id, "重译缺少已发布文件，保留旧版", secrets.api_key, force=True
        )
        return
    prior_build_dir = dual.parent if dual else None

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
    loaded_prefix = load_prompt_prefix(input_root / "export-state" / PROMPT_PREFIX_FILE)
    run_cfg = RunConfig(
        work_dir=task_root,
        engine=engine_name,
        target_lang=str(row["target_lang"]),
        model=str(row["model"]),
        front_matter=front_matter_of(opts),
        context_guidance=context_guidance_of(opts, cfg_json),
        compile_timeout=runner.compile_timeout,
        seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
        engine_factory=runner.engine_factory,
    )
    cb = PipelineCallbacks(
        on_log=lambda ln: runner.emit_log(task_id, ln, secrets.api_key, force=True),
        on_warning=lambda c, m: runner.emit_warning(
            task_id, c, m, secrets.api_key, force=True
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
            callbacks=cb,
        )
    finally:
        _record_usage_delta(runner, task_id, row, drain_usage_meter(usage))
        await aclose_translator(translator)

    if res.ok and res.published and res.translation is not None:
        if res.artifacts is None:
            msg = "retranslation missing artifacts"
            raise ValueError(msg)
        _publish_tex(
            runner,
            row,
            res.artifacts,
            res.effective_rows,
            cancel_flag,
            retranslate=True,
        )
        counts = runner.store.chunks.chunk_counts(task_id)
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
    elif (
        res.chunk_id
        and res.error_code in ("provider_error", "validate")
        and not cancel_flag.is_set()
    ):
        runner.store.chunks.record_retranslate_error(
            task_id,
            res.chunk_id,
            res.error_code,
            parent=row["published_rev"],
            execution_no=row["execution_no"],
        )
    runner.emit_log(task_id, f"retranslate: {res.message}", secrets.api_key, force=True)
    runner.store.tasks.heartbeat(task_id)


__all__ = [
    "execute_retranslate",
    "run_tex_or_share",
]
