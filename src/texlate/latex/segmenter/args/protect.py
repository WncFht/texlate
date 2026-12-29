r"""``latex/segmenter.args.protect``: 保护调用与 keyval 尾参。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.latex.model import PhType, ScanWarning, match_brace
from texlate.latex.segmenter._common import _kv_list_shaped, _verb_delim_tok
from texlate.latex.segmenter.args.read import _ArgsRead

if TYPE_CHECKING:
    from texlate.latex.model import ScanState, Span
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter._common import TokenSource, _Vtex

_CITE_RANGE_KEY_RX = re.compile(r"\s*\d+\s*-+\s*\d+\s*")


class _ArgsProtect(_ArgsRead):
    if TYPE_CHECKING:
        state: ScanState
        vt: _Vtex
        file_texts: list[str]

        def _cover_ph(
            self, fid: int, end: int, typ: PhType, gap: Tok | None = None
        ) -> Span: ...
        def _skip_past(self, src: TokenSource, fid: int, end: int) -> None: ...

    def _protect_cs(  # noqa: C901, PLR0915 -- star/delim/opt/mand protection scan
        self,
        t: Tok,
        src: TokenSource,
        typ: PhType,
        *,
        mand: int = 3,
        verbatim: bool = False,
    ) -> None:
        fid, _a, b = t.pos
        end = b
        # * 与定界符查裸位，不跳空白
        x = src.read()
        if x is not None and x.kind == "other" and x.text == "*":
            end = x.pos[2]
            x = src.read()
        if verbatim and x is not None:
            d = "\\" if x.kind == "cs" else x.text
            if _verb_delim_tok(x):
                ftext = self.file_texts[fid]
                e = ftext.find(d, x.pos[1] + 1)
                eol = ftext.find("\n", x.pos[1] + 1)
                lim = eol if eol >= 0 else len(ftext)
                end = e + 1 if 0 <= e < lim else lim
                self._cover_ph(fid, end, typ, gap=t)
                self._skip_past(src, fid, end)
                return
        if x is not None:
            src.unread([x])
        pulled: list[Tok] = []
        for _ in range(3):
            x = self._peek_nonspace(src, pulled)
            if x is not None and x.kind == "other" and x.text == "[":
                hit = self._collect_group(src, x, brace=False)
                if hit is not None:
                    end = hit[1].pos[2]
                    pulled.clear()
                    continue
                self._unread_pulled(src, pulled)
                break
            self._unread_pulled(src, pulled, x)
            break
        key_span: tuple[int, int] | None = None
        for _ in range(mand):
            x = self._peek_nonspace(src, pulled)
            if x is not None and x.kind == "lbrace":
                if verbatim:
                    e = match_brace(self.file_texts[fid], x.pos[1], verbatim=True)
                    if e is None:
                        self._unread_pulled(src, pulled, x)
                        break
                    end = e
                    pulled.clear()
                    self._skip_past(src, fid, e)
                    continue
                hit = self._collect_group(src, x, brace=True)
                if hit is None:
                    self._unread_pulled(src, pulled)
                    break
                key_span = (x.pos[2], hit[1].pos[1])
                end = hit[1].pos[2]
                pulled.clear()
                continue
            self._unread_pulled(src, pulled, x)
            break
        self._protect_key_warns(t, fid, end, typ, key_span)
        self._cover_ph(fid, end, typ, gap=t)

    def _protect_key_warns(
        self,
        t: Tok,
        fid: int,
        end: int,
        typ: PhType,
        key_span: tuple[int, int] | None,
    ) -> None:
        if t.text == "bibitem" and self.file_texts[fid][end : end + 1] == "(":
            self.state.warnings.append(
                ScanWarning("bibitem_paren", len(self.vt), "\\bibitem(n) 形")
            )
        if (
            typ is PhType.CITE
            and key_span is not None
            and any(
                _CITE_RANGE_KEY_RX.fullmatch(item)
                for item in self.file_texts[fid][key_span[0] : key_span[1]].split(",")
            )
        ):
            self.state.warnings.append(
                ScanWarning("cite_range_key", len(self.vt), "\\cite{n-m} 区间键")
            )

    def _keyval_tail_end(self, src: TokenSource, end: int) -> int:
        while True:
            pulled: list[Tok] = []
            x = self._peek_nonspace(src, pulled)
            if x is not None and x.kind == "other" and x.text == "=":
                pulled.append(x)
                x = self._peek_nonspace(src, pulled)
            is_brace = x is not None and x.kind == "lbrace"
            is_bracket = x is not None and x.kind == "other" and x.text == "["
            if x is None or not (is_brace or is_bracket):
                self._unread_pulled(src, pulled, x)
                return end
            hit = self._collect_group(src, x, brace=is_brace)
            if hit is None:
                self._unread_pulled(src, pulled)
                return end
            inner, closer = hit
            if closer.pos[0] != x.pos[0] or not _kv_list_shaped(
                self.file_texts[x.pos[0]], x.pos[2], closer.pos[1]
            ):
                self._unread_pulled(src, pulled, x, *inner, closer)
                return end
            end = closer.pos[2]
