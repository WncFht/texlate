r"""``latex/segmenter`` 组内 surface 扫描引擎（``_grp_*``）。"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    NamedTuple,
    cast,
)

import texlate.latex.tables as _tables
from texlate.latex.gullet import (
    Arg,
)
from texlate.latex.model import (
    PhType,
    ScanWarning,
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
    DIMEN_TAIL_KIND,
    FILENAME_CHARS,
    IMPORT2_CMDS,
    INPUT_SCAN_CMDS,
    MAX_GEN,
    PAIR_BLOCK_ALL,
    PAIR_BLOCK_CMDS,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
)

from ._common import (
    _ACCENT_SLOTS,
    _ENV_CS,
    _FOREACH_NAMES,
    _GRP_SCAN_CAP,
    _HYPERREF_BRACE_MAX,
    _HYPERREF_SLOTS,
    _MATH_OPEN_CS,
    _PROTECT_TYP,
    _TAIL_RX,
    _VERB_LIKE,
    _accent_cs,
    _chunk_spec_cached,
    _cite_ref_type,
    _cond_slots,
    _env_ph_type,
    _gspec_elem,
    _hyperref_brace_split,
    _inline_lit_cs,
    _pend_call_slots,
    _prose_arg_hit,
    _slot_elem,
    _verb_delim_tok,
    _WSpec,
)
from .args.read import delim_step

if TYPE_CHECKING:
    from texlate.latex.segmenter import Segmenter

r"""``Segmenter`` 组内 surface 收拢引擎——``_close_group``/``_grp_pending`` 的
组内对价（``_grp_*`` 族）；流侧 pend/absorb 机械在 ``pending.py``。"""


class _PendRem(NamedTuple):
    spec: list
    cont: tuple | None
    ka_slots: list[str]
    ka_cont: tuple | None
    ka: str


class _GrpScan:
    def _grp_delim_body_end(
        self: Segmenter, toks: list[Tok], i: int, j: int
    ) -> int | None:
        d = toks[j]
        n = len(toks)
        k = j + 1
        while k < n and k - i < _GRP_SCAN_CAP:
            x = toks[k]
            if x.kind == "eol_par" or (
                x.kind == "space"
                and "\n" in self.file_texts[x.pos[0]][x.pos[1] : x.pos[2]]
            ):
                return None
            if d.kind == "cs":
                if x.kind == "cs":
                    return k + 1
            elif x.kind == d.kind and x.text == d.text:
                return k + 1
            k += 1
        return None

    def _grp_verb_end(self: Segmenter, toks: list[Tok], i: int) -> int | None:
        n = len(toks)
        name = toks[i].text
        j = i + 1
        if name.startswith("verb") and j < n and toks[j].text == "*":
            j += 1
        if name == "lstinline":
            j = self._grp_skip_ws(toks, j)
            if j < n and toks[j].kind == "other" and toks[j].text == "[":
                e = self._grp_bal(toks, j, brace=False)
                if e is not None:
                    j = self._grp_skip_ws(toks, e)
        if j >= n or toks[j].kind in ("space", "eol_par"):
            return None
        if toks[j].kind == "lbrace":
            return self._grp_bal(toks, j, brace=True)
        return self._grp_delim_body_end(toks, i, j)

    @staticmethod
    def _grp_open_tail(
        toks: list[Tok], i: int, *, brace: bool
    ) -> tuple[str, bool, int, int] | None:
        depth = 0
        g_depth = 0
        for x in toks[i:]:
            if x.kind == "eol_par":
                return None
            delta, g_depth = delim_step(x, brace=brace, g_depth=g_depth)
            depth += delta
            if depth == 0:
                return None
        return ("grp", brace, depth, g_depth) if depth else None

    def _grp_spec_walk(
        self: Segmenter, toks: list[Tok], i: int, m: object
    ) -> tuple[int, list[tuple[int, int, int]], _PendRem | None]:
        ka = self._keyarg_tail(m)
        ka_slots = _pend_call_slots(ka) if ka is not None else []
        spec = list(getattr(m, "spec", []))
        res = self._walk_spec_toks(toks, i + 1, [_gspec_elem(a) for a in spec])
        end, cand = res.end, res.cand
        rem: _PendRem | None = None
        if res.rem is not None:
            if res.e_rest is not None:
                resid = Arg(
                    "e", delim=[Tok("other", c, (-1, -1, -1)) for c in res.e_rest]
                )
                rem = _PendRem(
                    [resid, *spec[res.rem + 1 :]],
                    res.cont,
                    ka_slots,
                    None,
                    ka or "",
                )
            else:
                rem = _PendRem(spec[res.rem :], res.cont, ka_slots, None, ka or "")
        elif ka is not None:
            kres = self._walk_spec_toks(
                toks,
                end,
                [_slot_elem(s, cont_ok=s == "o") for s in ka_slots],
            )
            end = kres.end
            if kres.rem is not None:
                rem = _PendRem([], None, ka_slots[kres.rem :], kres.cont, ka)
        return end, cand, rem

    def _grp_opaque_args(
        self: Segmenter, toks: list[Tok], i: int, name: str, m: object
    ) -> tuple[int, list[tuple[int, int]]]:
        end, cand, _rem = self._grp_spec_walk(toks, i, m)
        return end, [
            (a0, a1)
            for nth2, a0, a1 in cand
            if _prose_arg_hit(name, nth2, self._grp_surfs(toks[a0 + 1 : a1 - 1]))
        ]

    def _group_surface(self: Segmenter) -> list[str] | None:
        return self._grp_scan(self._open_toks)

    def _grp_emit_carved(  # noqa: PLR0913, PLR0917 -- carve emission context
        self: Segmenter,
        out: list[str],
        toks: list[Tok],
        i: int,
        j2: int,
        spans: list[tuple[int, int]],
        depth: int,
        warn_tag: str,
    ) -> int:
        if spans and depth >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", len(self.vt), warn_tag)
            )
            spans = []
        cur = i
        for a0, a1 in spans:
            sub = self._grp_scan(toks[a0 + 1 : a1 - 1], depth + 1)
            if sub is None:
                continue
            self._cat_surf(
                out,
                self._grp_ph(PhType.CMD, self._grp_surfs(toks[cur : a0 + 1])),
            )
            self._cat_surf(out, "\n\n".join(sub))
            cur = a1 - 1
        self._cat_surf(out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[cur:j2])))
        return j2

    def _grp_scan(  # noqa: C901, PLR0912, PLR0915 -- in-group protected span dispatch
        self: Segmenter, toks: list[Tok], depth: int = 0
    ) -> list[str] | None:
        segs: list[str] = []
        out: list[str] = []
        i, n = 0, len(toks)
        while i < n:
            t = toks[i]
            if t.kind == "eol_par":
                segs.append("".join(out))
                out = []
                i += 1
                continue
            if t.kind == "mathshift":
                j = self._grp_math_end(toks, i)
                if j is None:
                    self._cat_surf(out, self._tok_surface(t))
                    i += 1
                    continue
                dbl = i + 1 < n and toks[i + 1].kind == "mathshift"
                self._cat_surf(
                    out,
                    self._grp_ph(
                        PhType.DMATH if dbl else PhType.MATH,
                        self._grp_surfs(toks[i:j]),
                    ),
                )
                i = j
                continue
            if t.kind != "cs":
                self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            name = t.text
            if name in _VERB_LIKE:
                j = self._grp_verb_end(toks, i)
                if j is None:
                    self._cat_surf(out, self._tok_surface(t))
                    i += 1
                    continue
                self._cat_surf(
                    out, self._grp_ph(PhType.VERB, self._grp_surfs(toks[i:j]))
                )
                i = j
                continue
            if name in _ENV_CS:
                hit = self._grp_envtag(toks, i)
                if hit is None:
                    self._cat_surf(
                        out, self._grp_ph(PhType.ENVTAG, self._tok_surface(t))
                    )
                    i += 1
                    continue
                env, j = hit
                if name == "begin":
                    reg = self.state.macros.lookup_env(env)
                    ae = self._argspec_env(env, reg)
                    typ = _env_ph_type(env, ae, reg)
                    if typ is not None:
                        e = self._grp_find_env_end(toks, j, env)
                        if e is not None:
                            self._cat_surf(
                                out, self._grp_ph(typ, self._grp_surfs(toks[i:e]))
                            )
                            i = e
                            continue
                        # 无配对 \end 的保护族环境回退整组 literal，避免留下孤开 tag
                        return None
                    j = self._grp_env_args_end(toks, j, env, reg, ae)
                self._cat_surf(
                    out, self._grp_ph(PhType.ENVTAG, self._grp_surfs(toks[i:j]))
                )
                i = j
                continue
            if name in _MATH_OPEN_CS:
                j = self._grp_delim_end(toks, i, "]" if name == "[" else ")")
                if j is not None:
                    self._cat_surf(
                        out,
                        self._grp_ph(
                            PhType.DMATH if name == "[" else PhType.MATH,
                            self._grp_surfs(toks[i:j]),
                        ),
                    )
                    i = j
                    continue
                self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            fam = _cite_ref_type(name)
            if fam is not None:
                j = self._grp_call_end(toks, i, self._cite_ref_mand(name))
                self._cat_surf(out, self._grp_ph(fam, self._grp_surfs(toks[i:j])))
                i = j
                continue
            if name in PROTECT_NAMES:
                j = self._grp_call_end(toks, i, 2 if name == "inputminted" else 1)
                if name in ("url", "path"):
                    k2 = i + 1
                    if k2 < n and toks[k2].kind == "other" and toks[k2].text == "*":
                        k2 += 1
                    if j == k2 and k2 < n and _verb_delim_tok(toks[k2]):
                        e2 = self._grp_delim_body_end(toks, i, k2)
                        if e2 is not None:
                            j = e2
                self._cat_surf(
                    out,
                    self._grp_ph(
                        _PROTECT_TYP.get(name, PhType.CMD),
                        self._grp_surfs(toks[i:j]),
                    ),
                )
                i = j
                continue
            if name == "href":
                k = i + 1
                while k < n and toks[k].kind == "space":
                    k += 1
                ph_start = k
                if k < n and toks[k].kind == "other" and toks[k].text == "[":
                    e_opt = self._grp_bal(toks, k, brace=False)
                    if e_opt is None:
                        self._cat_surf(out, self._tok_surface(t))
                        i += 1
                        continue
                    k = e_opt
                    while k < n and toks[k].kind == "space":
                        k += 1
                e = (
                    self._grp_bal(toks, k, brace=True)
                    if k < n and toks[k].kind == "lbrace"
                    else None
                )
                if e is None:
                    self._cat_surf(out, self._tok_surface(t))
                    i += 1
                    continue
                self._cat_surf(out, self._grp_surfs(toks[i:ph_start]))
                self._cat_surf(
                    out, self._grp_ph(PhType.HREF, self._grp_surfs(toks[ph_start:e]))
                )
                i = e
                continue
            if name == "hyperref":
                k = i + 1
                if k < n and toks[k].kind == "other" and toks[k].text == "*":
                    k += 1
                while k < n and toks[k].kind == "space":
                    k += 1
                if k < n and toks[k].kind == "lbrace":
                    cand = self._walk_spec_toks(
                        toks, k, (_WSpec("mand"),) * _HYPERREF_BRACE_MAX
                    ).cand
                    if cand:
                        n_key, _ = _hyperref_brace_split(len(cand))
                        j = cand[n_key - 1][2]
                    else:
                        j = i + 1
                else:
                    j = self._walk_spec_toks(
                        toks, i + 1, [_slot_elem(s) for s in _HYPERREF_SLOTS]
                    ).end
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j]))
                )
                i = j
                continue
            if COND_RX.match(name):
                j = self._walk_spec_toks(
                    toks, i + 1, [_slot_elem(s) for s in _cond_slots(name)]
                ).end
                self._cat_surf(
                    out, self._grp_ph(PhType.COND, self._grp_surfs(toks[i:j]))
                )
                i = j
                continue
            if name in INPUT_SCAN_CMDS:
                k = i + 1
                while k < n and toks[k].kind == "space":
                    k += 1
                if (
                    k < n
                    and toks[k].kind in ("letter", "other")
                    and all(c in FILENAME_CHARS for c in toks[k].text)
                ):
                    j = k + 1
                    while (
                        j < n
                        and toks[j].kind in ("letter", "other")
                        and all(c in FILENAME_CHARS for c in toks[j].text)
                    ):
                        j += 1
                elif (
                    k < n
                    and toks[k].kind in ("letter", "other")
                    and toks[k].text == '"'
                ):
                    j = k + 1
                    while j < n and not (
                        toks[j].kind in ("letter", "other") and toks[j].text == '"'
                    ):
                        j += 1
                    if j < n:
                        j += 1
                elif k < n and toks[k].kind == "cs":
                    self.state.input_dyn += 1
                    j = k + 1
                else:
                    j = self._grp_call_end(toks, i, 2 if name in IMPORT2_CMDS else 1)
                    if any(tk.kind == "cs" for tk in toks[k:j]):
                        self.state.input_dyn += 1
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j]))
                )
                i = j
                continue
            em = self._grp_env_macro(t)
            if em is not None:
                ek, eenv = em
                reg2 = self.state.macros.lookup_env(eenv)
                ae2 = self._argspec_env(eenv, reg2) if ek == "env_begin" else None
                typ = _env_ph_type(eenv, ae2, reg2) if ek == "env_begin" else None
                e = (
                    self._grp_find_env_end(toks, i + 1, eenv)
                    if typ is not None
                    else None
                )
                if e is not None:
                    self._cat_surf(
                        out,
                        self._grp_ph(cast("PhType", typ), self._grp_surfs(toks[i:e])),
                    )
                    i = e
                    continue
                if ek == "env_begin" and typ is not None:
                    return None
                j2 = i + 1
                if ek == "env_begin":
                    j2 = self._grp_env_args_end(toks, j2, eenv, reg2, ae2)
                self._cat_surf(
                    out, self._grp_ph(PhType.ENVTAG, self._grp_surfs(toks[i:j2]))
                )
                i = j2
                continue
            if name in CHUNK_ARG_NAMES:
                spec_s, tidx = CHUNK_ARG_SPEC.get(name, ("om", 1))
                k = self._walk_spec_toks(toks, i + 1, [_WSpec("star")]).end
                j2 = self._grp_spec_args_end(
                    toks, k, _chunk_spec_cached(spec_s)[:tidx], (), None
                )
                k = j2
                while k < n and toks[k].kind == "space":
                    k += 1
                e2 = (
                    self._grp_bal(toks, k, brace=True)
                    if k < n and toks[k].kind == "lbrace"
                    else None
                )
                if e2 is None:
                    self._cat_surf(out, self._tok_surface(t))
                    i += 1
                    continue
                if not self._grp_surfs(toks[k + 1 : e2 - 1]).strip():
                    self._cat_surf(out, self._grp_surfs(toks[i:e2]))
                    i = e2
                    continue
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:k]))
                )
                i = k
                continue
            if name in PROTECT_BLOCK_NAMES:
                e = self._grp_protect_block_end(toks, i)
                self._cat_surf(
                    out, self._grp_ph(PhType.AUTHOR, self._grp_surfs(toks[i:e]))
                )
                i = e
                continue
            if name in BOUNDARY_NAMES:
                spec = BOUNDARY_TAIL.get(name)
                j = i + 1
                kind = DIMEN_TAIL_KIND.get(name)
                if kind is not None:
                    e2 = self._grp_tail_end(toks, j, _TAIL_RX[kind])
                    if e2 is not None:
                        j = e2
                elif spec is not None:
                    j = self._grp_spec_args_end(toks, i + 1, spec, (), None)
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j]))
                )
                i = j
                continue
            if name == "\\":
                j2 = self._grp_bsbs(toks, i)
                if j2 is not None:
                    self._cat_surf(
                        out,
                        self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j2])),
                    )
                    i = j2
                    continue
                self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            if name in TRANSPARENT_HEAD_SPEC:
                j2 = self._grp_spec_args_end(
                    toks,
                    i + 1,
                    TRANSPARENT_HEAD_SPEC[name],
                    (),
                    None,
                    allow_single_token=False,
                )
                if j2 > i + 1:
                    self._cat_surf(
                        out,
                        self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j2])),
                    )
                    i = j2
                    continue
                self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            kind2 = DIMEN_TAIL_KIND.get(name)
            j2 = self._grp_tail_end(
                toks, i + 1, _TAIL_RX[kind2 if kind2 is not None else "assign"]
            )
            if j2 is not None:
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j2]))
                )
                i = j2
                continue
            if _accent_cs(name):
                j = self._walk_spec_toks(
                    toks, i + 1, [_slot_elem(s) for s in _ACCENT_SLOTS]
                ).end
                if j > i + 1:
                    self._cat_surf(
                        out,
                        self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j])),
                    )
                    i = j
                    continue
                self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            if _inline_lit_cs(name):
                if name == "$":
                    self._cat_surf(out, self._grp_ph(PhType.CMD, self._tok_surface(t)))
                else:
                    self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            m2 = self.state.macros.resolve(self.state.macros.lookup(name))
            if getattr(m2, "kind", "") in ("opaque", "math"):
                j2, spans = self._grp_opaque_args(toks, i, name, m2)
                i = self._grp_emit_carved(
                    out, toks, i, j2, spans, depth, f"grp-opaque:{name}"
                )
                continue
            if name in PAIR_BLOCK_ALL:
                if name not in PAIR_BLOCK_CMDS:
                    self._cat_surf(out, self._grp_ph(PhType.CMD, self._tok_surface(t)))
                    i += 1
                    continue
                e3 = self._grp_pair_end(toks, i + 1, name, PAIR_BLOCK_CMDS[name])
                if e3 is not None:
                    self._cat_surf(
                        out,
                        self._grp_ph(PhType.ENV, self._grp_surfs(toks[i:e3])),
                    )
                    i = e3
                    continue
            if m2 is None and name in _FOREACH_NAMES:
                j3 = self._grp_foreach_end(toks, i)
                if j3 is not None:
                    self._cat_surf(
                        out,
                        self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j3])),
                    )
                    i = j3
                    continue
            if m2 is None and name in TRANSPARENT_NAMES and name != "footnotemark":
                self._cat_surf(out, self._tok_surface(t))
                i += 1
                continue
            if m2 is None and name == "footnotemark":
                j2 = self._grp_spec_args_end(
                    toks, i + 1, _chunk_spec_cached("o"), (), None
                )
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j2]))
                )
                i = j2
                continue
            e2 = _tables.argspec_lookup(name) if m2 is None else None
            if e2 is not None:
                policy = e2.policy
                if policy in ("literal", "transparent"):
                    self._cat_surf(out, self._tok_surface(t))
                    i += 1
                    continue
                spec2 = _chunk_spec_cached(e2.signature)
                if policy == "chunk-arg":
                    j2 = self._grp_spec_args_end(toks, i + 1, spec2, e2.arg_roles, None)
                    if j2 > i + 1:
                        self._cat_surf(
                            out,
                            self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j2])),
                        )
                        i = j2
                        continue
                    self._cat_surf(out, self._tok_surface(t))
                    i += 1
                    continue
                if name == "tikz" and policy in ("protect", "key"):
                    j3 = self._grp_tikz_end(toks, i)
                    if j3 is not None:
                        self._cat_surf(
                            out,
                            self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j3])),
                        )
                        i = j3
                        continue
                mand = sum(1 for s in spec2 if s.kind in ("m", "v", "n"))
                j2 = self._grp_call_end(toks, i, mand)
                self._cat_surf(
                    out, self._grp_ph(PhType.CMD, self._grp_surfs(toks[i:j2]))
                )
                i = j2
                continue
            res = self._grp_probe_end(toks, i)
            if res is not None:
                spans = self._grp_probe_prose_args(toks, res, name)
                i = self._grp_emit_carved(
                    out, toks, i, res.end, spans, depth, f"grp-probe:{name}"
                )
                continue
            self._cat_surf(out, self._tok_surface(t))
            i += 1
        segs.append("".join(out))
        return segs
