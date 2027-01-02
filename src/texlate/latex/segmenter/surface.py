"""扫描期块表面字面投影与展示数学 ``PhMeta`` 单源计算。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from texlate.core.texscan import mask_tex
from texlate.core.text import technical_payload
from texlate.latex.chars import (
    is_escaped_bs,
    match_brace,
    match_bracket,
    read_cmd_name,
    ws_skip,
)
from texlate.latex.model import PhMeta, PhType
from texlate.latex.placeholder import PH_RX
from texlate.latex.prose import has_prose_words
from texlate.latex.tables import REGISTRY, EnvFlags

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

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


# ---------------------------------------------------------------- 展示数学 PhMeta 单源

_DMATH_ENV_OPEN_RX: Final = re.compile(
    r"\\begin\s*\{(?P<env>"
    + "|".join(
        re.escape(e)
        for e in sorted(
            REGISTRY.envs_with(EnvFlags.INNER_DMATH_MARK), key=len, reverse=True
        )
    )
    + r")\}"
)
_ANY_ENV_OPEN_RX: Final = re.compile(r"\\begin\s*\{(?P<env>[^{}\s]+)\}")
_HALIGN_RX: Final = re.compile(r"\\halign(?![a-zA-Z@])")
_LABEL_RX: Final = re.compile(r"\\label(?![a-zA-Z@])")
_DMATH_UNSAFE_HEAD_RX: Final = re.compile(
    r"(?:&|\\\\|\\\]|\$\$"
    r"|\\(?:cr|noalign|omit|multicolumn|hline|(?:short)?intertext|end)(?![a-zA-Z@]))"
)
_DMATH_TRAILING_PUNCT: Final = frozenset({",", ".", ";", ":"})
_DMATH_INNER_ENV_ALL_RX: Final = re.compile(
    r"\\end\{(?P<inner>aligned|split|gathered|alignedat|cases|dcases|rcases)\}$"
)
_DMATH_INNER_ENV_FOLD_NAMES: Final = frozenset(
    {"aligned", "split", "gathered", "alignedat"}
)
_DMATH_TRIVIAL_CS_RX: Final = re.compile(
    r"\\(?:nonumber|notag|quad|qquad|hfill)(?![a-zA-Z@])$"
)
_DMATH_BRACED_SKIP_RX: Final = re.compile(
    r"\\(?:label|tag|hspace|[hv]?phantom)\*?[ \t]*$"
)
_DMATH_TEXT_WRAP_RX: Final = re.compile(r"\\(?:text|mbox|textrm|mathrm)[ \t]*$")
_DMATH_RIGHT_NULL_RX: Final = re.compile(r"\\right[ \t]*\.$")
_DMATH_SHORT_TAILS: Final[tuple[tuple[str, int], ...]] = (
    (r"\\*", 3),
    (r"\\", 2),
    (r"\,", 2),
    (r"\;", 2),
    (r"\:", 2),
    (r"\!", 2),
)


def _skip_ws_comments(s: str, pos: int) -> int:
    n = len(s)
    while pos < n:
        ch = s[pos]
        if ch in " \t\r\n":
            pos += 1
        elif ch == "%" and not is_escaped_bs(s, pos):
            nl = s.find("\n", pos + 1)
            pos = n if nl < 0 else nl + 1
        else:
            break
    return pos


def _after_dmath_opener(s: str, pos: int) -> int | None:
    n = len(s)
    if s.startswith(r"\[", pos):
        return pos + 2
    if s.startswith("$$", pos):
        after = pos + 2
        return None if _HALIGN_RX.search(mask_tex(s[after:])) is not None else after
    m = _DMATH_ENV_OPEN_RX.match(s, pos)
    if m is None:
        return None
    env = m.group("env").rstrip("*")
    cur = _skip_ws_comments(s, m.end())
    if cur < n and s[cur] == "[":
        end_opt = match_bracket(s, cur, verbatim=True)
        if end_opt is None:
            return None
        cur = _skip_ws_comments(s, end_opt)
    if env == "alignat":
        return match_brace(s, cur, verbatim=True) if cur < n and s[cur] == "{" else None
    return cur


def _skip_leading_labels(s: str, pos: int) -> int:
    n = len(s)
    while True:
        pos = _skip_ws_comments(s, pos)
        lm = _LABEL_RX.match(s, pos)
        if lm is None:
            return pos
        lb = _skip_ws_comments(s, lm.end())
        if lb >= n or s[lb] != "{":
            return pos
        end_lb = match_brace(s, lb, verbatim=True)
        if end_lb is None:
            return pos
        pos = end_lb


def dmath_inner_mark_pos(body: str) -> int:
    r"""计算标准展示公式体内注入 ``\TlxDM{mid}`` 的安全偏移；不安全返回 ``-1``。"""
    after_open = _after_dmath_opener(body, _skip_ws_comments(body, 0))
    if after_open is None:
        return -1
    pos = _skip_leading_labels(body, after_open)
    if pos >= len(body) or _DMATH_UNSAFE_HEAD_RX.match(body, pos) is not None:
        return -1
    return pos


def _find_matching_open(
    masked: str, body_start: int, close_pos: int, open_ch: str, close_ch: str
) -> int | None:
    depth = 1
    j = close_pos - 1
    while j >= body_start:
        ch = masked[j]
        if ch in (open_ch, close_ch) and not is_escaped_bs(masked, j):
            if ch == close_ch:
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return j
        j -= 1
    return None


def _skip_dmath_linebreak_opt(masked: str, body_start: int, pos: int) -> int | None:
    lb = _find_matching_open(masked, body_start, pos - 1, "[", "]")
    if lb is None:
        return None
    before_lb = lb
    while before_lb > body_start and masked[before_lb - 1] in " \t":
        before_lb -= 1
    for tok, width in ((r"\\*", 3), (r"\\", 2)):
        start = before_lb - width
        if (
            start >= body_start
            and masked[start:before_lb] == tok
            and not is_escaped_bs(masked, start)
        ):
            return start
    return None


def _skip_dmath_braced_skip(masked: str, body_start: int, pos: int) -> int | None:
    lb = _find_matching_open(masked, body_start, pos - 1, "{", "}")
    if lb is None:
        return None
    if (m := _DMATH_BRACED_SKIP_RX.search(masked, body_start, lb)) is not None:
        start = m.start()
        if not is_escaped_bs(masked, start):
            return start
    return None


def _skip_dmath_tail_atom(
    masked: str, body_start: int, pos: int
) -> tuple[int | None, bool]:
    if (m := _DMATH_INNER_ENV_ALL_RX.search(masked, body_start, pos)) is not None:
        return m.start(), m.group("inner") in _DMATH_INNER_ENV_FOLD_NAMES
    if (m := _DMATH_TRIVIAL_CS_RX.search(masked, body_start, pos)) is not None:
        start = m.start()
        if not is_escaped_bs(masked, start):
            return start, True
    for tok, width in _DMATH_SHORT_TAILS:
        start = pos - width
        if (
            start >= body_start
            and masked[start:pos] == tok
            and not is_escaped_bs(masked, start)
        ):
            return start, True
    last_ch = masked[pos - 1]
    if last_ch == "~" and not is_escaped_bs(masked, pos - 1):
        return pos - 1, True
    if last_ch in ("]", "}") and not is_escaped_bs(masked, pos - 1):
        nxt = (
            _skip_dmath_linebreak_opt(masked, body_start, pos)
            if last_ch == "]"
            else _skip_dmath_braced_skip(masked, body_start, pos)
        )
        if nxt is not None:
            return nxt, True
    return None, False


def _unwrap_dmath_text_tail(
    s: str, masked: str, body_start: int, pos: int
) -> tuple[str, int | None]:
    lb = (
        _find_matching_open(masked, body_start, pos - 1, "{", "}")
        if masked[pos - 1] == "}" and not is_escaped_bs(masked, pos - 1)
        else None
    )
    m = _DMATH_TEXT_WRAP_RX.search(masked, body_start, lb) if lb is not None else None
    start = m.start() if m is not None else -1
    if lb is None or start < 0 or is_escaped_bs(masked, start):
        return "none", None
    inner = masked[lb + 1 : pos - 1].strip()
    if not inner or inner in (r"\,", r"\:", r"\;", r"\!"):
        return "skip", start
    eff_ch = inner[-1]
    if is_escaped_bs(inner, len(inner) - 1) or eff_ch == "\\":
        return "none", None
    if s[lb + 1 : pos - 1].strip()[-1:] == eff_ch:
        return "hit", ord(eff_ch)
    return "none", None


def _rstrip_ws_ctrl_space(masked: str, body_start: int, pos: int) -> int:
    while pos > body_start:
        skipped_ws = False
        while pos > body_start and masked[pos - 1] in " \t\r\n":
            pos -= 1
            skipped_ws = True
        if (
            skipped_ws
            and pos > body_start
            and masked[pos - 1] == "\\"
            and not is_escaped_bs(masked, pos - 1)
        ):
            pos -= 1
            continue
        break
    return pos


def _scan_single_dmath_tail(
    s: str, masked: str, body_start: int, close_start: int
) -> tuple[str | None, int]:
    pos = close_start
    insert_pos: int | None = None
    while pos > body_start:
        pos = _rstrip_ws_ctrl_space(masked, body_start, pos)
        if pos <= body_start:
            break
        nxt, upd_ins = _skip_dmath_tail_atom(masked, body_start, pos)
        if nxt is not None:
            if not upd_ins and insert_pos is None:
                insert_pos = pos
            pos = nxt
            continue
        kind, val = _unwrap_dmath_text_tail(s, masked, body_start, pos)
        if kind == "skip" and val is not None:
            pos = val
            continue
        if kind == "hit" and val is not None:
            return chr(val), (insert_pos if insert_pos is not None else pos)
        if (
            m := _DMATH_RIGHT_NULL_RX.search(masked, body_start, pos)
        ) is not None and not is_escaped_bs(masked, m.start()):
            return ")", (insert_pos if insert_pos is not None else pos)
        eff_idx = pos - 1
        if masked[eff_idx] != s[eff_idx] or (
            masked[eff_idx] == "\\" and not is_escaped_bs(masked, eff_idx)
        ):
            return None, body_start
        return s[eff_idx], (insert_pos if insert_pos is not None else pos)
    return None, body_start


def build_dmath_meta(body: str) -> PhMeta:
    """为单枚已闭合 ``[[DMATH_n]]`` 占位符体一次性计算 ``PhMeta``。"""
    n = len(body)
    if (
        (body.startswith(r"\[") and body.endswith(r"\]"))
        or (body.startswith("$$") and body.endswith("$$"))
    ) and n >= 4:  # noqa: PLR2004
        body_start, close_start = 2, n - 2
    elif (m := _ANY_ENV_OPEN_RX.match(body)) is not None:
        env = m.group("env")
        end_tag = f"\\end{{{env}}}"
        body_start = m.end()
        close_start = body.rfind(end_tag)
        if env.rstrip("*") == "subequations":
            return PhMeta(
                inner_start=-1,
                body_start=body_start,
                close_start=max(body_start, close_start),
                tail_punct="",
                punct_insert_pos=-1,
                is_subequations=True,
            )
        if close_start < body_start:
            return PhMeta(
                inner_start=-1,
                body_start=body_start,
                close_start=n,
                tail_punct="",
                punct_insert_pos=-1,
            )
    else:
        return PhMeta(
            inner_start=-1,
            body_start=0,
            close_start=n,
            tail_punct="",
            punct_insert_pos=-1,
        )
    masked = mask_tex(body)
    tail_ch, ins_pos = _scan_single_dmath_tail(body, masked, body_start, close_start)
    return PhMeta(
        inner_start=dmath_inner_mark_pos(body),
        body_start=body_start,
        close_start=close_start,
        tail_punct=tail_ch if tail_ch in _DMATH_TRAILING_PUNCT else "",
        punct_insert_pos=-1 if tail_ch is None else ins_pos,
    )
