"""将能逐字核对的表格散文纳入扫描计划，沿用原有占位符和回填路径。"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import replace
from typing import TYPE_CHECKING

from texlate.latex.chars import match_brace
from texlate.latex.model import Chunk, PieceKind, Span
from texlate.latex.placeholder import CHUNK_RX, PH_RX
from texlate.llm.engine.resid import find_resid_spans

if TYPE_CHECKING:
    from collections.abc import Iterator

    from texlate.latex.model import ScanResult

_TABLE = re.compile(r"\\begin\s*\{(tabular|tabular\*|longtable)\}")
_COLUMNS = re.compile(r"\s*(?:\[[^]]*\]\s*)?\{")
_CELL = re.compile(r"\s*[A-Za-z][A-Za-z0-9.,:;!?()' \t\n-]+")
_BOUNDARY = re.compile(r"\\end\{|\\.|[&{%]")


def _cells(table: str) -> Iterator[tuple[int, int]]:
    """只识别列规格之后的顶层整格。转义符、命令参数及嵌套环境不能分隔单元格。"""
    header = _TABLE.match(table)
    if not header or "[[CMD_" in table or table.count(r"\begin") != 1:
        return
    start = header.end()
    # tabular* 的列规格前另有一个宽度参数。
    for _ in range(2 if header[1] == "tabular*" else 1):
        arg = _COLUMNS.match(table, start)
        if not arg or not (end := match_brace(table, arg.end() - 1)):
            return
        start = end
    pos = start
    while m := _BOUNDARY.search(table, pos):
        pos = m.end()
        if m[0] == "{":
            pos = match_brace(table, m.start()) or len(table)
        elif m[0] == "%":
            pos = table.find("\n", pos)
            if pos < 0:
                return
        elif m[0] in {"&", r"\\", r"\end{"}:
            if _CELL.fullmatch(table, start, m.start()):
                yield start, m.start()
            start = pos


def _table_bodies(scan: ScanResult) -> Iterator[tuple[str, str, int, dict[int, int]]]:
    """只接受原样保留在保护表里的环境。嵌套时用外层 piece 约束唯一位置。"""
    for piece in scan.pieces:
        if piece.kind != PieceKind.PROTECTED or not piece.text.startswith("[[ENV_"):
            continue
        source = scan.vtex[piece.span.start : piece.span.end]
        body = scan.ph_map[piece.text]
        for token in (piece.text, *PH_RX.findall(body)):
            if not token.startswith("[[ENV_"):
                continue
            table = scan.ph_map.get(token, "")
            if not (env := _TABLE.match(table)):
                continue
            # 允许同一行其它单元格内有公式。只展开可逐字核对的一层，
            # 保留占位符本身，偏移换算仅用于原文件坐标。
            raw = PH_RX.sub(lambda m: scan.ph_map.get(m[0], m[0]), table)
            if PH_RX.search(raw) or source.count(raw) != 1:
                continue
            shifts = {0: 0}
            delta = 0
            for m in PH_RX.finditer(table):
                delta += len(scan.ph_map[m[0]]) - len(m[0])
                shifts[m.end()] = delta
            yield token, env[1], piece.span.start + source.index(raw), shifts


def supplement_tables(scan: ScanResult) -> ScanResult:
    """按源序分配内部序号。持久化块键仍由文件路径和原半开区间决定。"""
    if not _TABLE.search(scan.vtex):
        return scan
    if any(CHUNK_RX.fullmatch(s) for s in scan.ph_reserved):
        return scan
    chunks = list(scan.chunks)
    ph_map = dict(scan.ph_map)
    for token, env, offset, shifts in _table_bodies(scan):
        ends = list(shifts)
        table = scan.ph_map[token]
        cells = list(_cells(table))
        edits = []
        for a, b, run in find_resid_spans(table):
            if not any(lo <= a < b <= hi for lo, hi in cells) or table[a:b] != run:
                continue
            pos = offset + shifts[ends[bisect_right(ends, a) - 1]]
            span = Span(pos + a, pos + b)
            if scan.vtex[span.start : span.end] != run or any(
                c.span.start < span.end and span.start < c.span.end for c in chunks
            ):
                continue
            edits.append((a, b, f"[[CHUNK_{len(chunks)}]]"))
            chunks.append(
                Chunk(len(chunks), run, context="table_text", span=span, env=env)
            )
        for a, b, ref in reversed(edits):
            table = table[:a] + ref + table[b:]
        ph_map[token] = table
    if len(chunks) == len(scan.chunks):
        return scan

    return _reindex(scan, chunks, ph_map)


def _reindex(
    scan: ScanResult, chunks: list[Chunk], ph_map: dict[str, str]
) -> ScanResult:
    chunks.sort(key=lambda c: c.span.start)
    refs = {f"[[CHUNK_{c.id}]]": f"[[CHUNK_{i}]]" for i, c in enumerate(chunks)}

    def rebind(text: str) -> str:
        return CHUNK_RX.sub(lambda m: refs.get(m[0], m[0]), text)

    return replace(
        scan,
        pieces=[replace(p, text=rebind(p.text)) for p in scan.pieces],
        protected_tex=rebind(scan.protected_tex),
        ph_map={rebind(k): rebind(v) for k, v in ph_map.items()},
        chunks=[
            replace(
                c,
                id=i,
                content=rebind(c.content),
                placeholders=[rebind(t) for t in c.placeholders],
            )
            for i, c in enumerate(chunks)
        ],
    )
