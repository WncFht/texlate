"""对比译文新引入的网址和文本域裸下划线，供校验和缓存否决共用。"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from texlate.core.texscan import mask_comments
from texlate.latex.chars import match_brace
from texlate.latex.reconstruct.fix import _mask_tex_and_math
from texlate.xlat.placeholders import ANY_PH_RX
from texlate.xlat.validate.report import Issue, Severity

if TYPE_CHECKING:
    from texlate.xlat.validate.lex import _Ctx

_URL = re.compile(
    r"(?:https?://|ftp://|www\.)(?:[a-z0-9_~:/?#@!$&'()*+,;=.%-]|\\[_%&#])+",
    re.IGNORECASE | re.ASCII,
)
# 先消费转义符对，避免把换行命令后的下划线也当作转义。
_TEXT_TOKEN = re.compile(
    r"(\\(?:ensuremath|detokenize|url|nolinkurl|path|href)\s*\{)|\\.|_"
)


def _urls(text: str) -> Counter[str]:
    """只比较链接本身，忽略相邻的句末标点和 Markdown 闭括号。"""
    return Counter(m[0].rstrip(".,:;!?)'") for m in _URL.finditer(mask_comments(text)))


def _bare_count(text: str) -> int:
    """忽略占位符、数学、逐字环境、转义和允许字面下划线的参数。"""
    text = ANY_PH_RX.sub(" ", text)
    if "_" not in text:
        return 0
    masked = _mask_tex_and_math(text)
    count = end = 0
    for m in _TEXT_TOKEN.finditer(masked):
        if m.start() < end:
            continue
        if m[0] == "_":
            count += 1
        elif m[1]:
            end = match_brace(masked, m.end() - 1) or m.end()
    return count


def unsafe_literal(src: str, zh: str) -> str:
    """只拒绝新增内容，不把模型生成的链接回显给纠错提示或日志。"""
    if _URL.search(zh) and _urls(zh) - _urls(src):
        return "译文新增网址，请删除原文没有的链接并原样保留占位符。"
    if "_" in zh and _bare_count(zh) > _bare_count(src):
        return r"译文新增文本域裸下划线，请保留原文的转义写法 \_。"
    return ""


def _check_unsafe_literal(ctx: _Ctx) -> None:
    if reason := unsafe_literal(ctx.src, ctx.zh):
        ctx.issues.append(Issue("unsafe_literal", Severity.ERROR, reason))
