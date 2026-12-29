"""EPUB DOM 词法常量（``BLOCK_TAGS`` 为 units 与 insert 单源）。"""

from __future__ import annotations

import re

#: 不含行内 ``dfn``。
BLOCK_TAGS = frozenset(
    [
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "caption",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "html",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    ]
)

NON_CONTENT_TAGS = frozenset(
    ["script", "style", "head", "title", "template", "svg", "math"]
)
RUBY_ANNOTATION_TAGS = frozenset(["rt", "rp", "rtc"])
INVISIBLE_CONTAINERS = frozenset(["script", "style", "template", "head", "title"])
RENDERED_VOID_TAGS = frozenset(
    [
        "img",
        "svg",
        "math",
        "video",
        "audio",
        "canvas",
        "object",
        "iframe",
        "embed",
        "picture",
        "hr",
        "input",
    ]
)
#: 内容模型受限容器，不允许插入同级译文兄弟节点。
SINGLETON_TAGS = frozenset(["figcaption", "caption", "legend", "summary"])
NOTE_EPUB_TYPES = frozenset(
    ["footnote", "endnote", "rearnote", "note", "footnotes", "endnotes"]
)
NOTE_ROLES = frozenset(["doc-footnote", "doc-endnote"])
DEFAULT_EXCLUDE_TAGS: tuple[str, ...] = ("sup", "code")

CSS_DISPLAY_RE = re.compile(r"(?:^|;)\s*display\s*:\s*([\w-]+)", re.IGNORECASE)
