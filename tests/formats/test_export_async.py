"""``export`` 原生异步管线与 ``StateStore`` 真实模型名落盘测试。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest
from _exportkit import _epub, _write_epub
from docx import Document

from texlate.formats import aexport_document
from texlate.formats.common import _translator_model
from texlate.llm.gateway.client import ChatClient
from texlate.llm.mock import MockTranslator
from texlate.llm.translator import GatewayTranslator

if TYPE_CHECKING:
    from pathlib import Path


def _make_docx(path: Path) -> Path:
    doc = Document()
    doc.add_paragraph("First async export paragraph.")
    doc.add_paragraph("Second async export paragraph.")
    doc.save(str(path))
    return path


class _NamedTranslator(MockTranslator):
    """带真实 ``model`` 属性的测试 translator，验证 StateStore 不再硬编码 ``"export"``。"""

    def __init__(self, model: str, *, fail_after: int | None = None) -> None:
        super().__init__()
        self.model = model
        self._fail_after = fail_after
        self.closed = False

    async def translate(self, **kw: object) -> str:
        if self._fail_after is not None and len(self.calls) >= self._fail_after:
            msg = "simulated mid-run failure"
            raise RuntimeError(msg)
        return await super().translate(**kw)  # type: ignore[arg-type]

    async def aclose(self) -> None:
        self.closed = True


def test_aexport_document_docx_and_epub_inside_running_loop(tmp_path: Path) -> None:
    """在已运行事件循环内直接 ``await aexport_document``（无嵌套 ``asyncio.run``）。"""
    docx_src = _make_docx(tmp_path / "book.docx")
    docx_dst = tmp_path / "book.zh.docx"
    epub_src = _write_epub(
        tmp_path,
        _epub(
            {
                "ch1.xhtml": (
                    "<p>Native async epub paragraph one.</p>"
                    "<p>Native async epub paragraph two.</p>"
                )
            }
        ),
    )
    epub_dst = tmp_path / "book.zh.epub"

    async def _run() -> None:
        tr = _NamedTranslator("deepseek-chat")
        r_docx = await aexport_document(docx_src, docx_dst, tr)
        r_epub = await aexport_document(epub_src, epub_dst, tr)

        assert r_docx.format == "docx"
        assert r_docx.translated == r_docx.units
        assert docx_dst.is_file()

        assert r_epub.format == "epub"
        assert r_epub.translated == r_epub.units
        assert epub_dst.is_file()
        # 原生异步默认不擅自关闭调用方共享 translator
        assert not tr.closed

    asyncio.run(_run())


def test_export_state_store_records_real_model_name(tmp_path: Path) -> None:
    """``StateStore`` 落盘 ``state.jsonl`` meta 行记录真实 ``model`` 而非硬编码 ``"export"``。"""
    src = _make_docx(tmp_path / "in.docx")
    dst = tmp_path / "out.docx"
    state_dir = tmp_path / "state"
    seen: list[str] = []

    def _boom_on_result(_r: object) -> None:
        seen.append("hit")
        msg = "simulated interrupt"
        raise KeyboardInterrupt(msg)

    async def _run_interrupt() -> None:
        tr_ok = _NamedTranslator("gpt-4o-mini")
        with pytest.raises(KeyboardInterrupt, match="simulated interrupt"):
            await aexport_document(
                src, dst, tr_ok, state_dir=state_dir, on_result=_boom_on_result
            )

    asyncio.run(_run_interrupt())
    assert seen
    state_file = state_dir / "state.jsonl"
    assert state_file.is_file()
    meta = json.loads(state_file.read_text(encoding="utf-8").splitlines()[0])
    assert meta["type"] == "meta"
    assert meta["model"] == "gpt-4o-mini"
    assert meta["model"] != "export"


def test_translator_model_resolution_unwraps_wrappers() -> None:
    """``_translator_model`` 支持显式覆盖、``GatewayTranslator.model`` 及包装链解包。"""
    gt = GatewayTranslator(ChatClient("http://127.0.0.1:3033"), "claude-sonnet-4")

    class _Wrap:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        async def translate(self, **_kw: object) -> str:
            return ""

    class _PrivModelWrap:
        def __init__(self, model_name: str) -> None:
            self._model = model_name

        async def translate(self, **_kw: object) -> str:
            return ""

    assert _translator_model(gt) == "claude-sonnet-4"
    assert _translator_model(_Wrap(gt)) == "claude-sonnet-4"
    assert _translator_model(_PrivModelWrap("gpt-4.1-mini")) == "gpt-4.1-mini"
    assert _translator_model(_Wrap(_PrivModelWrap("qwen-max"))) == "qwen-max"
    assert _translator_model(gt, "override-model") == "override-model"
    assert _translator_model(MockTranslator()) == "MockTranslator"
