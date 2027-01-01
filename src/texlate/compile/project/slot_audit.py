"""源码机位实参非 ASCII 审计与 src↔zh 配对 diff（从 ``compile/log/judge.py`` 迁出）。"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING, Final

from texlate.compile.project.mainfile import _MAIN_TEX_SUFFIXES
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.texscan import CITE_FAMILY_RE, CMD_BOUNDARY, live_tex

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = ["machine_slot_audit", "paired_slot_diff"]

_RESTATABLE_HDR_RX: Final = re.compile(
    r"\\begin\s*\{restatable\*?\}\s*(?:\[[^\]]*\])?\s*"
    r"\{([^{}]*)\}(?:\s*\{([^{}]*)\})?"
)
_HDR_NONASCII_RX: Final = re.compile(r"[^\x00-\x7f]")
_MACHINE_SLOT_RXS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("env", re.compile(r"\\(?:begin|end)\s*\{([^{}\n]*)\}")),
    ("restatable", _RESTATABLE_HDR_RX),
    (
        "ref",
        re.compile(r"\\(?:label|ref|eqref|pageref|autoref)\*?\s*\{([^{}\n]*)\}"),
    ),
    (
        "bib",
        re.compile(
            r"\\(?:bibliography|addbibresource)\s*"
            r"(?:\[[^\]\n]*\]\s*)?\{([^{}\n]*)\}"
        ),
    ),
    (
        "csname",
        re.compile(r"\\csname" + CMD_BOUNDARY + r"\s*(.*?)\\endcsname", re.DOTALL),
    ),
    (
        "path",
        re.compile(
            r"\\(?:include|includegraphics)\*?\s*"
            r"(?:\[[^\]\n]*\]\s*)*\{([^{}\n]*)\}"
        ),
    ),
    (
        "input",
        re.compile(
            r"\\input"
            + CMD_BOUNDARY
            + r"\s*(?:\{([^{}\n]*)\}|\"([^\"\n]*)\"|([^\s{}%\\]+))"
        ),
    ),
)
_MACHINE_SLOT_MAX: Final = 20
_SLOT_KEYLIST_KINDS: Final = frozenset({"cite", "bib"})
_AUDIT_SLOT_RXS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    *_MACHINE_SLOT_RXS,
    ("cite", CITE_FAMILY_RE),
)


def _iter_slot_groups(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> Iterator[tuple[str, re.Match[str], int]]:
    view = live_tex(src)
    for kind, rx in rxs:
        for m in rx.finditer(view):
            for i, g in enumerate(m.groups(), start=1):
                if g is not None:
                    yield kind, m, i


def _slot_scan(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    seen: re.Match[str] | None = None
    for kind, m, i in _iter_slot_groups(src, rxs):
        if m is not seen and _HDR_NONASCII_RX.search(m.group(i)):
            hits.append((kind, src[m.start(i) : m.end(i)]))
            seen = m
    return hits


def machine_slot_audit(workdir: Path) -> list[str]:
    """审计工作树 ``.tex/.ltx`` 中机位实参非 ASCII 污染 → note 列表。"""
    hits: list[str] = []
    for tex in sorted(iter_project_files(workdir, _MAIN_TEX_SUFFIXES)):
        src = read_tex_safe(tex)
        if src is None:
            continue
        hits.extend(
            f"machine_slot_nonascii:{kind}:{tex.name}:{arg!r}"
            for kind, arg in _slot_scan(src, _AUDIT_SLOT_RXS)
        )
        if len(hits) >= _MACHINE_SLOT_MAX:
            break
    notes = hits[:_MACHINE_SLOT_MAX]
    if len(hits) > _MACHINE_SLOT_MAX:
        notes.append(f"machine_slot_nonascii:capped@{_MACHINE_SLOT_MAX}")
    return notes


def _slot_args(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> list[tuple[str, str]]:
    return [
        (kind, src[m.start(i) : m.end(i)]) for kind, m, i in _iter_slot_groups(src, rxs)
    ]


def _slot_arg_multiset(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> Counter[tuple[str, str]]:
    ms: Counter[tuple[str, str]] = Counter()
    for kind, arg in _slot_args(src, rxs):
        if kind in _SLOT_KEYLIST_KINDS:
            for raw in arg.split(","):
                key = raw.strip()
                if key:
                    ms[(kind, key)] += 1
        else:
            ms[(kind, arg)] += 1
    return ms


def paired_slot_diff(src_tex: str, zh_tex: str, rel: str) -> list[str]:
    """src/zh 机位实参配对 diff：splice 后逐文件对账 → note 列表。"""
    src_ms = _slot_arg_multiset(src_tex, _AUDIT_SLOT_RXS)
    zh_ms = _slot_arg_multiset(zh_tex, _AUDIT_SLOT_RXS)
    notes = [
        f"slot_arg_missing:{kind}:{rel}:{arg!r}"
        for (kind, arg), n in sorted((src_ms - zh_ms).items())
        for _ in range(n)
    ]
    notes.extend(
        f"slot_arg_extra:{kind}:{rel}:{arg!r}"
        for (kind, arg), n in sorted((zh_ms - src_ms).items())
        for _ in range(n)
    )
    if len(notes) > _MACHINE_SLOT_MAX:
        notes = notes[:_MACHINE_SLOT_MAX]
        notes.append(f"slot_arg_missing:capped@{_MACHINE_SLOT_MAX}")
    return notes
