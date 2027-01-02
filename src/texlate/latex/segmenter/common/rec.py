r"""``latex.segmenter.common.rec``: 记录型与 env/vtex helper。"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DOCCLASS_RX,
    mask_tex,
)
from texlate.latex.model import PhType, Span
from texlate.latex.tables import (
    DISPLAY_MATH_ENVS,
    ENV_MANDATORY_ARG,
    MATH_ENVS,
    OPAQUE_BODY_ENVS,
    PROTECTED_ENVS,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.latex.argspec import ArgParam
    from texlate.latex.gullet import EnvDef
    from texlate.latex.mouth import Tok
    from texlate.latex.tables import EnvEntry


def _env_ph_type(
    env: str, ae: EnvEntry | None = None, reg: EnvDef | None = None
) -> PhType | None:
    # 族表名优先于 body_role
    roles = (
        ae.body_role if ae is not None else "",
        reg.body_role if reg is not None else "",
    )
    if env in OPAQUE_BODY_ENVS or "verbatim" in roles:
        return PhType.VERB
    if env in DISPLAY_MATH_ENVS:
        return PhType.DMATH
    if env in MATH_ENVS or "math" in roles:
        return PhType.MATH
    if env in PROTECTED_ENVS or "protect" in roles:
        return PhType.ENV
    return None


def _env_mand_count(env: str, reg: object | None) -> int:
    mand = 1 if env in ENV_MANDATORY_ARG else 0
    if reg is not None:
        mand = max(
            mand,
            sum(1 for a in getattr(reg, "spec", ()) if a.kind == "m"),
        )
    return mand


def _scan_envtag(
    pull: Callable[[], Tok | None], surf: Callable[[Tok], str]
) -> tuple[str, Tok] | None:
    open_t = pull()
    while open_t is not None and open_t.kind in ("space", "eol_par"):
        open_t = pull()
    if open_t is None or open_t.kind != "lbrace":
        return None
    depth = 1
    parts: list[str] = []
    while True:
        x = pull()
        if x is None:
            return None
        if x.kind == "eol_par":
            return None
        if x.kind == "lbrace":
            depth += 1
        elif x.kind == "rbrace":
            depth -= 1
            if depth == 0:
                return "".join(parts).strip(), x
        parts.append(surf(x))


class _Vtex:
    r"""叙事序虚拟文本。"""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.base: list[int] = []

    def __len__(self) -> int:
        return self.base[-1] if self.base else 0

    def cover(self, text: str) -> Span:
        start = len(self)
        self.parts.append(text)
        self.base.append(start + len(text))
        return Span(start, start + len(text))

    def slice(self, a: int, b: int) -> str:
        if b <= a:
            return ""
        k = bisect_left(self.base, a + 1)
        out: list[str] = []
        while k < len(self.parts):
            lo = self.base[k - 1] if k else 0
            hi = self.base[k]
            if lo >= b:
                break
            out.append(self.parts[k][max(a, lo) - lo : min(b, hi) - lo])
            if hi >= b:
                break
            k += 1
        return "".join(out)

    def text(self) -> str:
        return "".join(self.parts)


@dataclass(slots=True)
class _RunItem:
    surface: str
    ident: str
    vstart: int
    vend: int


class _EnvDeadTok(NamedTuple):
    # seq 为失败扫描 collected 内全序下标，避免游标在展开/回放时复用
    sig: frozenset
    begins: list[int]
    begin_pos: list[tuple[int, int, int]]
    bidx: dict[tuple[int, int, int], int]
    ends: list[int]
    end_tag: list[tuple[int, int, int]]
    s_end: list[int]


@dataclass(slots=True)
class _ArgTok:
    fid: int
    cs: int
    ce: int
    fs: int
    fe: int
    toks: list[Tok] = field(default_factory=list)
    all_toks: list[Tok] = field(default_factory=list)
    spec: ArgParam | None = None

    @classmethod
    def group(  # noqa: PLR0913, PLR0917 -- group arg record constructor
        cls,
        fid: int,
        open_t: Tok,
        closer: Tok,
        inner: list[Tok],
        pulled: list[Tok],
        spec: ArgParam,
    ) -> _ArgTok:
        return cls(
            fid,
            open_t.pos[2],
            closer.pos[1],
            open_t.pos[1],
            closer.pos[2],
            inner,
            [*pulled, open_t, *inner, closer],
            spec,
        )

    @classmethod
    def single(cls, fid: int, x: Tok, pulled: list[Tok], spec: ArgParam) -> _ArgTok:
        return cls(fid, x.pos[1], x.pos[2], x.pos[1], x.pos[2], [x], [*pulled, x], spec)

    @classmethod
    def empty(cls, fid: int, end: int, spec: ArgParam) -> _ArgTok:
        return cls(fid, end, end, end, end, spec=spec)


def _verb_delim_tok(t: Tok) -> bool:
    return t.kind == "cs" or (
        len(t.text) == 1 and not t.text.isalnum() and t.text not in " \t\n\r%{}[]"
    )


def _doc_begin_of(tex0: str) -> int:
    masked = mask_tex(tex0)
    mdoc = BEGIN_DOC_RX.search(masked)
    mpream = DOCCLASS_RX.search(masked)
    return mdoc.start() if (mpream and mdoc) else -1
