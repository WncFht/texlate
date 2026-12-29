"""送模型前的文本归一化与过滤（EPUB/DOCX 共用）。"""

from __future__ import annotations

import hashlib
import re
import string

from texlate.llm.protocol.placeholders import is_placeholder_only

_INVISIBLE_CHARS_RE = re.compile("[\\u00ad\\u200b\\ufeff]")
#: XML 1.0 非法字符（lxml 序列化会抛错）。
_XML_ILLEGAL_RE = re.compile(
    "[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\ud800-\\udfff\\ufffe\\uffff]"
)


def sanitize_xml_text(text: str) -> str:
    """剥掉 XML 1.0 非法字符（含 NUL——故 marker sentinel 不可用控制字符）。"""
    return _XML_ILLEGAL_RE.sub("", text)


_URL_PATTERN = (
    r"(http[s]?://|www\.)+(?:[a-zA-Z]|[0-9]|[$-_@.&+]|[!*\(\),]|"
    r"(?:%[0-9a-fA-F][0-9a-fA-F]))+"
)
_URL_TAIL_NUM = 80
_URL_TAIL_RE = re.compile(r".*" + _URL_PATTERN + r"$")
_PURE_URL_RE = re.compile(_URL_PATTERN)
_LISTING_RE = re.compile(r"^Listing\s*\d+")
_FIGURE_RE = re.compile(r"^Figure\s*\d+")
_ISBN_RE = re.compile(r"^[Ee]?ISBN\s*\d[\d\s]*$")
#: 长度帽避免误吞 ``Figure 3 shows ...`` 类正文句。
_APPARATUS_MAX = 80


def normalize_text(raw: str) -> str:
    """送模型文本的归一化：剥 XML 非法字符 + 零宽字符 + 折叠全部空白 run。"""
    return " ".join(_INVISIBLE_CHARS_RE.sub("", sanitize_xml_text(raw)).split())


def is_special_text(text: str) -> bool:
    """纯数字/纯空白/纯标点/URL 开头——bbm ``_is_special_text`` 同口径。"""
    return (
        text.isdigit()
        or text.isspace()
        or bool(_PURE_URL_RE.match(text.strip()))
        or all(char in string.punctuation for char in text)
    )


def is_apparatus_text(text: str) -> bool:
    """判断是否为纯 apparatus 文本（``Figure N``/``Listing N``/``Source:``/ISBN/纯数字）。"""
    stripped = text.strip()
    return any(
        [
            bool(_URL_TAIL_RE.match(stripped)) and len(stripped) < _URL_TAIL_NUM,
            stripped.startswith("Source: "),
            bool(_LISTING_RE.match(stripped)) and len(stripped) < _APPARATUS_MAX,
            bool(_FIGURE_RE.match(stripped)) and len(stripped) < _APPARATUS_MAX,
            all(c.isdigit() or c.isspace() for c in stripped) and bool(stripped),
            bool(_ISBN_RE.match(stripped)),
        ]
    )


def is_unit_text(text: str) -> bool:
    """判断归一化文本是否可作为翻译单元。"""
    return bool(text) and not (
        is_special_text(text) or is_apparatus_text(text) or is_placeholder_only(text)
    )


def job_digest(text: str) -> str:
    """返回 ``job_id`` 内容锚 ``sha256(text)[:16]``。"""
    return hashlib.sha256(text.encode()).hexdigest()[:16]
