"""EPUB 翻译单元枚举：block owner 判定、run 切分与 NCX ``<text>`` 单元。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from bs4 import BeautifulSoup, NavigableString, PageElement, Tag
from lxml import etree  # ty: ignore[unresolved-import]  # 编译扩展无 stub，同 docx.py

from texlate.formats.common import MalformedEpubError
from texlate.formats.filters import (
    is_unit_text,
    job_digest,
    normalize_text,
)
from texlate.formats.markers import (
    INLINE_MARKER_MAX_CHARS,
    INLINE_MARKER_WORDLESS_MAX_CHARS,
    Ordinals,
    is_wordless,
)

from .model import Unit
from .tags import (
    BLOCK_TAGS,
    CSS_DISPLAY_RE,
    DEFAULT_EXCLUDE_TAGS,
    INVISIBLE_CONTAINERS,
    NON_CONTENT_TAGS,
    NOTE_EPUB_TYPES,
    NOTE_ROLES,
    RENDERED_VOID_TAGS,
    RUBY_ANNOTATION_TAGS,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from .model import EpubBook

log = logging.getLogger(__name__)

#: 禁用外部实体与网络，防上传文档 XML 攻击。
_SAFE_XML = etree.XMLParser(resolve_entities=False, no_network=True)


def _inline_hidden(element: Tag) -> bool:
    """检查 ``hidden`` 属性或内联 ``display:none``（忽略 ``aria-hidden``）。"""
    if element.has_attr("hidden"):
        return True
    style = element.get("style")
    if isinstance(style, str) and style:
        m = CSS_DISPLAY_RE.search(style)
        return bool(m and m.group(1).lower() == "none")
    return False


def _ancestor_skip_reason(  # noqa: C901, PLR0911 -- 祖先链逐条短路即 bbm skip 判定表，return 数就是规则数
    node: PageElement, exclude_tags: Iterable[str]
) -> str | None:
    """文本节点的跳过理由；``None`` = 可翻译。"""
    hidden = False
    note = False
    for ancestor in node.parents:
        name = ancestor.name
        if name in NON_CONTENT_TAGS:
            return "non-content"
        if name in RUBY_ANNOTATION_TAGS:
            return "ruby"
        if name in exclude_tags:
            return "excluded-tag"
        epub_type = cast("str", ancestor.get("epub:type") or "")
        if "pagebreak" in epub_type or "page-list" in epub_type:
            return "pagebreak"
        role = ancestor.get("role") or ""
        if role == "doc-pagebreak":
            return "pagebreak"
        if any(tok in NOTE_EPUB_TYPES for tok in epub_type.split()):
            note = True
        if role in NOTE_ROLES:
            note = True
        if not hidden and _inline_hidden(ancestor):
            hidden = True
    if hidden and not note:
        return "hidden"
    return None


def _nearest_block(node: PageElement) -> Tag | None:
    """最近的 block 祖先（owner 判定的唯一事实源）。"""
    for ancestor in node.parents:
        if ancestor.name in BLOCK_TAGS:
            return ancestor
    return None


def _renders_between(node: PageElement, owner: Tag) -> bool:
    """判断未拥有文本是否渲染在两个 run 之间（排除隐藏元素与 ruby 注音）。"""
    for ancestor in node.parents:
        if ancestor is owner:
            return True
        if (
            ancestor.name in RUBY_ANNOTATION_TAGS
            or ancestor.name in INVISIBLE_CONTAINERS
            or _inline_hidden(ancestor)
        ):
            return False
    return True


def _visible_text(root: Tag) -> str:
    """子树分类文本：ruby 注音排除、零宽字符剥除、空白折叠。"""
    parts = []
    for node in root.descendants:
        if type(node) is not NavigableString:
            continue
        in_annotation = any(
            a.name in RUBY_ANNOTATION_TAGS for a in node.parents if a is not root
        )
        if not in_annotation:
            parts.append(str(node))
    return normalize_text("".join(parts))


def _marker_candidate(element: Tag, owned_ids: set[int], owner: Tag) -> bool:
    """判断行内受保护元素能否替换为原子 marker。"""
    if any(
        id(n) in owned_ids for n in element.descendants if type(n) is NavigableString
    ):
        return False
    rendered = _visible_text(element)
    cap = (
        INLINE_MARKER_WORDLESS_MAX_CHARS
        if is_wordless(rendered)
        else INLINE_MARKER_MAX_CHARS
    )
    if len(rendered) >= cap:
        return False
    if element.name in RENDERED_VOID_TAGS:
        return True
    holds_void = False
    for node in element.descendants:
        if not isinstance(node, Tag):
            continue
        if node.name in BLOCK_TAGS or node.name == "br":
            return False
        if node.name in RENDERED_VOID_TAGS:
            holds_void = True
    if holds_void:
        # 包裹 img 等替换元素时取外层链接做 marker，写回后保留链接。
        return True
    return any(
        type(n) is NavigableString and str(n).strip() and _renders_between(n, owner)
        for n in element.descendants
    )


def _separate_brs(root: Tag | BeautifulSoup) -> None:
    """在 ``<br>`` 处写入换行以保词界（忽略 ``<wbr>``）。"""
    for br in root.find_all("br"):
        if br.find_parent("pre") is None:
            br.insert_after(NavigableString("\n"))
        else:
            br.replace_with(NavigableString("\n"))


def _owner_events(  # noqa: C901 -- 事件流状态机分派
    owner: Tag, owned_ids: set[int]
) -> Iterator[tuple[str, object]]:
    """产出 owner 行内内容事件流（``owned`` / ``glue`` / ``marker`` / 延迟 ``barrier``）。"""
    pending: list[str | None] = [None]

    def barrier(why: str) -> None:
        if pending[0] is None:
            pending[0] = why

    def walk(element: Tag) -> Iterator[tuple[str, object]]:  # noqa: C901, PLR0912 -- barrier/marker/递归分派
        for child in element.children:
            if isinstance(child, Tag):
                if child.name in BLOCK_TAGS:
                    barrier("block")
                    continue
                if child.name == "br":
                    if child.find_parent("pre") is None:
                        barrier("br")
                    continue
                if _marker_candidate(child, owned_ids, owner):
                    yield "marker", child
                    continue
                if child.name in RENDERED_VOID_TAGS:
                    # canvas/object/video/iframe 可能含 fallback 可译文本。
                    barrier("skipped")
                    if any(
                        type(n) is NavigableString and id(n) in owned_ids
                        for n in child.descendants
                    ):
                        yield from walk(child)
                        barrier("skipped")
                    continue
                yield from walk(child)
                continue
            if type(child) is not NavigableString:
                continue
            if id(child) in owned_ids:
                if pending[0] is not None:
                    yield "barrier", pending[0]
                    pending[0] = None
                yield "owned", child
            elif not str(child).strip():
                yield "glue", child
            elif _renders_between(child, owner):
                barrier("skipped")

    yield from walk(owner)


def _runs_for_owner(  # noqa: C901 -- 事件流转 run 分派
    owner: Tag,
    owned_ids: set[int],
    ordinals: Ordinals,
) -> Iterator[tuple[list, dict[str, Tag], str]]:
    """将 owner 事件流组装为 ``(run_nodes, markers, text)``。"""
    run_nodes: list = []
    parts: list[str | Tag] = []

    def emit() -> tuple[list, dict[str, Tag], str] | None:
        if not run_nodes and not any(isinstance(p, Tag) for p in parts):
            return None
        # 以单空格占位 Tag 边界，防止跨 marker 意外拼接出伪 token 文本。
        plain = normalize_text("".join(" " if isinstance(p, Tag) else p for p in parts))
        markers: dict[str, Tag] = {}
        assembled: list[str] = []
        for part in parts:
            if isinstance(part, Tag):
                token = ordinals.allocate(part.name, occupied=plain, taken=markers)
                markers[token] = part
                assembled.append(f" {token} ")
            else:
                assembled.append(part)
        return (list(run_nodes), markers, normalize_text("".join(assembled)))

    for kind, node in _owner_events(owner, owned_ids):
        if kind == "barrier":
            out = emit()
            if out is not None:
                yield out
            run_nodes, parts = [], []
            continue
        if kind == "marker":
            parts.append(cast("Tag", node))
            continue
        # glue 仅在 run 已开时携带词间空白。
        if kind == "owned" or (kind == "glue" and parts):
            if kind == "owned":
                run_nodes.append(node)
            parts.append(str(node))
    out = emit()
    if out is not None:
        yield out


def iter_units(
    book: EpubBook,
    soups: dict[str, BeautifulSoup],
    *,
    exclude_tags: Iterable[str] = DEFAULT_EXCLUDE_TAGS,
) -> Iterator[Unit]:
    """枚举全部翻译单元（深嵌套 ``RecursionError`` 转为 ``MalformedEpubError``）。"""
    try:
        yield from _iter_units(book, soups, exclude_tags=exclude_tags)
    except RecursionError as e:
        msg = f"EPUB 文档嵌套过深，无法枚举翻译单元: {book.opf_path}"
        raise MalformedEpubError(msg) from e


def _iter_units(  # noqa: C901, PLR0912 -- 枚举主循环：记录趟/owner 趟/NCX 趟三段各有自己的跳过判据
    book: EpubBook,
    soups: dict[str, BeautifulSoup],
    *,
    exclude_tags: Iterable[str] = DEFAULT_EXCLUDE_TAGS,
) -> Iterator[Unit]:
    exclude_tags = tuple(exclude_tags)
    for doc_index, path in enumerate(book.doc_paths):
        soup = soups[path]
        body = soup.find("body") or soup
        _separate_brs(body)

        # 一趟文档序扫描：每个文本节点的 (跳过理由，归属 block)
        owned_by: dict[int, set[int]] = {}
        owner_order: list[Tag] = []
        for node in body.descendants:
            if type(node) is not NavigableString:
                continue
            if not str(node).strip():
                continue
            if _ancestor_skip_reason(node, exclude_tags) is not None:
                continue
            owner = _nearest_block(node) or body
            if id(owner) not in owned_by:
                owned_by[id(owner)] = set()
                owner_order.append(owner)
            owned_by[id(owner)].add(id(node))

        ordinals = Ordinals()
        seq = 0
        for owner in owner_order:
            runs = list(_runs_for_owner(owner, owned_by[id(owner)], ordinals))
            for run_nodes, markers, text in runs:
                if not is_unit_text(text):
                    continue
                digest = job_digest(text)
                job_id = f"epub:{doc_index}:{path}:{seq}:{digest}"
                seq += 1
                yield Unit(
                    job_id=job_id,
                    text=text,
                    kind="para",
                    owner=owner,
                    run_nodes=run_nodes,
                    markers=markers,
                    is_multi_run=len(runs) > 1,
                    soup=soup,
                )

    # 覆盖 navLabel、docTitle 与 docAuthor 下的全部 <text> 元素。
    if book.ncx_path and book.ncx_path in book.members:
        try:
            ncx_root = etree.fromstring(book.members[book.ncx_path], parser=_SAFE_XML)
        except etree.XMLSyntaxError:
            log.warning("NCX 解析失败，跳过目录翻译: %s", book.ncx_path)
        else:
            for i, text_el in enumerate(
                el
                for el in ncx_root.iter()
                if isinstance(el.tag, str) and el.tag.rsplit("}", 1)[-1] == "text"
            ):
                raw = normalize_text("".join(text_el.itertext()))
                if not is_unit_text(raw):
                    continue
                digest = job_digest(raw)
                yield Unit(
                    job_id=f"epub:ncx:{i}:{digest}",
                    text=raw,
                    kind="para",
                    owner=None,
                    run_nodes=[],
                    markers={},
                    is_multi_run=False,
                    soup=None,
                    ncx_text=text_el,
                )
