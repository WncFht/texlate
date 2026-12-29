r"""Mouth：TeX catcode 三态分词器。"""

from __future__ import annotations

import re
import string
import weakref
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import ItemsView

__all__ = [
    "CC_LETTER",
    "CC_OTHER",
    "CatTable",
    "Mouth",
    "Tok",
]

CC_ESCAPE = 0
CC_BGROUP = 1
CC_EGROUP = 2
CC_MATHSHIFT = 3
CC_ALIGNMENT = 4
CC_EOL = 5
CC_PARAMETER = 6
CC_SUPER = 7
CC_SUB = 8
CC_IGNORED = 9
CC_SPACE = 10
CC_LETTER = 11
CC_OTHER = 12
CC_ACTIVE = 13
CC_COMMENT = 14
CC_INVALID = 15

_CODE_TO_KIND = {
    CC_BGROUP: "lbrace",
    CC_EGROUP: "rbrace",
    CC_MATHSHIFT: "mathshift",
    CC_PARAMETER: "param",
    CC_LETTER: "letter",
    CC_ACTIVE: "active",
    CC_OTHER: "other",
    CC_SUPER: "other",
    CC_SUB: "other",
    CC_ALIGNMENT: "other",
}

# 状态：S=吸空白，M=行中，N=行首
_S = 1
_M = 2
_N = 4

_LETTERS = string.ascii_letters


@dataclass(slots=True)
class Tok:
    r"""TeX token；展开产物 ``gen>0`` 时 ``origin`` 指向最外层调用点。"""

    kind: str
    text: str
    pos: tuple[int, int, int]
    gen: int = 0
    origin: tuple[int, int, int] | None = None
    xprotect: bool = False

    @property
    def src(self) -> tuple[int, int, int]:
        """返回 splice 坐标（展开产物取调用点）。"""
        return self.origin or self.pos

    def __str__(self) -> str:
        r"""返回调试表面文本。"""
        return "\\" + self.text if self.kind == "cs" else self.text


class CatTable:
    r"""支持组作用域 undo 栈的 catcode 表（底帧写入即全局写）。"""

    _MISSING = -1

    def __init__(self) -> None:
        """初始化默认 TeX catcode 表。"""
        m: dict[str, int] = {}
        m["\\"] = CC_ESCAPE
        m["{"] = CC_BGROUP
        m["}"] = CC_EGROUP
        m["$"] = CC_MATHSHIFT
        m["&"] = CC_ALIGNMENT
        m["\n"] = CC_EOL
        m["#"] = CC_PARAMETER
        m["^"] = CC_SUPER
        m["_"] = CC_SUB
        m["\x00"] = CC_IGNORED
        for c in " \t\r\f":
            m[c] = CC_SPACE
        for c in _LETTERS:
            m[c] = CC_LETTER
        m["~"] = CC_ACTIVE
        m["%"] = CC_COMMENT
        self._m = m
        self._undo: list[dict[str, int]] = []
        self._v = 0  # 内容版本钟，供派生正则缓存失效

    @property
    def version(self) -> int:
        """内容版本钟。"""
        return self._v

    def items(self) -> ItemsView[str, int]:
        """返回已登记 ``(字符, catcode)`` 视图。"""
        return self._m.items()

    def code(self, ch: str) -> int:
        """查 catcode；未登记字符返回 ``CC_OTHER``。"""
        return self._m.get(ch, CC_OTHER)

    def set(self, ch: str, code: int) -> None:
        r"""设置字符 catcode；组内首写记入 undo 帧。"""
        if self._undo:
            frame = self._undo[-1]
            if ch not in frame:
                frame[ch] = self._m.get(ch, self._MISSING)
        self._m[ch] = code
        self._v += 1

    def push(self) -> None:
        r"""开新组 undo 帧。"""
        self._undo.append({})

    def pop(self) -> None:
        """关闭并回放当前组 undo 帧。"""
        if not self._undo:
            return
        frame = self._undo.pop()
        if frame:
            self._v += 1
        for ch, old in frame.items():
            if old == self._MISSING:
                self._m.pop(ch, None)
            else:
                self._m[ch] = old


# 仅收录表面文本恒等于原字符的 catcode（剔除 CC_ACTIVE 防未来可展开）
_RUN_CATCODES = frozenset(
    {CC_LETTER, CC_OTHER, CC_SUPER, CC_SUB, CC_ALIGNMENT, CC_PARAMETER}
)
_RUN_RX_CACHE: weakref.WeakKeyDictionary[CatTable, tuple[int, re.Pattern[str]]] = (
    weakref.WeakKeyDictionary()
)


def _text_run_rx(cats: CatTable) -> re.Pattern[str]:
    ent = _RUN_RX_CACHE.get(cats)
    ver = cats.version
    if ent is not None and ent[0] == ver:
        return ent[1]
    dead = "".join(sorted(ch for ch, c in cats.items() if c not in _RUN_CATCODES))
    rx = re.compile("[^" + re.escape(dead) + "]+(?: [^" + re.escape(dead) + "]+)*")
    _RUN_RX_CACHE[cats] = (ver, rx)
    return rx


class Mouth:
    r"""单输入源的字符→token 机（``tokbuf`` 先空先出）。"""

    def __init__(
        self, text: str, file_id: int = 0, cats: CatTable | None = None
    ) -> None:
        """初始化输入源；``cats`` 为空时新建默认表。"""
        self.buf = text
        self.i = 0
        self.file_id = file_id
        self.cats = cats if cats is not None else CatTable()
        self.state = _N
        self.tokbuf: deque[Tok] = deque()
        self._prev_kind = ""  # 仅跟踪流产出 token，用于 eol_par 去重

    @classmethod
    def from_tokens(
        cls, toks: list[Tok], cats: CatTable | None = None, file_id: int = -1
    ) -> Mouth:
        """构造纯 token 输入源。"""
        m = cls("", file_id=file_id, cats=cats)
        m.tokbuf.extend(toks)
        return m

    def push_tokens(self, toks: list[Tok]) -> None:
        """将 token 逆序压入 ``tokbuf`` 左端。"""
        if toks:
            self.tokbuf.extendleft(reversed(toks))

    def resync(self, pos: int, keep: list[Tok]) -> None:
        r"""逐字区跳读后复位游标与状态（``i`` 单调前进）。"""
        self.i = max(self.i, pos)
        self.state = _M
        self._prev_kind = ""
        self.tokbuf.clear()
        self.tokbuf.extend(keep)

    def skip_text(self, end: int) -> None:
        r"""纯文本 run 快进游标（要求调用方保证 ``tokbuf`` 为空）。"""
        self.i = max(self.i, end)
        self.state = _M

    def __iter__(self) -> Mouth:
        """返回自身迭代器。"""
        return self

    def __next__(self) -> Tok:
        """产下一枚 token，耗尽时抛 ``StopIteration``。"""
        t = self.next()
        if t is None:
            raise StopIteration
        return t

    def next(self) -> Tok | None:  # noqa: C901, PLR0911, PLR0912 -- 三态机分支平铺
        r"""产下一枚 token；源尽返回 ``None``。"""
        buf, n = self.buf, len(self.buf)
        while True:
            if self.tokbuf:
                return self.tokbuf.popleft()
            if self.i >= n:
                return None
            c = buf[self.i]
            self.i += 1
            code = self.cats.code(c)
            pos = (self.file_id, self.i - 1, self.i)

            if code in (CC_IGNORED, CC_INVALID):
                continue

            if code in (CC_LETTER, CC_OTHER, CC_SUPER, CC_SUB, CC_ALIGNMENT):
                self.state = _M
                t = Tok(_CODE_TO_KIND.get(code, "other"), c, pos)
                self._prev_kind = t.kind
                return t

            if code == CC_SPACE:
                if self.state in (_S, _N):
                    continue
                self.state = _S
                t = Tok("space", " ", pos)
                self._prev_kind = t.kind
                return t

            if code == CC_EOL:
                if self.state == _S:
                    self.state = _N
                    continue
                if self.state == _M:
                    self.state = _N
                    t = Tok("space", " ", pos)
                    self._prev_kind = t.kind
                    return t
                if self._prev_kind == "eol_par":
                    continue
                t = Tok("eol_par", c, pos)
                self._prev_kind = t.kind
                return t

            if code == CC_COMMENT:
                k = buf.find("\n", self.i)
                self.i = n if k < 0 else k + 1
                self.state = _N
                continue

            if code == CC_ESCAPE:
                t = self._read_escape()
                if t is None:
                    continue
                self._prev_kind = t.kind
                return t

            if code == CC_ACTIVE:
                self.state = _M
                t = Tok("active", c, pos)
                self._prev_kind = t.kind
                return t

            self.state = _M
            t = Tok(_CODE_TO_KIND.get(code, "other"), c, pos)
            self._prev_kind = t.kind
            return t

    def _read_escape(self) -> Tok | None:
        buf, n = self.buf, len(self.buf)
        start = self.i - 1
        self.state = _M
        while self.i < n:
            c = buf[self.i]
            self.i += 1
            code = self.cats.code(c)
            if code in (CC_IGNORED, CC_INVALID):
                continue
            break
        else:
            return Tok("cs", "", (self.file_id, start, self.i))
        if code == CC_LETTER:
            j = self.i
            while j < n and self.cats.code(buf[j]) == CC_LETTER:
                j += 1
            name = buf[self.i - 1 : j]
            self.i = j
            self.state = _S
            return Tok("cs", name, (self.file_id, start, j))
        if code == CC_EOL:
            self.state = _S
            return Tok("space", " ", (self.file_id, start, self.i))
        if c in _LETTERS:
            self.state = _S
        return Tok("cs", c, (self.file_id, start, self.i))
