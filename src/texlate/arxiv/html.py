r"""arXiv 原生 HTML 降级链：解析 ``article.ltx_document`` 为 ``ChunkIn`` 并支持文本回写。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import Comment, Declaration, Doctype, ProcessingInstruction

from texlate.core.models import (
    PH_RX,
    ChunkIn,
    PhIssuer,
    normalize_kind,
)

from .fetch import Fetcher, req_base_ver

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from bs4.element import PageElement

# ---------------------------------------------------------------- 错误分类


class HtmlError(Exception):
    """arXiv HTML 降级链错误基类。"""


class HtmlNotAvailableError(HtmlError):
    """该 id 无可用 HTML（404 或无 ``ltx_document`` 的 200 stub）。"""

    def __init__(self, arxiv_id: str, *, status: int, detail: str = "") -> None:
        """初始化异常并记录状态码与判据。"""
        self.arxiv_id = arxiv_id
        self.status = status
        self.detail = detail
        msg = f"html not available: {arxiv_id} (status={status} {detail})".rstrip()
        super().__init__(msg)


class HtmlFetchError(HtmlError):
    """GET 非 200/404 终态（Fetcher 退避重试后仍失败）。"""

    def __init__(self, arxiv_id: str, *, status: int, detail: str = "") -> None:
        """记录 id + 状态码。"""
        self.arxiv_id = arxiv_id
        self.status = status
        self.detail = detail
        msg = f"html fetch failed: {arxiv_id} (status={status} {detail})".rstrip()
        super().__init__(msg)


# ---------------------------------------------------------------- 块模型


@dataclass(slots=True)
class HtmlBlock:
    """DOM 块（``key`` 优先取元素 ``id``，缺失合成 ``b{n}``，撞号加 ``#k``）。"""

    key: str
    context: str
    text: str = ""
    ph: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class HtmlDoc:
    """解析产物：文档序块表 + 全局 ``{token: 原 HTML 片段}`` + 题录。"""

    blocks: list[HtmlBlock]
    ph_map: dict[str, str]
    title: str = ""
    arxiv_id: str = ""


@dataclass(slots=True)
class _InlineCtx:
    """行内抽取共享态（占位符签发、保留字面集与迟发 footnote 队列）。"""

    issuer: PhIssuer
    ph_map: dict[str, str]
    reserved: frozenset[str] = frozenset()
    notes: list[Tag] = field(default_factory=list)
    title_el: Tag | None = None
    slots: list[list[NavigableString]] = field(default_factory=list)

    def tok(self, typ: str, el: Tag) -> str:
        """元素 → 两侧带空格的 token 串（空格靠 squash 归一）。"""
        self.slots.append([])
        return " " + self.issuer.new(typ, str(el), self.ph_map, self.reserved) + " "


# ---------------------------------------------------------------- 行内抽取

_SKIP_TAGS: Final = frozenset(
    {
        "script",
        "style",
        "noscript",
        "template",
        "button",
        "dialog",
        "form",
        "select",
        "nav",
        "footer",
        "header",
    }
)
_SKIP_CLASS_PREFIX: Final = (
    "ltx_tag",
    "ltx_title",
    "ltx_pagination",
    "ltx_role_newpage",
    "ltx_note_mark",
    "ltx_TOC",
    "ltx_tocentry",
    "ltx_toclist",
)
#: 块级元素自成块不内联，防嵌套重复入账。
_SKIP_BLOCK_CLS: Final = frozenset(
    {
        "ltx_para",
        "ltx_caption",
        "ltx_bibitem",
        "ltx_figure",
        "ltx_table",
        "ltx_float",
        "ltx_listing",
        "ltx_authors",
        "ltx_dates",
        "ltx_classification",
        "ltx_abstract",
    }
)
#: 行间数学容器 class 前缀（ltx_equation/ltx_equationgroup/ltx_eqn_*）
_EQN_PREFIX: Final = ("ltx_equation", "ltx_eqn")
_MEDIA_TAGS: Final = frozenset(
    {"img", "object", "svg", "video", "audio", "iframe", "embed", "source", "picture"}
)
_NON_TEXT: Final = (Comment, Declaration, Doctype, ProcessingInstruction)


def _classes(el: Tag) -> set[str]:
    return set(el.get("class") or [])


def _attr_str(el: Tag, name: str) -> str:
    """将单值属性收窄为 ``str``（过滤 bs4 多值属性列表）。"""
    v = el.get(name)
    return v if isinstance(v, str) else ""


def _has_prefix(cls: set[str], prefixes: tuple[str, ...]) -> bool:
    return any(c.startswith(prefixes) for c in cls)


def _inline_text(el: Tag, ctx: _InlineCtx) -> str:
    """迭代抽取元素内联文本（避免深层嵌套触发 RecursionError 逃逸 ``HtmlError``）。"""
    ctx.slots = [[]]
    parts: list[str] = []
    stack: list[Iterator[PageElement]] = [iter(el.children)]
    while stack:
        node = next(stack[-1], None)
        if node is None:
            stack.pop()
            continue
        child = _inline_node(node, ctx, parts)
        if child is not None:
            stack.append(iter(child.children))
    return " ".join("".join(parts).split())


def _inline_node(  # noqa: C901, PLR0911, PLR0912 -- 行内节点分派表即 DOM 契约
    node: PageElement, ctx: _InlineCtx, parts: list[str]
) -> Tag | None:
    """单节点分派；透明内联容器返回自身由显式栈下钻。"""
    if isinstance(node, NavigableString):
        if not isinstance(node, _NON_TEXT):
            parts.append(str(node))
            if node.strip():
                ctx.slots[-1].append(node)
        return None
    if not isinstance(node, Tag):
        return None
    name = node.name or ""
    cls = _classes(node)
    if node is ctx.title_el:
        return None  # title 块已独立产出，避免双计
    if (
        name in _SKIP_TAGS
        or _has_prefix(cls, _SKIP_CLASS_PREFIX)
        or cls & _SKIP_BLOCK_CLS
    ):
        return None
    if name in {"code", "pre", "kbd", "samp"}:
        parts.append(ctx.tok("CMD", node))
        return None
    if name == "math" or _has_prefix(cls, _EQN_PREFIX):
        parts.append(ctx.tok("MATH", node))
        return None
    if "ltx_cite" in cls:
        parts.append(ctx.tok("CITE", node))
        return None
    if "ltx_note" in cls:
        parts.append(ctx.tok("NOTE", node))
        ctx.notes.append(node)
        return None
    if "ltx_ERROR" in cls:
        parts.append(ctx.tok("CMD", node))
        return None
    if "ltx_tabular" in cls:
        parts.append(ctx.tok("TABLE", node))
        return None
    if name in _MEDIA_TAGS or "ltx_graphics" in cls or "ltx_transformed_outer" in cls:
        parts.append(ctx.tok("GRAPHICS", node))
        return None
    if name == "a":
        href = _attr_str(node, "href")
        if "ltx_url" in cls:
            parts.append(ctx.tok("URL", node))
            return None
        if href.startswith("#"):
            parts.append(ctx.tok("REF", node))
            return None
    if name in {"ul", "ol"}:
        return None
    if name == "br":
        parts.append(" ")
        return None
    return node


# ---------------------------------------------------------------- 块分派

_H_TAGS: Final = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_FIGURE_CLS: Final = frozenset({"ltx_figure", "ltx_table", "ltx_float"})
#: support 祖先——内部只挖 caption/title（latex 保护容器语义：体内不产散文块）
_SUPPORT_ANCESTOR: Final = frozenset(
    {
        "ltx_figure",
        "ltx_table",
        "ltx_float",
        "ltx_listing",
        "ltx_authors",
        "ltx_dates",
        "ltx_bibitem",
        "ltx_pagination",
        "ltx_TOC",
    }
)
_TITLE_SUFFIX_RX: Final = re.compile(r"ltx_title_(\w+)")
#: pre-2000 题录容器——老转换器把 \title 渲成容器内放大字体的 span
_TITLEBOX_CLS: Final = frozenset({"ltx_titlepage", "ltx_logical-block"})
_FONT_PCT_RX: Final = re.compile(r"font-size:\s*(\d+(?:\.\d+)?)\s*%")
#: 容器内放大字体阈值（%）——题面 120%/144%，摘要等缩小体 90% 不入选
_TITLE_FONT_PCT: Final = 100.0
#: ``ltx_title_*`` 后缀 → latex 风 context（normalize_kind 直接消费）
_TITLE_CTX: Final = {
    "document": "title",
    "abstract": "section",
    "bibliography": "section",
    "classification": "section",
    "appendix": "section",
    "section": "section",
    "subsection": "subsection",
    "subsubsection": "subsubsection",
    "paragraph": "paragraph",
    "subparagraph": "subparagraph",
    "chapter": "chapter",
    "part": "part",
    "theorem": "paragraph",
    "proof": "paragraph",
}
#: 产 chunk 的 context 白名单（support context 不在列）
TRANSLATE_CTX: Final = frozenset(
    {
        "para",
        "item",
        "section",
        "subsection",
        "subsubsection",
        "paragraph",
        "subparagraph",
        "chapter",
        "part",
        "title",
        "abstract",
        "caption",
        "keywords",
        "footnote",
    }
)


def _block_kind(el: Tag) -> str:  # noqa: C901, PLR0911 -- 块类分派表，每条 return 一类 DOM 契约
    """元素 → 块类名（"" = 非块，透明容器其子孙自会被枚举到）。"""
    name = el.name or ""
    cls = _classes(el)
    if name == "div" and "ltx_para" in cls:
        return "para"
    if name == "p" and "ltx_p" in cls:
        return "p"  # 裸 p（abstract/theorem 内非 ltx_para 包裹者）
    if name in _H_TAGS and "ltx_title" in cls:
        return "title"
    if name == "figcaption" and "ltx_caption" in cls:
        return "caption"
    if name == "li" and "ltx_bibitem" in cls:
        return "bibitem"
    if name == "figure" and cls & _FIGURE_CLS:
        return "figure"
    if name == "div" and "ltx_listing" in cls:
        return "listing"
    if name == "div" and "ltx_authors" in cls:
        return "authors"
    if name == "div" and "ltx_dates" in cls:
        return "dates"
    if name == "div" and "ltx_classification" in cls:
        return "keywords"
    if name == "table" and _has_prefix(cls, _EQN_PREFIX):
        return "equation"
    return ""


def _inside_support(el: Tag) -> bool:
    """任一祖先命中 support 容器——latex 保护 env 语义（体不产块）。"""
    return any(
        isinstance(p, Tag) and _classes(p) & _SUPPORT_ANCESTOR for p in el.parents
    )


def _title_ctx(cls: set[str]) -> str:
    for c in cls:
        m = _TITLE_SUFFIX_RX.fullmatch(c)
        if m:
            return _TITLE_CTX.get(m.group(1), "section")
    return "section"


def _block_ph(text: str, ph_map: dict[str, str]) -> dict[str, str]:
    """块文本内出现的 token → 片段（``chunk_to_in`` 同口径裁剪）。"""
    return {t: ph_map[t] for t in PH_RX.findall(text) if t in ph_map}


def _fallback_title(art: Tag) -> Tag | None:
    r"""无 ``h1.ltx_title_document`` 时回退取题录容器内首个 ``font-size > 100%`` 元素。"""
    if art.find("h1", class_="ltx_title_document") is not None:
        return None
    for box in art.find_all("div"):
        if not _classes(box) & _TITLEBOX_CLS:
            continue
        for el in (d for d in box.descendants if isinstance(d, Tag)):
            m = _FONT_PCT_RX.search(_attr_str(el, "style"))
            if m and float(m.group(1)) > _TITLE_FONT_PCT:
                return el
    return None


def _enumerate_blocks(  # noqa: C901, PLR0915 -- 块分派与 footnote 排队单源枚举
    art: Tag, ctx: _InlineCtx
) -> Iterator[tuple[Tag, str, str, str, dict[str, str]]]:
    """按文档序产出 ``(el, key, context, text, ph)``（``parse_arxiv_html`` 与 ``marked_html`` 单源）。"""
    seen: set[str] = set()
    synth = 0
    ctx.title_el = _fallback_title(art)

    def key_of(el: Tag) -> str:
        nonlocal synth
        base = _attr_str(el, "id")
        if not base:
            synth += 1
            base = f"b{synth}"
        if base in seen:
            k = 2
            while f"{base}#{k}" in seen:
                k += 1
            base = f"{base}#{k}"
        seen.add(base)
        return base

    def drain_notes() -> Iterator[tuple[Tag, str, str, str, dict[str, str]]]:
        # 抽取期排队的 footnote：紧跟宿主块，note 体自身可再产 token/note
        while ctx.notes:
            note = ctx.notes.pop(0)
            content = note.find(class_="ltx_note_content") or note
            text = _inline_text(content, ctx)
            yield note, key_of(note), "footnote", text, _block_ph(text, ctx.ph_map)

    for el in (d for d in art.descendants if isinstance(d, Tag)):
        if el is ctx.title_el:
            # pre-2000 兜底题元——元素本身非块类，在自身文档序位产 title 块
            text = _inline_text(el, ctx)
            yield el, key_of(el), "title", text, _block_ph(text, ctx.ph_map)
            yield from drain_notes()
            continue
        kind = _block_kind(el)
        if not kind:
            continue
        if _inside_support(el):
            if kind not in {"caption", "title"}:
                continue  # 保护容器内只挖 caption/title
        elif kind in {"p", "equation"} and el.find_parent(class_="ltx_para"):
            continue  # ltx_para 抽取已覆盖（p 直子 / 行间公式 token）
        context = kind
        text = ""
        if kind == "para":
            text = _inline_text(el, ctx)
        elif kind == "p":
            context = "abstract" if el.find_parent(class_="ltx_abstract") else "para"
            text = _inline_text(el, ctx)
        elif kind == "title":
            context = _title_ctx(_classes(el))
            text = _inline_text(el, ctx)
        elif kind == "caption":
            context = "caption"
            text = _inline_text(el, ctx)
        elif kind == "keywords":
            context = "keywords"
            text = _inline_text(el, ctx)
        yield el, key_of(el), context, text, _block_ph(text, ctx.ph_map)
        yield from drain_notes()


def _article_ctx(html: str, arxiv_id: str) -> tuple[BeautifulSoup, Tag, _InlineCtx]:
    """解析 ``article.ltx_document`` 并构造 ``_InlineCtx``；缺失抛 ``HtmlNotAvailableError``。"""
    soup = BeautifulSoup(html, "lxml")
    art = soup.find("article", class_="ltx_document")
    if art is None:
        raise HtmlNotAvailableError(
            arxiv_id, status=HTTPStatus.OK, detail="no article.ltx_document"
        )
    ctx = _InlineCtx(PhIssuer(), {}, frozenset(PH_RX.findall(art.get_text())))
    return soup, art, ctx


def parse_arxiv_html(html: str, *, arxiv_id: str = "") -> HtmlDoc:
    """解析 HTML 全文为文档序 ``HtmlDoc``；无 ``article.ltx_document`` 抛 ``HtmlNotAvailableError``。"""
    _soup, art, ctx = _article_ctx(html, arxiv_id)
    blocks = [
        HtmlBlock(key, context, text, ph)
        for _el, key, context, text, ph in _enumerate_blocks(art, ctx)
    ]
    title_el = art.find("h1", class_="ltx_title_document") or ctx.title_el
    title = (
        " ".join(title_el.get_text(" ", strip=True).split())
        if title_el is not None
        else ""
    )
    return HtmlDoc(blocks, ctx.ph_map, title, arxiv_id)


@dataclass(slots=True)
class HtmlTarget:
    """同一 DOM 中按保护对象分隔的文本节点。每段只允许一个非空写入位置。"""

    block: HtmlBlock
    slots: list[list[NavigableString]]

    def project(self, source: str, translation: str) -> str:
        """整块验证后才写入纯文本，返回写入结果或保留原文的原因。"""
        if not self.slots or source != self.block.text:
            return "source_mismatch"
        if not translation.strip() or source == translation:
            return "unchanged"
        expected = list(self.block.ph)
        if PH_RX.findall(source) != expected or PH_RX.findall(translation) != expected:
            return "marker_mismatch"
        edits: list[tuple[NavigableString, str]] = []
        for nodes, part in zip(self.slots, PH_RX.split(translation), strict=True):
            text = part.strip()
            if not nodes and not text:
                continue
            if len(nodes) != 1 or not text:
                return "ambiguous_boundary"
            node = nodes[0]
            if (
                node.decomposed
                or not node.parent
                or node.find_parent(["math", "svg", "pre", "code", "style", "script"])
            ):
                return "protected"
            edits.append((node, str(node).replace(node.strip(), text, 1)))
        for node, value in edits:
            node.replace_with(NavigableString(value))
        return "applied"


def editable_html(
    html: str, *, arxiv_id: str = ""
) -> tuple[BeautifulSoup, dict[str, HtmlTarget]]:
    """一次枚举生成块锚和原节点引用，忽略来源自带的块锚。"""
    soup, art, ctx = _article_ctx(html, arxiv_id)
    for element in soup.find_all(name=True, attrs={"data-chunk": True}):
        del element["data-chunk"]
    targets = {}
    for el, key, context, text, ph in _enumerate_blocks(art, ctx):
        el["data-chunk"] = key
        targets[key] = HtmlTarget(
            HtmlBlock(key, context, text, ph), ctx.slots if text else []
        )
    return soup, targets


def marked_html(html: str, *, arxiv_id: str = "") -> str:
    """为每个块注入 ``data-chunk=key`` 后序列化 HTML。"""
    soup, _targets = editable_html(html, arxiv_id=arxiv_id)
    return str(soup)


# ---------------------------------------------------------------- chunk 出口


def doc_chunks(doc: HtmlDoc, *, id_prefix: str = "") -> list[ChunkIn]:
    """过滤 ``HtmlDoc`` 中可译非空块并构造 ``ChunkIn`` 列表。"""
    out: list[ChunkIn] = []
    for b in doc.blocks:
        if b.context not in TRANSLATE_CTX or not b.text.strip():
            continue
        out.append(
            ChunkIn(
                chunk_id=f"{id_prefix}{b.key}",
                content=b.text,
                kind=normalize_kind(b.context),
                ph_fragments=b.ph or None,
            )
        )
    return out


def reinsert(text: str, ph_map: Mapping[str, str]) -> str:
    """单趟回插 ``[[TYPE_n]]`` 为原始 HTML 片段（不级联展开）。"""
    return PH_RX.sub(lambda m: ph_map.get(m.group(0), m.group(0)), text)


# ---------------------------------------------------------------- 获取


def fetch_html(
    arxiv_id: str, *, version: int | None = None, fetcher: Fetcher | None = None
) -> str:
    """通过 ``Fetcher`` 获取 ``/html/{id}[vN]`` 全文（共用限速、退避与镜像转移）。"""
    base, ver = req_base_ver(arxiv_id, version)
    own = fetcher is None
    f = fetcher or Fetcher()
    try:
        resp = f.get_path(f"/html/{base}{f'v{ver}' if ver else ''}")
    finally:
        if own:
            f.close()
    if resp.status_code == HTTPStatus.NOT_FOUND:
        raise HtmlNotAvailableError(arxiv_id, status=HTTPStatus.NOT_FOUND)
    if resp.status_code != HTTPStatus.OK:
        raise HtmlFetchError(arxiv_id, status=resp.status_code)
    text = resp.text
    if "ltx_document" not in text:
        raise HtmlNotAvailableError(
            arxiv_id, status=HTTPStatus.OK, detail="stub:no_ltx_document"
        )
    return text
