"""EPUB 插译：原文节点不动，译文按形态集（克隆/受限容器内追加/锚定）插后。"""

from __future__ import annotations

from copy import copy
from typing import TYPE_CHECKING, cast

from bs4 import BeautifulSoup, NavigableString, PageElement, Tag

from texlate.formats.common import STUB_ONLY_RE
from texlate.formats.filters import sanitize_xml_text
from texlate.formats.markers import marker_report, reconcile_markers, split_on_markers

from .tags import BLOCK_TAGS, SINGLETON_TAGS

if TYPE_CHECKING:
    from bs4.element import AttributeValueList

    from .model import Unit


def _strip_duplicate_ids(element: Tag) -> Tag:
    """剥除克隆元素及后代的 ``id``，防重复锚点。"""
    if isinstance(element, Tag):
        element.attrs.pop("id", None)
        for descendant in element.descendants:
            if isinstance(descendant, Tag):
                descendant.attrs.pop("id", None)
    return element


_LANG_ATTRS = ("xml:lang", "lang")


def _restamp_language(element: Tag, language: str) -> Tag:
    """译文副本是目标语言，无论源声明什么；只动源本就声明过的属性。"""
    if not language or not isinstance(element, Tag):
        return element
    for attr in _LANG_ATTRS:
        if attr in element.attrs:
            element[attr] = language
    return element


def _translation_host(element: Tag) -> Tag:
    """返回可追加译文的容器（nav ``<li>`` 内须落入 ``<a>``/``<span>``）。"""
    if element.name == "li" and element.find_parent("nav") is not None:
        label = element.find(["a", "span"], recursive=False)
        if label is not None:
            return label
    return element


def _stamp_translation(span: Tag, source: Tag, language: str) -> Tag:
    """给译文 span 打 ``texlate-zh`` class + 目标语言属性（继承源声明面）。"""
    cls = list(span.get("class") or [])
    if "texlate-zh" not in cls:
        cls.append("texlate-zh")
    span["class"] = cast("AttributeValueList", cls)
    for attr in _LANG_ATTRS:
        if language and attr in source.attrs:
            span[attr] = language
    return span


def _append_inline_translation(
    soup: BeautifulSoup,
    element: Tag,
    text: str,
    language: str,
) -> Tag:
    """译文*追加进*所属元素内部（受限容器路径）。"""
    span = soup.new_tag("span")
    span.string = text
    _stamp_translation(span, element, language)
    host = _translation_host(element)
    host.append(soup.new_tag("br"))
    host.append(span)
    return span


def _inline_subtree_root(node: PageElement, owner: Tag) -> PageElement:
    """文本节点最外层行内祖先（block 之下）——锚定插译的落点标记。"""
    root: PageElement = node
    for ancestor in node.parents:
        if ancestor is owner or ancestor.name in BLOCK_TAGS:
            break
        root = ancestor
    return root


def _markup_covers_run(markup: object, owned: set[int]) -> bool:
    """判断 ``markup`` 是否完整覆盖整段 run 文本。"""
    return isinstance(markup, Tag) and owned <= {
        id(n) for n in markup.descendants if isinstance(n, NavigableString)
    }


def _insert_anchored_translation(
    unit: Unit,
    text: str,
    language: str,
) -> Tag:
    """多 run owner 的锚定插译：译文跟在 run 末尾节点之后。"""
    owner = cast("Tag", unit.owner)
    soup = cast("BeautifulSoup", unit.soup)
    tail = _inline_subtree_root(unit.run_nodes[-1], owner)
    owned = {id(n) for n in unit.run_nodes}
    if (
        isinstance(tail, Tag)
        and tail.name != "ruby"
        and _markup_covers_run(tail, owned)
    ):
        span = copy(tail)
        span.clear()
        _restamp_language(span, language)
        _strip_duplicate_ids(span)
        _stamp_translation(span, owner, language)
    else:
        span = soup.new_tag("span")
        _stamp_translation(span, owner, language)
    span.string = text
    line_break = soup.new_tag("br")
    tail.insert_after(line_break)
    line_break.insert_after(span)
    return span


def _insert_clone_translation(
    unit: Unit,
    text: str,
    language: str,
) -> Tag | None:
    """常规路径：克隆 owner → 摊平成译文纯文本 → strip id → 插到原文后。"""
    owner = cast("Tag", unit.owner)
    new_p = copy(owner)
    new_p.clear()
    new_p.string = text
    _strip_duplicate_ids(new_p)
    _stamp_translation(new_p, owner, language)
    owner.insert_after(new_p)
    return new_p


def _restore_markers(unit: Unit, inserted: Tag) -> None:
    """仅在新插入节点内将 marker 替换回源元素克隆。"""
    tokens = list(unit.markers)
    if not tokens or not isinstance(inserted, Tag):
        return
    for text_node in [
        n for n in list(inserted.descendants) if isinstance(n, NavigableString)
    ]:
        raw = str(text_node)
        if not any(token in raw for token in tokens):
            continue
        pieces: list[PageElement] = []
        for kind, value in split_on_markers(raw, tokens):
            if kind == "text":
                pieces.append(NavigableString(value))
                continue
            source = unit.markers[value]
            node = copy(source)
            _strip_duplicate_ids(node)
            pieces.append(node)
        if not pieces:
            continue
        text_node.replace_with(pieces[0])
        anchor = pieces[0]
        for piece in pieces[1:]:
            anchor.insert_after(piece)
            anchor = piece


def _insert_dom(unit: Unit, zh: str, language: str) -> str | None:
    """将已净化译文插入 DOM，并返回可选警告行。"""
    warn: str | None = None
    if unit.ncx_text is not None:
        unit.ncx_text.text = f"{unit.text} / {zh}"
        return warn
    if not zh.strip() or STUB_ONLY_RE.fullmatch(zh):
        return warn
    owner = cast("Tag", unit.owner)
    soup = cast("BeautifulSoup", unit.soup)
    if zh.strip() == unit.text.strip():
        return warn
    # 顶层 owner 克隆会制造双根或对 BeautifulSoup 抛 NotImplementedError，须走锚定。
    root_owner = (
        owner.name == "html"
        or isinstance(owner, BeautifulSoup)
        or isinstance(owner.parent, BeautifulSoup)
    )
    if (
        owner.name in SINGLETON_TAGS
        or owner.name == "nav"  # 克隆会把 epub:type 复制成第二个 landmark
        or owner.find_parent("nav") is not None
    ):
        inserted = _append_inline_translation(soup, owner, zh, language)
    elif unit.is_multi_run or owner.name == "body" or root_owner:
        inserted = _insert_anchored_translation(unit, zh, language)
        if root_owner:
            warn = (
                f"{unit.job_id}: no <body>; owner={owner.name}"
                " — translation anchored after run"
            )
    else:
        inserted = _insert_clone_translation(unit, zh, language)
    if inserted is not None:
        _restore_markers(unit, inserted)
    return warn


def insert_translation(
    unit: Unit, zh_text: str, language: str, *, zh: str | None = None
) -> str | None:
    """插译并按生译文 ``zh_text`` 生成 marker 调和告警；传入预净化 ``zh`` 可跳过重复净化。"""
    warn = marker_report(unit.job_id, unit.text, zh_text, issued=unit.markers)
    if zh is None:
        zh = sanitize_xml_text(  # 译文带 XML 非法字符会把整篇变非法文档
            reconcile_markers(unit.text, zh_text, issued=unit.markers)
        )
    dom_warn = _insert_dom(unit, zh, language)
    if warn and dom_warn:
        return f"{warn} | {dom_warn}"
    return warn or dom_warn
