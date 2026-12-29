r"""精简机位实参复原（``compile/fixops/slotrev``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from texlate.compile.fixops.slotrev.holder import _holder_rxs
from texlate.compile.fixops.slotrev.ident import _BROADCAST_KINDS, _is_ident
from texlate.compile.fixops.slotrev.table import _SLOTREV_EXTRA_RXS
from texlate.compile.mask import visible_tex
from texlate.core.text import CJK_RX

if TYPE_CHECKING:
    import re

__all__ = ["revert_file_slots"]


def _collect_hits(
    text: str, vis: str, rx: re.Pattern[str]
) -> list[tuple[int, int, str]]:
    hits: list[tuple[int, int, str]] = []
    for m in rx.finditer(vis):
        for gi in range(1, rx.groups + 1):
            if m.group(gi) is not None:
                s, e = m.span(gi)
                hits.append((s, e, text[s:e]))
    return hits


def _edits_for_kind(
    kind: str,
    s_hits: list[tuple[int, int, str]],
    z_hits: list[tuple[int, int, str]],
) -> list[tuple[int, int, str]]:
    if not s_hits or not z_hits:
        return []
    if len(s_hits) == len(z_hits):
        return [
            (zs, ze, sval)
            for (_, _, sval), (zs, ze, zval) in zip(s_hits, z_hits, strict=True)
            if CJK_RX.search(zval) is not None and _is_ident(sval, kind)
        ]
    if kind not in _BROADCAST_KINDS:
        return []
    uniq = {sv for _, _, sv in s_hits if _is_ident(sv, kind)}
    if len(uniq) != 1:
        return []
    only = next(iter(uniq))
    return [
        (zs, ze, only) for zs, ze, zval in z_hits if CJK_RX.search(zval) is not None
    ]


def revert_file_slots(src: str, zh: str) -> tuple[str, int]:
    """对照源文 ``src`` 复原 ``zh`` 中被误译为 CJK 的机位实参。"""
    if CJK_RX.search(zh) is None:
        return zh, 0
    src_vis = visible_tex(src)
    zh_vis = visible_tex(zh)
    rxs = list(_SLOTREV_EXTRA_RXS) + list(_holder_rxs(src))
    edits: list[tuple[int, int, str]] = []
    for kind, rx in rxs:
        edits.extend(
            _edits_for_kind(
                kind,
                _collect_hits(src, src_vis, rx),
                _collect_hits(zh, zh_vis, rx),
            )
        )
    if not edits:
        return zh, 0
    kept: list[tuple[int, int, str]] = []
    for s, e, val in sorted(set(edits), key=lambda x: (x[0], -(x[1] - x[0]))):
        if kept and s < kept[-1][1]:
            continue
        kept.append((s, e, val))
    out = zh
    for s, e, val in reversed(kept):
        out = out[:s] + val + out[e:]
    return out, len(kept)
