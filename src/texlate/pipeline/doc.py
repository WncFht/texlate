"""Unified L2 ``pipeline.doc`` — native-async DOCX/EPUB bilingual translation pipeline.

Directly ``await``s ``texlate.export.aexport_document(...)`` (no nested ``asyncio.run`` /
``to_thread`` workaround) and explicitly forwards real ``model=...`` to ``StateStore``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from texlate.export import aexport_document
from texlate.export.common import ExportError, ExportReport
from texlate.pipeline.config import PipelineCallbacks

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from texlate.export.common import GlossaryArg
    from texlate.xlat.pipeline import ChunkResult, Translator


class _CancelAbortError(RuntimeError):
    """Internal cooperative cancellation signal raised inside ``translate()``."""


class _CancellableTranslator:
    """Zero-``__getattr__`` cancellation wrapper around a ``Translator``."""

    def __init__(
        self,
        inner: Translator,
        should_cancel: Callable[[], bool],
        model: str | None = None,
    ) -> None:
        self._inner = inner
        self._should_cancel = should_cancel
        self.model = model or getattr(inner, "model", None) or getattr(inner, "_model", None)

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

    async def aclose(self) -> None:
        fn = getattr(self._inner, "aclose", None)
        if fn is not None:
            await fn()

    async def translate(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
    ) -> str:
        if self._should_cancel():
            msg = "task cancelled"
            raise _CancelAbortError(msg)
        return await self._inner.translate(
            system=system,
            user=user,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )


@dataclass(slots=True)
class DocRunResult:
    """Outcome of a DOCX/EPUB bilingual export run."""

    report: ExportReport
    dst: Path
    status: str  # "done" | "partial"
    error_code: str | None = None
    error_message: str = ""
    retryable: bool = False


async def run_doc_pipeline(  # noqa: PLR0913 -- explicit L2 contract
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    model: str | None = None,
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> DocRunResult:
    """Native-async DOCX/EPUB translation via ``export.aexport_document``."""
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
