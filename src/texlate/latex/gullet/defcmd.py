r"""``latex/gullet`` ``\def`` 族定义与折叠。"""

from __future__ import annotations

from itertools import (
    pairwise,
)
from typing import (
    TYPE_CHECKING,
)

from texlate.latex.mouth import (
    Tok,
)

from .entries import (
    Arg,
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


class _DefCmd:
    def _do_def(
        self: Gullet,
        trig: Tok,
        *,
        global_: bool,
        eager: bool = False,
        head: Tok | None = None,
    ) -> Tok | None:
        trace = self._trace = []
        nt = self._rt_skip(trace)
        if nt is None or nt.kind != "cs":
            self.unread(trace)
            return trig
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
            return self._def_fail(trig, trace, "param text unterminated")
        bi = len(trace) - 1
        body = self._read_balanced(trace)
        if not _group_closed(trace, bi):
            return self._def_fail(trig, trace, "def body unterminated")
        spec = self._compile_param_text(ptext, has_brace=True)
        if spec is None:
            return self._def_fail(trig, trace, "param text illegal")
        if self._has_double_hash(ptext):
            # 参数文本含 ## 说明嵌套了一层，须同步折叠 ptext 与 body
            ptext = self._fold_hashes(ptext)
            body = self._fold_hashes(body)
            spec = self._compile_param_text(ptext, has_brace=True)
            if spec is None:
                return self._def_fail(trig, trace, "param text illegal")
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

    def _def_fail(self: Gullet, trig: Tok, trace: list[Tok], why: str) -> Tok:
        self._warn("def_parse_fail", trig, why)
        self.unread(trace)
        return trig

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
                )
            if t.kind == "cs" and t.text == "let":
                return self._do_let(t, global_=seen_global, head=trig)
            if t.kind == "cs" and t.text == "newif":
                return self._do_newif(t, global_=seen_global, head=trig)
            self.unread(trace)
            return trig

    @staticmethod
    def _has_double_hash(toks: list[Tok]) -> bool:
        return any(a.kind == "param" and b.kind == "param" for a, b in pairwise(toks))

    @staticmethod
    def _fold_hashes(toks: list[Tok]) -> list[Tok]:
        out: list[Tok] = []
        run = 0
        for t in toks:
            if t.kind == "param":
                run += 1
                out.append(t)
            else:
                if run > 1:
                    out.pop()
                run = 0
                out.append(t)
        if run > 1:
            out.pop()
        return out

    @staticmethod
    def _param_count(spec: list[Arg]) -> int:
        return sum(1 for a in spec if a.kind not in ("literal_match", "eq"))

    def _compile_param_text(  # noqa: C901, PLR0912 -- TeX parameter text grammar
        self: Gullet, ptext: list[Tok], *, has_brace: bool
    ) -> list[Arg] | None:
        spec: list[Arg] = []
        pending: Arg | None = None
        i, n = 0, len(ptext)
        while i < n:
            a = ptext[i]
            if a.kind != "param":
                if pending is not None:
                    pending.kind = "delim"
                    pending.delim.append(a)
                else:
                    spec.append(Arg("literal_match", delim=[a]))
                i += 1
                continue
            nxt = ptext[i + 1] if i + 1 < n else None
            if nxt is None:
                if has_brace:
                    if pending is None:
                        spec.append(Arg("until_group"))
                    elif pending.kind == "delim" and pending.delim:
                        pending.brace_after = True
                    else:
                        pending.kind = "until_group"
                    i += 1
                    continue
                return None
            if nxt.kind == "param":
                i += 2
                continue
            if nxt.kind == "lbrace":
                if pending is None:
                    spec.append(Arg("until_group"))
                elif pending.kind == "delim" and pending.delim:
                    pending.brace_after = True
                else:
                    pending.kind = "until_group"
                i += 2
                continue
            if nxt.kind != "cs" and len(nxt.text) == 1 and nxt.text.isdigit():
                pending = Arg("m")
                spec.append(pending)
                i += 2
                continue
            return None
        return spec
