"""EPUB 全链驱动：load → units → XlatPipeline → insert → serialize → save。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from lxml import etree  # ty: ignore[unresolved-import]  # 编译扩展无 stub，同 docx.py

from texlate.core.models import ChunkIn
from texlate.formats.common import (
    ApplyCounts,
    ExportOptions,
    ExportReport,
    GlossaryArg,
    MalformedEpubError,
    apply_translations,
    arun_export,
    resolve_export_options,
    safe_language,
)
from texlate.formats.filters import sanitize_xml_text
from texlate.formats.markers import reconcile_markers

from .insert import insert_translation
from .load import load_epub
from .serialize import _inject_css, _restamp_opf, _serialize_soup, book_soups, save_epub
from .units import iter_units

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from texlate.llm.translator import Translator
    from texlate.llm.types import ChunkResult

log = logging.getLogger(__name__)

_PIPELINE_VERSION = "export-epub-2026-10"

# unit kind 一律 ``para``：``_KIND_RULES`` 仅覆盖 LaTeX 语境，EPUB 散文用 para 最宽条款与占位符契约即可。


async def atranslate_epub(  # noqa: PLR0913 -- 兼容既有关键字参数面与 ExportOptions 对象
    src: Path | str,
    dst: Path | str,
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
    """原生异步 EPUB → 双语 EPUB 全链（直接 await ``XlatPipeline``，不嵌套事件循环）。"""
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
    src = Path(src)
    dst = Path(dst)
    book = load_epub(src)
    lang = safe_language(opts.target_lang)
    if lang is None:
        log.warning("target_lang 非 BCP47 形态，跳过全部语言章: %r", opts.target_lang)
    try:
        soups = book_soups(book)
        units = list(iter_units(book, soups))
    except RecursionError as e:
        msg = f"EPUB 文档嵌套过深，无法解析: {src.name}"
        raise MalformedEpubError(msg) from e

    ncx_root = next(
        (u.ncx_text.getroottree().getroot() for u in units if u.ncx_text is not None),
        None,
    )

    def _flush_and_save(translated: int) -> None:
        """DOM 改动 → members 字节 → 出包（成功与半成品两路共用）。

        ``translated == 0`` 时不注 CSS——无 ``texlate-zh`` 节点的书不该
        长出一个引用空类的 ``<style>``。
        """
        if translated:
            _inject_css(soups)
        _restamp_opf(book, lang)
        for path, soup in soups.items():
            book.members[path] = _serialize_soup(soup)
        if book.ncx_path and ncx_root is not None:
            book.members[book.ncx_path] = sanitize_xml_text(
                etree.tostring(ncx_root, encoding="utf-8", xml_declaration=True).decode(
                    "utf-8"
                )
            ).encode("utf-8")
        save_epub(dst, book)

    def _apply(results: Mapping[str, ChunkResult]) -> ApplyCounts:
        # preview 与 insert_translation 同口径（调和 + 净化）；ncx 单元无条件
        # 写回故不参与 unchanged 预判（见 common.apply_translations）
        return apply_translations(
            units,
            results,
            preview_zh=lambda u, r: sanitize_xml_text(
                reconcile_markers(u.text, r.translation, issued=u.markers)
            ),
            insert=lambda u, r, zh: insert_translation(
                u, r.translation, lang or "", zh=zh
            ),
            counts_unchanged=lambda u: u.ncx_text is None,
        )

    issued_by_id = {u.job_id: tuple(u.markers) for u in units}

    def _reconcile_epub(c: ChunkIn, zh: str) -> str:
        """在 ``apply_veto`` 与段级缓存落盘前按单元签发表调和 ``[[TAG_n]]``，避免误杀回退原文。"""
        return reconcile_markers(c.content, zh, issued=issued_by_id.get(c.chunk_id))

    chunks = [ChunkIn(u.job_id, u.text, u.kind) for u in units]
    # 枚举后段（state/pipeline/清理/报告）与 DOCX 分支逐行同构——共享 common.arun_export
    return await arun_export(
        src,
        dst,
        translator,
        options=opts,
        lang=lang,
        chunks=chunks,
        apply_fn=_apply,
        save_fn=_flush_and_save,
        err_cls=MalformedEpubError,
        fmt="epub",
        documents=len(book.doc_paths),
        pipeline_version=_PIPELINE_VERSION,
        reconcile_fn=_reconcile_epub,
    )
