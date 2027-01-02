r"""``latex/segmenter/cursor_ops``: 游标级小原语（供 ``scanners`` 与 ``env`` 共享）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from texlate.latex.cursor import BridgeCursor, TokCursor
from texlate.latex.tables import FILENAME_CHARS

from .util import _MATH_TEXTARG_OPT_CAP, _scan_envtag, _tok_surface

if TYPE_CHECKING:
    from texlate.latex.mouth import Tok

    class ExpandCursor(TokCursor, Protocol):
        """支持切片回取的展开游标协议（``SliceCursor`` / ``BridgeCursor``）。"""

        @property
        def unmatched_open(self) -> set[tuple[tuple[int, int, int], int]]:
            """未配对定界符缓存。"""
            ...

        def slice_from(self, m: Any) -> list[Tok]:  # noqa: ANN401 -- 锚点类型随具体游标而定
            """返回自锚点 ``m`` 起消费的 token。"""
            ...


def advance_slice_from(
    cur: ExpandCursor,
    mark: Any,  # noqa: ANN401 -- 锚点类型随具体游标为 int 或三元组
) -> list[Tok]:
    """返回 ``SliceCursor``/``BridgeCursor`` 自 ``mark`` 起消费的 token。"""
    return cur.slice_from(mark)


def read_env_tag_cursor(
    cur: TokCursor, out: list[Tok] | None = None
) -> tuple[str, Tok] | None:
    """在游标上读取 ``{env}`` 标签（失败时自动回滚，``out`` 仅在成功时追加）。"""
    m = cur.mark()
    buf: list[Tok] | None = [] if out is not None else None
    hit = _scan_envtag(cur.next, _tok_surface, buf)
    if hit is None:
        cur.rewind(m)
    elif out is not None and buf is not None:
        out.extend(buf)
    return hit


def read_quoted_toks(cur: TokCursor, first: Tok) -> tuple[list[Tok], int | None]:
    """读取双引号文件名至闭引号。"""
    toks = [first]
    while True:
        y = cur.next()
        if y is None:
            return toks, None
        toks.append(y)
        if y.kind in ("letter", "other") and y.text == '"':
            return toks, y.pos[2]


def read_fname_toks(cur: TokCursor, first: Tok) -> tuple[list[Tok], int]:
    """读取裸 ``FILENAME_CHARS`` 文件名。"""
    toks = [first]
    while True:
        y = cur.peek(0)
        if (
            y is not None
            and y.kind in ("letter", "other")
            and all(c in FILENAME_CHARS for c in y.text)
        ):
            cur.next()
            toks.append(y)
            continue
        break
    return toks, toks[-1].pos[2]


def _skip_balanced_tokens(cur: TokCursor, body: list[Tok] | None, pair: str) -> None:
    open_kind, open_ch = ("lbrace", "{") if pair == "{}" else ("other", "[")
    close_kind, close_ch = ("rbrace", "}") if pair == "{}" else ("other", "]")
    depth = 1
    while depth:
        if isinstance(cur, BridgeCursor) and not cur.head_has_more():
            return
        z = cur.next()
        if z is None:
            return
        if body is not None:
            body.append(z)
        if z.kind == open_kind and z.text == open_ch:
            depth += 1
        elif z.kind == close_kind and z.text == close_ch:
            depth -= 1


def skip_math_textarg(cur: TokCursor, body: list[Tok] | None = None) -> None:
    r"""跳过数学内 ``\text`` 族参数（防止其内 ``$`` 误断外层公式）。"""
    opts = 0
    star_ok = True
    while True:
        if isinstance(cur, BridgeCursor) and not cur.head_has_more():
            return
        y = cur.next()
        if y is None:
            return
        if body is not None:
            body.append(y)
        if y.kind == "space":
            continue
        if star_ok and y.kind == "other" and y.text == "*":
            star_ok = False
            continue
        star_ok = False
        if y.kind == "lbrace":
            _skip_balanced_tokens(cur, body, "{}")
            return
        if y.kind == "other" and y.text == "[" and opts < _MATH_TEXTARG_OPT_CAP:
            _skip_balanced_tokens(cur, body, "[]")
            opts += 1
            continue
        return
