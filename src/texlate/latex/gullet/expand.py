r"""``latex/gullet`` 展开原语：``\expandafter``/``\csname``/``\ifundefined`` 等。"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
)

from texlate.latex.mouth import (
    Tok,
)

from .cond import (
    _branch_markers,
)
from .entries import (
    ArgMismatch,
    MacroDef,
)
from .names import (
    _EXPAND_KINDS,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        Gullet,
    )

# \romannumeral 减记表（TeX 产出小写罗马；n>3999 走 consumed 兜底不展开）
_ROMAN_TAB = (
    (1000, "m"),
    (900, "cm"),
    (500, "d"),
    (400, "cd"),
    (100, "c"),
    (90, "xc"),
    (50, "l"),
    (40, "xl"),
    (10, "x"),
    (9, "ix"),
    (5, "v"),
    (4, "iv"),
    (1, "i"),
)

_ROMAN_MAX = 3999

_NOT_MACRO = object()
_BLOCKED = object()
_MISMATCH = object()


def _to_roman(n: int) -> str:
    out: list[str] = []
    for v, s in _ROMAN_TAB:
        q, n = divmod(n, v)
        out.append(s * q)
    return "".join(out)


class _Expand:
    def _do_expandafter(self: Gullet, _trig: Tok) -> Tok | None:
        t1 = self.read()
        t2 = self.read()
        if t1 is None:
            self.unread([t2] if t2 is not None else [])
            return None
        if t2 is None:
            self.unread([t1])
            return None
        expanded = self._expand_once(t2)
        self.unread([t1, *expanded])
        return None

    def _try_expand_macro(
        self: Gullet,
        t: Tok,
        r: object,
        *,
        keep_trace: bool = False,
        count_step: bool = False,
    ) -> list[Tok] | object:
        if not isinstance(r, MacroDef):
            return _NOT_MACRO
        if r.kind not in _EXPAND_KINDS or not self._can_expand(t):
            return _BLOCKED
        if count_step:
            self.steps += 1
        saved = self._trace
        self._trace = []
        try:
            out = self._invoke(t, r)
        except ArgMismatch:
            self.unread(self._trace)
            if keep_trace:
                self._trace = saved
            return _MISMATCH
        if keep_trace:
            self._trace = saved
        return out

    def _expand_once(self: Gullet, t: Tok) -> list[Tok]:  # noqa: C901, PLR0911 -- single-step macro/primitive expansion
        seen = {t.text}
        while True:
            if t.kind != "cs":
                return [t]
            e = self.macros.lookup(t.text)
            r = self.macros.resolve(e)
            out = self._try_expand_macro(t, r)
            if isinstance(out, list):
                return out
            if out is _BLOCKED or out is _MISMATCH:
                return [t]
            if isinstance(r, str):
                if r in seen:
                    return [t]
                seen.add(r)
                t = Tok("cs", r, t.pos, t.gen, t.origin)
                continue
            break
        if r is None and t.text == "expandafter":
            t1 = self.read()
            t2 = self.read()
            return ([t1] if t1 is not None else []) + (
                self._expand_once(t2) if t2 is not None else []
            )
        if r is None and t.text == "csname":
            return [self._read_csname()]
        if r is None and t.text == "noexpand":
            t2 = self.read()
            if t2 is not None:
                t2.xprotect = True
            return [t2] if t2 is not None else []
        if r is None and t.text == "romannumeral":
            return self._roman_expand(t)
        return [t]

    def _do_csname(self: Gullet, _trig: Tok) -> Tok | None:
        self.unread([self._read_csname()])
        return None

    def _read_csname(self: Gullet) -> Tok:
        name: list[str] = []
        start: tuple[int, int, int] | None = None
        while True:
            t = self.read()
            if t is None:
                break
            if start is None:
                start = t.pos
            if t.kind == "cs" and t.text == "endcsname":
                break
            # cs token 仅贡献名（不含 \），否则合成名永不解析
            name.append(t.text)
        pos = start if start is not None else (-1, -1, -1)
        return Tok("cs", "".join(name), pos)

    def _do_ifundefined(self: Gullet, trig: Tok) -> Tok | None:
        trace = self._trace = []
        name = self._read_env_name(trace)
        if name is None:
            t = self._rt_skip(trace)
            name = t.text if t is not None and t.kind == "cs" else ""
        if name is None:
            name = ""
        t_arg = self._read_grouping(trace, "{", "}")
        f_arg = self._read_grouping(trace, "{", "}")
        t_arg = t_arg or []
        f_arg = f_arg or []
        defined = self._is_defined(name)
        sel = f_arg if defined else t_arg
        lead_end, tail = _branch_markers(
            sel, trace[-1] if trace else None, trig, f"ifundefined-end:{name}"
        )
        end = lead_end if lead_end is not None else -1
        self.unread([*sel, *([tail] if tail is not None else [])])
        return self._consumed(f"ifundefined:{name}", trig, trace, end=end)

    def _do_romannumeral(self: Gullet, trig: Tok) -> Tok | None:
        self.unread(self._roman_expand(trig))
        return None

    def _roman_expand(self: Gullet, trig: Tok) -> list[Tok]:
        n = self._read_number()
        lr = self._last_read
        end = (
            lr.pos[2]
            if lr is not None and lr.pos[0] == trig.pos[0] and lr.pos[2] > trig.pos[2]
            else trig.pos[2]
        )
        call = (trig.pos[0], trig.pos[1], end)
        if n is None or not 0 < int(n) <= _ROMAN_MAX:
            return [Tok("consumed", "romannumeral", call, trig.gen, trig.origin)]
        return [
            Tok("letter", ch, trig.pos, trig.gen + 1, call) for ch in _to_roman(int(n))
        ]

    def _do_case(self: Gullet, trig: Tok, *, upper: bool) -> Tok | None:
        trace = self._trace = []
        while True:
            t = self._rt_skip(trace)
            if t is None:
                self.unread(trace)
                return trig
            if t.kind == "lbrace":
                break
            if t.xprotect:
                t.xprotect = False
                self.unread(trace)
                return trig
            if t.kind == "cs" and t.text == "relax":
                continue
            if t.kind == "cs" and self._case_expand_cs(t):
                trace.pop()
                continue
            self.unread(trace)
            return trig
        inner = self._read_balanced(trace)
        last = trace[-1] if trace else None
        end = (
            last.pos[2]
            if last is not None and last.pos[0] == trig.pos[0]
            else trig.pos[2]
        )
        call = (trig.pos[0], trig.pos[1], end)
        gen = trig.gen + 1
        self.unread(
            [
                Tok(
                    t.kind,
                    t.text.upper() if upper else t.text.lower(),
                    t.pos,
                    gen,
                    call,
                    t.xprotect,
                )
                if t.kind in ("letter", "other")
                else Tok(t.kind, t.text, t.pos, gen, call, t.xprotect)
                for t in inner
            ]
        )
        return None

    def _case_expand_cs(self: Gullet, t: Tok) -> bool:  # noqa: PLR0911 -- expandable primitive dispatch
        name = t.text
        r = self.macros.resolve(self.macros.lookup(name))
        out = self._try_expand_macro(t, r, keep_trace=True)
        if isinstance(out, list):
            self.unread(out)
            return True
        if out is _BLOCKED or out is _MISMATCH:
            return False
        if isinstance(r, str):
            name = r
        if name == "expandafter":
            self._do_expandafter(t)
            return True
        if name == "csname":
            self._do_csname(t)
            return True
        if name == "noexpand":
            t2 = self.read()
            if t2 is not None:
                t2.xprotect = True
                self.unread([t2])
            return True
        if name == "romannumeral":
            self.unread(self._roman_expand(t))
            return True
        return False
