"""L0 LaTeX 感知英文分句原语（供 ``xlat`` 与 ``compile.align`` 共享，零跨层依赖）。"""

from __future__ import annotations

import re
from typing import Final

from texlate.core.nets import PH_RX
from texlate.core.text import is_cjk_cp

#: 具备句级标记资格的散文分块类型（跨 xlat / compile / reconstruct 单源）
PROSE_KINDS: Final[frozenset[str]] = frozenset(
    {"para", "abstract", "caption", "env_text"}
)
#: ``tlxs.<id>`` 编码步长：``id = seq * 1000 + group_idx``（``1 <= group_idx <= 999``）。
TLXS_SEQ_STRIDE: Final = 1000
#: 单块句组上限，超上限不打标以免串入相邻分块命名空间。
MAX_SENT_GROUPS: Final = TLXS_SEQ_STRIDE - 1
_SENT_GROUP_LEN: Final = 4

#: 标签类缩写（通常接数字/引用，不切句）
_LABEL_ABBREVS = frozenset(
    {
        "fig",
        "figs",
        "eq",
        "eqs",
        "tab",
        "tabs",
        "sec",
        "secs",
        "app",
        "alg",
        "algs",
        "thm",
        "lem",
        "prop",
        "cor",
        "def",
        "defn",
        "rem",
        "ex",
        "vol",
        "pp",
        "p",
        "ch",
        "ref",
        "refs",
        "lst",
        "st",
        "dr",
        "mr",
        "mrs",
        "ms",
        "prof",
        "jr",
        "sr",
        "vs",
        "cf",
        "approx",
        "resp",
    }
)
#: 仅在后接数字时才视为标签缩写的易歧义普通词
_LABEL_ABBREVS_NUM_ONLY = frozenset({"no", "nos", "line", "lines"})
#: 非编号学术缩写（后续非大写句首时不切句）
_PROSE_ABBREVS = frozenset(
    {
        "e.g",
        "i.e",
        "etc",
        "viz",
        "ca",
        "al",
        "op.cit",
        "loc.cit",
        "w.r.t",
        "s.t",
        "resp",
        "cf",
    }
)

_INLINE_MATH_RX = re.compile(r"\$[^$]*\$|\\\([^)]*\\\)|\\\[[^\]]*\\\]")
#: 行内小标题（如 \textbf{Title.} / {Title.}）
_EN_RUNIN_RX = re.compile(
    r"(?:\\(?:textbf|emph|textit|textsc|underline)\{[^{}\n]{1,120}[.!?]\}|\{[A-Z][^{}\n]{1,80}[.!?]\})"
)
#: 句末闭合括号与引号
_EN_CLOSERS = frozenset(")]}\"'”’")
#: 句末标点后紧接时允许直接切分的占位符前缀或宏（不含 CITE/REF，避免尾注剥离至下句）
_POST_PUNCT_PH_RX = re.compile(r"^\[\[(?:MACRO|CMD|DMATH|MATH)_\d+\]\]")
_POST_PUNCT_CMD_RX = re.compile(r"^\\(?:textbf|emph|textit|textsc|section)")
#: 紧贴句末标点后的尾随引用/交叉引用（归属前句，不切至下句）
_TRAIL_REF_RX = re.compile(
    r"(?:\[\[(?:CITE|REF)_\d+\]\]|\\(?:cite[a-zA-Z*]*|ref|eqref|pageref|autoref|cref|Cref)\{[^{}\n]*\})+"
)
#: 句首引用占位符（空白分隔且其后非闭合括号时作为新句起点）
_SENT_START_REF_RX = re.compile(r"^\[\[(?:CITE|REF)_\d+\]\]")


def _protected_spans(text: str) -> list[tuple[int, int]]:
    """收集 ``[[...]]`` 占位符与行内/行间数学的保护区间（内部禁止切句）。"""
    spans: list[tuple[int, int]] = []
    for rx in (PH_RX, _INLINE_MATH_RX):
        spans.extend((m.start(), m.end()) for m in rx.finditer(text))
    if not spans:
        return spans
    spans.sort()
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _build_protected_mask(text: str) -> bytearray:
    mask = bytearray(len(text))
    for s, e in _protected_spans(text):
        mask[s:e] = b"\x01" * (e - s)
    return mask


def trim_span(text: str, s: int, e: int) -> tuple[int, int] | None:
    """收缩 ``[s, e)`` 首尾空白；结果为空则返回 ``None``。"""
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    return (s, e) if e > s else None


def normalize_sent_groups(
    value: object,
    *,
    en_len: int | None = None,
    zh_len: int | None = None,
    max_groups: int | None = MAX_SENT_GROUPS,
) -> list[list[int]] | None:
    """校验并复制单调的 ``[[en_s, en_e, zh_s, zh_e], ...]`` 整数四元组；非法返回 ``None``。"""
    if (
        not isinstance(value, (list, tuple))
        or not value
        or (max_groups is not None and len(value) > max_groups)
    ):
        return None
    out: list[list[int]] = []
    prev_e = 0
    prev_z = 0
    for g in value:
        if (
            not isinstance(g, (list, tuple))
            or len(g) != _SENT_GROUP_LEN
            or not all(isinstance(x, int) and not isinstance(x, bool) for x in g)
        ):
            return None
        ea, eb, za, zb = g
        if ea < prev_e or eb < ea or za < prev_z or zb < za:
            return None
        if (en_len is not None and eb > en_len) or (zh_len is not None and zb > zh_len):
            return None
        out.append([ea, eb, za, zb])
        prev_e = eb
        prev_z = zb
    return out


_trim_span = trim_span


def _prev_token_before_dot(text: str, dot_pos: int) -> str:
    j = dot_pos - 1
    while j >= 0 and (text[j].isalpha() or text[j] == "."):
        j -= 1
    return text[j + 1 : dot_pos]


def _is_en_abbrev_dot(text: str, dot_pos: int, next_non_ws: str) -> bool:  # noqa: C901, PLR0911 -- 学术缩写/小数/首字母阶梯判定
    """判断英文 ``.`` 是否属于小数、版本号、缩写或首字母缩写。"""
    prev_ch = text[dot_pos - 1] if dot_pos > 0 else ""
    next_ch = text[dot_pos + 1] if dot_pos + 1 < len(text) else ""
    # 小数 / 版本号 / 域名（如 3.14 / v1.2 / github.com）
    if prev_ch.isdigit() and next_ch.isdigit():
        return True
    if prev_ch.isalpha() and next_ch.islower():
        if next_ch in ("g", "e") and text[
            max(0, dot_pos - 1) : dot_pos + 3
        ].lower() in (
            "e.g.",
            "i.e.",
        ):
            return True
        if prev_ch.islower() and not text[dot_pos + 1].isspace():
            return True
    tok = _prev_token_before_dot(text, dot_pos).lower()
    if not tok:
        return False
    if dot_pos + 1 < len(text) and text[dot_pos + 1] == ".":
        return True
    if tok in _LABEL_ABBREVS:
        return True
    if tok in _LABEL_ABBREVS_NUM_ONLY:
        return bool(next_non_ws and next_non_ws.isdigit())
    last_part = tok.rsplit(".", 1)[-1]
    if tok in _PROSE_ABBREVS or (
        last_part == "al"
        and text[max(0, dot_pos - 6) : dot_pos].lower().endswith("et al")
    ):
        if tok in ("e.g", "i.e", "w.r.t", "s.t"):
            return True
        return not (next_non_ws and next_non_ws.isupper())
    return len(tok) == 1 and tok.isupper()


def _starts_sent_cite(tail: str) -> bool:
    """判断空白后的 ``tail`` 是否为句首引用（排除 ``(see e.g. [[CITE_20]]).`` 等闭合尾）。"""
    m = _SENT_START_REF_RX.match(tail)
    if m is None:
        return False
    after = tail[m.end() :].lstrip()
    return bool(after) and after[0] not in ")]}"


def split_en_source(text: str, kind: str = "para") -> list[tuple[int, int]]:  # noqa: C901, PLR0912, PLR0915 -- 英文分句状态机单函数内聚
    """LaTeX 感知英文分句 → 源串内的 ``(start, end)`` 字符区间列表。"""
    trimmed = _trim_span(text, 0, len(text))
    if trimmed is None:
        return []
    if kind in ("section_title", "table_text", "bibitem") or "[[BIB_" in text:
        return [trimmed]

    prot = _build_protected_mask(text)
    spans: list[tuple[int, int]] = []
    start = trimmed[0]
    end_limit = trimmed[1]

    rm = _EN_RUNIN_RX.match(text, start, end_limit)
    if rm is not None:
        spans.append((rm.start(), rm.end()))
        start = rm.end()
        while start < end_limit and text[start].isspace():
            start += 1

    i = start
    while i < end_limit:
        ch = text[i]
        if prot[i] or ch not in ".!?":
            i += 1
            continue
        p_end = i + 1
        while p_end < end_limit and not prot[p_end] and text[p_end] in ".!?":
            p_end += 1
        c_end = p_end
        while c_end < end_limit and not prot[c_end] and text[c_end] in _EN_CLOSERS:
            c_end += 1
        trm = _TRAIL_REF_RX.match(text, c_end, end_limit)
        if trm is not None:
            c_end = trm.end()
            while c_end < end_limit and not prot[c_end] and text[c_end] in _EN_CLOSERS:
                c_end += 1
        ws_end = c_end
        while ws_end < end_limit and text[ws_end].isspace():
            ws_end += 1
        has_ws = ws_end > c_end
        tail = text[ws_end:end_limit]
        next_ch = tail[0] if tail else ""

        if ch == "." and _is_en_abbrev_dot(text, i, next_ch):
            i = c_end
            continue

        do_split = (
            not next_ch
            or (
                has_ws
                and (
                    next_ch.isupper()
                    or is_cjk_cp(ord(next_ch))
                    or next_ch in "\"'“‘("
                    or bool(_POST_PUNCT_PH_RX.match(tail))
                    or bool(_POST_PUNCT_CMD_RX.match(tail))
                    or _starts_sent_cite(tail)
                    or bool(_EN_RUNIN_RX.match(text, ws_end, end_limit))
                )
            )
            or (
                not has_ws
                and (
                    bool(_POST_PUNCT_PH_RX.match(tail))
                    or bool(_POST_PUNCT_CMD_RX.match(tail))
                    or is_cjk_cp(ord(next_ch))
                    or (c_end > p_end and next_ch.isupper())
                )
            )
        )

        if do_split:
            seg = _trim_span(text, start, c_end)
            if seg is not None:
                spans.append(seg)
            start = ws_end
            rm2 = _EN_RUNIN_RX.match(text, start, end_limit)
            if rm2 is not None and rm2.end() < end_limit:
                spans.append((rm2.start(), rm2.end()))
                start = rm2.end()
                while start < end_limit and text[start].isspace():
                    start += 1
                i = start
                continue
            i = start
            continue
        i = c_end

    if start < end_limit:
        seg = _trim_span(text, start, end_limit)
        if seg is not None:
            spans.append(seg)
    return spans or [trimmed]


__all__ = [
    "MAX_SENT_GROUPS",
    "PROSE_KINDS",
    "TLXS_SEQ_STRIDE",
    "_POST_PUNCT_CMD_RX",
    "_POST_PUNCT_PH_RX",
    "_TRAIL_REF_RX",
    "_build_protected_mask",
    "_is_en_abbrev_dot",
    "_trim_span",
    "normalize_sent_groups",
    "split_en_source",
    "trim_span",
]
