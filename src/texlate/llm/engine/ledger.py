"""pipeline 结果账本辅助：致命异常归集与 skip/直通落形。"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from texlate.llm.types import ChunkResult
from texlate.llm.validate import apply_veto

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from texlate.core.models import ChunkIn

log = logging.getLogger(__name__)


class _FatalLedger:
    """归集 worker 内的 ``BaseException`` 并在收敛点重抛，防 worker 死亡致 ``queue.join()`` 死锁。"""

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


def ledger_veto(fatal: _FatalLedger, r: ChunkResult, *, domain: str = "latex") -> None:
    """直连 ``llm.validate.apply_veto`` 的账本收口。"""
    ledger_call(fatal, r, "validate veto", lambda res: apply_veto(res, domain=domain))
