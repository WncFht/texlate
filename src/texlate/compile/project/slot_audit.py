r"""基于 ``REGISTRY`` 的平衡括号机位提取内核与非 ASCII / 配对审计。"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.compile.project.graph import MAIN_TEX_SUFFIXES
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.texscan import live_tex
from texlate.latex.argspec import ArgRole, ArgSpecIR, ParamKind, SlotIdentKind
from texlate.latex.chars import is_escaped_bs, match_brace, match_bracket, ws_skip
from texlate.latex.tables import REGISTRY, CmdFlags, EnvFlags

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from texlate.latex.tables import CmdEntry, EnvEntry

__all__ = [
    "CS_SCAN_RX",
    "EXTRA_OPT_SLOT_KINDS",
    "SlotHit",
    "balanced_span",
    "iter_slot_hits",
    "lookup_env_stem",
    "machine_slot_audit",
    "paired_slot_diff",
    "read_spec_hits",
    "skip_gap",
    "star_rejected",
]

CS_SCAN_RX: Final = re.compile(r"\\([a-zA-Z@_:]+)")
_ENDCS_RX: Final = re.compile(r"\\endcsname(?![a-zA-Z@])")
_HDR_NONASCII_RX: Final = re.compile(r"[^\x00-\x7f]")
_PAR_BREAK_RX: Final = re.compile(r"\n[ \t\r]*\n")
_UNKNOWN_CITE_RX: Final = re.compile(
    r"(?:auto|foot|full|multi|no|pare?n|short|smart|super|text|up|[cpt])?cite[a-zA-Z]*"
)
_NON_CITE_SFX: Final = (
    "color",
    "left",
    "right",
    "sep",
    "punct",
    "style",
    "font",
    "form",
    "hook",
    "setup",
    "mark",
    "width",
    "skip",
)
_SLOT_MAX: Final = 20
EXTRA_OPT_SLOT_KINDS: Final[frozenset[str]] = frozenset({"refx", "gls", "cite", "path"})
_KEYLIST_KINDS: Final = frozenset(
    e.slot_kind
    for e in REGISTRY.commands.values()
    if CmdFlags.SLOT_KEYLIST in e.flags and e.slot_kind
)
_AUDIT_CMDS: Final = REGISTRY.cmds_with(CmdFlags.SLOT_AUDIT)
_SLOT_SPECS: Final = REGISTRY.slot_specs()


@dataclass(frozen=True, slots=True)
class SlotHit:
    """单个机位实参的源文本跨度、分组名与白名单级别。"""

    kind: str
    start: int
    end: int
    value: str
    ident_kind: SlotIdentKind | None = None
    broadcast: bool = False


def skip_gap(view: str, pos: int, *, allow_nl: bool = True) -> int:
    """跳过空白；``allow_nl`` 时可跨单换行与被遮盖 ``%`` 续行，止于空行。"""
    i, n = pos, len(view)
    while i < n:
        ch = view[i]
        if ch in " \t\r":
            i += 1
        elif ch == "\n" and allow_nl:
            j = i + 1
            while j < n and view[j] in " \t\r":
                j += 1
            if j < n and view[j] == "\n":
                break
            i = j
        else:
            break
    return i


def _match_delim(view: str, pos: int, op: str, cl: str) -> int | None:
    if op == "{":
        return match_brace(view, pos, verbatim=True)
    if op == "[":
        return match_bracket(view, pos, verbatim=True)
    depth, bdepth, i, n, same = 1, 0, pos + 1, len(view), op == cl
    while i < n:
        ch = view[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            bdepth += 1
        elif ch == "}" and bdepth:
            bdepth -= 1
        elif not bdepth:
            if same and ch == cl:
                return i + 1
            depth += (ch == op) - (ch == cl)
            if depth == 0:
                return i + 1
        i += 1
    return None


def balanced_span(
    view: str, pos: int, op: str, cl: str, *, allow_nl: bool = True
) -> tuple[int, int, int] | None:
    r"""返回 ``(inner_start, inner_end, after_close)``，禁跨 ``\par`` 空行。"""
    if pos >= len(view) or view[pos] != op:
        return None
    end = _match_delim(view, pos, op, cl)
    if end is None:
        return None
    s, e = pos + 1, end - 1
    if (allow_nl and _PAR_BREAK_RX.search(view, s, e)) or (
        not allow_nl and "\n" in view[s:e]
    ):
        return None
    return s, e, end


def read_spec_hits(  # noqa: C901, PLR0912, PLR0913, PLR0917 -- 平衡括号参数顺序消费
    src: str,
    view: str,
    pos: int,
    spec: ArgSpecIR,
    slot_indices: tuple[int, ...],
    kind: str,
    *,
    allow_nl: bool = True,
    broadcast: bool = False,
    allow_extra_opts: bool = False,
) -> list[SlotHit]:
    """按 ``ArgSpecIR`` 消费平衡实参，仅产出 ``slot_indices`` 指定的机位命中。"""
    idx_set, hits, cur = set(slot_indices), [], pos
    for i, p in enumerate(spec):
        cur, k = skip_gap(view, cur, allow_nl=allow_nl), p.kind
        if k is ParamKind.STAR:
            cur += cur < len(view) and view[cur] == "*"
            continue
        if k is ParamKind.NAME:
            if (
                cur < len(view)
                and view[cur] == "\\"
                and (nm := CS_SCAN_RX.match(view, cur))
            ):
                cur = nm.end()
            elif sp := balanced_span(view, cur, "{", "}", allow_nl=False):
                cur = sp[2]
            continue
        if k in (ParamKind.OPT, ParamKind.DELIM_OPT):
            op, cl, req = p.open_ch or "[", p.close_ch or "]", False
        elif k is ParamKind.DELIM_REQ:
            op, cl, req = p.open_ch, p.close_ch, True
        elif k in (ParamKind.MAND, ParamKind.VERB):
            op, cl, req = "{", "}", True
        else:
            continue
        if (sp := balanced_span(view, cur, op, cl, allow_nl=allow_nl)) is None:
            if req:
                break
            continue
        if i in idx_set:
            key = "envdecl" if kind == "colspec_nt" and p.role is ArgRole.KEY else kind
            hits.append(
                SlotHit(
                    key,
                    sp[0],
                    sp[1],
                    src[sp[0] : sp[1]],
                    p.ident_kind or SlotIdentKind.STRICT,
                    broadcast,
                )
            )
        cur = sp[2]
        while (
            not req
            and allow_extra_opts
            and (
                ex := balanced_span(
                    view,
                    skip_gap(view, cur, allow_nl=allow_nl),
                    op,
                    cl,
                    allow_nl=allow_nl,
                )
            )
        ):
            cur = ex[2]
    return hits


def _scan_input(src: str, view: str, pos: int) -> SlotHit | None:
    cur = ws_skip(view, pos)
    if cur >= len(view):
        return None
    if view[cur] == "{":
        sp = balanced_span(view, cur, "{", "}", allow_nl=False)
        return SlotHit("input", sp[0], sp[1], src[sp[0] : sp[1]]) if sp else None
    if view[cur] == '"':
        end = view.find('"', cur + 1)
        return (
            SlotHit("input", cur + 1, end, src[cur + 1 : end])
            if end >= 0 and "\n" not in view[cur + 1 : end]
            else None
        )
    end = cur
    while end < len(view) and view[end] not in " \t\r\n{}%\\":
        end += 1
    return SlotHit("input", cur, end, src[cur:end]) if end > cur else None


def lookup_env_stem(name: str) -> EnvEntry | None:
    """查环境条目，未命中且带 ``*`` 后缀时回退查无星基名。"""
    return REGISTRY.lookup_env(name) or (
        REGISTRY.lookup_env(name[:-1]) if name.endswith("*") else None
    )


def star_rejected(entry: CmdEntry, view: str, after: int) -> bool:
    """当调用紧跟 ``*`` 而命令签名不以 ``STAR`` 起头时拒收。"""
    return (
        after < len(view)
        and view[after] == "*"
        and (not entry.spec or entry.spec[0].kind is not ParamKind.STAR)
    )


def iter_slot_hits(src: str, *, view: str | None = None) -> Iterator[SlotHit]:  # noqa: C901, PLR0912 -- 审计机位扫描
    """按源码顺序扫描审计机位实参（与 ``slotrev`` 共用 ``live_tex`` 与提取内核）。"""
    v = live_tex(src) if view is None else view
    for m in CS_SCAN_RX.finditer(v):
        if is_escaped_bs(v, m.start()):
            continue
        name, after = m.group(1), m.end()
        if name in ("begin", "end"):
            if (
                sp := balanced_span(
                    v, skip_gap(v, after, allow_nl=False), "{", "}", allow_nl=False
                )
            ) is None:
                continue
            env_name = src[sp[0] : sp[1]]
            yield SlotHit("env", sp[0], sp[1], env_name)
            if (
                name == "begin"
                and (ee := lookup_env_stem(env_name)) is not None
                and EnvFlags.SLOT_AUDIT in ee.flags
            ):
                yield from read_spec_hits(
                    src, v, sp[2], ee.spec, ee.spec.slot_indices, ee.slot_kind
                )
        elif name == "csname":
            for em in _ENDCS_RX.finditer(v, after):
                if not is_escaped_bs(v, em.start()):
                    s = ws_skip(v, after)
                    yield SlotHit("csname", s, em.start(), src[s : em.start()])
                    break
        elif name == "input":
            if hit := _scan_input(src, v, after):
                yield hit
        elif (entry := REGISTRY.lookup_cmd(name)) is not None:
            if name in _AUDIT_CMDS and not star_rejected(entry, v, after):
                yield from read_spec_hits(
                    src,
                    v,
                    after,
                    entry.spec,
                    _SLOT_SPECS[name][1],
                    entry.slot_kind,
                    allow_extra_opts=entry.slot_kind in EXTRA_OPT_SLOT_KINDS,
                )
        elif _UNKNOWN_CITE_RX.fullmatch(name) and not name.lower().endswith(
            _NON_CITE_SFX
        ):
            cur = after + (after < len(v) and v[after] == "*")
            while opt := balanced_span(v, skip_gap(v, cur), "[", "]"):
                cur = opt[2]
            if sp := balanced_span(v, skip_gap(v, cur), "{", "}", allow_nl=False):
                yield SlotHit("cite", sp[0], sp[1], src[sp[0] : sp[1]])


def machine_slot_audit(workdir: Path) -> list[str]:
    """审计工作树 ``.tex/.ltx`` 中机位实参非 ASCII 污染 → note 列表。"""
    hits = [
        f"machine_slot_nonascii:{h.kind}:{tex.name}:{h.value!r}"
        for tex in sorted(iter_project_files(workdir, MAIN_TEX_SUFFIXES))
        if (src := read_tex_safe(tex)) is not None
        for h in iter_slot_hits(src)
        if _HDR_NONASCII_RX.search(h.value)
    ]
    return (
        hits
        if len(hits) <= _SLOT_MAX
        else [*hits[:_SLOT_MAX], f"machine_slot_nonascii:capped@{_SLOT_MAX}"]
    )


def _slot_arg_multiset(src: str) -> Counter[tuple[str, str]]:
    ms: Counter[tuple[str, str]] = Counter()
    for h in iter_slot_hits(src):
        if h.kind in _KEYLIST_KINDS:
            ms.update((h.kind, k) for raw in h.value.split(",") if (k := raw.strip()))
        else:
            ms[(h.kind, h.value)] += 1
    return ms


def paired_slot_diff(src_tex: str, zh_tex: str, rel: str) -> list[str]:
    """src/zh 机位实参配对 diff：splice 后逐文件对账 → note 列表。"""
    s_ms, z_ms = _slot_arg_multiset(src_tex), _slot_arg_multiset(zh_tex)
    notes = [
        f"slot_arg_missing:{k}:{rel}:{a!r}"
        for (k, a), n in sorted((s_ms - z_ms).items())
        for _ in range(n)
    ]
    notes += [
        f"slot_arg_extra:{k}:{rel}:{a!r}"
        for (k, a), n in sorted((z_ms - s_ms).items())
        for _ in range(n)
    ]
    return (
        notes
        if len(notes) <= _SLOT_MAX
        else [*notes[:_SLOT_MAX], f"slot_arg_missing:capped@{_SLOT_MAX}"]
    )
