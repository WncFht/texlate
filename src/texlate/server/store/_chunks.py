"""chunks 聚合 repo：解析产物块行（2026-09-15-web-layer.md §3.4.1 断点恢复物证）。

``flush_chunk_batch`` 是跨聚合事务（chunks + translation_cache + tasks
计数器），留在 ``__init__`` 门面编排；这里只出块级件。
"""

from __future__ import annotations

import json
from typing import Any

from texlate.core.sent_split import normalize_sent_groups
from texlate.server.store._common import CHUNKS_PAGE_MAX, _qmarks, _Repo, _set_clause


def _encode_sent_groups(val: object) -> str | None:
    norm = normalize_sent_groups(val)
    return json.dumps(norm, separators=(",", ":")) if norm is not None else None


def _decode_chunk_row(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("sent_groups")
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        norm = normalize_sent_groups(parsed)
        if norm is not None:
            row["sent_groups"] = norm
            return row
    row.pop("sent_groups", None)
    return row


#: 预览窄列（``chunks_page``/``chunks_by_seqs`` 共用）——流式预览端点
#: 消费的固定列集，``src_text``/``translation`` 全文列只走这两路出。
_PREVIEW_COLS = "seq, chunk_id, kind, status, src_text, translation"

#: copy-latex span 列（``spans_by_seqs`` 专用）——``_PREVIEW_COLS`` 无
#: ``src_file``/``byte_*`` span 列，新方法不复用（实现文档 §后端 2）。
_SPAN_COLS = "seq, chunk_id, src_file, byte_start, byte_end, kind, src_text"


class ChunkRepo(_Repo):
    """``chunks`` 表仓储，负责分块写入与查询。"""

    def insert_chunks(self, task_id: str, rows: list[dict[str, Any]]) -> None:
        """批量插 chunks（parsing 完成物证，§3.4.1）。

        executemany 中途失败会留下未提交的隐式事务——下一个无关
        ``commit()`` 会把半成品 chunks 静默落库（``has_chunks`` 误判
        parsing 完成、resume 拿残缺块集跑翻译）。显式事务 + 失败
        rollback，与 ``flush_chunk_batch`` 同口径。
        """
        with self._tx() as conn:
            conn.executemany(
                "INSERT INTO chunks (task_id, seq, chunk_id, src_file,"
                " byte_start, byte_end, kind, src_text, sent_groups)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        task_id,
                        r["seq"],
                        r["chunk_id"],
                        r["src_file"],
                        r["byte_start"],
                        r["byte_end"],
                        r["kind"],
                        r["src_text"],
                        _encode_sent_groups(r.get("sent_groups")),
                    )
                    for r in rows
                ],
            )

    def replace_revision(self, task_id: str, rows: list[dict[str, Any]]) -> None:
        """一次切换已验收的完整块集，保留失败原因、重试记录与句级区间。"""
        with self._tx() as conn:
            conn.execute("DELETE FROM chunks WHERE task_id = ?", (task_id,))
            conn.executemany(
                "INSERT INTO chunks (task_id, seq, chunk_id, src_file, byte_start, byte_end,"
                " kind, src_text, status, translation, error_code, attempts, warnings, sent_groups)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    (
                        task_id,
                        r["seq"],
                        r["chunk_id"],
                        r["src_file"],
                        r["byte_start"],
                        r["byte_end"],
                        r["kind"],
                        r["src_text"],
                        r["status"],
                        r.get("translation"),
                        r.get("error_code"),
                        r.get("attempts", 0),
                        r.get("warnings"),
                        _encode_sent_groups(r.get("sent_groups")),
                    )
                    for r in rows
                ),
            )
            counts = self.chunk_counts(task_id)
            conn.execute(
                "UPDATE tasks SET total_chunks = ?, done_chunks = ?, failed_chunks = ? WHERE id = ?",
                (counts["total"], counts["done"], counts["failed"], task_id),
            )

    def has_chunks(self, task_id: str) -> bool:
        """Chunks 有行 = parsing 已完成（断点跳过判据）。"""
        row = self.conn.execute(
            "SELECT 1 FROM chunks WHERE task_id = ? LIMIT 1", (task_id,)
        ).fetchone()
        return row is not None

    def chunk_id_at(self, task_id: str, seq: int) -> str | None:
        """定点校验阅读器所选分块，不读取正文。"""
        row = self.conn.execute(
            "SELECT chunk_id FROM chunks WHERE task_id = ? AND seq = ?", (task_id, seq)
        ).fetchone()
        return row["chunk_id"] if row else None

    def all_chunks(self, task_id: str) -> list[dict[str, Any]]:
        """全量 chunks 按 seq 序（重建 done_map / splice 用）。"""
        rows = self.conn.execute(
            "SELECT * FROM chunks WHERE task_id = ? ORDER BY seq", (task_id,)
        ).fetchall()
        return [_decode_chunk_row(dict(r)) for r in rows]

    def delete_chunks(self, task_id: str) -> int:
        """清任务全部 chunks（retry 换 main 等解析产物作废面）→ 删行数。"""
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM chunks WHERE task_id = ?", (task_id,))
            return cur.rowcount

    @staticmethod
    def restore_translations(
        parsed_rows: list[dict[str, Any]], existing: list[dict[str, Any]]
    ) -> int:
        """只将同 ID、原文和类型的成功译文填入新解析结果，返回待译块数。"""
        by_id = {r["chunk_id"]: r for r in existing}
        restored = 0
        for row in parsed_rows:
            old = by_id.get(row["chunk_id"])
            if (
                old is not None
                and old["status"] == "ok"
                and isinstance(old["translation"], str)
                and old["src_text"] == row["src_text"]
                and old["kind"] == row["kind"]
            ):
                row.update(
                    status="ok",
                    translation=old["translation"],
                    attempts=old["attempts"],
                    warnings=old["warnings"],
                )
                sg_norm = normalize_sent_groups(old.get("sent_groups"))
                if sg_norm is not None:
                    row["sent_groups"] = sg_norm
                else:
                    row.pop("sent_groups", None)
                restored += 1
            else:
                row.pop("sent_groups", None)
        return len(parsed_rows) - restored

    def reconcile_parsed_chunks(
        self, task_id: str, parsed_rows: list[dict[str, Any]]
    ) -> tuple[int, int]:
        """断点恢复时核对解析结果。完全相同则保留进度，否则重建块集与计数。"""
        existing = self.all_chunks(task_id)
        keys = (
            "seq",
            "chunk_id",
            "src_file",
            "byte_start",
            "byte_end",
            "kind",
            "src_text",
        )
        if len(existing) == len(parsed_rows) and all(
            old[k] == new[k]
            for old, new in zip(existing, parsed_rows, strict=True)
            for k in keys
        ):
            return len(parsed_rows), 0

        rows = [{k: r[k] for k in keys} | {"status": "pending"} for r in parsed_rows]
        reset = self.restore_translations(rows, existing)
        self.replace_revision(task_id, rows)
        return len(rows), reset

    def chunks_page(
        self, task_id: str, *, offset: int = 0, limit: int = 100
    ) -> tuple[list[dict[str, Any]], int]:
        """Chunks 窄列分页（流式预览端点 U1 供）→ ``(rows, total)``，seq 升序。

        只选预览消费列（``seq/chunk_id/kind/status/src_text/translation``）；
        ``src_text``/``translation`` 是全文列，``limit`` 钳
        ``[0, CHUNKS_PAGE_MAX]``、``offset`` 钳 ``≥0``——负值/超限按边界
        收，不炸调用方。
        """
        lim = max(0, min(int(limit), CHUNKS_PAGE_MAX))
        off = max(0, int(offset))
        rows = self.conn.execute(
            f"SELECT {_PREVIEW_COLS}"  # noqa: S608 -- 模块内固定列集常量，值全走绑定
            " FROM chunks WHERE task_id = ? ORDER BY seq LIMIT ? OFFSET ?",
            (task_id, lim, off),
        ).fetchall()
        return [dict(r) for r in rows], self._count(task_id)

    def chunks_by_seqs(
        self, task_id: str, seqs: list[int]
    ) -> tuple[list[dict[str, Any]], int]:
        """按 seq 集定点取块（增量轮询供：web 端按 SSE 已知状态只拉脏 seq）。

        ``(rows, total)``——rows 仅命中 seq，seq 升序；total 仍是全集大小
        （与 ``chunks_page`` 同契约，前端分页计数不换语义）。空 seqs 短路。
        """
        total = self._count(task_id)
        if not seqs:
            return [], total
        rows = self.conn.execute(
            f"SELECT {_PREVIEW_COLS}"  # noqa: S608 -- 列集为模块常量；IN 占位符全为参数化生成
            f" FROM chunks WHERE task_id = ? AND seq IN ({_qmarks(seqs)})"
            " ORDER BY seq",
            (task_id, *seqs),
        ).fetchall()
        return [dict(r) for r in rows], total

    def spans_by_seqs(self, task_id: str, seqs: list[int]) -> list[dict[str, Any]]:
        """按 seq 集取 span 列（copy-latex ``POST /latex`` 供）→ seq 升序命中行。

        列集 ``seq,chunk_id,src_file,byte_start,byte_end,kind,src_text``——
        ``byte_*`` 是 ``decode_tex`` 后 str 的字符偏移（列名谎称，切片方
        负责对 str 切）。空 seqs 短路。
        """
        if not seqs:
            return []
        rows = self.conn.execute(
            f"SELECT {_SPAN_COLS}"  # noqa: S608 -- 列集为模块常量；IN 占位符全为参数化生成
            f" FROM chunks WHERE task_id = ? AND seq IN ({_qmarks(seqs)})"
            " ORDER BY seq",
            (task_id, *seqs),
        ).fetchall()
        return [dict(r) for r in rows]

    def _count(self, task_id: str) -> int:
        """任务 chunks 全集行数——``chunks_page``/``chunks_by_seqs`` 的 total 同契约。"""
        return int(
            self.conn.execute(
                "SELECT COUNT(*) AS c FROM chunks WHERE task_id = ?", (task_id,)
            ).fetchone()["c"]
        )

    def update_chunk(self, task_id: str, chunk_id: str, fields: dict[str, Any]) -> None:
        """单块状态更新（由批量 flush 事务调用，不单独 commit）；统一编码 ``sent_groups``。"""
        row_fields = (
            {**fields, "sent_groups": _encode_sent_groups(fields["sent_groups"])}
            if "sent_groups" in fields
            else fields
        )
        sets = _set_clause(row_fields)
        self.conn.execute(
            f"UPDATE chunks SET {sets} WHERE task_id = ? AND chunk_id = ?",  # noqa: S608 -- 键名全为内部白名单
            (*row_fields.values(), task_id, chunk_id),
        )

    def record_retranslate_error(
        self,
        task_id: str,
        chunk_id: str,
        error_code: str,
        *,
        parent: int,
        execution_no: int,
    ) -> None:
        """只为仍在使用的旧稿记录模型调用失败，保留原译、状态和计数。"""
        self.conn.execute(
            "UPDATE chunks SET error_code = ? WHERE task_id = ? AND chunk_id = ?"
            " AND EXISTS(SELECT 1 FROM tasks WHERE id = chunks.task_id"
            " AND published_rev = ? AND execution_no = ? AND status IN ('done','partial'))",
            (error_code, task_id, chunk_id, parent, execution_no),
        )

    def chunk_counts(self, task_id: str) -> dict[str, int]:
        """Counters 聚合：total/done(已处理含失败)/failed(回退 + 失败)。

        缓存命中数不在 chunks 表粒度——真值见 ``tasks.cached_chunks``
        （``flush_chunk_batch`` 计数落列 → snapshot.counters.cached）。
        """
        row = self.conn.execute(
            "SELECT COUNT(*) AS total,"
            " SUM(CASE WHEN status IN ('ok','fallback_orig','failed')"
            "   THEN 1 ELSE 0 END) AS done,"
            " SUM(CASE WHEN status IN ('fallback_orig','failed') THEN 1 ELSE 0 END)"
            "   AS failed"
            " FROM chunks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "done": int(row["done"] or 0),
            "failed": int(row["failed"] or 0),
        }
