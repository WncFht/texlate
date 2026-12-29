"""EPUB 写回：净化 soup 序列化、CSS 内嵌、``dc:language`` 改写与 OCF zip 出包。"""

from __future__ import annotations

import logging
import re
import zipfile
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup

from texlate.core.fs import safe_rel
from texlate.formats.common import MalformedEpubError
from texlate.formats.filters import sanitize_xml_text

from .sanitize import _sanitize_dom

if TYPE_CHECKING:
    from pathlib import Path

    from .model import EpubBook

log = logging.getLogger(__name__)

_ZH_CSS = ".texlate-zh{color:#555}"

#: bs4 序列化保留原 <?xml encoding=...?>，须改写为 utf-8。
_XML_DECL_ENCODING_RE = re.compile(
    r"\A(\ufeff?\s*<\?xml\b[^>]*?\bencoding\s*=\s*)([\"'])[^\"']*([\"'])"
)

#: 仅局部替换避免 ET 重写命名空间前缀；兼容自闭合 ``<dc:language/>``。
_DC_LANGUAGE_RE = re.compile(
    r"<([A-Za-z_][\w.-]*):language\b[^>]*(?:>([^<]*)</\1:language>|\s*/>)"
)

#: 正则防 ``xmlns:dcterms`` 误撞 ``xmlns:dc``。
_DC_XMLNS_RE = re.compile(r"\bxmlns:dc\s*=")


def book_soups(book: EpubBook) -> dict[str, BeautifulSoup]:
    """将 ``book.doc_paths`` 成员解析并净化为 soup 表。"""
    soups = {p: BeautifulSoup(book.members[p], "html.parser") for p in book.doc_paths}
    for soup in soups.values():
        _sanitize_dom(soup)
    return soups


def _serialize_soup(soup: BeautifulSoup) -> bytes:
    """DOM 序列化为 UTF-8 字节，剥 XML 非法字符并改写 XML 声明编码。"""
    text = sanitize_xml_text(str(soup))
    text = _XML_DECL_ENCODING_RE.sub(r"\g<1>\g<2>utf-8\g<3>", text, count=1)
    return text.encode("utf-8")


def _inject_css(soups: dict[str, BeautifulSoup]) -> None:
    """每篇 XHTML ``<head>`` 内嵌 ``<style>``——EPUB2/3 都合法，不动 manifest。"""
    for soup in soups.values():
        head = soup.find("head")
        if head is None:
            continue
        style = soup.new_tag("style")
        style.string = _ZH_CSS
        head.append(style)


def _restamp_opf(book: EpubBook, language: str | None) -> None:
    """仅改写首条 ``dc:language``（保留 ``dc:identifier`` 以免破坏混淆字体密钥）。"""
    if language is None:
        return
    raw = book.members[book.opf_path]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        log.warning("OPF 非 UTF-8，跳过 dc:language 改写: %s", book.opf_path)
        return
    m = _DC_LANGUAGE_RE.search(text)
    if m:
        if m.group(2) is not None:
            # 按 span 替换，避免短语言码误替标签名或属性子串。
            text = text[: m.start(2)] + language + text[m.end(2) :]
        else:
            text = (
                text[: m.end() - 2]
                + f">{language}</{m.group(1)}:language>"
                + text[m.end() :]
            )
    elif "</metadata>" in text and _DC_XMLNS_RE.search(text):
        # 只在 dc 前缀已声明时才补元素——裸 ``<dc:language>`` 是非法 XML
        text = text.replace(
            "</metadata>",
            f"<dc:language>{language}</dc:language></metadata>",
            1,
        )
    book.members[book.opf_path] = text.encode("utf-8")


def _validate_member_name(name: str) -> None:
    r"""出包成员名门禁：OCF 成员名是受限相对路径，敌意形态一律拒写。"""
    if safe_rel(name, reject_ctrl=True, reject_dot_runs=True) is None:
        msg = f"非法 zip 成员名，拒绝出包: {name!r}"
        raise MalformedEpubError(msg)


def save_epub(dst: Path | str, book: EpubBook) -> None:
    """校验成员名后按 OCF 约束写出 zip（``mimetype`` 首位且 ``ZIP_STORED``）。"""
    for name in book.members:
        _validate_member_name(name)
    with zipfile.ZipFile(dst, "w") as out:
        out.writestr(
            "mimetype",
            b"application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        written = {"mimetype"}
        for name in book.order:
            if name in written:
                continue
            out.writestr(name, book.members[name], compress_type=zipfile.ZIP_DEFLATED)
            written.add(name)
        for name, blob in book.members.items():
            if name not in written:  # 防御：枚举后新增的成员（设计上不出现）
                out.writestr(name, blob, compress_type=zipfile.ZIP_DEFLATED)
