"""按 running loop 对象分桶的异步客户端池（``server/http/pool.py``）。"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

__all__ = ["LoopClientPool"]


class _Aclosable(Protocol):
    """``aclose()`` 鸭形面——``httpx.AsyncClient`` / ``ChatClient`` 同签名。"""

    async def aclose(self) -> None: ...


class LoopClientPool[C: _Aclosable]:
    """按 running loop 对象分桶的 client 池（避免跨环复用与 ``id()`` 地址复用问题）。"""

    def __init__(self, factory: Callable[[], C], *, label: str) -> None:
        """存构造回调与日志前缀——``get()`` 懒建桶的输入面。"""
        self._factory = factory
        self._label = label
        self._clients: dict[asyncio.AbstractEventLoop, C] = {}

    def get(self) -> C:
        """本 running loop 的懒建 client（顺带摘除死环条目）。"""
        loop = asyncio.get_running_loop()
        for dead in [lp for lp in self._clients if lp.is_closed()]:
            del self._clients[dead]
        client = self._clients.get(loop)
        if client is None:
            client = self._factory()
            self._clients[loop] = client
        return client

    def live(self) -> list[C]:
        """存活 loop 的 client 面（死环不可关不列）。"""
        return [c for lp, c in self._clients.items() if not lp.is_closed()]

    async def aclose_current(self) -> None:
        """关**本 running loop** 的 client——ephemeral-loop 消费面收尾钩。"""
        await self._aclose_one(self._clients.pop(asyncio.get_running_loop(), None))

    async def aclose_all(self) -> None:
        """尽力关全部桶——app lifespan 收尾用（单条失败不挡其余）。"""
        while self._clients:
            await self._aclose_one(self._clients.pop(next(iter(self._clients))))

    async def _aclose_one(self, client: C | None) -> None:
        """单条 aclose 尽力而为——坏/半关连接不挡其余桶、不上浮。"""
        if client is None:
            return
        try:
            await client.aclose()
        except Exception as e:  # noqa: BLE001 -- 收尾尽力而为
            log.debug(
                "%s client aclose failed: %s: %s",
                self._label,
                type(e).__name__,
                e,
            )
