r"""``latex/segmenter`` 状态与账本核心：覆盖/run/piece/flush/展开组。"""

from __future__ import annotations

from bisect import (
    bisect_left,
    bisect_right,
)
from typing import TYPE_CHECKING

from texlate.core.texscan import needs_seam_space
from texlate.latex.model import (
    Chunk,
    PhType,
    Piece,
    PieceKind,
    ScanState,
    ScanWarning,
    Span,
)
from texlate.latex.placeholder import (
    PH_RX,
)
from texlate.latex.tables import (
    CHUNK_MAX,
    CHUNK_MIN,
    CS_RX,
    NONALPHA_RX,
)

from ._common import (
    _COMMENT_GAP_RX,
    _LEAD_WS_RX,
    _TRAIL_WS_RX,
    TokenSource,
    _EnvDeadTok,
    _pick_cut,
    _RunItem,
    _Vtex,
)

if TYPE_CHECKING:
    from texlate.latex.mouth import (
        Tok,
    )
    from texlate.latex.segmenter import Segmenter

r"""``Segmenter`` 状态与账本核——覆盖/run/piece/flush/展开组。"""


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
        r"""初始化分段器；``mined`` 在保护环境体内照常分派而不建 run chunk。"""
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
        self._stop = False
        self._env_dead: dict[str, _EnvDeadTok] = {}
        self._doc_begin = -1
        self._doc_opened = False
        self._preamble = False
        self._ph_scan_n = 0
        self._run_brace = 0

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
        return sub

    def _cons(self, fid: int) -> int:
        return self.cons.get(fid, 0)

    def _cover_to(self, fid: int, end: int) -> Span:
        sp, _text = self._cover_text(fid, end)
        return sp

    def _cover_text(self, fid: int, end: int) -> tuple[Span, str]:
        a = self._cons(fid)
        if end <= a:
            # 回放/乱序已覆盖，零宽锚在当前 vtex 末而非文件位 a
            return Span(len(self.vt), len(self.vt)), ""
        text = self.file_texts[fid][a:end]
        sp = self.vt.cover(text)
        self.cons[fid] = end
        return sp, text

    def _gap_surface(self, fid: int, cons0: int, tok_start: int) -> str:
        # 去注释后纯空白且非空时折叠为单空格（调用方须传 _cover_to 前的 cons0）
        if cons0 < 0 or tok_start <= cons0:
            return ""
        gap = _COMMENT_GAP_RX.sub("", self.file_texts[fid][cons0:tok_start])
        return " " if gap and not gap.strip() else ""

    def _cover_gap(self, fid: int, tok_start: int) -> None:
        # 间隙单独进字面项，避免被吞空格/注释混入 ph 体
        cons0 = self._cons(fid)
        if tok_start <= cons0:
            return
        gap, text = self._cover_text(fid, tok_start)
        self._rappend(self._gap_surface(fid, cons0, tok_start), text, gap)

    def _ph(self, typ: PhType, body: str, cut: tuple[int, int] | None = None) -> str:
        if body == "":
            # 零宽回放无字节可保护，避免签发 dead_ph
            return ""
        if (
            cut is not None
            and cut[1] < len(self.file_texts[cut[0]])
            and needs_seam_space(body, self.file_texts[cut[0]][cut[1]])
        ):
            self.state.warnings.append(
                ScanWarning("letters_cut", len(self.vt), body[-40:])
            )
        return self.state.issuer.new(
            typ, body, self.state.ph_map, self.state.ph_reserved
        )

    def _rappend_ph(self, ph: str, vspan: Span) -> None:
        if not ph:
            return
        self._rappend(ph, ph, vspan)

    def _rappend(self, surface: str, ident: str, vspan: Span) -> None:
        # 前项以 \letters 结尾且本项以字母开头时补空格，防止双轨各自粘成假 cs
        if self._run:
            prev = self._run[-1]
            if needs_seam_space(prev.surface, surface):
                surface = " " + surface
            if needs_seam_space(prev.ident, ident):
                ident = " " + ident
        if self._run_start is None:
            self._run_start = vspan.start
        self._run.append(_RunItem(surface, ident, vspan.start, vspan.end))

    def _rappend_tok(self: Segmenter, t: Tok) -> None:
        # 新 run 首项前间隙独立 emit，避免前导空白进 chunk 被译文剥离后粘连
        fid, _a, b = t.pos
        cons0 = self._cons(fid)
        if self._run_start is None and t.pos[1] > cons0:
            vgap = self._cover_to(fid, t.pos[1])
            self._emit(vgap.start, vgap.end)
            vspan, ident = self._cover_text(fid, b)
            self._rappend(self._tok_surface(t), ident, vspan)
            return
        vspan, ident = self._cover_text(fid, b)
        self._rappend(
            self._gap_surface(fid, cons0, t.pos[1]) + self._tok_surface(t),
            ident,
            vspan,
        )

    def _rappend_text_run(self, fid: int, a: int, end: int) -> None:
        # 调用方保证 run 首尾非空白，避免 _slice_items 无法切进 item 内部 strip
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
        src: TokenSource | None = None,
    ) -> Span:
        self._cover_gap(fid, tok_start)
        vspan, body = self._cover_text(fid, end)
        self._rappend_ph(self._ph(typ, body), vspan)
        if src is not None:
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
            )
        )

    def _new_chunk(self, content: str, context: str, gspan: Span, ident: str) -> str:
        cid = len(self.state.chunks)
        while f"[[CHUNK_{cid}]]" in self.state.ph_reserved:
            # 死位 content 设为 token 自身，以保持 chunks[id] 对齐并原样还原撞号字面
            self.state.chunks.append(
                Chunk(
                    id=cid,
                    content=f"[[CHUNK_{cid}]]",
                    span=Span(gspan.start, gspan.start),
                )
            )
            cid += 1
        self.state.chunks.append(
            Chunk(
                id=cid,
                content=content,
                context=context,
                span=gspan,
                env=self.env_stack[-1] if self.env_stack else None,
                placeholders=PH_RX.findall(content),
            )
        )
        token = f"[[CHUNK_{cid}]]"
        if ident != content:
            self.state.ph_map[token] = ident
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

    def _flush_run(self, end_pos: int) -> None:
        items = self._run
        self._run = []
        rs = self._run_start
        self._run_start = None
        has_expand = self._run_has_expand
        self._run_has_expand = False
        self._run_brace = 0
        pending = self._run_pending
        self._run_pending = {}
        if rs is None or not items:
            self._run_pending.update(pending)
            return
        s = "".join(it.surface for it in items)
        ident = "".join(it.ident for it in items)
        re_ = end_pos
        if not s.strip() or self.in_arg or self.mined:
            self._emit_text(rs, re_, self._lit_text(items, ident, re_))
            self._pending_settle(pending, s, register=False)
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
            self._pending_settle(pending, s, register=False)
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
            self._pending_settle(pending, s, register=False)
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
        self._pending_settle(pending, s, register=True)
        refs = [
            self._new_chunk(part_s, context, Span(pvs, pve), part_i)
            for part_s, part_i, pvs, pve in slices
        ]
        self.pieces.append(
            Piece(
                PieceKind.CHUNK_REF,
                gspan,
                "".join(refs),
                self.env_stack[-1] if self.env_stack else None,
            )
        )
        if core_ve < re_:
            self._emit(core_ve, re_)

    def _pending_settle(
        self, pending: dict[str, str], s: str, *, register: bool
    ) -> None:
        for tok, body in pending.items():
            if tok in s:
                if register:
                    self.state.ph_map[tok] = body
            else:
                self._run_pending[tok] = body

    def _lit_text(self, items: list[_RunItem], ident: str, re_: int) -> str:
        # re_ 可越过末项 vend，须补回已盖未挂项的尾部注释/空白
        extent = max(it.vend for it in items)
        if re_ > extent:
            return ident + self.vt.slice(extent, re_)
        return ident

    @staticmethod
    def _slice_items(
        items: list[_RunItem], bounds: list[int], lo: int, hi: int, end: int
    ) -> tuple[str, str, int, int]:
        # 零宽项归入 lo<=acc<hi 段（恰在 end 的归末段），避免 ident 两侧漏收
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

    def _close_group(self: Segmenter) -> None:
        # 零宽 Span 为 falsy，判空须用 is None
        if self._open_origin is None or self._open_vspan is None:
            return
        vspan = self._open_vspan
        segs = self._group_surface() if not self._open_side_effect else None
        if segs is None:
            # 组内含副作用或无法闭合的保护环境时整组回退 literal
            self._flush_run(vspan.start)
            self._emit(vspan.start, vspan.end)
            self._open_origin = None
            self._open_vspan = None
            self._open_toks = []
            self._open_side_effect = False
            return
        # 零宽 vspan 表示 callsite 已盖，避免签发会被丢弃的 dead_ph
        ph = (
            self._ph(PhType.EXPAND, self.vt.slice(vspan.start, vspan.end))
            if vspan.end > vspan.start
            else ""
        )
        self._rappend(segs[0], ph, vspan)
        self._run_has_expand = True
        for seg in segs[1:]:
            # eol_par 后续段挂在同一 run 内且 ident 为空，避免 literal 路径丢结构字节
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
            # origin 落在调用区间内的嵌套展开同属本组，防外层组提前关闭
            return org == o or (org[0] == o[0] and o[1] <= org[1] and org[2] <= o[2])
        fid, a, _b = t.pos
        return fid == o[0] and o[1] <= a < o[2]
