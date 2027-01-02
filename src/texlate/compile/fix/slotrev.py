r"""单文件机位实参复原器（复用 ``slot_audit`` 平衡括号内核与 ``REGISTRY``）。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING, Final

from texlate.compile.project.slot_audit import (
    CS_SCAN_RX,
    SlotHit,
    balanced_span,
    iter_slot_hits,
    lookup_env_stem,
    read_spec_hits,
    skip_gap,
    star_rejected,
)
from texlate.core.texscan import live_tex
from texlate.core.text import CJK_RX, apply_edits
from texlate.latex.argspec import ArgSpecIR, SlotIdentKind
from texlate.latex.chars import is_escaped_bs, match_brace, ws_skip
from texlate.latex.tables import REGISTRY, CmdFlags, EnvFlags

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

__all__ = ["find_colspec_holders", "iter_slot_hits", "revert_file_slots"]

_IDENT_RX: Final = {
    SlotIdentKind.STRICT: re.compile(r"[A-Za-z0-9@._/:+*!,=~-]+"),
    SlotIdentKind.LOOSE: re.compile(r"[A-Za-z0-9@._/:+*!,=~ '()&-]+"),
    SlotIdentKind.SPEC: re.compile(r"[\t\n\r -~]+"),
    SlotIdentKind.KVNL: re.compile(r"[\t\n\r -~]+"),
}
_KVNL_SHAPE_RX: Final = re.compile(r"[=,#]")
_ADDPLOT_KW_RX: Final = re.compile(
    r"(?:table|file|coordinates|expression|function|gnuplot|shell|graphics)\b"
)
_SLOT_SPECS: Final = REGISTRY.slot_specs()
_HOLDER_CAP: Final = 8
_DEF_ALT: Final = "|".join(
    sorted(
        re.escape(n)
        for n in (REGISTRY.cmds_with(CmdFlags.DEF) | {"DeclareRobustCommand"})
    )
)
_HOLDER_DEF_RX: Final = re.compile(
    rf"\\(?:{_DEF_ALT})\*?\s*\{{?\\([A-Za-z@]+)\}}?\s*(?=\{{)"
)
_HOLDER_ENV_ALT: Final = "|".join(
    re.escape(e)
    for e in sorted(REGISTRY.envs_with(EnvFlags.COLSPEC_HOLDER), key=len, reverse=True)
)
_HOLDER_TAIL_RX: Final = re.compile(
    rf"\\begin\s*\{{(?P<env>{_HOLDER_ENV_ALT})\}}\s*(?:\[[^\]\n]*\]\s*)?$"
)


def _is_ident(arg: str, kind: SlotIdentKind | None) -> bool:
    k = kind or SlotIdentKind.STRICT
    return _IDENT_RX[k].fullmatch(arg) is not None and (
        k is not SlotIdentKind.KVNL or _KVNL_SHAPE_RX.search(arg) is not None
    )


def find_colspec_holders(src: str) -> dict[str, tuple[str, ArgSpecIR, tuple[int, ...]]]:
    """扫描无参宏定义，按目标 ``COLSPEC_HOLDER`` 环境真实签名登记列格式宏。"""
    view, out = live_tex(src), {}
    for m in _HOLDER_DEF_RX.finditer(view):
        if is_escaped_bs(view, m.start()) or (name := m.group(1)) in out:
            continue
        bp = ws_skip(view, m.end())
        if (end := match_brace(view, bp, verbatim=True)) is None or (
            tm := _HOLDER_TAIL_RX.search(view[bp + 1 : end - 1])
        ) is None:
            continue
        if (
            ee := REGISTRY.lookup_env(tm.group("env"))
        ) is None or not ee.spec.slot_indices:
            continue
        out[name] = (f"colspec_holder:{name}", ee.spec, ee.spec.slot_indices)
        if len(out) >= _HOLDER_CAP:
            break
    return out


def _scan_env_args(src: str, view: str, cur: int) -> Iterator[SlotHit]:
    g = skip_gap(view, cur, allow_nl=False)
    if opt := balanced_span(view, g, "[", "]", allow_nl=False):
        yield SlotHit(
            "envarg", opt[0], opt[1], src[opt[0] : opt[1]], SlotIdentKind.STRICT
        )
        g = skip_gap(view, opt[2], allow_nl=False)
    for _ in range(4):
        if (mand := balanced_span(view, g, "{", "}", allow_nl=False)) is None:
            break
        yield SlotHit(
            "envarg", mand[0], mand[1], src[mand[0] : mand[1]], SlotIdentKind.STRICT
        )
        g = skip_gap(view, mand[2], allow_nl=False)


def _scan_env_begin(src: str, view: str, after: int) -> Iterator[SlotHit]:
    if (
        sp := balanced_span(
            view, skip_gap(view, after, allow_nl=False), "{", "}", allow_nl=False
        )
    ) is None:
        return
    env_name, cur = src[sp[0] : sp[1]], sp[2]
    ee = lookup_env_stem(env_name)
    if ee is None:
        return
    if EnvFlags.COLSPEC in ee.flags or EnvFlags.SLOT_AUDIT in ee.flags:
        yield from read_spec_hits(
            src,
            view,
            cur,
            ee.spec,
            ee.spec.slot_indices,
            "colspec" if EnvFlags.COLSPEC in ee.flags else ee.slot_kind,
        )
        return
    if EnvFlags.TCB_OPT in ee.flags:
        g = skip_gap(view, cur)
        if opt := balanced_span(view, g, "{", "}") or balanced_span(view, g, "[", "]"):
            yield SlotHit(
                "tcbopt", opt[0], opt[1], src[opt[0] : opt[1]], SlotIdentKind.KVNL
            )
        return
    if EnvFlags.TEXT_BODY in ee.flags:
        return
    yield from _scan_env_args(src, view, cur)


def _scan_tcb_def(src: str, view: str, pos: int) -> SlotHit | None:
    cur = skip_gap(view, pos, allow_nl=False)
    if opt := balanced_span(view, cur, "[", "]", allow_nl=False):
        cur = skip_gap(view, opt[2], allow_nl=False)
    if (name_sp := balanced_span(view, cur, "{", "}", allow_nl=False)) is None:
        return None
    cur, last = name_sp[2], None
    while True:
        g = skip_gap(view, cur, allow_nl=False)
        if b := balanced_span(view, g, "[", "]", allow_nl=False):
            cur = b[2]
        elif br := balanced_span(view, g, "{", "}"):
            last, cur = br, br[2]
        else:
            break
    return (
        SlotHit("tcbopt", last[0], last[1], src[last[0] : last[1]], SlotIdentKind.KVNL)
        if last
        else None
    )


def _scan_addplot(src: str, view: str, pos: int) -> Iterator[SlotHit]:
    cur = pos + (pos < len(view) and view[pos] == "3")
    cur += cur < len(view) and view[cur] == "+"
    if o1 := balanced_span(view, skip_gap(view, cur, allow_nl=False), "[", "]"):
        yield SlotHit(
            "pgtable_opt", o1[0], o1[1], src[o1[0] : o1[1]], SlotIdentKind.SPEC
        )
        cur = o1[2]
    if kw := _ADDPLOT_KW_RX.match(view, skip_gap(view, cur, allow_nl=False)):
        cur = kw.end()
        if o2 := balanced_span(view, skip_gap(view, cur, allow_nl=False), "[", "]"):
            yield SlotHit(
                "pgtable_opt", o2[0], o2[1], src[o2[0] : o2[1]], SlotIdentKind.SPEC
            )
            cur = o2[2]
    if sp := balanced_span(view, skip_gap(view, cur, allow_nl=False), "{", "}"):
        yield SlotHit("pgtable", sp[0], sp[1], src[sp[0] : sp[1]], SlotIdentKind.SPEC)


def _scan_prim_gap(src: str, view: str, name: str, pos: int) -> SlotHit | None:
    cur = pos
    while cur < len(view) and view[cur] in " \t":
        cur += 1
    start = cur
    while cur < len(view) and view[cur] not in "{}\n":
        cur += 1
    if cur == start or cur >= len(view) or view[cur] != "{":
        return None
    return SlotHit(
        f"primgap:{name}",
        start,
        cur,
        src[start:cur],
        SlotIdentKind.SPEC,
        broadcast=True,
    )


def _iter_rev_hits(  # noqa: C901, PLR0912 -- 复原机位扫描分派
    src: str, holders: Mapping[str, tuple[str, ArgSpecIR, tuple[int, ...]]]
) -> dict[str, list[SlotHit]]:
    view, by_kind = live_tex(src), defaultdict(list)
    for m in CS_SCAN_RX.finditer(view):
        if is_escaped_bs(view, m.start()):
            continue
        name, after = m.group(1), m.end()
        if name == "begin":
            for h in _scan_env_begin(src, view, after):
                by_kind[h.kind].append(h)
        elif name in holders:
            kind, spec, idxs = holders[name]
            by_kind[kind].extend(read_spec_hits(src, view, after, spec, idxs, kind))
        elif (item := _SLOT_SPECS.get(name)) is not None:
            entry, idxs = item
            if star_rejected(entry, view, after):
                continue
            if CmdFlags.SLOT_PRIM_GAP in entry.flags and (
                h := _scan_prim_gap(src, view, name, after)
            ):
                by_kind[h.kind].append(h)
            if CmdFlags.SLOT_TCB_DEF in entry.flags:
                if h := _scan_tcb_def(src, view, after):
                    by_kind[h.kind].append(h)
            elif CmdFlags.SLOT_ADDPLOT in entry.flags:
                for h in _scan_addplot(src, view, after):
                    by_kind[h.kind].append(h)
            elif idxs:
                for h in read_spec_hits(
                    src,
                    view,
                    after,
                    entry.spec,
                    idxs,
                    entry.slot_kind,
                    broadcast=CmdFlags.SLOT_BROADCAST in entry.flags,
                    allow_extra_opts=entry.slot_kind in ("refx", "gls", "cite", "path"),
                ):
                    by_kind[h.kind].append(h)
    return by_kind


def _edits_for_kind(
    s_hits: list[SlotHit], z_hits: list[SlotHit]
) -> list[tuple[int, int, str]]:
    if not s_hits or not z_hits:
        return []
    if len(s_hits) == len(z_hits):
        return [
            (z.start, z.end, s.value)
            for s, z in zip(s_hits, z_hits, strict=True)
            if CJK_RX.search(z.value) and _is_ident(s.value, s.ident_kind)
        ]
    uniq = (
        {s.value for s in s_hits if _is_ident(s.value, s.ident_kind)}
        if s_hits[0].broadcast
        else set()
    )
    if len(uniq) != 1:
        return []
    only = next(iter(uniq))
    return [(z.start, z.end, only) for z in z_hits if CJK_RX.search(z.value)]


def revert_file_slots(src: str, zh: str) -> tuple[str, int]:
    """对照源文 ``src`` 复原 ``zh`` 中被误译为 CJK 的机位实参。"""
    if CJK_RX.search(zh) is None:
        return zh, 0
    holders = find_colspec_holders(src)
    s_by, z_by = _iter_rev_hits(src, holders), _iter_rev_hits(zh, holders)
    edits = [
        e
        for k, zh_hits in z_by.items()
        if k in s_by
        for e in _edits_for_kind(s_by[k], zh_hits)
    ]
    if not edits:
        return zh, 0
    kept: list[tuple[int, int, str]] = []
    for s, e, val in sorted(set(edits), key=lambda x: (x[0], -(x[1] - x[0]))):
        if not kept or s >= kept[-1][1]:
            kept.append((s, e, val))
    return apply_edits(zh, kept), len(kept)
