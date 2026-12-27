"""``task_usage`` 聚合仓储：全阶段真实用量、缓存命中率与 ``tasks.tokens`` 同事务单源记账。"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

from texlate.pipeline.config import usage_cache_hit_rate
from texlate.server.store._common import _Repo

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_STAGE_INT_KEYS = (
    "calls",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "truncated_calls",
)


def _parse_by_stage(raw: object) -> dict[str, dict[str, Any]]:
    """容错解析 ``by_stage_json`` 为规整的阶段用量字典。"""
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for stage, vals in parsed.items():
        if not isinstance(vals, dict):
            continue
        item: dict[str, Any] = {k: int(vals.get(k, 0) or 0) for k in _STAGE_INT_KEYS}
        item["latency_s"] = round(float(vals.get("latency_s", 0.0) or 0.0), 3)
        out[str(stage)] = item
    return out


def _merge_by_stage(
    existing: dict[str, dict[str, Any]],
    incoming: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """将新增分阶段用量累加合并至已有阶段明细。"""
    merged = {k: dict(v) for k, v in existing.items()}
    if not incoming:
        return merged
    for stage, vals in incoming.items():
        if not isinstance(vals, dict):
            continue
        cur = merged.get(stage)
        if cur is None:
            cur = {**dict.fromkeys(_STAGE_INT_KEYS, 0), "latency_s": 0.0}
            merged[str(stage)] = cur
        for k in _STAGE_INT_KEYS:
            cur[k] = int(cur.get(k, 0) or 0) + int(vals.get(k, 0) or 0)
        cur["latency_s"] = round(
            float(cur.get("latency_s", 0.0) or 0.0)
            + float(vals.get("latency_s", 0.0) or 0.0),
            3,
        )
    return merged


class UsageRepo(_Repo):
    """``task_usage`` 表仓储，负责全阶段调用/token 用量单源落库与 ``tasks.tokens`` 同步。"""

    def record_usage(  # noqa: PLR0913 -- usage 聚合全字段
        self,
        task_id: str,
        *,
        model: str,
        calls: int,
        prompt_tokens: int,
        completion_tokens: int,
        latency_s: float,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        truncated_calls: int = 0,
        by_stage: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        """在单事务内累加写入 ``task_usage`` 并同步更新 ``tasks.tokens``，杜绝双账漂移。"""
        now = time.time()
        with self._tx() as conn:
            cur_row = conn.execute(
                "SELECT by_stage_json FROM task_usage WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            existing_stages = (
                _parse_by_stage(cur_row["by_stage_json"]) if cur_row is not None else {}
            )
            merged_stages = _merge_by_stage(existing_stages, by_stage)
            by_stage_json = json.dumps(merged_stages, ensure_ascii=False)

            conn.execute(
                "INSERT INTO task_usage (task_id, model, calls, prompt_tokens,"
                " completion_tokens, cached_tokens, cache_write_tokens,"
                " reasoning_tokens, truncated_calls, by_stage_json, latency_s,"
                " updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(task_id) DO UPDATE SET"
                " model = excluded.model,"
                " calls = task_usage.calls + excluded.calls,"
                " prompt_tokens = task_usage.prompt_tokens + excluded.prompt_tokens,"
                " completion_tokens = task_usage.completion_tokens"
                "   + excluded.completion_tokens,"
                " cached_tokens = task_usage.cached_tokens + excluded.cached_tokens,"
                " cache_write_tokens = task_usage.cache_write_tokens"
                "   + excluded.cache_write_tokens,"
                " reasoning_tokens = task_usage.reasoning_tokens"
                "   + excluded.reasoning_tokens,"
                " truncated_calls = task_usage.truncated_calls"
                "   + excluded.truncated_calls,"
                " by_stage_json = excluded.by_stage_json,"
                " latency_s = task_usage.latency_s + excluded.latency_s,"
                " updated_at = excluded.updated_at",
                (
                    task_id,
                    model,
                    calls,
                    prompt_tokens,
                    completion_tokens,
                    cached_tokens,
                    cache_write_tokens,
                    reasoning_tokens,
                    truncated_calls,
                    by_stage_json,
                    latency_s,
                    now,
                ),
            )
            tot_row = conn.execute(
                "SELECT prompt_tokens + completion_tokens AS total_tokens"
                " FROM task_usage WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if tot_row is not None and int(tot_row["total_tokens"]) > 0:
                conn.execute(
                    "UPDATE tasks SET tokens = ?, updated_at = ? WHERE id = ?",
                    (int(tot_row["total_tokens"]), now, task_id),
                )

    def usage_for(self, task_id: str) -> dict[str, Any] | None:
        """读取 ``task_usage`` 聚合行并派生 ``cache_hit_rate`` 与 ``by_stage``；无记录返回 ``None``。"""
        row = self.conn.execute(
            "SELECT model, calls, prompt_tokens, completion_tokens,"
            " cached_tokens, cache_write_tokens, reasoning_tokens,"
            " truncated_calls, by_stage_json, latency_s"
            " FROM task_usage WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        prompt = int(row["prompt_tokens"])
        cached = int(row["cached_tokens"])
        return {
            "model": str(row["model"]),
            "calls": int(row["calls"]),
            "prompt_tokens": prompt,
            "completion_tokens": int(row["completion_tokens"]),
            "cached_tokens": cached,
            "cache_write_tokens": int(row["cache_write_tokens"]),
            "reasoning_tokens": int(row["reasoning_tokens"]),
            "truncated_calls": int(row["truncated_calls"]),
            "cache_hit_rate": usage_cache_hit_rate(prompt, cached),
            "latency_s": float(row["latency_s"]),
            "by_stage": _parse_by_stage(row["by_stage_json"]),
        }

    def recent_reader_tasks(self) -> Iterator[dict[str, Any]]:
        """按完成时间倒序读取本机阅读器任务，保留请求失败而未记用量的情况。"""
        rows = self.conn.execute("""
            SELECT t.model, t.config_json, t.status, t.started_at, t.finished_at,
                   COALESCE(u.calls, 0) AS calls,
                   COALESCE(u.truncated_calls, 0) AS truncated_calls,
                   CASE WHEN json_valid(u.by_stage_json)
                        THEN json_extract(u.by_stage_json, '$.retry.calls') END AS retries,
                   (EXISTS (SELECT 1 FROM files f WHERE f.task_id=t.id AND f.kind='dual_json')
                    AND EXISTS (SELECT 1 FROM files f WHERE f.task_id=t.id
                                AND f.kind IN ('zh_pdf','zh_html'))) AS readable
            FROM tasks t LEFT JOIN task_usage u ON u.task_id=t.id
            WHERE t.tenant='local' AND t.is_mock=0 AND t.auth_source!='header'
              AND t.kind IN ('arxiv','arxiv_html','upload_tex')
              AND t.status IN ('done','partial','fault')
              AND t.started_at IS NOT NULL AND t.finished_at >= t.started_at
              -- 重新入队或单块重译可能换渠道，旧用量（包括导入记录）仍按任务累计。
              AND t.execution_no=1
              AND COALESCE(CASE WHEN json_valid(u.by_stage_json)
                                THEN json_extract(u.by_stage_json,'$.retranslate.calls') END,0)=0
              AND (u.model IS NULL OR u.model=t.model)
              AND (u.calls > 0 OR (t.status='fault' AND
                   CASE WHEN json_valid(t.error_json)
                        THEN json_extract(t.error_json,'$.code') END GLOB 'provider_*'))
              AND CASE WHEN json_valid(t.options_json)
                       THEN COALESCE(json_extract(t.options_json,'$.served_by'),'{}')='{}' END
              AND NOT EXISTS (
                  SELECT 1 FROM task_events e WHERE e.task_id=t.id AND e.type='warning'
                    AND CASE WHEN json_valid(e.data)
                             THEN json_extract(e.data,'$.code') END='channel_fallback'
              )
            ORDER BY t.finished_at DESC, t.id DESC
        """)
        for row in rows:
            yield dict(row)
