"""pipeline 结果账本域：``_FatalLedger`` + skip/直通落形 + 双档收账辅助。

扁平无状态函数取代旧 ``_XlatLedger`` mixin（消除假 ``TYPE_CHECKING`` 桩）。
普通 ``Exception`` 记 log 续走、``BaseException`` 收进 ``_FatalLedger`` 由
``_drain``/``run()`` 序章尾重抛，防 worker 死亡导致 ``queue.join()`` 死锁。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from texlate.xlat.pipeline.types import ChunkResult
from texlate.xlat.validate.veto import apply_veto

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from texlate.core.models import ChunkIn

log = logging.getLogger(__name__)


class _FatalLedger:
    """``BaseException`` 收账本——双档网的致命档归集位。

    普通 ``Exception`` 逐点 log 续走；``BaseException``（KI/SE/GE）收进本账
    绝不外泄——逃逸即杀 worker → ``queue.join()`` 死锁。消费约定：
    ``bool(fatal)`` 为「已挂」判据，``raise_first`` 在收敛位重抛首笔。
    """

    __slots__ = ("_items",)

    def __init__(self) -> None:
        self._items: list[BaseException] = []

    def append(self, exc: BaseException) -> None:
        """收一笔致命异常。"""
        self._items.append(exc)

    def raise_first(self) -> None:
        """重抛首笔——收敛位唯一出口；空账无操作。"""
        if self._items:
            raise self._items[0]

    def __bool__(self) -> bool:
        return bool(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[BaseException]:
        return iter(self._items)


def make_skip_result(
    c: ChunkIn, reason: str, batch_id: str = "", *, kind: str = ""
) -> ChunkResult:
    """失败回退原文——不阻塞整批。``kind`` 记失败成因。"""
    return ChunkResult(
        chunk_id=c.chunk_id,
        source=c.content,
        translation=c.content,
        kind=c.kind,
        status="skipped",
        batch_id=batch_id,
        skip_reason=reason,
        error_kind=kind,
    )


def make_passthrough_result(
    c: ChunkIn, *, warnings: list[str] | None = None
) -> ChunkResult:
    """zh≡src 直通结果——placeholder_only、非词法块与 ``[[BIB_`` 文献域共用落形。"""
    return ChunkResult(
        chunk_id=c.chunk_id,
        source=c.content,
        translation=c.content,
        kind=c.kind,
        status="ok",
        warnings=warnings or [],
    )


def ledger_call(
    fatal: _FatalLedger,
    r: ChunkResult,
    name: str,
    fn: Callable[[ChunkResult], object],
) -> None:
    """账本调用统一双档网：``Exception`` 记日志续走，``BaseException`` 入 ``fatal``。"""
    try:
        fn(r)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("%s failed for %s", name, r.chunk_id)
    except BaseException as e:
        log.exception("%s crashed fatally for %s", name, r.chunk_id)
        fatal.append(e)


def ledger_veto(fatal: _FatalLedger, r: ChunkResult) -> None:
    """直连 ``xlat.validate.apply_veto`` 的账本收口。"""
    ledger_call(fatal, r, "validate veto", apply_veto)
