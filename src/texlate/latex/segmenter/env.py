r"""``latex/segmenter`` 环境处理：``\begin/\end`` 与对界 DSL 块。"""

from __future__ import annotations

import re
from bisect import (
    bisect_left,
)
from typing import TYPE_CHECKING, cast

from texlate.core.texscan import (
    DEAD_ENVS,
    dead_end_anchored,
    dead_env_end,
)
from texlate.latex.model import (
    PhType,
    ScanWarning,
    Span,
    env_opt_is_format,
)
from texlate.latex.tables import (
    ARG_TRANSPARENT_ENVS,
    INPUT_CMDS,
    MAX_GEN,
    OPAQUE_BODY_ENVS,
    PAIR_BLOCK_CMDS,
    looks_like_colspec,
)

from ._common import (
    _VERB_LIKE,
    TokenSource,
    _chunk_spec_cached,
    _env_mand_count,
    _env_ph_type,
    _EnvDeadTok,
    _ListSource,
    _scan_envtag,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        MacroDef,
    )
    from texlate.latex.model import ArgspecEntry
    from texlate.latex.mouth import (
        Tok,
    )
    from texlate.latex.segmenter import Segmenter

r"""``Segmenter`` 环境机制（begin/end 分类、参数尾、端点查找）。"""


class _Env:
    def _env_name(
        self: Segmenter, src: TokenSource
    ) -> tuple[str | None, Tok | None, list[Tok]]:
        # 不变式：env is None ⟺ close_t is None；失败时由调用方 unread(consumed)
        consumed: list[Tok] = []

        def pull() -> Tok | None:
            x = src.read()
            if x is not None:
                consumed.append(x)
            return x

        hit = _scan_envtag(pull, self._tok_surface)
        if hit is None:
            return None, None, consumed
        return hit[0], hit[1], consumed

    def _handle_env_begin(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- env classification branches
        self: Segmenter, t: Tok, src: TokenSource, m: MacroDef | None = None
    ) -> None:
        fid, _a, _b = t.pos
        if m is None:
            env, close_t, consumed = self._env_name(src)
            if env is None:
                src.unread(consumed)
                self._rappend_tok(t)
                return
        else:
            env, close_t = m.target_env, t
        close_t = cast("Tok", close_t)
        if env == "document":
            self._doc_opened = True
        reg = self.state.macros.lookup_env(env)
        # 族表已知的 env 不交给 argspec，避免覆盖既有分类
        ae = self._argspec_env(env, reg)
        self._cover_gap(fid, t.pos[1])
        v_begin = self._cover_to(fid, close_t.pos[2])
        pht = _env_ph_type(env, ae, reg)
        if pht is PhType.VERB:
            self._flush_run(v_begin.start)
            if m is not None:
                # 宏端点无字面 \end{env}，须走 token 配对
                hit = self._find_env_end(src, env, t.pos)
                if hit is None:
                    self._unclosed_env(src, fid, close_t, env, reg, ae, v_begin)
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
                # filecontents 要求 \end 行首独占
                rx = re.compile(rf"(?m)^[ \t]*{re.escape(pat)}")
                fm = rx.search(self.file_texts[fid], close_t.pos[2])
                k = -1 if fm is None else fm.end() - len(pat)
            else:
                k = self.file_texts[fid].find(pat, close_t.pos[2])
            if k < 0:
                self._unclosed_env(src, fid, close_t, env, reg, ae, v_begin)
                return
            end = k + len(pat)
            vspan = self._cover_to(fid, end)
            self._emit_ph(
                PhType.VERB,
                v_begin.start,
                vspan.end,
                self.vt.slice(v_begin.start, vspan.end),
            )
            self._skip_past(src, fid, end)
            return
        if pht in (PhType.MATH, PhType.DMATH):
            hit = self._find_env_end(src, env, t.pos)
            if hit is None:
                self._flush_run(v_begin.start)
                self._unclosed_env(src, fid, close_t, env, reg, ae, v_begin)
                return
            _tag, last, _body = hit
            vspan = self._cover_to(last.pos[0], last.pos[2])
            self._rappend_ph(
                self._ph(pht, self.vt.slice(v_begin.start, vspan.end)),
                Span(v_begin.start, vspan.end),
            )
            return
        if pht is PhType.ENV or (reg is not None and reg.kind == "protected"):
            hit = self._find_env_end(src, env, t.pos)
            if hit is None:
                self._flush_run(v_begin.start)
                self._unclosed_env(src, fid, close_t, env, reg, ae, v_begin)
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
                end = self._eat_env_args(src, fid, close_t.pos[2], env, reg, ae)
                vspan = self._cover_to(fid, end)
                self._rappend_ph(
                    self._ph(PhType.ENVTAG, self.vt.slice(v_begin.start, vspan.end)),
                    Span(v_begin.start, vspan.end),
                )
                self.env_stack.append(env)
                src.scope_push()
                return
            hit = self._find_env_end(src, env, t.pos)
            if hit is None:
                self._unclosed_env(src, fid, close_t, env, reg, ae, v_begin, emit=False)
                return
            tag, last, body_toks = hit
            body, vend = self._env_with_mined(
                env=env, vbegin=v_begin, tag=tag, last=last, body_toks=body_toks
            )
            self._rappend_ph(self._ph(PhType.ENV, body), Span(v_begin.start, vend))
            return
        self._flush_run(v_begin.start)
        end = self._eat_env_args(src, fid, close_t.pos[2], env, reg, ae)
        vrow = self._cover_to(fid, end)
        self._emit(v_begin.start, vrow.end)
        self.env_stack.append(env)
        src.scope_push()

    def _unclosed_env(  # noqa: PLR0913, PLR0917 -- env arg context passed directly across callers
        self: Segmenter,
        src: TokenSource,
        fid: int,
        close_t: Tok,
        env: str,
        reg: object | None,
        ae: ArgspecEntry | None,
        v_begin: Span,
        *,
        emit: bool = True,
    ) -> None:
        end = self._eat_env_args(src, fid, close_t.pos[2], env, reg, ae)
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
        self: Segmenter, t: Tok, src: TokenSource, m: MacroDef | None = None
    ) -> None:
        fid, _a, _b = t.pos
        if m is None:
            env, close_t, consumed = self._env_name(src)
            if env is None:
                src.unread(consumed)
                self._rappend_tok(t)
                return
        else:
            env, close_t = m.target_env, t
        close_t = cast("Tok", close_t)
        self._cover_gap(fid, t.pos[1])
        vspan = self._cover_to(fid, close_t.pos[2])
        if self.in_arg:
            self._rappend_ph(
                self._ph(PhType.ENVTAG, self.vt.slice(vspan.start, vspan.end)),
                vspan,
            )
            for _ in range(self._env_pop(env, vspan.start)):
                src.scope_pop()
            return
        self._flush_run(vspan.start)
        self._emit(vspan.start, vspan.end)
        if env == "document" and not self.in_arg:
            tail = self._cover_to(fid, len(self.file_texts[fid]))
            self._emit(vspan.end, tail.end)
            self._stop = True
            return
        for _ in range(self._env_pop(env, vspan.start)):
            src.scope_pop()
        if not self._doc_opened and not self.env_stack and self._doc_begin >= 0:
            # 仅在文档确有 \begin{document} 时恢复导言区，避免吞掉子文件正文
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
        self: Segmenter, t: Tok, src: TokenSource, name: str, m: object | None
    ) -> None:
        fid = t.pos[0]
        close = PAIR_BLOCK_CMDS.get(name)
        if close is None:
            self._cover_ph(fid, t.pos[2], PhType.CMD, gap=t)
            return
        # 先扫后盖，避免未命中回落 unknown-cs 时覆盖已推进导致缺名
        hit = self._find_pair_end(src, name, close)
        if hit is None:
            self.state.warnings.append(ScanWarning("unclosed_env", t.pos[1], name))
            self._handle_unknown_cs(t, src, name, m)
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

    def _find_pair_end(
        self: Segmenter, src: TokenSource, open_: str, close: str
    ) -> tuple[Tok, Tok, list[Tok]] | None:
        collected: list[Tok] = []
        while True:
            x = src.read()
            if x is None:
                src.unread(collected)
                return None
            collected.append(x)
            if x.kind != "cs":
                continue
            if x.text == close:
                return x, x, collected[:-1]
            if self._scan_skip(src, x, collected):
                continue
            if x.text == "end":
                n2, c2, grp = self._env_name(src)
                if n2 is None:
                    src.unread(grp)
                    continue
                c2 = cast("Tok", c2)
                collected.extend(grp)
                if n2 == open_:
                    return x, c2, collected[: -(1 + len(grp))]
                continue

    def _eat_env_args(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0917 -- opt/mand/colspec phases
        self: Segmenter,
        src: TokenSource,
        fid: int,
        pos: int,
        env: str,
        reg: object | None,
        ae: ArgspecEntry | None = None,
    ) -> int:
        if ae is not None and ae.signature:
            return self._eat_env_args_spec(src, fid, pos, env, ae)
        for _ in range(3):
            pulled: list[Tok] = []
            x = self._peek_nonspace(src, pulled)
            if x is None:
                if pulled:
                    pos = pulled[-1].pos[2]
                break
            if x.kind == "other" and x.text == "[":
                hit = self._collect_group(src, x, brace=False)
                if hit is None:
                    return x.pos[1]
                inner, closer = hit
                content = self.file_texts[fid][x.pos[2] : closer.pos[1]]
                if env_opt_is_format(env, content):
                    pos = closer.pos[2]
                    continue
                src.unread([x, *inner, closer])
                return x.pos[1]
            src.unread([x])
            pos = x.pos[1]
            break
        mand = _env_mand_count(env, reg)
        for _ in range(mand):
            p2: list[Tok] = []
            x = self._peek_nonspace(src, p2)
            if x is None:
                if p2:
                    pos = p2[-1].pos[2]
                break
            if x.kind != "lbrace":
                src.unread([x])
                pos = x.pos[1]
                break
            hit = self._collect_group(src, x, brace=True)
            if hit is None:
                pos = x.pos[1]
                break
            pos = hit[1].pos[2]
        if mand == 0:
            p3: list[Tok] = []
            x = self._peek_nonspace(src, p3)
            if x is not None and x.kind == "lbrace":
                hit = self._collect_group(src, x, brace=True)
                if hit is None:
                    return x.pos[1]
                inner, closer = hit
                if looks_like_colspec(self.file_texts[fid][x.pos[2] : closer.pos[1]]):
                    return closer.pos[2]
                src.unread([x, *inner, closer])
                return x.pos[1]
            if x is None:
                if p3:
                    pos = p3[-1].pos[2]
            else:
                src.unread([x])
                pos = x.pos[1]
        return pos

    def _eat_env_args_spec(
        self: Segmenter, src: TokenSource, fid: int, pos: int, env: str, e: ArgspecEntry
    ) -> int:
        spec = _chunk_spec_cached(e.signature)
        args, _end = self._args_tok(src, fid, spec, pos, allow_single_token=True)
        eat_end = pos
        for k, a in enumerate(args):
            if a.fe <= a.fs:
                continue
            kind = a.spec.kind if a.spec is not None else ""
            role = e.arg_roles[k] if k < len(e.arg_roles) else "skip"
            if kind in ("o", "O", "d", "D"):
                # d<> 叠层规格恒为版式；role=text 标题直接退回以免误判成位置字母
                content = self.file_texts[fid][a.cs : a.ce]
                if role == "text" or (
                    role != "key"
                    and a.spec is not None
                    and a.spec.delim != "<>"
                    and not env_opt_is_format(env, content)
                ):
                    self._unread_args(src, args[k:])
                    return eat_end
                eat_end = a.fe
                continue
            if role in ("text", "opt-text"):
                self._unread_args(src, args[k:])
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
        sub = self.spawn(in_arg=False, mined=True)
        sub.env_stack.append(env)
        sub.scan(cast("TokenSource", _ListSource(body_toks)), self.file_texts)
        sub_end = len(self.vt)
        self._cover_to(tag.pos[0], tag.pos[1])
        vend = self._cover_to(last.pos[0], last.pos[2])
        rendered = "".join(p.text for p in sub.pieces)
        if sub_end < vend.start:
            # 补回 peek 消费后未挂 piece 的残余字节
            rendered += self.vt.slice(sub_end, vend.start)
        return (
            self.vt.slice(vbegin.start, vbegin.end)
            + rendered
            + self.vt.slice(vend.start, vend.end)
        ), vend.end

    def _resolve_macro(self: Segmenter, src: TokenSource, name: str) -> object | None:
        tab = src.macros or self.state.macros
        return tab.resolve(tab.lookup(name))

    def _replay_dead(
        self: Segmenter, src: TokenSource, tag_span: tuple[int, int, int]
    ) -> tuple[Tok, Tok, list[Tok]] | None:
        tfid, ts, te = tag_span
        pulled: list[Tok] = []
        body: list[Tok] = []
        tag: list[Tok] = []
        ok = False
        while True:
            x = src.read()
            if x is None:
                break
            pulled.append(x)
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
        src.unread(pulled)
        return None

    def _dead_env_close(
        self: Segmenter, x: Tok, env: str, close_pos: tuple[int, int, int]
    ) -> bool:
        return x.pos[0] == close_pos[0] and dead_end_anchored(
            self.file_texts[x.pos[0]], env, x.pos[1], close_pos[2]
        )

    def _find_env_end(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- begin/end/csname/verb/macro scan
        self: Segmenter, src: TokenSource, env: str, qpos: tuple[int, int, int]
    ) -> tuple[Tok, Tok, list[Tok]] | None:
        target = env.rstrip("*")
        sig = src.env_sig(target)
        # comment 族终结子串区分 *，墓标键保留原名防交叉误命中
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
                        hit = self._replay_dead(src, dead.end_tag[k])
                        if hit is not None:
                            return hit
                        break
                else:
                    return None
        collected: list[Tok] = []
        begins: list[int] = []
        begin_pos: list[tuple[int, int, int]] = []
        ends: list[int] = []
        end_tag: list[tuple[int, int, int]] = []
        depth = 1
        while True:
            x = src.read()
            if x is None:
                src.unread(collected)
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
            if self._scan_skip(src, x, collected):
                continue
            if x.text in ("begin", "end"):
                n, c, grp = self._env_name(src)
                if n is None:
                    src.unread(grp)
                    continue
                c = cast("Tok", c)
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
                        self._skip_verbatim_env_toks(src, n, collected)
                    continue
                if x.text == "begin":
                    depth += 1
                    begins.append(seq)
                    begin_pos.append(x.pos)
                else:
                    depth -= 1
                    if depth == 0:
                        body = collected[: -(1 + len(grp))]
                        return x, c, body
                    ends.append(seq)
                    end_tag.append((x.pos[0], x.pos[1], c.pos[2]))
                continue
            # 先于宏解析匹配 \end<env>（dead 族仅认行锚字面 \end{env}）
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
                    y = src.read()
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
            m = self._resolve_macro(src, x.text)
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

    def _skip_verb_toks(  # noqa: C901 -- verb delimiter forms
        self: Segmenter, src: TokenSource, collected: list[Tok]
    ) -> None:
        d = src.read()
        if d is not None:
            collected.append(d)
        if d is None:
            return
        if d.kind == "other" and d.text == "*":
            d = src.read()
            if d is not None:
                collected.append(d)
            if d is None:
                return
        if d.kind == "lbrace":
            hit = self._collect_group(src, d, brace=True)
            if hit is not None:
                inner, closer = hit
                collected.extend(inner)
                collected.append(closer)
            return
        delim = d.text
        while True:
            x = src.read()
            if x is None:
                return
            collected.append(x)
            if x.kind == "eol_par" or x.text == delim:
                return

    def _scan_skip(
        self: Segmenter, src: TokenSource, x: Tok, collected: list[Tok]
    ) -> bool:
        if x.text in _VERB_LIKE:
            self._skip_verb_toks(src, collected)
            return True
        if x.text in INPUT_CMDS:
            # 前瞻 read() 不触发展开，\input 族须交回源展开以免漏进 body_toks
            handled, hit = src.input_expand(x)
            if handled:
                if hit is not None and hit is not x:
                    collected[-1] = hit
                return True
        return False

    def _skip_verbatim_env_toks(
        self: Segmenter, src: TokenSource, env: str, collected: list[Tok]
    ) -> None:
        dead = env in DEAD_ENVS
        depth = 1
        while True:
            x = src.read()
            if x is None:
                return
            collected.append(x)
            if x.kind != "cs" or x.text not in ("begin", "end"):
                continue
            n, c, grp = self._env_name(src)
            if n is None:
                src.unread(grp)
                continue
            c = cast("Tok", c)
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
