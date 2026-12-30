"""``tasks`` 表仓储：建行、查询、状态机迁移与启动恢复。"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

from texlate.server.store.common import (
    _CACHE_KEY_HELD_STATUSES,
    _READABLE_SQL,
    _UNSET,
    ACTIVE_STATUSES,
    RETRYABLE_FROM,
    STAGES,
    TERMINAL_STATUSES,
    StoreError,
    TransitionError,
    _qmarks,
    _Repo,
    _set_clause,
    _sql_str_list,
)

if TYPE_CHECKING:
    import sqlite3


_TERMINAL_IN = f"({_qmarks(TERMINAL_STATUSES)})"
_TERMINAL_ARGS: tuple[str, ...] = tuple(sorted(TERMINAL_STATUSES))

_MOCK_RUN_EXCLUDE = " AND is_mock = 0"


class TaskRepo(_Repo):
    """``tasks`` 表仓储，负责任务增删改查、状态迁移与复用匹配。"""

    def create_task(  # noqa: PLR0913 -- 列即参数面，构造任务行的全字段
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
        """插入 queued 任务行；cache_key 唯一索引撞 → IntegrityError 上抛。"""
        now = time.time()
        idem_raw = (options or {}).get("idempotency_key")
        mock_flag = 1 if (is_mock or bool((options or {}).get("mock_run"))) else 0
        self.conn.execute(
            "INSERT INTO tasks (id, kind, status, title, arxiv_id, source_name,"
            " target_lang, model, config_json, options_json, auth_source,"
            " tenant, cache_key, idempotency_key, is_mock, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                task_id,
                kind,
                "queued",
                title,
                arxiv_id,
                source_name,
                target_lang,
                model,
                json.dumps(config or {}, ensure_ascii=False),
                json.dumps(options or {}, ensure_ascii=False),
                auth_source,
                tenant,
                cache_key,
                str(idem_raw) if idem_raw else None,
                mock_flag,
                now,
                now,
            ),
        )
        row = self.get(task_id)
        assert row is not None  # noqa: S101 -- 刚插入的行必然存在
        return row

    def get(self, task_id: str) -> dict[str, Any] | None:
        """按 id 读任务行 → dict；不存在 None。"""
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_tasks_page(
        self,
        tenant: str,
        *,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[sqlite3.Row], int]:
        """分页任务列表（只选列表 API 消费列）+ total。"""
        where = "WHERE tenant = ?"
        params: list[Any] = [tenant]
        if status:
            where += " AND status = ?"
            params.append(status)
        rows = self.conn.execute(
            "SELECT t.id, t.kind, t.status, t.stage, t.progress, t.message, t.title, t.arxiv_id,"  # noqa: S608 -- where 与 _READABLE_SQL 由内部字面量拼装，值全走绑定参数
            " t.source_name, t.target_lang, t.model, t.created_at, t.updated_at,"
            " t.total_chunks, t.done_chunks, t.cached_chunks, t.failed_chunks, t.tokens,"
            " t.error_json, t.options_json, t.published_rev, t.published_engine,"
            " t.last_read_at,"
            f" {_READABLE_SQL},"
            " EXISTS(SELECT 1 FROM files f WHERE f.task_id=t.id AND f.kind='zh_src_zip') AS has_zh_src_zip,"
            " EXISTS(SELECT 1 FROM files f WHERE f.task_id=t.id AND f.kind='dual_json') AS has_dual_json,"
            " EXISTS(SELECT 1 FROM files f WHERE f.task_id=t.id) AS has_any_file,"
            " (SELECT COALESCE(MAX(e.seq), 0) FROM task_events e"
            " WHERE e.task_id = t.id) AS last_seq"
            f" FROM tasks t {where}"
            " ORDER BY t.created_at DESC, t.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        total = int(
            self.conn.execute(
                f"SELECT COUNT(*) AS c FROM tasks {where}",  # noqa: S608 -- 同上
                params,
            ).fetchone()["c"]
        )
        return rows, total

    def find_active_by_cache_key(self, cache_key: str) -> dict[str, Any] | None:
        """查同 ``cache_key`` 占槽任务（渲染字面量 IN 列表以保留部分唯一索引资格）。"""
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE cache_key = ? AND status IN"  # noqa: S608 -- 状态集为内部枚举字面量渲染，cache_key 仍走绑定
            f" ({_sql_str_list(_CACHE_KEY_HELD_STATUSES)})"
            f"{_MOCK_RUN_EXCLUDE}"
            " ORDER BY created_at DESC LIMIT 1",
            (cache_key,),
        ).fetchone()
        return dict(row) if row else None

    def find_needs_auth_by_cache_key(
        self, cache_key: str, *, tenant: str | None = None
    ) -> dict[str, Any] | None:
        """查同 ``cache_key`` 的 ``needs_auth`` 终态行（不占唯一索引，需显式收编）。"""
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE cache_key = ? AND status = 'needs_auth'"
            " AND (? IS NULL OR tenant = ?) ORDER BY created_at DESC LIMIT 1",
            (cache_key, tenant, tenant),
        ).fetchone()
        return dict(row) if row else None

    def find_reusable(
        self, cache_key: str, *, tenant: str | None = None
    ) -> dict[str, Any] | None:
        """查同 ``cache_key`` 的非 mock ``done`` 任务（排除 ``partial`` 防降级产物传播）。"""
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE cache_key = ? AND status = 'done'"  # noqa: S608 -- _MOCK_RUN_EXCLUDE 是模块内常量片段，非外部输入
            f"{_MOCK_RUN_EXCLUDE}"
            " AND (? IS NULL OR tenant = ?) ORDER BY created_at DESC LIMIT 1",
            (cache_key, tenant, tenant),
        ).fetchone()
        return dict(row) if row else None

    def find_by_idempotency(self, tenant: str, idem_key: str) -> dict[str, Any] | None:
        """``idempotency_key`` 列去重查找（``idx_tasks_idem`` 复合覆盖）。"""
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE tenant = ? AND idempotency_key = ?"
            " ORDER BY created_at DESC LIMIT 1",
            (tenant, idem_key),
        ).fetchone()
        return dict(row) if row else None

    def task_ids(self) -> list[str]:
        """全量任务 id——启动孤儿目录清扫（``_sweep_orphan_task_dirs``）的已知集合。"""
        rows = self.conn.execute("SELECT id FROM tasks").fetchall()
        return [str(r["id"]) for r in rows]

    def terminal_task_ids(self, tenant: str | None = None) -> list[str]:
        """终态任务 id（``tenant`` 可选过滤）——瘦身/清扫候选面。"""
        sql = f"SELECT id FROM tasks WHERE status IN {_TERMINAL_IN}"  # noqa: S608 -- '?' 占位符拼接，值全走绑定参数
        args: tuple[str, ...] = _TERMINAL_ARGS
        if tenant is not None:
            sql += " AND tenant = ?"
            args += (tenant,)
        rows = self.conn.execute(sql, args).fetchall()
        return [str(r["id"]) for r in rows]

    def retention_candidates(self, cutoff: float) -> list[str]:
        """终态且 ``COALESCE(finished_at, updated_at) < cutoff``——retention 龄期候选。"""
        rows = self.conn.execute(
            f"SELECT id FROM tasks WHERE status IN {_TERMINAL_IN}"  # noqa: S608 -- 同上
            " AND COALESCE(finished_at, updated_at) < ?",
            (*_TERMINAL_ARGS, cutoff),
        ).fetchall()
        return [str(r["id"]) for r in rows]

    def terminal_oldest_first(self) -> list[str]:
        """终态按完成时间升序——retention 容量阶段 oldest-first 候选序。"""
        rows = self.conn.execute(
            f"SELECT id FROM tasks WHERE status IN {_TERMINAL_IN}"  # noqa: S608 -- 同上
            " ORDER BY COALESCE(finished_at, updated_at), id",
            _TERMINAL_ARGS,
        ).fetchall()
        return [str(r["id"]) for r in rows]

    def queued_rows(self) -> list[dict[str, Any]]:
        """返回非 header 源的残留 ``queued`` 行（按 FIFO 序），供启动重放。"""
        rows = self.conn.execute(
            "SELECT id, model FROM tasks WHERE status = 'queued'"
            " AND auth_source != 'header' ORDER BY created_at, id"
        ).fetchall()
        return [dict(r) for r in rows]

    def queue_position(self, task_id: str, created_at: float) -> int:
        """单条 SQL 统计排队位次（与 ``queued_rows`` 排序口径一致，1-based）。"""
        row = self.conn.execute(
            "SELECT COUNT(*) AS pos FROM tasks"
            " WHERE status = 'queued' AND auth_source != 'header'"
            " AND (created_at < ? OR (created_at = ? AND id <= ?))",
            (created_at, created_at, task_id),
        ).fetchone()
        return int(row["pos"] or 0) if row is not None else 0

    def delete_task_guard(self, task_id: str, *, blocked: frozenset[str]) -> bool:
        """条件删除：status ∈ blocked 或行不存在 → False 不删；否则删行返 True。"""
        if blocked:
            qmarks = _qmarks(blocked)
            cur = self.conn.execute(
                f"DELETE FROM tasks WHERE id = ? AND status NOT IN ({qmarks})",  # noqa: S608 -- '?' 占位符拼接，值全走绑定参数
                (task_id, *blocked),
            )
        else:
            cur = self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0

    def transition(  # noqa: C901, PLR0913 -- 状态机守卫 + 字段表平铺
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
        """同步守卫迁移（单写者 loop 串行无 await；非 ``force`` 仅允许 cancel/retry）。"""
        with self._tx():
            row = self.get(task_id)
            if row is None:
                msg = f"task not found: {task_id}"
                raise StoreError(msg)
            cur = row["status"]
            if not force:
                legal = (to == "cancelled" and cur in ACTIVE_STATUSES) or (
                    to == "queued" and cur in RETRYABLE_FROM
                )
                if not legal:
                    raise TransitionError(task_id, cur, to)
            fields: dict[str, Any] = {
                "status": to
            }  # updated_at 由 _set_fields 统一打戳
            if stage is not _UNSET:
                fields["stage"] = stage
            elif to in STAGES:
                fields["stage"] = to
            if progress is not None:
                fields["progress"] = progress
            if message is not None:
                fields["message"] = message
            if error is not _UNSET:
                fields["error_json"] = (
                    json.dumps(error, ensure_ascii=False) if error is not None else None
                )
            if to in STAGES and row["started_at"] is None:
                fields["started_at"] = time.time()
            if to in TERMINAL_STATUSES:
                fields["finished_at"] = time.time()
                fields["stage"] = None
            if to == "queued":
                # 重入队：清认领标记与 stage
                fields["worker_id"] = None
                fields["stage"] = None
                fields["error_json"] = None
                fields["finished_at"] = None
                fields["execution_no"] = row["execution_no"] + 1
            self._set_fields(task_id, fields)
            out = self.get(task_id)
            assert out is not None  # noqa: S101 -- 刚更新的行必然存在
            return out

    def _set_fields(self, task_id: str, fields: dict[str, Any]) -> None:
        """UPDATE tasks 不额外启事务（供外层 ``_tx()`` 或单写语句复用）。"""
        fields = {**fields, "updated_at": time.time()}
        sets = _set_clause(fields)
        self.conn.execute(
            f"UPDATE tasks SET {sets} WHERE id = ?",  # noqa: S608 -- 键名全为内部白名单
            (*fields.values(), task_id),
        )

    def update_fields(self, task_id: str, **fields: object) -> None:
        """非状态字段直改（progress/counters/main_tex/title/tokens/options）。"""
        if not fields:
            return
        self._set_fields(task_id, fields)

    def claim(self, task_id: str, worker_id: str) -> None:
        """Worker 认领标记（崩溃恢复判定依据）。"""
        self.update_fields(task_id, worker_id=worker_id)

    def heartbeat(self, task_id: str) -> None:
        """活跃任务心跳：只 bump updated_at（SSE/列表页 staleness 信号）。"""
        self.conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?",
            (time.time(), task_id),
        )

    def set_last_read_at(self, task_id: str, ts: float) -> None:
        """单调递增记录最近阅读时间（不改写 ``updated_at``）。"""
        self.conn.execute(
            "UPDATE tasks SET last_read_at = MAX(COALESCE(last_read_at, 0), ?)"
            " WHERE id = ?",
            (ts, task_id),
        )

    def recover_startup(self) -> dict[str, int]:
        """启动恢复：遗留 ACTIVE → interrupted；header 源 → needs_auth。"""
        active = tuple(ACTIVE_STATUSES - {"queued"})
        qmarks = _qmarks(active)
        with self._tx() as conn:
            rows = conn.execute(
                f"SELECT id, auth_source FROM tasks WHERE status IN ({qmarks})",  # noqa: S608 -- '?' 占位符拼接，值全走绑定参数
                active,
            ).fetchall()
            n_interrupted = n_needs_auth = 0
            for r in rows:
                target = "needs_auth" if r["auth_source"] == "header" else "interrupted"
                now = time.time()
                conn.execute(
                    "UPDATE tasks SET status = ?, stage = NULL, worker_id = NULL,"
                    " updated_at = ?, finished_at = ? WHERE id = ?",
                    (target, now, now, r["id"]),
                )
                if target == "needs_auth":
                    n_needs_auth += 1
                else:
                    n_interrupted += 1
            # queued + header 凭据已随旧进程丢失，分流为 needs_auth
            now_q = time.time()
            n_needs_auth += conn.execute(
                "UPDATE tasks SET status = 'needs_auth', stage = NULL,"
                " worker_id = NULL, updated_at = ?, finished_at = ?"
                " WHERE status = 'queued' AND auth_source = 'header'",
                (now_q, now_q),
            ).rowcount
            # queued 行残留 worker_id 也清掉
            conn.execute(
                "UPDATE tasks SET worker_id = NULL WHERE status = 'queued'"
                " AND worker_id IS NOT NULL"
            )
        return {"interrupted": n_interrupted, "needs_auth": n_needs_auth}
