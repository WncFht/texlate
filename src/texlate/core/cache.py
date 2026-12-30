"""线程安全有界 LRU（可选 TTL）缓存（``core/cache.py``）。"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

__all__ = ["LruTtlCache"]


class LruTtlCache[K, V]:
    """``key → (expires_monotonic | None, value)``，容量有界 LRU 淘汰，线程安全。"""

    def __init__(self, *, max_entries: int, ttl: float | None = None) -> None:
        """``max_entries`` 为最大容量；``ttl`` 为过期秒数（``None`` 表示仅按容量淘汰）。"""
        self.max_entries = max_entries
        self.ttl = ttl
        self._d: OrderedDict[K, tuple[float | None, V]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: K) -> V | None:
        """命中返值并移至队尾；缺席或过期返 ``None``（顺手摘除）。"""
        with self._lock:
            hit = self._d.get(key)
            if hit is None:
                return None
            exp, val = hit
            if exp is not None and exp < time.monotonic():
                self._d.pop(key, None)
                return None
            self._d.move_to_end(key)
            return val

    def put(self, key: K, val: V) -> None:
        """写入并移至队尾，超出 ``max_entries`` 逐出最久未使用项。"""
        exp = None if self.ttl is None else time.monotonic() + self.ttl
        with self._lock:
            self._d[key] = (exp, val)
            self._d.move_to_end(key)
            while len(self._d) > self.max_entries:
                self._d.popitem(last=False)

    def clear(self) -> None:
        """清空全部缓存条目。"""
        with self._lock:
            self._d.clear()

    def __len__(self) -> int:
        """返回当前缓存条目数。"""
        with self._lock:
            return len(self._d)
