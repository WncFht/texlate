r"""``latex/gullet`` 参数读取与 ``invoke`` 代入。"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
)

from texlate.latex.argspec import ParamKind
from texlate.latex.mouth import (
    Tok,
)

from .entries import (
    ArgMismatch,
    MacroDef,
)
from .tokutil import (
    _tok_eq,
    expand_def,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        Gullet,
    )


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

    def _read_undelimited(self: Gullet, trace: list[Tok]) -> list[Tok]:
        t = self._rt_skip(trace)
        if t is None:
            raise ArgMismatch
        if t.kind == "lbrace":
            return self._read_balanced(trace)
        if t.kind == "mathshift":
            out = [t]
            while True:
                t2 = self._rt(trace)
                if t2 is None:
                    return out
                out.append(t2)
                if t2.kind == "mathshift":
                    return out
        if t.kind == "eol_par":
            self._pushback(trace, t)
            raise ArgMismatch
        return [t]

    def _read_balanced(self: Gullet, trace: list[Tok]) -> list[Tok]:
        out: list[Tok] = []
        level = 1
        while True:
            t = self._rt(trace)
            if t is None:
                return out
            if t.kind == "lbrace":
                level += 1
            elif t.kind == "rbrace":
                level -= 1
                if level == 0:
                    return out
            out.append(t)

    def _read_grouping(  # noqa: C901, PLR0912 -- self-delimited group matching
        self: Gullet, trace: list[Tok], open_c: str, close_c: str
    ) -> list[Tok] | None:
        t = self._rt_skip(trace)
        if t is None:
            return None
        if open_c == "{":
            if t.kind != "lbrace":
                self._pushback(trace, t)
                return None
        elif t.kind == "cs" or t.text != open_c:
            self._pushback(trace, t)
            return None
        out: list[Tok] = []
        level = 1
        depth = 0
        brace_form = close_c == "}"
        same_delim = open_c == close_c and not brace_form
        while True:
            t2 = self._rt(trace)
            if t2 is None:
                raise ArgMismatch
            if t2.kind != "cs":
                if not brace_form and t2.kind == "lbrace":
                    depth += 1
                elif not brace_form and t2.kind == "rbrace" and depth > 0:
                    depth -= 1
                elif depth == 0:
                    if brace_form:
                        if t2.kind == "lbrace":
                            level += 1
                        elif t2.kind == "rbrace":
                            level -= 1
                            if level == 0:
                                return out
                    elif same_delim and t2.text == close_c:
                        return out
                    elif t2.text == open_c:
                        level += 1
                    elif t2.text == close_c:
                        level -= 1
                        if level == 0:
                            return out
            out.append(t2)

    def _req_grouping(
        self: Gullet, trace: list[Tok], open_c: str, close_c: str
    ) -> list[Tok]:
        grp = self._read_grouping(trace, open_c, close_c)
        if grp is None:
            raise ArgMismatch
        return grp

    def _read_delimited(self: Gullet, trace: list[Tok], delim: list[Tok]) -> list[Tok]:
        if not delim:
            raise ArgMismatch
        out: list[Tok] = []
        k = len(delim)
        while True:
            t = self._rt(trace)
            if t is None:
                raise ArgMismatch
            if t.kind == "lbrace":
                grp = self._read_balanced(trace)
                out.append(t)
                out.extend(grp)
                out.append(Tok("rbrace", "}", grp[-1].pos if grp else t.pos))
                continue
            out.append(t)
            if len(out) >= k and all(_tok_eq(out[-k + j], delim[j]) for j in range(k)):
                del out[-k:]
                return out

    def _read_until_lbrace(self: Gullet, trace: list[Tok]) -> list[Tok]:
        out: list[Tok] = []
        while True:
            t = self._rt(trace)
            if t is None:
                raise ArgMismatch
            if t.kind == "lbrace":
                self._pushback(trace, t)
                return out
            out.append(t)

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

    def _invoke(  # noqa: C901, PLR0912, PLR0915 -- spec arg kind dispatch
        self: Gullet, trig: Tok, m: MacroDef
    ) -> list[Tok]:
        if not m.spec:
            return self._stamp_call_origin(expand_def(m.body, {}, trig), trig)
        trace = self._trace
        params: dict[int, list[Tok] | None] = {}
        slot = 0
        for a in m.spec:
            k = a.kind
            if k is ParamKind.NAME:
                continue
            if k is ParamKind.LITERAL:
                if a.delim_toks:
                    t = self._rt(trace)
                    if t is None or not _tok_eq(t, a.delim_toks[0]):
                        raise ArgMismatch
                if a.brace_after:
                    t2 = self._rt(trace)
                    if t2 is None or t2.kind != "lbrace":
                        raise ArgMismatch
                    self._pushback(trace, t2)
                continue
            if k is ParamKind.EMBEL:
                n_emb = len(a.embel_chars)
                pos_map = {ch: idx for idx, ch in enumerate(a.embel_chars)}
                bound: list[list[Tok] | None] = [
                    list(a.embel_defaults[i]) if i < len(a.embel_defaults) else None
                    for i in range(n_emb)
                ]
                seen: set[str] = set()
                while len(seen) < n_emb:
                    t = self._rt_skip(trace)
                    if (
                        t is None
                        or t.kind == "cs"
                        or t.text not in pos_map
                        or t.text in seen
                    ):
                        if t is not None:
                            self._pushback(trace, t)
                        break
                    seen.add(t.text)
                    bound[pos_map[t.text]] = self._read_undelimited(trace)
                for val in bound:
                    slot += 1
                    params[slot] = val
                continue
            slot += 1
            if k is ParamKind.MAND:
                params[slot] = self._read_undelimited(trace)
            elif k in (ParamKind.OPT, ParamKind.DELIM_OPT, ParamKind.OPT_GROUP):
                grp = self._read_grouping(trace, a.open_ch or "[", a.close_ch or "]")
                if grp is None and a.default_toks is not None:
                    grp = list(a.default_toks)
                params[slot] = grp
            elif k is ParamKind.DELIM_REQ:
                if a.default_toks is not None:
                    grp = self._read_grouping(trace, a.open_ch, a.close_ch)
                    params[slot] = list(a.default_toks) if grp is None else grp
                else:
                    params[slot] = self._req_grouping(trace, a.open_ch, a.close_ch)
            elif k in (ParamKind.STAR, ParamKind.TEST):
                params[slot] = self._read_star(trace, a.test_ch or "*")
            elif k is ParamKind.UNTIL:
                params[slot] = self._read_delimited(trace, list(a.delim_toks))
                if a.brace_after:
                    t2 = self._rt(trace)
                    if t2 is None or t2.kind != "lbrace":
                        raise ArgMismatch
                    self._pushback(trace, t2)
            elif k is ParamKind.UNTIL_GROUP:
                params[slot] = self._read_until_lbrace(trace)
            else:
                raise ArgMismatch
        return self._stamp_call_origin(expand_def(m.body, params, trig), trig)

    def _stamp_call_origin(self: Gullet, out: list[Tok], trig: Tok) -> list[Tok]:
        # 将直接产物的 origin 扩到整调用区间；嵌套展开与 gen=0 实参保留原 origin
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
