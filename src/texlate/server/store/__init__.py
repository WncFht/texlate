"""SQLite 任务库（2026-09-15-web-layer.md §3.2 DDL + §3.3 状态机 + §3.4 断点恢复）。

单写者连接：所有写走创建线程（uvicorn loop 线程），
``PRAGMA journal_mode=WAL; busy_timeout=5000; synchronous=NORMAL``。
``task_events`` 落盘即 SSE 重放凭据（``Last-Event-ID`` → ``events_since``）。

包布局：``_common`` 持 DDL/迁移/状态机枚举单源；``_tasks``/``_chunks``/
``_files``/``_cache``/``_events``/``_usage``/``_kept`` 七个聚合 repo 共享门面同一
连接（构造只回指 Store，conn 惰性经 ``store.conn`` 取）。``Store`` 持
连接生命周期、跨聚合编排（``flush_chunk_batch``/``snapshot``；retention
淘汰序/剪停判定单源 ``_common._retention_drop_order``，生产面
``app._sweep_delete`` 持行）以及全量显式强类型委托方法。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import TYPE_CHECKING, Any

from texlate.pipeline.config import row_json
from texlate.server.store._cache import CacheRepo
from texlate.server.store._chunks import ChunkRepo
from texlate.server.store._common import (
    _COLUMN_MIGRATIONS,
    _POST_DDL,
    _SNAPSHOT_OPTS_DROP,
    _UNSET,
    ACTIVE_STATUSES,
    CHUNKS_PAGE_MAX,
    DDL,
    ERROR_CODES,
    EVENT_CAP,
    RETRYABLE_FROM,
    STAGES,
    TERMINAL_STATUSES,
    StoreError,
    TransitionError,
    new_task_id,
    slim_task_dir,
    valid_task_id,
)
from texlate.server.store._events import EventRepo
from texlate.server.store._files import FileRepo
from texlate.server.store._kept import KeptRepo
from texlate.server.store._tasks import TaskRepo
from texlate.server.store._usage import UsageRepo

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

__all__ = [
    "ACTIVE_STATUSES",
    "CHUNKS_PAGE_MAX",
    "DDL",
    "ERROR_CODES",
    "EVENT_CAP",
    "RETRYABLE_FROM",
    "STAGES",
    "TERMINAL_STATUSES",
    "Store",
    "StoreError",
    "TransitionError",
    "new_task_id",
    "row_json",
    "slim_task_dir",
    "valid_task_id",
]


class Store:
    """单写者 SQLite 封装 + 聚合 repo 组合门面。``open()`` 必须在 loop 线程调一次。"""

    def __init__(self, path: Path) -> None:
        """Path = texlate.db 路径（父目录由调用方建）。"""
        self.path = path
        self._conn: sqlite3.Connection | None = None
        #: 段缓存命中记账缓冲 ``{key: 待加次数}``——``cache_get`` 不逐命中
        #: commit（翻译热环每命中一 fsync 划不来），聚合后由
        #: ``flush_chunk_batch`` 事务顺带落 / 兜底阈值 / ``close`` 冲刷。
        self._cache_hits: dict[str, int] = {}
        self._tasks = TaskRepo(self)
        self._chunks = ChunkRepo(self)
        self._files = FileRepo(self)
        self._cache = CacheRepo(self, self._cache_hits)
        self._events = EventRepo(self)
        self._usage = UsageRepo(self)
        self._kept = KeptRepo(self)

    # ------------------------------------------------------------ 连接

    def open(self) -> None:
        """建连 + DDL 幂等执行。重复调用安全。"""
        if self._conn is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(DDL)
        self._migrate(conn)
        self._conn = conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """列级迁移 + 迁移列索引：探测缺失才 ALTER/回填（幂等）。"""
        for table, column, ddl, backfill in _COLUMN_MIGRATIONS:
            cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                conn.execute(ddl)
                if backfill is not None:
                    conn.execute(backfill)
        conn.executescript(_POST_DDL)
        conn.commit()

    def close(self) -> None:
        """关连接——挂起的缓存命中记账先尽力落盘（丢得起，不炸关停）。"""
        if self._conn is None:
            return
        self._drain_cache_hits()
        conn, self._conn = self._conn, None
        conn.close()

    @property
    def conn(self) -> sqlite3.Connection:
        """已开连接；未 open 直接断言（内部约定，非用户输入）。"""
        assert self._conn is not None  # noqa: S101 -- open() 前置是类内契约
        return self._conn

    # ------------------------------------------------------------ 跨聚合编排

    def flush_chunk_batch(
        self,
        task_id: str,
        updates: list[tuple[str, dict[str, Any]]],
        cache_puts: list[tuple[str, str, str, str]],
        counters: dict[str, int],
    ) -> None:
        """块级落盘事务（§3.4.2）：chunk 更新 + 段缓存写入 + 计数器一笔。

        ``updates``: [(chunk_id, {status, translation, error_code, attempts})]
        ``cache_puts``: [(key, translation, model, target_lang)]
        """
        conn = self.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            for chunk_id, fields in updates:
                self.update_chunk(task_id, chunk_id, fields)
            self.cache_put_batch(cache_puts)
            self._flush_cache_hits()
            self._set_fields(
                task_id,
                {
                    "total_chunks": counters.get("total", 0),
                    "done_chunks": counters.get("done", 0),
                    "cached_chunks": counters.get("cached", 0),
                    "failed_chunks": counters.get("failed", 0),
                    "tokens": counters.get("tokens", 0),
                    "progress": counters.get("progress", 0),
                },
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def update_chunk_and_recount(  # noqa: PLR0913 -- atomic single-chunk update + recount
        self,
        task_id: str,
        chunk_id: str,
        fields: dict[str, Any],
        *,
        cached: int,
        tokens: int,
        progress: int,
    ) -> dict[str, int]:
        """Update one chunk row, recount ``chunks`` post-update, and persist ``tasks`` counters atomically."""
        conn = self.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            self.update_chunk(task_id, chunk_id, fields)
            counts = self.chunk_counts(task_id)
            self._set_fields(
                task_id,
                {
                    "total_chunks": counts["total"],
                    "done_chunks": counts["done"],
                    "cached_chunks": cached,
                    "failed_chunks": counts["failed"],
                    "tokens": tokens,
                    "progress": progress,
                },
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return counts

    @staticmethod
    def _prepare_revision_files(
        files: Mapping[str, Mapping[str, Any] | str], data_dir: Path | None
    ) -> list[tuple[str, str, int | None, str | None]]:
        prepared: list[tuple[str, str, int | None, str | None]] = []
        for kind, spec in files.items():
            if isinstance(spec, str):
                path, size, sha = spec, None, None
            else:
                path = str(spec["path"])
                size = spec.get("bytes")
                sha = spec.get("sha256")
            if size is None and sha is None and data_dir is not None:
                full = data_dir / path
                if full.is_file():
                    blob = full.read_bytes()
                    size = len(blob)
                    sha = hashlib.sha256(blob).hexdigest()
            prepared.append((str(kind), path, size, sha))
        return prepared

    def publish_revision(  # noqa: PLR0913 -- atomic revision publish contract
        self,
        task_id: str,
        rev: int,
        engine: str | None,
        files: Mapping[str, Mapping[str, Any] | str],
        *,
        data_dir: Path | None = None,
        remove_kinds: tuple[str, ...] = (),
    ) -> dict[str, dict[str, Any]]:
        """Single-transaction atomic revision publish: upsert ``files`` + flip ``tasks.published_rev``.

        Either all revision file pointers AND ``tasks.published_rev``/``published_engine``
        commit together, or the entire transaction rolls back — zero split-brain.
        """
        prepared = self._prepare_revision_files(files, data_dir)

        now = time.time()
        conn = self.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute(
                "SELECT 1 FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            found = exists is not None
            if not found:
                conn.rollback()
            else:
                for stale_kind in remove_kinds:
                    if stale_kind not in files:
                        conn.execute(
                            "DELETE FROM files WHERE task_id = ? AND kind = ?",
                            (task_id, stale_kind),
                        )
                for kind, path, size, sha in prepared:
                    conn.execute(
                        "INSERT INTO files (task_id, kind, path, bytes, sha256, rev, created_at)"
                        " VALUES (?,?,?,?,?,?,?)"
                        " ON CONFLICT(task_id, kind) DO UPDATE SET"
                        " path=excluded.path, bytes=excluded.bytes,"
                        " sha256=excluded.sha256, rev=excluded.rev, created_at=excluded.created_at",
                        (task_id, kind, path, size, sha, int(rev), now),
                    )
                conn.execute(
                    "UPDATE tasks SET published_rev = ?, published_engine = ?, updated_at = ?"
                    " WHERE id = ?",
                    (int(rev), engine, now, task_id),
                )
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        if not found:
            msg = f"task not found: {task_id}"
            raise StoreError(msg)

        return {
            kind: {
                "path": path,
                "bytes": size,
                "sha256": sha,
                "rev": int(rev),
                "created_at": now,
            }
            for kind, path, size, sha in prepared
        }

    # ------------------------------------------------------------ snapshot

    def snapshot(self, task_id: str, *, artifacts: dict[str, str]) -> dict[str, Any]:
        """§2.2 snapshot schema：任务行 + counters + error + artifacts + last_seq。"""
        row = self.get(task_id)
        if row is None:
            return {}
        # error_json 列可经直写腐化——坏 JSON/非 dict 按「无错」None 收，
        # 不许单格坏值 500 掉 SSE bootstrap 端点（row_json 同款容错口径）
        error_raw = row.get("error_json")
        try:
            err_obj = json.loads(error_raw) if error_raw else None
        except json.JSONDecodeError:
            err_obj = None
        error = err_obj if isinstance(err_obj, dict) else None
        snap: dict[str, Any] = {
            "task_id": row["id"],
            "kind": row["kind"],
            "status": row["status"],
            "progress": int(row["progress"]),
            "message": row["message"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "counters": {
                "total": int(row["total_chunks"]),
                "done": int(row["done_chunks"]),
                "cached": int(row["cached_chunks"]),
                "failed": int(row["failed_chunks"]),
                "tokens": int(row["tokens"]),
            },
            "warnings": self._warnings(task_id),
            "error": error,
            "artifacts": artifacts,
            "published_rev": int(row.get("published_rev") or 0),
            "last_seq": self.last_seq(task_id),
        }
        if row.get("published_engine"):
            snap["published_engine"] = row["published_engine"]
        usage = self.usage_for(task_id)
        if usage is not None:
            snap["usage"] = usage
        if row["stage"]:
            snap["stage"] = row["stage"]
        for opt_key, snap_key in (
            ("title", "title"),
            ("arxiv_id", "arxiv_id"),
            ("target_lang", "target_lang"),
            ("model", "model"),
        ):
            if row.get(opt_key):
                snap[snap_key] = row[opt_key]
        if row["status"] == "queued":
            # 排队位次（1 基）= queued_rows 序（created_at,id 升序）内位置；
            # header 凭证行不进 replay 队列（queued_rows 排除口径）——
            # 不在序内的行字段缺席而非 null（前端按「字段缺席」渲染）
            ids = [str(r["id"]) for r in self.queued_rows()]
            if task_id in ids:
                snap["queue_position"] = ids.index(task_id) + 1
        self._snapshot_user_fields(row, snap)
        return snap

    @staticmethod
    def _snapshot_user_fields(row: dict[str, Any], snap: dict[str, Any]) -> None:
        """用户入参 options/glossary 回显（前端 try-html/克隆任务透传源）。

        内部审计键（share/reuse_hit/engine_resolved 等 worker 写入面）与
        一次性 idempotency_key 不回显：传过去会污染新任务的 dedup/对账面。
        """
        opts = row_json(row, "options_json")
        user_opts = {k: v for k, v in opts.items() if k not in _SNAPSHOT_OPTS_DROP}
        if user_opts:
            snap["options"] = user_opts
        cfg = row_json(row, "config_json")
        if cfg.get("glossary"):
            snap["glossary"] = cfg["glossary"]

    # ------------------------------------------------------------ TaskRepo delegation

    def create_task(  # noqa: PLR0913 -- mirrors TaskRepo.create_task
        self,
        *,
        task_id: str,
        kind: str,
        target_lang: str,
        model: str,
        arxiv_id: str | None = None,
        source_name: str = "",
        title: str = "",
        config: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        auth_source: str = "none",
        tenant: str = "local",
        cache_key: str | None = None,
    ) -> dict[str, Any]:
        """Insert a queued task row."""
        return self._tasks.create_task(
            task_id=task_id,
            kind=kind,
            target_lang=target_lang,
            model=model,
            arxiv_id=arxiv_id,
            source_name=source_name,
            title=title,
            config=config,
            options=options,
            auth_source=auth_source,
            tenant=tenant,
            cache_key=cache_key,
        )

    def get(self, task_id: str) -> dict[str, Any] | None:
        """Fetch task row by ID."""
        return self._tasks.get(task_id)

    def _list_tasks_all(
        self, tenant: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        return self._tasks._list_tasks_all(tenant, status)  # noqa: SLF001

    def list_tasks_page(
        self,
        tenant: str,
        *,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[sqlite3.Row], int]:
        """Return paginated task rows and total count for ``tenant``."""
        return self._tasks.list_tasks_page(
            tenant, status=status, limit=limit, offset=offset
        )

    def find_active_by_cache_key(self, cache_key: str) -> dict[str, Any] | None:
        """Find active/interrupted task matching ``cache_key``."""
        return self._tasks.find_active_by_cache_key(cache_key)

    def find_needs_auth_by_cache_key(self, cache_key: str) -> dict[str, Any] | None:
        """Find ``needs_auth`` task matching ``cache_key``."""
        return self._tasks.find_needs_auth_by_cache_key(cache_key)

    def find_reusable(self, cache_key: str) -> dict[str, Any] | None:
        """Find completed reusable task matching ``cache_key``."""
        return self._tasks.find_reusable(cache_key)

    def find_by_idempotency(
        self, tenant: str, idem_key: str
    ) -> dict[str, Any] | None:
        """Find latest task matching ``(tenant, idem_key)``."""
        return self._tasks.find_by_idempotency(tenant, idem_key)

    def find_latest_by_arxiv(
        self, tenant: str, base_id: str, version: int | None = None
    ) -> dict[str, Any] | None:
        """Find latest task matching arXiv base ID."""
        return self._tasks.find_latest_by_arxiv(tenant, base_id, version)

    def task_ids(self) -> list[str]:
        """Return all task IDs in the database."""
        return self._tasks.task_ids()

    def terminal_task_ids(self, tenant: str | None = None) -> list[str]:
        """Return terminal task IDs (optionally filtered by ``tenant``)."""
        return self._tasks.terminal_task_ids(tenant)

    def retention_candidates(self, cutoff: float) -> list[str]:
        """Return terminal task IDs older than ``cutoff``."""
        return self._tasks.retention_candidates(cutoff)

    def terminal_oldest_first(self) -> list[str]:
        """Return terminal task IDs ordered oldest-first."""
        return self._tasks.terminal_oldest_first()

    def queued_rows(self) -> list[dict[str, Any]]:
        """Return persisted non-header queued tasks for restart replay."""
        return self._tasks.queued_rows()

    def delete_task(self, task_id: str) -> bool:
        """Delete a task row unconditionally."""
        return self._tasks.delete_task(task_id)

    def delete_task_guard(
        self, task_id: str, *, blocked: frozenset[str]
    ) -> bool:
        """Conditionally delete a task if its status is not in ``blocked``."""
        return self._tasks.delete_task_guard(task_id, blocked=blocked)

    def transition(  # noqa: PLR0913 -- mirrors TaskRepo.transition
        self,
        task_id: str,
        to: str,
        *,
        stage: str | object | None = _UNSET,
        progress: int | None = None,
        message: str | None = None,
        error: dict[str, Any] | object | None = _UNSET,
        force: bool = False,
    ) -> dict[str, Any]:
        """Transition task status with state-machine guard."""
        return self._tasks.transition(
            task_id,
            to,
            stage=stage,
            progress=progress,
            message=message,
            error=error,
            force=force,
        )

    def _set_fields(self, task_id: str, fields: dict[str, Any]) -> None:
        self._tasks._set_fields(task_id, fields)  # noqa: SLF001

    def update_fields(self, task_id: str, **fields: object) -> None:
        """Update non-status columns on a task row and commit."""
        self._tasks.update_fields(task_id, **fields)

    def claim(self, task_id: str, worker_id: str) -> None:
        """Record worker ownership on a task row."""
        self._tasks.claim(task_id, worker_id)

    def heartbeat(self, task_id: str) -> None:
        """Touch ``tasks.updated_at`` for an active task."""
        self._tasks.heartbeat(task_id)

    def recover_startup(self) -> dict[str, int]:
        """Recover leftover active tasks on process startup."""
        return self._tasks.recover_startup()

    # ------------------------------------------------------------ ChunkRepo delegation

    def insert_chunks(self, task_id: str, rows: list[dict[str, Any]]) -> None:
        """Bulk-insert parsed chunk rows for ``task_id``."""
        self._chunks.insert_chunks(task_id, rows)

    def has_chunks(self, task_id: str) -> bool:
        """Return whether ``task_id`` already has persisted chunks."""
        return self._chunks.has_chunks(task_id)

    def chunk_exists(self, task_id: str, seq: int) -> bool:
        """Return whether ``(task_id, seq)`` exists in ``chunks``."""
        return self._chunks.chunk_exists(task_id, seq)

    def all_chunks(self, task_id: str) -> list[dict[str, Any]]:
        """Return all chunk rows for ``task_id`` ordered by ``seq``."""
        return self._chunks.all_chunks(task_id)

    def delete_chunks(self, task_id: str) -> int:
        """Delete all chunk rows for ``task_id`` and return deleted count."""
        return self._chunks.delete_chunks(task_id)

    def chunks_page(
        self, task_id: str, *, offset: int = 0, limit: int = 100
    ) -> tuple[list[dict[str, Any]], int]:
        """Return paginated preview chunk rows and total count."""
        return self._chunks.chunks_page(task_id, offset=offset, limit=limit)

    def chunks_by_seqs(
        self, task_id: str, seqs: list[int]
    ) -> tuple[list[dict[str, Any]], int]:
        """Return preview chunk rows for ``seqs`` and total chunk count."""
        return self._chunks.chunks_by_seqs(task_id, seqs)

    def spans_by_seqs(
        self, task_id: str, seqs: list[int]
    ) -> list[dict[str, Any]]:
        """Return source span metadata for ``seqs``."""
        return self._chunks.spans_by_seqs(task_id, seqs)

    def _count(self, task_id: str) -> int:
        return self._chunks._count(task_id)  # noqa: SLF001

    def update_chunk(
        self, task_id: str, chunk_id: str, fields: dict[str, Any]
    ) -> None:
        """Update a single chunk row without committing."""
        self._chunks.update_chunk(task_id, chunk_id, fields)

    def chunk_counts(self, task_id: str) -> dict[str, int]:
        """Return aggregate ``{total, done, failed}`` chunk counts."""
        return self._chunks.chunk_counts(task_id)

    # ------------------------------------------------------------ FileRepo delegation

    def put_file(  # noqa: PLR0913 -- mirrors FileRepo.put_file
        self,
        task_id: str,
        kind: str,
        path: str,
        *,
        data_dir: Path | None = None,
        size: int | None = None,
        sha256: str | None = None,
        rev: int = 0,
    ) -> dict[str, Any]:
        """Register or update a file artifact row."""
        return self._files.put_file(
            task_id, kind, path, data_dir=data_dir, size=size, sha256=sha256, rev=rev
        )

    def files(self, task_id: str) -> dict[str, dict[str, Any]]:
        """Return registered files mapping ``{kind: record}``."""
        return self._files.files(task_id)

    def file_record(self, task_id: str, kind: str) -> dict[str, Any] | None:
        """Return a single file artifact record or ``None``."""
        return self._files.file_record(task_id, kind)

    def delete_file(self, task_id: str, kind: str) -> str | None:
        """Delete a registered file row and return its relative path."""
        return self._files.delete_file(task_id, kind)

    def tenant_usage(self, tenant: str) -> dict[str, int]:
        """Return ``{tasks, bytes}`` quota usage for ``tenant``."""
        return self._files.tenant_usage(tenant)

    # ------------------------------------------------------------ CacheRepo delegation

    def count_hit(self, key: str) -> None:
        """Buffer a segment-cache hit increment."""
        self._cache.count_hit(key)

    def cache_get(self, key: str) -> str | None:
        """Fetch a cached segment translation and record a hit."""
        return self._cache.cache_get(key)

    def cache_get_many(self, keys: Iterable[str]) -> dict[str, str]:
        """Batch-fetch cached segment translations without recording hits."""
        return self._cache.cache_get_many(keys)

    def cache_contains(self, key: str) -> bool:
        """Check segment-cache existence without recording a hit."""
        return self._cache.cache_contains(key)

    def cache_delete(self, key: str) -> bool:
        """Delete a poisoned segment-cache entry."""
        return self._cache.cache_delete(key)

    def cache_put_batch(
        self, cache_puts: list[tuple[str, str, str, str]]
    ) -> None:
        """Upsert segment-cache entries inside the caller's transaction."""
        self._cache.cache_put_batch(cache_puts)

    def _flush_cache_hits(self) -> None:
        self._cache._flush_cache_hits()  # noqa: SLF001

    def _drain_cache_hits(self) -> None:
        self._cache._drain_cache_hits()  # noqa: SLF001

    # ------------------------------------------------------------ EventRepo delegation

    def append_event(
        self, task_id: str, etype: str, data: dict[str, Any]
    ) -> int:
        """Append an SSE event row and return its sequence number."""
        return self._events.append_event(task_id, etype, data)

    def events_since(self, task_id: str, seq: int) -> list[dict[str, Any]]:
        """Return persisted events with sequence number greater than ``seq``."""
        return self._events.events_since(task_id, seq)

    def last_seq(self, task_id: str) -> int:
        """Return latest event sequence number for ``task_id``."""
        return self._events.last_seq(task_id)

    def _warnings(self, task_id: str) -> list[str]:
        return self._events._warnings(task_id)  # noqa: SLF001

    # ------------------------------------------------------------ UsageRepo delegation

    def record_usage(  # noqa: PLR0913 -- mirrors UsageRepo.record_usage
        self,
        task_id: str,
        *,
        model: str,
        calls: int,
        prompt_tokens: int,
        completion_tokens: int,
        latency_s: float,
        cached_tokens: int = 0,
    ) -> None:
        """Accumulate real LLM usage and latency for ``task_id``."""
        self._usage.record_usage(
            task_id,
            model=model,
            calls=calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_s=latency_s,
            cached_tokens=cached_tokens,
        )

    def usage_for(self, task_id: str) -> dict[str, Any] | None:
        """Return aggregated LLM usage row for ``task_id``."""
        return self._usage.usage_for(task_id)

    # ------------------------------------------------------------ KeptRepo delegation

    def kept_list(self, task_id: str) -> dict[str, dict[str, Any]]:
        """Return saved kept-ref snapshots for ``task_id``."""
        return self._kept.kept_list(task_id)

    def kept_put(
        self, task_id: str, ref_key: str, payload: dict[str, Any]
    ) -> None:
        """Upsert a kept-ref snapshot."""
        self._kept.kept_put(task_id, ref_key, payload)

    def kept_delete(self, task_id: str, ref_key: str) -> bool:
        """Delete a kept-ref snapshot and return whether a row was removed."""
        return self._kept.kept_delete(task_id, ref_key)
