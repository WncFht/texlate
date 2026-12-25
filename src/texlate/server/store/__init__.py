"""SQLite 任务库（2026-09-15-web-layer.md §3.2 DDL + §3.3 状态机 + §3.4 断点恢复）。

单写者连接：所有写走创建线程（uvicorn loop 线程），
``PRAGMA journal_mode=WAL; busy_timeout=5000; synchronous=NORMAL``。
``task_events`` 落盘即 SSE 重放凭据（``Last-Event-ID`` → ``events_since``）。

包布局：``_common`` 持 DDL/迁移/状态机枚举单源；``_tasks``/``_chunks``/
``_files``/``_cache``/``_events``/``_usage`` 六个聚合 repo 共享门面同一
连接（构造只回指 Store，conn 惰性经 ``store.conn`` 取）。``Store`` 留
组合门面：连接生命周期 + 跨聚合编排（``flush_chunk_batch``/``snapshot``；
retention 淘汰序/剪停判定单源 ``_common._retention_drop_order``，生产面
``app._sweep_delete`` 持行），其余 ``store.X`` 一律经 ``__getattr__``
透传到对应 repo——调用面/私有名/monkeypatch 实例遮蔽语义全保。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import TYPE_CHECKING, Any

from texlate.server.store._cache import CacheRepo
from texlate.server.store._chunks import ChunkRepo
from texlate.server.store._common import (
    _COLUMN_MIGRATIONS,
    _POST_DDL,
    _SNAPSHOT_OPTS_DROP,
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
    from collections.abc import Mapping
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
    "slim_task_dir",
    "valid_task_id",
]


def row_json(row: dict[str, Any], key: str) -> dict[str, Any]:
    """任务行 ``*_json`` 文本列容错反序列化——坏 JSON/非 dict 一律 ``{}``。

    ``options_json``/``config_json`` 列共享口径：行可经直写腐化，单格
    坏值不许拖垮消费点（snapshot/retry/share 打包/worker 同款防护）。
    """
    try:
        data = json.loads(str(row.get(key) or "{}"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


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


def _make_repo_forwarder(repo_attr: str, method_name: str) -> Any:  # noqa: ANN401 -- 通用转发透传原方法签名
    """构造显式静态方法转发器（替代 ``Store.__getattr__``）。"""

    def _forward(self: Store, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        return getattr(getattr(self, repo_attr), method_name)(*args, **kwargs)

    _forward.__name__ = method_name
    _forward.__qualname__ = f"Store.{method_name}"
    return _forward


_REPO_BINDINGS: tuple[tuple[str, type[Any]], ...] = (
    ("_tasks", TaskRepo),
    ("_chunks", ChunkRepo),
    ("_files", FileRepo),
    ("_cache", CacheRepo),
    ("_events", EventRepo),
    ("_usage", UsageRepo),
    ("_kept", KeptRepo),
)
for _repo_attr, _repo_cls in _REPO_BINDINGS:
    for _mname, _mobj in _repo_cls.__dict__.items():
        if _mname.startswith("__") or hasattr(Store, _mname) or not callable(_mobj):
            continue
        setattr(Store, _mname, _make_repo_forwarder(_repo_attr, _mname))
