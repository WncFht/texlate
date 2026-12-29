"""EPUB 双语插译管线（stdlib 自拆，不依赖 EbookLib）。"""

from __future__ import annotations

from .driver import atranslate_epub
from .insert import insert_translation
from .load import _EPUB_INFLATED_MAX, _EPUB_MEMBER_MAX, load_epub
from .model import EpubBook, Unit
from .sanitize import _sanitize_dom
from .serialize import book_soups, save_epub
from .units import iter_units

# ``_`` 导出项供测试直引。
__all__ = [
    "_EPUB_INFLATED_MAX",
    "_EPUB_MEMBER_MAX",
    "EpubBook",
    "Unit",
    "_sanitize_dom",
    "atranslate_epub",
    "book_soups",
    "insert_translation",
    "iter_units",
    "load_epub",
    "save_epub",
]
