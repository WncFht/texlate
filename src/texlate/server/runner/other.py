"""Non-TeX task executors: arXiv HTML, DOCX/EPUB, and PDF/BabelDOC."""

from __future__ import annotations

import asyncio
import shutil
from typing import TYPE_CHECKING, Any

from texlate.arxiv.fetch import Fetcher
from texlate.arxiv.ratelimit import RateLimiter
from texlate.core.sandbox import find_tool
from texlate.pipeline.config import (
    PIPE_TO_DB,
    BuildArtifacts,
    PipelineCallbacks,
    StageError,
    row_json,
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
from texlate.server.logredact import scrub
from texlate.server.runner.state import (
    PROGRESS,
    RunContext,
    Secrets,
    file_meta,
    scrub_deep,
)
from texlate.server.runner.tex import run_translate_stage
from texlate.server.runner.translators import (
    aclose_translator,
    load_task_glossary,
    new_usage_meter,
    resolve_translator,
    translator_clients,
)
from texlate.xlat.pipeline import ChunkResult, MockTranslator

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from texlate.server.runner.core import TaskRunner


async def run_html_task(
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """Execute an ``arxiv_html`` task end-to-end."""
    task_root = runner._task_dir(task_id)  # noqa: SLF001
    src_dir = task_root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    if not (src_dir / ".fetch-done").is_file():
        runner._emit_stage(task_id, "fetching", "取源", PROGRESS["fetching"][0])  # noqa: SLF001

        def _do_html_fetch() -> Any:  # noqa: ANN401
            own = runner._fetcher is None  # noqa: SLF001
            cache = runner._source_cache()  # noqa: SLF001
            fetcher = runner._fetcher or Fetcher(  # noqa: SLF001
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
        hit = runner._try_post_resolve_reuse(  # noqa: SLF001
            task_id, row, secrets, fetched.base_id, fetched.version, source="html"
        )
        if hit is not None:
            n = await asyncio.to_thread(
                runner._materialize_reuse,  # noqa: SLF001
                task_id,
                task_root,
                hit,
            )
            if n > 0:
                runner._finish_terminal(task_id, row, "done")  # noqa: SLF001
                return
        src_html = src_dir / "index.html"
        src_html.write_text(fetched.html, encoding="utf-8", newline="")
        size, sha = file_meta(src_html)
        runner.store.files.put_file(
            task_id, "src_html", "src/index.html", size=size, sha256=sha
        )
        (src_dir / ".fetch-done").write_text("", encoding="utf-8", newline="")
        runner._emit_stage(task_id, "fetching", "取源完成", PROGRESS["fetching"][1])  # noqa: SLF001
        html_doc = fetched.doc
    else:
        from texlate.arxiv.html import parse_arxiv_html  # noqa: PLC0415

        html_doc = parse_arxiv_html(
            (src_dir / "index.html").read_text(encoding="utf-8"),
            arxiv_id=str(row["arxiv_id"]),
        )

    if not runner.store.chunks.has_chunks(task_id):
        runner._emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])  # noqa: SLF001
        runner.store.chunks.insert_chunks(task_id, html_chunk_rows(html_doc))
        runner._emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])  # noqa: SLF001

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

    runner._emit_stage(task_id, "compiling", "生成阅读页", PROGRESS["compiling"][0])  # noqa: SLF001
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
    runner._publish_artifacts_atomic(task_id, rev, "html", arts)  # noqa: SLF001
    failed = runner.store.chunks.chunk_counts(task_id)["failed"]
    if failed == 0:
        runner._finish_terminal(task_id, row, "done")  # noqa: SLF001
    else:
        runner._finish_terminal(  # noqa: SLF001
            task_id,
            row,
            "partial",
            err={
                "code": "translate",
                "message": "有块级失败，译文 HTML 部分生成",
                "retryable": True,
            },
        )


async def run_doc_task(  # noqa: PLR0915 -- full doc export lifecycle
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """Execute a DOCX or EPUB bilingual export task."""
    task_root = runner._task_dir(task_id)  # noqa: SLF001
    uploads = sorted((task_root / "upload").glob("*"))
    if not uploads:
        code, msg = "internal", "upload payload missing"
        raise StageError(code, msg, stage="translating")
    src = uploads[0]
    size, sha = await asyncio.to_thread(file_meta, src)
    runner.store.files.put_file(
        task_id, "src_tar", f"upload/{src.name}", size=size, sha256=sha
    )
    runner._emit_stage(task_id, "translating", "文档插译", PROGRESS["translating"][0])  # noqa: SLF001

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
        translator_factory=runner._translator_factory,  # noqa: SLF001
        sink=usage_sink,
        on_warning=lambda c, m: runner._emit_warning(task_id, c, m, secrets.api_key),  # noqa: SLF001
    )
    if runner._translator_factory is None and isinstance(translator, MockTranslator):  # noqa: SLF001
        runner._emit_warning(  # noqa: SLF001
            task_id,
            "mock_translator",
            "使用 MockTranslator（显式 mock 模式）",
            secrets.api_key,
        )
    for c in translator_clients(translator):
        c.usage_sink = usage_sink

    done_cnt = 0
    failed_cnt = 0
    tokens_est = 0

    def on_result(r: ChunkResult) -> None:
        nonlocal done_cnt, failed_cnt, tokens_est
        done_cnt += 1
        if r.status in ("skipped", "fault"):
            failed_cnt += 1
        tokens_est += (len(r.source) + len(r.translation)) // 4
        lo, hi = PROGRESS["translating"]
        runner.store.tasks.update_fields(
            task_id,
            done_chunks=done_cnt,
            failed_chunks=failed_cnt,
            tokens=tokens_est,
            progress=min(hi - 1, lo + done_cnt),
        )
        runner.bus.publish(
            task_id,
            "chunk",
            {
                "done": done_cnt,
                "total": 0,
                "cached": 0,
                "failed": failed_cnt,
                "items": [
                    {
                        "seq": done_cnt,
                        "status": PIPE_TO_DB.get(r.status, "failed"),
                    }
                ],
            },
        )

    glossary = load_task_glossary(task_root / "base", cfg_json, opts)
    cb = PipelineCallbacks(
        on_warning=lambda c, m: runner._emit_warning(task_id, c, m, secrets.api_key),  # noqa: SLF001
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
            callbacks=cb,
        )
    finally:
        if usage["calls"] > 0:
            real_tok = usage["prompt_tokens"] + usage["completion_tokens"]
            if real_tok > 0:
                tokens_est = real_tok
            runner.store.usage.record_usage(
                task_id,
                model=str(row["model"]),
                calls=usage["calls"],
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                cached_tokens=usage["cached_tokens"],
                latency_s=usage["latency_s"],
            )
        await aclose_translator(translator)

    d_size, d_sha = await asyncio.to_thread(file_meta, dst)
    runner.store.files.put_file(
        task_id, f"zh_{row['kind']}", dst.name, size=d_size, sha256=d_sha
    )
    report = doc_res.report
    n_bad = report.skipped + report.fault
    runner.store.tasks.update_fields(
        task_id,
        total_chunks=report.units,
        done_chunks=report.translated + report.unchanged,
        failed_chunks=n_bad,
        tokens=tokens_est,
    )
    err = (
        {
            "code": doc_res.error_code or "validate",
            "message": doc_res.error_message,
            "retryable": doc_res.retryable,
        }
        if doc_res.status == "partial"
        else None
    )
    runner._finish_terminal(task_id, row, doc_res.status, err=err)  # noqa: SLF001


async def run_pdf_task(  # noqa: C901, PLR0915 -- full babeldoc lifecycle
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    cancel_flag: threading.Event,
) -> None:
    """Execute an ``upload_pdf`` task via BabelDOC sidecar."""
    task_root = runner._task_dir(task_id)  # noqa: SLF001
    runner._emit_stage(task_id, "compiling", "BabelDOC 双语转换", 30)  # noqa: SLF001
    uploads = sorted((task_root / "upload").glob("*"))
    if not uploads:
        code, msg = "internal", "upload payload missing"
        raise StageError(code, msg, stage="compiling")
    src = uploads[0]
    binary = runner._babeldoc or find_tool("babeldoc")  # noqa: SLF001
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
            runner._emit_log(task_id, f"babeldoc stage: {stage}", secrets.api_key)  # noqa: SLF001
        runner._emit_progress(task_id, 30 + min(65, round(65 * pct / 100)))  # noqa: SLF001

    run = await run_babeldoc(
        job,
        binary=binary,
        on_progress=_on_pdf_progress,
        on_log=lambda ln: runner._emit_log(task_id, f"babeldoc: {ln}", secrets.api_key),  # noqa: SLF001
        should_cancel=cancel_flag.is_set,
    )
    tokens = int(run.stats.get("total_tokens") or 0)
    runner.store.tasks.update_fields(task_id, tokens=tokens)
    if tokens:
        runner.store.usage.record_usage(
            task_id,
            model=str(row["model"]),
            calls=0,
            prompt_tokens=int(run.stats.get("prompt_tokens") or 0),
            completion_tokens=int(run.stats.get("completion_tokens") or 0),
            cached_tokens=int(run.stats.get("cache_hit_prompt_tokens") or 0),
            latency_s=float(run.seconds),
        )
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
        runner._finish_terminal(  # noqa: SLF001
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
    runner._publish_artifacts_atomic(task_id, rev, "babeldoc", arts)  # noqa: SLF001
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
    runner._finish_terminal(  # noqa: SLF001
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
