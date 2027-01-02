r"""``latex/segmenter/core``: 状态与账本核心（覆盖/run/piece/flush/展开组收口）。"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING

from texlate.core.texscan import needs_seam_space
from texlate.latex.cursor import BridgeCursor, SliceCursor, StreamCursor
from texlate.latex.model import (
    Chunk,
    PhMeta,
    PhType,
    Piece,
    PieceKind,
    ScanState,
    ScanWarning,
    SiteFlags,
    Span,
)
from texlate.latex.placeholder import CHUNK_RX, PH_RX
from texlate.latex.tables import CHUNK_MAX, CHUNK_MIN, CS_RX, NONALPHA_RX

from .surface import (
    build_dmath_meta,
    fence_broken,
    is_fence_close,
    is_fence_open,
    project_chunk_surface,
)
from .util import (
    _COMMENT_GAP_RX,
    _LEAD_WS_RX,
    _TRAIL_WS_RX,
    _EnvDeadTok,
    _pick_cut,
    _RunItem,
    _tok_surface,
    _Vtex,
)

if TYPE_CHECKING:
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter import Segmenter


class _Core:
    r"""token 流 → pieces/chunks，单遍正向且不抛异常。"""

    def __init__(
        self,
        state: ScanState,
        *,
        in_arg: bool = False,
        mined: bool = False,
        gen: int = 0,
    ) -> None:
        self.state = state
        self.in_arg = in_arg
        self.mined = mined
        self.gen = gen
        self.vt = _Vtex()
        self.cons: dict[int, int] = {}
        self.file_texts: list[str] = []
        self.pieces: list[Piece] = []
        self.env_stack: list[str] = []
        self.force_chunk = False
        self._run: list[_RunItem] = []
        self._run_start: int | None = None
        self._run_has_expand = False
        self._open_origin: tuple[int, int, int] | None = None
        self._open_vspan: Span | None = None
        self._open_toks: list[Tok] = []
        self._open_side_effect = False
        self._run_pending: dict[str, str] = {}
        self._run_pending_meta: dict[str, PhMeta] = {}
        self._stop = False
        self._env_dead: dict[str, _EnvDeadTok] = {}
        self._doc_begin = -1
        self._doc_vpos = -1
        self._doc_opened = False
        self._preamble = False
        self._cs_flags_stack: list[SiteFlags] = []
        self._cs_flags_cur = SiteFlags.NONE
        self._pending_cs_flag = SiteFlags.NONE
        self._in_env_args = False
        self._env_arg_depth = 0
        self._align_pre = False
        self._pending_opt_depth = 0
        self._run_flags = SiteFlags.NONE
        self._fence_chunks: list[tuple[Chunk, str, str]] = []
        self._ph_scan_n = 0
        self._run_brace = 0

    def _inherit_site(
        self, cs_flags: SiteFlags, *, preamble: bool, in_env_args: bool, align_pre: bool
    ) -> None:
        self._cs_flags_cur = cs_flags
        self._preamble = preamble
        self._in_env_args = in_env_args
        self._align_pre = align_pre

    def spawn(
        self: Segmenter, *, in_arg: bool | None = None, mined: bool | None = None
    ) -> Segmenter:
        """创建共享账本但 ``pieces`` 独立的子分段器。"""
        sub = type(self)(
            self.state,
            in_arg=self.in_arg if in_arg is None else in_arg,
            mined=self.mined if mined is None else mined,
            gen=self.gen + 1,
        )
        sub.vt = self.vt
        sub.cons = self.cons
        sub.file_texts = self.file_texts
        sub.env_stack = list(self.env_stack)
        sub._inherit_site(  # noqa: SLF001
            self._cs_flags_cur,
            preamble=self._preamble,
            in_env_args=self._in_env_args,
            align_pre=self._align_pre,
        )
        return sub

    def _site_flags(self) -> SiteFlags:
        f = self._cs_flags_cur
        if self._preamble:
            f |= SiteFlags.IN_PREAMBLE
        if self._in_env_args:
            f |= SiteFlags.IN_ENV_ARGS
        if self._align_pre:
            f |= SiteFlags.IN_ALIGN_PRE
        return f

    def _cons(self, fid: int) -> int:
        return self.cons.get(fid, 0)

    def _cover_to(self, fid: int, end: int) -> Span:
        sp, _text = self._cover_text(fid, end)
        return sp

    def _cover_text(self, fid: int, end: int) -> tuple[Span, str]:
        a = self._cons(fid)
        if end <= a:
            return Span(len(self.vt), len(self.vt)), ""
        text = self.file_texts[fid][a:end]
        sp = self.vt.cover(text)
        self.cons[fid] = end
        return sp, text

    def _gap_surface(self, fid: int, cons0: int, tok_start: int) -> str:
        if cons0 < 0 or tok_start <= cons0:
            return ""
        gap = _COMMENT_GAP_RX.sub("", self.file_texts[fid][cons0:tok_start])
        return " " if gap and not gap.strip() else ""

    def _cover_gap(self, fid: int, tok_start: int) -> None:
        cons0 = self._cons(fid)
        if tok_start <= cons0:
            return
        gap, text = self._cover_text(fid, tok_start)
        self._rappend(self._gap_surface(fid, cons0, tok_start), text, gap)

    def _ph(self, typ: PhType, body: str) -> str:
        if body == "":
            return ""
        tok = self.state.issuer.new(
            typ, body, self.state.ph_map, self.state.ph_reserved
        )
        if typ is PhType.DMATH:
            self.state.ph_meta[tok] = build_dmath_meta(body)
        return tok

    def _grp_ph(self, typ: PhType, body: str) -> str:
        # 暂存 _run_pending，run 转 chunk 才晋升入 ph_map（防 literal 路径留死项）
        tok = self.state.issuer.new(
            typ, body, self._run_pending, self.state.ph_reserved
        )
        if typ is PhType.DMATH:
            self._run_pending_meta[tok] = build_dmath_meta(body)
        return tok

    def _expand_ph_body(self, body: str, active: frozenset[str] = frozenset()) -> str:
        if "[[" not in body:
            return body

        def _repl(m: object) -> str:
            tok = m.group(0)  # type: ignore[attr-defined]
            if tok in active:
                return tok
            if tok in self.state.ph_map:
                return self._expand_ph_body(self.state.ph_map[tok], active | {tok})
            cm = CHUNK_RX.fullmatch(tok)
            if cm is not None:
                idx = int(cm.group(1))
                if 0 <= idx < len(self.state.chunks):
                    return self._expand_ph_body(
                        self.state.chunks[idx].content, active | {tok}
                    )
            return tok

        return PH_RX.sub(_repl, body)

    def _rappend_ph(self, ph: str, vspan: Span) -> None:
        if not ph:
            return
        self._rappend(ph, ph, vspan)

    def _rappend(self, surface: str, ident: str, vspan: Span) -> None:
        if self._run:
            prev = self._run[-1]
            if needs_seam_space(prev.surface, surface):
                surface = " " + surface
            if needs_seam_space(prev.ident, ident):
                ident = " " + ident
        if self._run_start is None:
            self._run_start = vspan.start
            self._run_flags = self._site_flags()
        self._run.append(_RunItem(surface, ident, vspan.start, vspan.end))

    def _rappend_tok(self: Segmenter, t: Tok) -> None:
        fid, _a, b = t.pos
        cons0 = self._cons(fid)
        if self._run_start is None and t.pos[1] > cons0:
            vgap = self._cover_to(fid, t.pos[1])
            self._emit(vgap.start, vgap.end)
            vspan, ident = self._cover_text(fid, b)
            self._rappend(_tok_surface(t), ident, vspan)
            return
        vspan, ident = self._cover_text(fid, b)
        self._rappend(
            self._gap_surface(fid, cons0, t.pos[1]) + _tok_surface(t),
            ident,
            vspan,
        )

    def _rappend_text_run(self, fid: int, a: int, end: int) -> None:
        cons0 = self._cons(fid)
        if self._run_start is None and a > cons0:
            vgap = self._cover_to(fid, a)
            self._emit(vgap.start, vgap.end)
            vspan, ident = self._cover_text(fid, end)
            self._rappend(self.file_texts[fid][a:end], ident, vspan)
            return
        vspan, ident = self._cover_text(fid, end)
        self._rappend(
            self._gap_surface(fid, cons0, a) + self.file_texts[fid][a:end],
            ident,
            vspan,
        )

    def _protect_span(
        self,
        typ: PhType,
        fid: int,
        tok_start: int,
        end: int,
        *,
        src: object | None = None,
    ) -> Span:
        self._cover_gap(fid, tok_start)
        vspan, body = self._cover_text(fid, end)
        self._rappend_ph(self._ph(typ, body), vspan)
        if src is not None and hasattr(src, "skip_past"):
            src.skip_past(fid, end)
        return vspan

    def _cover_ph(
        self, fid: int, end: int, typ: PhType, gap: Tok | None = None
    ) -> Span:
        if gap is not None:
            return self._protect_span(typ, fid, gap.pos[1], end)
        vspan, body = self._cover_text(fid, end)
        self._rappend_ph(self._ph(typ, body), vspan)
        return vspan

    def _emit(self, vstart: int, vend: int) -> None:
        if vend > vstart:
            self.pieces.append(
                Piece(
                    PieceKind.LITERAL,
                    Span(vstart, vend),
                    self.vt.slice(vstart, vend),
                    self.env_stack[-1] if self.env_stack else None,
                    self._site_flags(),
                )
            )

    def _preamble_lit_flush(self) -> None:
        start = self.pieces[-1].span.end if self.pieces else 0
        if len(self.vt) > start:
            self._emit(start, len(self.vt))

    def _emit_text(self, vstart: int, vend: int, text: str) -> None:
        if vend > vstart:
            self.pieces.append(
                Piece(
                    PieceKind.LITERAL,
                    Span(vstart, vend),
                    text,
                    self.env_stack[-1] if self.env_stack else None,
                    self._site_flags(),
                )
            )

    def _emit_ph(self, typ: PhType, vstart: int, vend: int, body: str) -> None:
        ph = self._ph(typ, body)
        if not ph:
            return
        self.pieces.append(
            Piece(
                PieceKind.PROTECTED,
                Span(vstart, vend),
                ph,
                self.env_stack[-1] if self.env_stack else None,
                self._site_flags(),
            )
        )

    def _issue_surface_ph(self, body: str, role: PhType = PhType.VERB) -> str:
        if PH_RX.search(body):
            body = self._expand_ph_body(body)
        return self._ph(role, body)

    def _check_literal_fence(self, s: str) -> None:
        if not self._fence_chunks or self.in_arg or self.mined:
            return
        if fence_broken(s):
            self._fence_chunks.clear()
        elif is_fence_close(s):
            for fc, fraw, forig in self._fence_chunks:
                ph = self._issue_surface_ph(fraw, PhType.VERB)
                self.state.ph_map.setdefault(f"[[CHUNK_{fc.id}]]", forig)
                fc.content = ph
                fc.placeholders = [ph]
            self._fence_chunks.clear()

    def _track_fence_chunk(self, chunk: Chunk, raw: str, orig_content: str) -> None:
        if self._fence_chunks:
            if fence_broken(raw):
                self._fence_chunks.clear()
                return
            self._fence_chunks.append((chunk, raw, orig_content))
            if is_fence_close(raw):
                for fc, fraw, forig in self._fence_chunks:
                    ph = self._issue_surface_ph(fraw, PhType.VERB)
                    self.state.ph_map.setdefault(f"[[CHUNK_{fc.id}]]", forig)
                    fc.content = ph
                    fc.placeholders = [ph]
                self._fence_chunks.clear()
            return
        if is_fence_open(raw) and not fence_broken(raw):
            self._fence_chunks = [(chunk, raw, orig_content)]

    def _new_chunk(
        self,
        content: str,
        context: str,
        gspan: Span,
        ident: str,
        *,
        flags: SiteFlags | None = None,
    ) -> str:
        cid = len(self.state.chunks)
        eff_flags = self._site_flags() if flags is None else flags
        while f"[[CHUNK_{cid}]]" in self.state.ph_reserved:
            self.state.chunks.append(
                Chunk(
                    id=cid,
                    content=f"[[CHUNK_{cid}]]",
                    span=Span(gspan.start, gspan.start),
                    flags=eff_flags,
                )
            )
            cid += 1
        token = f"[[CHUNK_{cid}]]"
        orig_content = content
        raw = self.vt.slice(gspan.start, gspan.end)
        prev_prefix = self.vt.slice(max(0, gspan.start - 256), gspan.start)
        projected = project_chunk_surface(
            raw,
            content,
            context,
            issue=self._issue_surface_ph,
            prev_prefix=prev_prefix,
        )
        if projected != orig_content:
            content = projected
            self.state.ph_map.setdefault(token, ident)
        elif ident != orig_content:
            self.state.ph_map[token] = ident
        chunk = Chunk(
            id=cid,
            content=content,
            context=context,
            span=gspan,
            env=self.env_stack[-1] if self.env_stack else None,
            placeholders=PH_RX.findall(content),
            flags=eff_flags,
        )
        self.state.chunks.append(chunk)
        if context == "para":
            self._track_fence_chunk(
                chunk, raw, ident if ident != orig_content else orig_content
            )
        return token

    def _warn_expand_tail_drop(self, items: list[_RunItem]) -> None:
        for it in items:
            if not it.ident and it.surface.strip():
                self.state.warnings.append(
                    ScanWarning(
                        "expand_tail_dropped", it.vstart, it.surface.strip()[:60]
                    )
                )
                return

    def _pop_run_state(
        self,
    ) -> tuple[
        list[_RunItem], int | None, SiteFlags, bool, dict[str, str], dict[str, PhMeta]
    ]:
        out = (
            self._run,
            self._run_start,
            self._run_flags,
            self._run_has_expand,
            self._run_pending,
            self._run_pending_meta,
        )
        self._run = []
        self._run_start = None
        self._run_flags = self._site_flags()
        self._run_has_expand = False
        self._run_brace = 0
        self._run_pending = {}
        self._run_pending_meta = {}
        return out

    def _emit_mined_run(
        self,
        items: list[_RunItem],
        re_: int,
        pending: dict[str, str],
        pending_meta: dict[str, PhMeta],
        s: str,
    ) -> None:
        env = self.env_stack[-1] if self.env_stack else None
        flags = self._site_flags()
        grp_vs = grp_ve = -1
        grp_parts: list[str] = []

        def _flush_lit() -> None:
            nonlocal grp_vs, grp_ve
            if grp_parts:
                self.pieces.append(
                    Piece(
                        PieceKind.LITERAL,
                        Span(grp_vs, grp_ve),
                        "".join(grp_parts),
                        env,
                        flags,
                    )
                )
                grp_parts.clear()
                grp_vs = grp_ve = -1

        for it in items:
            is_lit = not PH_RX.search(it.ident) and len(it.ident) == it.vend - it.vstart
            if is_lit:
                if grp_parts and it.vstart != grp_ve:
                    _flush_lit()
                if not grp_parts:
                    grp_vs = it.vstart
                grp_ve = it.vend
                grp_parts.append(it.ident)
            else:
                _flush_lit()
                if it.ident or it.vend > it.vstart:
                    self.pieces.append(
                        Piece(
                            PieceKind.PROTECTED,
                            Span(it.vstart, it.vend),
                            it.ident,
                            env,
                            flags,
                        )
                    )
        _flush_lit()
        extent = max(it.vend for it in items)
        if re_ > extent:
            self._emit_text(extent, re_, self.vt.slice(extent, re_))
        self._pending_settle(pending, pending_meta, s, register=False)
        self._check_literal_fence(s)

    def _flush_run(self, end_pos: int) -> None:
        items, rs, run_flags, has_expand, pending, pending_meta = self._pop_run_state()
        if rs is None or not items:
            self._run_pending.update(pending)
            self._run_pending_meta.update(pending_meta)
            return
        s = "".join(it.surface for it in items)
        ident = "".join(it.ident for it in items)
        re_ = end_pos
        if not s.strip():
            self._emit_text(rs, re_, self._lit_text(items, ident, re_))
            self._pending_settle(pending, pending_meta, s, register=False)
            self._check_literal_fence(s)
            return
        if self.in_arg or self.mined:
            self._emit_mined_run(items, re_, pending, pending_meta, s)
            return
        lead = len(m.group(0)) if (m := _LEAD_WS_RX.match(s)) else 0
        trail_m = _TRAIL_WS_RX.search(s)
        trail = len(trail_m.group(0)) if trail_m else 0
        hi = len(s) - trail
        clean = PH_RX.sub(" ", s[lead:hi])
        clean = CS_RX.sub(" ", clean)
        clean = NONALPHA_RX.sub(" ", clean).strip()
        force = self.force_chunk
        self.force_chunk = False
        if len(clean) < CHUNK_MIN and not (force and clean):
            self._warn_expand_tail_drop(items)
            self._emit_text(rs, re_, self._lit_text(items, ident, re_))
            self._pending_settle(pending, pending_meta, s, register=False)
            self._check_literal_fence(s)
            return
        if has_expand:
            lead, hi = 0, len(s)
        bounds = [0]
        for it in items:
            bounds.append(bounds[-1] + len(it.surface))
        parts = self._split_bounds(s, bounds, lead, hi)
        slices = [self._slice_items(items, bounds, p0, p1, hi) for p0, p1 in parts]
        core_vs, core_ve = slices[0][2], slices[-1][3]
        if core_vs < 0 or core_ve < 0:
            self._emit_text(rs, re_, self._lit_text(items, ident, re_))
            self._pending_settle(pending, pending_meta, s, register=False)
            self._check_literal_fence(s)
            return
        if core_vs > rs:
            self._emit(rs, core_vs)
        gspan = Span(core_vs, core_ve)
        context = (
            "item"
            if force
            else "abstract"
            if self.env_stack and self.env_stack[-1] == "abstract"
            else "para"
        )
        self._pending_settle(pending, pending_meta, s, register=True)
        refs = [
            self._new_chunk(part_s, context, Span(pvs, pve), part_i, flags=run_flags)
            for part_s, part_i, pvs, pve in slices
        ]
        self.pieces.append(
            Piece(
                PieceKind.CHUNK_REF,
                gspan,
                "".join(refs),
                self.env_stack[-1] if self.env_stack else None,
                run_flags,
            )
        )
        if core_ve < re_:
            self._emit(core_ve, re_)

    def _pending_settle(
        self,
        pending: dict[str, str],
        pending_meta: dict[str, PhMeta],
        s: str,
        *,
        register: bool,
    ) -> None:
        for tok, body in pending.items():
            if tok in s:
                if register:
                    self.state.ph_map[tok] = body
                    if (meta := pending_meta.get(tok)) is not None:
                        self.state.ph_meta[tok] = meta
            else:
                self._run_pending[tok] = body
                if (meta := pending_meta.get(tok)) is not None:
                    self._run_pending_meta[tok] = meta

    def _lit_text(self, items: list[_RunItem], ident: str, re_: int) -> str:
        extent = max(it.vend for it in items)
        if re_ > extent:
            return ident + self.vt.slice(extent, re_)
        return ident

    @staticmethod
    def _slice_items(
        items: list[_RunItem], bounds: list[int], lo: int, hi: int, end: int
    ) -> tuple[str, str, int, int]:
        i_lo = min(bisect_right(bounds, lo) - 1, bisect_left(bounds, lo))
        i_hi = bisect_right(bounds, hi) if hi == end else bisect_left(bounds, hi)
        i_hi = min(i_hi, len(items))
        acc = bounds[i_lo]
        out_s: list[str] = []
        out_i: list[str] = []
        vs = ve = -1
        for it in items[i_lo:i_hi]:
            nxt = acc + len(it.surface)
            keep = nxt > lo and acc < hi
            if not it.surface and acc >= lo and (acc < hi or acc == hi == end):
                keep = True
            if keep:
                out_s.append(it.surface)
                out_i.append(it.ident)
                if vs < 0:
                    vs = it.vstart
                ve = it.vend
            acc = nxt
        return "".join(out_s), "".join(out_i), vs, ve

    @staticmethod
    def _split_bounds(
        s: str, bounds: list[int], lo: int, hi: int
    ) -> list[tuple[int, int]]:
        if hi - lo <= CHUNK_MAX:
            return [(lo, hi)]
        parts: list[tuple[int, int]] = []
        i = lo
        while i < hi:
            hard = min(i + CHUNK_MAX, hi)
            if hard >= hi:
                parts.append((i, hi))
                break
            g = i + _pick_cut(s, i, hard)
            k = bisect_left(bounds, g)
            snap = g if bounds[k] == g else min(bounds[k], hi)
            parts.append((i, snap))
            i = snap
        return [p for p in parts if p[1] > p[0]]

    def _open_group(self, t: Tok) -> None:
        fid, a, b = t.src
        self._cover_gap(fid, a)
        vspan = self._cover_to(fid, b)
        self._open_origin = (fid, a, b)
        self._open_vspan = vspan
        self._open_toks = []
        self._open_side_effect = False

    def _close_group(self: Segmenter, tail_cur: StreamCursor | None = None) -> None:
        o = self._open_origin
        vspan = self._open_vspan
        if o is None or vspan is None:
            return
        from .dispatch import _ExpandRunner  # noqa: PLC0415

        head = SliceCursor(self._open_toks, self.file_texts)
        if self._open_side_effect:
            segs: list[str] | None = None
            absorbed: list[Tok] = []
        elif tail_cur is not None:
            bridge = BridgeCursor(head, tail_cur, origin_fid=o[0])
            segs = _ExpandRunner(self).run(bridge, depth=0)
            bridge.finalize(abort=segs is None)
            absorbed = bridge.absorbed_tail
        else:
            segs = _ExpandRunner(self).run(head, depth=0)
            absorbed = []
        if segs is None:
            self._flush_run(vspan.start)
            self._emit(vspan.start, vspan.end)
            self._open_origin = None
            self._open_vspan = None
            self._open_toks = []
            self._open_side_effect = False
            return
        if absorbed:
            end_pos = max(x.pos[2] for x in absorbed)
            if end_pos > self._cons(o[0]):
                vext = self._cover_to(o[0], end_pos)
                vspan = Span(vspan.start, vext.end)
                self._open_origin = (o[0], o[1], end_pos)
        ph = (
            self._ph(PhType.EXPAND, self.vt.slice(vspan.start, vspan.end))
            if vspan.end > vspan.start
            else ""
        )
        self._rappend(segs[0], ph, vspan)
        self._run_has_expand = True
        for seg in segs[1:]:
            if seg:
                self._rappend("\n\n" + seg, "", Span(vspan.end, vspan.end))
        self._open_origin = None
        self._open_vspan = None
        self._open_toks = []

    def _in_group(self, t: Tok) -> bool:
        o = self._open_origin
        if o is None:
            return False
        if t.gen > 0:
            org = t.origin
            if org is None:
                return False
            return org == o or (org[0] == o[0] and o[1] <= org[1] and org[2] <= o[2])
        fid, a, _b = t.pos
        return fid == o[0] and o[1] <= a < o[2]
