"""Phase 3 P0 #8：``export/`` 三连修复（目标语言透传、散文提示词、EPUB 调和前置、繁中字体与缓存）。"""

from __future__ import annotations

import asyncio
import zipfile
from typing import TYPE_CHECKING

from _exportkit import _epub, _write_epub
from bs4 import BeautifulSoup
from docx import Document
from docx.oxml.ns import qn

from texlate.export import aexport_document, aexport_docx, aexport_epub
from texlate.export.common import STUB_ONLY_RE, target_lang_name
from texlate.xlat.pipeline import MockTranslator
from texlate.xlat.placeholders import STUB_ONLY_RX

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _make_docx(path: Path, texts: list[str]) -> Path:
    doc = Document()
    for text in texts:
        doc.add_paragraph(text)
    doc.save(str(path))
    return path


class _HallucinatingMarkerTranslator(MockTranslator):
    """在译文中故意注入臆造 ``[[TAG_99]]`` 并丢弃已签发 ``[[CODE_1]]``。"""

    async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        out = await super().translate(
            system=system,
            user=user,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            prompt_cache_key=prompt_cache_key,
            reasoning_effort=reasoning_effort,
        )
        return out.replace("[[CODE_1]]", "") + " [[TAG_99]]"


def test_target_lang_mapping_and_stub_rx_single_source() -> None:
    assert STUB_ONLY_RE is STUB_ONLY_RX
    assert target_lang_name("zh-CN") == "Chinese"
    assert target_lang_name("zh-TW") == "Traditional Chinese"
    assert target_lang_name("en") == "English"
    assert target_lang_name(None) == "Chinese"


def test_docx_forwards_target_lang_prose_prompt_cache_and_zhtw_font(
    tmp_path: Path,
) -> None:
    src = _make_docx(
        tmp_path / "in.docx",
        ["First paragraph about neural networks.", "Second paragraph about training."],
    )
    dst_tw = tmp_path / "out_tw.docx"
    tr = MockTranslator()
    cache: dict[str, str] = {}

    report = asyncio.run(
        aexport_document(
            src,
            dst_tw,
            tr,
            target_lang="zh-TW",
            concurrency=2,
            cache=cache,
        )
    )
    assert report.translated == 2  # noqa: PLR2004
    assert tr.calls
    sys_prompt = tr.calls[0]["system"]
    # 目标语种透传至 system prompt 且采用 prose 领域（无 LaTeX 专属命令条款）
    assert "Traditional Chinese" in sys_prompt
    assert "\\label{}" not in sys_prompt
    assert "\\vspace" not in sys_prompt
    assert "\\hl{...}" not in sys_prompt
    assert "<untrusted_source>" in sys_prompt

    # zh-TW 东亚字体使用 PMingLiU
    doc_tw = Document(str(dst_tw))
    zh_rpr = doc_tw.paragraphs[1].runs[0]._r.find(qn("w:rPr"))  # noqa: SLF001
    assert zh_rpr is not None
    rfonts = zh_rpr.find(qn("w:rFonts"))
    assert rfonts is not None
    assert rfonts.get(qn("w:eastAsia")) == "PMingLiU"

    # 缓存被写入，二次导出直接命中缓存零调用
    assert len(cache) == 2  # noqa: PLR2004
    tr2 = MockTranslator()
    dst_tw2 = tmp_path / "out_tw2.docx"
    report2 = asyncio.run(
        aexport_docx(
            src,
            dst_tw2,
            tr2,
            target_lang="zh-TW",
            cache=cache,
        )
    )
    assert report2.translated == 2  # noqa: PLR2004
    assert tr2.calls == []


def test_epub_reconciles_markers_before_veto_no_false_fallback(
    tmp_path: Path,
) -> None:
    """EPUB 译文含臆造 ``[[TAG_99]]`` 或漏掉 ``[[CODE_1]]`` 时，调和前置于 ``apply_veto``，绝不误回退原文。"""
    src = _write_epub(
        tmp_path,
        _epub(
            {"ch1.xhtml": "<p>Inspect <code>foo()</code> carefully now.</p>"},
            ncx=False,
        ),
    )
    dst = tmp_path / "out.epub"
    tr = _HallucinatingMarkerTranslator()
    cache: dict[str, str] = {}

    report = asyncio.run(
        aexport_epub(
            src,
            dst,
            tr,
            target_lang="zh-TW",
            concurrency=1,
            cache=cache,
        )
    )
    assert report.fault == 0
    assert report.skipped == 0
    assert report.translated == 1
    assert "Traditional Chinese" in tr.calls[0]["system"]
    assert "\\label{}" not in tr.calls[0]["system"]

    # 写入的缓存已是调和后的干净译文（不含 [[TAG_99]] 且补齐 [[CODE_1]]）
    assert len(cache) == 1
    cached_zh = next(iter(cache.values()))
    assert "[[TAG_99]]" not in cached_zh
    assert "[[CODE_1]]" in cached_zh

    with zipfile.ZipFile(dst) as z:
        soup = BeautifulSoup(z.read("OEBPS/ch1.xhtml"), "html.parser")
    zh = soup.select_one(".texlate-zh")
    assert zh is not None
    assert "这是译文" in zh.get_text()
    assert "[[TAG_99]]" not in zh.get_text()
    assert zh.find("code") is not None


def test_export_en_target_lang_forwarded_to_prompt(tmp_path: Path) -> None:
    src = _make_docx(tmp_path / "zh.docx", ["这是一段中文测试文本。"])
    dst = tmp_path / "en.docx"
    seen_systems: list[str] = []

    class _EnTr:
        async def translate(self, *, system: str, **_kw: object) -> str:
            seen_systems.append(system)
            return "Translated English text."

    report = asyncio.run(aexport_document(src, dst, _EnTr(), target_lang="en"))  # type: ignore[arg-type]
    assert report.translated == 1
    assert seen_systems
    assert "to English" in seen_systems[0]


def test_docx_does_not_run_epub_tag_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DOCX 默认不启用 EPUB ``[[TAG_n]]`` 调和与宽松校验器。"""
    import texlate.export.common as export_common  # noqa: PLC0415
    from texlate.xlat.pipeline import ChunkResult  # noqa: PLC0415

    calls = 0

    def _forbid_reconcile(*_a: object, **_k: object) -> str:
        nonlocal calls
        calls += 1
        return ""

    monkeypatch.setattr(export_common, "reconcile_markers", _forbid_reconcile)
    src = _make_docx(tmp_path / "tag.docx", ["Literal text without markers."])
    dst = tmp_path / "tag_out.docx"
    results: list[ChunkResult] = []

    class _TagEchoTr:
        async def translate(self, **_kw: object) -> str:
            return "保留 [[TAG_99]] 字面文本。"

    report = asyncio.run(aexport_docx(src, dst, _TagEchoTr(), on_result=results.append))  # type: ignore[arg-type]
    assert calls == 0
    assert report.fault == 1
    assert report.translated == 0
    assert results
    assert "[[TAG_99]]" in results[0].skip_reason
