r"""``latex/segmenter.args.handlers``: 各行命令 handler。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import texlate.latex.tables as _tables
from texlate.latex.gullet import MacroDef
from texlate.latex.model import ArgSpec, PhType, ScanWarning, match_brace
from texlate.latex.segmenter._common import (
    _BSBS_OPT_RX,
    _COND_GROUP_ARGS,
    _DEAD_ARG_NAMES,
    _DEAD_TAIL_NAMES,
    _FOREACH_NAMES,
    _MATH_TEXTARG,
    _PROTECT_TYP,
    _SWALLOW_ARG_NAMES,
    _TAIL_CAP,
    TokenSource,
    _cite_ref_type,
    _pend_call_slots,
    _verb_delim_tok,
)
from texlate.latex.segmenter.args.chunk import _ArgsChunk
from texlate.latex.segmenter.args.prose import _PROSE_BLOCK_NAMES
from texlate.latex.tables import (
    BOUNDARY_TAIL,
    DIMEN_TAIL_KIND,
    FILENAME_CHARS,
    IMPORT2_CMDS,
    TRANSPARENT_HEAD_SPEC,
    strip_fname_quotes,
)

if TYPE_CHECKING:
    from texlate.latex.model import ScanState, Span
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter._common import _Vtex


class _ArgsHandlers(_ArgsChunk):
    if TYPE_CHECKING:
        state: ScanState
        in_arg: bool
        vt: _Vtex
        file_texts: list[str]
        force_chunk: bool
        _stop: bool

        def _cover_to(self, fid: int, end: int) -> Span: ...
        def _cover_text(self, fid: int, end: int) -> tuple[Span, str]: ...
        def _cover_gap(self, fid: int, tok_start: int) -> None: ...
        def _cover_ph(
            self, fid: int, end: int, typ: PhType, gap: Tok | None = None
        ) -> Span: ...
        def _ph(
            self, typ: PhType, body: str, cut: tuple[int, int] | None = None
        ) -> str: ...
        def _rappend(self, surface: str, ident: str, vspan: Span) -> None: ...
        def _rappend_tok(self, t: Tok) -> None: ...
        def _rappend_ph(self, ph: str, vspan: Span) -> None: ...
        def _flush_run(self, end_pos: int) -> None: ...
        def _emit(self, vstart: int, vend: int) -> None: ...
        def _emit_ph(self, typ: PhType, vstart: int, vend: int, body: str) -> None: ...
        def _skip_past(self, src: TokenSource, fid: int, end: int) -> None: ...
        def _tail_scan_end(self, fid: int, pos: int, kind: str) -> int | None: ...
        def _foreach_tail_end(self, fid: int, pos: int) -> int | None: ...
        def _math_skip_textarg(self, src: TokenSource, body: list[Tok]) -> None: ...
        def _absorb_slots(
            self, src: TokenSource, fid: int, slots: list[str]
        ) -> list[Tok]: ...
        def _keyarg_tail(
            self, m: object, src: TokenSource | None = None, depth: int = 0
        ) -> str | None: ...

    def _handle_href(self, t: Tok, src: TokenSource) -> None:
        fid, _a, _b = t.pos
        pulled: list[Tok] = []
        opt_toks: list[Tok] = []
        ph_start = -1
        x = self._peek_nonspace(src, pulled)
        if x is not None and x.kind == "other" and x.text == "[":
            hit = self._collect_group(src, x, brace=False)
            if hit is None:
                self._unread_pulled(src, pulled)
                self._rappend_tok(t)
                return
            inner, closer = hit
            ph_start = x.pos[1]
            opt_toks = [*pulled, x, *inner, closer]
            pulled = []
            x = self._peek_nonspace(src, pulled)
        if x is not None and x.kind == "lbrace":
            # 字节级配对，防 URL 内 % 被当注释截断
            e = match_brace(self.file_texts[fid], x.pos[1], verbatim=True)
            if e is not None:
                if ph_start < 0:
                    ph_start = x.pos[1]
                self._cover_gap(fid, t.pos[1])
                vpre = self._cover_to(fid, ph_start)
                self._rappend(
                    self.vt.slice(vpre.start, vpre.end),
                    self.vt.slice(vpre.start, vpre.end),
                    vpre,
                )
                self._cover_ph(fid, e, PhType.HREF)
                self._skip_past(src, fid, e)
                return
            src.unread([*opt_toks, *pulled, x])
            self._rappend_tok(t)
            return
        src.unread([*opt_toks, *pulled, *([x] if x is not None else [])])
        self._rappend_tok(t)

    def _handle_input_cs(  # noqa: C901, PLR0912, PLR0915 -- input filename forms
        self, t: Tok, src: TokenSource, name: str
    ) -> None:
        fid, _a, b = t.pos
        if self.in_arg:
            pulled: list[Tok] = []
            x = self._peek_nonspace(src, pulled)
            if x is not None and x.kind in ("letter", "other") and x.text == '"':
                # in_arg 内无闭引号时不吞尾，回放后只护命令本体
                qtoks, qend = self._eat_quoted_toks(src, x)
                if qend is None:
                    self._unread_pulled(src, pulled, *qtoks)
                    self._protect_cs(t, src, PhType.CMD)
                    return
                self._cover_ph(fid, qend, PhType.CMD, gap=t)
                return
            if (
                x is not None
                and x.kind in ("letter", "other")
                and all(c in FILENAME_CHARS for c in x.text)
            ):
                _, end = self._eat_fname_toks(src, x)
                self._cover_ph(fid, end, PhType.CMD, gap=t)
                return
            if x is not None and x.kind == "lbrace":
                hit = self._collect_group(src, x, brace=True)
                if hit is not None:
                    inner, closer = hit
                    if any(tk.kind == "cs" for tk in inner):
                        self.state.input_dyn += 1
                    self._unread_pulled(src, pulled, x, *inner, closer)
                else:
                    self._unread_pulled(src, pulled, x)
                self._protect_cs(t, src, PhType.CMD)
                return
            if x is not None and x.kind == "cs":
                self.state.input_dyn += 1
            self._unread_pulled(src, pulled, x)
            self._protect_cs(t, src, PhType.CMD)
            return
        end = b
        fname = ""
        pulled: list[Tok] = []
        x = self._peek_nonspace(src, pulled)
        if x is not None and x.kind == "lbrace":
            hit = self._collect_group(src, x, brace=True)
            if hit is not None:
                _inner, closer = hit
                end = closer.pos[2]
                if name in IMPORT2_CMDS:
                    if "\\" in self.file_texts[fid][x.pos[2] : closer.pos[1]]:
                        self.state.input_dyn += 1
                    p2: list[Tok] = []
                    y = self._read_skipws(src, p2)
                    if y is not None and y.kind == "lbrace":
                        hit2 = self._collect_group(src, y, brace=True)
                        if hit2 is not None:
                            _inner2, closer2 = hit2
                            fname = self.file_texts[fid][
                                y.pos[2] : closer2.pos[1]
                            ].strip()
                            end = closer2.pos[2]
                        else:
                            self._unread_pulled(src, p2)
                    else:
                        self._unread_pulled(src, p2, y)
                else:
                    fname = self.file_texts[fid][x.pos[2] : closer.pos[1]].strip()
            else:
                self._unread_pulled(src, pulled)
        elif x is not None and x.kind in ("letter", "other") and x.text == '"':
            fname_toks, _ = self._eat_quoted_toks(src, x)
            fname = "".join(t2.text for t2 in fname_toks)
            end = fname_toks[-1].pos[2]
        elif (
            x is not None
            and x.kind in ("letter", "other")
            and all(c in FILENAME_CHARS for c in x.text)
        ):
            fname_toks, end = self._eat_fname_toks(src, x)
            fname = "".join(t2.text for t2 in fname_toks)
        elif x is not None and x.kind == "cs":
            self.state.input_dyn += 1
            end = x.pos[2]
        else:
            self._unread_pulled(src, pulled, x)
        vspan = self._cover_to(fid, end)
        self._flush_run(vspan.start)
        self._emit(vspan.start, vspan.end)
        if fname and "\\" in fname:
            self.state.input_dyn += 1
        elif fname:
            self.state.inputs.append((vspan.start, strip_fname_quotes(fname)))

    def _handle_protect_block(self, t: Tok, src: TokenSource) -> None:
        fid, _a, b = t.pos
        if t.text in _PROSE_BLOCK_NAMES and self._mine_prose_block(t, src, fid, b):
            return
        end = b
        pulled: list[Tok] = []
        # 缺 {arg} 时 [opt] 须随 abort 回放，不得盖进 ph 体造成译文双份
        opt_toks: list[Tok] = []
        x = self._peek_nonspace(src, pulled)
        if x is not None and x.kind == "other" and x.text == "[":
            hit = self._collect_group(src, x, brace=False)
            if hit is not None:
                inner, closer = hit
                opt_toks = [*pulled, x, *inner, closer]
                pulled.clear()
                x = self._peek_nonspace(src, pulled)
            else:
                self._unread_pulled(src, pulled)
                x = None
        if x is not None and x.kind == "lbrace":
            hit = self._collect_group(src, x, brace=True)
            if hit is not None:
                end = hit[1].pos[2]
                opt_toks = []
            else:
                self._unread_pulled(src, pulled)
            pulled.clear()
            x = None
        src.unread([*opt_toks, *pulled, *([x] if x is not None else [])])
        if end > b:
            end = self._keyval_tail_end(src, end)
        self._cover_gap(fid, t.pos[1])
        vspan, body = self._cover_text(fid, end)
        if self.in_arg:
            self._rappend_ph(self._ph(PhType.AUTHOR, body), vspan)
            return
        self._flush_run(vspan.start)
        self._emit_ph(PhType.AUTHOR, vspan.start, vspan.end, body)

    def _handle_boundary(self, t: Tok, src: TokenSource, name: str) -> None:
        fid, _a, b = t.pos
        kind = DIMEN_TAIL_KIND.get(name)
        tail_end = self._tail_scan_end(fid, b, kind) if kind is not None else None
        spec = BOUNDARY_TAIL.get(name)
        if self.in_arg:
            if tail_end is not None:
                self._cover_ph(fid, tail_end, PhType.CMD, gap=t)
                self._skip_past(src, fid, tail_end)
            elif spec is not None:
                hit = self._try_args(src, fid, spec, b)
                if hit is not None:
                    self._cover_ph(fid, hit[1], PhType.CMD, gap=t)
                else:
                    self._protect_cs(t, src, PhType.CMD)
            else:
                self._protect_cs(t, src, PhType.CMD)
            return
        end = b
        if tail_end is not None:
            end = tail_end
        elif spec is not None:
            hit = self._try_args(src, fid, spec, b)
            if hit is not None:
                end = hit[1]
        vspan = self._cover_to(fid, end)
        self._flush_run(vspan.start)
        self._emit(vspan.start, vspan.end)
        if tail_end is not None:
            self._skip_past(src, fid, tail_end)
        if name == "item":
            self.force_chunk = True

    def _handle_transparent_head(self, t: Tok, src: TokenSource, name: str) -> None:
        fid, _a, b = t.pos
        hit = self._try_args(
            src, fid, TRANSPARENT_HEAD_SPEC[name], b, allow_single_token=False
        )
        if hit is None:
            self._rappend_tok(t)
            return
        self._cover_ph(fid, hit[1], PhType.CMD, gap=t)

    def _handle_bsbs(self, t: Tok, src: TokenSource) -> None:
        fid, _a, b = t.pos
        m = _BSBS_OPT_RX.match(self.file_texts[fid], b, b + _TAIL_CAP)
        if m is None or m.end() <= b:
            self._rappend_tok(t)
            return
        end = m.end()
        self._cover_ph(fid, end, PhType.CMD, gap=t)
        self._skip_past(src, fid, end)

    def _handle_box_tail(self, t: Tok, src: TokenSource, name: str) -> None:
        fid, _a, b = t.pos
        end = self._tail_scan_end(fid, b, "boxspec")
        if end is None:
            if name == "hbox":
                self._rappend_tok(t)
            else:
                self._handle_unknown_cs(t, src, name)
            return
        self._cover_ph(fid, end, PhType.CMD, gap=t)
        self._skip_past(src, fid, end)

    def _handle_accent(self, t: Tok, src: TokenSource) -> None:
        fid, _a, _b = t.pos
        pulled: list[Tok] = []
        end = -1
        hit_eof = False
        x = self._peek_nonspace(src, pulled, fid=fid)
        if x is None or x.kind == "lbrace":
            if x is not None:
                hit = self._collect_group(src, x, brace=True, fid=fid)
                if hit is not None:
                    end = hit[1].pos[2]
                x = None
            if end < 0:
                x2 = src.read()
                if x2 is None:
                    hit_eof = True
                else:
                    src.unread([x2])
        elif x.kind in ("letter", "other") or (x.kind == "cs" and len(x.text) == 1):
            end = x.pos[2]
        if end < 0:
            if hit_eof and src.eof_pops:
                # EOF 已弹栈时不能 unread，余下字节直接字面保真
                self._rappend_tok(t)
                self._flush_run(len(self.vt))
                tail = self._cover_to(fid, len(self.file_texts[fid]))
                self._emit(tail.start, tail.end)
                return
            self._unread_pulled(src, pulled, x)
            self._rappend_tok(t)
            return
        self._cover_ph(fid, end, PhType.CMD, gap=t)

    def _handle_endinput(self, t: Tok, src: TokenSource) -> None:
        fid, _a, _b = t.pos
        if self.in_arg:
            self._protect_cs(t, src, PhType.CMD)
            return
        vspan = self._cover_to(fid, len(self.file_texts[fid]))
        self._flush_run(vspan.start)
        self._emit(vspan.start, vspan.end)
        self._stop = True

    def _on_math_delim(self, t: Tok, src: TokenSource, closer: str) -> None:
        fid, _a, _b = t.pos
        e = self._find_math_close_tok(src, closer)
        if e is not None:
            pht = PhType.DMATH if closer == "]" else PhType.MATH
            self._cover_ph(fid, e, pht, gap=t)
            return
        self._rappend_tok(t)

    def _find_math_close_tok(self, src: TokenSource, closer: str) -> int | None:
        pulled: list[Tok] = []
        while True:
            x = src.read()
            if x is None or x.kind == "eol_par":
                self._unread_pulled(src, pulled, x)
                return None
            pulled.append(x)
            if x.kind == "cs" and x.text == closer:
                return x.pos[2]
            if x.kind == "cs" and x.text in _MATH_TEXTARG:
                self._math_skip_textarg(src, pulled)

    def _handle_cond(
        self, t: Tok, src: TokenSource, name: str, m: object | None
    ) -> None:
        if isinstance(m, MacroDef):
            self._protect_cs(t, src, PhType.COND if self.in_arg else PhType.CMD)
            return
        fid, _a, b = t.pos
        end = b
        if name.startswith("if"):
            nxt = src.read()
            if nxt is not None:
                src.unread([nxt])
                if nxt.gen == 0 and nxt.pos[0] == fid:
                    end = nxt.pos[1]
        for _ in range(_COND_GROUP_ARGS.get(name, 0)):
            pulled: list[Tok] = []
            x = self._peek_nonspace(src, pulled, fid=fid)
            if x is None or x.kind != "lbrace" or x.gen != 0:
                self._unread_pulled(src, pulled, x)
                break
            hit = self._collect_group(src, x, brace=True)
            if hit is None:
                self._unread_pulled(src, pulled)
                break
            inner, closer = hit
            if closer.gen != 0 or closer.pos[0] != fid:
                self._unread_pulled(src, pulled, x, *inner, closer)
                break
            end = closer.pos[2]
        if self.in_arg:
            self._cover_ph(fid, end, PhType.COND, gap=t)
            return
        self._flush_run(len(self.vt))
        vspan = self._cover_to(fid, end)
        self._emit(vspan.start, vspan.end)

    def _handle_opaque_macro(self, t: Tok, src: TokenSource, m: object) -> None:
        fid, _a, b = t.pos
        gspec = [
            ArgSpec("m")
            if a.kind == "m"
            else ArgSpec("o")
            if a.kind == "o"
            else ArgSpec("s")
            if a.kind == "star"
            else ArgSpec("e", delim="".join(x.text for x in a.delim))
            if a.kind == "e"
            else ArgSpec("u", delim_toks=tuple(a.delim))
            if a.kind == "delim" and a.delim
            else ArgSpec("g")
            if a.kind == "until_group"
            else ArgSpec("b")
            for a in getattr(m, "spec", [])
        ]
        args, end = self._args_tok(src, fid, gspec, b, allow_single_token=True)
        # 宏体尾为 key-arg cs 时继续吸收调用点 {key}，防泄漏进可译面
        ka = self._keyarg_tail(m, src)
        if ka is not None:
            got = self._absorb_slots(src, fid, _pend_call_slots(ka))
            if got:
                end = max(end, got[-1].pos[2])
            if not any(x.kind == "lbrace" for x in got):
                self.state.warnings.append(
                    ScanWarning("keyarg_unbound", len(self.vt), f"\\{ka} 尾参缺席")
                )
        prose_args = self._prose_args_gated(t.text, t, fid, args, "opaque")
        self._cover_gap(fid, t.pos[1])
        self._emit_prose_args(fid, prose_args, PhType.MACRO)
        end = self._keyval_tail_end(src, end)
        self._cover_ph(fid, end, PhType.MACRO)

    def _handle_unknown_cs(  # noqa: C901, PLR0911 -- unknown-cs fallback dispatch order
        self, t: Tok, src: TokenSource, name: str = "", m: object | None = None
    ) -> None:
        fid, _a, b = t.pos
        # 先于 argspec 扫裸操作数/赋值尾参，覆盖 literal-policy 名（如 \kern/\hangindent）
        kind = DIMEN_TAIL_KIND.get(name or t.text)
        tail_end = self._tail_scan_end(fid, b, kind if kind is not None else "assign")
        if tail_end is not None:
            self._cover_ph(fid, tail_end, PhType.CMD, gap=t)
            self._skip_past(src, fid, tail_end)
            return
        if m is not None:
            ka = self._keyarg_tail(m, src)
            if ka is not None:
                pulled: list[Tok] = []
                x = self._peek_nonspace(src, pulled, fid=fid)
                bound = (
                    x is not None
                    and x.gen == 0
                    and (
                        x.kind == "lbrace"
                        or (x.kind == "other" and x.text in "[*")
                        or (ka in ("url", "path") and _verb_delim_tok(x))
                    )
                )
                self._unread_pulled(src, pulled, x)
                typ = _cite_ref_type(ka) or _PROTECT_TYP.get(ka, PhType.CMD)
                if bound:
                    self._protect_cs(
                        t,
                        src,
                        typ,
                        mand=2 if ka == "inputminted" else 1,
                        verbatim=ka in ("url", "path"),
                    )
                    return
                self.state.warnings.append(
                    ScanWarning(
                        "keyarg_unbound",
                        len(self.vt),
                        f"\\{name or t.text}→\\{ka} 参缺席",
                    )
                )
                self._cover_ph(fid, b, typ, gap=t)
                return
        if m is None:
            nm = name or t.text
            if nm in _FOREACH_NAMES and t.gen == 0:
                fe_end = self._foreach_tail_end(fid, b)
                if fe_end is not None:
                    self._cover_ph(fid, fe_end, PhType.CMD, gap=t)
                    self._skip_past(src, fid, fe_end)
                    return
            e = _tables.argspec_lookup(nm)
            if e is not None:
                self._handle_argspec_cs(t, src, e)
                return
        hit = self._try_args(src, fid, 6, b, has_opt=True, allow_single_token=False)
        if hit is None:
            self._rappend_tok(t)
            return
        args, end = hit
        # 块级体参回放主流重分派，但吞块/死文本名闸不旁路
        nm = name or t.text
        if (
            nm not in _SWALLOW_ARG_NAMES
            and nm not in _DEAD_ARG_NAMES
            and nm not in _DEAD_TAIL_NAMES
            and any(self._arg_body_shaped(a) for a in args)
        ):
            self.state.warnings.append(
                ScanWarning("body_arg_replay", len(self.vt), f"\\{nm}")
            )
            self._cover_ph(fid, b, PhType.CMD, gap=t)
            self._unread_args(src, args)
            return
        prose_args = self._prose_args_gated(name or t.text, t, fid, args, "probe")
        self._cover_gap(fid, t.pos[1])
        end = self._keyval_tail_end(src, end)
        self._emit_prose_args(fid, prose_args, PhType.CMD)
        self._cover_ph(fid, end, PhType.CMD)
