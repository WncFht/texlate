"""EPUB/DOCX 双语插译导出（不依赖 EbookLib）。"""

from __future__ import annotations

import zipfile
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.core.archive import bounded_zip_read

from .common import (
    DrmError,
    ExportError,
    ExportOptions,
    ExportReport,
    FixedLayoutError,
    GlossaryArg,
    MalformedEpubError,
    UnsupportedFormatError,
    resolve_export_options,
)
from .docx import atranslate_docx
from .epub import atranslate_epub

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.llm.translator import Translator
    from texlate.llm.types import ChunkResult

__all__ = [
    "DrmError",
    "ExportError",
    "ExportOptions",
    "ExportReport",
    "FixedLayoutError",
    "GlossaryArg",
    "MalformedEpubError",
    "UnsupportedFormatError",
    "aexport_document",
    "aexport_docx",
    "aexport_epub",
    "sniff_format",
]

_SNIFF_HEAD_BYTES = 64


def sniff_format(path: Path) -> str | None:
    """按 zip 内容嗅探 ``"epub"`` / ``"docx"``；无法识别返回 ``None``。"""
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if "mimetype" in names:
                head = bounded_zip_read(zf, "mimetype", _SNIFF_HEAD_BYTES).strip()
                if head == b"application/epub+zip":
                    return "epub"
            if "word/document.xml" in names:
                return "docx"
    except (
        OSError,
        ValueError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        pass
    return None


async def aexport_epub(  # noqa: PLR0913 -- 兼容既有关键字参数面与 ExportOptions 对象
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    options: ExportOptions | None = None,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
    cache: dict[str, str] | None = None,
) -> ExportReport:
    """原生异步 EPUB → 双语 EPUB（``epub.atranslate_epub`` 的转调包装）。"""
    opts = resolve_export_options(
        options,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
        concurrency=concurrency,
        cache=cache,
    )
    return await atranslate_epub(src, dst, translator, options=opts)


async def aexport_docx(  # noqa: PLR0913 -- 兼容既有关键字参数面与 ExportOptions 对象
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    options: ExportOptions | None = None,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
    cache: dict[str, str] | None = None,
) -> ExportReport:
    """原生异步 DOCX → 双语 DOCX（``docx.atranslate_docx`` 的转调包装）。"""
    opts = resolve_export_options(
        options,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
        concurrency=concurrency,
        cache=cache,
    )
    return await atranslate_docx(src, dst, translator, options=opts)


async def aexport_document(  # noqa: PLR0913 -- 兼容既有关键字参数面与 ExportOptions 对象
    src: Path,
    dst: Path | None,
    translator: Translator,
    *,
    options: ExportOptions | None = None,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    on_chunks: Callable[[list[str]], None] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
    cache: dict[str, str] | None = None,
) -> ExportReport:
    """原生异步按内容嗅探分派 EPUB/DOCX；``dst`` 缺省 ``{stem}_bilingual.{ext}``。"""
    src = Path(src)
    fmt = sniff_format(src)
    if fmt is None:
        msg = f"无法识别的导出格式（非 epub/docx zip）: {src.name}"
        raise UnsupportedFormatError(msg)
    if dst is None:
        dst = src.with_name(f"{src.stem}_bilingual{src.suffix}")
    opts = resolve_export_options(
        options,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        on_chunks=on_chunks,
        model=model,
        concurrency=concurrency,
        cache=cache,
    )
    if fmt == "epub":
        return await aexport_epub(src, dst, translator, options=opts)
    return await aexport_docx(src, dst, translator, options=opts)
