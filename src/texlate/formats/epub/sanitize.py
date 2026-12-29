"""载入时一次性将 ``html.parser`` 宽容 DOM 净化为可序列化合法 XML（非幂等操作不得移入序列化阶段）。"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import (
    AttributeValueList,
    CData,
    Comment,
    Declaration,
    Doctype,
    ProcessingInstruction,
    Script,
    Stylesheet,
    TemplateString,
)

_XML_NAME_START = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_XML_NAME_CHARS = _XML_NAME_START | frozenset("0123456789.-:")
_XML_NCNAME_CHARS = _XML_NAME_CHARS - {":"}
_DOCTYPE_TAIL_RE = re.compile(
    r"""(?:PUBLIC\s+(['"]).*?\1\s+(['"]).*?\2|SYSTEM\s+(['"]).*?\3)\s*\Z""",
    re.DOTALL,
)


def _is_xml_name(s: str) -> bool:
    return bool(s) and s[0] in _XML_NAME_START and all(c in _XML_NAME_CHARS for c in s)


def _is_xml_ncname(s: str) -> bool:
    """NCName 判定：合法 Name 且无 ``:``（QName 两段/xmlns local 的合法形）。"""
    return (
        bool(s) and s[0] in _XML_NAME_START and all(c in _XML_NCNAME_CHARS for c in s)
    )


def _clean_xml_name(name: str, fallback: str, *, allow_colon: bool = True) -> str:
    """剥除 XML Name 非法字符；剥空回退 ``fallback``。"""
    chars = _XML_NAME_CHARS if allow_colon else _XML_NCNAME_CHARS
    kept = "".join(c for c in name if c in chars)
    i = 0
    while i < len(kept) and kept[i] not in _XML_NAME_START:
        i += 1
    return kept[i:] or fallback


def _prefix_bound(tag: Tag, prefix: str, declared: set[str]) -> bool:
    """检查 ``prefix`` 是否为 ``xml``、本元素存活声明或祖先声明绑定。"""
    if prefix == "xml" or prefix in declared:
        return True
    return any(
        isinstance(anc, Tag) and f"xmlns:{prefix}" in anc.attrs for anc in tag.parents
    )


def _ensure_single_root(soup: BeautifulSoup) -> None:
    """多根或存在顶层字符数据时包裹进 ``<html><body>``。"""
    tags = 0
    stray = False
    for c in soup.contents:
        if isinstance(c, Tag):
            tags += 1
        elif isinstance(c, (Comment, Doctype, ProcessingInstruction, Declaration)):
            continue  # prolog/misc 构造本身在顶层合法
        elif isinstance(c, CData) or str(c).strip():
            stray = True  # 顶层字符数据/CDATA 非法；空白 Misc 放行
    if tags == 1 and not stray:
        return
    html = soup.new_tag("html")
    body = soup.new_tag("body")
    html.append(body)
    for child in list(soup.contents):
        body.append(child)
    soup.append(html)


def _sanitize_tag(tag: Tag) -> None:
    """整形 tag/attr 名称与未绑定命名空间前缀。"""
    declared = {
        key[len("xmlns:") :]
        for key in tag.attrs
        if key.startswith("xmlns:") and _is_xml_ncname(key[len("xmlns:") :])
    }
    new_attrs: dict[str, str | AttributeValueList] = {}
    for key, val in tag.attrs.items():
        if key == "xmlns":
            clean_key = key
        elif key.startswith("xmlns:"):
            clean_key = key if _is_xml_ncname(key[len("xmlns:") :]) else ""
        elif ":" in key:
            prefix, _sep, local = key.partition(":")
            clean_local = _clean_xml_name(local, "", allow_colon=False)
            clean_key = (
                f"{prefix}:{clean_local}"
                if clean_local and _prefix_bound(tag, prefix, declared)
                else clean_local
            )
        else:
            clean_key = _clean_xml_name(key, "")
        if not clean_key or clean_key in new_attrs:
            continue  # 剥空/重名属性没有合法落位
        new_attrs[clean_key] = val
    tag.attrs = new_attrs
    if ":" in tag.name:
        prefix, _sep, local = tag.name.partition(":")
        clean_local = _clean_xml_name(local, "", allow_colon=False)
        if clean_local and _prefix_bound(tag, prefix, declared):
            tag.name = f"{prefix}:{clean_local}"
        else:
            tag.name = clean_local or "div"
    else:
        tag.name = _clean_xml_name(tag.name, "div")


def _sanitize_pi(soup: BeautifulSoup, node: ProcessingInstruction) -> None:
    """将 PI 整形为合法 XML 序列化形（``xml`` target 仅限文档首位）。"""
    body = str(node).replace("<", "").replace("&", "").replace("?", "")
    parts = body.split(None, 1)
    target = parts[0] if parts else ""
    if not _is_xml_name(target):
        node.extract()
        return
    if target.lower() == "xml" and (
        node.parent is not soup or node.find_previous_siblings()
    ):
        node.extract()
        return
    node.replace_with(ProcessingInstruction(body + "?"))


def _sanitize_doctype(soup: BeautifulSoup, node: Doctype) -> None:
    """整形 Doctype（仅保留根前首个，非标准尾部压回裸名）。"""
    if node.parent is not soup or any(
        isinstance(s, (Tag, Doctype)) for s in node.find_previous_siblings()
    ):
        node.extract()
        return
    parts = str(node).strip().split(None, 1)
    name = _clean_xml_name(parts[0] if parts else "", "html")
    tail = parts[1] if len(parts) > 1 else ""
    if tail and _DOCTYPE_TAIL_RE.fullmatch(tail):
        node.replace_with(Doctype(f"{name} {tail}"))
    else:
        node.replace_with(Doctype(name))


_RAW_TEXT_AMP_RE = re.compile(
    r"&(?!#[0-9]+;|#[xX][0-9a-fA-F]+;|amp;|lt;|gt;|quot;|apos;)"
)


def _escape_raw_text(text: str) -> str:
    """转义 raw-text 节点（仅转不构成合法 XML 实体的 ``&``，保幂等）。"""
    text = _RAW_TEXT_AMP_RE.sub("&amp;", text)
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _sanitize_dom(soup: BeautifulSoup) -> None:
    """载入时一次性将 DOM 净化为合法 XML 可序列化结构。"""
    _ensure_single_root(soup)
    for node in list(soup.descendants):
        if isinstance(node, (Script, Stylesheet, TemplateString)):
            node.replace_with(type(node)(_escape_raw_text(str(node))))
        elif isinstance(node, Comment):
            node.replace_with(Comment(re.sub(r"-{2,}", "-", str(node)).rstrip("-")))
        elif isinstance(node, ProcessingInstruction):
            _sanitize_pi(soup, node)
        elif isinstance(node, Doctype):
            _sanitize_doctype(soup, node)
        elif isinstance(node, Declaration):
            node.extract()  # markup decl 只在 doctype 子集内合法
        elif isinstance(node, CData):
            if isinstance(node.parent, BeautifulSoup):
                node.replace_with(NavigableString(str(node)))
        elif isinstance(node, Tag):
            _sanitize_tag(node)
