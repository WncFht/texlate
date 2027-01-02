r"""统一游标协议与全系统唯一 ``read_args`` 参数读取器。

分层协议：
- ``ArgStream``（4 方法：``peek``/``next``/``mark``/``rewind``）同时服务
  ``Gullet`` 原始流适配器（``_RawArgStream``）与 ``Segmenter`` 游标。
- ``TokCursor(ArgStream)`` 补充 ``Segmenter`` 所需的字节切取、作用域与对齐原语，
  由 ``StreamCursor``（主源流）、``SliceCursor``（展开切片）与 ``BridgeCursor``
  （跨展开/主源流尾吸桥接）实现。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn, Protocol

from texlate.latex.argspec import ArgParam, ArgSpecIR, ParamKind

if TYPE_CHECKING:
    from collections.abc import Sequence

    from texlate.latex.mouth import Tok
    from texlate.latex.segmenter.tok import TokenSource

__all__ = [
    "ArgStream",
    "BoundArg",
    "BoundArgs",
    "BridgeCursor",
    "SliceCursor",
    "StreamCursor",
    "TokCursor",
    "delim_step",
    "read_args",
    "read_balanced",
    "read_delimited",
    "read_group",
    "read_grouping",
    "read_until_group",
    "tok_eq",
]


def tok_eq(a: Tok, b: Tok) -> bool:
    """比较两枚 token 的 ``(kind, text)`` 是否一致。"""
    return a.kind == b.kind and a.text == b.text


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


class ArgStream(Protocol):
    """``read_args`` 唯一依赖的最小 4 方法流协议。"""

    def peek(self, k: int = 0) -> Tok | None:
        """窥视当前位置向后第 ``k`` 枚 token（不消费）。"""
        ...

    def next(self) -> Tok | None:
        """消费并返回当前 token。"""
        ...

    def mark(self) -> object:
        """记录可回滚游标锚点。"""
        ...

    def rewind(self, m: object) -> None:
        """无损回滚到锚点 ``m``。"""
        ...


class TokCursor(ArgStream, Protocol):
    """``Segmenter`` 使用的扩展游标协议。"""

    @property
    def file_texts(self) -> Sequence[str]:
        """源文本表。"""
        ...

    @property
    def is_stream(self) -> bool:
        """是否为主源流（``True``）而非展开切片/桥接。"""
        ...

    def commit(self, m: object) -> None:
        """确认锚点 ``m`` 之前的读取并释放回滚缓存。"""
        ...

    def skip_to_byte(self, fid: int, byte_end: int) -> None:
        """跳过 ``fid`` 中结束位 ``<= byte_end`` 的token。"""
        ...

    def scope_push(self) -> None:
        """推入宏表与猫码作用域。"""
        ...

    def scope_pop(self) -> None:
        """弹出宏表与猫码作用域。"""
        ...


class StreamCursor:
    """包装 ``TokenSource``（``Gullet`` 或 ``_ListSource``）的主源流游标。"""

    is_stream = True

    def __init__(self, src: TokenSource, file_texts: Sequence[str]) -> None:
        """初始化主源流游标。"""
        self.src = src
        self._file_texts = file_texts
        self._ahead: deque[Tok] = deque()
        self._undo: list[Tok] = []
        self._mark_depth = 0

    @property
    def file_texts(self) -> Sequence[str]:
        """源文本表。"""
        return self._file_texts

    @property
    def unmatched_open(self) -> set[tuple[tuple[int, int, int], int]] | None:
        """转发底层源的无配对定界 memo（``Gullet`` 恒 ``None``）。"""
        return self.src.unmatched_open

    def peek(self, k: int = 0) -> Tok | None:
        """窥视第 ``k`` 枚未展开原始 token。"""
        while len(self._ahead) <= k:
            t = self.src.read()
            if t is None:
                return None
            self._ahead.append(t)
        return self._ahead[k]

    def next(self) -> Tok | None:
        """消费下一枚未展开原始 token。"""
        if self._ahead:
            t = self._ahead.popleft()
        else:
            t = self.src.read()
            if t is None:
                return None
        if self._mark_depth > 0:
            self._undo.append(t)
        return t

    def next_expanded(self) -> Tok | None:
        """拉取下一枚展开后 token（先冲刷残留窥视/回滚缓冲）。"""
        self.sync()
        return self.src.next_expanded()

    def unread(self, toks: Sequence[Tok]) -> None:
        """回插 token 到前瞻缓冲前端。"""
        if toks:
            self._ahead.extendleft(reversed(toks))

    def flush_ahead(self) -> None:
        """仅回压未消费前瞻 token 至底层源，保留外层 ``_undo``/``_mark_depth``。"""
        if self._ahead:
            self.src.unread(list(self._ahead))
            self._ahead.clear()

    def sync(self) -> None:
        """将未消费前瞻 token 回压底层源并清空回滚记录。"""
        self.flush_ahead()
        self._undo.clear()
        self._mark_depth = 0

    def mark(self) -> int:
        """记录回滚点。"""
        self._mark_depth += 1
        return len(self._undo)

    def rewind(self, m: int) -> None:
        """回滚到锚点 ``m``。"""
        if m < len(self._undo):
            self._ahead.extendleft(reversed(self._undo[m:]))
            del self._undo[m:]

    def commit(self, m: int) -> None:
        """确认锚点 ``m``（``m <= 0`` 时全量清栈）。"""
        if m <= 0:
            self._undo.clear()
            self._mark_depth = 0
        elif self._mark_depth > 0:
            self._mark_depth -= 1
            if self._mark_depth == 0:
                self._undo.clear()

    def skip_to_byte(self, fid: int, byte_end: int) -> None:
        """对齐底层源与前瞻缓冲到 ``byte_end``。"""
        while (
            self._ahead
            and self._ahead[0].pos[0] == fid
            and self._ahead[0].pos[2] <= byte_end
        ):
            self._ahead.popleft()
        self.sync()
        self.src.skip_past(fid, byte_end)

    def scope_push(self) -> None:
        """推入作用域。"""
        self.src.scope_push()

    def scope_pop(self) -> None:
        """弹出作用域。"""
        self.src.scope_pop()

    def text_run_end(self, t: Tok) -> int | None:
        """仅在前瞻缓冲为空时尝试底层文本 run 快进。"""
        if self._ahead:
            return None
        return self.src.text_run_end(t, list(self._file_texts))


class SliceCursor:
    """不可变 token 切片游标（服务 ``gen > 0`` 展开组与组内递归子扫）。"""

    is_stream = False

    def __init__(self, toks: Sequence[Tok], file_texts: Sequence[str]) -> None:
        """初始化切片游标。"""
        self.toks = toks if isinstance(toks, list) else list(toks)
        self._file_texts = file_texts
        self._pos = 0
        self.unmatched_open: set[tuple[tuple[int, int, int], int]] = set()

    @property
    def file_texts(self) -> Sequence[str]:
        """源文本表。"""
        return self._file_texts

    @property
    def pos(self) -> int:
        """当前下标。"""
        return self._pos

    def has_more(self) -> bool:
        """切片是否尚有未消费 token。"""
        return self._pos < len(self.toks)

    def peek(self, k: int = 0) -> Tok | None:
        """窥视第 ``k`` 枚 token。"""
        i = self._pos + k
        return self.toks[i] if 0 <= i < len(self.toks) else None

    def next(self) -> Tok | None:
        """消费下一枚 token。"""
        if self._pos >= len(self.toks):
            return None
        t = self.toks[self._pos]
        self._pos += 1
        return t

    def mark(self) -> int:
        """返回当前下标作为锚点。"""
        return self._pos

    def rewind(self, m: int) -> None:
        """回滚到下标 ``m``。"""
        self._pos = m

    def commit(self, m: int) -> None:
        """切片无回滚缓冲。"""
        del m

    def slice_from(self, m: int) -> list[Tok]:
        """返回自锚点 ``m`` 到当前位置已消费的 token。"""
        return self.toks[m : self._pos]

    def skip_to_byte(self, fid: int, byte_end: int) -> None:
        """跳过 ``fid`` 中结束位 ``<= byte_end`` 的 token。"""
        while (
            self._pos < len(self.toks)
            and self.toks[self._pos].pos[0] == fid
            and self.toks[self._pos].pos[2] <= byte_end
        ):
            self._pos += 1

    def scope_push(self) -> None:
        """展开切片无作用域副作用。"""

    def scope_pop(self) -> None:
        """展开切片无作用域副作用。"""


class BridgeCursor:
    """``gen > 0`` 切片尾跨界吸收主源流未闭构造的桥接游标。"""

    is_stream = False

    def __init__(
        self, head: SliceCursor, tail: StreamCursor, *, origin_fid: int
    ) -> None:
        """在 ``head`` 耗尽时无缝续读 ``tail`` 中同 ``origin_fid`` 的 ``gen == 0`` token。"""
        self.head = head
        self.tail = tail
        self.origin_fid = origin_fid
        self._head_base = head.pos
        self._head_len = len(head.toks) - self._head_base
        self._pos = 0
        self._absorbed: list[Tok] = []
        self._tail_mark0 = tail.mark()
        self.unmatched_open = head.unmatched_open

    @property
    def file_texts(self) -> Sequence[str]:
        """源文本表。"""
        return self.head.file_texts

    @property
    def absorbed_tail(self) -> list[Tok]:
        """已真正消费的主源流尾吸 token。"""
        return self._absorbed

    def head_has_more(self) -> bool:
        """``head`` 切片是否仍有未消费 token（外层分派循环停止条件）。"""
        return self._pos < self._head_len

    def _tail_ok(self, t: Tok) -> bool:
        return t.gen == 0 and t.kind != "consumed" and t.pos[0] == self.origin_fid

    def peek(self, k: int = 0) -> Tok | None:
        """窥视合并视图第 ``k`` 枚 token（越界至不符合条件的尾源 token 时返 ``None``）。"""
        idx = self._pos + k
        if idx < self._head_len:
            return self.head.toks[self._head_base + idx]
        # tail 已消费 max(0, _pos - _head_len) 枚 token，故相对 tail 偏移须减去已消费量
        limit = idx - max(self._pos, self._head_len)
        for j in range(limit + 1):
            t = self.tail.peek(j)
            if t is None or not self._tail_ok(t):
                return None
            if j == limit:
                return t
        return None

    def next(self) -> Tok | None:
        """消费下一枚 token；进入尾源时记录进 ``_absorbed``。"""
        if self._pos < self._head_len:
            t = self.head.toks[self._head_base + self._pos]
            self._pos += 1
            return t
        t = self.tail.peek(0)
        if t is None or not self._tail_ok(t):
            return None
        self.tail.next()
        self._absorbed.append(t)
        self._pos += 1
        return t

    def mark(self) -> tuple[int, int, int]:
        """记录双侧游标与尾吸计数锚点。"""
        return (self._pos, self.tail.mark(), len(self._absorbed))

    def rewind(self, m: tuple[int, int, int]) -> None:
        """同时回滚 ``head`` 与 ``tail`` 游标及尾吸列表。"""
        p, tm, na = m
        self._pos = p
        self.tail.rewind(tm)
        del self._absorbed[na:]

    def commit(self, m: tuple[int, int, int]) -> None:
        """确认锚点（尾源锚点仍受 ``_tail_mark0`` 保护至整组结束）。"""
        del m

    def slice_from(self, m: tuple[int, int, int]) -> list[Tok]:
        """返回自锚点 ``m`` 到当前位置跨越 ``head`` 与 ``tail`` 的完整 token 列。"""
        p0, _tm, na0 = m
        p1 = self._pos
        out: list[Tok] = []
        if p0 < self._head_len:
            h_end = min(p1, self._head_len)
            out.extend(self.head.toks[self._head_base + p0 : self._head_base + h_end])
        if len(self._absorbed) > na0:
            out.extend(self._absorbed[na0:])
        return out

    def finalize(self, *, abort: bool = False) -> None:
        """收尾桥接游标；``abort=True`` 时全量回滚尾吸 token。"""
        if abort:
            self.tail.rewind(self._tail_mark0)
            self._absorbed.clear()
            self.head.rewind(self._head_base)
            return
        self.head.rewind(self._head_base + min(self._pos, self._head_len))
        self.tail.commit(0)

    def skip_to_byte(self, fid: int, byte_end: int) -> None:
        """仅在 ``head`` 内推进到 ``byte_end``。"""
        while self._pos < self._head_len:
            t = self.head.toks[self._head_base + self._pos]
            if t.pos[0] != fid or t.pos[2] > byte_end:
                break
            self._pos += 1

    def scope_push(self) -> None:
        """展开桥接无作用域副作用。"""

    def scope_pop(self) -> None:
        """展开桥接无作用域副作用。"""


@dataclass(slots=True)
class BoundArg:
    """单个参数槽的绑定结果。"""

    param: ArgParam | None
    toks: tuple[Tok, ...] = ()
    raw_toks: tuple[Tok, ...] = ()
    present: bool = False
    fid: int = -1
    fs: int = 0
    fe: int = 0
    cs: int = 0
    ce: int = 0
    embel_vals: tuple[tuple[Tok, ...] | None, ...] = ()


@dataclass(slots=True)
class BoundArgs:
    """``read_args`` 的统一返回结构。"""

    args: tuple[BoundArg, ...] = ()
    end: int = 0
    matched: bool = True


def _raise_mismatch() -> NoReturn:
    from texlate.latex.gullet.entries import ArgMismatch  # noqa: PLC0415

    raise ArgMismatch


def _skip_ws(stream: ArgStream, raw: list[Tok], *, stop_on_par: bool) -> Tok | None:
    while True:
        t = stream.peek(0)
        if t is None:
            return None
        if t.kind == "space":
            raw.append(t)
            stream.next()
            continue
        if stop_on_par and t.kind == "eol_par":
            return None
        return t


def _fid_ok(t: Tok, fid: int | None) -> bool:
    return fid is None or (t.gen == 0 and t.pos[0] == fid)


def read_balanced(stream: ArgStream) -> list[Tok]:
    """在已消费开 ``{`` 后读取平衡组内 token（EOF 容错返已读）。"""
    out: list[Tok] = []
    level = 1
    while True:
        t = stream.next()
        if t is None:
            return out
        if t.kind == "lbrace":
            level += 1
        elif t.kind == "rbrace":
            level -= 1
            if level == 0:
                return out
        out.append(t)


def read_group(  # noqa: C901 -- brace/bracket balance with memoization
    stream: ArgStream,
    *,
    brace: bool,
    stop_on_par: bool = False,
    fid: int | None = None,
    unmatched_open: set[tuple[tuple[int, int, int], int]] | None = None,
) -> tuple[Tok, list[Tok], Tok] | None:
    """读取 ``{...}`` 或 ``[...]`` 平衡组，返回 ``(open, inner, close)`` 或回滚返 ``None``。"""
    first = stream.peek(0)
    if first is None or not _fid_ok(first, fid):
        return None
    if brace:
        if first.kind != "lbrace":
            return None
    elif first.kind != "other" or first.text != "[":
        return None
    if unmatched_open is not None and (first.pos, first.gen) in unmatched_open:
        return None
    m = stream.mark()
    open_t = stream.next()
    assert open_t is not None  # noqa: S101
    inner: list[Tok] = []
    opens: list[tuple[tuple[int, int, int], int]] = [(open_t.pos, open_t.gen)]
    depth = 1
    g_depth = 0
    while True:
        x = stream.next()
        if x is None or (stop_on_par and x.kind == "eol_par") or not _fid_ok(x, fid):
            if unmatched_open is not None and x is None:
                unmatched_open.update(opens)
            stream.rewind(m)
            return None
        delta, g_depth = delim_step(x, brace=brace, g_depth=g_depth)
        if delta > 0:
            depth += 1
            opens.append((x.pos, x.gen))
        elif delta < 0:
            depth -= 1
            if depth == 0:
                return open_t, inner, x
            opens.pop()
        inner.append(x)


def read_grouping(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915 -- unified brace/bracket/self-delimited reader
    stream: ArgStream,
    open_c: str,
    close_c: str,
    *,
    strict: bool = False,
    stop_on_par: bool = False,
    fid: int | None = None,
    skip_ws: bool = True,
    unmatched_open: set[tuple[tuple[int, int, int], int]] | None = None,
) -> tuple[Tok, list[Tok], Tok, list[Tok]] | None:
    """读取任意定界组，返回 ``(open, inner, close, ws_prefix)``。"""
    m = stream.mark()
    ws: list[Tok] = []
    first = _skip_ws(stream, ws, stop_on_par=stop_on_par) if skip_ws else stream.peek(0)
    if first is None or not _fid_ok(first, fid):
        stream.rewind(m)
        return None
    brace_form = open_c == "{" and close_c == "}"
    if brace_form:
        if first.kind != "lbrace":
            stream.rewind(m)
            return None
    elif first.kind == "cs" or first.text != open_c:
        stream.rewind(m)
        return None
    if unmatched_open is not None and (first.pos, first.gen) in unmatched_open:
        stream.rewind(m)
        return None
    open_t = stream.next()
    assert open_t is not None  # noqa: S101
    inner: list[Tok] = []
    level = 1
    g_depth = 0
    same_delim = open_c == close_c and not brace_form
    close_brace = close_c == "}"
    opens = [(open_t.pos, open_t.gen)]
    while True:
        t2 = stream.next()
        if t2 is None:
            if strict:
                _raise_mismatch()
            if unmatched_open is not None:
                unmatched_open.update(opens)
            stream.rewind(m)
            return None
        if not strict and (
            (stop_on_par and t2.kind == "eol_par") or not _fid_ok(t2, fid)
        ):
            stream.rewind(m)
            return None
        if t2.kind != "cs":
            if not close_brace and t2.kind == "lbrace":
                g_depth += 1
            elif not close_brace and t2.kind == "rbrace" and g_depth > 0:
                g_depth -= 1
            elif g_depth == 0:
                if close_brace:
                    if t2.kind == "lbrace":
                        level += 1
                        opens.append((t2.pos, t2.gen))
                    elif t2.kind == "rbrace":
                        level -= 1
                        if level == 0:
                            return open_t, inner, t2, ws
                        opens.pop()
                elif same_delim and t2.text == close_c:
                    return open_t, inner, t2, ws
                elif t2.text == open_c:
                    level += 1
                    opens.append((t2.pos, t2.gen))
                elif t2.text == close_c:
                    level -= 1
                    if level == 0:
                        return open_t, inner, t2, ws
                    opens.pop()
        inner.append(t2)


def read_delimited(  # noqa: C901 -- clean brace-shielded delimited scan
    stream: ArgStream,
    delim: Sequence[Tok],
    *,
    strict: bool = False,
    stop_on_par: bool = True,
    fid: int | None = None,
) -> tuple[list[Tok], list[Tok]] | None:
    """读取定界符 ``delim`` 之前的 token（花括号组整体屏蔽），返 ``(inner, all_toks)``。"""
    if not delim:
        if strict:
            _raise_mismatch()
        return None
    m = stream.mark()
    k = len(delim)
    out: list[Tok] = []
    while True:
        t = stream.peek(0)
        if t is None:
            if strict:
                _raise_mismatch()
            stream.rewind(m)
            return None
        if not strict and (
            (stop_on_par and t.kind == "eol_par") or not _fid_ok(t, fid)
        ):
            stream.rewind(m)
            return None
        if t.kind == "lbrace":
            if strict:
                hit = read_grouping(stream, "{", "}", strict=True, skip_ws=False)
                assert hit is not None  # noqa: S101
                op_t, grp, cl_t, _ = hit
                out.append(op_t)
                out.extend(grp)
                out.append(cl_t)
            else:
                hit = read_group(stream, brace=True, stop_on_par=False, fid=fid)
                if hit is None:
                    stream.rewind(m)
                    return None
                op_t, inner_g, cl_t = hit
                out.append(op_t)
                out.extend(inner_g)
                out.append(cl_t)
            continue
        stream.next()
        out.append(t)
        if len(out) >= k and all(tok_eq(out[-k + j], delim[j]) for j in range(k)):
            return out[:-k], out


def read_until_group(
    stream: ArgStream,
    *,
    strict: bool = False,
    stop_on_par: bool = True,
    fid: int | None = None,
) -> list[Tok] | None:
    """读取直到遇 ``lbrace``（不消费 ``{``）。"""
    m = stream.mark()
    out: list[Tok] = []
    while True:
        t = stream.peek(0)
        if t is None:
            if strict:
                _raise_mismatch()
            stream.rewind(m)
            return None
        if t.kind == "lbrace":
            return out
        if not strict and (
            (stop_on_par and t.kind == "eol_par") or not _fid_ok(t, fid)
        ):
            stream.rewind(m)
            return None
        stream.next()
        out.append(t)


def _read_undelimited_strict(stream: ArgStream) -> list[Tok]:
    ws: list[Tok] = []
    t = _skip_ws(stream, ws, stop_on_par=False)
    if t is None:
        _raise_mismatch()
    assert t is not None  # noqa: S101
    if t.kind == "eol_par":
        _raise_mismatch()
    if t.kind == "lbrace":
        hit = read_grouping(stream, "{", "}", strict=True, skip_ws=False)
        assert hit is not None  # noqa: S101
        return hit[1]
    stream.next()
    if t.kind == "mathshift":
        out = [t]
        while True:
            t2 = stream.next()
            if t2 is None:
                _raise_mismatch()
            out.append(t2)
            if t2.kind == "mathshift":
                return out
    return [t]


def _make_group_arg(  # noqa: PLR0913, PLR0917 -- 绑定构造参数直接透传
    param: ArgParam,
    open_t: Tok,
    inner: list[Tok],
    close_t: Tok,
    ws: list[Tok],
    fallback_fid: int,
) -> BoundArg:
    return BoundArg(
        param=param,
        toks=tuple(inner),
        raw_toks=(*ws, open_t, *inner, close_t),
        present=True,
        fid=open_t.pos[0] if open_t.pos[0] >= 0 else fallback_fid,
        fs=open_t.pos[1],
        fe=close_t.pos[2],
        cs=open_t.pos[2],
        ce=close_t.pos[1],
    )


def _make_single_arg(
    param: ArgParam, x: Tok, ws: list[Tok], fallback_fid: int
) -> BoundArg:
    return BoundArg(
        param=param,
        toks=(x,),
        raw_toks=(*ws, x),
        present=True,
        fid=x.pos[0] if x.pos[0] >= 0 else fallback_fid,
        fs=x.pos[1],
        fe=x.pos[2],
        cs=x.pos[1],
        ce=x.pos[2],
    )


def _empty_arg(param: ArgParam, end: int, fallback_fid: int) -> BoundArg:
    return BoundArg(
        param=param, present=False, fid=fallback_fid, fs=end, fe=end, cs=end, ce=end
    )


def _read_embel_arg(  # noqa: PLR0913 -- xparse e/E multi-slot binding
    stream: ArgStream,
    param: ArgParam,
    *,
    strict: bool,
    stop_on_par: bool,
    fid: int | None,
    fallback_fid: int,
    end: int,
    unmatched_open: set[tuple[tuple[int, int, int], int]] | None,
) -> tuple[BoundArg, int]:
    chars = tuple(dict.fromkeys(param.embel_chars))
    pos_map = {ch: idx for idx, ch in enumerate(chars)}
    vals: list[tuple[Tok, ...] | None] = [
        param.embel_defaults[i] if i < len(param.embel_defaults) else None
        for i in range(len(chars))
    ]
    seen: set[str] = set()
    all_raw: list[Tok] = []
    inner_all: list[Tok] = []
    es = end
    while len(seen) < len(chars):
        m_ch = stream.mark()
        ws: list[Tok] = []
        t = _skip_ws(stream, ws, stop_on_par=stop_on_par and not strict)
        if (
            t is None
            or not _fid_ok(t, fid)
            or t.kind == "cs"
            or t.text not in pos_map
            or t.text in seen
        ):
            stream.rewind(m_ch)
            break
        prev_raw, prev_in, prev_end = len(all_raw), len(inner_all), end
        stream.next()
        seen.add(t.text)
        all_raw.extend(ws)
        all_raw.append(t)
        inner_all.append(t)
        end = t.pos[2]
        if strict:
            vals[pos_map[t.text]] = tuple(_read_undelimited_strict(stream))
            continue
        ws2: list[Tok] = []
        z = _skip_ws(stream, ws2, stop_on_par=stop_on_par)
        if z is None or not _fid_ok(z, fid) or z.kind in ("cs", "rbrace", "mathshift"):
            stream.rewind(m_ch)
            del all_raw[prev_raw:], inner_all[prev_in:]
            end = prev_end
            break
        if z.kind == "lbrace":
            hit = read_group(
                stream,
                brace=True,
                stop_on_par=False,
                fid=fid,
                unmatched_open=unmatched_open,
            )
            if hit is None:
                stream.rewind(m_ch)
                del all_raw[prev_raw:], inner_all[prev_in:]
                end = prev_end
                break
            op_t, grp_in, cl_t = hit
            vals[pos_map[t.text]] = tuple(grp_in)
            all_raw.extend([*ws2, op_t, *grp_in, cl_t])
            inner_all.extend([op_t, *grp_in, cl_t])
            end = cl_t.pos[2]
        else:
            stream.next()
            vals[pos_map[t.text]] = (z,)
            all_raw.extend([*ws2, z])
            inner_all.append(z)
            end = z.pos[2]
    return (
        BoundArg(
            param=param,
            toks=tuple(inner_all),
            raw_toks=tuple(all_raw),
            present=bool(all_raw),
            fid=fallback_fid,
            fs=es,
            fe=end,
            cs=es,
            ce=end,
            embel_vals=tuple(vals),
        ),
        end,
    )


def _check_brace_after(stream: ArgStream, *, strict: bool) -> bool:
    t = stream.peek(0)
    ok = t is not None and t.kind == "lbrace"
    if not ok and strict:
        _raise_mismatch()
    return ok


def read_args(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 全系统唯一 ArgSpecIR 绑定引擎
    stream: ArgStream,
    spec: ArgSpecIR,
    *,
    strict: bool = False,
    allow_single_token: bool = True,
    star_ws: bool | None = None,
    stop_on_par: bool = True,
    fid: int | None = None,
    pos0: int = 0,
    unmatched_open: set[tuple[tuple[int, int, int], int]] | None = None,
) -> BoundArgs:
    r"""按唯一 ``ArgSpecIR`` 从 ``ArgStream`` 绑定全部参数槽。

    - ``strict=True``（``Gullet``）：缺参/失配抛 ``ArgMismatch``，``e``/``E``/``O``/``D``/``G``/``R``
      按 xparse 默认值补槽，``brace_after`` 严格校验 ``lbrace``。
    - ``strict=False``（``Segmenter``）：失配处停止并置 ``matched=False``，不注入默认值，
      不误吞 ``[...]`` 与 ``\\cs``。
    """
    skip_star_ws = strict if star_ws is None else star_ws
    fallback_fid = fid if fid is not None else -1
    out: list[BoundArg] = []
    end = pos0
    matched = True
    for p in spec:
        k = p.kind
        if k is ParamKind.NAME:
            if strict:
                continue
            m = stream.mark()
            ws: list[Tok] = []
            x = _skip_ws(stream, ws, stop_on_par=stop_on_par)
            if x is None or not _fid_ok(x, fid):
                stream.rewind(m)
                matched = False
                break
            if x.kind == "cs":
                stream.next()
                out.append(_make_single_arg(p, x, ws, fallback_fid))
                end = x.pos[2]
            elif x.kind == "lbrace":
                hit = read_group(
                    stream,
                    brace=True,
                    stop_on_par=False,
                    fid=fid,
                    unmatched_open=unmatched_open,
                )
                if hit is None:
                    stream.rewind(m)
                    matched = False
                    break
                out.append(_make_group_arg(p, hit[0], hit[1], hit[2], ws, fallback_fid))
                end = hit[2].pos[2]
            else:
                stream.rewind(m)
                matched = False
                break
            continue
        if k is ParamKind.LITERAL:
            if p.delim_toks:
                t = stream.peek(0)
                if t is None or not tok_eq(t, p.delim_toks[0]):
                    if strict:
                        _raise_mismatch()
                    matched = False
                    break
                stream.next()
                end = t.pos[2]
                out.append(_make_single_arg(p, t, [], fallback_fid))
            if p.brace_after and not _check_brace_after(stream, strict=strict):
                matched = False
                break
            continue
        if k is ParamKind.EMBEL:
            arg, end = _read_embel_arg(
                stream,
                p,
                strict=strict,
                stop_on_par=stop_on_par,
                fid=fid,
                fallback_fid=fallback_fid,
                end=end,
                unmatched_open=unmatched_open,
            )
            out.append(arg)
            continue
        if k is ParamKind.MAND or k is ParamKind.VERB:
            if strict:
                if k is ParamKind.VERB:
                    _raise_mismatch()
                toks = _read_undelimited_strict(stream)
                out.append(
                    BoundArg(param=p, toks=tuple(toks), present=True, fid=fallback_fid)
                )
                continue
            m = stream.mark()
            ws = []
            x = _skip_ws(stream, ws, stop_on_par=stop_on_par)
            if x is None or not _fid_ok(x, fid):
                stream.rewind(m)
                matched = False
                break
            if x.kind == "lbrace":
                hit = read_group(
                    stream,
                    brace=True,
                    stop_on_par=False,
                    fid=fid,
                    unmatched_open=unmatched_open,
                )
                if hit is None:
                    stream.rewind(m)
                    matched = False
                    break
                out.append(_make_group_arg(p, hit[0], hit[1], hit[2], ws, fallback_fid))
                end = hit[2].pos[2]
            elif (
                x.kind in ("cs", "rbrace", "mathshift")
                or (x.kind == "other" and x.text == "[")
                or not allow_single_token
            ):
                stream.rewind(m)
                matched = False
                break
            else:
                stream.next()
                out.append(_make_single_arg(p, x, ws, fallback_fid))
                end = x.pos[2]
            continue
        if k in (ParamKind.OPT, ParamKind.DELIM_OPT, ParamKind.OPT_GROUP):
            op = "{" if k is ParamKind.OPT_GROUP else (p.open_ch or "[")
            cl = "}" if k is ParamKind.OPT_GROUP else (p.close_ch or "]")
            par_stop = (
                False
                if (strict or (op, cl) in (("[", "]"), ("{", "}")))
                else stop_on_par
            )
            hit_g = read_grouping(
                stream,
                op,
                cl,
                strict=strict,
                stop_on_par=par_stop,
                fid=fid,
                unmatched_open=unmatched_open,
            )
            if hit_g is None:
                if strict and p.default_toks is not None:
                    out.append(
                        BoundArg(
                            param=p,
                            toks=p.default_toks,
                            present=False,
                            fid=fallback_fid,
                        )
                    )
                else:
                    out.append(_empty_arg(p, end, fallback_fid))
            else:
                out.append(
                    _make_group_arg(
                        p, hit_g[0], hit_g[1], hit_g[2], hit_g[3], fallback_fid
                    )
                )
                end = hit_g[2].pos[2]
            continue
        if k is ParamKind.DELIM_REQ:
            hit_r = read_grouping(
                stream,
                p.open_ch,
                p.close_ch,
                strict=strict,
                stop_on_par=stop_on_par and not strict,
                fid=fid,
                unmatched_open=unmatched_open,
            )
            if hit_r is None:
                if strict and p.default_toks is not None:
                    out.append(
                        BoundArg(
                            param=p,
                            toks=p.default_toks,
                            present=False,
                            fid=fallback_fid,
                        )
                    )
                    continue
                if strict:
                    _raise_mismatch()
                matched = False
                break
            out.append(
                _make_group_arg(p, hit_r[0], hit_r[1], hit_r[2], hit_r[3], fallback_fid)
            )
            end = hit_r[2].pos[2]
            continue
        if k in (ParamKind.STAR, ParamKind.TEST):
            ch = p.test_ch or "*"
            m = stream.mark()
            ws = []
            x = (
                _skip_ws(stream, ws, stop_on_par=stop_on_par and not strict)
                if (skip_star_ws or k is ParamKind.TEST)
                else stream.peek(0)
            )
            if x is not None and _fid_ok(x, fid) and x.kind != "cs" and x.text == ch:
                stream.next()
                out.append(_make_single_arg(p, x, ws, fallback_fid))
                end = x.pos[2]
            else:
                stream.rewind(m)
                out.append(_empty_arg(p, end, fallback_fid))
            continue
        if k is ParamKind.UNTIL:
            hit_u = read_delimited(
                stream,
                p.delim_toks,
                strict=strict,
                stop_on_par=stop_on_par and not strict,
                fid=fid,
            )
            if hit_u is None:
                matched = False
                break
            inner_u, all_u = hit_u
            if p.brace_after and not _check_brace_after(stream, strict=strict):
                matched = False
                break
            cl_u = all_u[-1]
            out.append(
                BoundArg(
                    param=p,
                    toks=tuple(inner_u),
                    raw_toks=tuple(all_u),
                    present=True,
                    fid=cl_u.pos[0] if cl_u.pos[0] >= 0 else fallback_fid,
                    fs=all_u[0].pos[1],
                    fe=cl_u.pos[2],
                    cs=inner_u[0].pos[1] if inner_u else cl_u.pos[1],
                    ce=inner_u[-1].pos[2] if inner_u else cl_u.pos[1],
                )
            )
            end = cl_u.pos[2]
            continue
        if k is ParamKind.UNTIL_GROUP:
            gtoks = read_until_group(
                stream,
                strict=strict,
                stop_on_par=stop_on_par and not strict,
                fid=fid,
            )
            if gtoks is None:
                matched = False
                break
            out.append(
                BoundArg(
                    param=p,
                    toks=tuple(gtoks),
                    raw_toks=tuple(gtoks),
                    present=True,
                    fid=gtoks[0].pos[0] if gtoks else fallback_fid,
                    fs=gtoks[0].pos[1] if gtoks else end,
                    fe=gtoks[-1].pos[2] if gtoks else end,
                    cs=gtoks[0].pos[1] if gtoks else end,
                    ce=gtoks[-1].pos[2] if gtoks else end,
                )
            )
            if gtoks:
                end = gtoks[-1].pos[2]
            continue
        if strict:
            _raise_mismatch()
        matched = False
        break
    return BoundArgs(args=tuple(out), end=end, matched=matched)
