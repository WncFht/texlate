"""Hy-MT3 的单段翻译协议。模型只接收 user 消息，临时标记只在单次请求内有效。"""

from __future__ import annotations

import re
from collections import Counter

from texlate.llm.protocol.placeholders import ANY_PH_RX

_MODEL = re.compile(r"hy[-_]?mt3(?:[-_.:].+)?", re.IGNORECASE)
_TEX = re.compile(
    ANY_PH_RX.pattern
    + r"|\\texttt\{[^{}\s]{1,90}\}|\\textsuperscript\{\\textdagger\}"
    + r"|\\(?:[%&#_$ {}]|[a-zA-Z@]+\{?)|[{}%#$&_^~]"
)
# 重试时给每个标记单独编号，行首缩进随换行一起恢复。
_RETRY_TAG = re.compile(r"\[\[(?:SL|PL)\]\][ \t]*|" + ANY_PH_RX.pattern)
_TAG = re.compile(r"\[\[TEX_\d+\]\]")


def is_hymt(model: str) -> bool:
    """识别渠道发送的模型名，允许厂商前缀和量化版本后缀。"""
    return bool(_MODEL.fullmatch(model.rsplit("/", 1)[-1]))


def encode(source: str, target: str, *, retry: bool) -> tuple[str, dict[str, str]]:
    """首轮保护短代码、裸命令与特殊字符，失败后用原文再译一次。"""
    lang = {
        "Chinese": "简体中文",
        "Traditional Chinese": "繁体中文",
        "English": "英语",
    }.get(target, target)
    table: dict[str, str] = {}
    reserved = set(_TAG.findall(source))
    index = 0

    def protect(match: re.Match[str]) -> str:
        nonlocal index
        if not retry and match[0].startswith("[["):
            return match[0]
        index += 1
        while (key := f"[[TEX_{index}]]") in reserved:
            index += 1
        table[key] = match[0]
        return key

    if retry:
        body = _RETRY_TAG.sub(protect, source)
        return (
            f"将下面的学术论文片段准确翻译为{lang}，完整保留所有 LaTeX 命令、花括号和 [[TYPE_数字]] 占位符。只输出译文，不要解释。\n\n{body}",
            table,
        )
    body = _TEX.sub(protect, source)
    return (
        f"请将以下学术论文准确翻译为{lang}。你必须在译文中原样保留所有双中括号标记，绝对不可遗漏、转义或翻译标记，并注意标记的位置。只输出译文。\n\n{body}",
        table,
    )


def decode(text: str, table: dict[str, str]) -> str | None:
    """每个临时标记必须恰好出现一次。其余标记留给常规校验。"""
    seen = Counter(tag for tag in _TAG.findall(text) if tag in table)
    if seen != Counter(table.keys()):
        return None
    return _TAG.sub(lambda m: table.get(m[0], m[0]), text)
