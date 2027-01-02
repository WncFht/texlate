r"""``latex/gullet`` 参数读取适配器与 ``invoke`` 代入（复用唯一 ``cursor.read_args``）。"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from texlate.latex.argspec import ParamKind
from texlate.latex.cursor import (
    read_args,
    read_balanced,
    read_grouping,
)
from texlate.latex.mouth import Tok

from .entries import ArgMismatch, MacroDef
from .tokutil import expand_def

if TYPE_CHECKING:
    from texlate.latex.gullet import Gullet


class _RawArgStream:
    """将 ``Gullet`` 原始 token 流与 ``trace`` 适配为 4 方法 ``ArgStream``。"""

    def __init__(self, gullet: Gullet, trace: list[Tok]) -> None:
        self._g = gullet
        self._trace = trace
        self._ahead: deque[Tok] = deque()

    def peek(self, k: int = 0) -> Tok | None:
        while len(self._ahead) <= k:
            t = self._g.read()
            if t is None:
                return None
            self._ahead.append(t)
        return self._ahead[k]

    def next(self) -> Tok | None:
        t = self._ahead.popleft() if self._ahead else self._g.read()
        if t is not None:
            self._trace.append(t)
        return t

    def mark(self) -> int:
        return len(self._trace)

    def rewind(self, m: int) -> None:
        if m < len(self._trace):
            self._ahead.extendleft(reversed(self._trace[m:]))
            del self._trace[m:]

    def flush(self) -> None:
        if self._ahead:
            self._g.unread(list(self._ahead))
            self._ahead.clear()


class _Args:
    def _rt(self: Gullet, trace: list[Tok]) -> Tok | None:
        t = self.read()
        if t is not None:
            trace.append(t)
        return t

    def _rt_skip(self: Gullet, trace: list[Tok]) -> Tok | None:
        while True:
            t = self._rt(trace)
            if t is None or t.kind != "space":
                return t

    def _pushback(self: Gullet, trace: list[Tok], t: Tok) -> None:
        trace.pop()
        self.unread([t])

    def _read_balanced(self: Gullet, trace: list[Tok]) -> list[Tok]:
        return read_balanced(_RawArgStream(self, trace))

    def _read_grouping(
        self: Gullet, trace: list[Tok], open_c: str, close_c: str
    ) -> list[Tok] | None:
        stream = _RawArgStream(self, trace)
        try:
            hit = read_grouping(stream, open_c, close_c, strict=True)
            return None if hit is None else hit[1]
        finally:
            stream.flush()

    def _req_grouping(
        self: Gullet, trace: list[Tok], open_c: str, close_c: str
    ) -> list[Tok]:
        grp = self._read_grouping(trace, open_c, close_c)
        if grp is None:
            raise ArgMismatch
        return grp

    def _read_star(self: Gullet, trace: list[Tok], char: str) -> list[Tok]:
        t = self._rt_skip(trace)
        if t is not None and t.kind != "cs" and t.text == char:
            return [t]
        if t is not None:
            self._pushback(trace, t)
        return []

    def _read_eq(self: Gullet, trace: list[Tok]) -> None:
        t = self._rt_skip(trace)
        if t is not None and (t.kind == "cs" or t.text != "="):
            self._pushback(trace, t)

    def _invoke(self: Gullet, trig: Tok, m: MacroDef) -> list[Tok]:
        if not m.spec:
            return self._stamp_call_origin(expand_def(m.body, {}, trig), trig)
        stream = _RawArgStream(self, self._trace)
        try:
            bound = read_args(stream, m.spec, strict=True)
        finally:
            stream.flush()
        params: dict[int, list[Tok] | None] = {}
        slot = 0
        for arg in bound.args:
            p = arg.param
            if p is None or p.kind in (ParamKind.NAME, ParamKind.LITERAL):
                continue
            if p.kind is ParamKind.EMBEL:
                for val in arg.embel_vals:
                    slot += 1
                    params[slot] = list(val) if val is not None else None
                continue
            slot += 1
            if (
                p.kind
                in (
                    ParamKind.OPT,
                    ParamKind.DELIM_OPT,
                    ParamKind.OPT_GROUP,
                )
                and not arg.present
                and p.default_toks is None
            ):
                params[slot] = None
            else:
                params[slot] = list(arg.toks)
        return self._stamp_call_origin(expand_def(m.body, params, trig), trig)

    def _stamp_call_origin(self: Gullet, out: list[Tok], trig: Tok) -> list[Tok]:
        last = self._trace[-1] if self._trace else None
        if (
            trig.origin is not None
            or last is None
            or last.gen != 0
            or last.pos[0] != trig.pos[0]
            or last.pos[2] <= trig.pos[2]
        ):
            return out
        call = (trig.pos[0], trig.pos[1], last.pos[2])
        return [
            Tok(
                x.kind,
                x.text,
                x.pos,
                x.gen,
                call if x.origin == trig.pos else x.origin,
                x.xprotect,
            )
            for x in out
        ]
