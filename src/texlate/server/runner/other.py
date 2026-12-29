"""非 TeX 任务执行器：arXiv HTML、DOCX/EPUB 双语插译与 PDF/BabelDOC。"""

from __future__ import annotations

import asyncio
import shutil
from typing import TYPE_CHECKING, Any

from texlate.arxiv.fetch import Fetcher
from texlate.arxiv.ratelimit import RateLimiter
from texlate.core.logging import scrub
from texlate.core.sandbox import find_tool
from texlate.llm.mock import MockTranslator
from texlate.pipeline.config import (
    BuildArtifacts,
    PipelineCallbacks,
    StageError,
)
from texlate.pipeline.doc import run_doc_pipeline
from texlate.pipeline.html import (
    emit_html_artifacts,
    fetch_arxiv_html_doc,
    html_chunk_rows,
    html_ph_frag_map,
)
from texlate.pipeline.pdf import (
    BabeldocJob,
    lang_out_for,
    run_babeldoc,
    write_glossary_csv,
)
from texlate.pipeline.pdf import default_timeout as babeldoc_default_timeout
from texlate.pipeline.tex import build_dual_and_seqpos
from texlate.server.runner.state import (
    PROGRESS,
    RunContext,
    Secrets,
    file_meta,
    scrub_deep,
)
from texlate.server.runner.translate import run_translate_stage
from texlate.server.runner.translators import (
    aclose_translator,
    live_token_breakdown,
    load_task_glossary,
    new_usage_meter,
    record_usage_delta,
    resolve_translator,
)
from texlate.server.store import PIPE_TO_DB, row_json

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from texlate.llm.types import ChunkResult
    from texlate.server.runner.core import TaskRunner


async def run_html_task(
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """端到端执行 ``arxiv_html`` 任务。"""
    task_root = runner.task_dir(task_id)
    src_dir = task_root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    if not (src_dir / ".fetch-done").is_file():
        runner.emit_stage(task_id, "fetching", "取源", PROGRESS["fetching"][0])

        def _do_html_fetch() -> Any:  # noqa: ANN401 -- 延迟引用外部 fetch 结果对象
            own = runner.fetcher is None
            cache = runner.source_cache()
            fetcher = runner.fetcher or Fetcher(
                RateLimiter(cache.root / "ratelimit.json")
            )
            try:
                return fetch_arxiv_html_doc(str(row["arxiv_id"]), fetcher=fetcher)
            finally:
                if own:
                    fetcher.close()

        fetched = await asyncio.to_thread(_do_html_fetch)
        upd = {
            "arxiv_id": (
                f"{fetched.base_id}v{fetched.version}"
                if fetched.version
                else fetched.base_id
            ),
            "title": fetched.doc.title,
        }
        runner.store.tasks.update_fields(task_id, **upd)
        row.update(upd)
        runner.bind_resolved_cache_key(
            task_id, row, secrets, fetched.base_id, fetched.version, source="html"
        )
        src_html = src_dir / "index.html"
        src_html.write_text(fetched.html, encoding="utf-8", newline="")
        size, sha = file_meta(src_html)
        runner.store.files.put_file(
            task_id, "src_html", "src/index.html", size=size, sha256=sha
        )
        (src_dir / ".fetch-done").write_text("", encoding="utf-8", newline="")
        runner.emit_stage(task_id, "fetching", "取源完成", PROGRESS["fetching"][1])
        html_doc = fetched.doc
    else:
        from texlate.arxiv.html import parse_arxiv_html  # noqa: PLC0415 -- 仅续跑命中分支按需加载

        html_doc = parse_arxiv_html(
            (src_dir / "index.html").read_text(encoding="utf-8"),
            arxiv_id=str(row["arxiv_id"]),
        )

    if not runner.store.chunks.has_chunks(task_id):
        runner.emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])
        runner.store.chunks.insert_chunks(task_id, html_chunk_rows(html_doc))
        runner.emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])

    await run_translate_stage(
        runner,
        task_id,
        row,
        secrets,
        task_root,
        {},
        None,
        cancel_flag,
        extra_ph_frags=html_ph_frag_map(html_doc),
    )

    runner.emit_stage(task_id, "compiling", "生成阅读页", PROGRESS["compiling"][0])
    rev = int(row.get("published_rev") or 0) + 1
    build_dir = task_root / "builds" / f"rev-{rev}-html"
    emitted = await asyncio.to_thread(
        emit_html_artifacts,
        src_dir / "index.html",
        build_dir,
        runner.store.all_chunks(task_id),
        arxiv_id=str(row["arxiv_id"]),
        n_blocks=len(html_doc.blocks),
        should_cancel=cancel_flag.is_set,
    )
    arts = BuildArtifacts(rev=rev, engine="html", build_dir=build_dir, files=emitted)
    runner.publish_artifacts_atomic(task_id, rev, "html", arts)
    failed = runner.store.chunks.chunk_counts(task_id)["failed"]
    if failed == 0:
        runner.finish_terminal(task_id, row, "done")
    else:
        runner.finish_terminal(
            task_id,
            row,
            "partial",
            err={
                "code": "translate",
                "message": "有块级失败，译文 HTML 部分生成",
                "retryable": True,
            },
        )


async def run_doc_task(  # noqa: C901, PLR0915 -- 文档插译完整生命周期
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """执行 DOCX 或 EPUB 双语插译导出任务。"""
    task_root = runner.task_dir(task_id)
    uploads = sorted((task_root / "upload").glob("*"))
    if not uploads:
        code, msg = "internal", "upload payload missing"
        raise StageError(code, msg, stage="translating")
    src = uploads[0]
    size, sha = await asyncio.to_thread(file_meta, src)
    runner.store.files.put_file(
        task_id, "src_tar", f"upload/{src.name}", size=size, sha256=sha
    )
    runner.emit_stage(task_id, "translating", "文档插译", PROGRESS["translating"][0])

    ext = src.suffix.lower()
    if ext not in (".docx", ".epub"):
        ext = f".{row['kind']}"
    dst = task_root / f"{src.stem}_bilingual{ext}"
    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")

    usage, usage_sink = new_usage_meter()
    translator = resolve_translator(
        data_dir=runner.data_dir,
        run_ctx=RunContext(task_id, row, secrets, task_root),
        options=opts,
        settings_store=runner.settings_store,
        channels_store=runner.channels_store,
        translator_factory=runner.translator_factory,
        sink=usage_sink,
        on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
    )
    if runner.translator_factory is None and isinstance(translator, MockTranslator):
        runner.emit_warning(
            task_id,
            "mock_translator",
            "使用 MockTranslator（显式 mock 模式）",
            secrets.api_key,
        )

    is_mock = isinstance(translator, MockTranslator)
    prior_usage = runner.store.usage.usage_for(task_id)
    prior_prompt = int(prior_usage["prompt_tokens"]) if prior_usage is not None else 0
    prior_completion = (
        int(prior_usage["completion_tokens"]) if prior_usage is not None else 0
    )
    prior_cached = int(prior_usage["cached_tokens"]) if prior_usage is not None else 0
    prior_real_tokens = prior_prompt + prior_completion
    total_cnt = 0
    seq_by_id: dict[str, int] = {}
    done_cnt = 0
    failed_cnt = 0
    tokens_est = int(row.get("tokens") or 0)

    def on_chunks(chunk_ids: list[str]) -> None:
        nonlocal total_cnt, seq_by_id
        total_cnt = len(chunk_ids)
        seq_by_id = {cid: idx for idx, cid in enumerate(chunk_ids)}
        if total_cnt > 0:
            runner.store.tasks.update_fields(task_id, total_chunks=total_cnt)

    def on_result(r: ChunkResult) -> None:
        nonlocal done_cnt, failed_cnt, tokens_est
        done_cnt += 1
        if r.status in ("skipped", "fault"):
            failed_cnt += 1
        lo, hi = PROGRESS["translating"]
        pct = (
            min(hi - 1, lo + int(((hi - lo) * done_cnt) / total_cnt))
            if total_cnt > 0
            else min(hi - 1, lo + done_cnt)
        )
        upd_fields: dict[str, Any] = {
            "done_chunks": done_cnt,
            "failed_chunks": failed_cnt,
            "progress": pct,
        }
        live_real, live_prompt, live_completion, live_cached = live_token_breakdown(
            usage,
            prior_prompt=prior_prompt,
            prior_completion=prior_completion,
            prior_cached=prior_cached,
        )
        if is_mock:
            tokens_est += (len(r.source) + len(r.translation)) // 4
            upd_fields["tokens"] = tokens_est
        elif live_real > 0:
            upd_fields["tokens"] = prior_real_tokens + live_real
        runner.store.tasks.update_fields(task_id, **upd_fields)
        seq = seq_by_id.get(r.chunk_id, done_cnt - 1)
        payload: dict[str, Any] = {
            "done": done_cnt,
            "total": total_cnt,
            "cached": 0,
            "failed": failed_cnt,
            "items": [
                {
                    "seq": seq,
                    "status": PIPE_TO_DB.get(r.status, "failed"),
                }
            ],
        }
        if is_mock:
            payload["tokens"] = tokens_est
        elif live_prompt > 0 or live_completion > 0:
            payload["prompt_tokens"] = live_prompt
            payload["completion_tokens"] = live_completion
            payload["cached_tokens"] = live_cached
        runner.bus.publish(task_id, "chunk", payload)

    glossary = load_task_glossary(task_root / "base", cfg_json, opts)
    cb = PipelineCallbacks(
        on_warning=lambda c, m: runner.emit_warning(task_id, c, m, secrets.api_key),
        on_chunk_result=on_result,
        should_cancel=cancel_flag.is_set,
    )
    try:
        doc_res = await run_doc_pipeline(
            src,
            dst,
            translator,
            target_lang=str(row["target_lang"]),
            model=secrets.model or str(row["model"]),
            state_dir=task_root / "export-state",
            glossary=glossary,
            on_chunks=on_chunks,
            callbacks=cb,
        )
    finally:
        record_usage_delta(runner.store, task_id, row, usage)
        await aclose_translator(translator)

    d_size, d_sha = await asyncio.to_thread(file_meta, dst)
    runner.store.files.put_file(
        task_id, f"zh_{row['kind']}", dst.name, size=d_size, sha256=d_sha
    )
    report = doc_res.report
    n_bad = report.skipped + report.fault
    final_fields: dict[str, Any] = {
        "total_chunks": report.units,
        "done_chunks": report.translated + report.unchanged,
        "failed_chunks": n_bad,
    }
    if is_mock:
        final_fields["tokens"] = tokens_est
    runner.store.tasks.update_fields(task_id, **final_fields)
    err = (
        {
            "code": doc_res.error_code or "validate",
            "message": doc_res.error_message,
            "retryable": doc_res.retryable,
        }
        if doc_res.status == "partial"
        else None
    )
    runner.finish_terminal(task_id, row, doc_res.status, err=err)


async def run_pdf_task(  # noqa: C901, PLR0915 -- BabelDOC 完整生命周期
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """通过 BabelDOC 子进程执行 ``upload_pdf`` 双语转换任务。"""
    task_root = runner.task_dir(task_id)
    runner.emit_stage(task_id, "compiling", "BabelDOC 双语转换", 30)
    uploads = sorted((task_root / "upload").glob("*"))
    if not uploads:
        code, msg = "internal", "upload payload missing"
        raise StageError(code, msg, stage="compiling")
    src = uploads[0]
    binary = runner.babeldoc or find_tool("babeldoc")
    if binary is None:
        code = "internal"
        msg = "babeldoc 未安装（pipx/uv tool install babeldoc）"
        raise StageError(
            code,
            msg,
            retryable=False,
            stage="compiling",
        )
    rev = int(row.get("published_rev") or 0) + 1
    build_dir = task_root / "builds" / f"rev-{rev}-babeldoc"
    build_dir.mkdir(parents=True, exist_ok=True)
    en_pdf = build_dir / "en.pdf"
    shutil.copyfile(src, en_pdf)
    outdir = task_root / "babeldoc-out"
    workdir = task_root / "babeldoc-work"
    for d in (outdir, workdir):
        if d.exists():
            shutil.rmtree(d)

    opts = row_json(row, "options_json")
    cfg_json = row_json(row, "config_json")
    glossary = load_task_glossary(task_root / "base", cfg_json, opts)
    glossary_csv = (
        write_glossary_csv(workdir / "glossary.csv", list(glossary.as_dict().items()))
        if glossary is not None
        else None
    )
    job = BabeldocJob(
        src=src,
        outdir=outdir,
        workdir=workdir,
        model=secrets.model or str(row["model"]),
        base_url=secrets.base_url or str(cfg_json.get("base_url") or ""),
        api_key=secrets.api_key,
        lang_out=lang_out_for(str(row["target_lang"])),
        qps=max(1, min(50, int(opts.get("qps") or 4))),
        pages=str(opts.get("pages") or "") or None,
        dual=bool(opts.get("dual", True)),
        alternating=bool(opts.get("alternating", True)),
        send_temperature=bool(opts.get("send_temperature", False)),
        custom_system_prompt=str(opts.get("custom_system_prompt") or "") or None,
        glossary_csv=glossary_csv,
        timeout=babeldoc_default_timeout(),
    )
    last_stage = ""

    def _on_pdf_progress(pct: float, stage: str) -> None:
        nonlocal last_stage
        if stage and stage != last_stage:
            last_stage = stage
            runner.emit_log(task_id, f"babeldoc stage: {stage}", secrets.api_key)
        runner.emit_progress(task_id, 30 + min(65, round(65 * pct / 100)))

    run = await run_babeldoc(
        job,
        binary=binary,
        on_progress=_on_pdf_progress,
        on_log=lambda ln: runner.emit_log(task_id, f"babeldoc: {ln}", secrets.api_key),
        should_cancel=cancel_flag.is_set,
    )
    tokens = int(run.stats.get("total_tokens") or 0)
    prompt_tok = int(run.stats.get("prompt_tokens") or 0)
    comp_tok = int(run.stats.get("completion_tokens") or 0)
    if prompt_tok + comp_tok > 0:
        runner.store.usage.record_usage(
            task_id,
            model=str(row["model"]),
            calls=0,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
            cached_tokens=int(run.stats.get("cache_hit_prompt_tokens") or 0),
            latency_s=float(run.seconds),
        )
    elif tokens > 0:
        prior_tokens = int(row.get("tokens") or 0)
        runner.store.tasks.update_fields(task_id, tokens=prior_tokens + tokens)
    files_map: dict[str, Path] = {"en_pdf": en_pdf}
    zh_pdf: Path | None = None
    if (mono := run.outputs.get("mono")) is not None:
        zh_pdf = build_dir / "zh.pdf"
        shutil.copyfile(mono, zh_pdf)
        files_map["zh_pdf"] = zh_pdf
    if (dual_out := run.outputs.get("dual")) is not None:
        dual_pdf = build_dir / "dual.pdf"
        shutil.copyfile(dual_out, dual_pdf)
        files_map["dual_pdf"] = dual_pdf

    if run.status == "failed":
        runner.finish_terminal(
            task_id,
            row,
            "fault",
            err={
                "code": run.error_code or "compile",
                "message": scrub(run.error or "babeldoc 失败", secrets.api_key),
                "retryable": run.retryable,
                "babeldoc": scrub_deep(run.stats, secrets.api_key),
            },
            message=scrub(run.error or "babeldoc 失败", secrets.api_key),
            emit_error=True,
            stage="compiling",
            progress=None,
        )
        return

    dual_path, _ = await asyncio.to_thread(
        build_dual_and_seqpos,
        build_dir,
        en_pdf=en_pdf,
        zh_pdf=zh_pdf,
        chunk_rows=[],
        scans={},
        zh_dir=build_dir,
        callbacks=PipelineCallbacks(),
    )
    files_map["dual_json"] = dual_path
    arts = BuildArtifacts(
        rev=rev, engine="babeldoc", build_dir=build_dir, files=files_map
    )
    runner.publish_artifacts_atomic(task_id, rev, "babeldoc", arts)
    status = "done" if run.status == "ok" else "partial"
    err = (
        {
            "code": "degraded",
            "message": scrub(run.error, secrets.api_key),
            "retryable": True,
        }
        if status == "partial"
        else None
    )
    runner.finish_terminal(
        task_id,
        row,
        status,
        err=err,
        stats_extra={"babeldoc": scrub_deep(run.stats, secrets.api_key)},
    )


__all__ = [
    "run_doc_task",
    "run_html_task",
    "run_pdf_task",
]
