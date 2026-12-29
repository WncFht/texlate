"""SSE 事件总线：``task_events`` 落盘与内存订阅扇出。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from texlate.server.store import TERMINAL_STATUSES

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from texlate.server.store import Store

#: 队列溢出即摘除并压 _RESYNC 断流，客户端按 Last-Event-ID 重放补齐
_SUB_QUEUE_MAX = 512

#: 内存队列专用断流哨兵，不落盘不下发
_RESYNC: dict[str, Any] = {"seq": -1, "type": "_resync", "data": {}}


def _cut(q: asyncio.Queue[dict[str, Any]]) -> None:
    """清空积压压入断流哨兵（有界队列故两步必终止）。"""
    while not q.empty():
        q.get_nowait()
    q.put_nowait(_RESYNC)


def _gap_frame(
    replay: list[dict[str, Any]], last_event_id: int
) -> dict[str, Any] | None:
    """检测重放缺口并返回 ``seq=first_seq-1`` 的 ``resync`` 帧（无缺口返回 ``None``）。"""
    if not replay or last_event_id <= 0:
        return None
    first_seq = int(replay[0]["seq"])
    if first_seq <= last_event_id + 1:
        return None
    return {
        "seq": first_seq - 1,
        "type": "resync",
        "data": {"gap_after": last_event_id, "resume_from": first_seq},
    }


def _slice_after_round(
    replay: list[dict[str, Any]], last_event_id: int
) -> tuple[list[dict[str, Any]], int]:
    """冷重放（``last_event_id <= 0``）截断至最新 ``round`` 边界之后。"""
    if last_event_id > 0:
        return replay, last_event_id
    last_round = max(
        (i for i, ev in enumerate(replay) if ev["type"] == "round"),
        default=-1,
    )
    if last_round < 0:
        return replay, last_event_id
    return replay[last_round + 1 :], int(replay[last_round]["seq"])


class EventBus:
    """每任务一组 ``asyncio.Queue`` 订阅者；发布 = 落盘 + 扇出。"""

    def __init__(self, store: Store) -> None:
        """绑定 store（事件持久化走它）。"""
        self._store = store
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def publish(self, task_id: str, etype: str, data: dict[str, Any]) -> int:
        """落盘并扇出事件；``append_event`` 返回 ``0``（任务已删）时不扇出。"""
        seq = self._store.events.append_event(task_id, etype, data)
        if seq == 0:
            return 0
        subs = self._subs.get(task_id)
        if subs:
            item = {"seq": seq, "type": etype, "data": data}
            stalled: list[asyncio.Queue[dict[str, Any]]] = []
            for q in subs:
                try:
                    q.put_nowait(item)
                except asyncio.QueueFull:
                    stalled.append(q)
            for q in stalled:
                subs.discard(q)
                _cut(q)
            if not subs:
                self._subs.pop(task_id, None)
        return seq

    def subscribe(self, task_id: str) -> asyncio.Queue[dict[str, Any]]:
        """注册订阅队列（``_SUB_QUEUE_MAX`` 有界——溢出判停滞断流）。"""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_SUB_QUEUE_MAX)
        self._subs.setdefault(task_id, set()).add(q)
        return q

    def unsubscribe(self, task_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        """摘除订阅；空集顺手清键。"""
        subs = self._subs.get(task_id)
        if subs is None:
            return
        subs.discard(q)
        if not subs:
            self._subs.pop(task_id, None)

    async def stream(  # noqa: C901 -- 订阅+重放+轮次过滤+实时循环单一路径
        self, task_id: str, *, last_event_id: int = 0
    ) -> AsyncIterator[dict[str, Any]]:
        """先注册订阅再重放落盘事件：冷重放截断至最新 ``round`` 边界之后，过滤内部 ``round`` 与旧轮 ``done``。"""
        q = self.subscribe(task_id)
        delivered = last_event_id
        try:
            replay = self._store.events.events_since(task_id, delivered)
            gap = _gap_frame(replay, last_event_id)
            if gap is not None:
                yield gap
            replay, delivered = _slice_after_round(replay, delivered)
            for i, ev in enumerate(replay):
                delivered = int(ev["seq"])
                if ev["type"] == "round":
                    continue
                if ev["type"] == "done":
                    row = self._store.get(task_id)
                    terminal = row is None or row["status"] in TERMINAL_STATUSES
                    if terminal and i == len(replay) - 1:
                        yield ev
                        return  # 终态已落盘：重放即终，不进实时等待
                    continue  # 旧轮 done 帧（retry 复活/后又有新终态）——跳过
                yield ev
            row = self._store.get(task_id)
            if row is None or row["status"] in TERMINAL_STATUSES:
                # 终态但缺 done 事件（或行已删）时不空等
                return
            while True:
                ev = await q.get()
                if ev["type"] == "_resync":
                    return  # 积压溢出被摘除——客户端重连重放补齐
                seq = int(ev["seq"])
                if seq <= delivered:
                    continue
                delivered = seq
                if ev["type"] == "round":
                    continue
                yield ev
                if ev["type"] == "done":
                    return
        finally:
            self.unsubscribe(task_id, q)

    def close_all(self) -> None:
        """关停：全员压断流哨兵（唤醒 ``q.get()`` 上 parked 的生成器）再清表。"""
        for subs in self._subs.values():
            for q in subs:
                _cut(q)
        self._subs.clear()


def sse_frame(ev: dict[str, Any]) -> dict[str, Any]:
    """内部事件 dict → sse-starlette ServerSentEvent 字段。"""
    return {
        "id": str(ev["seq"]),
        "event": str(ev["type"]),
        "data": json.dumps(ev["data"], ensure_ascii=False),
    }
