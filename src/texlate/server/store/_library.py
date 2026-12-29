"""论文库分组、用户选择与按译本保存的增强索引。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from texlate.server.store._common import _Repo


class LibraryRepo(_Repo):
    """与任务库共用租户和事务，删除分组只清除归属。"""

    def editions(self, tenant: str) -> list[dict[str, Any]]:
        """按最新译本优先取任务元数据，增强索引仅在对应修订有效。"""
        rows = self.conn.execute(
            "SELECT t.id, t.arxiv_id, t.title, t.source_name, t.kind, t.published_rev,"
            " t.published_input, f.path, i.summary, i.keywords FROM tasks t"
            " LEFT JOIN files f ON f.task_id=t.id AND f.kind='dual_json'"
            " LEFT JOIN paper_insights i ON i.task_id=t.id AND i.rev=t.published_rev"
            " WHERE t.tenant=? ORDER BY t.created_at DESC, t.id DESC",
            (tenant,),
        )
        return [dict(r) for r in rows]

    def headings(self, task_id: str) -> list[dict[str, Any]]:
        """读取各块的序号与来源文件，仅为摘要和标题取出正文列。"""
        rows = self.conn.execute(
            "SELECT seq, src_file, byte_start, kind,"
            " CASE WHEN kind IN ('abstract','section_title') THEN src_text END AS src_text,"
            " CASE WHEN kind IN ('abstract','section_title') THEN translation END AS translation"
            " FROM chunks WHERE task_id=?"
            " ORDER BY seq",
            (task_id,),
        )
        return [dict(r) for r in rows]

    def groups(self, tenant: str) -> dict[str, str]:
        """分组 ID 到显示名。"""
        return dict(
            self.conn.execute(
                "SELECT id, name FROM paper_groups WHERE tenant=? ORDER BY rowid",
                (tenant,),
            )
        )

    def choices(self, tenant: str) -> dict[str, str | None]:
        """取回包含明确排除在内的全部人工选择。"""
        return dict(
            self.conn.execute(
                "SELECT paper_key, group_id FROM paper_choices WHERE tenant=?",
                (tenant,),
            )
        )

    def create(self, tenant: str, name: str, key: str | None) -> None:
        """建立分组，可同时接纳一篇论文。"""
        gid = uuid.uuid4().hex
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO paper_groups(id,tenant,name) VALUES(?,?,?)",
                (gid, tenant, name),
            )
            if key:
                self.assign(tenant, key, gid)

    def rename(self, tenant: str, gid: str, name: str) -> None:
        """更新显示名，不改变用户已确认的归属。"""
        self.conn.execute(
            "UPDATE paper_groups SET name=? WHERE tenant=? AND id=?",
            (name, tenant, gid),
        )

    def delete(self, tenant: str, gid: str) -> None:
        """将组内文献留在未分组状态。"""
        self.conn.execute(
            "DELETE FROM paper_groups WHERE tenant=? AND id=?", (tenant, gid)
        )

    def assign(self, tenant: str, key: str, gid: str | None) -> None:
        """选择分组或明确保留在未分组。"""
        self.conn.execute(
            "INSERT INTO paper_choices(tenant,paper_key,group_id) VALUES(?,?,?)"
            " ON CONFLICT(tenant,paper_key) DO UPDATE SET group_id=excluded.group_id",
            (tenant, key, gid),
        )

    def enrich(self, task_id: str, rev: int, summary: str, keywords: list[str]) -> None:
        """只在收到有效结果后替换已有的增强索引。"""
        self.conn.execute(
            "INSERT INTO paper_insights(task_id,rev,summary,keywords) VALUES(?,?,?,?)"
            " ON CONFLICT(task_id) DO UPDATE SET rev=excluded.rev,"
            " summary=excluded.summary,keywords=excluded.keywords",
            (task_id, rev, summary, json.dumps(keywords, ensure_ascii=False)),
        )
