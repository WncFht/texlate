r"""``latex/segmenter.args.prose``: 散文参挖掘与子扫渲染。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from texlate.latex.model import PhType, ScanWarning, Span
from texlate.latex.segmenter._common import (
    _ARG_COMMENT_RX,
    _DEAD_ARG_NAMES,
    _DEAD_TAIL_NAMES,
    _SWALLOW_ARG_NAMES,
    TokenSource,
    _ArgTok,
    _ListSource,
    _prose_text_hit,
)
from texlate.latex.segmenter.args.read import _ArgsRead
from texlate.latex.tables import MAX_GEN

if TYPE_CHECKING:
    from texlate.latex.model import ScanState
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter import Segmenter
    from texlate.latex.segmenter._common import _Vtex

# 不含 \author：其 \and 连名易误过词链门
_PROSE_BLOCK_NAMES = frozenset(
    {"markright", "markboth", "address", "institute", "affiliation"}
)

_PROSE_BLOCK_ARITY = {
    "markright": 1,
    "markboth": 2,
    "address": 1,
    "institute": 1,
    "affiliation": 1,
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


class _ArgsProse(_ArgsRead):
    if TYPE_CHECKING:
        state: ScanState
        gen: int
        vt: _Vtex
        file_texts: list[str]

        def spawn(
            self, *, in_arg: bool | None = None, mined: bool | None = None
        ) -> Segmenter: ...
        def _cover_to(self, fid: int, end: int) -> Span: ...
        def _cover_gap(self, fid: int, tok_start: int) -> None: ...
        def _cover_ph(
            self, fid: int, end: int, typ: PhType, gap: Tok | None = None
        ) -> Span: ...
        def _ph(
            self, typ: PhType, body: str, cut: tuple[int, int] | None = None
        ) -> str: ...
        def _rappend(self, surface: str, ident: str, vspan: Span) -> None: ...

    def _mine_prose_block(self, t: Tok, src: TokenSource, fid: int, b: int) -> bool:
        args, end = self._args_tok(
            src, fid, _PROSE_BLOCK_ARITY[t.text], b, allow_single_token=False
        )
        prose_args = self._prose_args_gated(t.text, t, fid, args, "block")
        if not prose_args:
            self._unread_args(src, args)
            return False
        self._cover_gap(fid, t.pos[1])
        self._emit_prose_args(fid, prose_args, PhType.CMD)
        self._cover_ph(fid, end, PhType.CMD)
        return True

    @staticmethod
    def _arg_body_shaped(a: _ArgTok) -> bool:
        for x in a.all_toks:
            if x.kind == "eol_par":
                return True
            if x.kind == "cs" and x.text in _BODY_CS_NAMES:
                return True
        return False

    def _opaque_arg_prose(self, fid: int, a: _ArgTok) -> bool:
        if a.fe <= a.fs or a.cs <= a.fs:
            return False
        # 跨 fid 组无法按 file_texts[fid] 切片判形
        if any(x.pos[0] != fid for x in a.all_toks):
            return False
        if self.file_texts[fid][a.fs] not in "{[":
            return False
        content = self.file_texts[fid][a.cs : a.ce]
        return _prose_text_hit(content)

    def _prose_args_of(self, name: str, fid: int, args: list[_ArgTok]) -> list[_ArgTok]:
        if name in _SWALLOW_ARG_NAMES or name in _DEAD_ARG_NAMES:
            return []
        tail_dead = name in _DEAD_TAIL_NAMES
        out: list[_ArgTok] = []
        nth = 0
        for a in args:
            if a.fe <= a.fs:
                continue
            if (not tail_dead or nth == 0) and self._opaque_arg_prose(fid, a):
                out.append(a)
            nth += 1
        return out

    def _prose_args_gated(
        self, name: str, t: Tok, fid: int, args: list[_ArgTok], tag: str
    ) -> list[_ArgTok]:
        prose_args = self._prose_args_of(name, fid, args)
        if prose_args and self.gen >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", len(self.vt), f"{tag}:{t.text}")
            )
            prose_args = []
        return prose_args

    def _emit_prose_args(
        self, fid: int, prose_args: list[_ArgTok], typ: PhType
    ) -> None:
        for a in prose_args:
            self._cover_ph(fid, a.cs, typ)
            self._rappend_subscan(a, len(self.vt))

    def _rappend_subscan(self, a: _ArgTok, vmark: int) -> int:
        rendered = self._subscan_render(a)
        self._rappend(rendered, rendered, Span(vmark, len(self.vt)))
        return len(self.vt)

    def _subscan_render(self, a: _ArgTok) -> str:
        fid = a.fid
        sub = self.spawn(in_arg=True)
        sub.scan(cast("TokenSource", _ListSource(list(a.toks))), self.file_texts)
        sub_end = len(self.vt)
        self._cover_to(fid, a.ce)
        rendered = "".join(p.text for p in sub.pieces)
        if sub_end < len(self.vt):
            rendered += self.vt.slice(sub_end, len(self.vt))
        return self._arg_comment_ph(rendered)

    def _arg_comment_ph(self, rendered: str) -> str:
        return _ARG_COMMENT_RX.sub(
            lambda m: (
                m.group(0)
                if m.group(0).startswith("\\")
                else self._ph(PhType.COMMENT, m.group(0))
            ),
            rendered,
        )
