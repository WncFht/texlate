r"""``latex/segmenter.args.chunk``: chunk-arg 族与 argspec 分派。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from texlate.latex.model import (
    ArgSpec,
    ArgspecEntry,
    PhType,
    Piece,
    PieceKind,
    ScanWarning,
    Span,
)
from texlate.latex.placeholder import PH_RX
from texlate.latex.segmenter._common import (
    _HYPERREF_BRACE_MAX,
    _chunk_spec_cached,
    _hyperref_brace_split,
    _pick_cut,
)
from texlate.latex.segmenter.args.prose import _ArgsProse
from texlate.latex.segmenter.args.protect import _ArgsProtect
from texlate.latex.tables import CHUNK_ARG_SPEC, CHUNK_MAX, CS_RX, MAX_GEN

if TYPE_CHECKING:
    from texlate.latex.model import ScanState
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter._common import TokenSource, _ArgTok, _Vtex

_TRANSLATABLE_TEXT_RX = re.compile(
    r"[A-Za-z\u00c0-\u024f\u0370-\u052f]{2,}|[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]"
)


def _is_translatable_chunk(rendered: str) -> bool:
    stripped = PH_RX.sub(" ", rendered)
    stripped = CS_RX.sub(" ", stripped)
    return _TRANSLATABLE_TEXT_RX.search(stripped) is not None


class _ArgsChunk(_ArgsProse, _ArgsProtect):
    if TYPE_CHECKING:
        state: ScanState
        in_arg: bool
        gen: int
        vt: _Vtex
        file_texts: list[str]
        pieces: list[Piece]
        env_stack: list[str]

        def _cover_to(self, fid: int, end: int) -> Span: ...
        def _cover_gap(self, fid: int, tok_start: int) -> None: ...
        def _cover_ph(
            self, fid: int, end: int, typ: PhType, gap: Tok | None = None
        ) -> Span: ...
        def _rappend(self, surface: str, ident: str, vspan: Span) -> None: ...
        def _rappend_tok(self, t: Tok) -> None: ...
        def _flush_run(self, end_pos: int) -> None: ...
        def _emit(self, vstart: int, vend: int) -> None: ...
        def _emit_text(self, vstart: int, vend: int, text: str) -> None: ...
        def _new_chunk(
            self, content: str, context: str, gspan: Span, ident: str
        ) -> str: ...
        def _skip_past(self, src: TokenSource, fid: int, end: int) -> None: ...
        def _tikz_tail_end(self, fid: int, pos: int) -> int | None: ...

    def _chunk_target_args(
        self, t: Tok, src: TokenSource, name: str
    ) -> tuple[int, list[_ArgTok], _ArgTok | None]:
        fid, _a, b = t.pos
        pulled: list[Tok] = []
        x = self._peek_nonspace(src, pulled)
        if x is not None and x.kind == "other" and x.text == "*":
            b = x.pos[2]
        else:
            self._unread_pulled(src, pulled, x)
        spec_str, tidx = CHUNK_ARG_SPEC.get(name, ("om", 1))
        spec = _chunk_spec_cached(spec_str)
        args, _end = self._args_tok(src, fid, spec, b, allow_single_token=True)
        # 按位序 tidx 取槽而不退 real[-1]，避免误把 \captionof 类型名或 \section[opt] 当可译正文
        target: _ArgTok | None = None
        if tidx < len(args) and args[tidx].fe > args[tidx].fs:
            target = args[tidx]
        return b, args, target

    def _handle_chunk_arg(self, t: Tok, src: TokenSource, name: str) -> None:
        fid, _a, _b = t.pos
        _b, args, target = self._chunk_target_args(t, src, name)
        if target is not None and self.gen >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", len(self.vt), f"chunk:{name}")
            )
        if (
            target is None
            or (target.cs, target.ce) == (target.fs, target.fe)
            or self.gen >= MAX_GEN
        ):
            self._unread_args(src, args)
            self._rappend_tok(t)
            return
        self._cover_gap(fid, t.pos[1])
        if not self.file_texts[fid][target.cs : target.ce].strip():
            vspan = self._cover_to(fid, target.fe)
            self._rappend(
                self.vt.slice(vspan.start, vspan.end),
                self.vt.slice(vspan.start, vspan.end),
                vspan,
            )
            return
        vpre = self._cover_to(fid, target.cs)
        rendered = self._subscan_render(target)
        vce = len(self.vt)
        vclose = self._cover_to(fid, target.fe)
        if self.in_arg:
            text = (
                self.vt.slice(vpre.start, vpre.end)
                + rendered
                + self.vt.slice(vclose.start, vclose.end)
            )
            self._rappend(
                text,
                text,
                Span(vpre.start, vclose.end),
            )
            return
        self._flush_run(vpre.start)
        self._emit(vpre.start, vpre.end)
        gspan = Span(vpre.end, vce)
        if not _is_translatable_chunk(rendered):
            # 保留 rendered 中的占位符引用，防 ph_map 留死项
            self._emit_text(gspan.start, gspan.end, rendered)
        else:
            ctx = "abstract" if name in ("abstract", "abst") else name
            refs = "".join(
                self._new_chunk(part, ctx, gspan, part)
                for part in self._split_rendered(rendered)
            )
            self.pieces.append(
                Piece(
                    PieceKind.CHUNK_REF,
                    gspan,
                    refs,
                    self.env_stack[-1] if self.env_stack else None,
                )
            )
        self._emit(vclose.start, vclose.end)

    def _preamble_chunk_arg(self, t: Tok, src: TokenSource, name: str) -> bool:
        fid, _a, _b = t.pos
        b, args, target = self._chunk_target_args(t, src, name)
        if (
            target is None
            or (target.cs, target.ce) == (target.fs, target.fe)
            or self.gen >= MAX_GEN
            or not self.file_texts[fid][target.cs : target.ce].strip()
        ):
            self._unread_args(src, args)
            self._cover_to(fid, b)
            return True
        # 导言区 run 不中途冲刷，须即时 emit literal 保持平铺（不走 _cover_gap）
        vpre = self._cover_to(fid, target.cs)
        self._emit(self.pieces[-1].span.end if self.pieces else 0, vpre.end)
        rendered = self._subscan_render(target)
        vce = len(self.vt)
        vclose = self._cover_to(fid, target.fe)
        gspan = Span(vpre.end, vce)
        if not _is_translatable_chunk(rendered):
            self._emit_text(gspan.start, gspan.end, rendered)
        else:
            ctx = "abstract" if name in ("abstract", "abst") else name
            refs = "".join(
                self._new_chunk(part, ctx, gspan, part)
                for part in self._split_rendered(rendered)
            )
            self.pieces.append(Piece(PieceKind.CHUNK_REF, gspan, refs, None))
        self._emit(vce, vclose.end)
        return True

    @staticmethod
    def _split_rendered(core: str) -> list[str]:
        if len(core) <= CHUNK_MAX:
            return [core]
        parts: list[str] = []
        i, n = 0, len(core)
        while i < n:
            hard = min(i + CHUNK_MAX, n)
            if hard >= n:
                parts.append(core[i:])
                break
            cut = _pick_cut(core, i, hard)
            parts.append(core[i : i + cut])
            i += cut
        return parts

    def _try_hyperref_brace_form(
        self, t: Tok, src: TokenSource, e: ArgspecEntry, fid: int, b: int
    ) -> bool:
        pulled_hr: list[Tok] = []
        nxt_hr = self._peek_nonspace(src, pulled_hr)
        self._unread_pulled(src, pulled_hr, nxt_hr)
        if nxt_hr is None or nxt_hr.kind != "lbrace":
            return False
        hit_hr = self._try_args(
            src,
            fid,
            [ArgSpec("m")] * _HYPERREF_BRACE_MAX,
            b,
            allow_single_token=False,
        )
        if hit_hr is None:
            return False
        args_hr, end_hr = hit_hr
        consumed = [a for a in args_hr if a.fe > a.fs]
        n_key, n_eff = _hyperref_brace_split(len(consumed))
        if n_eff < len(consumed):
            self._unread_args(src, args_hr[n_eff:])
            consumed = consumed[:n_eff]
            end_hr = consumed[-1].fe
        roles_hr = ("key",) * n_key + ("text",) * (n_eff - n_key)
        e_hr = ArgspecEntry(
            name=e.name,
            package=e.package,
            signature=" ".join(["m"] * n_eff),
            arg_roles=roles_hr,
            policy="chunk-arg",
        )
        self._emit_argspec_chunks(t, src, e_hr, consumed, end_hr, b)
        return True

    def _handle_argspec_cs(  # noqa: C901, PLR0911 -- policy dispatch order
        self, t: Tok, src: TokenSource, e: ArgspecEntry
    ) -> None:
        fid, _a, b = t.pos
        if e.policy == "verbatim":
            # 字节级配对，防参数内 % 被当注释截断
            spec = _chunk_spec_cached(e.signature)
            mand = sum(s.kind in ("m", "v", "n") for s in spec)
            self._protect_cs(t, src, PhType.CMD, mand=mand, verbatim=True)
            return
        if e.policy == "literal":
            self._rappend_tok(t)
            return
        spec = _chunk_spec_cached(e.signature)
        if e.name == "hyperref" and self._try_hyperref_brace_form(t, src, e, fid, b):
            return
        if e.name == "tikz" and e.policy in ("protect", "key"):
            tail_end = self._tikz_tail_end(fid, b)
            if tail_end is not None:
                self._cover_ph(fid, tail_end, PhType.CMD, gap=t)
                self._skip_past(src, fid, tail_end)
                return
        hit = self._try_args(src, fid, spec, b, allow_single_token=True)
        args, end = hit or ([], b)
        if e.policy == "chunk-arg":
            self._emit_argspec_chunks(t, src, e, args, end, b)
            return
        if not any(a.fe > a.fs for a in args):
            if e.policy == "boundary" and not self.in_arg:
                vspan = self._cover_to(fid, self._keyval_tail_end(src, b))
                self._flush_run(vspan.start)
                self._emit(vspan.start, vspan.end)
                return
            if e.policy in ("protect", "key"):
                self._cover_ph(fid, self._keyval_tail_end(src, b), PhType.CMD, gap=t)
                return
            self._rappend_tok(t)
            return
        self._cover_gap(fid, t.pos[1])
        end = self._keyval_tail_end(src, end)
        if e.policy == "boundary" and not self.in_arg:
            vspan = self._cover_to(fid, end)
            self._flush_run(vspan.start)
            self._emit(vspan.start, vspan.end)
            return
        prose_args = self._prose_args_gated(e.name, t, fid, args, "argspec")
        self._emit_prose_args(fid, prose_args, PhType.CMD)
        self._cover_ph(fid, end, PhType.CMD)

    def _emit_argspec_chunks(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- alternating literal/chunk emission
        self,
        t: Tok,
        src: TokenSource,
        e: ArgspecEntry,
        args: list[_ArgTok],
        end: int,
        b: int,
    ) -> None:
        fid = t.pos[0]
        consumed = [a for a in args if a.fe > a.fs]
        cut = len(args)
        for k, a in enumerate(args):
            if a.fe <= a.fs:
                continue
            role = e.arg_roles[k] if k < len(e.arg_roles) else "skip"
            if role in ("text", "opt-text") and (a.cs, a.ce) == (a.fs, a.fe):
                cut = k
                break
        if cut < len(args):
            self._unread_args(src, args[cut:])
            consumed = [a for a in args[:cut] if a.fe > a.fs]
            end = consumed[-1].fe if consumed else b
        if not consumed:
            self._rappend_tok(t)
            return
        end = self._keyval_tail_end(src, end)
        text_k = {
            k
            for k, a in enumerate(args[:cut])
            if a.fe > a.fs
            and (e.arg_roles[k] if k < len(e.arg_roles) else "skip")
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
        ops: list[tuple[str, int | _ArgTok]] = []
        for k, a in enumerate(args[:cut]):
            if a.fe <= a.fs:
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
                vmark = self._rappend_subscan(cast("_ArgTok", x), vmark)
            return
        self._cover_gap(fid, t.pos[1])
        v0 = self._cover_to(fid, cast("int", ops[0][1]))
        self._flush_run(v0.start)
        self._emit(v0.start, v0.end)
        cur_v = v0.end
        for op, x in ops[1:]:
            if op == "lit":
                v = self._cover_to(fid, cast("int", x))
                self._emit(v.start, v.end)
                cur_v = v.end
                continue
            rendered = self._subscan_render(cast("_ArgTok", x))
            gspan = Span(cur_v, len(self.vt))
            if not _is_translatable_chunk(rendered):
                self._emit_text(gspan.start, gspan.end, rendered)
            else:
                refs = "".join(
                    self._new_chunk(part, e.name, gspan, part)
                    for part in self._split_rendered(rendered)
                )
                self.pieces.append(
                    Piece(
                        PieceKind.CHUNK_REF,
                        gspan,
                        refs,
                        self.env_stack[-1] if self.env_stack else None,
                    )
                )
            cur_v = gspan.end
