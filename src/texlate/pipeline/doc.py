"""L2 DOCX/EPUB 原生异步双语翻译编排（``pipeline/doc.py``）。

直接 ``await texlate.formats.aexport_document(...)``，并将实际模型名透传至
``StateStore``，避免嵌套事件循环。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from texlate.formats import aexport_document
from texlate.formats.common import ExportError, ExportReport
from texlate.llm.translator import call_translator
from texlate.pipeline.config import PipelineCallbacks

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from texlate.formats.common import GlossaryArg
    from texlate.llm.translator import Translator
    from texlate.llm.types import ChunkResult


class _CancellableTranslator:
    """为 ``Translator`` 添加协作式取消检查的包装器。"""

    def __init__(
        self,
        inner: Translator,
        should_cancel: Callable[[], bool],
        model: str | None = None,
    ) -> None:
        self._inner = inner
        self._should_cancel = should_cancel
        self.model = (
            model or getattr(inner, "model", None) or getattr(inner, "_model", None)
        )

    @property
    def client(self) -> object:
        return getattr(self._inner, "client", None)

    @property
    def clients(self) -> list[object]:
        raw = getattr(self._inner, "clients", None)
        return list(raw) if raw is not None else []

    @property
    def auto_glossary_fn(self) -> object:
        return getattr(self._inner, "auto_glossary_fn", None)

    @property
    def reasoning_effort(self) -> str:
        """透传底层翻译器的 ``reasoning_effort`` 属性。"""
        return str(getattr(self._inner, "reasoning_effort", "") or "")

    async def aclose(self) -> None:
        fn = getattr(self._inner, "aclose", None)
        if fn is not None:
            await fn()

    async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议参数面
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
        if self._should_cancel():
            raise asyncio.CancelledError
        return await call_translator(
            self._inner,
            system=system,
            user=user,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            prompt_cache_key=prompt_cache_key,
            reasoning_effort=reasoning_effort,
        )


@dataclass(slots=True)
class DocRunResult:
    """DOCX/EPUB 双语导出任务的执行结果。"""

    report: ExportReport
    dst: Path
    status: str  # "done" | "partial"
    error_code: str | None = None
    error_message: str = ""
    retryable: bool = False


async def run_doc_pipeline(  # noqa: PLR0913 -- L2 公开契约参数面
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    model: str | None = None,
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    on_chunks: Callable[[list[str]], None] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> DocRunResult:
    """经 ``export.aexport_document`` 执行原生异步 DOCX/EPUB 双语翻译。"""
    cb = callbacks or PipelineCallbacks()
    eff_translator: Translator = (
        _CancellableTranslator(translator, cb.should_cancel, model=model)
        if cb.should_cancel is not None
        else translator
    )
    resolved_model = (
        model
        or getattr(translator, "model", None)
        or getattr(translator, "_model", None)
    )
    report = await aexport_document(
        src,
        dst,
        eff_translator,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result or cb.on_chunk_result,
        on_chunks=on_chunks,
        model=str(resolved_model) if resolved_model else None,
    )
    for w in report.warnings:
        cb.warning("export", w)
    n_bad = report.skipped + report.fault
    if n_bad == 0:
        return DocRunResult(report=report, dst=dst, status="done")
    return DocRunResult(
        report=report,
        dst=dst,
        status="partial",
        error_code="provider_error" if report.fault else "validate",
        error_message=(
            f"{n_bad} 段回退原文（skipped {report.skipped} / fault {report.fault}）"
        ),
        retryable=bool(report.fault),
    )


__all__ = [
    "DocRunResult",
    "ExportError",
    "ExportReport",
    "run_doc_pipeline",
]
