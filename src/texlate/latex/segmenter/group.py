r"""``latex/segmenter`` 组收集、参数走查与组内探针。"""

from __future__ import annotations

from bisect import (
    bisect_left,
)
from typing import TYPE_CHECKING

import texlate.latex.tables as _tables
from texlate.core.texscan import (
    DEAD_ENVS,
    dead_end_anchored,
)
from texlate.latex.model import (
    PhType,
    env_opt_is_format,
)
from texlate.latex.tables import (
    ARG_TRANSPARENT_ENVS,
    ENV_MANDATORY_ARG,
    MATH_ENVS,
    OPAQUE_BODY_ENVS,
    PROTECTED_ENVS,
    looks_like_colspec,
)

from .args.read import delim_step
from .common import (
    _BSBS_SLOTS,
    _GRP_BSBS_CONTENT_RX,
    _GRP_SCAN_CAP,
    _GRP_TAIL_CAP,
    _KEYVAL_GROUP_RX,
    _PEND_PROBE,
    _aspec_elem,
    _call_slots,
    _ends_with_toks,
    _env_mand_count,
    _prose_arg_hit,
    _scan_envtag,
    _slot_elem,
    _WalkRes,
    _WSpec,
)

if TYPE_CHECKING:
    import re

    from texlate.latex.argspec import ArgParam
    from texlate.latex.mouth import (
        Tok,
    )
    from texlate.latex.segmenter import Segmenter
    from texlate.latex.tables import EnvEntry

r"""``Segmenter`` 组内再生保护段（``_grp_*`` 单遍扫描器族）。"""


class _Group:
    def _grp_ph(self: Segmenter, typ: PhType, body: str) -> str:
        # 暂存 _run_pending，run 转 chunk 才入 ph_map（literal 路径防 dead_ph）
        return self.state.issuer.new(
            typ, body, self._run_pending, self.state.ph_reserved
        )

    @staticmethod
    def _cat_surf(out: list[str], s: str) -> None:
        # \letters 后接字母补空格，防展开组内粘成未定义控制词
        if (
            out
            and s[:1].isalpha()
            and out[-1].startswith("\\")
            and out[-1][-1:].isalpha()
        ):
            out.append(" ")
        out.append(s)

    def _grp_surfs(self: Segmenter, toks: list[Tok]) -> str:
        out: list[str] = []
        for t in toks:
            self._cat_surf(out, self._tok_surface(t))
        return "".join(out)

    def _grp_envtag(self: Segmenter, toks: list[Tok], i: int) -> tuple[str, int] | None:
        n = len(toks)
        j = i + 1

        def pull() -> Tok | None:
            nonlocal j
            if j >= n:
                return None
            x = toks[j]
            j += 1
            return x

        hit = _scan_envtag(pull, self._tok_surface)
        return (hit[0], j) if hit is not None else None

    def _grp_env_macro(self: Segmenter, t: Tok) -> tuple[str, str] | None:
        m = self.state.macros.resolve(self.state.macros.lookup(t.text))
        kind = getattr(m, "kind", "")
        if kind in ("env_begin", "env_end"):
            return kind, getattr(m, "target_env", "")
        return None

    def _grp_find_env_end(  # noqa: C901 -- env begin/end/macro depth scan
        self: Segmenter, toks: list[Tok], i: int, env: str
    ) -> int | None:
        # comment 族不嵌套且仅行锚 \end{env} 闭合
        target = env.rstrip("*")
        dead = env in DEAD_ENVS
        depth = 1
        j = i
        while j < len(toks) and j - i < _GRP_SCAN_CAP:
            x = toks[j]
            if x.kind == "cs" and x.text in ("begin", "end"):
                hit = self._grp_envtag(toks, j)
                if hit is not None:
                    n2, e = hit
                    if dead:
                        if (
                            x.text == "end"
                            and n2 == env
                            and x.pos[0] == toks[e - 1].pos[0]
                            and dead_end_anchored(
                                self.file_texts[x.pos[0]],
                                env,
                                x.pos[1],
                                toks[e - 1].pos[2],
                            )
                        ):
                            return e
                        j = e
                        continue
                    if n2.rstrip("*") == target:
                        depth += 1 if x.text == "begin" else -1
                        if depth == 0:
                            return e
                    j = e
                    continue
            elif x.kind == "cs" and not dead:
                if x.text == "end" + target:
                    depth -= 1
                    if depth == 0:
                        return j + 1
                    j += 1
                    continue
                em = self._grp_env_macro(x)
                if em is not None and em[1].rstrip("*") == target:
                    depth += 1 if em[0] == "env_begin" else -1
                    if depth == 0:
                        return j + 1
            j += 1
        return None

    def _grp_math_end(self: Segmenter, toks: list[Tok], i: int) -> int | None:
        dbl = i + 1 < len(toks) and toks[i + 1].kind == "mathshift"
        j = i + 2 if dbl else i + 1
        n = len(toks)
        while j < n and j - i < _GRP_SCAN_CAP:
            if toks[j].kind == "mathshift":
                if dbl:
                    if j + 1 < n and toks[j + 1].kind == "mathshift":
                        return j + 2
                    j += 1
                    continue
                return j + 1
            j += 1
        return None

    def _grp_delim_end(
        self: Segmenter, toks: list[Tok], i: int, want: str
    ) -> int | None:
        j = i + 1
        n = len(toks)
        while j < n and j - i < _GRP_SCAN_CAP:
            x = toks[j]
            if x.kind == "cs" and x.text == want:
                return j + 1
            j += 1
        return None

    def _grp_pair_end(
        self: Segmenter, toks: list[Tok], i: int, open_: str, close: str
    ) -> int | None:
        n = len(toks)
        j = i
        while j < n and j - i < _GRP_SCAN_CAP:
            x = toks[j]
            if x.kind == "cs" and x.text == close:
                return j + 1
            if x.kind == "cs" and x.text == "end":
                hit = self._grp_envtag(toks, j)
                if hit is not None:
                    if hit[0] == open_:
                        return hit[1]
                    j = hit[1]
                    continue
            j += 1
        return None

    @staticmethod
    def _grp_bal(toks: list[Tok], i: int, *, brace: bool) -> int | None:
        # 组内 eol_par 视为终止（与流侧 _collect_group 有意不同）
        depth = 0
        g_depth = 0
        for j in range(i, len(toks)):
            x = toks[j]
            if x.kind == "eol_par":
                return None
            delta, g_depth = delim_step(x, brace=brace, g_depth=g_depth)
            if delta:
                depth += delta
                if depth == 0:
                    return j + 1
        return None

    def _walk_embell(
        self: Segmenter, toks: list[Tok], end: int, e_chars: tuple[str, ...]
    ) -> tuple[int, bool, bool, tuple[str, ...]]:
        n = len(toks)
        rest = list(e_chars)
        tail_pend = False
        while rest:
            k2 = end
            while k2 < n and toks[k2].kind == "space":
                k2 += 1
            if k2 >= n:
                return end, True, tail_pend, tuple(rest)
            if toks[k2].kind in ("cs", "eol_par") or toks[k2].text not in rest:
                break
            rest.remove(toks[k2].text)
            end = k2 + 1
            tail_pend = True
            k2 = end
            while k2 < n and toks[k2].kind == "space":
                k2 += 1
            if k2 >= n:
                continue
            tail_pend = False
            if toks[k2].kind == "lbrace":
                e = self._grp_bal(toks, k2, brace=True)
                if e is not None:
                    end = e
            elif toks[k2].kind not in ("cs", "eol_par"):
                end = k2 + 1
        return end, False, False, tuple(rest)

    def _walk_dseq(
        self: Segmenter, toks: list[Tok], k: int, delim_toks: tuple[Tok, ...]
    ) -> tuple[int | None, list[Tok] | None]:
        n = len(toks)
        kk = len(delim_toks)
        seq: list[Tok] = []
        k2 = k
        if toks[k].kind == "lbrace":
            e = self._grp_bal(toks, k2, brace=True)
            if e is None:
                return None, None
            seq.extend(toks[k2:e])
            k2 = e
        else:
            seq.append(toks[k2])
            k2 += 1
        while True:
            if _ends_with_toks(seq, delim_toks):
                return k2, None
            if k2 >= n:
                return None, seq[max(0, len(seq) - (kk - 1)) :]
            if toks[k2].kind == "eol_par":
                return None, None
            if toks[k2].kind == "lbrace":
                e = self._grp_bal(toks, k2, brace=True)
                if e is None:
                    return None, None
                seq.extend(toks[k2:e])
                k2 = e
            else:
                seq.append(toks[k2])
                k2 += 1

    def _walk_spec_toks(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- normalized slot dispatch
        self: Segmenter,
        toks: list[Tok],
        pos: int,
        elems: list[_WSpec] | tuple[_WSpec, ...],
    ) -> _WalkRes:
        n = len(toks)
        end = pos
        cand: list[tuple[int, int, int]] = []
        nth = 0
        for ei, el in enumerate(elems):
            k = end
            if el.ws:
                while k < n and toks[k].kind == "space":
                    k += 1
            if k >= n:
                return _WalkRes(end, cand, ei, None, None)
            x = toks[k]
            if x.kind == "eol_par":
                break
            start = end
            kind = el.kind
            if kind == "star":
                if x.kind == "other" and x.text == "*":
                    end = k + 1
            elif kind == "opt":
                if x.kind == "other" and x.text == "[":
                    e = self._grp_bal(toks, k, brace=False)
                    if e is None:
                        if el.cont_ok:
                            hit = self._grp_open_tail(toks, k, brace=False)
                            if hit is not None:
                                return _WalkRes(end, cand, ei, hit, None)
                        break
                    if el.role in ("text", "opt-text"):
                        break
                    if el.env is not None and not env_opt_is_format(
                        el.env, self._grp_surfs(toks[k + 1 : e - 1])
                    ):
                        break
                    cand.append((nth, k, e))
                    end = e
            elif kind == "mand":
                if x.kind != "lbrace":
                    break
                e = self._grp_bal(toks, k, brace=True)
                if e is None:
                    if el.cont_ok:
                        hit = self._grp_open_tail(toks, k, brace=True)
                        if hit is not None:
                            return _WalkRes(end, cand, ei, hit, None)
                    break
                cand.append((nth, k, e))
                end = e
            elif kind == "egrp":
                if x.kind != "lbrace" and not (x.kind == "other" and x.text == "["):
                    break
                e = self._grp_bal(toks, k, brace=x.kind == "lbrace")
                if e is None:
                    if el.cont_ok:
                        hit = self._grp_open_tail(toks, k, brace=x.kind == "lbrace")
                        if hit is not None:
                            return _WalkRes(end, cand, ei, hit, None)
                    break
                end = e
            elif kind == "name":
                if x.kind == "cs":
                    end = k + 1
                elif x.kind == "lbrace":
                    e = self._grp_bal(toks, k, brace=True)
                    if e is None or el.role in ("text", "opt-text"):
                        break
                    end = e
                else:
                    break
            elif kind == "marg":
                if x.kind == "lbrace":
                    e = self._grp_bal(toks, k, brace=True)
                    if e is None:
                        if el.cont_ok:
                            hit = self._grp_open_tail(toks, k, brace=True)
                            if hit is not None:
                                return _WalkRes(end, cand, ei, hit, None)
                        break
                    if el.role in ("text", "opt-text"):
                        break
                    cand.append((nth, k, e))
                    end = e
                elif x.kind == "cs" or (x.kind == "other" and x.text == "["):
                    break  # 必选参绝不吞 '['，单 token 参不跨 '\'
                elif not el.single_ok or el.role in ("text", "opt-text"):
                    break
                else:
                    end = k + 1
            elif kind == "bsbs":
                if x.kind == "other" and x.text == "[":
                    e = self._grp_bal(toks, k, brace=False)
                    if e is None or not _GRP_BSBS_CONTENT_RX.fullmatch(
                        self._grp_surfs(toks[k + 1 : e - 1])
                    ):
                        break
                    cand.append((nth, k, e))
                    end = e
            elif kind == "accent":
                if x.kind == "lbrace":
                    e = self._grp_bal(toks, k, brace=True)
                    if e is None:
                        break
                    end = e
                elif x.kind in ("letter", "other") or (
                    x.kind == "cs" and len(x.text) == 1
                ):
                    end = k + 1
                else:
                    break
            elif kind == "test":
                if x.text == el.test_c and not (el.no_cs and x.kind == "cs"):
                    end = k + 1
            elif kind == "dpair":
                if (el.open_c, el.close_c) == ("{", "}"):
                    if x.kind != "lbrace":
                        if el.req:
                            break
                        continue
                    e = self._grp_bal(toks, k, brace=True)
                    if e is None or el.role in ("text", "opt-text"):
                        break
                    end = e
                elif x.text != el.open_c or (el.no_cs and x.kind == "cs"):
                    if el.req:
                        break
                else:
                    k2 = k + 1
                    while (
                        k2 < n
                        and toks[k2].kind != "eol_par"
                        and (
                            toks[k2].text != el.close_c
                            or (el.no_cs and toks[k2].kind == "cs")
                        )
                    ):
                        k2 += 1
                    if k2 >= n:
                        return _WalkRes(end, cand, ei, None, None)
                    if toks[k2].kind == "eol_par":
                        break
                    if el.role in ("text", "opt-text"):
                        break
                    if el.env is not None and not env_opt_is_format(
                        el.env, self._grp_surfs(toks[k + 1 : k2])
                    ):
                        break
                    end = k2 + 1
            elif kind == "embell":
                end, stop, tail_pend, rest_t = self._walk_embell(toks, end, el.e_chars)
                if stop:
                    return _WalkRes(
                        end, cand, ei, ("e-arg",) if tail_pend else None, rest_t
                    )
            elif kind == "dseq":
                d_end, pend_ctx = self._walk_dseq(toks, k, el.delim_toks)
                if pend_ctx is not None:
                    return _WalkRes(end, cand, ei, ("delim", pend_ctx), None)
                if d_end is None:
                    break
                end = d_end
            elif kind == "ugroup":
                k2 = k
                while (
                    k2 < n and toks[k2].kind != "lbrace" and toks[k2].kind != "eol_par"
                ):
                    k2 += 1
                if k2 >= n:
                    return _WalkRes(end, cand, ei, None, None)
                if toks[k2].kind == "eol_par":
                    break
                end = k2
            if end > start:
                nth += 1
        return _WalkRes(end, cand, None, None, None)

    def _grp_call_end(self: Segmenter, toks: list[Tok], i: int, mand: int) -> int:
        elems = [_slot_elem(s) for s in _call_slots(["m"] * mand)]
        return self._walk_spec_toks(toks, i + 1, elems).end

    def _grp_keyval_tail_end(self: Segmenter, toks: list[Tok], j: int) -> int:
        n = len(toks)
        while True:
            k = j
            while k < n and toks[k].kind == "space":
                k += 1
            if k >= n or toks[k].kind != "lbrace":
                return j
            e = self._grp_bal(toks, k, brace=True)
            if (
                e is None
                or _KEYVAL_GROUP_RX.match(self._grp_surfs(toks[k + 1 : e - 1])) is None
            ):
                return j
            j = e

    def _grp_protect_block_end(self: Segmenter, toks: list[Tok], i: int) -> int:
        n = len(toks)
        end = i + 1
        k = i + 1
        while k < n and toks[k].kind == "space":
            k += 1
        if k < n and toks[k].kind == "other" and toks[k].text == "[":
            e = self._grp_bal(toks, k, brace=False)
            if e is not None:
                k = e
                while k < n and toks[k].kind == "space":
                    k += 1
        if k < n and toks[k].kind == "lbrace":
            e = self._grp_bal(toks, k, brace=True)
            if e is not None:
                end = e
        if end > i + 1:
            end = self._grp_keyval_tail_end(toks, end)
        return end

    @staticmethod
    def _grp_skip_ws(toks: list[Tok], j: int, *, allow_par: bool = True) -> int:
        while j < len(toks) and (
            toks[j].kind == "space" or (allow_par and toks[j].kind == "eol_par")
        ):
            j += 1
        return j

    def _grp_tail_end(
        self: Segmenter, toks: list[Tok], i: int, rx: re.Pattern[str]
    ) -> int | None:
        n = len(toks)
        parts: list[str] = []
        bounds = [0]
        j = i
        total = 0
        while j < n and total < _GRP_TAIL_CAP:
            x = toks[j]
            if x.kind == "eol_par":
                break
            s = self._tok_surface(x)
            parts.append(s)
            total += len(s)
            bounds.append(total)
            j += 1
        m = rx.match("".join(parts))
        if m is None or m.end() == 0:
            return None
        e = m.end()
        k = bisect_left(bounds, e)
        if k >= len(bounds) or bounds[k] != e:
            return None  # 匹配界落在 token 内部时不吃半截
        return i + k

    def _grp_tikz_end(self: Segmenter, toks: list[Tok], i: int) -> int | None:
        n = len(toks)
        j = i + 1
        while j < n and toks[j].kind == "space":
            j += 1
        if j >= n or not (
            toks[j].kind == "cs" or (toks[j].kind == "other" and toks[j].text in "([")
        ):
            return None
        depth = 0
        while j < n and j - i < _GRP_SCAN_CAP:
            x = toks[j]
            if x.kind == "eol_par" or (x.kind == "cs" and x.text == "end"):
                return None
            if x.kind == "lbrace" or (x.kind == "other" and x.text == "["):
                depth += 1
            elif x.kind == "rbrace" or (x.kind == "other" and x.text == "]"):
                if depth == 0:
                    return None
                depth -= 1
            elif x.kind == "other" and x.text == ";" and depth == 0:
                return j + 1
            j += 1
        return None

    @staticmethod
    def _grp_has_end(toks: list[Tok], start: int, end: int) -> bool:
        return any(
            toks[p].kind == "cs" and toks[p].text == "end" for p in range(start, end)
        )

    def _grp_foreach_list_end(self: Segmenter, toks: list[Tok], j: int) -> int | None:
        n = len(toks)
        j = self._grp_skip_ws(toks, j, allow_par=False)
        if j >= n or toks[j].kind == "eol_par":
            return None
        if toks[j].kind == "lbrace":
            end = self._grp_bal(toks, j, brace=True)
            if end is None or self._grp_has_end(toks, j, end):
                return None
            return end
        cs = toks[j]
        if (
            cs.kind == "cs"
            and cs.text != "end"
            and (cs.text[:1].isalpha() or cs.text[:1] == "@")
        ):
            return j + 1
        return None

    def _grp_foreach_end(  # noqa: C901 -- token-side foreach header scan
        self: Segmenter, toks: list[Tok], i: int
    ) -> int | None:
        n = len(toks)
        j = i + 1
        has_var = False
        while j < n and j - i < _GRP_SCAN_CAP:
            j = self._grp_skip_ws(toks, j, allow_par=False)
            if j >= n or j - i >= _GRP_SCAN_CAP or toks[j].kind == "eol_par":
                break
            x = toks[j]
            if x.kind == "cs":
                if x.text == "end":
                    break
                has_var = True
                j += 1
            elif x.kind == "other" and x.text == "[":
                end = self._grp_bal(toks, j, brace=False)
                if (
                    end is None
                    or end - i >= _GRP_SCAN_CAP
                    or self._grp_has_end(toks, j, end)
                ):
                    break
                j = end
            elif x.kind == "letter" and has_var:
                k = j
                while k < n and toks[k].kind == "letter":
                    k += 1
                word = "".join(toks[p].text for p in range(j, k))
                if word == "in" and (
                    k >= n or not (toks[k].kind == "other" and toks[k].text == "@")
                ):
                    return self._grp_foreach_list_end(toks, k)
                break
            elif x.kind == "other" and x.text in "/,():.":
                j += 1
            else:
                break
        return None

    def _grp_bsbs(self: Segmenter, toks: list[Tok], i: int) -> int | None:
        res = self._walk_spec_toks(toks, i + 1, [_slot_elem(s) for s in _BSBS_SLOTS])
        return res.end if res.cand else None

    def _grp_spec_args_end(  # noqa: PLR0913 -- token slice walk signature
        self: Segmenter,
        toks: list[Tok],
        j: int,
        spec: list[ArgParam],
        roles: tuple[str, ...],
        env: str | None,
        *,
        allow_single_token: bool = True,
    ) -> int:
        elems = [
            _aspec_elem(
                s,
                roles[si] if si < len(roles) else "skip",
                env,
                single_ok=allow_single_token,
            )
            for si, s in enumerate(spec)
        ]
        return self._walk_spec_toks(toks, j, elems).end

    def _argspec_env(self: Segmenter, env: str, reg: object | None) -> EnvEntry | None:
        if (
            reg is not None
            or env in OPAQUE_BODY_ENVS
            or env in MATH_ENVS
            or env in PROTECTED_ENVS
            or env in ARG_TRANSPARENT_ENVS
            or env in ENV_MANDATORY_ARG
        ):
            return None
        return _tables.REGISTRY.lookup_env(env)

    def _grp_env_args_end(
        self: Segmenter,
        toks: list[Tok],
        j: int,
        env: str,
        reg: object | None,
        ae: EnvEntry | None,
    ) -> int:
        if ae is not None and ae.spec:
            roles = tuple(p.role.value for p in ae.spec)
            return self._grp_spec_args_end(toks, j, list(ae.spec), roles, env)
        mand = _env_mand_count(env, reg)
        j = self._walk_spec_toks(
            toks, j, [*([_WSpec("opt", env=env)] * 3), *([_WSpec("mand")] * mand)]
        ).end
        if mand == 0:
            n = len(toks)
            k = j
            while k < n and toks[k].kind == "space":
                k += 1
            if k < n and toks[k].kind == "lbrace":
                e = self._grp_bal(toks, k, brace=True)
                if e is not None and looks_like_colspec(
                    self._grp_surfs(toks[k + 1 : e - 1])
                ):
                    j = e
        return j

    def _grp_probe_end(self: Segmenter, toks: list[Tok], i: int) -> _WalkRes | None:
        res = self._walk_spec_toks(toks, i + 1, [_slot_elem(s) for s in _PEND_PROBE])
        return res if res.end > i + 1 else None

    def _grp_probe_prose_args(
        self: Segmenter, toks: list[Tok], probe: _WalkRes, name: str
    ) -> list[tuple[int, int]]:
        return [
            (a0, a1)
            for nth, a0, a1 in probe.cand
            if toks[a0].kind == "lbrace"
            and _prose_arg_hit(name, nth, self._grp_surfs(toks[a0 + 1 : a1 - 1]))
        ]
