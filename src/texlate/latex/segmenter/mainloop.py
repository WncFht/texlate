r"""``latex/segmenter`` 主循环、命令分派、数学扫描与 ``\verb`` 处理。"""

from __future__ import annotations

import re
from typing import (
    TYPE_CHECKING,
    cast,
)

from texlate.core.texscan import DOCCLASS_NAMES
from texlate.latex.chars import (
    has_par_break,
    is_escaped_bs,
    match_brace,
    match_bracket,
    read_cmd_name,
    strip_brace_comments,
    ws_skip_arg,
)
from texlate.latex.gullet import (
    IfSetter,
)
from texlate.latex.model import (
    PhType,
    ScanWarning,
)
from texlate.latex.placeholder import (
    PH_RX,
)
from texlate.latex.tables import (
    BOUNDARY_NAMES,
    BOX_TAIL_NAMES,
    CHUNK_ARG_NAMES,
    COND_RX,
    INPUT_SCAN_CMDS,
    PAIR_BLOCK_ALL,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
)

from ._common import (
    _GRP_FLOW_TAGS,
    _MATH_CLOSE_CS,
    _MATH_TEXTARG,
    _MATH_TEXTARG_OPT_CAP,
    _PROTECT_TYP,
    _TAIL_CAP,
    _TAIL_RX,
    _TEXT_RUN_HEADS,
    _VERB_LIKE,
    TokenSource,
    _accent_cs,
    _cite_ref_type,
    _fams,
    _inline_lit_cs,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        MacroDef,
    )
    from texlate.latex.mouth import (
        Tok,
    )
    from texlate.latex.segmenter import Segmenter

r"""``Segmenter`` 主循环/preamble/分派/math/verb。"""


# 行序须与 _dispatch 一致
_DISPATCH_FAMS: tuple[tuple[str, object], ...] = _fams(
    "verb",
    "env",
    "cite-ref",
    "protect",
    "href",
    "input-scan",
    "chunk-arg",
    "protect-block",
    "transparent-head",
    "box-tail",
    "transparent",
    "boundary",
    "endinput",
    "cond",
    "math-open",
    "math-close",
    "bsbs",
    "accent",
    "inline-literal",
    "macro",
    "pair-block",
    "unknown",
)

_FRONT_ARG_NAMES = frozenset({"title", "author", "abstract", "abst"})


class _MainLoop:
    def scan(  # noqa: C901, PLR0912, PLR0915 -- preamble/consumed/group/dispatch loop
        self: Segmenter, src: TokenSource, files: list[str], doc_begin: int = -1
    ) -> None:
        r"""消费 ``src`` 至耗尽；``doc_begin >= 0`` 时以字面模式走完导言区。"""
        self.file_texts = files
        self._doc_begin = doc_begin
        self._preamble = doc_begin >= 0 and not self.in_arg
        v0 = len(self.vt)
        gullet_inputs = src.live_inputs()
        live_srcs = (
            {id(m): m for m in gullet_inputs} if gullet_inputs is not None else None
        )
        stack_ck = (src.pop_seq, src.push_seq)
        while not self._stop:
            t = src.next_expanded()
            if gullet_inputs is not None and len(self.file_texts) > self._ph_scan_n:
                for ftext in self.file_texts[self._ph_scan_n :]:
                    hits = PH_RX.findall(ftext)
                    if hits:
                        self.state.ph_reserved.update(hits)
                        self.state.warnings.append(
                            ScanWarning(
                                "ph_collision",
                                len(self.vt),
                                f"{len(hits)} 处 [[X_n]] 形字面",
                            )
                        )
                self._ph_scan_n = len(self.file_texts)
            if (
                gullet_inputs is not None
                and live_srcs is not None
                and (src.pop_seq, src.push_seq) != stack_ck
            ):
                stack_ck = (src.pop_seq, src.push_seq)
                # live_srcs 持 Mouth 引用，防弹栈对象释放后 id() 复用遮蔽弹栈事件
                cur = {id(m): m for m in gullet_inputs}
                endinput = (
                    t.pos[0]
                    if t is not None
                    and t.kind == "consumed"
                    and t.text.partition(":")[0] == "endinput"
                    else -1
                )
                for k, m in reversed(list(live_srcs.items())):
                    fid = m.file_id
                    if k in cur or fid < 0 or fid == endinput:
                        continue
                    if any(
                        t2.pos[0] == fid for mm in gullet_inputs for t2 in mm.tokbuf
                    ):
                        # 仍有回放 token 留在 tokbuf 时不提前尾盖，否则后续 cover 全零宽
                        continue
                    vspan = self._cover_to(fid, len(files[fid]))
                    if vspan.end > vspan.start and not self._preamble:
                        self._rappend("", self.vt.slice(vspan.start, vspan.end), vspan)
                live_srcs = cur
            if t is None:
                break
            if self._preamble:
                if self._doc_begin >= 0 and self._cons(0) > self._doc_begin:
                    # 覆盖越过 fid-0 的 \begin{document} 说明其落在被整体消费区，收尾导言区
                    self._emit(
                        self.pieces[-1].span.end if self.pieces else 0,
                        len(self.vt),
                    )
                    self._preamble = False
                    self._doc_opened = True
                else:
                    self._preamble_tok(t, src)
                    continue
            if t.kind == "consumed":
                if self._in_group(t):
                    self._note_input(t)
                    if not t.text.startswith(_GRP_FLOW_TAGS):
                        self._open_side_effect = True
                    continue
                self._close_group()
                self._on_consumed(t)
                continue
            if self._in_group(t):
                self._open_toks.append(t)
                continue
            if t.gen > 0:
                self._close_group()
                self._open_group(t)
                self._open_toks.append(t)
                continue
            o = self._open_origin
            if (
                o is not None
                and t.pos[0] == o[0]
                and t.pos[1] >= o[2]
                and self._absorb_pending(t, src)
            ):
                continue
            self._close_group()
            if (
                t.kind == "cs"
                and t.gen == 0
                and t.text in DOCCLASS_NAMES
                and not self._doc_opened
                and not self.in_arg
                and not self.mined
                and not self.env_stack
            ):
                # \begin{document} 位于 \input 子文件时，遇 \documentclass 才切导言区
                self._preamble = True
                self._preamble_tok(t, src)
                continue
            self._dispatch(t, src)
        self._close_group()
        if files and not self.in_arg and not self.mined:
            self._cover_to(0, len(files[0]))
        self._flush_run(len(self.vt))
        tail_from = self.pieces[-1].span.end if self.pieces else v0
        if tail_from < len(self.vt):
            self._emit(max(tail_from, v0), len(self.vt))

    def _preamble_tok(self: Segmenter, t: Tok, src: TokenSource) -> None:
        fid, a, b = t.pos
        if t.kind == "consumed":
            if self._note_input(t):
                self._cover_to(fid, a)
                self._cons_bump(fid, b)
            else:
                self._cover_to(fid, b)
            return
        if self._preamble_doc_end(t, src, fid, b):
            return
        if (
            t.kind == "cs"
            and t.gen == 0
            and t.text in _FRONT_ARG_NAMES
            and (
                t.text in self.state.front_matter
                or (t.text == "abst" and "abstract" in self.state.front_matter)
            )
            and self._preamble_chunk_arg(t, src, t.text)
        ):
            return
        if t.gen > 0:
            if t.origin is not None:
                self._cover_to(t.origin[0], t.origin[2])
            return
        # 导言区同样推弹作用域，防止 .sty 内分组设置泄漏到顶层
        if t.kind == "lbrace":
            src.scope_push()
        elif t.kind == "rbrace":
            src.scope_pop()
        self._cover_to(fid, b)

    def _preamble_doc_end(
        self: Segmenter, t: Tok, src: TokenSource, fid: int, b: int
    ) -> bool:
        if t.kind != "cs" or t.gen != 0:
            return False
        end = -1
        if t.text == "begin":
            env, close_t, consumed = self._env_name(src)
            if env == "document":
                end = cast("Tok", close_t).pos[2]
            elif env == "abstract" and env in self.state.front_matter:
                src.unread(consumed)
                self._preamble_lit_flush()
                self._handle_env_begin(t, src)
                self._preamble = False
                return True
            else:
                src.unread(consumed)
                self._cover_to(fid, b)
                return True
        else:
            m = self._resolve_macro(src, t.text)
            if (
                getattr(m, "kind", "") == "env_begin"
                and getattr(m, "target_env", "").rstrip("*") == "document"
            ):
                end = b
        if end < 0:
            return False
        self._cover_to(fid, end)
        start = self.pieces[-1].span.end if self.pieces else 0
        self._emit(start, len(self.vt))
        self._preamble = False
        self._doc_opened = True
        return True

    @staticmethod
    def _tok_surface(t: Tok) -> str:
        if t.kind == "cs":
            return "\\" + t.text
        if t.kind == "eol_par":
            return "\n\n"
        return t.text

    def _note_input(self: Segmenter, t: Tok) -> bool:
        tag, _, name = t.text.partition(":")
        if tag not in ("input", "input_tag"):
            return False
        path = name.rpartition(":")[0] if tag == "input_tag" else name
        self.state.inputs.append((len(self.vt), path))
        return True

    def _on_consumed(self: Segmenter, t: Tok) -> None:
        fid, a, b = t.pos
        self._flush_run(len(self.vt))
        if self._note_input(t):
            vspan = self._cover_to(fid, a)
            self._emit(vspan.start, vspan.end)
            self._cons_bump(fid, b)
        else:
            vspan = self._cover_to(fid, b)
            self._emit(vspan.start, vspan.end)

    def _cons_bump(self: Segmenter, fid: int, end: int) -> None:
        if end > self._cons(fid):
            self.cons[fid] = end

    def _text_run_end(self: Segmenter, t: Tok, src: TokenSource) -> int | None:
        return src.text_run_end(t, self.file_texts)

    def _dispatch(self: Segmenter, t: Tok, src: TokenSource) -> None:  # noqa: C901, PLR0911, PLR0912, PLR0915 -- command dispatch table in priority order
        fid, _a, b = t.pos
        if t.kind in _TEXT_RUN_HEADS and t.gen == 0:
            end = self._text_run_end(t, src)
            if end is not None:
                self._rappend_text_run(fid, t.pos[1], end)
                return
        if t.kind == "cs":
            name = t.text
            if name in _VERB_LIKE:
                self._handle_verb(t, src)
                return
            if name == "begin":
                self._handle_env_begin(t, src)
                return
            if name == "end":
                self._handle_env_end(t, src)
                return
            fam = _cite_ref_type(name)
            if fam is not None:
                self._protect_cs(t, src, fam, mand=self._cite_ref_mand(name))
                return
            if name in PROTECT_NAMES:
                self._protect_cs(
                    t,
                    src,
                    _PROTECT_TYP.get(name, PhType.CMD),
                    mand=2 if name == "inputminted" else 1,
                    verbatim=name in ("url", "path"),
                )
                return
            if name == "href":
                self._handle_href(t, src)
                return
            if name in INPUT_SCAN_CMDS:
                self._handle_input_cs(t, src, name)
                return
            if name in CHUNK_ARG_NAMES:
                self._handle_chunk_arg(t, src, name)
                return
            if name in PROTECT_BLOCK_NAMES:
                self._handle_protect_block(t, src)
                return
            if name in TRANSPARENT_HEAD_SPEC:
                self._handle_transparent_head(t, src, name)
                return
            if name in BOX_TAIL_NAMES:
                self._handle_box_tail(t, src, name)
                return
            if name in TRANSPARENT_NAMES:
                self._rappend_tok(t)
                return
            if name in BOUNDARY_NAMES:
                self._handle_boundary(t, src, name)
                return
            if name == "endinput":
                self._handle_endinput(t, src)
                return
            m = self._resolve_macro(src, name)
            if isinstance(m, IfSetter) or COND_RX.match(name):
                self._handle_cond(t, src, name, m)
                return
            if name == "[":
                self._on_math_delim(t, src, "]")
                return
            if name == "(":
                self._on_math_delim(t, src, ")")
                return
            if name in _MATH_CLOSE_CS:
                self._rappend_tok(t)
                return
            if name == "\\":
                self._handle_bsbs(t, src)
                return
            if _accent_cs(name):
                self._handle_accent(t, src)
                return
            if _inline_lit_cs(name):
                # \$ 占位化，防止译文丢反斜杠变成真数学定界符
                if name == "$":
                    self._cover_ph(fid, b, PhType.CMD, gap=t)
                    return
                self._rappend_tok(t)
                return
            kind = getattr(m, "kind", "")
            if kind == "env_begin":
                self._handle_env_begin(t, src, cast("MacroDef | None", m))
                return
            if kind == "env_end":
                self._handle_env_end(t, src, cast("MacroDef | None", m))
                return
            if kind in ("opaque", "math"):
                self._handle_opaque_macro(t, src, m)
                return
            # 位于宏表行之后，同名 env_begin/opaque 宏登记优先
            if name in PAIR_BLOCK_ALL:
                self._handle_pair_block(t, src, name, m)
                return
            self._handle_unknown_cs(t, src, name, m)
            return
        if t.kind == "mathshift":
            self._on_math(t, src)
            return
        if t.kind == "eol_par":
            cons0 = self._cons(fid)
            vspan, ident = self._cover_text(fid, b)
            self._rappend(
                self._gap_surface(fid, cons0, t.pos[1]) + "\n\n",
                ident,
                vspan,
            )
            self._flush_run(vspan.end)
            return
        if t.kind == "lbrace":
            src.scope_push()
            self._run_brace += 1
            self._rappend_tok(t)
            return
        if t.kind == "rbrace":
            if self._run_brace > 0:
                self._run_brace -= 1
                self._rappend_tok(t)
            elif not any(it.surface.strip() for it in self._run):
                # run 头孤立 } 字面发射，防译文误删破坏花括号平衡
                self._cover_gap(fid, t.pos[1])
                vspan = self._cover_to(fid, b)
                self._flush_run(vspan.start)
                self._emit(vspan.start, vspan.end)
            else:
                self._rappend_tok(t)
            src.scope_pop()
            return
        self._rappend_tok(t)

    def _on_math(self: Segmenter, t: Tok, src: TokenSource) -> None:  # noqa: C901, PLR0912, PLR0915 -- math delimiter pairing and nested guards
        fid, _a, b = t.pos
        disp = False
        nxt = src.read()
        if (
            nxt is not None
            and nxt.kind == "mathshift"
            and nxt.pos[0] == fid
            and nxt.pos[1] == b
        ):
            disp = True
        elif nxt is not None:
            src.unread([nxt])
        body: list[Tok] = []
        end_tok: Tok | None = None
        # PiCTeX \beginpicture...\endpicture 与内层环境允许空行，不按段落边界截断
        pictex_open = False
        # 追踪内层 \(/\[，防止被重定义为普通定界符的 \)/\] 误闭 $
        inner = 0
        inner_env = 0
        while True:
            x = src.read()
            if x is None:
                break
            if x.kind == "cs" and x.text == "beginpicture":
                pictex_open = True
            elif x.kind == "cs" and x.text == "endpicture":
                pictex_open = False
            if x.kind == "cs" and x.text == "begin":
                inner_env += 1
            elif x.kind == "cs" and x.text == "end" and inner_env:
                inner_env -= 1
            if x.kind == "eol_par":
                if pictex_open or inner_env:
                    body.append(x)
                    continue
                src.unread([x])
                break
            if x.kind == "mathshift" and pictex_open:
                body.append(x)
                continue
            if x.kind == "mathshift":
                if not disp:
                    end_tok = x
                    break
                n2 = src.read()
                if (
                    n2 is not None
                    and n2.kind == "mathshift"
                    and n2.pos[0] == fid
                    and n2.pos[1] == x.pos[2]
                ):
                    end_tok = n2
                    break
                if n2 is not None:
                    src.unread([n2])
                body.append(x)
                continue
            if x.kind == "cs" and x.text in ("(", "["):
                inner += 1
                body.append(x)
                continue
            if x.kind == "cs" and x.text in (")", "]"):
                if inner:
                    inner -= 1
                    body.append(x)
                    continue
                end_tok = x
                break
            if x.kind == "cs" and x.text in _MATH_TEXTARG:
                # \text 族参数重进文本态，避免其内 $ 提前截断外层数学
                body.append(x)
                self._math_skip_textarg(src, body)
                continue
            body.append(x)
        if end_tok is None:
            vspan = self._cover_ph(
                fid, cast("Tok", nxt).pos[2] if disp else b, PhType.CMD, gap=t
            )
            self.state.warnings.append(ScanWarning("unpaired_dollar", vspan.start, "$"))
            if body:
                if x is None and src.eof_pops:
                    # EOF 已弹栈时不能 unread（会建合成源被尾扫抢盖），直接字面保真
                    self._flush_run(len(self.vt))
                    tail = self._cover_to(fid, len(self.file_texts[fid]))
                    self._emit(tail.start, tail.end)
                else:
                    src.unread(body)
            return
        eb = end_tok.pos[2]
        self._cover_ph(fid, eb, PhType.DMATH if disp else PhType.MATH, gap=t)

    @staticmethod
    def _skip_balanced(src: TokenSource, body: list[Tok], pair: str) -> None:
        open_kind, open_ch = ("lbrace", "{") if pair == "{}" else ("other", "[")
        close_kind, close_ch = ("rbrace", "}") if pair == "{}" else ("other", "]")
        depth = 1
        while depth:
            z = src.read()
            if z is None:
                return
            body.append(z)
            if z.kind == open_kind and z.text == open_ch:
                depth += 1
            elif z.kind == close_kind and z.text == close_ch:
                depth -= 1

    def _math_skip_textarg(self: Segmenter, src: TokenSource, body: list[Tok]) -> None:
        opts = 0
        star_ok = True
        while True:
            y = src.read()
            if y is None:
                return
            body.append(y)
            if y.kind == "space":
                continue
            if star_ok and y.kind == "other" and y.text == "*":
                star_ok = False
                continue
            star_ok = False
            if y.kind == "lbrace":
                self._skip_balanced(src, body, "{}")
                return
            if y.kind == "other" and y.text == "[" and opts < _MATH_TEXTARG_OPT_CAP:
                self._skip_balanced(src, body, "[]")
                opts += 1
                continue
            return

    def _handle_verb(self: Segmenter, t: Tok, src: TokenSource) -> None:  # noqa: C901, PLR0912 -- verb/lstinline delimiter forms
        fid, _a, b = t.pos
        name = t.text
        pulled: list[Tok] = []
        d = src.read()
        if d is not None:
            pulled.append(d)
        if d is not None and name.startswith("verb") and d.text == "*":
            d = src.read()
            if d is not None:
                pulled.append(d)
        if name == "lstinline":
            while d is not None and d.kind in ("space", "eol_par"):
                d = src.read()
                if d is not None:
                    pulled.append(d)
            if d is not None and d.kind == "other" and d.text == "[":
                hit = self._collect_group(src, d, brace=False)
                if hit is not None:
                    inner, closer = hit
                    pulled.extend(inner)
                    pulled.append(closer)
                    d = self._read_skipws(src, pulled)
                    if d is not None:
                        pulled.append(d)
        if d is None or d.kind in ("space", "eol_par"):
            src.unread(pulled)
            self._rappend_tok(t)
            return
        if d.kind == "lbrace":
            # 字节级配对，防 % 被当注释吞掉闭括号
            e = match_brace(self.file_texts[fid], d.pos[1], verbatim=True)
            if e is None:
                src.unread(pulled)
                self._rappend_tok(t)
                return
            self._protect_span(PhType.VERB, fid, t.pos[1], e, src=src)
            return
        delim = self.file_texts[fid][d.pos[1]]
        ftext = self.file_texts[fid]
        close = ftext.find(delim, d.pos[1] + 1)
        eol = ftext.find("\n", d.pos[1] + 1)
        if close < 0 or (0 <= eol < close):
            cons0 = self._cons(fid)
            vspan = self._cover_to(fid, b)
            self._rappend(
                self._gap_surface(fid, cons0, t.pos[1]) + "\\" + name,
                self.vt.slice(vspan.start, vspan.end),
                vspan,
            )
            src.unread(pulled)
            return
        end = close + 1
        self._protect_span(PhType.VERB, fid, t.pos[1], end, src=src)

    def _skip_past(self: Segmenter, src: TokenSource, fid: int, end: int) -> None:
        src.skip_past(fid, end)

    def _tail_scan_end(self: Segmenter, fid: int, pos: int, kind: str) -> int | None:
        m = _TAIL_RX[kind].match(self.file_texts[fid], pos, pos + _TAIL_CAP)
        return m.end() if m is not None and m.end() > pos else None

    _END_CS_RX = re.compile(r"\\end(?![A-Za-z@])")

    @staticmethod
    def _skip_ws_nopar(tex: str, i: int, limit: int) -> int | None:
        j = ws_skip_arg(tex, i)
        return None if j >= limit or tex[j] == "\n" else j

    @classmethod
    def _scan_nopar_group(
        cls, tex: str, i: int, *, brace: bool, cap: int | None = None
    ) -> int | None:
        if brace:
            end = match_brace(tex, i, cap=cap)
        elif cap is not None:
            rel = match_bracket(tex[i:cap], 0)
            end = None if rel is None else i + rel
        else:
            end = match_bracket(tex, i)
        if end is None or (cap is not None and end > cap):
            return None
        body = tex[i:end]
        if has_par_break(body):
            return None
        clean = strip_brace_comments(body)
        if any(
            not is_escaped_bs(clean, m.start()) for m in cls._END_CS_RX.finditer(clean)
        ):
            return None
        return end

    def _tikz_tail_end(self: Segmenter, fid: int, pos: int) -> int | None:
        # 仅匹配以 \, (, [ 起头的裸路径，避免误伤 \tikz{...} 短形或散文
        tex = self.file_texts[fid]
        n = len(tex)
        i = pos
        while i < n and tex[i] in " \t":
            i += 1
        if i >= n or tex[i] not in "\\([":
            return None
        while i < n:
            c = tex[i]
            if c == ";":
                return i + 1
            if c == "\\":
                name, k = read_cmd_name(tex, i)
                nxt = k if name and name != "end" else None
            elif c in "%\n":
                nxt = self._skip_ws_nopar(tex, i, n)
            elif c in "{[":
                nxt = self._scan_nopar_group(tex, i, brace=c == "{")
            elif c in "}]":
                return None
            else:
                nxt = i + 1
            if nxt is None:
                return None
            i = nxt
        return None

    @classmethod
    def _foreach_scan_arg(cls, tex: str, i: int, n: int) -> int | None:
        arg_i = cls._skip_ws_nopar(tex, i, n)
        if arg_i is None:
            return None
        if tex[arg_i] == "{":
            return cls._scan_nopar_group(tex, arg_i, brace=True)
        if tex[arg_i] == "\\":
            name, k = read_cmd_name(tex, arg_i)
            if name and name != "end" and (name[0].isalpha() or name[0] == "@"):
                return k
        return None

    def _foreach_tail_end(self: Segmenter, fid: int, pos: int) -> int | None:
        # 只覆盖循环头，保留循环体 {...} 供主流继续扫描
        tex = self.file_texts[fid]
        n = len(tex)
        cap = min(n, pos + 2048)
        i = pos
        has_var = False
        while i < cap:
            next_i = self._skip_ws_nopar(tex, i, cap)
            if next_i is None:
                return None
            i = next_i
            c = tex[i]
            if c == "\\":
                name, k = read_cmd_name(tex, i)
                nxt = k if name and name != "end" else None
                has_var = True
            elif c == "[":
                nxt = self._scan_nopar_group(tex, i, brace=False, cap=cap)
            elif (
                has_var
                and tex.startswith("in", i)
                and (i == pos or not (tex[i - 1].isalpha() or tex[i - 1] == "@"))
                and (i + 2 >= n or not (tex[i + 2].isalpha() or tex[i + 2] == "@"))
            ):
                return self._foreach_scan_arg(tex, i + 2, n)
            elif c in "/,():.":
                nxt = i + 1
            else:
                return None
            if nxt is None:
                return None
            i = nxt
        return None
