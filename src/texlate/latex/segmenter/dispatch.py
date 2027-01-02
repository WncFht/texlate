r"""``latex/segmenter/dispatch``: 主流分派 ``_Dispatch`` 与展开组扫描器 ``_ExpandRunner``。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import texlate.latex.tables as _tables
from texlate.core.texscan import DEAD_ENVS, DOCCLASS_NAMES, dead_end_anchored
from texlate.latex.argspec import ArgSpecIR, ParamKind, compile_xparse
from texlate.latex.cursor import (
    BridgeCursor,
    SliceCursor,
    StreamCursor,
    read_args,
    read_group,
)
from texlate.latex.gullet import IfSetter
from texlate.latex.model import PhType, ScanWarning, SiteFlags, env_opt_is_format
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import (
    BOUNDARY_NAMES,
    BOUNDARY_TAIL,
    BOX_TAIL_NAMES,
    CHUNK_ARG_NAMES,
    CHUNK_ARG_SPEC,
    COND_RX,
    DIMEN_TAIL_KIND,
    FILENAME_CHARS,
    IMPORT2_CMDS,
    INPUT_SCAN_CMDS,
    MAX_GEN,
    PAIR_BLOCK_ALL,
    PAIR_BLOCK_CMDS,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    REGISTRY,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
    CmdFlags,
    looks_like_colspec,
)

from .cursor_ops import advance_slice_from, read_env_tag_cursor, skip_math_textarg
from .prose_mine import _DEFAULT_CHUNK_SPEC, _keyval_tail_end
from .scanners import (
    _cite_ref_mand,
    _handle_protect_cs,
    _scan_cond_operands,
    _Scanners,
    _skip_spaces_cursor,
)
from .tail_scan import (
    FOREACH_NAMES,
    is_bsbs_opt_content,
    scan_bsbs_opt,
    scan_foreach_tail_cursor,
    scan_tex_tail_cursor,
    scan_tikz_tail_cursor,
)
from .util import (
    _COND_GROUP_ARGS,
    _ENV_CS,
    _GRP_FLOW_TAGS,
    _GRP_SCAN_CAP,
    _MATH_CLOSE_CS,
    _MATH_OPEN_CS,
    _MATH_TEXTARG,
    _PROTECT_TYP,
    _VERB_LIKE,
    _accent_cs,
    _cat_surf,
    _cite_ref_type,
    _env_mand_count,
    _env_ph_type,
    _hyperref_brace_split,
    _inline_lit_cs,
    _surfs,
    _tok_surface,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import MacroDef
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter import Segmenter
    from texlate.latex.segmenter.tok import TokenSource
    from texlate.latex.tables import EnvEntry

_FRONT_ARG_NAMES = frozenset({"title", "author", "abstract", "abst"})
_STAR_SPEC = compile_xparse("s")
_HYPERREF_BRACE_SPEC = compile_xparse("mmmm")


def _build_cs_site_flags() -> dict[str, SiteFlags]:
    out: dict[str, SiteFlags] = {}
    for flag, site in (
        (CmdFlags.SOUL, SiteFlags.IN_SOUL_CS),
        (CmdFlags.NONTEXT_MARK, SiteFlags.IN_NONTEXT_CS),
        (CmdFlags.MOVING_CTX, SiteFlags.IN_MOVING_CTX),
    ):
        for name in REGISTRY.cmds_with(flag):
            key = name.rstrip("*").lower()
            out[key] = out.get(key, SiteFlags.NONE) | site
    return out


_CS_SITE_FLAG: dict[str, SiteFlags] = _build_cs_site_flags()


class _Dispatch(_Scanners):
    """主流分派循环与导言区处理（供 ``Segmenter`` 组合）。"""

    def scan(  # noqa: C901, PLR0912, PLR0915 -- preamble/consumed/group/dispatch loop
        self: Segmenter, src: TokenSource, files: list[str], doc_begin: int = -1
    ) -> None:
        r"""消费 ``src`` 至耗尽；``doc_begin >= 0`` 时以字面模式走完导言区。"""
        self.file_texts = files
        self._doc_begin = doc_begin
        self._preamble = doc_begin >= 0 and not self.in_arg
        v0 = len(self.vt)
        cur = StreamCursor(src, files)
        gullet_inputs = src.live_inputs()
        live_srcs = (
            {id(m): m for m in gullet_inputs} if gullet_inputs is not None else None
        )
        stack_ck = (src.pop_seq, src.push_seq)
        while not self._stop:
            t = cur.next_expanded()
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
                cur_live = {id(m): m for m in gullet_inputs}
                endinput = (
                    t.pos[0]
                    if t is not None
                    and t.kind == "consumed"
                    and t.text.partition(":")[0] == "endinput"
                    else -1
                )
                for k, m in reversed(list(live_srcs.items())):
                    fid = m.file_id
                    if k in cur_live or fid < 0 or fid == endinput:
                        continue
                    if any(
                        t2.pos[0] == fid for mm in gullet_inputs for t2 in mm.tokbuf
                    ):
                        continue
                    vspan = self._cover_to(fid, len(files[fid]))
                    if vspan.end > vspan.start and not self._preamble:
                        self._rappend("", self.vt.slice(vspan.start, vspan.end), vspan)
                live_srcs = cur_live
            if t is None:
                break
            if self._preamble:
                if self._doc_begin >= 0 and self._cons(0) > self._doc_begin:
                    self._emit(
                        self.pieces[-1].span.end if self.pieces else 0,
                        len(self.vt),
                    )
                    self._preamble = False
                    self._doc_opened = True
                else:
                    self._preamble_tok(t, cur)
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
            if o is not None and t.pos[0] == o[0] and t.pos[1] >= o[2]:
                # 退回首枚 gen==0 触发 token 交由 BridgeCursor 按需跨界尾吸，随后交 next_expanded 重分派
                cur.unread([t])
                self._close_group(cur)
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
                self._preamble = True
                self._preamble_tok(t, cur)
                continue
            self._dispatch(t, cur)
            cur.commit(0)
        self._close_group()
        cur.sync()
        if files and not self.in_arg and not self.mined:
            self._cover_to(0, len(files[0]))
        self._flush_run(len(self.vt))
        tail_from = self.pieces[-1].span.end if self.pieces else v0
        if tail_from < len(self.vt):
            self._emit(max(tail_from, v0), len(self.vt))

    def _preamble_tok(self: Segmenter, t: Tok, cur: StreamCursor) -> None:
        fid, a, b = t.pos
        if t.kind == "consumed":
            if self._note_input(t):
                self._cover_to(fid, a)
                self._cons_bump(fid, b)
            else:
                self._cover_to(fid, b)
            return
        if self._preamble_doc_end(t, cur, fid, b):
            return
        if (
            t.kind == "cs"
            and t.gen == 0
            and t.text in _FRONT_ARG_NAMES
            and (
                t.text in self.state.front_matter
                or (t.text == "abst" and "abstract" in self.state.front_matter)
            )
            and self._preamble_chunk_arg(t, cur, t.text)
        ):
            return
        if t.gen > 0:
            if t.origin is not None:
                self._cover_to(t.origin[0], t.origin[2])
            return
        if t.kind == "lbrace":
            cur.scope_push()
        elif t.kind == "rbrace":
            cur.scope_pop()
        self._cover_to(fid, b)

    def _preamble_doc_end(
        self: Segmenter, t: Tok, cur: StreamCursor, fid: int, b: int
    ) -> bool:
        if t.kind != "cs" or t.gen != 0:
            return False
        end = -1
        if t.text == "begin":
            m = cur.mark()
            hit = read_env_tag_cursor(cur)
            if hit is not None and hit[0] == "document":
                end = hit[1].pos[2]
            elif (
                hit is not None
                and hit[0] == "abstract"
                and hit[0] in self.state.front_matter
            ):
                cur.rewind(m)
                self._preamble_lit_flush()
                self._handle_env_begin(t, cur)
                self._preamble = False
                return True
            else:
                cur.rewind(m)
                self._cover_to(fid, b)
                return True
        else:
            m_entry = self._resolve_macro(cur.src, t.text)
            if (
                getattr(m_entry, "kind", "") == "env_begin"
                and getattr(m_entry, "target_env", "").rstrip("*") == "document"
            ):
                end = b
        if end < 0:
            return False
        self._cover_to(fid, end)
        if self._doc_vpos < 0:
            self._doc_vpos = len(self.vt)
        start = self.pieces[-1].span.end if self.pieces else 0
        self._emit(start, len(self.vt))
        self._preamble = False
        self._doc_opened = True
        return True

    def _note_input(self: Segmenter, t: Tok) -> bool:
        tag, _, name = t.text.partition(":")
        if tag != "input":
            return False
        self.state.inputs.append((len(self.vt), name))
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

    def _text_run_end(self: Segmenter, t: Tok, cur: StreamCursor) -> int | None:
        return cur.text_run_end(t)

    def _dispatch(self: Segmenter, t: Tok, cur: StreamCursor) -> None:  # noqa: C901, PLR0911, PLR0912, PLR0915
        fid, _a, b = t.pos
        if t.kind in ("letter", "other", "param", "active") and t.gen == 0:
            if t.kind == "other" and t.text == "&":
                self._align_pre = False
            if self._in_env_args:
                if t.kind == "other" and t.text == "[":
                    self._env_arg_depth += 1
                elif t.kind == "other" and t.text == "]" and self._env_arg_depth > 0:
                    self._env_arg_depth -= 1
                elif self._env_arg_depth == 0 and not (
                    t.kind == "other" and t.text == "*"
                ):
                    self._in_env_args = False
            if self._pending_cs_flag:
                if t.kind == "other" and t.text == "[":
                    self._pending_opt_depth += 1
                elif (
                    t.kind == "other" and t.text == "]" and self._pending_opt_depth > 0
                ):
                    self._pending_opt_depth -= 1
                elif self._pending_opt_depth == 0 and not (
                    t.kind == "other" and t.text == "*"
                ):
                    self._pending_cs_flag = SiteFlags.NONE
            end = self._text_run_end(t, cur)
            if end is not None:
                self._rappend_text_run(fid, t.pos[1], end)
                return
        if t.kind == "cs":
            name = t.text
            if self._in_env_args and self._env_arg_depth == 0:
                self._in_env_args = False
            self._pending_cs_flag = SiteFlags.NONE
            self._pending_opt_depth = 0
            if name in _VERB_LIKE:
                if not self._scan_verb(self, t, cur):
                    self._rappend_tok(t)
                return
            if name == "begin":
                self._handle_env_begin(t, cur)
                return
            if name == "end":
                self._handle_env_end(t, cur)
                return
            fam = _cite_ref_type(name)
            if fam is not None:
                self._stream_protect_cs(self, t, cur, fam, mand=_cite_ref_mand(name))
                return
            if name in PROTECT_NAMES:
                self._stream_protect_cs(
                    self,
                    t,
                    cur,
                    _PROTECT_TYP.get(name, PhType.CMD),
                    mand=2 if name == "inputminted" else 1,
                    verbatim=name in ("url", "path"),
                )
                return
            if name == "href":
                self._handle_href_stream(self, t, cur)
                return
            if name in INPUT_SCAN_CMDS:
                self._handle_input_stream(self, t, cur, name)
                return
            if name in CHUNK_ARG_NAMES:
                self._handle_chunk_arg(t, cur, name)
                return
            if name in PROTECT_BLOCK_NAMES:
                self._handle_protect_block_stream(self, t, cur)
                return
            if name in TRANSPARENT_HEAD_SPEC:
                hit = self._try_head_spec(t, cur, fid, b, name)
                if hit is not None:
                    self._cover_ph(fid, hit, PhType.CMD, gap=t)
                    self._pending_cs_flag = _CS_SITE_FLAG.get(
                        name.rstrip("*").lower(), SiteFlags.NONE
                    )
                else:
                    self._rappend_tok(t)
                return
            if name in BOX_TAIL_NAMES:
                end = scan_tex_tail_cursor(cur, fid, b, "boxspec")
                if end is not None:
                    self._cover_ph(fid, end, PhType.CMD, gap=t)
                elif name == "hbox":
                    self._pending_cs_flag = _CS_SITE_FLAG.get(
                        name.rstrip("*").lower(), SiteFlags.NONE
                    )
                    self._rappend_tok(t)
                else:
                    self._handle_unknown_stream(self, t, cur, name)
                return
            if name in TRANSPARENT_NAMES:
                self._pending_cs_flag = _CS_SITE_FLAG.get(
                    name.rstrip("*").lower(), SiteFlags.NONE
                )
                self._rappend_tok(t)
                return
            if name in BOUNDARY_NAMES:
                self._handle_boundary_stream(self, t, cur, name)
                return
            if name == "endinput":
                if self.in_arg:
                    self._stream_protect_cs(self, t, cur, PhType.CMD, mand=0)
                    return
                vspan = self._cover_to(fid, len(self.file_texts[fid]))
                self._flush_run(vspan.start)
                self._emit(vspan.start, vspan.end)
                self._stop = True
                return
            m_entry = self._resolve_macro(cur.src, name)
            if isinstance(m_entry, IfSetter) or COND_RX.match(name):
                self._handle_cond_stream(self, t, cur, name, m_entry)
                return
            if name == "[":
                self._on_math_delim_stream(self, t, cur, "]")
                return
            if name == "(":
                self._on_math_delim_stream(self, t, cur, ")")
                return
            if name in _MATH_CLOSE_CS:
                self._rappend_tok(t)
                return
            if name == "\\":
                self._align_pre = False
                bs_end = scan_bsbs_opt(self.file_texts[fid], b)
                if bs_end is not None and bs_end > b:
                    self._cover_ph(fid, bs_end, PhType.CMD, gap=t)
                    cur.skip_to_byte(fid, bs_end)
                    return
                self._rappend_tok(t)
                return
            if _accent_cs(name):
                self._handle_accent_stream(self, t, cur)
                return
            if _inline_lit_cs(name):
                if name == "$":
                    self._cover_ph(fid, b, PhType.CMD, gap=t)
                    return
                self._rappend_tok(t)
                return
            kind = getattr(m_entry, "kind", "")
            if kind == "env_begin":
                self._handle_env_begin(t, cur, cast("MacroDef | None", m_entry))
                return
            if kind == "env_end":
                self._handle_env_end(t, cur, cast("MacroDef | None", m_entry))
                return
            if kind in ("opaque", "math"):
                self._handle_opaque_stream(self, t, cur, m_entry)
                return
            if name in PAIR_BLOCK_ALL:
                self._handle_pair_block(t, cur, name, m_entry)
                return
            self._handle_unknown_stream(self, t, cur, name, m_entry)
            return
        if t.kind == "mathshift":
            self._reset_pending_flags()
            self._on_math_stream(self, t, cur)
            return
        if t.kind == "eol_par":
            self._reset_pending_flags()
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
            cur.scope_push()
            if self._in_env_args:
                self._env_arg_depth += 1
            self._cs_flags_stack.append(self._cs_flags_cur)
            self._cs_flags_cur |= self._pending_cs_flag
            self._pending_cs_flag = SiteFlags.NONE
            self._pending_opt_depth = 0
            self._run_brace += 1
            self._rappend_tok(t)
            return
        if t.kind == "rbrace":
            self._align_pre = False
            self._pending_cs_flag = SiteFlags.NONE
            self._pending_opt_depth = 0
            if self._run_brace > 0:
                self._run_brace -= 1
                self._rappend_tok(t)
            elif not any(it.surface.strip() for it in self._run):
                self._cover_gap(fid, t.pos[1])
                vspan = self._cover_to(fid, b)
                self._flush_run(vspan.start)
                self._emit(vspan.start, vspan.end)
            else:
                self._rappend_tok(t)
            if self._cs_flags_stack:
                self._cs_flags_cur = self._cs_flags_stack.pop()
            if self._in_env_args and self._env_arg_depth > 0:
                self._env_arg_depth -= 1
            cur.scope_pop()
            return
        self._rappend_tok(t)

    def _reset_pending_flags(self: Segmenter) -> None:
        self._pending_cs_flag = SiteFlags.NONE
        self._pending_opt_depth = 0
        if self._in_env_args and self._env_arg_depth == 0:
            self._in_env_args = False

    def _try_head_spec(
        self: Segmenter, t: Tok, cur: StreamCursor, fid: int, b: int, name: str
    ) -> int | None:
        del t
        m = cur.mark()
        res = read_args(
            cur,
            TRANSPARENT_HEAD_SPEC[name],
            strict=False,
            allow_single_token=False,
            fid=fid,
            pos0=b,
            unmatched_open=cur.unmatched_open,
        )
        if any(a.present and a.fe > a.fs for a in res.args):
            return res.end
        cur.rewind(m)
        return None


class _ExpandRunner(_Scanners):
    """展开组/桥接游标单遍扫描器（复用 ``scanners``、``tail_scan`` 与 ``read_args``）。"""

    def __init__(self, seg: Segmenter) -> None:
        self.seg = seg

    def _head_more(self, cur: SliceCursor | BridgeCursor) -> bool:
        return cur.head_has_more() if isinstance(cur, BridgeCursor) else cur.has_more()

    def _ph(self, typ: PhType, body: str) -> str:
        return self.seg._grp_ph(typ, body)  # noqa: SLF001

    def _warn_if_keyarg_unbound(
        self, cur: SliceCursor | BridgeCursor, name: str, got: list[Tok]
    ) -> None:
        if (
            isinstance(cur, BridgeCursor)
            and not self._head_more(cur)
            and not any(x.kind == "lbrace" for x in got)
        ):
            self.seg.state.warnings.append(
                ScanWarning("keyarg_unbound", len(self.seg.vt), f"\\{name} 尾参缺席")
            )

    def _env_macro(self, t: Tok) -> tuple[str, str] | None:
        m = self.seg.state.macros.resolve(self.seg.state.macros.lookup(t.text))
        kind = getattr(m, "kind", "")
        if kind in ("env_begin", "env_end"):
            return kind, getattr(m, "target_env", "")
        return None

    def _find_env_end_head(  # noqa: C901, PLR0912 -- head-bounded env end match
        self, cur: SliceCursor | BridgeCursor, env: str
    ) -> list[Tok] | None:
        m0 = cur.mark()
        target = env.rstrip("*")
        dead = env in DEAD_ENVS
        depth = 1
        steps = 0
        while self._head_more(cur) and steps < _GRP_SCAN_CAP:
            steps += 1
            x = cur.next()
            if x is None:
                break
            if x.kind == "cs" and x.text in ("begin", "end"):
                hit = read_env_tag_cursor(cur)
                if hit is not None:
                    n2, cl_t = hit
                    if dead:
                        if (
                            x.text == "end"
                            and n2 == env
                            and x.pos[0] == cl_t.pos[0]
                            and dead_end_anchored(
                                cur.file_texts[x.pos[0]], env, x.pos[1], cl_t.pos[2]
                            )
                        ):
                            return advance_slice_from(cur, m0)
                        continue
                    if n2.rstrip("*") == target:
                        depth += 1 if x.text == "begin" else -1
                        if depth == 0:
                            return advance_slice_from(cur, m0)
                    continue
            elif x.kind == "cs" and not dead:
                if x.text == "end" + target:
                    depth -= 1
                    if depth == 0:
                        return advance_slice_from(cur, m0)
                    continue
                em = self._env_macro(x)
                if em is not None and em[1].rstrip("*") == target:
                    depth += 1 if em[0] == "env_begin" else -1
                    if depth == 0:
                        return advance_slice_from(cur, m0)
        cur.rewind(m0)
        return None

    def _find_math_end_head(
        self, cur: SliceCursor | BridgeCursor, *, dbl: bool
    ) -> list[Tok] | None:
        m0 = cur.mark()
        if dbl:
            cur.next()
        steps = 0
        while self._head_more(cur) and steps < _GRP_SCAN_CAP:
            steps += 1
            x = cur.next()
            if x is None:
                break
            if x.kind == "mathshift":
                if dbl:
                    if (
                        self._head_more(cur)
                        and (n2 := cur.peek(0)) is not None
                        and n2.kind == "mathshift"
                    ):
                        cur.next()
                        return advance_slice_from(cur, m0)
                    continue
                return advance_slice_from(cur, m0)
            if x.kind == "cs" and x.text in _MATH_TEXTARG:
                skip_math_textarg(cur)
        cur.rewind(m0)
        return None

    def _find_delim_end_head(
        self, cur: SliceCursor | BridgeCursor, want: str
    ) -> list[Tok] | None:
        m0 = cur.mark()
        steps = 0
        while self._head_more(cur) and steps < _GRP_SCAN_CAP:
            steps += 1
            x = cur.next()
            if x is None:
                break
            if x.kind == "cs" and x.text == want:
                return advance_slice_from(cur, m0)
            if x.kind == "cs" and x.text in _MATH_TEXTARG:
                skip_math_textarg(cur)
        cur.rewind(m0)
        return None

    def _find_pair_end_head(
        self, cur: SliceCursor | BridgeCursor, open_: str, close: str
    ) -> list[Tok] | None:
        m0 = cur.mark()
        steps = 0
        while self._head_more(cur) and steps < _GRP_SCAN_CAP:
            steps += 1
            x = cur.next()
            if x is None:
                break
            if x.kind == "cs" and x.text == close:
                return advance_slice_from(cur, m0)
            if x.kind == "cs" and x.text == "end":
                hit = read_env_tag_cursor(cur)
                if hit is not None and hit[0] == open_:
                    return advance_slice_from(cur, m0)
        cur.rewind(m0)
        return None

    def _env_args_consume(
        self,
        cur: SliceCursor | BridgeCursor,
        env: str,
        reg: object | None,
        ae: EnvEntry | None,
    ) -> None:
        if ae is not None and ae.spec:
            self._env_spec_consume(cur, env, ae)
            return
        for _ in range(3):
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is not None and x.kind == "other" and x.text == "[":
                hit = read_group(
                    cur,
                    brace=False,
                    stop_on_par=True,
                    unmatched_open=cur.unmatched_open,
                )
                if hit is not None and env_opt_is_format(env, _surfs(hit[1])):
                    continue
            cur.rewind(m)
            break
        mand = _env_mand_count(env, reg)
        for _ in range(mand):
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if (
                x is not None
                and x.kind == "lbrace"
                and read_group(
                    cur, brace=True, stop_on_par=True, unmatched_open=cur.unmatched_open
                )
                is not None
            ):
                continue
            cur.rewind(m)
            break
        if mand == 0:
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is not None and x.kind == "lbrace":
                hit = read_group(
                    cur, brace=True, stop_on_par=True, unmatched_open=cur.unmatched_open
                )
                if hit is not None and looks_like_colspec(_surfs(hit[1])):
                    return
            cur.rewind(m)

    @staticmethod
    def _env_spec_consume(
        cur: SliceCursor | BridgeCursor, env: str, ae: EnvEntry
    ) -> None:
        m = cur.mark()
        res = read_args(
            cur,
            ae.spec,
            strict=False,
            allow_single_token=True,
            stop_on_par=True,
            unmatched_open=cur.unmatched_open,
        )
        for k, a in enumerate(res.args):
            if not a.present or a.fe <= a.fs:
                continue
            p = ae.spec[k]
            if p.kind in (ParamKind.OPT, ParamKind.DELIM_OPT):
                if p.role.value == "text" or (
                    p.role.value != "key"
                    and p.delim != "<>"
                    and not env_opt_is_format(env, _surfs(a.toks))
                ):
                    cur.rewind(m)
                    read_args(
                        cur,
                        ArgSpecIR(ae.spec.params[:k]),
                        strict=False,
                        allow_single_token=True,
                        stop_on_par=True,
                        unmatched_open=cur.unmatched_open,
                    )
                    return
            elif p.role.value in ("text", "opt-text"):
                cur.rewind(m)
                read_args(
                    cur,
                    ArgSpecIR(ae.spec.params[:k]),
                    strict=False,
                    allow_single_token=True,
                    stop_on_par=True,
                    unmatched_open=cur.unmatched_open,
                )
                return

    def _consume_bsbs_opt(self, cur: SliceCursor | BridgeCursor) -> list[Tok] | None:
        m = cur.mark()
        x = cur.peek(0)
        if x is not None and x.kind == "other" and x.text == "*":
            cur.next()
        nxt = _skip_spaces_cursor(cur)
        if nxt is not None and nxt.kind == "other" and nxt.text == "[":
            hit = read_group(
                cur, brace=False, stop_on_par=True, unmatched_open=cur.unmatched_open
            )
            if hit is not None and is_bsbs_opt_content(_surfs(hit[1])):
                return advance_slice_from(cur, m)
        cur.rewind(m)
        return None

    def run(  # noqa: C901, PLR0912, PLR0915 -- unified expand-group dispatch
        self, cur: SliceCursor | BridgeCursor, depth: int = 0
    ) -> list[str] | None:
        seg = self.seg
        segs: list[str] = []
        out: list[str] = []
        while self._head_more(cur):
            t = cur.next()
            if t is None:
                break
            if t.kind == "eol_par":
                segs.append("".join(out))
                out = []
                continue
            if t.kind == "mathshift":
                dbl = (
                    self._head_more(cur)
                    and (n1 := cur.peek(0)) is not None
                    and n1.kind == "mathshift"
                )
                rest = self._find_math_end_head(cur, dbl=dbl)
                if rest is None:
                    _cat_surf(out, _tok_surface(t))
                    continue
                _cat_surf(
                    out,
                    self._ph(
                        PhType.DMATH if dbl else PhType.MATH,
                        _surfs([t, *rest]),
                    ),
                )
                continue
            if t.kind != "cs":
                _cat_surf(out, _tok_surface(t))
                continue
            name = t.text
            if name in _VERB_LIKE:
                verb_buf: list[str] = []
                if self._scan_verb(seg, t, cur, verb_buf):
                    _cat_surf(out, self._ph(PhType.VERB, verb_buf[0]))
                    continue
                _cat_surf(out, _tok_surface(t))
                continue
            if name in _ENV_CS:
                m_env = cur.mark()
                hit = read_env_tag_cursor(cur)
                if hit is None:
                    _cat_surf(out, self._ph(PhType.ENVTAG, _tok_surface(t)))
                    continue
                env, _cl = hit
                if name == "begin":
                    reg = seg.state.macros.lookup_env(env)
                    ae = seg._argspec_env(env, reg)  # noqa: SLF001
                    typ = _env_ph_type(env, ae, reg)
                    if typ is not None:
                        body_end = self._find_env_end_head(cur, env)
                        if body_end is None:
                            return None
                        _cat_surf(
                            out,
                            self._ph(typ, _surfs([t, *advance_slice_from(cur, m_env)])),
                        )
                        continue
                    self._env_args_consume(cur, env, reg, ae)
                _cat_surf(
                    out,
                    self._ph(
                        PhType.ENVTAG,
                        _surfs([t, *advance_slice_from(cur, m_env)]),
                    ),
                )
                continue
            if name in _MATH_OPEN_CS:
                rest = self._find_delim_end_head(cur, "]" if name == "[" else ")")
                if rest is not None:
                    _cat_surf(
                        out,
                        self._ph(
                            PhType.DMATH if name == "[" else PhType.MATH,
                            _surfs([t, *rest]),
                        ),
                    )
                    continue
                _cat_surf(out, _tok_surface(t))
                continue
            fam = _cite_ref_type(name)
            if fam is not None:
                m0 = cur.mark()
                _handle_protect_cs(seg, t, cur, fam, mand=_cite_ref_mand(name))
                got_cr = advance_slice_from(cur, m0)
                self._warn_if_keyarg_unbound(cur, name, got_cr)
                _cat_surf(out, self._ph(fam, _surfs([t, *got_cr])))
                continue
            if name in PROTECT_NAMES:
                m0 = cur.mark()
                typ = _PROTECT_TYP.get(name, PhType.CMD)
                _handle_protect_cs(
                    seg,
                    t,
                    cur,
                    typ,
                    mand=2 if name == "inputminted" else 1,
                    verbatim=name in ("url", "path"),
                )
                got_pr = advance_slice_from(cur, m0)
                self._warn_if_keyarg_unbound(cur, name, got_pr)
                _cat_surf(out, self._ph(typ, _surfs([t, *got_pr])))
                continue
            if name == "href":
                m0 = cur.mark()
                x = _skip_spaces_cursor(cur)
                ph_m = cur.mark()
                pre_toks = [t, *advance_slice_from(cur, m0)]
                if x is not None and x.kind == "other" and x.text == "[":
                    if (
                        read_group(
                            cur,
                            brace=False,
                            stop_on_par=True,
                            unmatched_open=cur.unmatched_open,
                        )
                        is None
                    ):
                        cur.rewind(m0)
                        _cat_surf(out, _tok_surface(t))
                        continue
                    x = _skip_spaces_cursor(cur)
                if x is not None and x.kind == "lbrace":
                    hit_h = read_group(
                        cur,
                        brace=True,
                        stop_on_par=True,
                        unmatched_open=cur.unmatched_open,
                    )
                    if hit_h is not None:
                        _cat_surf(out, _surfs(pre_toks))
                        _cat_surf(
                            out,
                            self._ph(
                                PhType.HREF, _surfs(advance_slice_from(cur, ph_m))
                            ),
                        )
                        continue
                cur.rewind(m0)
                _cat_surf(out, _tok_surface(t))
                continue
            if name == "hyperref":
                m0 = cur.mark()
                read_args(cur, _STAR_SPEC, strict=False, star_ws=False)
                m_after_s = cur.mark()
                x = _skip_spaces_cursor(cur)
                if x is not None and x.kind == "lbrace":
                    cur.rewind(m_after_s)
                    res_hr = read_args(
                        cur,
                        _HYPERREF_BRACE_SPEC,
                        strict=False,
                        allow_single_token=False,
                    )
                    n_got = sum(1 for a in res_hr.args if a.present)
                    if n_got:
                        n_key, _ = _hyperref_brace_split(n_got)
                        cur.rewind(m_after_s)
                        read_args(
                            cur,
                            ArgSpecIR(_HYPERREF_BRACE_SPEC.params[:n_key]),
                            strict=False,
                            allow_single_token=False,
                        )
                elif x is not None and x.kind == "other" and x.text == "[":
                    read_group(cur, brace=False, stop_on_par=True)
                _cat_surf(
                    out,
                    self._ph(PhType.CMD, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            if COND_RX.match(name):
                m0 = cur.mark()
                if name.startswith("if"):
                    _scan_cond_operands(cur, name)
                n_grp = _COND_GROUP_ARGS.get(name, 0)
                if n_grp:
                    read_args(
                        cur,
                        compile_xparse("m" * n_grp),
                        strict=False,
                        stop_on_par=True,
                        unmatched_open=cur.unmatched_open,
                    )
                _cat_surf(
                    out,
                    self._ph(PhType.COND, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            if name in INPUT_SCAN_CMDS:
                m0 = cur.mark()
                x = _skip_spaces_cursor(cur)
                if (
                    x is not None
                    and x.kind in ("letter", "other")
                    and all(c in FILENAME_CHARS for c in x.text)
                ):
                    while (
                        (y := cur.peek(0)) is not None
                        and y.kind in ("letter", "other")
                        and all(c in FILENAME_CHARS for c in y.text)
                    ):
                        cur.next()
                elif x is not None and x.kind in ("letter", "other") and x.text == '"':
                    cur.next()
                    closed = False
                    while (y := cur.next()) is not None:
                        if y.kind in ("letter", "other") and y.text == '"':
                            closed = True
                            break
                    if not closed:
                        cur.rewind(m0)
                        mand = 2 if name in IMPORT2_CMDS else 1
                        _handle_protect_cs(seg, t, cur, PhType.CMD, mand=mand)
                elif x is not None and x.kind == "cs":
                    cur.next()
                    seg.state.input_dyn += 1
                else:
                    cur.rewind(m0)
                    mand = 2 if name in IMPORT2_CMDS else 1
                    _handle_protect_cs(seg, t, cur, PhType.CMD, mand=mand)
                    if any(tk.kind == "cs" for tk in advance_slice_from(cur, m0)):
                        seg.state.input_dyn += 1
                _cat_surf(
                    out,
                    self._ph(PhType.CMD, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            if name in CHUNK_ARG_NAMES:
                m0 = cur.mark()
                spec_ir, tidx = CHUNK_ARG_SPEC.get(name, (_DEFAULT_CHUNK_SPEC, 1))
                read_args(cur, _STAR_SPEC, strict=False, star_ws=False)
                read_args(
                    cur,
                    ArgSpecIR(spec_ir.params[:tidx]),
                    strict=False,
                    stop_on_par=True,
                    unmatched_open=cur.unmatched_open,
                )
                m_body = cur.mark()
                nxt = _skip_spaces_cursor(cur)
                if nxt is not None and nxt.kind == "lbrace":
                    hit_b = read_group(
                        cur,
                        brace=True,
                        stop_on_par=True,
                        unmatched_open=cur.unmatched_open,
                    )
                    if hit_b is not None:
                        if not _surfs(hit_b[1]).strip():
                            _cat_surf(out, _surfs([t, *advance_slice_from(cur, m0)]))
                            continue
                        cur.rewind(m_body)
                        _skip_spaces_cursor(cur)
                        _cat_surf(
                            out,
                            self._ph(
                                PhType.CMD,
                                _surfs([t, *advance_slice_from(cur, m0)]),
                            ),
                        )
                        continue
                cur.rewind(m0)
                _cat_surf(out, _tok_surface(t))
                continue
            if name in PROTECT_BLOCK_NAMES:
                m0 = cur.mark()
                x = _skip_spaces_cursor(cur)
                if (
                    x is not None
                    and x.kind == "other"
                    and x.text == "["
                    and read_group(cur, brace=False, stop_on_par=True) is not None
                ):
                    x = _skip_spaces_cursor(cur)
                if (
                    x is not None
                    and x.kind == "lbrace"
                    and read_group(cur, brace=True, stop_on_par=True) is not None
                ):
                    _keyval_tail_end(cur, 0, allow_bracket=False)
                _cat_surf(
                    out,
                    self._ph(PhType.AUTHOR, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            if name in BOUNDARY_NAMES:
                m0 = cur.mark()
                kind = DIMEN_TAIL_KIND.get(name)
                spec_b = BOUNDARY_TAIL.get(name)
                if kind is not None:
                    scan_tex_tail_cursor(cur, t.pos[0], t.pos[2], kind)
                elif spec_b is not None:
                    read_args(
                        cur,
                        spec_b,
                        strict=False,
                        stop_on_par=True,
                        unmatched_open=cur.unmatched_open,
                    )
                _cat_surf(
                    out,
                    self._ph(PhType.CMD, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            if name == "\\":
                got_bs = self._consume_bsbs_opt(cur)
                if got_bs is not None:
                    _cat_surf(out, self._ph(PhType.CMD, _surfs([t, *got_bs])))
                    continue
                _cat_surf(out, _tok_surface(t))
                continue
            if name in TRANSPARENT_HEAD_SPEC:
                m0 = cur.mark()
                res_th = read_args(
                    cur,
                    TRANSPARENT_HEAD_SPEC[name],
                    strict=False,
                    allow_single_token=False,
                    stop_on_par=True,
                    unmatched_open=cur.unmatched_open,
                )
                got_th = advance_slice_from(cur, m0)
                if got_th and any(a.present for a in res_th.args):
                    _cat_surf(out, self._ph(PhType.CMD, _surfs([t, *got_th])))
                    continue
                cur.rewind(m0)
                _cat_surf(out, _tok_surface(t))
                continue
            if name in BOX_TAIL_NAMES:
                m_bx = cur.mark()
                if scan_tex_tail_cursor(cur, t.pos[0], t.pos[2], "boxspec") is not None:
                    _cat_surf(
                        out,
                        self._ph(
                            PhType.CMD, _surfs([t, *advance_slice_from(cur, m_bx)])
                        ),
                    )
                    continue
                if name == "hbox":
                    _cat_surf(out, _tok_surface(t))
                    continue
            if name in TRANSPARENT_NAMES:
                _cat_surf(out, _tok_surface(t))
                continue
            if _accent_cs(name):
                m0 = cur.mark()
                x = _skip_spaces_cursor(cur)
                ok_a = False
                if x is not None and x.kind == "lbrace":
                    ok_a = read_group(cur, brace=True, stop_on_par=True) is not None
                elif x is not None and (
                    x.kind in ("letter", "other")
                    or (x.kind == "cs" and len(x.text) == 1)
                ):
                    cur.next()
                    ok_a = True
                if ok_a:
                    _cat_surf(
                        out,
                        self._ph(PhType.CMD, _surfs([t, *advance_slice_from(cur, m0)])),
                    )
                    continue
                cur.rewind(m0)
                _cat_surf(out, _tok_surface(t))
                continue
            if _inline_lit_cs(name):
                if name == "$":
                    _cat_surf(out, self._ph(PhType.CMD, _tok_surface(t)))
                else:
                    _cat_surf(out, _tok_surface(t))
                continue
            m2 = seg.state.macros.resolve(seg.state.macros.lookup(name))
            m2_kind = getattr(m2, "kind", "")
            if m2_kind in ("env_begin", "env_end"):
                eenv = getattr(m2, "target_env", "")
                m0 = cur.mark()
                reg2 = seg.state.macros.lookup_env(eenv)
                ae2 = seg._argspec_env(eenv, reg2) if m2_kind == "env_begin" else None  # noqa: SLF001
                typ = _env_ph_type(eenv, ae2, reg2) if m2_kind == "env_begin" else None
                if typ is not None:
                    e_toks = self._find_env_end_head(cur, eenv)
                    if e_toks is None:
                        return None
                    _cat_surf(out, self._ph(typ, _surfs([t, *e_toks])))
                    continue
                if m2_kind == "env_begin":
                    self._env_args_consume(cur, eenv, reg2, ae2)
                _cat_surf(
                    out,
                    self._ph(PhType.ENVTAG, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            if isinstance(m2, IfSetter):
                _cat_surf(out, self._ph(PhType.COND, _tok_surface(t)))
                continue
            if m2_kind in ("opaque", "math"):
                self._expand_cmd_args_span(seg, t, cur, out, depth, m2, PhType.CMD)
                continue
            if name in PAIR_BLOCK_ALL:
                if name not in PAIR_BLOCK_CMDS:
                    _cat_surf(out, self._ph(PhType.CMD, _tok_surface(t)))
                    continue
                pe = self._find_pair_end_head(cur, name, PAIR_BLOCK_CMDS[name])
                if pe is not None:
                    _cat_surf(out, self._ph(PhType.ENV, _surfs([t, *pe])))
                    continue
            kind2 = DIMEN_TAIL_KIND.get(name)
            m_tail = cur.mark()
            if (
                scan_tex_tail_cursor(
                    cur, t.pos[0], t.pos[2], kind2 if kind2 is not None else "assign"
                )
                is not None
            ):
                _cat_surf(
                    out,
                    self._ph(PhType.CMD, _surfs([t, *advance_slice_from(cur, m_tail)])),
                )
                continue
            if m2 is None and name in FOREACH_NAMES:
                m_fe = cur.mark()
                if scan_foreach_tail_cursor(cur, t.pos[0], t.pos[2]) is not None:
                    _cat_surf(
                        out,
                        self._ph(
                            PhType.CMD, _surfs([t, *advance_slice_from(cur, m_fe)])
                        ),
                    )
                    continue
            e2 = _tables.REGISTRY.fallback_cmd(name) if m2 is None else None
            if e2 is not None:
                policy = e2.policy
                if policy in ("literal", "transparent"):
                    _cat_surf(out, _tok_surface(t))
                    continue
                if policy == "chunk-arg":
                    m0 = cur.mark()
                    res_ca = read_args(
                        cur,
                        e2.spec,
                        strict=False,
                        stop_on_par=True,
                        unmatched_open=cur.unmatched_open,
                    )
                    got_ca = advance_slice_from(cur, m0)
                    if not got_ca:
                        _cat_surf(out, _tok_surface(t))
                        continue
                    text_idxs = [
                        idx
                        for idx, a in enumerate(res_ca.args)
                        if a.present
                        and a.fe > a.fs
                        and a.toks
                        and idx < len(e2.spec)
                        and e2.spec[idx].role.value in ("text", "opt-text")
                        and a.raw_toks
                        and any(
                            x.kind == "lbrace" or (x.kind == "other" and x.text == "[")
                            for x in a.raw_toks[:2]
                        )
                    ]
                    if text_idxs and depth < MAX_GEN:
                        self._emit_expand_carved(
                            seg,
                            out,
                            t,
                            res_ca.args,
                            text_idxs,
                            depth,
                            allow_bracket=True,
                        )
                        continue
                    _cat_surf(out, self._ph(PhType.CMD, _surfs([t, *got_ca])))
                    continue
                if name == "tikz" and policy in ("protect", "key"):
                    m_tz = cur.mark()
                    if scan_tikz_tail_cursor(cur, t.pos[0], t.pos[2]) is not None:
                        _cat_surf(
                            out,
                            self._ph(
                                PhType.CMD,
                                _surfs([t, *advance_slice_from(cur, m_tz)]),
                            ),
                        )
                        continue
                m0 = cur.mark()
                mand = sum(1 for s in e2.spec if s.kind in ("m", "v", "n"))
                _handle_protect_cs(
                    seg, t, cur, PhType.CMD, mand=mand, verbatim=policy == "verbatim"
                )
                _cat_surf(
                    out,
                    self._ph(PhType.CMD, _surfs([t, *advance_slice_from(cur, m0)])),
                )
                continue
            self._expand_cmd_args_span(
                seg, t, cur, out, depth, None, PhType.CMD, is_probe=True
            )
        segs.append("".join(out))
        return segs
