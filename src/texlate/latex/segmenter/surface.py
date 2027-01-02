"""扫描期块表面字面投影（展示数学 ``PhMeta`` 已迁至 ``texlate.latex.dmath``）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from texlate.core.text import technical_payload
from texlate.latex.chars import (
    match_brace,
    match_bracket,
    read_cmd_name,
    ws_skip,
)
from texlate.latex.model import PhType
from texlate.latex.placeholder import PH_RX
from texlate.latex.prose import has_prose_words

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

__all__ = [
    "fence_broken",
    "is_fence_close",
    "is_fence_open",
    "project_chunk_surface",
]

# ---------------------------------------------------------------- 块表面字面投影

_FENCE_OPEN_RX: Final = re.compile(r"(?m)^[ \t]*```[\w.+-]*[ \t]*\r?\n")
_FENCE_CLOSE_RX: Final = re.compile(r"(?m)(?:^|\r?\n)[ \t]*```[ \t]*$")
_FULL_FENCE: Final = re.compile(
    r"(?m)^[ \t]*```[\w.+-]*[ \t]*\r?\n(?:(?![ \t]*```|[ \t]*\\(?:begin|end)\{)[^\n]*\n)*[ \t]*```[ \t]*\r?$"
)
_INLINE_FENCE: Final = re.compile(r"```[^`]*```")
_INLINE: Final = re.compile(
    r"(?P<code>(?<![\\`])`(?![\s`])(?:\\[^\n]|[^\\`{}\n])+(?<!\s)`(?![\w`]))"
    r"|(?P<typewriter>(?<!\\)\\texttt\{)"
    r"|(?P<record>\\\{[^{}\n]+\\\})"
    r"|(?P<identifier>(?<![\w\\])[a-zA-Z]\w*(?:\\_\w+)+(?:\(\))?)"
    r"|(?P<space>(?<!\\)(?:\\ )+)"
)
_SOFT_WRAP: Final = re.compile(r"(?<=[^\s\\])[ \t]*\r?\n[ \t]*(?=\S)")
_MONO: Final = re.compile(r"\{(?:\\[a-zA-Z@]+\s*)*?\\ttfamily\b")
_LINE: Final = re.compile(r"\\\\(?:\[[^\]]*\])?\s*")
_FENCE_ENV_RX: Final = re.compile(r"(?m)^[ \t]*\\(?:begin|end)\{")


def is_fence_open(raw: str) -> bool:
    """判断块首是否为未在同块闭合的围栏代码起始行。"""
    m = _FENCE_OPEN_RX.match(raw)
    return m is not None and _FENCE_CLOSE_RX.search(raw, m.end()) is None


def is_fence_close(raw: str) -> bool:
    """判断块尾是否为围栏代码结束行。"""
    return _FENCE_CLOSE_RX.search(raw) is not None


def fence_broken(raw: str) -> bool:
    r"""围栏块内不得跨越 ``\begin{`` / ``\end{`` 行。"""
    return _FENCE_ENV_RX.search(raw) is not None


def _declarations(raw: str) -> bool:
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


def _listing(prev_prefix: str, raw: str) -> bool:
    left = prev_prefix.rfind("\n") + 1
    indent = prev_prefix[left:]
    if not indent or not indent.isspace() or PH_RX.search(raw):
        return False
    body = indent + raw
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


def _fence_spans(raw: str, text: str) -> dict[tuple[int, int], str]:
    originals: dict[tuple[int, int], str] = {}
    if "```" not in text:
        return originals
    cursor = 0
    for m in _FULL_FENCE.finditer(raw):
        toks = m[0].split()
        if not toks:
            continue
        view_rx = re.compile(r"\s+".join(re.escape(tok) for tok in toks))
        if (vm := view_rx.search(text, cursor)) is not None:
            originals[vm.span()] = m[0]
            cursor = vm.end()
    if not originals:
        blocks = list(_INLINE_FENCE.finditer(raw))
        views = list(_INLINE_FENCE.finditer(text))
        if blocks and len(blocks) == len(views):
            for orig, view in zip(blocks, views, strict=True):
                originals[view.span()] = orig[0]
    return originals


def _project(raw: str, text: str, issue: Callable[[str, PhType], str]) -> str:
    spans = list(_mono_rows(text))
    spans.extend(_inline_spans(text))
    originals = _fence_spans(raw, text)
    spans.extend((*sp, PhType.VERB) for sp in originals)
    pos = 0
    parts: list[str] = []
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


def project_chunk_surface(
    raw: str,
    content: str,
    context: str,
    *,
    issue: Callable[[str, PhType], str],
    prev_prefix: str = "",
) -> str:
    """将单个 chunk 内的程序示例、声明、行内代码、控制空格与普通折行投影至翻译面。"""
    if _declarations(raw) or (context == "para" and _listing(prev_prefix, raw)):
        return issue(raw, PhType.VERB)
    return _project(raw, content, issue)
