"""EPUB/DOCX 双语插译导出（doc-formats.md spec；bbm 蓝图照抄，不碰 EbookLib/AGPL）。

输入是上传的 ``.epub``/``.docx`` 文档（server ``/api/upload`` 的 docx/epub
路由面）；输出是原文段落后跟译文的双语同构文档。翻译编排原生异步复用
``xlat.XlatPipeline``（``aexport_document`` / ``aexport_epub`` /
``aexport_docx``），同时保留薄同步桥接 ``export_document`` /
``export_epub`` / ``export_docx`` 供同步 CLI 与测试调用。

用法::

    from texlate.export import aexport_document, export_document
    report = await aexport_document(Path("book.epub"), Path("book.zh.epub"), translator)
"""

from __future__ import annotations

import asyncio
import zipfile
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.core.fs import bounded_zip_read

from .common import (
    DrmError,
    ExportError,
    ExportReport,
    FixedLayoutError,
    GlossaryArg,
    MalformedEpubError,
    UnsupportedFormatError,
)
from .docx import atranslate_docx, translate_docx
from .epub import atranslate_epub, translate_epub

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.xlat.pipeline import ChunkResult, Translator

__all__ = [
    "DrmError",
    "ExportError",
    "ExportReport",
    "FixedLayoutError",
    "GlossaryArg",
    "MalformedEpubError",
    "UnsupportedFormatError",
    "aexport_document",
    "aexport_docx",
    "aexport_epub",
    "export_document",
    "export_docx",
    "export_epub",
    "sniff_format",
]

#: mimetype 嗅探有界读上限——经 ``core.fs.bounded_zip_read`` 有界读取，防 inflate 炸弹
_SNIFF_HEAD_BYTES = 64


def sniff_format(path: Path) -> str | None:
    """Zip 内容嗅探：``mimetype``/``word/document.xml`` → ``"epub"``/``"docx"``。

    后缀只作参考——内容为准（与 arxiv 层 sniff 同纪律）。
    """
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
        zlib.error,  # 成员 deflate 流中段坏——解压失败同属"无法识别"
    ):
        # 加密/未知压缩方法/超限 mimetype 也会走到这里——嗅探失败即"无法识别"；
        # ValueError 面 = 内嵌 NUL 的病态路径（io.open 抛）或 bounded_zip_read 超限
        pass
    return None


async def aexport_epub(  # noqa: PLR0913 -- 原生异步公共 API 面，关键字参数
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
    close_translator: bool = False,
) -> ExportReport:
    """原生异步 EPUB → 双语 EPUB（``epub.atranslate_epub`` 的转调包装）。"""
    return await atranslate_epub(
        src,
        dst,
        translator,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
        close_translator=close_translator,
    )


async def aexport_docx(  # noqa: PLR0913 -- 原生异步公共 API 面，关键字参数
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
    close_translator: bool = False,
) -> ExportReport:
    """原生异步 DOCX → 双语 DOCX（``docx.atranslate_docx`` 的转调包装）。"""
    return await atranslate_docx(
        src,
        dst,
        translator,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
        close_translator=close_translator,
    )


async def aexport_document(  # noqa: PLR0913 -- 原生异步公共 API 面，关键字参数
    src: Path,
    dst: Path | None,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
    close_translator: bool = False,
) -> ExportReport:
    """原生异步按内容嗅探分派 EPUB/DOCX；``dst`` 缺省 ``{stem}_bilingual.{ext}``。"""
    src = Path(src)
    fmt = sniff_format(src)
    if fmt is None:
        msg = f"无法识别的导出格式（非 epub/docx zip）: {src.name}"
        raise UnsupportedFormatError(msg)
    if dst is None:
        dst = src.with_name(f"{src.stem}_bilingual{src.suffix}")
    if fmt == "epub":
        return await aexport_epub(
            src,
            dst,
            translator,
            target_lang=target_lang,
            state_dir=state_dir,
            glossary=glossary,
            on_result=on_result,
            model=model,
            close_translator=close_translator,
        )
    return await aexport_docx(
        src,
        dst,
        translator,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
        close_translator=close_translator,
    )


def export_epub(  # noqa: PLR0913 -- 同步桥接公共 API 面，关键字参数
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
) -> ExportReport:
    """EPUB → 双语 EPUB 同步桥接（``epub.translate_epub`` 的转调包装）。"""
    return translate_epub(
        src,
        dst,
        translator,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
    )


def export_docx(  # noqa: PLR0913 -- 同步桥接公共 API 面，关键字参数
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
) -> ExportReport:
    """DOCX → 双语 DOCX 同步桥接（``docx.translate_docx`` 的转调包装）。"""
    return translate_docx(
        src,
        dst,
        translator,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
    )


def export_document(  # noqa: PLR0913 -- 同步桥接公共 API 面，关键字参数
    src: Path,
    dst: Path | None,
    translator: Translator,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
) -> ExportReport:
    """按内容嗅探分派 EPUB/DOCX 同步桥接；``dst`` 缺省 ``{stem}_bilingual.{ext}``。"""
    return asyncio.run(
        aexport_document(
            src,
            dst,
            translator,
            target_lang=target_lang,
            state_dir=state_dir,
            glossary=glossary,
            on_result=on_result,
            model=model,
            close_translator=True,
        )
    )
