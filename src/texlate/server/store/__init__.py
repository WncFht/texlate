"""SQLite 单写者任务库（WAL + 外键）与七个子仓储跨表原子编排。"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Any, NamedTuple

from texlate.core.fs import sha256_file
from texlate.server.store.cache import CacheRepo
from texlate.server.store.capabilities import is_readable_artifacts, is_shareable
from texlate.server.store.chunks import ChunkRepo
from texlate.server.store.common import (
    _SCHEMA_VERSION,
    _SNAPSHOT_OPTS_DROP,
    _UNSET,
    ACTIVE_STATUSES,
    CHUNKS_PAGE_MAX,
    DB_TO_PIPE,
    DDL,
    ERROR_CODES,
    EVENT_CAP,
    FAILED_DB,
    PIPE_TO_DB,
    RETRYABLE_FROM,
    STAGES,
    TERMINAL_STATUSES,
    StoreError,
    TransitionError,
    new_task_id,
    normalize_task_error,
    row_json,
    slim_task_dir,
    usage_cache_hit_rate,
    valid_task_id,
)
from texlate.server.store.events import EventRepo
from texlate.server.store.files import FileRepo
from texlate.server.store.kept import KeptRepo
from texlate.server.store.tasks import TaskRepo
from texlate.server.store.usage import UsageRepo

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

__all__ = [
    "ACTIVE_STATUSES",
    "CHUNKS_PAGE_MAX",
    "DB_TO_PIPE",
    "DDL",
    "ERROR_CODES",
    "EVENT_CAP",
    "FAILED_DB",
    "PIPE_TO_DB",
    "RETRYABLE_FROM",
    "STAGES",
    "TERMINAL_STATUSES",
    "RevisionInput",
    "StalePublicationError",
    "Store",
    "StoreError",
    "TransitionError",
    "new_task_id",
    "row_json",
    "slim_task_dir",
    "usage_cache_hit_rate",
    "valid_task_id",
]


class RevisionInput(NamedTuple):
    """新稿验收后才生效的输入目录和主文件。"""

    name: str
    main_tex: str


class StalePublicationError(StoreError):
    """执行已取消、重试或者另一个候选已先发布。"""


class Store:
    """单写者 SQLite 存储容器，对外暴露强类型子仓库与跨表事务方法。"""

    def __init__(self, path: Path) -> None:
        """``path`` 为 ``texlate.db`` 文件路径。"""
        self.path = path
        self._conn: sqlite3.Connection | None = None
        #: 段缓存命中计数缓冲 ``{key: 待累加次数}``，随块批量落盘或关闭时统一刷入。
        self._cache_hits: dict[str, int] = {}
        #: 嵌套事务 ``SAVEPOINT`` 递增序号。
        self._sp_seq: int = 0
        self.tasks = TaskRepo(self)
        self.chunks = ChunkRepo(self)
        self.files = FileRepo(self)
        self.cache = CacheRepo(self, self._cache_hits)
        self.events = EventRepo(self)
        self.usage = UsageRepo(self)
        self.kept = KeptRepo(self)

    def open(self) -> None:
        """建立连接：新库建表并写 ``user_version``，非当前版本存量库快速失败。"""
        if self._conn is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            self._init_schema(conn)
            self._conn = conn
        except BaseException:
            self._conn = None
            conn.close()
            raise

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if ver == 0:
            has_tables = conn.execute(
                "SELECT 1 FROM sqlite_master"
                " WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
            if has_tables is not None:
                msg = (
                    f"unsupported database schema version 0 at {self.path} "
                    f"(expected {_SCHEMA_VERSION}); recreate the database"
                )
                raise RuntimeError(msg)
            conn.executescript(DDL)
            conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        elif ver == 6:  # noqa: PLR2004 -- v6 → v7 原地无损升级
            self._migrate_6_to_7(conn)
        elif ver != _SCHEMA_VERSION:
            msg = (
                f"unsupported database schema version {ver} at {self.path} "
                f"(expected {_SCHEMA_VERSION}); recreate the database"
            )
            raise RuntimeError(msg)

    def _migrate_6_to_7(self, conn: sqlite3.Connection) -> None:
        """原地升级 v6 → v7：补 ``last_read_at`` 列并从 ``reading.json`` 回填 ``st_mtime``。"""
        conn.execute("BEGIN IMMEDIATE")
        try:
            cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()
            }
            if "last_read_at" not in cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN last_read_at REAL")
            tasks_root = self.path.parent / "tasks"
            for (tid,) in conn.execute("SELECT id FROM tasks").fetchall():
                with suppress(OSError):
                    mtime = (tasks_root / str(tid) / "reading.json").stat().st_mtime
                    conn.execute(
                        "UPDATE tasks SET last_read_at = ? WHERE id = ?",
                        (mtime, tid),
                    )
            conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """可重入的写事务上下文（``BEGIN IMMEDIATE``）：嵌套调用使用 ``SAVEPOINT`` 隔离回滚。"""
        conn = self.conn
        if conn.in_transaction:
            self._sp_seq += 1
            sp = f"tlx_sp_{self._sp_seq}"
            conn.execute(f"SAVEPOINT {sp}")
            try:
                yield conn
                conn.execute(f"RELEASE SAVEPOINT {sp}")
            except BaseException:
                if conn.in_transaction:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    conn.execute(f"RELEASE SAVEPOINT {sp}")
                raise
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def wal_checkpoint(self, mode: str = "PASSIVE") -> tuple[int, int, int]:
        """执行 SQLite WAL 检查点（默认 ``PASSIVE``，不阻塞并发读写）。"""
        if mode not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
            msg = f"invalid wal_checkpoint mode: {mode!r}"
            raise ValueError(msg)
        row = self.conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
        if row is None:
            return (0, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]))

    def close(self) -> None:
        """关闭连接并在关停前尽力冲刷挂起的缓存命中计数。"""
        if self._conn is None:
            return
        self.cache._drain_cache_hits()  # noqa: SLF001 -- 同包内部收尾钩子
        conn, self._conn = self._conn, None
        conn.close()

    @property
    def conn(self) -> sqlite3.Connection:
        """返回已打开的共享连接；调用方须确保已先调用 ``open()``。"""
        assert self._conn is not None  # noqa: S101 -- open() 前置是类内契约
        return self._conn

    def flush_chunk_batch(
        self,
        task_id: str,
        updates: list[tuple[str, dict[str, Any]]],
        cache_puts: list[tuple[str, str, str, str]],
        counters: dict[str, int],
    ) -> None:
        """在同一事务内提交 chunk 状态更新、段缓存写入与任务计数器。"""
        with self._tx():
            for chunk_id, fields in updates:
                self.chunks.update_chunk(task_id, chunk_id, fields)
            self.cache.cache_put_batch(cache_puts)
            self.cache._flush_cache_hits()  # noqa: SLF001 -- 同包事务内合批刷盘
            task_fields: dict[str, Any] = {
                "total_chunks": counters.get("total", 0),
                "done_chunks": counters.get("done", 0),
                "cached_chunks": counters.get("cached", 0),
                "failed_chunks": counters.get("failed", 0),
                "progress": counters.get("progress", 0),
            }
            if "tokens" in counters:
                task_fields["tokens"] = counters["tokens"]
            self.tasks._set_fields(  # noqa: SLF001 -- 同包事务内合批更新
                task_id,
                task_fields,
            )

    @staticmethod
    def _prepare_revision_files(
        files: Mapping[str, Mapping[str, Any] | str],
        data_dir: Path | None,
    ) -> list[tuple[str, str, int | None, str | None]]:
        prepared: list[tuple[str, str, int | None, str | None]] = []
        for kind, spec in files.items():
            if isinstance(spec, str):
                path = spec
                size: int | None = None
                sha: str | None = None
            else:
                path = str(spec["path"])
                size = spec.get("bytes")
                sha = spec.get("sha256")
            if size is None and sha is None and data_dir is not None:
                full = data_dir / path
                if full.is_file():
                    size = full.stat().st_size
                    sha = sha256_file(full)
            prepared.append((str(kind), path, size, sha))
        return prepared

    def publish_revision(  # noqa: PLR0913 -- 原子发布修订版文件指针与版本号
        self,
        task_id: str,
        rev: int,
        engine: str | None,
        files: Mapping[str, Mapping[str, Any] | str],
        *,
        data_dir: Path | None = None,
        remove_kinds: tuple[str, ...] = (),
        execution_no: int | None = None,
        chunk_rows: list[dict[str, Any]] | None = None,
        retranslate: bool = False,
        revision_input: RevisionInput | None = None,
        is_mock: bool,
    ) -> dict[str, dict[str, Any]]:
        """单事务原子发布修订版：同步更新 ``files``、``tasks.published_rev`` 与本稿 ``is_mock``。"""
        prepared = self._prepare_revision_files(files, data_dir)

        now = time.time()
        with self._tx() as conn:
            # 仅首次导入历史产物可跳过版本号。执行号防止取消后旧进程抢占重试。
            claimed = conn.execute(
                # 重新取译、单块重译或离线换引擎后，原请求键不再代表这份产物。
                "UPDATE tasks SET published_rev = :rev, published_engine = :engine, updated_at = :now,"
                " is_mock = :is_mock,"
                " published_options_json = CASE WHEN :retranslate THEN published_options_json ELSE options_json END,"
                " cache_key = CASE WHEN (published_rev > 0 OR :retranslate) AND :run IS NOT NULL"
                " THEN NULL ELSE cache_key END"
                " WHERE id = :id AND (published_rev = :rev - 1 OR (published_rev = 0 AND :run IS NULL))"
                " AND (:run IS NULL OR (execution_no = :run AND ("
                " (:retranslate AND status IN ('done','partial')) OR (NOT :retranslate AND status = 'compiling'))))",
                {
                    "rev": rev,
                    "engine": engine,
                    "now": now,
                    "id": task_id,
                    "run": execution_no,
                    "retranslate": retranslate,
                    "is_mock": int(is_mock),
                },
            )
            if not claimed.rowcount:
                if self.get(task_id) is None:
                    msg = f"task not found: {task_id}"
                    raise StoreError(msg)
                msg = f"stale publication: {task_id} execution={execution_no} rev={rev}"
                raise StalePublicationError(msg)
            if revision_input is not None:
                conn.execute(
                    "UPDATE tasks SET published_input=?, main_tex=?, cached_chunks=0 WHERE id=?",
                    (*revision_input, task_id),
                )
            if chunk_rows is not None:
                self.chunks.replace_revision(task_id, chunk_rows)
            # 分享包只对应生成时的译稿。
            for stale_kind in (*remove_kinds, "share_zip"):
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

    def snapshot(self, task_id: str, *, artifacts: dict[str, str]) -> dict[str, Any]:
        """组装单任务完整快照（供 ``GET /api/task/{id}`` 与 SSE ``snapshot`` 帧使用）。"""
        row = self.tasks.get(task_id)
        if row is None:
            return {}
        readable = is_readable_artifacts(artifacts)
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
            "warnings": self.events._warnings(task_id),  # noqa: SLF001 -- 同包快照拼装
            "error": normalize_task_error(row.get("error_json")),
            "artifacts": artifacts,
            "published_rev": int(row.get("published_rev") or 0),
            "last_seq": self.events.last_seq(task_id),
            "readable": readable,
            "shareable": is_shareable(row, file_kinds=artifacts.keys()),
        }
        if readable and row.get("last_read_at") is not None:
            snap["last_read_at"] = float(row["last_read_at"])
        usage = self.usage.usage_for(task_id)
        if usage is not None:
            snap["usage"] = usage
        if row["status"] == "queued" and row.get("auth_source") != "header":
            pos = self.tasks.queue_position(task_id, float(row["created_at"]))
            if pos > 0:
                snap["queue_position"] = pos
        self._snapshot_user_fields(row, snap)
        return snap

    @staticmethod
    def _snapshot_user_fields(row: dict[str, Any], snap: dict[str, Any]) -> None:
        """回显可空契约标量、可选标量、用户 options 与 glossary，剔除内部键。"""
        for nullable_col in ("published_engine", "stage", "arxiv_id"):
            snap[nullable_col] = row.get(nullable_col) or None
        for col in ("title", "source_name", "target_lang", "model"):
            if row.get(col):
                snap[col] = row[col]
        opts = row_json(row, "options_json")
        user_opts = {k: v for k, v in opts.items() if k not in _SNAPSHOT_OPTS_DROP}
        if user_opts:
            snap["options"] = user_opts
        cfg = row_json(row, "config_json")
        if cfg.get("glossary"):
            snap["glossary"] = cfg["glossary"]

    def create_task(  # noqa: PLR0913 -- 与 TaskRepo.create_task 参数一致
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
        is_mock: bool = False,
    ) -> dict[str, Any]:
        """插入排队任务行（快捷委托至 ``self.tasks.create_task``）。"""
        return self.tasks.create_task(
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
            is_mock=is_mock,
        )

    def get(self, task_id: str) -> dict[str, Any] | None:
        """按 id 读取任务行（快捷委托至 ``self.tasks.get``）。"""
        return self.tasks.get(task_id)

    def transition(  # noqa: PLR0913 -- 与 TaskRepo.transition 参数一致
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
        """状态机守卫迁移（快捷委托至 ``self.tasks.transition``）。"""
        return self.tasks.transition(
            task_id,
            to,
            stage=stage,
            progress=progress,
            message=message,
            error=error,
            force=force,
        )

    def all_chunks(self, task_id: str) -> list[dict[str, Any]]:
        """读取任务全部块（快捷委托至 ``self.chunks.all_chunks``）。"""
        return self.chunks.all_chunks(task_id)
