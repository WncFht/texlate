"""Unified L2 ``pipeline.{logfix,doc,html,share}`` unit tests."""

from __future__ import annotations

import asyncio
import json
import zipfile
from typing import TYPE_CHECKING

import pytest
from conftest import DOC, scan_doc

from texlate.arxiv.html import parse_arxiv_html
from texlate.compile.engine import CompRes
from texlate.compile.fix.fixloop import FixContext
from texlate.compile.log.texlog import parse_log_text
from texlate.core.models import ChunkIn
from texlate.formats.common import ExportReport
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.mock import MockTranslator
from texlate.pipeline import doc as pipe_doc
from texlate.pipeline.config import PipelineCallbacks, chunk_db_id
from texlate.pipeline.html import emit_html_artifacts, html_chunk_rows, sanitize_dom
from texlate.pipeline.share import (
    ShareRejectError,
    pack_share,
    reconcile_share_chunks,
    unpack_share,
)
from texlate.pipeline.tex.logfix import (
    LlmFixer,
    alogfix_round,
    chunk_spans,
    make_llm_hook,
)

if TYPE_CHECKING:
    from pathlib import Path


class _JsonMockTranslator:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    async def translate(self, **_kw: object) -> str:
        return json.dumps(self._payload, ensure_ascii=False)


class TestLogfix:
    """``pipeline.logfix`` span computation, async round, and LlmFixer security gates."""

    def test_chunk_spans_via_reconstruct_with_spans(self) -> None:
        body = (
            "First paragraph text long enough to segment as a translation chunk.\n\n"
            "Second paragraph text also long enough to form another chunk.\n"
        )
        res = scan_doc(body)
        trans = {0: "第一段译文。", 1: "第二段译文。"}
        from texlate.latex.reconstruct import reconstruct  # noqa: PLC0415

        disk = reconstruct(res, trans, mark_seq0=0)
        spans = chunk_spans(disk, res, trans, mark_seq0=0)
        assert spans[0] is not None
        assert spans[1] is not None
        assert "第一段译文。" in disk[spans[0][0] : spans[0][1]]
        assert "第二段译文。" in disk[spans[1][0] : spans[1][1]]

    def test_alogfix_round_retranslates_and_resplices(self, tmp_path: Path) -> None:
        body = (
            "First paragraph text long enough to segment as a translation chunk.\n\n"
            "Second paragraph text also long enough to form another chunk.\n"
        )
        res = scan_doc(body)
        work = tmp_path / "zh"
        work.mkdir()
        main = work / "main.tex"
        bad_trans = {0: "坏译文 \\badcs{}", 1: "第二段正常译文。"}
        from texlate.latex.reconstruct import reconstruct  # noqa: PLC0415

        disk = reconstruct(res, bad_trans, mark_seq0=0)
        main.write_text(disk, encoding="utf-8")
        bad_line = next(
            i + 1 for i, ln in enumerate(disk.splitlines()) if "\\badcs" in ln
        )
        log_text = f"(./main.tex\n! Undefined control sequence.\nl.{bad_line} \\badcs\n"
        comp_bad = CompRes(
            engine="hjfy-pdflatex",
            ok=False,
            log_text=log_text,
            parsed_log=parse_log_text(log_text, project_root=work),
            rc=1,
        )
        chunk_ins = {
            (cid := chunk_db_id("main.tex", c.span.start, c.span.end)): ChunkIn(
                chunk_id=cid, content=c.content, kind="para"
            )
            for c in res.chunks
        }
        trans = {
            chunk_db_id("main.tex", c.span.start, c.span.end): bad_trans[c.id]
            for c in res.chunks
        }
        pipe = XlatPipeline(MockTranslator(zh="修好译文"))
        recompiled = CompRes(
            engine="hjfy-pdflatex",
            ok=True,
            pdf=work / "main.pdf",
            pdf_bytes=128,
            log_text="Output written on disk.\n",
            parsed_log=parse_log_text("Output written on disk.\n", project_root=work),
            rc=0,
        )
        from texlate.compile.log.judge import Verdict  # noqa: PLC0415

        rep, last_res, verdict = asyncio.run(
            alogfix_round(
                scans={"main.tex": res},
                translations=trans,
                chunk_ins=chunk_ins,
                pipe=pipe,
                work=work,
                main_rel="main.tex",
                res=comp_bad,
                cap=5,
                recompile=lambda: (recompiled, Verdict(status="clean")),
                engine_name="hjfy-pdflatex",
                seq_marks=True,
            )
        )
        assert rep["hits"]
        assert verdict is not None
        assert verdict.status == "clean"
        assert last_res.ok is True
        assert "修好译文" in main.read_text(encoding="utf-8")

    def test_llm_fixer_rejects_write18_and_traversal(self, tmp_path: Path) -> None:
        (tmp_path / "main.tex").write_text(DOC % "Body text.", encoding="utf-8")
        ctx = FixContext(
            wdir=tmp_path,
            main_rel="main.tex",
            engine_name="hjfy-pdflatex",
            engine_family="pdftex",
        )
        pl = parse_log_text(
            "! Undefined control sequence.\nl.3 \\foo\n", project_root=tmp_path
        )
        fixer = make_llm_hook(
            translator=_JsonMockTranslator(
                {
                    "patches": [
                        {
                            "file": "../escape.tex",
                            "old": "Body",
                            "new": "Safe",
                        },
                        {
                            "file": "main.tex",
                            "old": "Body text.",
                            "new": "\\write18{rm -rf /}",
                        },
                    ]
                }
            )
        )
        assert isinstance(fixer, LlmFixer)
        act = fixer(ctx, pl)
        assert act.applied is False
        assert "write18" in act.detail or "path" in act.detail


class TestDocPipeline:
    """``pipeline.doc`` native async ``aexport_document`` + real ``model`` forwarding."""

    def test_run_doc_pipeline_forwards_real_model_and_cancel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, object] = {}

        async def _fake_aexport(
            src: Path, dst: Path, translator: object, **kw: object
        ) -> ExportReport:
            captured["model"] = kw.get("model")
            captured["translator"] = translator
            await asyncio.to_thread(dst.write_bytes, b"ok")
            return ExportReport(
                src=src,
                dst=dst,
                format="docx",
                units=2,
                translated=2,
                unchanged=0,
                skipped=0,
                fault=0,
                documents=1,
            )

        monkeypatch.setattr(pipe_doc, "aexport_document", _fake_aexport)
        src = tmp_path / "in.docx"
        src.write_bytes(b"PK\x03\x04")
        dst = tmp_path / "out.docx"
        res = asyncio.run(
            pipe_doc.run_doc_pipeline(
                src,
                dst,
                MockTranslator(),
                target_lang="zh-CN",
                model="deepseek-chat-v3",
                callbacks=PipelineCallbacks(should_cancel=lambda: False),
            )
        )
        assert res.status == "done"
        assert captured["model"] == "deepseek-chat-v3"
        # Cancellation wrapper has NO __getattr__
        assert "__getattr__" not in type(captured["translator"]).__dict__


class TestHtmlAndSharePipelines:
    """``pipeline.html`` and ``pipeline.share`` isolated artifact & reconciliation tests."""

    def test_html_sanitize_and_emit(self, tmp_path: Path) -> None:
        raw_html = (
            "<html><head><title>Paper</title><script>alert(1)</script></head>"
            "<body><article class='ltx_document'>"
            "<section class='ltx_section' id='S1'>"
            "<div class='ltx_para' id='S1.p1'><p>Hello world paragraph for testing.</p></div>"
            "</section></article></body></html>"
        )
        doc = parse_arxiv_html(raw_html, arxiv_id="2401.00001")
        rows = html_chunk_rows(doc)
        assert rows
        from bs4 import BeautifulSoup  # noqa: PLC0415

        soup = BeautifulSoup(
            "<p onclick='evil()'>Safe</p><script>bad()</script>", "html.parser"
        )
        sanitize_dom(soup, "https://arxiv.org/html/2401.00001v1/")
        clean = str(soup)
        assert "<script" not in clean
        assert "onclick" not in clean

        src_html = tmp_path / "src.html"
        src_html.write_text(raw_html, encoding="utf-8")
        rows[0]["status"] = "ok"
        rows[0]["translation"] = "你好世界测试段。"
        out = emit_html_artifacts(
            src_html_path=src_html,
            out_dir=tmp_path / "out",
            chunk_rows=rows,
            arxiv_id="2401.00001v1",
        )
        assert out["en_html"].is_file()
        assert out["zh_html"].is_file()
        assert out["dual_json"].is_file()
        assert "你好世界测试段。" in out["zh_html"].read_text(encoding="utf-8")

    def test_share_pack_with_explicit_build_artifact_paths_and_reconcile(
        self, tmp_path: Path
    ) -> None:
        bdir = tmp_path / "builds" / "rev-1-hjfy-pdflatex"
        bdir.mkdir(parents=True)
        (bdir / "zh.pdf").write_bytes(b"%PDF-1.4 ok")
        dual_payload = {
            "version": 1,
            "documents": {},
            "chunks": [
                {
                    "seq": 0,
                    "src_file": "main.tex",
                    "en": "Hello world paragraph.",
                    "zh": "你好世界段落。",
                    "kind": "para",
                    "status": "ok",
                }
            ],
        }
        (bdir / "dual.json").write_text(
            json.dumps(dual_payload, ensure_ascii=False), encoding="utf-8"
        )
        with zipfile.ZipFile(bdir / "zh-src.zip", "w") as zf:
            zf.writestr(
                "main.tex", "\\documentclass{article}\\begin{document}x\\end{document}"
            )

        parts = {
            "arxiv_id": "2401.00001",
            "version": "v1",
            "model": "m",
            "prompt_ver": "p1",
            "target_lang": "zh-CN",
            "glossary_hash": "",
            "pipeline_ver": "v2",
        }
        bundle = pack_share(
            tmp_path,
            parts,
            out_dir=tmp_path / "share",
            artifact_paths={
                "zh-src.zip": bdir / "zh-src.zip",
                "dual.json": bdir / "dual.json",
                "zh.pdf": bdir / "zh.pdf",
            },
        )
        unpacked = tmp_path / "unpacked"
        mf = unpack_share(bundle, unpacked)
        assert set(mf.artifacts) == {"zh-src.zip", "dual.json", "zh.pdf"}

        local_rows = [
            {
                "chunk_id": "main.tex:0:22",
                "src_file": "main.tex",
                "src_text": "Hello world paragraph.",
                "kind": "para",
                "status": "pending",
            }
        ]
        updates, stats = reconcile_share_chunks(unpacked / "dual.json", local_rows)
        assert stats["matched"] == 1
        assert updates[0][1]["translation"] == "你好世界段落。"

        with pytest.raises(ShareRejectError):
            reconcile_share_chunks(
                unpacked / "dual.json",
                [
                    {
                        "chunk_id": "main.tex:0:10",
                        "src_file": "main.tex",
                        "src_text": "Completely unrelated text",
                        "kind": "para",
                        "status": "pending",
                    }
                ],
            )
