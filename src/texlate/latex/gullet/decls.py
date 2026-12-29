r"""``latex/gullet``: ``\newcommand`` 族与 ``\let``/``\newif``/``\catcode``。"""

from __future__ import annotations

import sys
from typing import (
    TYPE_CHECKING,
)

from texlate.latex.macro_table import (
    scan_xparse,
)
from texlate.latex.mouth import (
    Mouth,
    Tok,
)
from texlate.latex.tables import (
    MATH_ENVS,
)

from .defcmd import (
    _group_closed,
)
from .entries import (
    Alias,
    Arg,
    EnvDef,
    IfCond,
    IfSetter,
    MacroDef,
)
from .names import (
    _BUILTINS,
    _DIGITS,
    _MATH_CS,
    _MATH_OPEN_CS,
    _PRIMS,
)
from .tokutil import (
    _surface,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        Gullet,
    )


class _Decls:
    def _read_def_name(self: Gullet, trace: list[Tok]) -> str | None:
        t = self._rt_skip(trace)
        if t is None:
            return None
        if t.kind == "cs":
            return t.text
        if t.kind == "lbrace":
            inner = self._read_balanced(trace)
            for x in inner:
                if x.kind == "cs":
                    return x.text
            return ""
        return None

    def _read_opt_int(self: Gullet, trace: list[Tok]) -> int | None:
        grp = self._read_grouping(trace, "[", "]")
        if grp is None:
            return None
        txt = _surface(grp).strip()
        try:
            return int(txt or 0)
        except ValueError:
            return 0

    @staticmethod
    def _opt_default_spec(nargs: int | None, default: list[Tok] | None) -> list[Arg]:
        # N 含可选位
        spec: list[Arg] = []
        n = nargs or 0
        if default is not None:
            spec.append(Arg("o", default=default))
            n = max(n - 1, 0)
        spec.extend(Arg("m") for _ in range(n))
        return spec

    def _register_cmd(  # noqa: PLR0913, PLR0917 -- shared macro registration context
        self: Gullet,
        tag: str,
        mname: str,
        spec: list[Arg],
        body: list[Tok],
        trig: Tok,
        trace: list[Tok],
        *,
        provide: bool = False,
        global_: bool = False,
        head: Tok | None = None,
    ) -> Tok:
        kind, target, protect = self._classify(body, self._param_count(spec))
        h = head or trig
        scope = "global" if global_ else "local"
        entry = MacroDef(
            name=mname,
            spec=spec,
            body=body,
            kind=kind,
            target_env=target,
            protect_args=protect,
            scope=scope,
            src=(h.pos[0], h.pos[1], self._trace_end(trace)),
        )
        if provide:
            self.macros.setdefault(mname, entry)
        else:
            self.macros.set(mname, entry, scope)
        return self._consumed(f"{tag}:{mname}", trig, trace, head)

    def _do_newcmd(self: Gullet, trig: Tok, name: str) -> Tok | None:
        trace = self._trace = []
        self._read_star(trace, "*")
        mname = self._read_def_name(trace)
        if mname is None:
            return self._def_fail(trig, trace, "newcommand name")
        nargs = self._read_opt_int(trace)
        default = self._read_grouping(trace, "[", "]")
        brace = self._rt_skip(trace)
        if brace is None or brace.kind != "lbrace":
            return self._def_fail(trig, trace, "newcommand body")
        bi = len(trace) - 1
        body = self._read_balanced(trace)
        if not _group_closed(trace, bi):
            return self._def_fail(trig, trace, "newcommand body unterminated")
        spec = self._opt_default_spec(nargs, default)
        return self._register_cmd(
            name, mname, spec, body, trig, trace, provide=name == "providecommand"
        )

    def _do_newenv(self: Gullet, trig: Tok) -> Tok | None:
        trace = self._trace = []
        self._read_star(trace, "*")
        envname = self._read_env_name(trace)
        if envname is None:
            return self._def_fail(trig, trace, "newenvironment name")
        nargs = self._read_opt_int(trace)
        default = self._read_grouping(trace, "[", "]")
        before = self._read_grouping(trace, "{", "}")
        if before is None:
            return self._def_fail(trig, trace, "newenvironment before")
        after = self._read_grouping(trace, "{", "}")
        if after is None:
            return self._def_fail(trig, trace, "newenvironment after")
        spec = self._opt_default_spec(nargs, default)
        kind = "transparent"
        self.macros.set_env(
            EnvDef(
                name=envname,
                spec=spec,
                before=before,
                after=after,
                kind=kind,
                body_role=self._env_body_role(before),
            )
        )
        return self._consumed(f"newenv:{envname}", trig, trace)

    def _env_is_math(self: Gullet, env: str) -> bool:
        if env in MATH_ENVS or env.rstrip("*") in MATH_ENVS:
            return True
        reg = self.macros.lookup_env(env)
        return reg is not None and reg.body_role == "math"

    def _env_body_role(self: Gullet, before: list[Tok]) -> str:
        i = len(before) - 1
        while i >= 0 and before[i].kind in ("space", "eol_par"):
            i -= 1
        if i < 0:
            return ""
        t = before[i]
        if t.kind == "mathshift":
            return "math"
        if t.kind == "rbrace":
            return self._env_tail_begin_role(before, i)
        if t.kind != "cs":
            return ""
        if t.text in _MATH_OPEN_CS:
            return "math"
        r = self.macros.resolve(self.macros.lookup(t.text))
        math = (
            isinstance(r, MacroDef)
            and r.kind == "env_begin"
            and self._env_is_math(r.target_env)
        )
        return "math" if math else ""

    def _env_tail_begin_role(self: Gullet, before: list[Tok], i: int) -> str:
        depth, j = 1, i - 1
        while j >= 0:
            if before[j].kind == "rbrace":
                depth += 1
            elif before[j].kind == "lbrace":
                depth -= 1
                if depth == 0:
                    break
            j -= 1
        if j < 0:
            return ""
        k = j - 1
        while k >= 0 and before[k].kind in ("space", "eol_par"):
            k -= 1
        if k < 0 or before[k].kind != "cs" or before[k].text != "begin":
            return ""
        env = _surface(before[j + 1 : i]).strip()
        return "math" if self._env_is_math(env) else ""

    def _read_env_name(self: Gullet, trace: list[Tok]) -> str | None:
        grp = self._read_grouping(trace, "{", "}")
        if grp is None:
            return None
        return _surface(grp).strip()

    def _do_newtheorem(self: Gullet, trig: Tok) -> Tok | None:
        trace = self._trace = []
        self._read_star(trace, "*")
        envname = self._read_env_name(trace)
        if envname is None:
            return self._def_fail(trig, trace, "newtheorem name")
        self._read_grouping(trace, "[", "]")
        cap = self._read_grouping(trace, "{", "}")
        if cap is None:
            return self._def_fail(trig, trace, "newtheorem caption")
        self._read_grouping(trace, "[", "]")
        self.macros.set_env(
            EnvDef(name=envname, spec=[Arg("o")], caption=cap, kind="theorem")
        )
        return self._consumed(f"newtheorem:{envname}", trig, trace)

    def _do_mathop(self: Gullet, trig: Tok) -> Tok | None:
        trace = self._trace = []
        self._read_star(trace, "*")
        mname = self._read_def_name(trace)
        if mname is None:
            return self._def_fail(trig, trace, "DeclareMathOperator name")
        grp = self._read_grouping(trace, "{", "}")
        if grp is None:
            return self._def_fail(trig, trace, "DeclareMathOperator body")
        body = [
            Tok("cs", "operatorname", trig.pos),
            Tok("lbrace", "{", trig.pos),
            *grp,
            Tok("rbrace", "}", trig.pos),
        ]
        self.macros.set(
            mname,
            MacroDef(
                name=mname,
                spec=[],
                body=body,
                kind="math",
                src=(trig.pos[0], trig.pos[1], self._trace_end(trace)),
            ),
        )
        return self._consumed(f"mathop:{mname}", trig, trace)

    def _do_xparse(self: Gullet, trig: Tok, name: str) -> Tok | None:
        trace = self._trace = []
        mname = self._read_def_name(trace)
        if mname is None:
            return self._def_fail(trig, trace, "xparse name")
        spec_grp = self._read_grouping(trace, "{", "}")
        if spec_grp is None:
            return self._def_fail(trig, trace, "xparse spec")
        spec = self._parse_xparse(_surface(spec_grp))
        if spec is None:
            return self._def_fail(trig, trace, "xparse unsupported spec")
        body = self._read_grouping(trace, "{", "}")
        if body is None:
            return self._def_fail(trig, trace, "xparse body")
        return self._register_cmd(
            "xparse",
            mname,
            spec,
            body,
            trig,
            trace,
            provide=name == "ProvideDocumentCommand",
        )

    def _parse_xparse(  # noqa: C901, PLR0911, PLR0912 -- SpecItem role lowering
        self: Gullet, s: str
    ) -> list[Arg] | None:
        out: list[Arg] = []
        for it in scan_xparse(s):
            role = it.role
            if role == "mand":
                out.append(Arg("m"))
            elif role == "opt":
                out.append(Arg("o"))
            elif role == "opt_dft":
                out.append(Arg("o", default=self._lex(it.default or "")))
            elif role == "dreq_dft":
                if it.open_c == "":
                    return None
                a = Arg("o", open=it.open_c, close=it.close_c)
                a.default = self._lex(it.default or "")
                out.append(a)
            elif role in ("star", "test"):
                out.append(Arg("star", char=it.char or "*"))
            elif role in ("dopt", "dopt_dft"):
                if it.open_c == "":
                    return None
                a = Arg("o", open=it.open_c, close=it.close_c)
                if role == "dopt_dft":
                    a.default = self._lex(it.default or "")
                out.append(a)
            elif role == "dreq":
                if it.open_c == "":
                    return None
                out.append(
                    Arg(
                        "literal_match",
                        delim=[Tok("other", it.open_c, (-1, -1, -1))],
                    )
                )
                out.append(
                    Arg(
                        "delim",
                        delim=[Tok("other", it.close_c, (-1, -1, -1))],
                    )
                )
            elif role == "until":
                if it.toks is None:
                    return None
                out.append(Arg("delim", delim=self._lex(it.toks)))
            elif role == "ogrp":
                out.append(Arg("o", open="{", close="}"))
            elif role == "ugrp":
                out.append(Arg("until_group"))
            elif role == "embel":
                if it.toks is None:
                    return None
                out.append(Arg("e", delim=self._lex(it.toks)))
            elif role == "name":
                continue
            else:
                return None
        return out

    def _lex(self: Gullet, s: str) -> list[Tok]:
        return list(Mouth(s, -1, self.cats))

    def _do_let(
        self: Gullet, trig: Tok, *, global_: bool = False, head: Tok | None = None
    ) -> Tok | None:
        trace = self._trace = []
        scope = "global" if global_ else "local"
        nt = self._rt_skip(trace)
        # active token 不查 macros，登记会污染同名 cs
        if nt is None or nt.kind != "cs":
            self.unread(trace)
            return trig
        self._read_eq(trace)
        src = self._rt_skip(trace)
        if src is None:
            self.unread(trace)
            return trig
        if src.kind == "cs":
            e = self.macros.lookup(src.text)
            if e is not None:
                tgt = self.macros.resolve(e)
            elif (
                src.text in _PRIMS
                or src.text.startswith("if")
                or src.text in _BUILTINS
                or src.text in _MATH_CS
            ):
                tgt = src.text
            else:
                tgt = None
            self.macros.set(nt.text, Alias(tgt), scope)
        else:
            self.macros.set(nt.text, Alias(src), scope)
        return self._consumed(f"let:{nt.text}", trig, trace, head)

    def _do_newif(
        self: Gullet, trig: Tok, *, global_: bool = False, head: Tok | None = None
    ) -> Tok | None:
        trace = self._trace = []
        scope = "global" if global_ else "local"
        nt = self._rt_skip(trace)
        if nt is None or nt.kind != "cs" or not nt.text.startswith("if"):
            self.unread(trace)
            self._warn("def_parse_fail", trig, "newif name")
            return trig
        flag = nt.text[2:]
        self.ifflags[flag] = False
        self.macros.set(nt.text, IfCond(flag), scope)
        self.macros.set(flag + "true", IfSetter(flag, value=True), scope)
        self.macros.set(flag + "false", IfSetter(flag, value=False), scope)
        return self._consumed(f"newif:{flag}", trig, trace, head)

    def _do_catcode(self: Gullet, trig: Tok) -> Tok | None:
        trace = self._trace = []
        t = self._rt_skip(trace)
        if t is None:
            self.unread(trace)
            return trig
        if t.text == "`":
            ct = self._rt(trace)
            if ct is None:
                self.unread(trace)
                return trig
            ch = ct.text[0] if ct.text else "\x00"
        elif t.kind != "cs" and (t.text in _DIGITS or t.text in ("'", '"')):
            self._pushback(trace, t)
            vn = self._read_number(trace)
            if vn is None or vn < 0 or vn > sys.maxunicode:
                self.unread(trace)
                return trig
            ch = chr(int(vn))
        else:
            self.unread(trace)
            return trig
        eq = self._rt_skip(trace)
        if eq is not None and eq.text != "=":
            self._pushback(trace, eq)  # '=' 可选
        v = self._read_number(trace)
        if v is None:
            self.unread(trace)
            return trig
        self.cats.set(ch, int(v) & 15)
        return self._consumed("catcode", trig, trace)
