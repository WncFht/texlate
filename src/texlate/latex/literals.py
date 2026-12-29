"""将扫描器保留的程序示例和声明投影到已有的 LaTeX 占位符表。"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import TYPE_CHECKING

from texlate.core.text import technical_payload
from texlate.latex.chars import match_brace, match_bracket, read_cmd_name, ws_skip
from texlate.latex.model import PhType
from texlate.latex.placeholder import PH_RX, PlaceholderIssuer
from texlate.latex.prose import has_prose_words
from texlate.latex.reconstruct import _Expander

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from texlate.latex.model import ScanResult

# 以源文件为坐标，围栏里的空行不能让后半段重新进入翻译。
_FENCE = re.compile(
    r"(?m)^[ \t]*```[\w.+-]*[ \t]*\r?\n(?:(?![ \t]*```|[ \t]*\\(?:begin|end)\{)[^\n]*\n)*[ \t]*```[ \t]*\r?$"
)
_INLINE_FENCE = re.compile(r"```[^`]*```")
# 只在配对定界符内识别程序文本。TeX 的 `word'、``quote'' 和重音不能配成代码。
_INLINE = re.compile(
    r"(?P<code>(?<![\\`])`(?![\s`])(?:\\[^\n]|[^\\`{}\n])+(?<!\s)`(?![\w`]))"
    r"|(?P<typewriter>(?<!\\)\\texttt\{)"
    r"|(?P<record>\\\{[^{}\n]+\\\})"
    r"|(?P<identifier>(?<![\w\\])[a-zA-Z]\w*(?:\\_\w+)+(?:\(\))?)"
    r"|(?P<space>(?<!\\)(?:\\ )+)"
)
_SOFT_WRAP = re.compile(r"(?<=[^\s\\])[ \t]*\r?\n[ \t]*(?=\S)")
# TeX 显式换行分隔的程序清单。只识别等宽声明所在组内的独立技术行。
_MONO = re.compile(r"\{(?:\\[a-zA-Z@]+\s*)*?\\ttfamily\b")
_LINE = re.compile(r"\\\\(?:\[[^\]]*\])?\s*")


def _declarations(raw: str) -> bool:
    r"""仅有控制序列及参数的配置块。真正的模板参数 #1 与转义的正文 \#1 分开。"""
    if not raw.startswith("\\") or not re.search(r"(?<!\\)#[1-9]", raw):
        return False
    pos = 0
    while pos < len(raw):
        if raw[pos] != "\\":
            return False
        _, pos = read_cmd_name(raw, pos)
        pos = ws_skip(raw, pos)
        while pos < len(raw) and raw[pos] in "{[":
            end = (match_brace if raw[pos] == "{" else match_bracket)(raw, pos)
            if end is None:
                return False
            pos = ws_skip(raw, end)
    return True


def _listing(source: str, start: int, end: int) -> bool:
    """无围栏的独立缩进清单要求多行、共同缩进、程序符号且没有叙述信号。"""
    left = source.rfind("\n", 0, start) + 1
    indent = source[left:start]
    if not indent or not indent.isspace() or PH_RX.search(source[start:end]):
        return False
    body = source[left:end]
    lines = body.splitlines()
    return (
        len(lines) > 1
        and all(line.startswith(indent) for line in lines)
        and any(technical_payload(line) for line in lines)
        and not re.search(r"\\[a-zA-Z@]|[$%]", body)
        and not has_prose_words(body)
        and not re.search(r"[a-zA-Z][.!?](?:\s|$)", body)
    )


def _mono_rows(text: str) -> Iterator[tuple[int, int, PhType]]:
    """等宽段按显式换行分区，管道两侧仍属于同一条命令。"""
    for m in _MONO.finditer(text):
        end = match_brace(text, m.start())
        if end is None:
            continue
        breaks = list(_LINE.finditer(text, m.end(), end))
        for i, br in enumerate(breaks):
            a = br.end()
            b = breaks[i + 1].start() if i + 1 < len(breaks) else end - 1
            row = text[a:b]
            if not has_prose_words(row) and any(
                technical_payload(part) for part in row.split("|")
            ):
                yield a, b, PhType.VERB


def _inline_spans(text: str) -> Iterator[tuple[int, int, PhType]]:
    """产出互不重叠的保护区间。普通文本（包括等宽体中的完整句子）仍可译。"""
    pos = 0
    for match in _INLINE.finditer(text):
        start, end = match.span()
        if start < pos:
            continue
        if match["typewriter"]:
            close = match_brace(text, end - 1)
            if not close:
                continue
            body = text[end : close - 1]
            if (
                PH_RX.search(body)
                or not body
                or (
                    " " in body
                    and (
                        has_prose_words(body)
                        or not technical_payload(body.rstrip(".!?"))
                    )
                )
            ):
                continue
            end = close
        if match["record"]:
            body = match[0][2:-2]
            if PH_RX.search(body) or "," not in body or has_prose_words(body):
                continue
        yield start, end, PhType.CMD if match["space"] else PhType.VERB
        pos = end


def _project(raw: str, text: str, issue: Callable[[str, PhType], str]) -> str:
    # 表层文本可能已压平空白。独立围栏从源文件取回缩进。
    blocks = list(_INLINE_FENCE.finditer(raw)) if "```" in text else []
    spans = list(_mono_rows(text))
    spans.extend(_inline_spans(text))
    originals = {}
    if blocks and len(blocks) == len(_INLINE_FENCE.findall(text)):
        for orig, view in zip(blocks, _INLINE_FENCE.finditer(text), strict=True):
            originals[view.span()] = orig[0]
            spans.append((*view.span(), PhType.VERB))
    pos = 0
    parts = []
    for a, b, role in sorted(spans, key=lambda span: (span[0], -span[1])):
        if a < pos:
            continue
        body = originals.get((a, b), text[a:b])
        parts.extend((text[pos:a], issue(body, role)))
        pos = b
    parts.append(text[pos:])
    view = "".join(parts)
    if "%" not in view and "[[COMMENT_" not in view:
        view = _SOFT_WRAP.sub(" ", view)
    return view


def protect_literals(scan: ScanResult) -> None:
    """原文、译文共用同一组区间和签发器。只改变翻译面，保留原文重建路径。"""
    fences = [m.span() for m in _FENCE.finditer(scan.vtex)]
    issuer = PlaceholderIssuer()
    expand = _Expander(scan, {}, glue_latin=False)

    def issue(body: str, role: PhType = PhType.VERB) -> str:
        # dual.json 和段缓存只取直接绑定，不应看到嵌套标记的局部编号。
        if PH_RX.search(body):
            body = expand.expand_body(body)
        return issuer.new(role, body, scan.ph_map, scan.ph_reserved)

    for chunk in scan.chunks:
        a, b = chunk.span.start, chunk.span.end
        raw = scan.vtex[a:b]
        i = bisect_right(fences, (a, len(scan.vtex))) - 1
        if (
            (i >= 0 and b <= fences[i][1])
            or _declarations(raw)
            or (chunk.context == "para" and _listing(scan.vtex, a, b))
        ):
            text = issue(raw)
        else:
            text = _project(raw, chunk.content, issue)
        if text != chunk.content:
            scan.ph_map.setdefault(f"[[CHUNK_{chunk.id}]]", chunk.content)
            chunk.content = text
            chunk.placeholders = PH_RX.findall(text)
