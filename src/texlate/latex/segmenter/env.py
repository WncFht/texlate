r"""``latex/segmenter/env``: ``\begin/\end`` 环境分类、参数尾与端点查找（游标化）。"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import TYPE_CHECKING, cast

import texlate.latex.tables as _tables
from texlate.core.texscan import DEAD_ENVS, dead_end_anchored, dead_env_end
from texlate.latex.argspec import ArgSpecIR, ParamKind
from texlate.latex.chars import match_brace
from texlate.latex.cursor import StreamCursor, read_args, read_group
from texlate.latex.model import (
    PhType,
    PieceKind,
    ScanWarning,
    SiteFlags,
    Span,
    env_opt_is_format,
)
from texlate.latex.placeholder import CHUNK_RX
from texlate.latex.prose import is_translatable_cell
from texlate.latex.tables import (
    ARG_TRANSPARENT_ENVS,
    ENV_MANDATORY_ARG,
    INPUT_CMDS,
    MATH_ENVS,
    MAX_GEN,
    OPAQUE_BODY_ENVS,
    PAIR_BLOCK_CMDS,
    PROTECTED_ENVS,
    EnvFlags,
    looks_like_colspec,
)

from .cursor_ops import read_env_tag_cursor
from .scanners import _skip_spaces_cursor
from .tok import TokenSource, _ListSource
from .util import _VERB_LIKE, _env_mand_count, _env_ph_type, _EnvDeadTok

if TYPE_CHECKING:
    from texlate.latex.gullet import MacroDef
    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter import Segmenter
    from texlate.latex.tables import EnvEntry


_TABULAR_CELL_ENVS = frozenset({"tabular", "tabular*", "longtable"})
_TAB_OPT_OPEN_RX = re.compile(r"\s*(?:\[[^]]*\]\s*)?\{")
_TAB_CELL_RX = re.compile(r"\s*[A-Za-z][A-Za-z0-9.,:;!?()' \t\n-]+")
_TAB_BOUNDARY_RX = re.compile(
    r"\\end\{|\\(?:hline|toprule|midrule|bottomrule|cline|cmidrule|addlinespace)(?![a-zA-Z@])"
    r"|\\.|[&{}%]|\[\[CMD_\d+\]\]"
)
_BRACE_DELTA_RX = re.compile(r"\\.|%[^\n]*|[{}]")


def _cmd_brace_delta(body: str) -> int:
    delta = 0
    for m in _BRACE_DELTA_RX.finditer(body):
        tok = m.group(0)
        if tok == "{":
            delta += 1
        elif tok == "}":
            delta -= 1
    return delta


_TAB_RULE_ARG_CMDS = frozenset({r"\cline", r"\cmidrule", r"\addlinespace"})
_TAB_ROW_CMD_PREFIXES = (
    r"\\",
    r"\hline",
    r"\toprule",
    r"\midrule",
    r"\bottomrule",
    r"\cline",
    r"\cmidrule",
    r"\addlinespace",
)
_ALIGN_ENV_BASE = frozenset(
    n.rstrip("*").lower() for n in _tables.REGISTRY.envs_with(EnvFlags.ALIGN)
)


class _Env:
    def _argspec_env(self: Segmenter, env: str, reg: object | None) -> EnvEntry | None:
        if (
            reg is not None
            or env in OPAQUE_BODY_ENVS
            or env in MATH_ENVS
            or env in PROTECTED_ENVS
            or env in ARG_TRANSPARENT_ENVS
            or env in ENV_MANDATORY_ARG
        ):
            return None
        return _tables.REGISTRY.lookup_env(env)

    def _handle_env_begin(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self: Segmenter, t: Tok, cur: StreamCursor, m: MacroDef | None = None
    ) -> None:
        fid = t.pos[0]
        if m is None:
            hit_tag = read_env_tag_cursor(cur)
            if hit_tag is None:
                self._rappend_tok(t)
                return
            env, close_t = hit_tag
        else:
            env, close_t = m.target_env, t
        if env == "document":
            self._doc_opened = True
        self._fence_chunks.clear()
        reg = self.state.macros.lookup_env(env)
        ae = self._argspec_env(env, reg)
        self._cover_gap(fid, t.pos[1])
        v_begin = self._cover_to(fid, close_t.pos[2])
        if env == "document" and self._doc_vpos < 0:
            self._doc_vpos = v_begin.end
        pht = _env_ph_type(env, ae, reg)
        if pht is PhType.VERB:
            self._flush_run(v_begin.start)
            if m is not None:
                hit = self._find_env_end(cur, env, t.pos)
                if hit is None:
                    self._unclosed_env(cur, fid, close_t, env, reg, ae, v_begin)
                    return
                _tag, last, _body = hit
                vspan = self._cover_to(last.pos[0], last.pos[2])
                self._emit_ph(
                    PhType.VERB,
                    v_begin.start,
                    vspan.end,
                    self.vt.slice(v_begin.start, vspan.end),
                )
                return
            pat = "\\end{" + env + "}"
            if env in DEAD_ENVS:
                k = dead_env_end(self.file_texts[fid], env, close_t.pos[2])
            elif env.startswith("filecontents"):
                rx = re.compile(rf"(?m)^[ \t]*{re.escape(pat)}")
                fm = rx.search(self.file_texts[fid], close_t.pos[2])
                k = -1 if fm is None else fm.end() - len(pat)
            else:
                k = self.file_texts[fid].find(pat, close_t.pos[2])
            if k < 0:
                self._unclosed_env(cur, fid, close_t, env, reg, ae, v_begin)
                return
            end = k + len(pat)
            vspan = self._cover_to(fid, end)
            self._emit_ph(
                PhType.VERB,
                v_begin.start,
                vspan.end,
                self.vt.slice(v_begin.start, vspan.end),
            )
            cur.skip_to_byte(fid, end)
            return
        if pht in (PhType.MATH, PhType.DMATH):
            hit = self._find_env_end(cur, env, t.pos)
            if hit is None:
                self._flush_run(v_begin.start)
                self._unclosed_env(cur, fid, close_t, env, reg, ae, v_begin)
                return
            _tag, last, _body = hit
            vspan = self._cover_to(last.pos[0], last.pos[2])
            self._rappend_ph(
                self._ph(pht, self.vt.slice(v_begin.start, vspan.end)),
                Span(v_begin.start, vspan.end),
            )
            return
        if pht is PhType.ENV or (reg is not None and reg.kind == "protected"):
            hit = self._find_env_end(cur, env, t.pos)
            if hit is None:
                self._flush_run(v_begin.start)
                self._unclosed_env(cur, fid, close_t, env, reg, ae, v_begin)
                return
            tag, last, body_toks = hit
            self._flush_run(v_begin.start)
            body, vend = self._env_with_mined(
                env=env, vbegin=v_begin, tag=tag, last=last, body_toks=body_toks
            )
            self._emit_ph(PhType.ENV, v_begin.start, vend, body)
            return
        if self.in_arg:
            transparent = (
                env in ARG_TRANSPARENT_ENVS
                or (reg is not None and reg.kind in ("transparent", "theorem"))
                or ae is not None
            )
            if transparent:
                end = self._eat_env_args(cur, fid, close_t.pos[2], env, reg, ae)
                vspan = self._cover_to(fid, end)
                self._rappend_ph(
                    self._ph(PhType.ENVTAG, self.vt.slice(v_begin.start, vspan.end)),
                    Span(v_begin.start, vspan.end),
                )
                self.env_stack.append(env)
                if env.rstrip("*").lower() in _ALIGN_ENV_BASE:
                    self._align_pre = True
                self._arm_pending_env_args(cur, env)
                cur.scope_push()
                return
            hit = self._find_env_end(cur, env, t.pos)
            if hit is None:
                self._unclosed_env(cur, fid, close_t, env, reg, ae, v_begin, emit=False)
                return
            tag, last, body_toks = hit
            body, vend = self._env_with_mined(
                env=env, vbegin=v_begin, tag=tag, last=last, body_toks=body_toks
            )
            self._rappend_ph(self._ph(PhType.ENV, body), Span(v_begin.start, vend))
            return
        self._flush_run(v_begin.start)
        end = self._eat_env_args(cur, fid, close_t.pos[2], env, reg, ae)
        vrow = self._cover_to(fid, end)
        self._emit(v_begin.start, vrow.end)
        self.env_stack.append(env)
        if env.rstrip("*").lower() in _ALIGN_ENV_BASE:
            self._align_pre = True
        self._arm_pending_env_args(cur, env)
        cur.scope_push()

    def _arm_pending_env_args(self: Segmenter, cur: StreamCursor, env: str) -> None:
        if env == "document":
            return
        k = 0
        while (x := cur.peek(k)) is not None and x.kind == "space":
            k += 1
        if x is not None and (
            x.kind == "lbrace" or (x.kind == "other" and x.text in ("[", "*"))
        ):
            self._in_env_args = True
            self._env_arg_depth = 0

    def _unclosed_env(  # noqa: PLR0913, PLR0917
        self: Segmenter,
        cur: StreamCursor,
        fid: int,
        close_t: Tok,
        env: str,
        reg: object | None,
        ae: EnvEntry | None,
        v_begin: Span,
        *,
        emit: bool = True,
    ) -> None:
        end = self._eat_env_args(cur, fid, close_t.pos[2], env, reg, ae)
        vspan = self._cover_to(fid, end)
        if emit:
            self._emit(v_begin.start, vspan.end)
        else:
            self._rappend_ph(
                self._ph(PhType.ENVTAG, self.vt.slice(v_begin.start, vspan.end)),
                Span(v_begin.start, vspan.end),
            )
        self.state.warnings.append(ScanWarning("unclosed_env", v_begin.start, env))

    def _handle_env_end(
        self: Segmenter, t: Tok, cur: StreamCursor, m: MacroDef | None = None
    ) -> None:
        fid = t.pos[0]
        if m is None:
            hit = read_env_tag_cursor(cur)
            if hit is None:
                self._rappend_tok(t)
                return
            env, close_t = hit
        else:
            env, close_t = m.target_env, t
        self._fence_chunks.clear()
        self._align_pre = False
        self._cover_gap(fid, t.pos[1])
        vspan = self._cover_to(fid, close_t.pos[2])
        if self.in_arg:
            self._rappend_ph(
                self._ph(PhType.ENVTAG, self.vt.slice(vspan.start, vspan.end)),
                vspan,
            )
            for _ in range(self._env_pop(env, vspan.start)):
                cur.scope_pop()
            return
        self._flush_run(vspan.start)
        self._emit(vspan.start, vspan.end)
        if env == "document" and not self.in_arg:
            tail = self._cover_to(fid, len(self.file_texts[fid]))
            self._emit(vspan.end, tail.end)
            self._stop = True
            return
        for _ in range(self._env_pop(env, vspan.start)):
            cur.scope_pop()
        if not self._doc_opened and not self.env_stack and self._doc_begin >= 0:
            self._preamble = True

    def _env_pop(self: Segmenter, env: str, vpos: int) -> int:
        target = env.rstrip("*")
        if self.env_stack and self.env_stack[-1].rstrip("*") == target:
            self.env_stack.pop()
            return 1
        if target in {e.rstrip("*") for e in self.env_stack}:
            popped: list[str] = []
            while self.env_stack and self.env_stack[-1].rstrip("*") != target:
                popped.append(self.env_stack.pop())
            if self.env_stack:
                self.env_stack.pop()
            self.state.warnings.append(
                ScanWarning("env_mismatch", vpos, f"\\end{{{env}}} 隐式关闭 {popped}")
            )
            return len(popped) + 1
        self.state.warnings.append(ScanWarning("stray_end", vpos, f"\\end{{{env}}}"))
        return 0

    def _handle_pair_block(
        self: Segmenter, t: Tok, cur: StreamCursor, name: str, m: object | None
    ) -> None:
        fid = t.pos[0]
        close = PAIR_BLOCK_CMDS.get(name)
        if close is None:
            self._cover_ph(fid, t.pos[2], PhType.CMD, gap=t)
            return
        hit = self._find_pair_end(cur, name, close)
        if hit is None:
            self.state.warnings.append(ScanWarning("unclosed_env", t.pos[1], name))
            self._handle_unknown_stream(self, t, cur, name, m)
            return
        self._cover_gap(fid, t.pos[1])
        v_begin = self._cover_to(fid, t.pos[2])
        tag, last, body_toks = hit
        body, vend = self._env_with_mined(
            env=name, vbegin=v_begin, tag=tag, last=last, body_toks=body_toks
        )
        if self.in_arg:
            self._rappend_ph(self._ph(PhType.ENV, body), Span(v_begin.start, vend))
            return
        self._flush_run(v_begin.start)
        self._emit_ph(PhType.ENV, v_begin.start, vend, body)

    def _find_pair_end(  # noqa: C901 -- pair-block endpoint scan
        self: Segmenter, cur: StreamCursor, open_: str, close: str
    ) -> tuple[Tok, Tok, list[Tok]] | None:
        m0 = cur.mark()
        collected: list[Tok] = []
        while True:
            x = cur.next()
            if x is None:
                cur.rewind(m0)
                return None
            collected.append(x)
            if x.kind != "cs":
                continue
            if x.text == close:
                return x, x, collected[:-1]
            if self._scan_skip(cur, x, collected):
                continue
            if x.text == "end":
                m_tag = cur.mark()
                hit = read_env_tag_cursor(cur)
                if hit is None:
                    continue
                n2, c2 = hit
                cur.rewind(m_tag)
                grp: list[Tok] = []
                while True:
                    y = cur.next()
                    assert y is not None  # noqa: S101
                    grp.append(y)
                    if y is c2:
                        break
                collected.extend(grp)
                if n2 == open_:
                    return x, c2, collected[: -(1 + len(grp))]

    def _eat_env_args(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0917
        self: Segmenter,
        cur: StreamCursor,
        fid: int,
        pos: int,
        env: str,
        reg: object | None,
        ae: EnvEntry | None = None,
    ) -> int:
        if ae is not None and ae.spec:
            return self._eat_env_args_spec(cur, fid, pos, env, ae)
        for _ in range(3):
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is None:
                break
            if x.kind == "other" and x.text == "[":
                hit = read_group(cur, brace=False, unmatched_open=cur.unmatched_open)
                if hit is None:
                    cur.rewind(m)
                    return x.pos[1]
                content = self.file_texts[fid][hit[0].pos[2] : hit[2].pos[1]]
                if env_opt_is_format(env, content):
                    pos = hit[2].pos[2]
                    continue
                cur.rewind(m)
                return x.pos[1]
            cur.rewind(m)
            pos = x.pos[1]
            break
        mand = _env_mand_count(env, reg)
        for _ in range(mand):
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is None:
                break
            if x.kind != "lbrace":
                cur.rewind(m)
                pos = x.pos[1]
                break
            hit = read_group(cur, brace=True, unmatched_open=cur.unmatched_open)
            if hit is None:
                cur.rewind(m)
                pos = x.pos[1]
                break
            pos = hit[2].pos[2]
        if mand == 0:
            m = cur.mark()
            x = _skip_spaces_cursor(cur)
            if x is not None and x.kind == "lbrace":
                hit = read_group(cur, brace=True, unmatched_open=cur.unmatched_open)
                if hit is None:
                    cur.rewind(m)
                    return x.pos[1]
                if looks_like_colspec(
                    self.file_texts[fid][hit[0].pos[2] : hit[2].pos[1]]
                ):
                    return hit[2].pos[2]
                cur.rewind(m)
                return x.pos[1]
            cur.rewind(m)
            if x is not None:
                pos = x.pos[1]
        return pos

    def _eat_env_args_spec(
        self: Segmenter, cur: StreamCursor, fid: int, pos: int, env: str, e: EnvEntry
    ) -> int:
        m = cur.mark()
        res = read_args(
            cur,
            e.spec,
            strict=False,
            allow_single_token=True,
            fid=fid,
            pos0=pos,
            unmatched_open=cur.unmatched_open,
        )
        eat_end = pos
        for k, a in enumerate(res.args):
            if not a.present or a.fe <= a.fs:
                continue
            p = e.spec[k]
            role = p.role.value
            if p.kind in (ParamKind.OPT, ParamKind.DELIM_OPT):
                content = self.file_texts[fid][a.cs : a.ce]
                if role == "text" or (
                    role != "key"
                    and p.delim != "<>"
                    and not env_opt_is_format(env, content)
                ):
                    cur.rewind(m)
                    if k > 0:
                        read_args(
                            cur,
                            ArgSpecIR(e.spec.params[:k]),
                            strict=False,
                            allow_single_token=True,
                            fid=fid,
                            pos0=pos,
                            unmatched_open=cur.unmatched_open,
                        )
                    return eat_end
                eat_end = a.fe
                continue
            if role in ("text", "opt-text"):
                cur.rewind(m)
                if k > 0:
                    read_args(
                        cur,
                        ArgSpecIR(e.spec.params[:k]),
                        strict=False,
                        allow_single_token=True,
                        fid=fid,
                        pos0=pos,
                        unmatched_open=cur.unmatched_open,
                    )
                return eat_end
            eat_end = a.fe
        return eat_end

    def _env_with_mined(
        self: Segmenter,
        *,
        env: str,
        vbegin: Span,
        tag: Tok,
        last: Tok,
        body_toks: list[Tok],
    ) -> tuple[str, int]:
        if self.gen >= MAX_GEN:
            self.state.warnings.append(
                ScanWarning("gen_overflow", vbegin.start, f"env:{env}")
            )
            vend = self._cover_to(last.pos[0], last.pos[2])
            return self.vt.slice(vbegin.start, vend.end), vend.end
        c0 = len(self.state.chunks)
        ph0 = len(self.state.ph_map)
        sub = self.spawn(in_arg=False, mined=True)
        sub.env_stack.append(env)
        sub.scan(cast("TokenSource", _ListSource(body_toks)), self.file_texts)
        sub_end = len(self.vt)
        self._cover_to(tag.pos[0], tag.pos[1])
        vend = self._cover_to(last.pos[0], last.pos[2])
        rendered = "".join(p.text for p in sub.pieces)
        if env in _TABULAR_CELL_ENVS and not self.in_arg:
            rendered = self._split_tabular_cells(sub, env, rendered)
            rendered = self._reindex_chunks_from(c0, ph0, rendered)
        if sub_end < vend.start:
            rendered += self.vt.slice(sub_end, vend.start)
        return (
            self.vt.slice(vbegin.start, vbegin.end)
            + rendered
            + self.vt.slice(vend.start, vend.end)
        ), vend.end

    def _reindex_chunks_from(self: Segmenter, c0: int, ph0: int, rendered: str) -> str:
        idxs = [
            c0 + i
            for i, c in enumerate(self.state.chunks[c0:])
            if f"[[CHUNK_{c.id}]]" not in self.state.ph_reserved
        ]
        if len(idxs) < 2:  # noqa: PLR2004
            return rendered
        tail = [self.state.chunks[i] for i in idxs]
        if all(
            tail[i].span.start <= tail[i + 1].span.start for i in range(len(tail) - 1)
        ):
            return rendered
        new_ids = sorted(c.id for c in tail)
        tail.sort(key=lambda c: c.span.start)
        refs = {
            f"[[CHUNK_{c.id}]]": f"[[CHUNK_{nid}]]"
            for c, nid in zip(tail, new_ids, strict=True)
        }
        if all(k == v for k, v in refs.items()):
            return rendered

        def rebind(text: str) -> str:
            return CHUNK_RX.sub(lambda m: refs.get(m.group(0), m.group(0)), text)

        for k in list(self.state.ph_map)[ph0:]:
            if k not in refs:
                val = self.state.ph_map[k]
                if "[[CHUNK_" in val:
                    self.state.ph_map[k] = rebind(val)
        old_ph = {
            refs[k]: rebind(self.state.ph_map.pop(k))
            for k in refs
            if k in self.state.ph_map
        }
        self.state.ph_map.update(old_ph)
        for idx, c, nid in zip(idxs, tail, new_ids, strict=True):
            c.id = nid
            c.content = rebind(c.content)
            c.placeholders = [rebind(t) for t in c.placeholders]
            self.state.chunks[idx] = c
        return rebind(rendered)

    def _skip_rule_tail(self: Segmenter, rendered: str, pos: int, tok: str) -> int:
        n = len(rendered)
        if tok not in _TAB_RULE_ARG_CMDS:
            return pos
        while pos < n and rendered[pos] in " \t":
            pos += 1
        while pos < n and rendered[pos] in "([":
            close_ch = ")" if rendered[pos] == "(" else "]"
            end = rendered.find(close_ch, pos + 1)
            if end < 0:
                return n
            pos = end + 1
            while pos < n and rendered[pos] in " \t":
                pos += 1
        if pos < n and rendered[pos] == "{":
            pos = match_brace(rendered, pos) or n
        return pos

    def _tab_row_advance(
        self: Segmenter, rendered: str, pos: int, tok: str
    ) -> tuple[int, bool]:
        if tok.startswith("[[CMD_"):
            return pos, self.state.ph_map.get(tok, "").startswith(_TAB_ROW_CMD_PREFIXES)
        if tok.startswith(_TAB_ROW_CMD_PREFIXES[1:]):
            return self._skip_rule_tail(rendered, pos, tok), True
        return pos, False

    @staticmethod
    def _skip_tabular_header(env: str, rendered: str) -> int:
        start = 0
        for _ in range(2 if env == "tabular*" else 1):
            arg = _TAB_OPT_OPEN_RX.match(rendered, start)
            if arg is None or (end := match_brace(rendered, arg.end() - 1)) is None:
                return -1
            start = end
        return start

    @staticmethod
    def _tab_comment_step(
        rendered: str, start: int, m: re.Match[str], cells: list[tuple[int, int]]
    ) -> tuple[int, int, bool]:
        pos = m.end()
        nl = rendered.find("\n", pos)
        if rendered[start : m.start()].strip() == "":
            return (start, pos, True) if nl < 0 else (nl + 1, nl + 1, False)
        if nl < 0:
            if _TAB_CELL_RX.fullmatch(rendered, start, m.start()):
                cells.append((start, m.start()))
            return start, pos, True
        return start, nl + 1, False

    def _step_tab_boundary(  # noqa: C901, PLR0911 -- tabular boundary state machine
        self: Segmenter,
        rendered: str,
        start: int,
        m: re.Match[str],
        brace_depth: int,
        cells: list[tuple[int, int]],
    ) -> tuple[int, int, int, bool]:
        pos = m.end()
        tok = m.group(0)
        if tok == "{":
            return (
                start,
                match_brace(rendered, m.start()) or len(rendered),
                brace_depth,
                False,
            )
        if tok == "}":
            if brace_depth > 0:
                brace_depth -= 1
                start = pos if brace_depth == 0 else start
            return start, pos, brace_depth, False
        if brace_depth > 0:
            if tok.startswith("[[CMD_"):
                brace_depth = max(
                    0,
                    brace_depth + _cmd_brace_delta(self.state.ph_map.get(tok, "")),
                )
                start = pos if brace_depth == 0 else start
            return start, pos, brace_depth, False
        if tok == "%":
            start, pos, done = self._tab_comment_step(rendered, start, m, cells)
            return start, pos, brace_depth, done
        if tok in {"&", r"\\", r"\end{"}:
            if _TAB_CELL_RX.fullmatch(rendered, start, m.start()):
                cells.append((start, m.start()))
            return pos, pos, brace_depth, False
        pos, adv = self._tab_row_advance(rendered, pos, tok)
        if adv:
            if _TAB_CELL_RX.fullmatch(rendered, start, m.start()):
                cells.append((start, m.start()))
            return pos, pos, brace_depth, False
        if tok.startswith("[[CMD_"):
            delta = _cmd_brace_delta(self.state.ph_map.get(tok, ""))
            if delta > 0:
                return pos, pos, brace_depth + delta, False
        return start, pos, brace_depth, False

    def _raw_tabular_cells(
        self: Segmenter, env: str, rendered: str
    ) -> list[tuple[int, int]]:
        start = self._skip_tabular_header(env, rendered)
        if start < 0:
            return []
        cells: list[tuple[int, int]] = []
        pos = start
        brace_depth = 0
        while (m := _TAB_BOUNDARY_RX.search(rendered, pos)) is not None:
            start, pos, brace_depth, done = self._step_tab_boundary(
                rendered, start, m, brace_depth, cells
            )
            if done:
                return cells
        if (
            brace_depth == 0
            and start < len(rendered)
            and _TAB_CELL_RX.fullmatch(rendered, start)
        ):
            cells.append((start, len(rendered)))
        return cells

    def _split_tabular_cells(
        self: Segmenter, sub: Segmenter, env: str, rendered: str
    ) -> str:
        """深度 0 原生切分 ``tabular``/``tabular*``/``longtable`` 可译散文单元格。"""
        cells = self._raw_tabular_cells(env, rendered)
        if not cells:
            return rendered
        piece_ranges: list[tuple[int, int, int, PieceKind, SiteFlags]] = []
        cur_off = 0
        for p in sub.pieces:
            plen = len(p.text)
            piece_ranges.append(
                (cur_off, cur_off + plen, p.span.start, p.kind, p.flags)
            )
            cur_off += plen
        edits: list[tuple[int, int, str]] = []
        for ca, cb in cells:
            raw_cell = rendered[ca:cb]
            a = ca + len(raw_cell) - len(raw_cell.lstrip())
            b = ca + len(raw_cell.rstrip())
            cell = rendered[a:b]
            if not is_translatable_cell(cell):
                continue
            hit = next(
                (
                    (rs, vstart, kind, pflags)
                    for rs, re_, vstart, kind, pflags in piece_ranges
                    if rs <= a and b <= re_
                ),
                None,
            )
            if hit is None or hit[2] is not PieceKind.LITERAL:
                continue
            vspan = Span(hit[1] + (a - hit[0]), hit[1] + (b - hit[0]))
            edits.append(
                (a, b, sub._new_chunk(cell, "table_text", vspan, cell, flags=hit[3]))  # noqa: SLF001
            )
        if not edits:
            return rendered
        out: list[str] = []
        cursor = 0
        for a, b, ref in edits:
            out.extend((rendered[cursor:a], ref))
            cursor = b
        out.append(rendered[cursor:])
        return "".join(out)

    def _resolve_macro(self: Segmenter, src: TokenSource, name: str) -> object | None:
        tab = src.macros or self.state.macros
        return tab.resolve(tab.lookup(name))

    def _replay_dead(
        self: Segmenter, cur: StreamCursor, tag_span: tuple[int, int, int]
    ) -> tuple[Tok, Tok, list[Tok]] | None:
        tfid, ts, te = tag_span
        m0 = cur.mark()
        body: list[Tok] = []
        tag: list[Tok] = []
        ok = False
        while True:
            x = cur.next()
            if x is None:
                break
            raw_here = x.kind != "consumed" and x.gen == 0 and x.pos[0] == tfid
            if raw_here and x.pos[1] >= te:
                break
            if raw_here and x.pos[1] >= ts:
                tag.append(x)
                if x.pos[2] == te:
                    ok = tag[0].pos[1] == ts
                    break
                continue
            if tag:
                break
            body.append(x)
        if ok:
            return tag[0], tag[-1], body
        cur.rewind(m0)
        return None

    def _dead_env_close(
        self: Segmenter, x: Tok, env: str, close_pos: tuple[int, int, int]
    ) -> bool:
        return x.pos[0] == close_pos[0] and dead_end_anchored(
            self.file_texts[x.pos[0]], env, x.pos[1], close_pos[2]
        )

    def _find_env_end(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self: Segmenter, cur: StreamCursor, env: str, qpos: tuple[int, int, int]
    ) -> tuple[Tok, Tok, list[Tok]] | None:
        target = env.rstrip("*")
        sig = cur.src.env_sig(target)
        dkey = env if env in DEAD_ENVS else target
        dead = self._env_dead.get(dkey)
        if dead is not None and dead.sig == sig:
            if env in DEAD_ENVS:
                return None
            k_q = dead.bidx.get(qpos, -1)
            if k_q >= 0:
                qs = dead.begins[k_q]
                sj = (k_q + 1) - bisect_left(dead.ends, qs)
                for k in range(bisect_left(dead.ends, qs), len(dead.ends)):
                    if dead.s_end[k] == sj:
                        hit = self._replay_dead(cur, dead.end_tag[k])
                        if hit is not None:
                            return hit
                        break
                else:
                    return None
        m0 = cur.mark()
        collected: list[Tok] = []
        begins: list[int] = []
        begin_pos: list[tuple[int, int, int]] = []
        ends: list[int] = []
        end_tag: list[tuple[int, int, int]] = []
        depth = 1
        while True:
            x = cur.next()
            if x is None:
                cur.rewind(m0)
                self._env_dead[dkey] = _EnvDeadTok(
                    sig,
                    begins,
                    begin_pos,
                    {p: i for i, p in enumerate(begin_pos)},
                    ends,
                    end_tag,
                    [bisect_left(begins, e) - k for k, e in enumerate(ends)],
                )
                return None
            collected.append(x)
            if x.kind != "cs":
                continue
            seq = len(collected) - 1
            if self._scan_skip(cur, x, collected):
                continue
            if x.text in ("begin", "end"):
                m_tag = cur.mark()
                hit = read_env_tag_cursor(cur)
                if hit is None:
                    continue
                n, c = hit
                cur.rewind(m_tag)
                grp: list[Tok] = []
                while True:
                    y = cur.next()
                    assert y is not None  # noqa: S101
                    grp.append(y)
                    if y is c:
                        break
                collected.extend(grp)
                if env in DEAD_ENVS:
                    if (
                        x.text == "end"
                        and n == env
                        and self._dead_env_close(x, env, c.pos)
                    ):
                        return x, c, collected[: -(1 + len(grp))]
                    continue
                if n.rstrip("*") != target:
                    if n in OPAQUE_BODY_ENVS and x.text == "begin":
                        self._skip_verbatim_env_toks(cur, n, collected)
                    continue
                if x.text == "begin":
                    depth += 1
                    begins.append(seq)
                    begin_pos.append(x.pos)
                else:
                    depth -= 1
                    if depth == 0:
                        return x, c, collected[: -(1 + len(grp))]
                    ends.append(seq)
                    end_tag.append((x.pos[0], x.pos[1], c.pos[2]))
                continue
            if env not in DEAD_ENVS and x.text == "end" + target:
                depth -= 1
                if depth == 0:
                    return x, x, collected[:-1]
                ends.append(seq)
                end_tag.append((x.pos[0], x.pos[1], x.pos[2]))
                continue
            if env not in DEAD_ENVS and x.text == "csname":
                ctoks: list[Tok] = []
                while True:
                    y = cur.next()
                    if y is None:
                        break
                    collected.append(y)
                    if y.kind == "cs" and y.text == "endcsname":
                        if "".join(z.text for z in ctoks) == "end" + target:
                            depth -= 1
                            if depth == 0:
                                return x, y, collected[: -(len(ctoks) + 2)]
                            ends.append(seq)
                            end_tag.append((x.pos[0], x.pos[1], y.pos[2]))
                        break
                    ctoks.append(y)
                continue
            m = self._resolve_macro(cur.src, x.text)
            kind = getattr(m, "kind", "")
            tgt = getattr(m, "target_env", "")
            if (
                env not in DEAD_ENVS
                and kind in ("env_begin", "env_end")
                and tgt.rstrip("*") == target
            ):
                if kind == "env_begin":
                    depth += 1
                    begins.append(seq)
                    begin_pos.append(x.pos)
                else:
                    depth -= 1
                    if depth == 0:
                        return x, x, collected[:-1]
                    ends.append(seq)
                    end_tag.append((x.pos[0], x.pos[1], x.pos[2]))

    def _skip_verb_toks(  # noqa: C901, PLR0912 -- verb delimiter forms
        self: Segmenter, cur: StreamCursor, collected: list[Tok]
    ) -> None:
        d = cur.next()
        if d is not None:
            collected.append(d)
        if d is None:
            return
        if d.kind == "other" and d.text == "*":
            d = cur.next()
            if d is not None:
                collected.append(d)
            if d is None:
                return
        if d.kind == "lbrace":
            m_g = cur.mark()
            # 退回开 '{' 再交给 read_group（此处直接按深度计数避免回退已进 collected 的 d）
            depth = 1
            while depth:
                x = cur.next()
                if x is None:
                    cur.rewind(m_g)
                    return
                collected.append(x)
                if x.kind == "lbrace":
                    depth += 1
                elif x.kind == "rbrace":
                    depth -= 1
            return
        delim = d.text
        while True:
            x = cur.next()
            if x is None:
                return
            collected.append(x)
            if x.kind == "eol_par" or x.text == delim:
                return

    def _scan_skip(
        self: Segmenter, cur: StreamCursor, x: Tok, collected: list[Tok]
    ) -> bool:
        if x.text in _VERB_LIKE:
            self._skip_verb_toks(cur, collected)
            return True
        if x.text in INPUT_CMDS:
            cur.flush_ahead()
            handled, hit = cur.src.input_expand(x)
            if handled:
                if hit is not None and hit is not x:
                    collected[-1] = hit
                return True
        return False

    def _skip_verbatim_env_toks(  # noqa: C901 -- verbatim/dead env skip
        self: Segmenter, cur: StreamCursor, env: str, collected: list[Tok]
    ) -> None:
        dead = env in DEAD_ENVS
        depth = 1
        while True:
            x = cur.next()
            if x is None:
                return
            collected.append(x)
            if x.kind != "cs" or x.text not in ("begin", "end"):
                continue
            m_tag = cur.mark()
            hit = read_env_tag_cursor(cur)
            if hit is None:
                continue
            n, c = hit
            cur.rewind(m_tag)
            grp: list[Tok] = []
            while True:
                y = cur.next()
                assert y is not None  # noqa: S101
                grp.append(y)
                if y is c:
                    break
            collected.extend(grp)
            if dead:
                if x.text == "end" and n == env and self._dead_env_close(x, env, c.pos):
                    return
                continue
            if n != env:
                continue
            depth += 1 if x.text == "begin" else -1
            if depth == 0:
                return
