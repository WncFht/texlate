r"""``latex/segmenter/prose_mine``: 散文参门控、``chunk-arg`` 与子扫渲染。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from texlate.latex.argspec import ArgParam, ArgSpecIR, ParamKind, compile_xparse
from texlate.latex.cursor import (
    BoundArg,
    StreamCursor,
    TokCursor,
    read_args,
    read_group,
)
from texlate.latex.model import PhType, Piece, PieceKind, ScanWarning, SiteFlags, Span
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import (
    CHUNK_ARG_SPEC,
    CHUNK_MAX,
    CS_RX,
    MAX_GEN,
    REGISTRY,
    WORD_RX,
    CmdEntry,
    CmdFlags,
)

from .tok import TokenSource, _ListSource
from .util import (
    _ARG_COMMENT_RX,
    _HYPERREF_BRACE_MAX,
    _hyperref_brace_split,
    _pick_cut,
    _surfs,
)

if TYPE_CHECKING:
    from texlate.latex.model import ScanState
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter import Segmenter
    from texlate.latex.segmenter.util import _Vtex

_DEFAULT_CHUNK_SPEC = compile_xparse("om")
_HYPERREF_BRACE_SPEC = ArgSpecIR((ArgParam(ParamKind.MAND),) * _HYPERREF_BRACE_MAX)
_STAR_SPEC = compile_xparse("s")


def _cmd_site_flag(name: str) -> SiteFlags:
    entry = REGISTRY.lookup_cmd_ci(name.rstrip("*"))
    if entry is None:
        return SiteFlags.NONE
    out = SiteFlags.NONE
    if CmdFlags.SOUL in entry.flags:
        out |= SiteFlags.IN_SOUL_CS
    if CmdFlags.NONTEXT_MARK in entry.flags:
        out |= SiteFlags.IN_NONTEXT_CS
    if CmdFlags.MOVING_CTX in entry.flags:
        out |= SiteFlags.IN_MOVING_CTX
    return out


_KEYVAL_ITEM_RX = re.compile(r"[\w@*.\-/!]+[ \t]*=")
_KEY_TOKEN_RX = re.compile(r"[\w@*.\-/!]+", re.ASCII)
_COMMA_LIST_RX = re.compile(r"\s*[\w@*.\-/]+\s*(?:,\s*[\w@*.\-/]+\s*)*,?\s*")
_KV_COMMENT_RX = re.compile(r"(?<!\\)%[^\n\r]*")

_ZERO_WIDTH_ARG_RX = re.compile(r"\\(?:index|label)\s*(?:\[[^\]\n]*\]\s*)?\{[^{}]*\}")
_OPAQUE_ARG_STRIP_RX = re.compile(r"%[^\n]*|" + CS_RX.pattern)
_OPAQUE_ARG_PROSE_RX = re.compile(
    r"[A-Za-z]{2,}(?:[ \t]*[,;:'’\-–—()/&]*[ \t\n]+[A-Za-z]{2,}){3,}"
)
_TRANSLATABLE_TEXT_RX = re.compile(
    r"[A-Za-z\u00c0-\u024f\u0370-\u052f]{2,}|[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]"
)

_SWALLOW_ARG_NAMES = frozenset({"comment"})
_DEAD_ARG_NAMES = frozenset({"deleted", "removed"})
_DEAD_TAIL_NAMES = frozenset({"replaced"})

_PROSE_BLOCK_NAMES = frozenset(
    {"markright", "markboth", "address", "institute", "affiliation"}
)
_PROSE_BLOCK_SPECS = {
    "markright": compile_xparse("m"),
    "markboth": compile_xparse("mm"),
    "address": compile_xparse("m"),
    "institute": compile_xparse("m"),
    "affiliation": compile_xparse("m"),
}
_BODY_CS_NAMES = frozenset(
    {
        "begin",
        "end",
        "item",
        "section",
        "subsection",
        "subsubsection",
        "paragraph",
        "subparagraph",
        "chapter",
        "part",
    }
)


def _kv_list_shaped(ftext: str, cs: int, ce: int) -> bool:
    items = _KV_COMMENT_RX.sub(" ", ftext[cs:ce]).split(",")
    return any(_KEYVAL_ITEM_RX.search(it) for it in items) or all(
        bool(it.strip()) and _KEY_TOKEN_RX.fullmatch(it.strip()) is not None
        for it in items
    )


def _prose_text_hit(text: str) -> bool:
    stripped = _KV_COMMENT_RX.sub(" ", text)
    if _COMMA_LIST_RX.fullmatch(stripped):
        return False
    if _kv_list_shaped(text, 0, len(text)):
        return False
    text = _ZERO_WIDTH_ARG_RX.sub(" ", text)
    text = _OPAQUE_ARG_STRIP_RX.sub(" ", text)
    for mm in _OPAQUE_ARG_PROSE_RX.finditer(text):
        words = WORD_RX.findall(mm.group(0))
        if len(words) >= 4 and not all(w == w.upper() for w in words):  # noqa: PLR2004
            return True
    return False


def _prose_arg_hit(name: str, nth: int, text: str) -> bool:
    if name in _SWALLOW_ARG_NAMES or name in _DEAD_ARG_NAMES:
        return False
    if name in _DEAD_TAIL_NAMES and nth != 0:
        return False
    return _prose_text_hit(text)


def _is_translatable_chunk(rendered: str) -> bool:
    stripped = PH_RX.sub(" ", rendered)
    stripped = CS_RX.sub(" ", stripped)
    return _TRANSLATABLE_TEXT_RX.search(stripped) is not None


def _keyval_tail_end(  # noqa: C901, PLR0912 -- keyval tail scan across stream/expand
    cur: TokCursor, end: int, *, allow_bracket: bool = True
) -> int:
    """在游标上吞并后续 ``= {k=v}`` / ``{k=v}`` / ``[k=v]`` keyval 组。"""
    while True:
        m = cur.mark()
        k = 0
        while True:
            x = cur.peek(k)
            if x is None or x.kind != "space":
                break
            k += 1
        if x is not None and x.kind == "other" and x.text == "=" and allow_bracket:
            k += 1
            while True:
                x = cur.peek(k)
                if x is None or x.kind != "space":
                    break
                k += 1
        is_brace = x is not None and x.kind == "lbrace"
        is_bracket = (
            allow_bracket and x is not None and x.kind == "other" and x.text == "["
        )
        if x is None or x.kind == "eol_par" or not (is_brace or is_bracket):
            cur.rewind(m)
            return end
        for _ in range(k):
            cur.next()
        hit = read_group(
            cur,
            brace=is_brace,
            stop_on_par=not cur.is_stream,
            unmatched_open=getattr(cur, "unmatched_open", None),
        )
        if hit is None:
            cur.rewind(m)
            return end
        op_t, inner, cl_t = hit
        if cur.is_stream:
            if cl_t.pos[0] != op_t.pos[0] or not _kv_list_shaped(
                cur.file_texts[op_t.pos[0]], op_t.pos[2], cl_t.pos[1]
            ):
                cur.rewind(m)
                return end
            end = cl_t.pos[2]
        else:
            body = _surfs(inner)
            if not _kv_list_shaped(body, 0, len(body)) or not any(
                c == "=" for c in body
            ):
                cur.rewind(m)
                return end
            end = cl_t.pos[2]


def _map_cut_pos(
    pos: int, segs: list[tuple[int, int, int, int]], fallback: tuple[int, int]
) -> tuple[int, int]:
    for s_t0, s_t1, s_v0, s_v1 in segs:
        if pos <= s_t1:
            if pos == s_t0:
                return pos, s_v0
            if pos == s_t1 or (s_t1 - s_t0 == s_v1 - s_v0):
                return pos, s_v0 + (pos - s_t0)
            return s_t1, s_v1
    return fallback


def _split_rendered_spans(
    rendered: str, vstart: int, breaks: list[tuple[int, int]]
) -> list[tuple[str, Span]]:
    if not rendered:
        return []
    vend = breaks[-1][1] if breaks else vstart
    if len(rendered) <= CHUNK_MAX:
        return [(rendered, Span(vstart, vend))]
    segs: list[tuple[int, int, int, int]] = []
    t0, v0 = 0, vstart
    for t1, v1 in breaks:
        segs.append((t0, t1, v0, v1))
        t0, v0 = t1, v1
    parts: list[tuple[str, Span]] = []
    i, n = 0, len(rendered)
    cur_v = vstart
    while i < n:
        hard = min(i + CHUNK_MAX, n)
        if hard >= n:
            parts.append((rendered[i:], Span(cur_v, vend)))
            break
        end_t, end_v = _map_cut_pos(i + _pick_cut(rendered, i, hard), segs, (n, vend))
        if end_t <= i:
            end_t, end_v = n, vend
        parts.append((rendered[i:end_t], Span(cur_v, end_v)))
        i, cur_v = end_t, end_v
    return parts


class _ProseMine:
    if TYPE_CHECKING:
        state: ScanState
        in_arg: bool
        gen: int
        vt: _Vtex
        file_texts: list[str]
        pieces: list[Piece]
        env_stack: list[str]

        def spawn(
            self, *, in_arg: bool | None = None, mined: bool | None = None
        ) -> Segmenter: ...
        def _cover_to(self, fid: int, end: int) -> Span: ...
        def _cover_gap(self, fid: int, tok_start: int) -> None: ...
        def _cover_ph(
            self, fid: int, end: int, typ: PhType, gap: Tok | None = None
        ) -> Span: ...
        def _ph(self, typ: PhType, body: str) -> str: ...
        def _rappend(self, surface: str, ident: str, vspan: Span) -> None: ...
        def _rappend_tok(self, t: Tok) -> None: ...
        def _flush_run(self, end_pos: int) -> None: ...
        def _emit(self, vstart: int, vend: int) -> None: ...
        def _emit_text(self, vstart: int, vend: int, text: str) -> None: ...
        def _site_flags(self) -> SiteFlags: ...
        def _new_chunk(
            self,
            content: str,
            context: str,
            gspan: Span,
            ident: str,
            *,
            flags: SiteFlags | None = None,
        ) -> str: ...
        def _stream_protect_cs(  # noqa: PLR0913 -- protocol stub matching _Scanners
            self,
            seg: Segmenter,
            t: Tok,
            cur: StreamCursor,
            typ: PhType,
            *,
            mand: int,
            verbatim: bool = False,
        ) -> None: ...

    def _mine_prose_block(self, t: Tok, cur: StreamCursor, fid: int, b: int) -> bool:
        m = cur.mark()
        res = read_args(
            cur,
            _PROSE_BLOCK_SPECS[t.text],
            strict=False,
            allow_single_token=False,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        prose_args = self._prose_args_gated(t.text, t, fid, res.args, "block")
        if not prose_args:
            cur.rewind(m)
            return False
        self._cover_gap(fid, t.pos[1])
        self._emit_prose_args(fid, prose_args, PhType.CMD)
        self._cover_ph(fid, res.end, PhType.CMD)
        return True

    @staticmethod
    def _arg_body_shaped(a: BoundArg) -> bool:
        for x in a.raw_toks:
            if x.kind == "eol_par":
                return True
            if x.kind == "cs" and x.text in _BODY_CS_NAMES:
                return True
        return False

    def _opaque_arg_prose(self, fid: int, a: BoundArg) -> bool:
        if not a.present or a.fe <= a.fs or a.cs <= a.fs:
            return False
        if any(x.pos[0] != fid for x in a.raw_toks):
            return False
        if self.file_texts[fid][a.fs] not in "{[":
            return False
        return _prose_text_hit(self.file_texts[fid][a.cs : a.ce])

    def _prose_args_of(
        self, name: str, fid: int, args: tuple[BoundArg, ...]
    ) -> list[BoundArg]:
        if name in _SWALLOW_ARG_NAMES or name in _DEAD_ARG_NAMES:
            return []
        tail_dead = name in _DEAD_TAIL_NAMES
        out: list[BoundArg] = []
        nth = 0
        for a in args:
            if not a.present or a.fe <= a.fs:
                continue
            if (not tail_dead or nth == 0) and self._opaque_arg_prose(fid, a):
                out.append(a)
            nth += 1
        return out

    def _prose_args_gated(
        self,
        name: str,
        t: Tok,
        fid: int,
        args: tuple[BoundArg, ...],
        tag: str,
    ) -> list[BoundArg]:
        prose_args = self._prose_args_of(name, fid, args)
        if prose_args and self.gen >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", len(self.vt), f"{tag}:{t.text}")
            )
            prose_args = []
        return prose_args

    def _emit_prose_args(
        self, fid: int, prose_args: list[BoundArg], typ: PhType
    ) -> None:
        for a in prose_args:
            self._cover_ph(fid, a.cs, typ)
            self._rappend_subscan(a, len(self.vt))

    def _rappend_subscan(self, a: BoundArg, vmark: int) -> int:
        rendered, _breaks = self._subscan_render(a)
        self._rappend(rendered, rendered, Span(vmark, len(self.vt)))
        return len(self.vt)

    def _append_subscan_seg(  # noqa: PLR0913, PLR0917 -- segment accumulator
        self,
        text: str,
        vs: int,
        ve: int,
        out: list[str],
        breaks: list[tuple[int, int]],
        tpos: int,
        *,
        is_lit: bool,
    ) -> int:
        if not text and ve <= vs:
            return tpos
        if is_lit and len(text) == ve - vs:
            pos = 0
            for m in _ARG_COMMENT_RX.finditer(text):
                g = m.group(0)
                if g.startswith("\\"):
                    continue
                if m.start() > pos:
                    chunk = text[pos : m.start()]
                    out.append(chunk)
                    tpos += len(chunk)
                    breaks.append((tpos, vs + m.start()))
                ph = self._ph(PhType.COMMENT, g)
                out.append(ph)
                tpos += len(ph)
                breaks.append((tpos, vs + m.end()))
                pos = m.end()
            if pos < len(text):
                chunk = text[pos:]
                out.append(chunk)
                tpos += len(chunk)
                breaks.append((tpos, ve))
            return tpos
        sub_txt = _ARG_COMMENT_RX.sub(
            lambda m: (
                m.group(0)
                if m.group(0).startswith("\\")
                else self._ph(PhType.COMMENT, m.group(0))
            ),
            text,
        )
        out.append(sub_txt)
        tpos += len(sub_txt)
        breaks.append((tpos, ve))
        return tpos

    def _subscan_render(
        self, a: BoundArg, *, extra_flags: SiteFlags = SiteFlags.NONE
    ) -> tuple[str, list[tuple[int, int]]]:
        fid = a.fid
        sub = self.spawn(in_arg=True)
        sub._cs_flags_cur |= extra_flags  # noqa: SLF001
        sub.scan(cast("TokenSource", _ListSource(list(a.toks))), self.file_texts)
        sub_end = len(self.vt)
        self._cover_to(fid, a.ce)
        out: list[str] = []
        breaks: list[tuple[int, int]] = []
        tpos = 0
        for p in sub.pieces:
            tpos = self._append_subscan_seg(
                p.text,
                p.span.start,
                p.span.end,
                out,
                breaks,
                tpos,
                is_lit=p.kind is PieceKind.LITERAL,
            )
        if sub_end < len(self.vt):
            self._append_subscan_seg(
                self.vt.slice(sub_end, len(self.vt)),
                sub_end,
                len(self.vt),
                out,
                breaks,
                tpos,
                is_lit=True,
            )
        return "".join(out), breaks

    def _emit_subscan_chunks(  # noqa: PLR0913, PLR0917 -- shared chunk-arg emitter
        self,
        rendered: str,
        vstart: int,
        breaks: list[tuple[int, int]],
        ctx: str,
        chunk_flags: SiteFlags,
        env: str | None,
    ) -> None:
        vend = breaks[-1][1] if breaks else vstart
        gspan = Span(vstart, vend)
        if not _is_translatable_chunk(rendered):
            self._emit_text(gspan.start, gspan.end, rendered)
            return
        refs = "".join(
            self._new_chunk(part, ctx, pspan, part, flags=chunk_flags)
            for part, pspan in _split_rendered_spans(rendered, vstart, breaks)
        )
        self.pieces.append(Piece(PieceKind.CHUNK_REF, gspan, refs, env, chunk_flags))

    def _chunk_target_args(
        self, t: Tok, cur: StreamCursor, name: str
    ) -> tuple[int, tuple[BoundArg, ...], BoundArg | None, int]:
        fid, _a, b = t.pos
        m_star = cur.mark()
        star = read_args(cur, _STAR_SPEC, strict=False, star_ws=False, fid=fid, pos0=b)
        if star.args and star.args[0].present:
            b = star.end
        else:
            cur.rewind(m_star)
        spec, tidx = CHUNK_ARG_SPEC.get(name, (_DEFAULT_CHUNK_SPEC, 1))
        m_args = cur.mark()
        res = read_args(
            cur,
            spec,
            strict=False,
            allow_single_token=True,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        target: BoundArg | None = None
        if (
            tidx < len(res.args)
            and res.args[tidx].present
            and res.args[tidx].fe > res.args[tidx].fs
        ):
            target = res.args[tidx]
        return b, res.args, target, m_args

    def _handle_chunk_arg(self, t: Tok, cur: StreamCursor, name: str) -> None:
        fid, _a, _b = t.pos
        m_all = cur.mark()
        _b, _args, target, _m_args = self._chunk_target_args(t, cur, name)
        if target is not None and self.gen >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", len(self.vt), f"chunk:{name}")
            )
        if (
            target is None
            or (target.cs, target.ce) == (target.fs, target.fe)
            or self.gen >= MAX_GEN
        ):
            cur.rewind(m_all)
            self._rappend_tok(t)
            return
        self._cover_gap(fid, t.pos[1])
        if not self.file_texts[fid][target.cs : target.ce].strip():
            vspan = self._cover_to(fid, target.fe)
            s = self.vt.slice(vspan.start, vspan.end)
            self._rappend(s, s, vspan)
            return
        extra_flags = _cmd_site_flag(name)
        vpre = self._cover_to(fid, target.cs)
        rendered, breaks = self._subscan_render(target, extra_flags=extra_flags)
        vclose = self._cover_to(fid, target.fe)
        if self.in_arg:
            text = (
                self.vt.slice(vpre.start, vpre.end)
                + rendered
                + self.vt.slice(vclose.start, vclose.end)
            )
            self._rappend(text, text, Span(vpre.start, vclose.end))
            return
        self._flush_run(vpre.start)
        self._emit(vpre.start, vpre.end)
        ctx = "abstract" if name in ("abstract", "abst") else name
        self._emit_subscan_chunks(
            rendered,
            vpre.end,
            breaks,
            ctx,
            self._site_flags() | extra_flags,
            self.env_stack[-1] if self.env_stack else None,
        )
        self._emit(vclose.start, vclose.end)

    def _preamble_chunk_arg(self, t: Tok, cur: StreamCursor, name: str) -> bool:
        fid, _a, _b = t.pos
        m_all = cur.mark()
        b, _args, target, _m_args = self._chunk_target_args(t, cur, name)
        if (
            target is None
            or (target.cs, target.ce) == (target.fs, target.fe)
            or self.gen >= MAX_GEN
            or not self.file_texts[fid][target.cs : target.ce].strip()
        ):
            cur.rewind(m_all)
            self._cover_to(fid, b)
            return True
        extra_flags = _cmd_site_flag(name)
        vpre = self._cover_to(fid, target.cs)
        self._emit(self.pieces[-1].span.end if self.pieces else 0, vpre.end)
        rendered, breaks = self._subscan_render(target, extra_flags=extra_flags)
        vce = len(self.vt)
        vclose = self._cover_to(fid, target.fe)
        ctx = "abstract" if name in ("abstract", "abst") else name
        self._emit_subscan_chunks(
            rendered, vpre.end, breaks, ctx, self._site_flags() | extra_flags, None
        )
        self._emit(vce, vclose.end)
        return True

    def _try_hyperref_brace_form(
        self, t: Tok, cur: StreamCursor, e: CmdEntry, fid: int, b: int
    ) -> bool:
        k = 0
        while (x := cur.peek(k)) is not None and x.kind == "space":
            k += 1
        nxt_hr = cur.peek(k)
        if nxt_hr is None or nxt_hr.kind != "lbrace":
            return False
        m_hr = cur.mark()
        res = read_args(
            cur,
            _HYPERREF_BRACE_SPEC,
            strict=False,
            allow_single_token=False,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        consumed = [a for a in res.args if a.present and a.fe > a.fs]
        if not consumed:
            cur.rewind(m_hr)
            return False
        n_key, n_eff = _hyperref_brace_split(len(consumed))
        if n_eff < len(consumed):
            cur.rewind(m_hr)
            sub_spec = ArgSpecIR((ArgParam(ParamKind.MAND),) * n_eff)
            res = read_args(
                cur,
                sub_spec,
                strict=False,
                allow_single_token=False,
                fid=fid,
                pos0=b,
                unmatched_open=cur.unmatched_open,
            )
            consumed = [a for a in res.args if a.present and a.fe > a.fs]
        roles_hr = ("key",) * n_key + ("text",) * (n_eff - n_key)
        e_hr = CmdEntry(
            name=e.name,
            spec=compile_xparse(" ".join(["m"] * n_eff), roles=roles_hr),
        )
        self._emit_argspec_chunks(t, cur, e_hr, tuple(consumed), res.end, b, m_hr)
        return True

    def _handle_argspec_cs(  # noqa: C901, PLR0911 -- argspec policy dispatch
        self, t: Tok, cur: StreamCursor, e: CmdEntry
    ) -> None:
        fid, _a, b = t.pos
        spec = e.spec
        if e.policy == "verbatim":
            mand = sum(
                s.kind in (ParamKind.MAND, ParamKind.VERB, ParamKind.NAME) for s in spec
            )
            self._stream_protect_cs(self, t, cur, PhType.CMD, mand=mand, verbatim=True)
            return
        if e.policy == "literal":
            self._rappend_tok(t)
            return
        if e.name == "hyperref" and self._try_hyperref_brace_form(t, cur, e, fid, b):
            return
        if e.name == "tikz" and e.policy in ("protect", "key"):
            from .tail_scan import scan_tikz_tail_cursor  # noqa: PLC0415

            tail_end = scan_tikz_tail_cursor(cur, fid, b)
            if tail_end is not None:
                self._cover_ph(fid, tail_end, PhType.CMD, gap=t)
                return
        m_args = cur.mark()
        res = read_args(
            cur,
            spec,
            strict=False,
            allow_single_token=True,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        args, end = res.args, res.end
        if e.policy == "chunk-arg":
            self._emit_argspec_chunks(t, cur, e, args, end, b, m_args)
            return
        if not any(a.present and a.fe > a.fs for a in args):
            if e.policy == "boundary" and not self.in_arg:
                vspan = self._cover_to(fid, _keyval_tail_end(cur, b))
                self._flush_run(vspan.start)
                self._emit(vspan.start, vspan.end)
                return
            if e.policy in ("protect", "key"):
                self._cover_ph(fid, _keyval_tail_end(cur, b), PhType.CMD, gap=t)
                return
            self._rappend_tok(t)
            return
        self._cover_gap(fid, t.pos[1])
        end = _keyval_tail_end(cur, end)
        if e.policy == "boundary" and not self.in_arg:
            vspan = self._cover_to(fid, end)
            self._flush_run(vspan.start)
            self._emit(vspan.start, vspan.end)
            return
        prose_args = self._prose_args_gated(e.name, t, fid, args, "argspec")
        self._emit_prose_args(fid, prose_args, PhType.CMD)
        self._cover_ph(fid, end, PhType.CMD)

    def _emit_argspec_chunks(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917
        self,
        t: Tok,
        cur: StreamCursor,
        e: CmdEntry,
        args: tuple[BoundArg, ...],
        end: int,
        b: int,
        m_args: int,
    ) -> None:
        fid = t.pos[0]
        cut = len(args)
        for k, a in enumerate(args):
            if not a.present or a.fe <= a.fs:
                continue
            role = e.spec[k].role.value if k < len(e.spec) else "skip"
            if role in ("text", "opt-text") and (a.cs, a.ce) == (a.fs, a.fe):
                cut = k
                break
        if cut < len(args):
            cur.rewind(m_args)
            rebound = read_args(
                cur,
                ArgSpecIR(e.spec.params[:cut]),
                strict=False,
                allow_single_token=True,
                fid=fid,
                pos0=b,
                unmatched_open=cur.unmatched_open,
            )
            args = rebound.args
            consumed = [a for a in args if a.present and a.fe > a.fs]
            end = consumed[-1].fe if consumed else b
        else:
            consumed = [a for a in args if a.present and a.fe > a.fs]
        if not consumed:
            self._rappend_tok(t)
            return
        end = _keyval_tail_end(cur, end)
        text_k = {
            k
            for k, a in enumerate(args)
            if a.present
            and a.fe > a.fs
            and (e.spec[k].role.value if k < len(e.spec) else "skip")
            in ("text", "opt-text")
        }
        if text_k and self.gen >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", len(self.vt), f"chunk:{e.name}")
            )
            text_k = set()
        if not text_k:
            self._cover_ph(fid, end, PhType.CMD, gap=t)
            return
        ops: list[tuple[str, int | BoundArg]] = []
        for k, a in enumerate(args):
            if not a.present or a.fe <= a.fs:
                continue
            if k in text_k and self.file_texts[fid][a.cs : a.ce].strip():
                ops.append(("lit", a.cs))
                ops.append(("arg", a))
        ops.append(("lit", end))
        if self.in_arg:
            self._cover_gap(fid, t.pos[1])
            vmark = len(self.vt)
            for op, x in ops:
                if op == "lit":
                    vmark = self._cover_ph(fid, cast("int", x), PhType.CMD).end
                    continue
                vmark = self._rappend_subscan(cast("BoundArg", x), vmark)
            return
        self._cover_gap(fid, t.pos[1])
        v0 = self._cover_to(fid, cast("int", ops[0][1]))
        self._flush_run(v0.start)
        self._emit(v0.start, v0.end)
        cur_v = v0.end
        extra_flags = _cmd_site_flag(e.name)
        chunk_flags = self._site_flags() | extra_flags
        for op, x in ops[1:]:
            if op == "lit":
                v = self._cover_to(fid, cast("int", x))
                self._emit(v.start, v.end)
                cur_v = v.end
                continue
            rendered, breaks = self._subscan_render(
                cast("BoundArg", x), extra_flags=extra_flags
            )
            self._emit_subscan_chunks(
                rendered,
                cur_v,
                breaks,
                e.name,
                chunk_flags,
                self.env_stack[-1] if self.env_stack else None,
            )
            cur_v = breaks[-1][1] if breaks else cur_v
