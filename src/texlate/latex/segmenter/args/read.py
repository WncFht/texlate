r"""``latex/segmenter.args.read``: token 流参数读取与回放契约。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from texlate.latex.argspec import ArgParam, ParamKind
from texlate.latex.segmenter.common import (
    TokenSource,
    _ArgTok,
    _pull_delim_pair,
    _pull_delim_seq,
    _pull_embell_arg,
    _pull_until_group,
)
from texlate.latex.tables import FILENAME_CHARS

if TYPE_CHECKING:
    from texlate.latex.mouth import Tok


def delim_step(x: Tok, *, brace: bool, g_depth: int) -> tuple[int, int]:
    """单 token 定界深度步进 → ``(depth_delta, new_g_depth)``。"""
    if brace:
        delta = 1 if x.kind == "lbrace" else (-1 if x.kind == "rbrace" else 0)
        return delta, g_depth
    if x.kind == "lbrace":
        return 0, g_depth + 1
    if x.kind == "rbrace" and g_depth > 0:
        return 0, g_depth - 1
    delta = (
        (1 if x.text == "[" else (-1 if x.text == "]" else 0))
        if g_depth == 0 and x.kind == "other"
        else 0
    )
    return delta, g_depth


class _ArgsRead:
    @staticmethod
    def _peek_nonspace(
        src: TokenSource, pulled: list[Tok], *, fid: int | None = None
    ) -> Tok | None:
        # 放弃路径须把 pulled 中跳过的前导空白一并 unread 回放
        while True:
            x = src.read()
            if x is None:
                return None
            if x.kind == "space":
                pulled.append(x)
                continue
            if x.kind == "eol_par" or (fid is not None and x.pos[0] != fid):
                src.unread([x])
                return None
            return x

    @staticmethod
    def _read_skipws(src: TokenSource, pulled: list[Tok]) -> Tok | None:
        while True:
            x = src.read()
            if x is None:
                return None
            if x.kind in ("space", "eol_par"):
                pulled.append(x)
                continue
            return x

    @staticmethod
    def _collect_group(
        src: TokenSource, open_t: Tok, *, brace: bool, fid: int | None = None
    ) -> tuple[list[Tok], Tok] | None:
        # eol_par 在组内视为内容（与组内 _grp_bal 有意不同）；fid 检查逐枚生效
        dead = src.unmatched_open
        if dead is not None and (open_t.pos, open_t.gen) in dead:
            src.unread([open_t])
            return None
        pulled = [open_t]
        inner: list[Tok] = []
        opens: list[tuple[tuple[int, int, int], int]] = [(open_t.pos, open_t.gen)]
        depth = 1
        g_depth = 0
        while True:
            x = src.read()
            if x is None:
                if dead is not None:
                    dead.update(opens)
                src.unread(pulled)
                return None
            pulled.append(x)
            if fid is not None and x.pos[0] != fid:
                src.unread(pulled)
                return None
            delta, g_depth = delim_step(x, brace=brace, g_depth=g_depth)
            if delta > 0:
                depth += 1
                opens.append((x.pos, x.gen))
            elif delta < 0:
                depth -= 1
                if depth == 0:
                    return inner, x
                opens.pop()
            inner.append(x)

    @staticmethod
    def _unread_pulled(src: TokenSource, pulled: list[Tok], *tail: Tok | None) -> None:
        src.unread([*pulled, *(t for t in tail if t is not None)])
        pulled.clear()

    @staticmethod
    def _eat_quoted_toks(src: TokenSource, first: Tok) -> tuple[list[Tok], int | None]:
        toks = [first]
        while True:
            y = src.read()
            if y is None:
                return toks, None
            toks.append(y)
            if y.kind in ("letter", "other") and y.text == '"':
                return toks, y.pos[2]

    @staticmethod
    def _eat_fname_toks(src: TokenSource, first: Tok) -> tuple[list[Tok], int]:
        toks = [first]
        while True:
            y = src.read()
            if (
                y is not None
                and y.kind in ("letter", "other")
                and all(c in FILENAME_CHARS for c in y.text)
            ):
                toks.append(y)
            else:
                if y is not None:
                    src.unread([y])
                break
        return toks, toks[-1].pos[2]

    def _args_tok(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- argspec letter dispatch
        self,
        src: TokenSource,
        fid: int,
        spec: list[ArgParam] | int,
        pos0: int,
        *,
        has_opt: bool = False,
        allow_single_token: bool = True,
    ) -> tuple[list[_ArgTok], int]:
        items = (
            [ArgParam(ParamKind.MAND)] * spec if isinstance(spec, int) else list(spec)
        )
        if has_opt:
            items = [ArgParam(ParamKind.OPT, open_ch="[", close_ch="]"), *items]
        out: list[_ArgTok] = []
        end = pos0
        for s in items:
            pulled: list[Tok] = []
            x = self._peek_nonspace(src, pulled)
            if x is None:
                self._unread_pulled(src, pulled)
                out.append(_ArgTok.empty(fid, end, s))
                continue
            if s.kind in ("m", "v"):
                if x.kind == "lbrace":
                    hit = self._collect_group(src, x, brace=True)
                    if hit is None:
                        self._unread_pulled(src, pulled)
                        break
                    inner, closer = hit
                    out.append(_ArgTok.group(fid, x, closer, inner, pulled, s))
                    end = closer.pos[2]
                elif (
                    x.kind == "cs"
                    or (x.kind == "other" and x.text == "[")
                    or not allow_single_token
                ):
                    self._unread_pulled(src, pulled, x)
                    break
                else:
                    out.append(_ArgTok.single(fid, x, pulled, s))
                    end = x.pos[2]
            elif s.kind == "n":
                if x.kind == "cs":
                    out.append(_ArgTok.single(fid, x, pulled, s))
                    end = x.pos[2]
                elif x.kind == "lbrace":
                    hit = self._collect_group(src, x, brace=True)
                    if hit is None:
                        self._unread_pulled(src, pulled)
                        break
                    inner, closer = hit
                    out.append(_ArgTok.group(fid, x, closer, inner, pulled, s))
                    end = closer.pos[2]
                else:
                    self._unread_pulled(src, pulled, x)
                    break
            elif s.kind in ("o", "O"):
                if x.kind == "other" and x.text == "[":
                    hit = self._collect_group(src, x, brace=False)
                    if hit is None:
                        self._unread_pulled(src, pulled)
                        break
                    inner, closer = hit
                    out.append(_ArgTok.group(fid, x, closer, inner, pulled, s))
                    end = closer.pos[2]
                else:
                    self._unread_pulled(src, pulled, x)
                    out.append(_ArgTok.empty(fid, end, s))
            elif s.kind == "s":
                if x.kind == "other" and x.text == "*":
                    out.append(_ArgTok.single(fid, x, pulled, s))
                    end = x.pos[2]
                else:
                    self._unread_pulled(src, pulled, x)
                    out.append(_ArgTok.empty(fid, end, s))
            elif s.kind == "t" and s.delim:
                if x.kind != "cs" and x.text == s.delim[0]:
                    out.append(_ArgTok.single(fid, x, pulled, s))
                    end = x.pos[2]
                else:
                    self._unread_pulled(src, pulled, x)
                    out.append(_ArgTok.empty(fid, end, s))
            elif s.kind in ("d", "D", "r", "R") and s.delim:
                op, cl = s.delim[0], s.delim[-1]
                if x.kind == "cs" or x.text != op:
                    self._unread_pulled(src, pulled, x)
                    if s.kind in ("r", "R"):
                        break
                    out.append(_ArgTok.empty(fid, end, s))
                    continue
                dtoks, closer = _pull_delim_pair(src, x, cl)
                if closer is None:
                    self._unread_pulled(src, pulled, *dtoks)
                    break
                out.append(_ArgTok.group(fid, x, closer, dtoks[1:-1], pulled, s))
                end = closer.pos[2]
            elif s.kind == "e":
                es = end
                self._unread_pulled(src, pulled, x)
                etoks: list[Tok] = []
                inner = []
                if s.delim:
                    rest = list(dict.fromkeys(s.delim))

                    def _pull_brace(tok: Tok) -> list[Tok] | None:
                        hit = self._collect_group(src, tok, brace=True)
                        return None if hit is None else [tok, *hit[0], hit[1]]

                    while rest:
                        ip: list[Tok] = []
                        y = self._peek_nonspace(src, ip)
                        if y is None or y.kind == "cs" or y.text not in rest:
                            self._unread_pulled(src, ip, y)
                            break
                        etoks.extend(ip)
                        etoks.append(y)
                        inner.append(y)
                        rest.remove(y.text)
                        end = y.pos[2]
                        jp: list[Tok] = []
                        tail = _pull_embell_arg(
                            lambda jp=jp: self._peek_nonspace(src, jp),
                            _pull_brace,
                            lambda z, jp=jp: self._unread_pulled(src, jp, z),
                        )
                        if tail:
                            etoks.extend([*jp, *tail])
                            inner.extend(tail)
                            end = tail[-1].pos[2]
                out.append(_ArgTok(fid, es, end, es, end, inner, etoks, s))
            elif s.kind == "u" and s.delim_toks:

                def _pull_brace_u(tok: Tok) -> list[Tok] | None:
                    hit = self._collect_group(src, tok, brace=True)
                    return None if hit is None else [tok, *hit[0], hit[1]]

                k = len(s.delim_toks)
                dtoks, matched = _pull_delim_seq(
                    src, s.delim_toks, _pull_brace_u, first=x
                )
                if not matched:
                    self._unread_pulled(src, pulled, *dtoks)
                    break
                inner = dtoks[:-k]
                closer = dtoks[-1]
                out.append(
                    _ArgTok(
                        fid,
                        inner[0].pos[1] if inner else closer.pos[1],
                        inner[-1].pos[2] if inner else closer.pos[1],
                        dtoks[0].pos[1],
                        closer.pos[2],
                        inner,
                        [*pulled, *dtoks],
                        s,
                    )
                )
                end = closer.pos[2]
            elif s.kind == "g":
                if x.kind == "lbrace":
                    hit = self._collect_group(src, x, brace=True)
                    if hit is None:
                        self._unread_pulled(src, pulled)
                        break
                    inner, closer = hit
                    out.append(_ArgTok.group(fid, x, closer, inner, pulled, s))
                    end = closer.pos[2]
                else:
                    self._unread_pulled(src, pulled, x)
                    out.append(_ArgTok.empty(fid, end, s))
            elif s.kind == "L":
                if s.delim_toks and (
                    x.kind == s.delim_toks[0].kind and x.text == s.delim_toks[0].text
                ):
                    out.append(_ArgTok.single(fid, x, pulled, s))
                    end = x.pos[2]
                else:
                    self._unread_pulled(src, pulled, x)
                    break
            elif s.kind == "l":
                gtoks = _pull_until_group(src, x)
                if gtoks is None:
                    self._unread_pulled(src, pulled)
                    break
                out.append(
                    _ArgTok(
                        fid,
                        gtoks[0].pos[1] if gtoks else x.pos[1],
                        gtoks[-1].pos[2] if gtoks else x.pos[1],
                        gtoks[0].pos[1] if gtoks else x.pos[1],
                        gtoks[-1].pos[2] if gtoks else x.pos[1],
                        gtoks,
                        [*pulled, *gtoks],
                        s,
                    )
                )
                if gtoks:
                    end = gtoks[-1].pos[2]
            else:
                self._unread_pulled(src, pulled, x)
                out.append(_ArgTok.empty(fid, end, s))
        return out, end

    def _try_args(  # noqa: PLR0913 -- stream arg probe parameters
        self,
        src: TokenSource,
        fid: int,
        spec: list[ArgParam] | int,
        pos0: int,
        *,
        has_opt: bool = False,
        allow_single_token: bool = True,
    ) -> tuple[list[_ArgTok], int] | None:
        args, end = self._args_tok(
            src,
            fid,
            spec,
            pos0,
            has_opt=has_opt,
            allow_single_token=allow_single_token,
        )
        if not any(a.fe > a.fs for a in args):
            self._unread_args(src, args)
            return None
        return args, end

    @staticmethod
    def _unread_args(src: TokenSource, args: list[_ArgTok]) -> None:
        toks = [x for a in args for x in a.all_toks]
        if toks:
            src.unread(toks)
