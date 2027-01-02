r"""``latex/gullet`` ``\if`` 族求值与 ``process_if``。"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
)

from texlate.latex.cursor import tok_eq
from texlate.latex.mouth import (
    Tok,
)

from .entries import (
    IfCond,
)
from .names import (
    _BUILTINS,
    _DIGITS,
    _PRIMS,
    _REL_CHARS,
)
from .tokutil import (
    _surface,
)

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
    )

    from texlate.latex.gullet import (
        Gullet,
    )


def _branch_markers(
    sel: list[Tok], edge: Tok | None, trig: Tok, tag: str
) -> tuple[int | None, Tok | None]:
    fid = trig.pos[0]
    if edge is None or edge.pos[0] != fid:
        return None, None
    if not sel:
        return edge.pos[2], None
    if sel[0].pos[0] != fid or sel[-1].pos[0] != fid:
        return None, None
    tail: Tok | None = None
    if edge.pos[2] > sel[-1].pos[2]:
        tail = Tok(
            "consumed", tag, (fid, sel[-1].pos[2], edge.pos[2]), trig.gen, trig.origin
        )
    return sel[0].pos[1], tail


class _Cond:
    def _do_if(self: Gullet, t: Tok) -> Tok | None:
        trace = self._trace = []
        which = self._eval_if(t.text, trace)
        if which is None:
            self.unread(trace)
            return t
        lr = self._last_read
        cond_end = (
            lr.pos[2]
            if lr is not None and lr.gen == 0 and lr.pos[0] == t.pos[0]
            else t.pos[2]
        )
        end = self.process_if(which, trig=t, tail_tag=f"fi:{t.text}")
        return self._consumed(
            f"if:{t.text}", t, None, end=end if end is not None else cond_end
        )

    def _eval_if(self: Gullet, name: str, trace: list[Tok]) -> bool | int | None:  # noqa: C901, PLR0911, PLR0912 -- evaluable \if family dispatch
        if name == "iftrue":
            return True
        if name == "iffalse":
            return False
        if name == "ifmmode":
            return False
        if name == "ifhmode":
            return True
        if name == "ifvmode":
            return False
        if name == "ifinner":
            return False
        if name in ("ifeof", "ifvoid", "ifhbox", "ifvbox"):
            self._read_number(trace)
            return False
        if name in ("ifnum", "ifdim"):
            v1 = self._read_number(trace)
            rel = self._read_relation(trace)
            v2 = self._read_number(trace)
            if v1 is None or v2 is None or rel is None:
                return None
            if rel == "<":
                return v1 < v2
            if rel == ">":
                return v1 > v2
            return v1 == v2
        if name == "ifodd":
            v = self._read_number(trace)
            return (int(v) % 2 == 1) if v is not None else None
        if name == "ifcase":
            v = self._read_number(trace)
            return int(v) if v is not None and v >= 0 else None
        if name in ("if", "ifcat"):
            t1 = self._read_if_tok(trace)
            t2 = self._read_if_tok(trace)
            if t1 is None or t2 is None or t1.kind == "cs" or t2.kind == "cs":
                return None
            if name == "if":
                return tok_eq(t1, t2)
            return t1.kind == t2.kind
        if name == "ifx":
            t1 = self._read_if_tok(trace)
            t2 = self._read_if_tok(trace)
            if t1 is None or t2 is None:
                return None
            if t1.kind == "cs" or t2.kind == "cs":
                if t1.kind == "cs" and t2.kind == "cs" and t1.text == t2.text:
                    return True
                return None
            return tok_eq(t1, t2)
        if name == "ifdefined":
            t = self._read_if_tok(trace)
            if t is None or t.kind != "cs":
                return None
            return True if self._is_defined(t.text) else None
        if name == "ifcsname":
            toks: list[Tok] = []
            while True:
                x = self._rt(trace)
                if x is None:
                    return None
                if x.kind == "cs" and x.text == "endcsname":
                    break
                toks.append(x)
            cname = _surface(toks).strip()
            return True if self._is_defined(cname) else None
        return None

    def _is_defined(self: Gullet, name: str) -> bool:
        return self.macros.lookup(name) is not None or name in _BUILTINS

    def _read_if_tok(self: Gullet, trace: list[Tok] | None = None) -> Tok | None:
        while True:
            t = self._rt(trace) if trace is not None else self.read()
            if t is None or t.kind != "space":
                return t

    def _read_relation(self: Gullet, trace: list[Tok] | None = None) -> str | None:
        t = self._read_if_tok(trace)
        if t is not None and t.kind != "cs" and t.text in _REL_CHARS:
            return t.text
        if t is not None:
            if trace is not None:
                self._pushback(trace, t)
            else:
                self.unread([t])
        return None

    def _read_run(
        self: Gullet, pred: Callable[[Tok], bool], trace: list[Tok] | None = None
    ) -> str:
        chars: list[str] = []
        while True:
            t = self._rt(trace) if trace is not None else self.read()
            if t is None:
                break
            if pred(t):
                chars.append(t.text)
                continue
            if trace is not None:
                self._pushback(trace, t)
            else:
                self.unread([t])
            break
        return "".join(chars)

    def _read_number(self: Gullet, trace: list[Tok] | None = None) -> float | None:  # noqa: C901, PLR0911, PLR0912 -- TeX <number> literal forms
        def _next() -> Tok | None:
            return self._rt(trace) if trace is not None else self.read()

        def _putback(tok: Tok) -> None:
            if trace is not None:
                self._pushback(trace, tok)
            else:
                self.unread([tok])

        sign = 1.0
        while True:
            t = _next()
            if t is None:
                return None
            if t.kind == "space":
                continue
            if t.kind != "cs" and t.text == "+":
                continue
            if t.kind != "cs" and t.text == "-":
                sign = -sign
                continue
            break
        if t.kind != "cs" and t.text and t.text in _DIGITS:
            digits = t.text + self._read_run(
                lambda x: x.kind != "cs" and x.text in _DIGITS, trace
            )
            return sign * int(digits)
        if t.kind != "cs" and t.text == "'":
            digits = self._read_run(
                lambda x: x.kind != "cs" and x.text in "01234567", trace
            )
            return sign * int(digits or "0", 8)
        if t.kind != "cs" and t.text == '"':
            digits = self._read_run(
                lambda x: x.kind != "cs" and x.text.lower() in "0123456789abcdef",
                trace,
            )
            return sign * int(digits or "0", 16)
        if t.kind != "cs" and t.text == "`":
            t2 = _next()
            if t2 is None:
                return None
            return sign * ord(t2.text[0] if t2.text else "\x00")
        if t.kind == "lbrace":
            sub = trace if trace is not None else [t]
            self._read_balanced(sub)
            return None
        if t.kind == "cs":
            t2 = _next()
            if t2 is None:
                return None
            if t2.kind != "cs" and t2.text in _DIGITS:
                self._read_run(lambda x: x.kind != "cs" and x.text in _DIGITS, trace)
                return None
            if t2.kind != "cs" and t2.text == "`":
                _next()
                return None
            if t2.kind == "lbrace":
                sub = trace if trace is not None else [t2]
                self._read_balanced(sub)
                return None
            _putback(t2)
            return None
        _putback(t)
        return None

    def process_if(  # noqa: C901 -- conditional case collection loop
        self: Gullet,
        which: bool | int,  # noqa: FBT001 -- bool True/False and \ifcase index share slot
        *,
        trig: Tok,
        tail_tag: str = "",
    ) -> int | None:
        r"""收集条件分支并推回选中支，返回选中支首 token 起点。"""
        cases: list[list[Tok]] = [[]]
        else_idx: int | None = None
        nesting = 0
        terminated = False
        fi_tok: Tok | None = None
        while True:
            t = self.read()
            if t is None:
                break
            name = t.text if t.kind == "cs" else ""
            if name == "newif":
                cases[-1].append(t)
                nxt = self.read()
                if nxt is not None:
                    cases[-1].append(nxt)
                continue
            if name.startswith("if"):
                r = self.macros.resolve(self.macros.lookup(name))
                # 仅真 TeX 条件计嵌套，排除包宏、IfSetter 与无 \fi 的 \ifundefined 以防错配外层 \fi
                if (
                    isinstance(r, IfCond)
                    or (
                        isinstance(r, str) and r.startswith("if") and r != "ifundefined"
                    )
                    or (r is None and name in _PRIMS and name != "ifundefined")
                ):
                    cases[-1].append(t)
                    nesting += 1
                    continue
                cases[-1].append(t)
                continue
            if name == "fi":
                if not nesting:
                    terminated = True
                    fi_tok = t
                    break
                cases[-1].append(t)
                nesting -= 1
                continue
            if not nesting and name in ("else", "or"):
                if name == "else":
                    else_idx = len(cases)
                cases.append([])
                continue
            cases[-1].append(t)
        if not terminated:
            self._warn("if_unterminated", None, "if")
        cases.append([])
        idx = (
            which
            if isinstance(which, int) and not isinstance(which, bool)
            else (0 if which else 1)
        )
        if idx >= len(cases):
            idx = else_idx if else_idx is not None else len(cases) - 1
        sel = cases[idx]
        lead_end, tail = _branch_markers(
            sel,
            fi_tok if fi_tok is not None else self._last_read,
            trig,
            tail_tag or "fi:",
        )
        self.unread([*sel, *([tail] if tail is not None else [])])
        return lead_end
