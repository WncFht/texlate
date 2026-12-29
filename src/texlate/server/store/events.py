"""``task_events`` 表仓储：事件落盘、重放与 ``snapshot.warnings`` 回放。"""

from __future__ import annotations

import json
import time
from typing import Any

from texlate.server.store.common import _WARNINGS_CAP, EVENT_CAP, _Repo


class EventRepo(_Repo):
    """``task_events`` 表仓储，负责事件追加与按序号回放。"""

    def append_event(self, task_id: str, etype: str, data: dict[str, Any]) -> int:
        """落盘事件并滚动截断至 ``EVENT_CAP``；任务行已删时静默返回 ``0`` 哨兵。"""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS mx FROM task_events WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            seq = int(row["mx"]) + 1
            cur = conn.execute(
                "INSERT INTO task_events (task_id, seq, type, data, created_at)"
                " SELECT ?,?,?,?,? WHERE EXISTS(SELECT 1 FROM tasks WHERE id = ?)",
                (
                    task_id,
                    seq,
                    etype,
                    json.dumps(data, ensure_ascii=False),
                    time.time(),
                    task_id,
                ),
            )
            if cur.rowcount == 0:
                return 0
            conn.execute(
                "DELETE FROM task_events WHERE task_id = ? AND seq <= ?",
                (task_id, seq - EVENT_CAP),
            )
        return seq

    def events_since(self, task_id: str, seq: int) -> list[dict[str, Any]]:
        """返回 ``seq`` 之后的事件；单格坏 JSON 跳过以免阻断重放。"""
        rows = self.conn.execute(
            "SELECT seq, type, data FROM task_events WHERE task_id = ? AND seq > ?"
            " ORDER BY seq",
            (task_id, seq),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                data = json.loads(r["data"])
            except json.JSONDecodeError:
                continue
            out.append({"seq": int(r["seq"]), "type": r["type"], "data": data})
        return out

    def last_seq(self, task_id: str) -> int:
        """任务当前最大事件 seq（snapshot.last_seq）。"""
        row = self.conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS mx FROM task_events WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return int(row["mx"])

    def clear_warnings(self, task_id: str) -> int:
        """清除任务历史 ``warning`` 事件（``retry`` 重跑时避免旧轮次告警叠新轮次）。"""
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM task_events WHERE task_id = ? AND type = 'warning'",
                (task_id,),
            )
            return cur.rowcount

    def _warnings(self, task_id: str) -> list[str]:
        """回放最近 ``_WARNINGS_CAP`` 条 warning 事件为 ``[code] message`` 列表。"""
        rows = self.conn.execute(
            "SELECT data FROM task_events WHERE task_id = ? AND type = 'warning'"
            " ORDER BY seq DESC LIMIT ?",
            (task_id, _WARNINGS_CAP),
        ).fetchall()
        rows.reverse()
        out: list[str] = []
        for r in rows:
            try:
                data = json.loads(r["data"])
            except json.JSONDecodeError:
                continue  # 坏格不拖垮 snapshot warnings 回放
            if isinstance(data, dict) and "message" in data:
                out.append(f"[{data.get('code', '?')}] {data['message']}")
            else:
                out.append(str(data))
        return out
