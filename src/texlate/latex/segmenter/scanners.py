r"""``latex/segmenter/scanners``: 唯一命令/数学/逐字/保护参扫描器（服务主流与展开组）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import texlate.latex.tables as _tables
from texlate.latex.argspec import ArgSpecIR, ParamKind, compile_xparse
from texlate.latex.chars import match_brace
from texlate.latex.cursor import (
    BoundArg,
    BridgeCursor,
    SliceCursor,
    StreamCursor,
    TokCursor,
    read_args,
    read_group,
)
from texlate.latex.gullet import MacroDef
from texlate.latex.model import PhType, ScanWarning
from texlate.latex.tables import (
    BOUNDARY_TAIL,
    DIMEN_TAIL_KIND,
    FILENAME_CHARS,
    IMPORT2_CMDS,
    MAX_GEN,
    PROTECT_NAMES,
    strip_fname_quotes,
)

from .cursor_ops import (
    advance_slice_from,
    read_fname_toks,
    read_quoted_toks,
    skip_math_textarg,
)
from .prose_mine import (
    _DEAD_ARG_NAMES,
    _DEAD_TAIL_NAMES,
    _PROSE_BLOCK_NAMES,
    _SWALLOW_ARG_NAMES,
    _keyval_tail_end,
    _prose_arg_hit,
)
from .tail_scan import (
    _DIMEN_UNITS,
    FOREACH_NAMES,
    scan_foreach_tail_cursor,
    scan_tex_tail_cursor,
)
from .util import (
    _COND_GROUP_ARGS,
    _GRP_SCAN_CAP,
    _KEYARG_TAIL_DEPTH,
    _KEYARG_TAIL_RX,
    _MATH_TEXTARG,
    _PROTECT_TYP,
    _cite_ref_type,
    _surfs,
    _tok_surface,
    _verb_delim_tok,
)

if TYPE_CHECKING:
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter import Segmenter
    from texlate.latex.segmenter.tok import TokenSource

_CITE_RANGE_KEY_RX = re.compile(r"\s*\d+\s*-+\s*\d+\s*")
_PROBE_SPEC = compile_xparse("ommmmmm")
_CALL1_SPEC = compile_xparse("sooom")
_CALL2_SPEC = compile_xparse("sooomm")
_URL_SPEC = compile_xparse("m")


def _cite_ref_mand(name: str) -> int:
    e = _tables.REGISTRY.lookup_cmd(name)
    if e is None or not e.spec:
        return 1
    return max(1, sum(1 for s in e.spec if s.kind in ("m", "v", "n")))


def _keyarg_spec(name: str) -> ArgSpecIR:
    if name in ("url", "path"):
        return _URL_SPEC
    return _CALL2_SPEC if name == "inputminted" else _CALL1_SPEC


def _keyarg_tail(  # noqa: C901 -- macro body tail classification
    seg: Segmenter, m: object, src: TokenSource | None = None, depth: int = 0
) -> str | None:
    if depth >= _KEYARG_TAIL_DEPTH or m is None:
        return None
    name: str | None = None
    body = getattr(m, "body", None)
    if isinstance(body, list):
        for x in reversed(body):
            if x.kind in ("space", "eol_par"):
                continue
            if x.kind == "cs":
                name = x.text
            break
    elif isinstance(body, str):
        mm = _KEYARG_TAIL_RX.search(body)
        if mm is not None:
            name = mm.group(1)
    elif hasattr(m, "kind") and getattr(m, "kind", "") == "cs":
        name = m.text  # type: ignore[union-attr]
    elif isinstance(m, str):
        name = m
    if name is None:
        return None
    if _cite_ref_type(name) is not None or name in PROTECT_NAMES:
        return name
    tab = getattr(src, "macros", None) or seg.state.macros
    m2 = tab.resolve(tab.lookup(name))
    if m2 is None or m2 is m:
        return None
    return _keyarg_tail(seg, m2, src, depth + 1)


def _protect_key_warns(  # noqa: PLR0913, PLR0917 -- warn helper context
    seg: Segmenter,
    t: Tok,
    fid: int,
    end: int,
    typ: PhType,
    key_span: tuple[int, int] | None,
) -> None:
    if t.text == "bibitem" and seg.file_texts[fid][end : end + 1] == "(":
        seg.state.warnings.append(
            ScanWarning("bibitem_paren", len(seg.vt), "\\bibitem(n) 形")
        )
    if (
        typ is PhType.CITE
        and key_span is not None
        and any(
            _CITE_RANGE_KEY_RX.fullmatch(item)
            for item in seg.file_texts[fid][key_span[0] : key_span[1]].split(",")
        )
    ):
        seg.state.warnings.append(
            ScanWarning("cite_range_key", len(seg.vt), "\\cite{n-m} 区间键")
        )


def _handle_protect_cs(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915 -- unified cite/ref/url/protect scanner
    seg: Segmenter,
    t: Tok,
    cur: TokCursor,
    typ: PhType,
    *,
    mand: int,
    verbatim: bool = False,
) -> tuple[bool, int, tuple[int, int] | None]:
    """在任意 ``TokCursor`` 上读取保护命令参数；返回 ``(ok, byte_end, key_span)``。"""
    fid, _a, b = t.pos
    end = b
    x = cur.peek(0)
    if x is not None and x.kind == "other" and x.text == "*":
        cur.next()
        end = x.pos[2]
        x = cur.peek(0)
    if verbatim and x is not None and _verb_delim_tok(x):
        m_v = cur.mark()
        cur.next()
        if cur.is_stream:
            d = "\\" if x.kind == "cs" else x.text
            ftext = cur.file_texts[fid]
            e = ftext.find(d, x.pos[1] + 1)
            eol = ftext.find("\n", x.pos[1] + 1)
            lim = eol if eol >= 0 else len(ftext)
            end = e + 1 if 0 <= e < lim else lim
            cur.skip_to_byte(fid, end)
            return True, end, None
        # 展开组内按 token 匹配同定界符
        for _ in range(_GRP_SCAN_CAP):
            y = cur.next()
            if y is None or y.kind == "eol_par":
                cur.rewind(m_v)
                return False, b, None
            if (
                y.kind == "space"
                and "\n" in cur.file_texts[y.pos[0]][y.pos[1] : y.pos[2]]
            ):
                cur.rewind(m_v)
                return False, b, None
            if x.kind == "cs":
                if y.kind == "cs":
                    return True, y.pos[2], None
            elif y.kind == x.kind and y.text == x.text:
                return True, y.pos[2], None
        cur.rewind(m_v)
        return False, b, None

    key_span: tuple[int, int] | None = None
    unmatched = getattr(cur, "unmatched_open", None)
    for _ in range(3):
        m = cur.mark()
        nxt = _skip_spaces_cursor(cur)
        if nxt is not None and nxt.kind == "other" and nxt.text == "[":
            hit = read_group(
                cur,
                brace=False,
                stop_on_par=not cur.is_stream,
                unmatched_open=unmatched,
            )
            if hit is not None:
                end = hit[2].pos[2]
                continue
            cur.rewind(m)
            break
        cur.rewind(m)
        break
    for _ in range(mand):
        m = cur.mark()
        nxt = _skip_spaces_cursor(cur)
        if nxt is not None and nxt.kind == "lbrace":
            if verbatim and cur.is_stream:
                e = match_brace(cur.file_texts[fid], nxt.pos[1], verbatim=True)
                if e is None:
                    cur.rewind(m)
                    break
                cur.next()
                cur.skip_to_byte(fid, e)
                end = e
                continue
            hit = read_group(
                cur, brace=True, stop_on_par=not cur.is_stream, unmatched_open=unmatched
            )
            if hit is None:
                cur.rewind(m)
                break
            key_span = (hit[0].pos[2], hit[2].pos[1])
            end = hit[2].pos[2]
            continue
        cur.rewind(m)
        break
    if cur.is_stream:
        _protect_key_warns(seg, t, fid, end, typ, key_span)
    return True, end, key_span


def _skip_spaces_cursor(cur: TokCursor) -> Tok | None:
    while True:
        x = cur.peek(0)
        if x is None or x.kind != "space":
            return x
        cur.next()


def _skip_ws_nl_cursor(cur: TokCursor) -> Tok | None:
    while True:
        x = cur.peek(0)
        if x is None or x.kind not in ("space", "eol_par"):
            return x
        cur.next()


_COND_DIGITS = frozenset("0123456789")
_COND_OCT = frozenset("01234567")
_COND_HEX = frozenset("0123456789abcdefABCDEF")
_COND_REL = frozenset("<=>")


def _cond_tok_ok(t: Tok | None, fid: int | None) -> bool:
    return t is not None and (fid is None or (t.gen == 0 and t.pos[0] == fid))


def _scan_cond_run(
    cur: TokCursor, fid: int | None, chars: frozenset[str]
) -> Tok | None:
    last: Tok | None = None
    while True:
        x = cur.peek(0)
        if (
            x is None
            or not _cond_tok_ok(x, fid)
            or x.kind == "cs"
            or x.text not in chars
        ):
            return last
        last = cur.next()


def _scan_cond_unit(cur: TokCursor, fid: int | None) -> int | None:
    m = cur.mark()
    buf = ""
    last: Tok | None = None
    base_m = m
    while len(buf) < 5:  # noqa: PLR2004 -- longest TeX unit is "filll"
        x = _skip_spaces_cursor(cur) if not buf else cur.peek(0)
        if x is None or not _cond_tok_ok(x, fid) or x.kind != "letter":
            break
        cur.next()
        buf += x.text
        last = x
        if buf.lower() == "true":
            base_m = cur.mark()
            buf = ""
            continue
        if buf.lower() in _DIMEN_UNITS:
            return last.pos[2]
    cur.rewind(base_m)
    return None


def _scan_cond_number(  # noqa: C901, PLR0911, PLR0912 -- minimal TeX <number>/<dimen> operand scan
    cur: TokCursor, fid: int | None, *, allow_dimen: bool = False
) -> int | None:
    m = cur.mark()
    while True:
        t = _skip_spaces_cursor(cur)
        if t is None or not _cond_tok_ok(t, fid):
            cur.rewind(m)
            return None
        if t.kind != "cs" and t.text in ("+", "-"):
            cur.next()
            continue
        break
    unmatched = getattr(cur, "unmatched_open", None)
    if t.kind != "cs" and t.text in _COND_DIGITS:
        cur.next()
        last = _scan_cond_run(cur, fid, _COND_DIGITS) or t
        if allow_dimen:
            pk = cur.peek(0)
            if (
                pk is not None
                and _cond_tok_ok(pk, fid)
                and pk.kind != "cs"
                and pk.text in ".,"
            ):
                cur.next()
                last = _scan_cond_run(cur, fid, _COND_DIGITS) or pk
            uend = _scan_cond_unit(cur, fid)
            if uend is not None:
                return uend
        return last.pos[2]
    if t.kind != "cs" and t.text in ("'", '"'):
        cur.next()
        chars = _COND_OCT if t.text == "'" else _COND_HEX
        last = _scan_cond_run(cur, fid, chars) or t
        return last.pos[2]
    if t.kind != "cs" and t.text == "`":
        cur.next()
        nxt = cur.peek(0)
        if nxt is not None and _cond_tok_ok(nxt, fid):
            cur.next()
            return nxt.pos[2]
        return t.pos[2]
    if t.kind == "lbrace":
        hit = read_group(
            cur,
            brace=True,
            fid=fid,
            stop_on_par=not cur.is_stream,
            unmatched_open=unmatched,
        )
        if hit is not None:
            return hit[2].pos[2]
        cur.rewind(m)
        return None
    if t.kind == "cs":
        cur.next()
        end = t.pos[2]
        t2 = cur.peek(0)
        if t2 is None or not _cond_tok_ok(t2, fid):
            return end
        if t2.kind != "cs" and t2.text in _COND_DIGITS:
            cur.next()
            last = _scan_cond_run(cur, fid, _COND_DIGITS) or t2
            return last.pos[2]
        if t2.kind != "cs" and t2.text == "`":
            cur.next()
            t3 = cur.peek(0)
            if t3 is not None and _cond_tok_ok(t3, fid):
                cur.next()
                return t3.pos[2]
            return t2.pos[2]
        if t2.kind == "lbrace":
            hit = read_group(
                cur,
                brace=True,
                fid=fid,
                stop_on_par=not cur.is_stream,
                unmatched_open=unmatched,
            )
            if hit is not None:
                return hit[2].pos[2]
        return end
    cur.rewind(m)
    return None


def _scan_cond_operands(  # noqa: C901, PLR0911, PLR0912 -- unevaluable TeX \if* operand coverage
    cur: TokCursor, name: str, *, fid: int | None = None
) -> int | None:
    if name in ("ifnum", "ifdim"):
        allow_dimen = name == "ifdim"
        end = _scan_cond_number(cur, fid, allow_dimen=allow_dimen)
        if end is None:
            return None
        m_rel = cur.mark()
        rel = _skip_spaces_cursor(cur)
        if (
            rel is not None
            and _cond_tok_ok(rel, fid)
            and rel.kind != "cs"
            and rel.text in _COND_REL
        ):
            cur.next()
            end = rel.pos[2]
            end2 = _scan_cond_number(cur, fid, allow_dimen=allow_dimen)
            if end2 is not None:
                end = end2
        else:
            cur.rewind(m_rel)
        return end
    if name in ("ifodd", "ifcase", "ifeof", "ifvoid", "ifhbox", "ifvbox"):
        return _scan_cond_number(cur, fid)
    if name in ("ifx", "if", "ifcat"):
        m = cur.mark()
        end: int | None = None
        for _ in range(2):
            x = _skip_spaces_cursor(cur)
            if x is None or not _cond_tok_ok(x, fid) or x.kind == "eol_par":
                cur.rewind(m)
                return None
            cur.next()
            end = x.pos[2]
        return end
    if name == "ifdefined":
        m = cur.mark()
        x = _skip_spaces_cursor(cur)
        if x is not None and _cond_tok_ok(x, fid) and x.kind == "cs":
            cur.next()
            return x.pos[2]
        cur.rewind(m)
        return None
    if name == "ifcsname":
        m = cur.mark()
        for _ in range(_GRP_SCAN_CAP):
            x = cur.next()
            if x is None or not _cond_tok_ok(x, fid) or x.kind == "eol_par":
                cur.rewind(m)
                return None
            if x.kind == "cs" and x.text == "endcsname":
                return x.pos[2]
        cur.rewind(m)
        return None
    return None


class _Scanners:
    """共享单份扫描原语（由 ``DispatchEngine`` 组合）。"""

    def _stream_protect_cs(  # noqa: PLR0913 -- stream protect helper
        self,
        seg: Segmenter,
        t: Tok,
        cur: StreamCursor,
        typ: PhType,
        *,
        mand: int,
        verbatim: bool = False,
    ) -> None:
        fid = t.pos[0]
        _ok, end, _ks = _handle_protect_cs(
            seg, t, cur, typ, mand=mand, verbatim=verbatim
        )
        seg._cover_ph(fid, end, typ, gap=t)  # noqa: SLF001

    def _scan_verb(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- verb/lstinline stream+expand
        self,
        seg: Segmenter,
        t: Tok,
        cur: TokCursor,
        out_expand: list[str] | None = None,
    ) -> bool:
        r"""扫描 ``\verb``/``\verb*``/``\lstinline``；返回是否命中闭合。"""
        fid = t.pos[0]
        name = t.text
        m = cur.mark()
        d = cur.next()
        if d is not None and name.startswith("verb") and d.text == "*":
            d = cur.next()
        if name == "lstinline":
            while d is not None and d.kind in ("space", "eol_par"):
                d = cur.next()
            if d is not None and d.kind == "other" and d.text == "[":
                # 回退 d 以让 read_group 从开 '[' 读取
                cur.rewind(m)
                while (pk := cur.peek(0)) is not None and pk is not d:
                    cur.next()
                hit = read_group(cur, brace=False, stop_on_par=not cur.is_stream)
                if hit is not None:
                    d = _skip_ws_nl_cursor(cur)
                    if d is not None:
                        cur.next()
                else:
                    d = cur.next()
        if d is None or d.kind in ("space", "eol_par"):
            cur.rewind(m)
            return False
        if cur.is_stream:
            ftext = cur.file_texts[fid]
            if d.kind == "lbrace":
                e = match_brace(ftext, d.pos[1], verbatim=True)
                if e is None:
                    cur.rewind(m)
                    return False
                seg._protect_span(PhType.VERB, fid, t.pos[1], e, src=cur.src)  # noqa: SLF001
                cur.skip_to_byte(fid, e)
                return True
            delim = ftext[d.pos[1]]
            close = ftext.find(delim, d.pos[1] + 1)
            eol = ftext.find("\n", d.pos[1] + 1)
            if close < 0 or (0 <= eol < close):
                cons0 = seg._cons(fid)  # noqa: SLF001
                vspan = seg._cover_to(fid, t.pos[2])  # noqa: SLF001
                seg._rappend(  # noqa: SLF001
                    seg._gap_surface(fid, cons0, t.pos[1]) + "\\" + name,  # noqa: SLF001
                    seg.vt.slice(vspan.start, vspan.end),
                    vspan,
                )
                cur.rewind(m)
                return True
            end = close + 1
            seg._protect_span(PhType.VERB, fid, t.pos[1], end, src=cur.src)  # noqa: SLF001
            cur.skip_to_byte(fid, end)
            return True
        # 展开组内
        if d.kind == "lbrace":
            # 回退开 '{'（不重复重放 \verb*/\lstinline 前导）交由 read_group 匹配
            cur.rewind(m)
            while (pk := cur.peek(0)) is not None and pk is not d:
                cur.next()
            hit = read_group(cur, brace=True, stop_on_par=True)
            if hit is None:
                cur.rewind(m)
                return False
            assert out_expand is not None  # noqa: S101
            out_expand.append(_tok_surface(t) + _surfs(advance_slice_from(cur, m)))
            return True
        for _ in range(_GRP_SCAN_CAP):
            y = cur.next()
            if y is None or y.kind == "eol_par":
                cur.rewind(m)
                return False
            if (
                y.kind == "space"
                and "\n" in cur.file_texts[y.pos[0]][y.pos[1] : y.pos[2]]
            ):
                cur.rewind(m)
                return False
            if d.kind == "cs":
                if y.kind == "cs":
                    assert out_expand is not None  # noqa: S101
                    out_expand.append(
                        _tok_surface(t) + _surfs(advance_slice_from(cur, m))
                    )
                    return True
            elif y.kind == d.kind and y.text == d.text:
                assert out_expand is not None  # noqa: S101
                out_expand.append(_tok_surface(t) + _surfs(advance_slice_from(cur, m)))
                return True
        cur.rewind(m)
        return False

    def _on_math_stream(self, seg: Segmenter, t: Tok, cur: StreamCursor) -> None:  # noqa: C901, PLR0912, PLR0915
        fid, _a, b = t.pos
        disp = False
        nxt = cur.peek(0)
        if (
            nxt is not None
            and nxt.kind == "mathshift"
            and nxt.pos[0] == fid
            and nxt.pos[1] == b
        ):
            disp = True
            cur.next()
        body: list[Tok] = []
        end_tok: Tok | None = None
        pictex_open = False
        inner = 0
        inner_env = 0
        x: Tok | None = None
        while True:
            x = cur.next()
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
                cur.unread([x])
                break
            if x.kind == "mathshift" and pictex_open:
                body.append(x)
                continue
            if x.kind == "mathshift":
                if not disp:
                    end_tok = x
                    break
                n2 = cur.peek(0)
                if (
                    n2 is not None
                    and n2.kind == "mathshift"
                    and n2.pos[0] == fid
                    and n2.pos[1] == x.pos[2]
                ):
                    cur.next()
                    end_tok = n2
                    break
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
                body.append(x)
                skip_math_textarg(cur, body)
                continue
            body.append(x)
        if end_tok is None:
            vspan = seg._cover_ph(  # noqa: SLF001
                fid, nxt.pos[2] if (disp and nxt is not None) else b, PhType.CMD, gap=t
            )
            seg.state.warnings.append(ScanWarning("unpaired_dollar", vspan.start, "$"))
            if body:
                if x is None and cur.src.eof_pops:
                    seg._flush_run(len(seg.vt))  # noqa: SLF001
                    tail = seg._cover_to(fid, len(seg.file_texts[fid]))  # noqa: SLF001
                    seg._emit(tail.start, tail.end)  # noqa: SLF001
                else:
                    cur.unread(body)
            return
        seg._cover_ph(fid, end_tok.pos[2], PhType.DMATH if disp else PhType.MATH, gap=t)  # noqa: SLF001

    def _on_math_delim_stream(
        self, seg: Segmenter, t: Tok, cur: StreamCursor, closer: str
    ) -> None:
        fid = t.pos[0]
        m = cur.mark()
        while True:
            x = cur.next()
            if x is None or x.kind == "eol_par":
                cur.rewind(m)
                seg._rappend_tok(t)  # noqa: SLF001
                return
            if x.kind == "cs" and x.text == closer:
                pht = PhType.DMATH if closer == "]" else PhType.MATH
                seg._cover_ph(fid, x.pos[2], pht, gap=t)  # noqa: SLF001
                return
            if x.kind == "cs" and x.text in _MATH_TEXTARG:
                skip_math_textarg(cur)

    def _handle_href_stream(self, seg: Segmenter, t: Tok, cur: StreamCursor) -> None:
        fid = t.pos[0]
        m = cur.mark()
        ph_start = -1
        x = _skip_spaces_cursor(cur)
        if x is not None and x.kind == "other" and x.text == "[":
            hit = read_group(cur, brace=False, unmatched_open=cur.unmatched_open)
            if hit is None:
                cur.rewind(m)
                seg._rappend_tok(t)  # noqa: SLF001
                return
            ph_start = hit[0].pos[1]
            x = _skip_spaces_cursor(cur)
        if x is not None and x.kind == "lbrace":
            e = match_brace(seg.file_texts[fid], x.pos[1], verbatim=True)
            if e is not None:
                if ph_start < 0:
                    ph_start = x.pos[1]
                cur.next()
                seg._cover_gap(fid, t.pos[1])  # noqa: SLF001
                vpre = seg._cover_to(fid, ph_start)  # noqa: SLF001
                s_pre = seg.vt.slice(vpre.start, vpre.end)
                seg._rappend(s_pre, s_pre, vpre)  # noqa: SLF001
                seg._cover_ph(fid, e, PhType.HREF)  # noqa: SLF001
                cur.skip_to_byte(fid, e)
                return
        cur.rewind(m)
        seg._rappend_tok(t)  # noqa: SLF001

    def _handle_input_stream(  # noqa: C901, PLR0912, PLR0915 -- input filename forms
        self, seg: Segmenter, t: Tok, cur: StreamCursor, name: str
    ) -> None:

        fid, _a, b = t.pos
        if seg.in_arg:
            mand = 2 if name in IMPORT2_CMDS else 1
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is not None and x.kind in ("letter", "other") and x.text == '"':
                cur.next()
                _, qend = read_quoted_toks(cur, x)
                if qend is None:
                    cur.rewind(m)
                    self._stream_protect_cs(seg, t, cur, PhType.CMD, mand=mand)
                    return
                seg._cover_ph(fid, qend, PhType.CMD, gap=t)  # noqa: SLF001
                return
            if (
                x is not None
                and x.kind in ("letter", "other")
                and all(c in FILENAME_CHARS for c in x.text)
            ):
                cur.next()
                _, end = read_fname_toks(cur, x)
                seg._cover_ph(fid, end, PhType.CMD, gap=t)  # noqa: SLF001
                return
            if x is not None and x.kind == "lbrace":
                hit = read_group(cur, brace=True, unmatched_open=cur.unmatched_open)
                if hit is not None and any(tk.kind == "cs" for tk in hit[1]):
                    seg.state.input_dyn += 1
                cur.rewind(m)
                self._stream_protect_cs(seg, t, cur, PhType.CMD, mand=mand)
                return
            if x is not None and x.kind == "cs":
                seg.state.input_dyn += 1
            cur.rewind(m)
            self._stream_protect_cs(seg, t, cur, PhType.CMD, mand=mand)
            return
        end = b
        fname = ""
        m = cur.mark()
        x = _skip_spaces_cursor(cur)
        if x is not None and x.kind == "lbrace":
            hit = read_group(cur, brace=True, unmatched_open=cur.unmatched_open)
            if hit is not None:
                op_t, _inner, cl_t = hit
                end = cl_t.pos[2]
                if name in IMPORT2_CMDS:
                    if "\\" in seg.file_texts[fid][op_t.pos[2] : cl_t.pos[1]]:
                        seg.state.input_dyn += 1
                    m2 = cur.mark()
                    y = _skip_ws_nl_cursor(cur)
                    if y is not None and y.kind == "lbrace":
                        hit2 = read_group(
                            cur, brace=True, unmatched_open=cur.unmatched_open
                        )
                        if hit2 is not None:
                            fname = seg.file_texts[fid][
                                hit2[0].pos[2] : hit2[2].pos[1]
                            ].strip()
                            end = hit2[2].pos[2]
                        else:
                            cur.rewind(m2)
                    else:
                        cur.rewind(m2)
                else:
                    fname = seg.file_texts[fid][op_t.pos[2] : cl_t.pos[1]].strip()
            else:
                cur.rewind(m)
        elif x is not None and x.kind in ("letter", "other") and x.text == '"':
            cur.next()
            ftoks, _ = read_quoted_toks(cur, x)
            fname = "".join(t2.text for t2 in ftoks)
            end = ftoks[-1].pos[2]
        elif (
            x is not None
            and x.kind in ("letter", "other")
            and all(c in FILENAME_CHARS for c in x.text)
        ):
            cur.next()
            ftoks, end = read_fname_toks(cur, x)
            fname = "".join(t2.text for t2 in ftoks)
        elif x is not None and x.kind == "cs":
            cur.next()
            seg.state.input_dyn += 1
            end = x.pos[2]
        else:
            cur.rewind(m)
        vspan = seg._cover_to(fid, end)  # noqa: SLF001
        seg._flush_run(vspan.start)  # noqa: SLF001
        seg._emit(vspan.start, vspan.end)  # noqa: SLF001
        if fname and "\\" in fname:
            seg.state.input_dyn += 1
        elif fname:
            seg.state.inputs.append((vspan.start, strip_fname_quotes(fname)))

    def _handle_protect_block_stream(
        self, seg: Segmenter, t: Tok, cur: StreamCursor
    ) -> None:
        fid, _a, b = t.pos
        if t.text in _PROSE_BLOCK_NAMES and seg._mine_prose_block(t, cur, fid, b):  # noqa: SLF001
            return
        end = b
        m = cur.mark()
        x = _skip_spaces_cursor(cur)
        if x is not None and x.kind == "other" and x.text == "[":
            hit = read_group(cur, brace=False, unmatched_open=cur.unmatched_open)
            if hit is not None:
                x = _skip_spaces_cursor(cur)
            else:
                cur.rewind(m)
                x = None
        if x is not None and x.kind == "lbrace":
            hit = read_group(cur, brace=True, unmatched_open=cur.unmatched_open)
            if hit is not None:
                end = hit[2].pos[2]
            else:
                cur.rewind(m)
        else:
            cur.rewind(m)
        if end > b:
            end = _keyval_tail_end(cur, end)
        seg._cover_gap(fid, t.pos[1])  # noqa: SLF001
        vspan, body = seg._cover_text(fid, end)  # noqa: SLF001
        if seg.in_arg:
            seg._rappend_ph(seg._ph(PhType.AUTHOR, body), vspan)  # noqa: SLF001
            return
        seg._flush_run(vspan.start)  # noqa: SLF001
        seg._emit_ph(PhType.AUTHOR, vspan.start, vspan.end, body)  # noqa: SLF001

    def _handle_boundary_stream(
        self, seg: Segmenter, t: Tok, cur: StreamCursor, name: str
    ) -> None:
        fid, _a, b = t.pos
        kind = DIMEN_TAIL_KIND.get(name)
        tail_end = scan_tex_tail_cursor(cur, fid, b, kind) if kind is not None else None
        spec = BOUNDARY_TAIL.get(name)
        if seg.in_arg:
            if tail_end is not None:
                seg._cover_ph(fid, tail_end, PhType.CMD, gap=t)  # noqa: SLF001
            elif spec is not None:
                m = cur.mark()
                res = read_args(
                    cur,
                    spec,
                    strict=False,
                    fid=fid,
                    pos0=b,
                    unmatched_open=cur.unmatched_open,
                )
                if any(a.present and a.fe > a.fs for a in res.args):
                    seg._cover_ph(fid, res.end, PhType.CMD, gap=t)  # noqa: SLF001
                else:
                    cur.rewind(m)
                    self._stream_protect_cs(seg, t, cur, PhType.CMD, mand=0)
            else:
                self._stream_protect_cs(seg, t, cur, PhType.CMD, mand=0)
            return
        end = b
        if tail_end is not None:
            end = tail_end
        elif spec is not None:
            m = cur.mark()
            res = read_args(
                cur,
                spec,
                strict=False,
                fid=fid,
                pos0=b,
                unmatched_open=cur.unmatched_open,
            )
            if any(a.present and a.fe > a.fs for a in res.args):
                end = res.end
            else:
                cur.rewind(m)
        vspan = seg._cover_to(fid, end)  # noqa: SLF001
        seg._flush_run(vspan.start)  # noqa: SLF001
        seg._emit(vspan.start, vspan.end)  # noqa: SLF001
        if name == "item":
            seg.force_chunk = True

    def _handle_cond_stream(
        self,
        seg: Segmenter,
        t: Tok,
        cur: StreamCursor,
        name: str,
        m_entry: object | None,
    ) -> None:
        if isinstance(m_entry, MacroDef):
            mand = sum(1 for p in m_entry.spec if p.kind is ParamKind.MAND)
            self._stream_protect_cs(
                seg, t, cur, PhType.COND if seg.in_arg else PhType.CMD, mand=mand
            )
            return
        fid, _a, b = t.pos
        end = b
        if name.startswith("if"):
            nxt = cur.peek(0)
            if nxt is not None and nxt.gen == 0 and nxt.pos[0] == fid:
                end = nxt.pos[1]
            cond_end = _scan_cond_operands(cur, name, fid=fid)
            if cond_end is not None:
                end = max(end, cond_end)
        for _ in range(_COND_GROUP_ARGS.get(name, 0)):
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is None or x.kind != "lbrace" or x.gen != 0 or x.pos[0] != fid:
                cur.rewind(m)
                break
            hit = read_group(
                cur, brace=True, fid=fid, unmatched_open=cur.unmatched_open
            )
            if hit is None or hit[2].gen != 0 or hit[2].pos[0] != fid:
                cur.rewind(m)
                break
            end = hit[2].pos[2]
        if seg.in_arg:
            seg._cover_ph(fid, end, PhType.COND, gap=t)  # noqa: SLF001
            return
        seg._flush_run(len(seg.vt))  # noqa: SLF001
        vspan = seg._cover_to(fid, end)  # noqa: SLF001
        seg._emit(vspan.start, vspan.end)  # noqa: SLF001

    def _handle_accent_stream(self, seg: Segmenter, t: Tok, cur: StreamCursor) -> None:
        fid = t.pos[0]
        m = cur.mark()
        end = -1
        hit_eof = False
        x = _skip_spaces_cursor(cur)
        if x is not None and (x.gen > 0 or x.pos[0] != fid):
            x = None
        if x is None or x.kind == "lbrace":
            if x is not None:
                hit = read_group(
                    cur, brace=True, fid=fid, unmatched_open=cur.unmatched_open
                )
                if hit is not None:
                    end = hit[2].pos[2]
            if end < 0 and cur.peek(0) is None:
                hit_eof = True
        elif x.kind in ("letter", "other") or (x.kind == "cs" and len(x.text) == 1):
            cur.next()
            end = x.pos[2]
        if end < 0:
            if hit_eof and cur.src.eof_pops:
                seg._rappend_tok(t)  # noqa: SLF001
                seg._flush_run(len(seg.vt))  # noqa: SLF001
                tail = seg._cover_to(fid, len(seg.file_texts[fid]))  # noqa: SLF001
                seg._emit(tail.start, tail.end)  # noqa: SLF001
                return
            cur.rewind(m)
            seg._rappend_tok(t)  # noqa: SLF001
            return
        seg._cover_ph(fid, end, PhType.CMD, gap=t)  # noqa: SLF001

    def _handle_opaque_stream(
        self, seg: Segmenter, t: Tok, cur: StreamCursor, m_entry: object
    ) -> None:
        fid, _a, b = t.pos
        gspec = (
            m_entry.spec
            if isinstance(m_entry, MacroDef)
            else getattr(m_entry, "spec", ())
        )
        res = read_args(
            cur,
            gspec,
            strict=False,
            allow_single_token=True,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        end = res.end
        ka = _keyarg_tail(seg, m_entry, cur.src)
        if ka is not None:
            kres = read_args(
                cur,
                _keyarg_spec(ka),
                strict=False,
                allow_single_token=True,
                star_ws=False,
                fid=fid,
                pos0=end,
                unmatched_open=cur.unmatched_open,
            )
            end = max(end, kres.end)
            if not any(x.kind == "lbrace" for a in kres.args for x in a.raw_toks):
                seg.state.warnings.append(
                    ScanWarning("keyarg_unbound", len(seg.vt), f"\\{ka} 尾参缺席")
                )
        prose_args = seg._prose_args_gated(t.text, t, fid, res.args, "opaque")  # noqa: SLF001
        seg._cover_gap(fid, t.pos[1])  # noqa: SLF001
        seg._emit_prose_args(fid, prose_args, PhType.MACRO)  # noqa: SLF001
        end = _keyval_tail_end(cur, end)
        seg._cover_ph(fid, end, PhType.MACRO)  # noqa: SLF001

    def _handle_unknown_stream(  # noqa: C901, PLR0911
        self,
        seg: Segmenter,
        t: Tok,
        cur: StreamCursor,
        name: str = "",
        m_entry: object | None = None,
    ) -> None:
        fid, _a, b = t.pos
        nm = name or t.text
        kind = DIMEN_TAIL_KIND.get(nm)
        tail_end = scan_tex_tail_cursor(
            cur, fid, b, kind if kind is not None else "assign"
        )
        if tail_end is not None:
            seg._cover_ph(fid, tail_end, PhType.CMD, gap=t)  # noqa: SLF001
            return
        if m_entry is not None:
            ka = _keyarg_tail(seg, m_entry, cur.src)
            if ka is not None:
                m_pk = cur.mark()
                x = _skip_spaces_cursor(cur)
                bound = (
                    x is not None
                    and x.gen == 0
                    and x.pos[0] == fid
                    and (
                        x.kind == "lbrace"
                        or (x.kind == "other" and x.text in "[*")
                        or (ka in ("url", "path") and _verb_delim_tok(x))
                    )
                )
                cur.rewind(m_pk)
                typ = _cite_ref_type(ka) or _PROTECT_TYP.get(ka, PhType.CMD)
                if bound:
                    self._stream_protect_cs(
                        seg,
                        t,
                        cur,
                        typ,
                        mand=2 if ka == "inputminted" else 1,
                        verbatim=ka in ("url", "path"),
                    )
                    return
                seg.state.warnings.append(
                    ScanWarning("keyarg_unbound", len(seg.vt), f"\\{nm}→\\{ka} 参缺席")
                )
                seg._cover_ph(fid, b, typ, gap=t)  # noqa: SLF001
                return
        if m_entry is None:
            if nm in FOREACH_NAMES and t.gen == 0:
                fe_end = scan_foreach_tail_cursor(cur, fid, b)
                if fe_end is not None:
                    seg._cover_ph(fid, fe_end, PhType.CMD, gap=t)  # noqa: SLF001
                    return
            e = _tables.REGISTRY.fallback_cmd(nm)
            if e is not None:
                seg._handle_argspec_cs(t, cur, e)  # noqa: SLF001
                return
        m_pr = cur.mark()
        res = read_args(
            cur,
            _PROBE_SPEC,
            strict=False,
            allow_single_token=False,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        if not any(a.present and a.fe > a.fs for a in res.args):
            cur.rewind(m_pr)
            seg._rappend_tok(t)  # noqa: SLF001
            return
        if (
            nm not in _SWALLOW_ARG_NAMES
            and nm not in _DEAD_ARG_NAMES
            and nm not in _DEAD_TAIL_NAMES
            and any(seg._arg_body_shaped(a) for a in res.args if a.present)  # noqa: SLF001
        ):
            seg.state.warnings.append(
                ScanWarning("body_arg_replay", len(seg.vt), f"\\{nm}")
            )
            cur.rewind(m_pr)
            seg._cover_ph(fid, b, PhType.CMD, gap=t)  # noqa: SLF001
            return
        prose_args = seg._prose_args_gated(nm, t, fid, res.args, "probe")  # noqa: SLF001
        seg._cover_gap(fid, t.pos[1])  # noqa: SLF001
        end = _keyval_tail_end(cur, res.end)
        seg._emit_prose_args(fid, prose_args, PhType.CMD)  # noqa: SLF001
        seg._cover_ph(fid, end, PhType.CMD)  # noqa: SLF001

    # ------------------------------------------------- 展开组/桥接游标扫描（共享原语）

    def _expand_cmd_args_span(  # noqa: PLR0913, PLR0917 -- expand-group arg span helper
        self,
        seg: Segmenter,
        t: Tok,
        cur: SliceCursor | BridgeCursor,
        out: list[str],
        depth: int,
        m_entry: object,
        typ: PhType,
        *,
        is_probe: bool = False,
    ) -> None:
        m0 = cur.mark()
        if is_probe:
            spec = _PROBE_SPEC
            allow_single = False
        else:
            spec = (
                m_entry.spec
                if isinstance(m_entry, MacroDef)
                else getattr(m_entry, "spec", ())
            )
            allow_single = True
        res = read_args(
            cur,
            spec,
            strict=False,
            allow_single_token=allow_single,
            stop_on_par=True,
            unmatched_open=cur.unmatched_open,
        )
        m_after_args = cur.mark()
        if not is_probe:
            ka = _keyarg_tail(seg, m_entry)
            if ka is not None:
                kres = read_args(
                    cur,
                    _keyarg_spec(ka),
                    strict=False,
                    allow_single_token=True,
                    star_ws=False,
                    stop_on_par=True,
                    unmatched_open=cur.unmatched_open,
                )
                if not any(x.kind == "lbrace" for a in kres.args for x in a.raw_toks):
                    seg.state.warnings.append(
                        ScanWarning("keyarg_unbound", len(seg.vt), f"\\{ka} 尾参缺席")
                    )
        consumed = advance_slice_from(cur, m0)
        if is_probe and not consumed:
            out.append(_tok_surface(t))
            return
        if not is_probe:
            _keyval_tail_end(cur, 0, allow_bracket=False)
            consumed = advance_slice_from(cur, m0)
        tail_toks = () if is_probe else tuple(advance_slice_from(cur, m_after_args))
        # 检查是否存在散文参，命中则递归 carve（仅在花括号参内）
        full_toks = [t, *consumed]
        prose_hits = self._find_expand_prose_spans(t.text, res.args)
        if prose_hits and depth >= MAX_GEN:
            seg.state.warnings.append(
                ScanWarning("gen_overflow", len(seg.vt), f"grp:{t.text}")
            )
            prose_hits = []
        if not prose_hits:
            out.append(seg._grp_ph(typ, _surfs(full_toks)))  # noqa: SLF001
            return
        self._emit_expand_carved(
            seg, out, t, res.args, prose_hits, depth, tail_toks=tail_toks
        )

    @staticmethod
    def _find_expand_prose_spans(name: str, args: tuple[BoundArg, ...]) -> list[int]:
        hits: list[int] = []
        nth = 0
        for idx, a in enumerate(args):
            if not a.present or a.fe <= a.fs:
                continue
            if (
                a.raw_toks
                and any(x.kind == "lbrace" for x in a.raw_toks[:2])
                and a.toks
                and _prose_arg_hit(name, nth, _surfs(a.toks))
            ):
                hits.append(idx)
            nth += 1
        return hits

    def _emit_expand_carved(  # noqa: PLR0913, PLR0917 -- expand-group prose carving helper
        self,
        seg: Segmenter,
        out: list[str],
        t: Tok,
        args: tuple[BoundArg, ...],
        hit_idxs: list[int],
        depth: int,
        *,
        tail_toks: tuple[Tok, ...] = (),
        allow_bracket: bool = False,
    ) -> None:
        from .dispatch import _ExpandRunner  # noqa: PLC0415
        from .util import _cat_surf  # noqa: PLC0415

        hit_set = set(hit_idxs)
        buf: list[Tok] = [t]
        for idx, a in enumerate(args):
            if not a.present:
                continue
            if idx not in hit_set:
                buf.extend(a.raw_toks)
                continue
            # 前置空白与开定界符留在 CMD 壳内，inner 递归扫描
            open_pos = next(
                (
                    j
                    for j, x in enumerate(a.raw_toks)
                    if x.kind == "lbrace"
                    or (allow_bracket and x.kind == "other" and x.text == "[")
                ),
                -1,
            )
            if open_pos < 0:
                buf.extend(a.raw_toks)
                continue
            sub_segs = _ExpandRunner(seg).run(
                SliceCursor(list(a.toks), seg.file_texts), depth=depth + 1
            )
            if sub_segs is None:
                buf.extend(a.raw_toks)
                continue
            buf.extend(a.raw_toks[: open_pos + 1])
            _cat_surf(out, seg._grp_ph(PhType.CMD, _surfs(buf)))  # noqa: SLF001
            _cat_surf(out, "\n\n".join(sub_segs))
            buf = [a.raw_toks[-1]]
        if tail_toks:
            buf.extend(tail_toks)
        if buf:
            _cat_surf(out, seg._grp_ph(PhType.CMD, _surfs(buf)))  # noqa: SLF001
