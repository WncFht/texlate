r"""``.bib`` 解析、``@string`` 传递闭包与共享结构化字段合成（``compile/bib/bibtex.py``）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.bib.extract import apply_ids, extract_ref_ids
from texlate.compile.bib.tex import advance_quoted, skip_ws, tex_to_plain
from texlate.core.texscan import match_brace

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_MONTH_MACROS: Final[dict[str, str]] = {
    "jan": "January",
    "feb": "February",
    "mar": "March",
    "apr": "April",
    "may": "May",
    "jun": "June",
    "jul": "July",
    "aug": "August",
    "sep": "September",
    "oct": "October",
    "nov": "November",
    "dec": "December",
}
_BIB_OPEN_RX: Final = re.compile(r"@([A-Za-z]+)\s*[({]")
_YEAR_4_RX: Final = re.compile(r"\b((?:1[5-9]|20)\d{2})\b")
_FIELD_NAME_RX: Final = re.compile(r"([A-Za-z][A-Za-z0-9_.:-]*)\s*=")
_IDENT_RX: Final = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]*")


@dataclass(slots=True)
class RawBibEntry:
    """``.bib`` 单条解析结果（同时保留原文与结构化展开字段）。"""

    key: str
    entry_type: str
    raw: str
    fields: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class ParsedBib:
    """``.bib`` 文件解析产物（首现胜、保序）。"""

    entries: dict[str, RawBibEntry] = field(default_factory=dict)
    entries_ci: dict[str, str] = field(default_factory=dict)
    strings: dict[str, str] = field(default_factory=dict)
    string_vals: dict[str, str] = field(default_factory=dict)


def _scan_bib_delimiter(src: str, open_idx: int) -> int | None:
    open_ch = src[open_idx]
    close_ch = "}" if open_ch == "{" else ")"
    depth, i, n = 1, open_idx + 1, len(src)
    while i < n:
        ch = src[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            i = advance_quoted(src, i)
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _parse_bib_value_expr(body: str, i: int) -> tuple[str, int]:
    n = len(body)
    parts: list[str] = []
    while (i := skip_ws(body, i)) < n and body[i] not in ",})":
        ch = body[i]
        if ch == "{":
            end = match_brace(body, i)
            if end is None:
                parts.append(body[i:])
                return " ".join(parts), n
            parts.append(body[i:end])
            i = end
        elif ch == '"':
            end = advance_quoted(body, i)
            parts.append(body[i:end])
            i = end
        else:
            j = i
            while j < n and body[j] not in "#,})\r\n \t":
                j += 1
            parts.append(body[i:j])
            i = j
        i = skip_ws(body, i)
        if i < n and body[i] == "#":
            parts.append("#")
            i += 1
            continue
        break
    return " ".join(parts), i


def _parse_bib_fields(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    i, n = 0, len(body)
    while (i := skip_ws(body, i)) < n:
        if body[i] == ",":
            i += 1
            continue
        fm = _FIELD_NAME_RX.match(body, i)
        if fm is None:
            comma = body.find(",", i)
            if comma < 0:
                break
            i = comma + 1
            continue
        val_expr, i = _parse_bib_value_expr(body, fm.end())
        fields.setdefault(fm.group(1).lower(), val_expr.strip())
    return fields


def _split_top_hash(expr: str) -> list[str]:
    parts: list[str] = []
    start, i, n, b_depth = 0, 0, len(expr), 0
    while i < n:
        ch = expr[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"' and b_depth == 0:
            i = advance_quoted(expr, i)
            continue
        if ch == "{":
            b_depth += 1
        elif ch == "}":
            b_depth = max(0, b_depth - 1)
        elif ch == "#" and b_depth == 0:
            parts.append(expr[start:i].strip())
            start = i + 1
        i += 1
    parts.append(expr[start:].strip())
    return parts


def expand_bib_value(
    expr: str, string_vals: Mapping[str, str], *, _seen: frozenset[str] = frozenset()
) -> str:
    """展开 BibTeX ``@string`` 宏、内建月份宏与 ``#`` 拼接（防环）。"""
    out: list[str] = []
    for tok in _split_top_hash(expr):
        if not tok:
            continue
        if (tok[0] == "{" and tok[-1] == "}") or (tok[0] == '"' and tok[-1] == '"'):
            out.append(tok[1:-1])
            continue
        low = tok.lower()
        if low in string_vals and low not in _seen:
            out.append(
                expand_bib_value(string_vals[low], string_vals, _seen=_seen | {low})
            )
        elif low in _MONTH_MACROS:
            out.append(_MONTH_MACROS[low])
        else:
            out.append(tok)
    return "".join(out)


def _extract_value_exprs(raw: str) -> tuple[str, ...]:
    s = raw.lstrip()
    m = _BIB_OPEN_RX.match(s)
    if m is None:
        return ()
    open_idx = m.end() - 1
    end = _scan_bib_delimiter(s, open_idx)
    body = s[open_idx + 1 : (end - 1 if end else len(s))]
    if m.group(1).lower() == "string":
        lead = len(body) - len(body.lstrip())
        fm = _FIELD_NAME_RX.match(body, lead)
        if fm is None:
            return ()
        val_expr, _ = _parse_bib_value_expr(body, fm.end())
        return (val_expr,)
    comma = body.find(",")
    return () if comma < 0 else tuple(_parse_bib_fields(body[comma + 1 :]).values())


def parse_bib(src: str) -> ParsedBib:
    """解析 ``.bib`` 源码：感知引号/转义/配对括号、``@string``、``#`` 与 ``%`` 注释。"""
    parsed = ParsedBib()
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch == "%":
            nl = src.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if ch != "@" or (m := _BIB_OPEN_RX.match(src, i)) is None:
            i += 1
            continue
        typ, open_idx = m.group(1).lower(), m.end() - 1
        end = _scan_bib_delimiter(src, open_idx)
        if end is None:
            i = m.end()
            continue
        raw, inner, i = src[i:end], src[open_idx + 1 : end - 1], end
        if typ in ("preamble", "comment"):
            continue
        if typ == "string":
            lead = len(inner) - len(inner.lstrip())
            fm = _FIELD_NAME_RX.match(inner, lead)
            if fm is not None:
                k = fm.group(1).lower()
                val_expr, _ = _parse_bib_value_expr(inner, fm.end())
                parsed.strings[k] = raw
                parsed.string_vals[k] = val_expr.strip()
            continue
        comma = inner.find(",")
        if comma < 0:
            continue
        key = inner[:comma].strip()
        if key and key not in parsed.entries:
            parsed.entries[key] = RawBibEntry(
                key=key,
                entry_type=typ,
                raw=raw,
                fields=_parse_bib_fields(inner[comma + 1 :]),
            )
            parsed.entries_ci.setdefault(key.casefold(), key)
    return parsed


def entry_uses_strings(raw: str, string_names: set[str]) -> set[str]:
    """提取 ``.bib`` 条目中作为值表达式顶层裸 token 引用的 ``@string`` 名集合。"""
    if not string_names:
        return set()
    hits: set[str] = set()
    for expr in _extract_value_exprs(raw):
        for tok in _split_top_hash(expr):
            if not tok or tok[0] in '{"':
                continue
            im = _IDENT_RX.fullmatch(tok.strip())
            if im and (low := im.group(0).lower()) in string_names:
                hits.add(low)
    return hits


def string_closure(raws: Sequence[str], strings: Mapping[str, str]) -> list[str]:
    """计算条目集合依赖的 ``@string`` 传递闭包（保序稳定）。"""
    names = set(strings)
    if not names:
        return []
    needed: set[str] = set()
    stack: list[str] = []
    for raw in raws:
        for tok in entry_uses_strings(raw, names):
            if tok not in needed:
                needed.add(tok)
                stack.append(tok)
    while stack:
        cur = stack.pop()
        for tok in entry_uses_strings(strings[cur], names):
            if tok not in needed:
                needed.add(tok)
                stack.append(tok)
    return [strings[n] for n in sorted(needed) if n in strings]


def _format_author(raw: str) -> str:
    clean = tex_to_plain(raw)
    if not clean or clean.lower() == "others":
        return ""
    if "," not in clean:
        return clean
    segs = [x.strip() for x in clean.split(",") if x.strip()]
    if len(segs) == 2:  # noqa: PLR2004 -- Last, First 两段姓名前置
        return f"{segs[1]} {segs[0]}"
    if len(segs) == 3:  # noqa: PLR2004 -- Last, Suffix, First 三段格式
        return f"{segs[2]} {segs[0]}, {segs[1]}"
    return clean


def _split_authors(raw_author: str) -> list[str]:
    if not raw_author:
        return []
    parts: list[str] = []
    buf: list[str] = []
    depth, i, n = 0, 0, len(raw_author)
    while i < n:
        ch = raw_author[i]
        if ch == "\\":
            buf.append(raw_author[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        if depth == 0 and raw_author[i : i + 5].lower() == " and ":
            parts.append("".join(buf))
            buf.clear()
            i += 5
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [name for p in parts if (name := _format_author(p))]


def extract_struct_meta(
    fields: Mapping[str, str], authors: list[str] | None = None
) -> dict[str, Any]:
    """从展开后的 ``.bib`` 或 ``biblatex`` 字段表统一抽取结构化元数据与标识。"""
    meta: dict[str, Any] = {}
    if title := tex_to_plain(fields.get("title", "")):
        meta["title"] = title
    resolved_authors = (
        authors if authors is not None else _split_authors(fields.get("author", ""))
    )
    if resolved_authors:
        meta["authors"] = resolved_authors
    if ym := _YEAR_4_RX.search(fields.get("year") or fields.get("date") or ""):
        meta["year"] = int(ym.group(1))
    venue = tex_to_plain(
        fields.get("journaltitle")
        or fields.get("journal")
        or fields.get("booktitle")
        or ""
    )
    if venue:
        meta["venue"] = venue
    apply_ids(meta, extract_ref_ids(fields=fields, raw_tex=" ".join(fields.values())))
    return meta


def bib_struct_fields(
    entry: RawBibEntry, string_vals: Mapping[str, str]
) -> dict[str, Any]:
    """展开 ``RawBibEntry`` 并提取结构化元数据字典。"""
    expanded = {k: expand_bib_value(v, string_vals) for k, v in entry.fields.items()}
    return extract_struct_meta(expanded)


def synthesize_entry_text(meta: Mapping[str, Any]) -> str:
    """无 ``.bbl`` 原文时由结构化字段合成可读引用文本。"""
    bits: list[str] = []
    authors = meta.get("authors")
    if isinstance(authors, list) and authors:
        if len(authors) > 6:  # noqa: PLR2004 -- 超 6 位作者时截断为前 5 位 + et al.
            bits.append(f"{', '.join(authors[:5])}, et al.")
        else:
            bits.append(", ".join(authors))
    if meta.get("title"):
        bits.append(str(meta["title"]))
    vy = ", ".join(str(x) for x in (meta.get("venue"), meta.get("year")) if x)
    if vy:
        bits.append(vy)
    if meta.get("arxivId"):
        bits.append(f"arXiv:{meta['arxivId']}")
    elif meta.get("doi"):
        bits.append(f"doi:{meta['doi']}")
    return ". ".join(b.rstrip(".") for b in bits if b.strip()).strip()
