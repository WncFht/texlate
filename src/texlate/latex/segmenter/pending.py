r"""``latex/segmenter`` 跨边界待绑参：流侧 pend/absorb。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import texlate.latex.tables as _tables
from texlate.latex.argspec import ParamKind
from texlate.latex.model import (
    ScanWarning,
    Span,
)
from texlate.latex.mouth import (
    Tok,
)
from texlate.latex.tables import (
    BOUNDARY_NAMES,
    BOUNDARY_TAIL,
    CHUNK_ARG_NAMES,
    CHUNK_ARG_SPEC,
    COND_RX,
    IMPORT2_CMDS,
    INPUT_SCAN_CMDS,
    PAIR_BLOCK_ALL,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
)

from .args.read import delim_step
from .common import (
    _ACCENT_SLOTS,
    _BSBS_SLOTS,
    _ENV_CS,
    _GRP_BSBS_CONTENT_RX,
    _HYPERREF_SLOTS,
    _KEYARG_TAIL_DEPTH,
    _KEYARG_TAIL_RX,
    _MATH_DELIM_CS,
    _PEND_CALL1,
    _PEND_CALL2,
    _PEND_PROBE,
    _SLOT_PAIR_LEN,
    _SLOT_TEST_LEN,
    _VERB_LIKE,
    TokenSource,
    _accent_cs,
    _call_slots,
    _cite_ref_type,
    _cond_slots,
    _inline_lit_cs,
    _is_arg_stop,
    _pend_call_slots,
    _pend_slot_of,
    _pull_cursor,
    _pull_delim_pair,
    _pull_delim_seq,
    _pull_embell_arg,
    _pull_until_group,
    _slot_elem,
)
from .grpscan import (
    _GrpScan,
    _PendRem,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        MacroDef,
    )
    from texlate.latex.segmenter import Segmenter

r"""``Segmenter`` 跨边界待绑参——流侧 pend/absorb 机械。组内 ``_grp_*``
surface 引擎在 ``grpscan.py``，经 ``_Pending(_GrpScan)`` 并入同一 MRO。"""


class _Pending(_GrpScan):
    def _slots_walk_toks(
        self: Segmenter, toks: list[Tok], j: int, slots: list[str] | tuple[str, ...]
    ) -> list[str] | None:
        res = self._walk_spec_toks(toks, j, [_slot_elem(s) for s in slots])
        return list(slots[res.rem :]) if res.rem is not None else None

    def _pull_group(
        self: Segmenter, src: TokenSource, x: Tok, *, brace: bool, fid: int
    ) -> list[Tok] | None:
        hit = self._collect_group(src, x, brace=brace, fid=fid)
        if hit is None:
            return None
        inner, closer = hit
        return [x, *inner, closer]

    def _absorb_slots(  # noqa: C901, PLR0912, PLR0915 -- slot-letter stream absorption
        self: Segmenter, src: TokenSource, fid: int, slots: list[str]
    ) -> list[Tok]:
        pulled: list[Tok] = []
        committed = 0
        unpull, peek = _pull_cursor(src, fid, pulled, lambda: committed)

        for s in slots:
            if s == "s":
                x = src.read()
                if (
                    x is not None
                    and x.kind == "other"
                    and x.text == "*"
                    and x.gen == 0
                    and x.pos[0] == fid
                ):
                    pulled.append(x)
                    committed = len(pulled)
                elif x is not None:
                    src.unread([x])
                continue
            x = peek()
            if x is None:
                unpull()
                break
            if s == "o":
                if x.kind == "other" and x.text == "[":
                    grp = self._pull_group(src, x, brace=False, fid=fid)
                    if grp is None:
                        unpull()
                        break
                    pulled.extend(grp)
                    committed = len(pulled)
                else:
                    unpull(x)
                continue
            if s == "b":
                if x.kind == "other" and x.text == "[":
                    grp = self._pull_group(src, x, brace=False, fid=fid)
                    if grp is None:
                        unpull()
                        break
                    if not _GRP_BSBS_CONTENT_RX.fullmatch(self._grp_surfs(grp[1:-1])):
                        src.unread(grp)
                        unpull()
                        break
                    pulled.extend(grp)
                    committed = len(pulled)
                else:
                    unpull(x)
                continue
            if s == "m":
                if x.kind != "lbrace":
                    unpull(x)
                    break
                grp = self._pull_group(src, x, brace=True, fid=fid)
                if grp is None:
                    unpull()
                    break
                pulled.extend(grp)
                committed = len(pulled)
                continue
            if s == "n":
                if x.kind == "cs":
                    pulled.append(x)
                    committed = len(pulled)
                    continue
                if x.kind != "lbrace":
                    unpull(x)
                    break
                grp = self._pull_group(src, x, brace=True, fid=fid)
                if grp is None:
                    unpull()
                    break
                pulled.extend(grp)
                committed = len(pulled)
                continue
            if s == "e":
                if x.kind != "lbrace" and not (x.kind == "other" and x.text == "["):
                    unpull(x)
                    break
                grp = self._pull_group(src, x, brace=x.kind == "lbrace", fid=fid)
                if grp is None:
                    unpull()
                    break
                pulled.extend(grp)
                committed = len(pulled)
                continue
            if s == "a":
                if x.kind == "lbrace":
                    grp = self._pull_group(src, x, brace=True, fid=fid)
                    if grp is None:
                        unpull()
                        break
                    pulled.extend(grp)
                    committed = len(pulled)
                elif x.kind in ("letter", "other") or (
                    x.kind == "cs" and len(x.text) == 1
                ):
                    pulled.append(x)
                    committed = len(pulled)
                else:
                    unpull(x)
                    break
                continue
            if s.startswith("d") and len(s) == _SLOT_PAIR_LEN:
                if s[1:] == "{}":
                    if x.kind == "lbrace":
                        grp = self._pull_group(src, x, brace=True, fid=fid)
                        if grp is None:
                            unpull()
                            break
                        pulled.extend(grp)
                        committed = len(pulled)
                    else:
                        unpull(x)
                elif x.kind != "cs" and x.text == s[1]:
                    seq, closer = _pull_delim_pair(src, x, s[2], fid=fid)
                    if closer is None:
                        src.unread(seq)
                        unpull()
                        break
                    pulled.extend(seq)
                    committed = len(pulled)
                else:
                    unpull(x)
                continue
            if s.startswith("t") and len(s) == _SLOT_TEST_LEN:
                if x.kind != "cs" and x.text == s[1]:
                    pulled.append(x)
                    committed = len(pulled)
                else:
                    unpull(x)
                continue
        return pulled[:committed]

    @staticmethod
    def _absorb_grp_tail(
        src: TokenSource,
        fid: int,
        *,
        brace: bool,
        depth: int,
        g_depth: int = 0,
    ) -> list[Tok] | None:
        seq: list[Tok] = []
        while True:
            y = src.read()
            if y is None or _is_arg_stop(y, fid, par=False):
                if y is not None:
                    src.unread([y])
                src.unread(seq)
                return None
            seq.append(y)
            delta, g_depth = delim_step(y, brace=brace, g_depth=g_depth)
            depth += delta
            if depth == 0:
                return seq

    def _absorb_spec(  # noqa: C901, PLR0912, PLR0915 -- gullet arg spec absorption
        self: Segmenter,
        src: TokenSource,
        fid: int,
        spec: list,
        cont: tuple | None = None,
    ) -> list[Tok]:
        pulled: list[Tok] = []
        committed = 0
        unpull, peek = _pull_cursor(src, fid, pulled, lambda: committed)

        def _pull_brace(tok: Tok) -> list[Tok] | None:
            return self._pull_group(src, tok, brace=True, fid=fid)

        def e_arg_tail() -> None:
            nonlocal committed
            tail = _pull_embell_arg(peek, _pull_brace, unpull)
            if tail:
                pulled.extend(tail)
                committed = len(pulled)

        for ai, a in enumerate(spec):
            kind = a.kind
            if kind in (
                ParamKind.MAND,
                ParamKind.OPT,
                ParamKind.DELIM_OPT,
                ParamKind.DELIM_REQ,
                ParamKind.OPT_GROUP,
            ):
                if ai == 0 and cont is not None and cont[0] == "grp":
                    _tag, c_brace, c_depth, *c_rest = cont
                    hit0 = self._absorb_grp_tail(
                        src,
                        fid,
                        brace=c_brace,
                        depth=c_depth,
                        g_depth=c_rest[0] if c_rest else 0,
                    )
                    if hit0 is None:
                        unpull()
                        break
                    pulled.extend(hit0)
                    committed = len(pulled)
                    continue
                x = peek()
                if x is None:
                    unpull()
                    break
                if kind is ParamKind.MAND:
                    if x.kind == "lbrace":
                        grp = self._pull_group(src, x, brace=True, fid=fid)
                        if grp is None:
                            unpull()
                            break
                        pulled.extend(grp)
                        committed = len(pulled)
                    elif x.kind == "cs" or (x.kind == "other" and x.text == "["):
                        unpull(x)
                        break
                    else:
                        pulled.append(x)
                        committed = len(pulled)
                    continue
                op = a.open_ch or "["
                cl = a.close_ch or "]"
                if (op, cl) in (("{", "}"), ("[", "]")):
                    if x.kind == ("lbrace" if op == "{" else "other") and x.text == op:
                        grp = self._pull_group(src, x, brace=op == "{", fid=fid)
                        if grp is None:
                            unpull()
                            break
                        pulled.extend(grp)
                        committed = len(pulled)
                    else:
                        unpull(x)
                        if kind is ParamKind.DELIM_REQ:
                            break
                elif x.kind != "cs" and x.text == op:
                    dtoks, closer = _pull_delim_pair(src, x, cl, fid=fid)
                    if closer is None:
                        src.unread(dtoks)
                        unpull()
                        break
                    pulled.extend(dtoks)
                    committed = len(pulled)
                else:
                    unpull(x)
                    if kind is ParamKind.DELIM_REQ:
                        break
                continue
            if kind in (ParamKind.STAR, ParamKind.TEST):
                x = peek()
                if x is None:
                    unpull()
                    break
                if x.kind == "other" and x.text == (a.test_ch or "*"):
                    pulled.append(x)
                    committed = len(pulled)
                else:
                    unpull(x)
                continue
            if kind is ParamKind.EMBEL and a.embel_chars:
                rest = list(dict.fromkeys(a.embel_chars))
                if ai == 0 and cont is not None and cont[0] == "e-arg":
                    e_arg_tail()
                while rest:
                    x = peek()
                    if x is None:
                        unpull()
                        break
                    if x.kind == "cs" or x.text not in rest:
                        unpull(x)
                        break
                    rest.remove(x.text)
                    pulled.append(x)
                    committed = len(pulled)
                    e_arg_tail()
                continue
            if kind is ParamKind.UNTIL and a.delim_toks:
                init_seq: list[Tok] = (
                    list(cont[1])
                    if ai == 0 and cont is not None and cont[0] == "delim"
                    else []
                )
                first_d: Tok | None = None
                if not init_seq:
                    first_d = peek()
                    if first_d is None:
                        unpull()
                        break
                dtoks, matched = _pull_delim_seq(
                    src,
                    list(a.delim_toks),
                    _pull_brace,
                    first=first_d,
                    initial_seq=init_seq,
                    fid=fid,
                )
                if not matched:
                    if dtoks:
                        src.unread(dtoks)
                    unpull()
                    break
                pulled.extend(dtoks)
                committed = len(pulled)
                continue
            if kind is ParamKind.UNTIL_GROUP:
                x = peek()
                if x is None:
                    unpull()
                    break
                gtoks = _pull_until_group(src, x, fid=fid)
                if gtoks is None:
                    unpull()
                    break
                pulled.extend(gtoks)
                committed = len(pulled)
                continue
        return pulled[:committed]

    def _keyarg_tail(  # noqa: C901, PLR0912 -- macro body tail classification
        self: Segmenter, m: object, src: TokenSource | None = None, depth: int = 0
    ) -> str | None:
        if depth >= _KEYARG_TAIL_DEPTH or m is None:
            return None
        name: str | None = None
        body = getattr(m, "body", None)
        if isinstance(body, list):
            for x in reversed(body):
                if x.kind in ("space", "eol_par"):
                    continue
                if x.kind == "cs":
                    name = x.text
                break
        elif isinstance(body, str):
            mm = _KEYARG_TAIL_RX.search(body)
            if mm is not None:
                name = mm.group(1)
        elif isinstance(m, Tok):
            if m.kind == "cs":
                name = m.text
        elif isinstance(m, str):
            name = m
        if name is None:
            return None
        if _cite_ref_type(name) is not None or name in PROTECT_NAMES:
            return name
        tab = getattr(src, "macros", None) or self.state.macros
        m2 = tab.resolve(tab.lookup(name))
        if m2 is None or m2 is m:
            return None
        return self._keyarg_tail(m2, src, depth + 1)

    def _cite_ref_mand(self: Segmenter, name: str) -> int:
        e = _tables.REGISTRY.lookup_cmd(name)
        if e is None or not e.spec:
            return 1
        return max(1, sum(1 for s in e.spec if s.kind in ("m", "v", "n")))

    def _pend_spec_of(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- mirrors _group_surface slot dispatch
        self: Segmenter, name: str, src: TokenSource
    ) -> tuple[list[str] | MacroDef | None, str]:
        if name in _VERB_LIKE:
            return None, ""
        if name in _ENV_CS:
            return ["m"], ""
        if name in _MATH_DELIM_CS:
            return None, ""
        if _cite_ref_type(name) is not None:
            return _call_slots(["m"] * self._cite_ref_mand(name)), name
        if name in PROTECT_NAMES:
            return _pend_call_slots(name), name
        if name == "href":
            return ["o", "m"], ""
        if name == "hyperref":
            return list(_HYPERREF_SLOTS), ""
        if COND_RX.match(name):
            slots = _cond_slots(name)
            return (slots or None), ""
        if name in INPUT_SCAN_CMDS:
            return (
                (list(_PEND_CALL2) if name in IMPORT2_CMDS else list(_PEND_CALL1)),
                "",
            )
        m = self._resolve_macro(src, name)
        if getattr(m, "kind", "") in ("env_begin", "env_end"):
            return None, ""
        if name in CHUNK_ARG_NAMES:
            spec_ir, tidx = CHUNK_ARG_SPEC[name]
            slots = ["s"]
            for s2 in spec_ir[:tidx]:
                sl = _pend_slot_of(s2)
                if sl is None:
                    break
                slots.append(sl)
            return slots, ""
        if name in PROTECT_BLOCK_NAMES:
            return ["o", "m"], ""
        if name in BOUNDARY_NAMES:
            spec = BOUNDARY_TAIL.get(name)
            if spec is None:
                return None, ""
            mslots = [
                "n" if a.kind == "n" else "m" for a in spec if a.kind in ("m", "v", "n")
            ]
            return _call_slots(mslots), ""
        if name == "\\":
            return list(_BSBS_SLOTS), ""
        if name in TRANSPARENT_HEAD_SPEC:
            slots_th: list[str] = []
            for s2 in TRANSPARENT_HEAD_SPEC[name]:
                sl = _pend_slot_of(s2)
                if sl is None:
                    break
                slots_th.append(sl)
            return slots_th or None, ""
        if _accent_cs(name):
            return list(_ACCENT_SLOTS), ""
        if _inline_lit_cs(name):
            return None, ""
        if getattr(m, "kind", "") in ("opaque", "math"):
            return cast("MacroDef", m), ""
        if name in PAIR_BLOCK_ALL:
            return None, ""
        if m is None and name in TRANSPARENT_NAMES:
            return None, ""
        e = _tables.REGISTRY.fallback_cmd(name) if m is None else None
        if e is not None:
            if e.policy in ("literal", "transparent"):
                return None, ""
            spec2 = list(e.spec)
            if e.policy == "chunk-arg":
                slots: list[str] = []
                for s2 in spec2:
                    role = s2.role.value
                    if role in ("text", "opt-text"):
                        break
                    sl = _pend_slot_of(s2)
                    if sl is None:
                        break
                    slots.append(sl)
                return slots or None, ""
            mslots = [
                "n" if s2.kind == "n" else "m"
                for s2 in spec2
                if s2.kind in ("m", "v", "n")
            ]
            return _call_slots(mslots), ""
        ka = self._keyarg_tail(m, src)
        if ka is not None:
            return _pend_call_slots(ka), ka
        return list(_PEND_PROBE), ""

    def _grp_pending(
        self: Segmenter, src: TokenSource
    ) -> tuple[list[str] | _PendRem, str] | None:
        toks = self._open_toks
        for i in range(len(toks) - 1, -1, -1):
            x = toks[i]
            if x.kind != "cs":
                continue
            pend, ka = self._pend_spec_of(x.text, src)
            if pend is None:
                continue
            if isinstance(pend, list):
                rem = self._slots_walk_toks(toks, i + 1, pend)
                return (rem, ka) if rem else None
            rem2 = self._grp_spec_walk(toks, i, pend)[2]
            return (rem2, rem2.ka) if rem2 is not None else None
        return None

    def _absorb_pending(  # noqa: C901 -- slot list vs spec remainder absorption
        self: Segmenter, t: Tok, src: TokenSource
    ) -> bool:
        o = self._open_origin
        hit = self._grp_pending(src)
        if hit is None or o is None:
            return False
        pend, ka = hit
        src.unread([t])
        if isinstance(pend, _PendRem):
            got = self._absorb_spec(src, o[0], pend.spec, pend.cont)
            ka_got: list[Tok] = []
            ks = pend.ka_slots
            if pend.ka_cont is not None:
                _tag, k_brace, k_depth, *k_rest = pend.ka_cont
                tail = self._absorb_grp_tail(
                    src,
                    o[0],
                    brace=k_brace,
                    depth=k_depth,
                    g_depth=k_rest[0] if k_rest else 0,
                )
                if tail is None:
                    ks = []
                else:
                    ka_got.extend(tail)
                    ks = ks[1:]
            if ks:
                ka_got.extend(self._absorb_slots(src, o[0], ks))
            got += ka_got
            warn_pool = ka_got
        else:
            got = self._absorb_slots(src, o[0], pend)
            warn_pool = got
        if ka and not any(x.kind == "lbrace" for x in warn_pool):
            self.state.warnings.append(
                ScanWarning("keyarg_unbound", len(self.vt), f"\\{ka} 尾参缺席")
            )
        if not got:
            x = src.read()
            if x is not None and x is not t:
                src.unread([x])
            return False
        self._open_toks.extend(got)
        end_pos = max(x.pos[2] for x in got)
        if end_pos > self._cons(o[0]):
            vext = self._cover_to(o[0], end_pos)
            if self._open_vspan is not None:
                self._open_vspan = Span(self._open_vspan.start, vext.end)
            self._open_origin = (o[0], o[1], end_pos)
        return True
