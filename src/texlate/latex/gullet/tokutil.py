r"""``latex/gullet`` token 表面、结构相等与 ``#n`` 代入工具。"""

from __future__ import annotations

from texlate.latex.mouth import (
    Tok,
)


def _surface(toks: list[Tok] | tuple[Tok, ...]) -> str:
    # cs 后紧邻 letter 补空格，防被当成合并控制词剥掉
    parts: list[str] = []
    n = len(toks)
    for i, t in enumerate(toks):
        if t.kind == "cs":
            parts.append("\\" + t.text)
            if i + 1 < n and toks[i + 1].kind == "letter":
                parts.append(" ")
        else:
            parts.append(t.text)
    return "".join(parts)


def _tok_eq(a: Tok, b: Tok) -> bool:
    return a.kind == b.kind and a.text == b.text


def _bare_cs(body: list[Tok]) -> Tok | None:
    i, j = 0, len(body)
    while i < j and body[i].kind in ("space", "eol_par"):
        i += 1
    while j > i and body[j - 1].kind in ("space", "eol_par"):
        j -= 1
    if j - i == 1 and body[i].kind == "cs":
        return body[i]
    return None


def _has_at_cs(body: list[Tok]) -> bool:
    # 含 @ 的控制序列离开 \makeatletter 后不可重解析，须保持 opaque
    if any(t.kind == "cs" and "@" in t.text for t in body):
        return True
    if any(t.kind == "cs" and t.text == "csname" for t in body):
        return any(t.kind in ("letter", "other") and t.text == "@" for t in body)
    return False


def expand_def(
    body: list[Tok], params: dict[int, list[Tok] | None], trig: Tok
) -> list[Tok]:
    r"""展开宏体中的 ``#n`` 与 ``##`` 参数占位符。"""
    gen = trig.gen + 1
    origin = trig.origin or trig.pos
    out: list[Tok] = []
    i, n = 0, len(body)
    prev_name = ""
    while i < n:
        t = body[i]
        if t.kind != "param":
            out.append(Tok(t.kind, t.text, t.pos, gen, origin, t.xprotect))
            prev_name = t.text
            i += 1
            continue
        nxt = body[i + 1] if i + 1 < n else None
        if nxt is None:
            out.append(Tok("param", t.text, t.pos, gen, origin))
            prev_name = t.text
            i += 1
            continue
        if nxt.kind == "param":  # '##' → 字面 #
            out.append(Tok("param", nxt.text, nxt.pos, gen, origin))
            prev_name = nxt.text
            i += 2
            continue
        if nxt.text.isdigit():
            v = params.get(int(nxt.text))
            if v:
                if prev_name == "ifx":  # ifx hack：参数包组
                    out.append(Tok("lbrace", "{", t.pos, gen, origin))
                    out.extend(v)
                    out.append(Tok("rbrace", "}", t.pos, gen, origin))
                else:
                    out.extend(v)
            i += 2
            prev_name = nxt.text
            continue
        # '#' + 非数字非'#' → 字面 #，下一 token 下轮正常处理
        out.append(Tok("param", t.text, t.pos, gen, origin))
        prev_name = t.text
        i += 1
    return out
