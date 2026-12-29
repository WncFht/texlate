r"""``\documentclass`` 与 ``\begin{document}`` 注入缝定位及拼接原语。"""

from __future__ import annotations

import re

from texlate.compile.contracts import group_end, visible_tex
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DEAD_ENVS,
    DOCCLASS_RX,
    VERBATIM_ENVS,
    iter_depth,
    iter_depth0,
)

# 遮盖视图会抹平逐字 opener，行尾探测须查原文
_ENV_OPEN_RE = re.compile(
    r"\\begin\s*\{(?:"
    + "|".join(re.escape(e) for e in sorted(VERBATIM_ENVS | DEAD_ENVS))
    + r")\}"
)
_DOCCLASS_SCAN_LIMIT = 4000


def _docclass_close(vis: str, start: int) -> int:  # noqa: C901 -- 遮盖视图词法扫描状态机
    j, n = start, len(vis)
    db = dc = 0
    seen_brace = False
    while j < n:
        c = vis[j]
        if not seen_brace and db == 0 and c not in "[{ \t\n\r":
            return start
        if c == "\\":
            j += 2
            continue
        if c == "[":
            db += 1
        elif c == "]":
            db -= 1
        elif c == "{":
            dc += 1
            seen_brace = True
        elif c == "}":
            dc -= 1
            if seen_brace and dc == 0 and db <= 0:
                # 兼容畸形 {cls}[opts] 序，只吞 '[' 尾随组
                arg = _trailing_arg(vis, j + 1)
                if arg is not None and vis[arg] == "[":
                    return group_end(vis, arg)
                return j + 1
        if j - start > _DOCCLASS_SCAN_LIMIT:
            break
        j += 1
    return j


def _seam_after_close(tex: str, vis: str, close: int) -> tuple[int, int]:
    eol = tex.find("\n", close)
    lineno = tex.count("\n", 0, close) + 1
    tail = vis[close : eol if eol >= 0 else len(vis)]
    raw_tail = tex[close : eol if eol >= 0 else len(tex)]
    insert = (
        eol
        if eol >= 0 and not tail.strip() and not _ENV_OPEN_RE.search(raw_tail)
        else close
    )
    return insert, lineno


def _trailing_arg(vis: str, pos: int) -> int | None:
    n = len(vis)
    j = pos
    while j < n and vis[j] in " \t":
        j += 1
    if j < n and vis[j] == "\n":
        j += 1
        while j < n and vis[j] in " \t":
            j += 1
        if j >= n or vis[j] == "\n":
            return None  # 空行 = \par，终止实参扫描
    return j if j < n and vis[j] in "{[" else None


def _nested_construct_end(vis: str, start: int, depth: int) -> int:
    n = len(vis)
    i, d = start, depth
    while i < n and d > 0:
        c = vis[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
        i += 1
    while (arg := _trailing_arg(vis, i)) is not None:
        i = group_end(vis, arg)
    return i


_DEF_CMD_RX = re.compile(
    r"\\(?:(?:new|renew|provide)command|DeclareRobustCommand|def|gdef|edef|xdef)"
    r"\*?\s*\{?\\([a-zA-Z@]+)\}?"
)


def _def_body_spans(vis: str) -> list[tuple[str, int, int, int]]:
    spans: list[tuple[str, int, int, int]] = []
    for m in _DEF_CMD_RX.finditer(vis):
        brace = vis.find("{", m.end())
        if brace < 0:
            continue
        spans.append((m.group(1), m.start(1) - 1, brace, group_end(vis, brace)))
    return spans


def find_docclass_ends(tex: str) -> list[tuple[int, int, str]]:
    r"""返回所有可用的 ``\documentclass``/``\documentstyle`` 注入缝 ``(pos, lineno, cmd)``。"""
    vis = visible_tex(tex)
    hits: list[tuple[int, int, str]] = []
    seen_pos: set[int] = set()
    def_spans: list[tuple[str, int, int, int]] | None = None
    for m, depth in iter_depth(DOCCLASS_RX, vis):
        if depth == 0:
            close = _docclass_close(vis, m.end())
            if close > 0 and vis[close - 1] in "}]":
                insert, lineno = _seam_after_close(tex, vis, close)
            else:
                eol = tex.find("\n", m.end())
                lineno = tex.count("\n", 0, m.start()) + 1
                insert = len(tex) if eol < 0 else eol
        else:
            if def_spans is None:
                def_spans = _def_body_spans(vis)
            if any(b <= m.start() < e for _n, _t, b, e in def_spans):
                continue
            insert, lineno = _seam_after_close(
                tex, vis, _nested_construct_end(vis, m.end(), depth)
            )
        if insert not in seen_pos:
            seen_pos.add(insert)
            hits.append((insert, lineno, m.group(1)))
    if not hits and def_spans:
        hits = _macro_proxy_seams(tex, vis, def_spans)
    hits.sort()
    return hits


def _macro_proxy_seams(
    tex: str, vis: str, defs: list[tuple[str, int, int, int]]
) -> list[tuple[int, int, str]]:
    proxy: dict[str, str] = {}
    def_sites: set[int] = set()
    for name, tok_pos, brace, body_end in defs:
        dm = DOCCLASS_RX.search(vis, brace, body_end)
        if dm is not None:
            proxy[name] = dm.group(1)
            def_sites.add(tok_pos)
    if not proxy:
        return []
    names = "|".join(sorted(proxy))
    invoke_re = re.compile(rf"\\(?:{names})(?![a-zA-Z@])")
    hits: list[tuple[int, int, str]] = []
    for m in iter_depth0(invoke_re, vis):
        if m.start() in def_sites:
            continue
        eol = tex.find("\n", m.end())
        insert = len(tex) if eol < 0 else eol
        lineno = tex.count("\n", 0, m.start()) + 1
        hits.append((insert, lineno, proxy.get(m.group(0)[1:], "documentclass")))
    return hits


_COND_OPEN_RX = re.compile(r"\\if[a-zA-Z@]*")
_COND_CLOSE_RX = re.compile(r"\\fi(?![a-zA-Z@])")
_COND_DECL_RX = re.compile(r"\\newif(?![a-zA-Z@])")


def _conditional_delta(vis: str) -> int:
    return (
        len(_COND_OPEN_RX.findall(vis))
        - len(_COND_CLOSE_RX.findall(vis))
        - len(_COND_DECL_RX.findall(vis))
    )


def _balance_or_fallback(tex: str, out: str, block: str, n: int) -> str:
    expect = _conditional_delta(visible_tex(tex)) + n * _conditional_delta(
        visible_tex(block)
    )
    if _conditional_delta(visible_tex(out)) == expect:
        return out
    # \documentclass 前禁用 \usepackage，降为 \RequirePackage
    safe_block = block.replace("\\usepackage", "\\RequirePackage")
    m = DOCCLASS_RX.search(visible_tex(tex))
    pos = m.start() if m else 0
    return tex[:pos] + "\n" + safe_block + "\n" + tex[pos:]


def _splice_after_seams(tex: str, hits: list[tuple[int, int, str]], block: str) -> str:
    out = tex
    delta = 0
    for pos, _ln, _c in hits:
        out = out[: pos + delta] + "\n" + block + out[pos + delta :]
        delta += len(block) + 1
    if hits:
        out = _balance_or_fallback(tex, out, block, len(hits))
    return out


def _sentinel_wrap(
    block: str, sentinel: str, *, what: str, why: str = "multi-seam"
) -> str:
    return (
        f"% texlate: {what} ({why} idempotent)\n"
        f"\\ifdefined\\{sentinel}\\else\n"
        f"\\def\\{sentinel}{{1}}%\n" + block + "\\fi\n"
    )


def _splice_before_document(
    tex: str, block: str, *, after: int = 0, sentinel: str = "TeXlateMathFB"
) -> str:
    positions = sorted(
        {
            m.start()
            for m in iter_depth0(BEGIN_DOC_RX, visible_tex(tex))
            if m.start() > after
        }
    )
    if not positions:
        return tex
    if len(positions) > 1:
        block = _sentinel_wrap(block, sentinel, what=sentinel, why="multi-bd")
    out = tex
    for pos in reversed(positions):
        out = out[:pos] + "\n" + block + out[pos:]
    return _balance_or_fallback(tex, out, block, len(positions))
