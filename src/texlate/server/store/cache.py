"""``translation_cache`` 表仓储与命中计数聚合（缓冲由 ``Store`` 持有）。"""

from __future__ import annotations

import sqlite3
import time
from typing import TYPE_CHECKING

from texlate.server.store.common import _qmarks, _Repo

if TYPE_CHECKING:
    from collections.abc import Iterable

    from texlate.server.store import Store


class CacheRepo(_Repo):
    """``translation_cache`` 表仓储，持有对共享命中计数缓冲的引用。"""

    #: 纯命中不触发批写时按 distinct-key 数量兜底刷盘
    _CACHE_HIT_FLUSH = 64

    #: 留余量给 SQLITE_MAX_VARIABLE_NUMBER (999)
    _IN_BATCH = 500

    def __init__(self, store: Store, hits: dict[str, int]) -> None:
        """保存所属 ``Store`` 引用与共享命中计数缓冲。"""
        super().__init__(store)
        self._hits = hits

    def count_hit(self, key: str) -> None:
        """命中计数 +1；distinct-key 达 ``_CACHE_HIT_FLUSH`` 时兜底落盘。"""
        self._hits[key] = self._hits.get(key, 0) + 1
        if len(self._hits) >= self._CACHE_HIT_FLUSH:
            self._drain_cache_hits()

    def cache_get(self, key: str) -> str | None:
        """段级缓存读；命中记 hit_count/last_hit_at（聚合批量落）。"""
        row = self.conn.execute(
            "SELECT translation FROM translation_cache WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        self.count_hit(key)
        return str(row["translation"])

    def cache_get_many(self, keys: Iterable[str]) -> dict[str, str]:
        """分批 ``IN`` 预载缓存（不计 ``hit_count``，留给消费点单发记账）。"""
        keys = list(keys)
        out: dict[str, str] = {}
        for i in range(0, len(keys), self._IN_BATCH):
            batch = keys[i : i + self._IN_BATCH]
            rows = self.conn.execute(
                "SELECT key, translation FROM translation_cache"  # noqa: S608 -- 占位符批查，值全参数化
                f" WHERE key IN ({_qmarks(batch)})",
                batch,
            ).fetchall()
            for r in rows:
                out[str(r["key"])] = str(r["translation"])
        return out

    def cache_contains(self, key: str) -> bool:
        """存在性探测（不记 hit_count——``SegmentCache.__contains__`` 同语义）。"""
        row = self.conn.execute(
            "SELECT 1 FROM translation_cache WHERE key = ?", (key,)
        ).fetchone()
        return row is not None

    def cache_delete(self, key: str) -> bool:
        """毒条目摘除（``del cache[key]`` 语义面）→ 是否删到行。"""
        cur = self.conn.execute("DELETE FROM translation_cache WHERE key = ?", (key,))
        return cur.rowcount > 0

    def cache_put_batch(self, cache_puts: list[tuple[str, str, str, str]]) -> None:
        """经可重入 ``_tx()`` 批量 upsert；主键冲突时保留原 ``hit_count`` 与 ``created_at``。"""
        if not cache_puts:
            return
        now = time.time()
        with self._tx() as conn:
            conn.executemany(
                "INSERT INTO translation_cache"
                " (key, translation, model, target_lang, hit_count,"
                "  created_at, last_hit_at) VALUES (?,?,?,?,0,?,?)"
                " ON CONFLICT(key) DO UPDATE SET"
                " translation = excluded.translation,"
                " model = excluded.model,"
                " target_lang = excluded.target_lang,"
                " last_hit_at = excluded.last_hit_at",
                [
                    (key, translation, model, lang, now, now)
                    for key, translation, model, lang in cache_puts
                ],
            )

    def flush_puts(self, cache_puts: list[tuple[str, str, str, str]]) -> None:
        """在独立事务中提交一批段缓存写入（供 resid_sweep/logfix/retranslate 阶段落盘）。"""
        if not cache_puts:
            return
        with self._tx():
            self.cache_put_batch(cache_puts)
            self._flush_cache_hits()

    def prune_step(
        self,
        *,
        max_age_days: int = 90,
        max_rows: int = 100_000,
        batch_size: int = 1000,
    ) -> int:
        """单事务分块淘汰最多 ``batch_size`` 条过期或超容的 ``translation_cache`` 记录。"""
        if batch_size <= 0:
            msg = f"batch_size must be positive, got {batch_size}"
            raise ValueError(msg)
        removed = 0
        with self._tx() as conn:
            if max_age_days > 0:
                cutoff = time.time() - max_age_days * 86400
                cur = conn.execute(
                    "DELETE FROM translation_cache WHERE key IN ("
                    "  SELECT key FROM translation_cache"
                    "  WHERE last_hit_at < ?"
                    "  LIMIT ?"
                    ")",
                    (cutoff, batch_size),
                )
                removed += cur.rowcount
            remaining = batch_size - removed
            if max_rows > 0 and remaining > 0:
                total = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM translation_cache"
                    ).fetchone()["c"]
                )
                excess = total - max_rows
                if excess > 0:
                    cur = conn.execute(
                        "DELETE FROM translation_cache WHERE key IN ("
                        "  SELECT key FROM translation_cache"
                        "  ORDER BY last_hit_at ASC LIMIT ?"
                        ")",
                        (min(excess, remaining),),
                    )
                    removed += cur.rowcount
        return removed

    def prune(
        self,
        *,
        max_age_days: int = 90,
        max_rows: int = 100_000,
        batch_size: int = 1000,
    ) -> int:
        """按过期天数与总行数上限分批淘汰 ``translation_cache`` 旧条目，返回删除总行数。"""
        total_removed = 0
        while True:
            step = self.prune_step(
                max_age_days=max_age_days,
                max_rows=max_rows,
                batch_size=batch_size,
            )
            total_removed += step
            if step == 0:
                break
        return total_removed

    def _flush_cache_hits(self) -> None:
        """挂起命中记账 executemany——不另启外层事务，骑调用方事务。"""
        if not self._hits:
            return
        now = time.time()
        self.conn.executemany(
            "UPDATE translation_cache SET hit_count = hit_count + ?,"
            " last_hit_at = ? WHERE key = ?",
            [(n, now, k) for k, n in self._hits.items()],
        )
        self._hits.clear()

    def _drain_cache_hits(self) -> None:
        """在独立事务内刷盘命中记账；失败静默回滚——命中计数丢得起不炸热环。"""
        if not self._hits:
            return
        try:
            with self._tx():
                self._flush_cache_hits()
        except sqlite3.Error:
            pass
