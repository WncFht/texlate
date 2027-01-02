r"""``latex/gullet`` ``\def`` 族定义与折叠。"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
)

from texlate.latex.argspec import compile_tex_params
from texlate.latex.mouth import (
    Tok,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        Gullet,
    )


def _group_closed(trace: list[Tok], bi: int) -> bool:
    level = 0
    for t in trace[bi:]:
        if t.kind == "lbrace":
            level += 1
        elif t.kind == "rbrace":
            level -= 1
            if level == 0:
                return t is trace[-1]
    return False


def _all_double_param_runs(toks: list[Tok]) -> bool:
    i, n = 0, len(toks)
    saw_param = False
    while i < n:
        if toks[i].kind != "param":
            i += 1
            continue
        j = i
        while j < n and toks[j].kind == "param":
            j += 1
        if j - i != 2:  # noqa: PLR2004 -- 仅全员双 ## 才判作单层嵌套参数文本
            return False
        saw_param = True
        i = j
    return saw_param


class _DefCmd:
    def _do_def(
        self: Gullet,
        trig: Tok,
        *,
        global_: bool,
        eager: bool = False,
        head: Tok | None = None,
        trace: list[Tok] | None = None,
    ) -> Tok | None:
        trace = self._trace = [] if trace is None else trace
        nt = self._rt_skip(trace)
        if nt is None or nt.kind != "cs":
            self.unread(trace)
            return head or trig
        mname = nt.text
        ptext: list[Tok] = []
        brace: Tok | None = None
        while True:
            a = self._rt(trace)
            if a is None or a.kind == "lbrace":
                brace = a
                break
            ptext.append(a)
        if brace is None:
            return self._def_fail(trig, trace, "param text unterminated", head=head)
        bi = len(trace) - 1
        body = self._read_balanced(trace)
        if not _group_closed(trace, bi):
            return self._def_fail(trig, trace, "def body unterminated", head=head)
        ptext, folded = self._fold_double_hashes(ptext, exact_doubles=True)
        if folded:
            # 参数文本含纯 ## 说明嵌套了一层（plasTeX 容忍），同步折半 body 再严格编译
            body, _ = self._fold_double_hashes(body)
        spec = compile_tex_params(ptext, has_brace=True)
        if spec is None:
            return self._def_fail(trig, trace, "param text illegal", head=head)
        if eager:
            body = self._expand_eager(body)
        return self._register_cmd(
            trig.text, mname, spec, body, trig, trace, global_=global_, head=head
        )

    def _expand_eager(self: Gullet, body: list[Tok]) -> list[Tok]:
        sentinel = Tok("_edef_end", "", (-1, -1, -1))
        self.unread([*body, sentinel])
        out: list[Tok] = []
        while True:
            t = self.next_expanded(eager=True)
            if t is None or t is sentinel:
                return out
            out.append(t)

    @staticmethod
    def _trace_end(trace: list[Tok]) -> int:
        return trace[-1].pos[2] if trace else -1

    def _def_fail(
        self: Gullet, trig: Tok, trace: list[Tok], why: str, *, head: Tok | None = None
    ) -> Tok:
        h = head or trig
        self._warn("def_parse_fail", h, why)
        self.unread(trace)
        return h

    def _do_prefix(self: Gullet, trig: Tok, name: str) -> Tok | None:
        trace = self._trace = []
        seen_global = name == "global"
        while True:
            t = self._rt_skip(trace)
            if t is None:
                self.unread(trace)
                return trig
            if t.kind == "cs" and t.text in (
                "long",
                "outer",
                "global",
                "protected",
            ):
                seen_global = seen_global or t.text == "global"
                continue
            if t.kind == "cs" and t.text in ("def", "edef", "gdef", "xdef"):
                return self._do_def(
                    t,
                    global_=seen_global or t.text in ("gdef", "xdef"),
                    eager=t.text in ("edef", "xdef"),
                    head=trig,
                    trace=trace,
                )
            if t.kind == "cs" and t.text == "let":
                return self._do_let(t, global_=seen_global, head=trig, trace=trace)
            if t.kind == "cs" and t.text == "newif":
                return self._do_newif(t, global_=seen_global, head=trig, trace=trace)
            self.unread(trace)
            return trig

    @staticmethod
    def _fold_double_hashes(
        toks: list[Tok], *, exact_doubles: bool = False
    ) -> tuple[list[Tok], bool]:
        if exact_doubles and not _all_double_param_runs(toks):
            return toks, False
        out: list[Tok] = []
        folded = False
        i, n = 0, len(toks)
        while i < n:
            if toks[i].kind != "param":
                out.append(toks[i])
                i += 1
                continue
            j = i
            while j < n and toks[j].kind == "param":
                j += 1
            run = j - i
            if run > 1:
                folded = True
                out.extend(toks[i : i + (run + 1) // 2])
            else:
                out.append(toks[i])
            i = j
        return out, folded
