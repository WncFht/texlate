r"""``latex.segmenter.common.slots``: 待绑参槽列与 ``_WSpec`` 归一投影。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from texlate.latex.argspec import ParamKind
from texlate.latex.gullet import _tok_eq

from .tok import TokenSource, _is_arg_stop

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from texlate.latex.argspec import ArgParam
    from texlate.latex.mouth import Tok

# 槽字母：s=紧邻*(不跳ws), o=[..], m={..}, e={..}|[..], a=accent, b=[dimen], n=cs|{..}, dXY=定界对, tC=单测试符
_PEND_CALL1 = ("s", "o", "o", "o", "m")
_PEND_CALL2 = ("s", "o", "o", "o", "m", "m")
_PEND_PROBE = ("o", "m", "m", "m", "m", "m", "m")
_SLOT_PAIR_LEN = 3
_SLOT_TEST_LEN = 2

_HYPERREF_SLOTS: tuple[str, ...] = ("s", "e")
_HYPERREF_BRACE_MAX = 4
_BSBS_SLOTS: tuple[str, ...] = ("s", "b")
_ACCENT_SLOTS: tuple[str, ...] = ("a",)


def _hyperref_brace_split(n_groups: int) -> tuple[int, int]:
    if n_groups == _HYPERREF_BRACE_MAX:
        return 3, 4
    eff = 2 if n_groups == 3 else n_groups  # noqa: PLR2004 -- 3-group fallback to 2-arg form
    return 1, eff


def _ends_with_toks(seq: Sequence[Tok], delim: Sequence[Tok]) -> bool:
    k = len(delim)
    return len(seq) >= k and all(_tok_eq(seq[-k + j], delim[j]) for j in range(k))


def _pull_delim_pair(
    src: TokenSource, open_t: Tok, close_c: str, *, fid: int | None = None
) -> tuple[list[Tok], Tok | None]:
    dtoks = [open_t]
    while True:
        y = src.read()
        if y is None or _is_arg_stop(y, fid):
            if y is not None:
                dtoks.append(y)
            return dtoks, None
        dtoks.append(y)
        if y.kind != "cs" and y.text == close_c:
            return dtoks, y


def _pull_until_group(
    src: TokenSource, first: Tok, *, fid: int | None = None
) -> list[Tok] | None:
    if first.kind == "lbrace":
        src.unread([first])
        return []
    gtoks = [first]
    while True:
        y = src.read()
        if y is None or _is_arg_stop(y, fid):
            if y is not None:
                gtoks.append(y)
            src.unread(gtoks)
            return None
        if y.kind == "lbrace":
            src.unread([y])
            return gtoks
        gtoks.append(y)


def _pull_delim_seq(  # noqa: PLR0913 -- streaming sliding-window delimiter matcher
    src: TokenSource,
    delim: Sequence[Tok],
    pull_group: Callable[[Tok], list[Tok] | None],
    *,
    first: Tok | None = None,
    initial_seq: Sequence[Tok] = (),
    fid: int | None = None,
) -> tuple[list[Tok], bool]:
    seq = list(initial_seq)
    dtoks: list[Tok] = []
    if first is not None:
        if first.kind == "lbrace":
            grp = pull_group(first)
            if grp is None:
                return dtoks, False
            seq.extend(grp)
            dtoks.extend(grp)
        else:
            seq.append(first)
            dtoks.append(first)
    while True:
        if _ends_with_toks(seq, delim):
            return dtoks, True
        y = src.read()
        if y is None or _is_arg_stop(y, fid):
            if y is not None:
                dtoks.append(y)
            return dtoks, False
        if y.kind == "lbrace":
            grp = pull_group(y)
            if grp is None:
                return dtoks, False
            seq.extend(grp)
            dtoks.extend(grp)
        else:
            seq.append(y)
            dtoks.append(y)


def _pull_embell_arg(
    peek: Callable[[], Tok | None],
    pull_group: Callable[[Tok], list[Tok] | None],
    on_fail: Callable[[Tok | None], None],
) -> list[Tok]:
    z = peek()
    if z is None:
        on_fail(None)
        return []
    if z.kind == "lbrace":
        grp = pull_group(z)
        if grp is None:
            on_fail(None)
            return []
        return grp
    if z.kind != "cs":
        return [z]
    on_fail(z)
    return []


def _cond_slots(name: str) -> list[str]:
    return ["m"] * _COND_GROUP_ARGS.get(name, 0)


def _call_slots(tail: list[str]) -> list[str]:
    return ["s", "o", "o", "o", *tail]


_KEYARG_TAIL_RX = re.compile(r"\\([a-zA-Z@]+)\s*$")
_KEYARG_TAIL_DEPTH = 4


def _pend_call_slots(name: str) -> list[str]:
    if name in ("url", "path"):
        return ["m"]
    return list(_PEND_CALL2 if name == "inputminted" else _PEND_CALL1)


def _pend_slot_of(s: ArgParam) -> str | None:  # noqa: PLR0911 -- slot letter mapping
    k = s.kind
    if k in ("m", "v"):
        return "m"
    if k == "n":
        return "n"
    if k in ("o", "O"):
        return "o"
    if k == "g":
        return "d{}"
    if k == "s":
        return "s"
    if k == "t" and s.delim:
        return "t" + s.delim[0]
    if k in ("d", "D", "r", "R") and s.delim:
        return "d" + s.delim[0] + s.delim[-1]
    return None


class _WSpec(NamedTuple):
    kind: str
    ws: bool = True
    req: bool = False
    single_ok: bool = True
    role: str = "skip"
    env: str | None = None
    cont_ok: bool = False
    no_cs: bool = False
    open_c: str = ""
    close_c: str = ""
    test_c: str = ""
    e_chars: tuple[str, ...] = ()
    delim_toks: tuple[Tok, ...] = ()


class _WalkRes(NamedTuple):
    end: int
    cand: list[tuple[int, int, int]]
    rem: int | None
    cont: tuple | None
    e_rest: tuple[str, ...] | None


_SLOT_ELEMS: dict[tuple[str, bool], _WSpec] = {}


def _slot_elem(s: str, *, cont_ok: bool = False) -> _WSpec:  # noqa: C901 -- slot letter mapping
    key = (s, cont_ok)
    el = _SLOT_ELEMS.get(key)
    if el is None:
        if s == "s":
            el = _WSpec("star", ws=False)
        elif s == "o":
            el = _WSpec("opt", cont_ok=cont_ok)
        elif s == "b":
            el = _WSpec("bsbs")
        elif s == "m":
            el = _WSpec("mand", cont_ok=cont_ok)
        elif s == "n":
            el = _WSpec("name")
        elif s == "e":
            el = _WSpec("egrp", cont_ok=cont_ok)
        elif s == "a":
            el = _WSpec("accent")
        elif s.startswith("d") and len(s) == _SLOT_PAIR_LEN:
            el = _WSpec("dpair", open_c=s[1], close_c=s[2])
        elif s.startswith("t") and len(s) == _SLOT_TEST_LEN:
            el = _WSpec("test", test_c=s[1], no_cs=True)
        else:
            el = _WSpec("zero")
        _SLOT_ELEMS[key] = el
    return el


def _aspec_elem(  # noqa: PLR0911 -- ArgParam kind mapping
    s: ArgParam, role: str, env: str | None, *, single_ok: bool
) -> _WSpec:
    k = s.kind
    if k in ("m", "v"):
        return _WSpec("marg", single_ok=single_ok, role=role)
    if k == "n":
        return _WSpec("name", role=role)
    if k in ("o", "O"):
        return _WSpec("opt", role=role, env=env if role != "key" else None)
    if k == "g":
        return _WSpec("dpair", open_c="{", close_c="}", role=role)
    if k == "s":
        return _WSpec("star")
    if k == "t" and s.delim:
        return _WSpec("test", test_c=s.delim[0])
    if k in ("d", "D", "r", "R") and s.delim:
        return _WSpec(
            "dpair",
            req=k in ("r", "R"),
            open_c=s.delim[0],
            close_c=s.delim[-1],
            role=role,
            # d<> 叠层规格恒版式，免检 env_opt_is_format
            env=env if s.delim != "<>" else None,
        )
    return _WSpec("zero")


def _gspec_elem(a: ArgParam) -> _WSpec:  # noqa: PLR0911 -- ArgParam kind mapping
    k = a.kind
    if k is ParamKind.MAND:
        return _WSpec("marg", cont_ok=True)
    if k in (ParamKind.OPT, ParamKind.DELIM_OPT, ParamKind.OPT_GROUP):
        if a.open_ch and a.open_ch != "[":
            return _WSpec("dpair", open_c=a.open_ch, close_c=a.close_ch)
        return _WSpec("opt", cont_ok=True)
    if k in (ParamKind.STAR, ParamKind.TEST):
        if a.test_ch and a.test_ch != "*":
            return _WSpec("test", test_c=a.test_ch)
        return _WSpec("star")
    if k is ParamKind.EMBEL and a.embel_chars:
        return _WSpec("embell", e_chars=tuple(dict.fromkeys(a.embel_chars)))
    if k is ParamKind.UNTIL and a.delim_toks:
        return _WSpec("dseq", delim_toks=a.delim_toks)
    if k is ParamKind.UNTIL_GROUP:
        return _WSpec("ugroup")
    if k is ParamKind.DELIM_REQ and a.open_ch:
        return _WSpec("dpair", req=True, open_c=a.open_ch, close_c=a.close_ch)
    return _WSpec("zero")


_COND_GROUP_ARGS = {
    "iftoggle": 1,
    "ifbool": 1,
    "ifboolexpr": 1,
    "ifboolexpe": 1,
    "ifthenelse": 1,
    "ifcsdef": 1,
    "ifcsundef": 1,
    "ifcsempty": 1,
    "ifcsvoid": 1,
    "ifcsmacro": 1,
    "ifstrempty": 1,
    "ifblank": 1,
    "ifnumodd": 1,
    "ifundef": 1,
    "ifdefempty": 1,
    "ifdefvoid": 1,
    "iffieldundef": 1,
    "iflistundef": 1,
    "ifnameundef": 1,
    "ifentrytype": 1,
    "ifentryseen": 1,
    "ifkeyword": 1,
    "ifcategory": 1,
    "ifnodedefined": 1,
    "ifundefined": 1,
    "ifstrequal": 2,
    "ifcsstring": 2,
    "ifdefstring": 2,
    "ifdefequal": 2,
    "ifnumequal": 2,
    "ifnumgreater": 2,
    "ifnumless": 2,
    "ifdimequal": 2,
    "ifdimgreater": 2,
    "ifdimless": 2,
    "ifnumcomp": 3,
    "ifdimcomp": 3,
}
