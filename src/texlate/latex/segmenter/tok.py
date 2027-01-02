r"""``latex/segmenter/tok``: token 源协议与子扫固定队列源。"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from texlate.latex.gullet import ScopeMacroTable
    from texlate.latex.mouth import Mouth, Tok

_TEXT_RUN_HEADS = frozenset({"letter", "other", "param", "active"})


class TokenSource(Protocol):
    r"""分段器输入源协议（``Gullet`` 或 ``_ListSource``）。"""

    @property
    def macros(self) -> ScopeMacroTable | None:
        """当前宏表。"""
        ...

    pop_seq: int
    push_seq: int
    unmatched_open: set[tuple[tuple[int, int, int], int]] | None
    eof_pops: bool

    def next_expanded(self) -> Tok | None:
        """拉取下一枚展开后 token。"""
        ...

    def read(self) -> Tok | None:
        """原始拉取（不展开）。"""
        ...

    def unread(self, toks: list[Tok]) -> None:
        """回插到队首。"""
        ...

    def skip_past(self, fid: int, end: int, /) -> bool:
        """将 ``fid`` 源对齐到 ``end``。"""
        ...

    def scope_push(self) -> None:
        """组开回报。"""
        ...

    def scope_pop(self) -> None:
        """组闭回报。"""
        ...

    def live_inputs(self) -> list[Mouth] | None:
        """返回 live 输入栈快照。"""
        ...

    def env_sig(self, target: str) -> frozenset:
        """返回 target 环境端点宏签名。"""
        ...

    def input_expand(self, t: Tok, /) -> tuple[bool, Tok | None]:
        r"""前瞻分支展开 ``\input`` 族。"""
        ...

    def text_run_end(self, t: Tok, files: list[str]) -> int | None:
        """返回连续文本 run 末位快扫结果。"""
        ...


class _ListSource:
    """``in_arg`` 子扫用的固定 token 队列源。"""

    macros: ScopeMacroTable | None = None
    pop_seq = 0
    push_seq = 0
    eof_pops = False

    def __init__(self, toks: list[Tok]) -> None:
        """持有待发 token 队列。"""
        self._q = deque(toks)
        self.unmatched_open: set[tuple[tuple[int, int, int], int]] = set()

    def next_expanded(self) -> Tok | None:
        """队首出队。"""
        return self._q.popleft() if self._q else None

    def read(self) -> Tok | None:
        """同 ``next_expanded``。"""
        return self.next_expanded()

    def unread(self, toks: list[Tok]) -> None:
        """保序回插队首。"""
        self._q.extendleft(reversed(toks))

    def skip_past(self, fid: int, end: int) -> bool:
        """丢弃 ``end`` 前的队首残余 token。"""
        while self._q and self._q[0].pos[0] == fid and self._q[0].pos[2] <= end:
            self._q.popleft()
        return True

    def scope_push(self) -> None:
        """回放源无展开态。"""

    def scope_pop(self) -> None:
        """回放源无展开态。"""

    def live_inputs(self) -> list[Mouth] | None:
        """回放源无 Mouth 栈。"""
        return None

    def env_sig(self, target: str) -> frozenset:
        """固定队列无需宏签名失效。"""
        del target
        return frozenset()

    def input_expand(self, t: Tok) -> tuple[bool, Tok | None]:
        """回放源无展开能力。"""
        del t
        return False, None

    def text_run_end(self, t: Tok, files: list[str]) -> int | None:
        """合并队首连续 ``gen==0`` 文本 token 并返回末位。"""
        fid, _a, end = t.pos
        q = self._q
        kinds = _TEXT_RUN_HEADS | {"space"}
        i, n = 0, len(q)
        while i < n:
            nxt = q[i]
            if (
                nxt.gen != 0
                or nxt.kind not in kinds
                or nxt.pos[0] != fid
                or nxt.pos[1] != end
            ):
                break
            if nxt.kind == "space":
                n2 = q[i + 1] if i + 1 < n else None
                if (
                    files[fid][nxt.pos[1] : nxt.pos[2]] != " "
                    or n2 is None
                    or n2.gen != 0
                    or n2.kind not in _TEXT_RUN_HEADS
                    or n2.pos[0] != fid
                    or n2.pos[1] != nxt.pos[2]
                ):
                    break
            end = nxt.pos[2]
            i += 1
        for _ in range(i):
            q.popleft()
        return end if end > t.pos[2] else None
