"""展示数学 ``PhMeta`` 与内锚位置单源计算（供 ``segmenter`` 与 ``reconstruct`` 共享）。"""

from __future__ import annotations

import re
from typing import Final

from texlate.core.texscan import mask_tex
from texlate.latex.chars import is_escaped_bs, match_brace, match_bracket
from texlate.latex.model import PhMeta
from texlate.latex.tables import REGISTRY, EnvFlags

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


def _after_dmath_opener(s: str, pos: int, masked: str | None = None) -> int | None:
    n = len(s)
    if s.startswith(r"\[", pos):
        return pos + 2
    if s.startswith("$$", pos):
        after = pos + 2
        hay = mask_tex(s[after:]) if masked is None else masked[after:]
        return None if _HALIGN_RX.search(hay) is not None else after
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


def dmath_inner_mark_pos(body: str, *, masked: str | None = None) -> int:
    r"""计算标准展示公式体内注入 ``\TlxDM{mid}`` 的安全偏移；不安全返回 ``-1``。"""
    after_open = _after_dmath_opener(body, _skip_ws_comments(body, 0), masked=masked)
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
    ) and n >= 4:  # noqa: PLR2004 -- 开闭定界符各占 2 字符（\[..\] 或 $$..$$）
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
        inner_start=dmath_inner_mark_pos(body, masked=masked),
        body_start=body_start,
        close_start=close_start,
        tail_punct=tail_ch if tail_ch in _DMATH_TRAILING_PUNCT else "",
        punct_insert_pos=-1 if tail_ch is None else ins_pos,
    )


__all__ = ["build_dmath_meta", "dmath_inner_mark_pos"]
