"""本机翻译任务按渠道和上游模型的近期交付统计。"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from texlate.llm.channels import wire_model
from texlate.llm.gateway.client import normalize_base_url
from texlate.server.store import row_json

if TYPE_CHECKING:
    from texlate.llm.channels import ChannelRecord
    from texlate.server.store import Store

_LIMIT = 20


class ModelRuntime(BaseModel):
    """单渠道、单上游模型的样本汇总。时间戳为 Unix 秒。"""

    channel_id: str
    model: str
    tasks: int
    readable: int
    failed: int
    avg_duration_s: float
    calls: int
    retries: int
    truncated_calls: int
    last_success_at: float | None
    last_failure_at: float | None


class ChannelRuntimeResponse(BaseModel):
    """每个渠道与模型最多统计最近 limit 个可归因的任务。"""

    limit: int
    models: list[ModelRuntime]


def _summarize(channel_id: str, model: str, rows: list[dict[str, Any]]) -> ModelRuntime:
    readable = [r for r in rows if r["readable"] and r["status"] != "fault"]
    failed = [r for r in rows if r["status"] == "fault"]
    duration = sum(r["finished_at"] - r["started_at"] for r in rows)
    return ModelRuntime(
        channel_id=channel_id,
        model=model,
        tasks=len(rows),
        readable=len(readable),
        failed=len(failed),
        avg_duration_s=round(duration / len(rows), 3),
        calls=sum(r["calls"] for r in rows),
        retries=sum(r["retries"] for r in rows if isinstance(r["retries"], int)),
        truncated_calls=sum(r["truncated_calls"] for r in rows),
        last_success_at=readable[0]["finished_at"] if readable else None,
        last_failure_at=failed[0]["finished_at"] if failed else None,
    )


def channel_runtime(
    store: Store, channels: list[ChannelRecord]
) -> ChannelRuntimeResponse:
    """默认选路未存渠道 id，仅当端点与线名唯一确定渠道才归入样本。"""
    routes: dict[tuple[str, str], set[str]] = defaultdict(set)
    for channel in channels:
        for entry in channel.models:
            routes[normalize_base_url(channel.base_url), wire_model(entry)].add(
                channel.id
            )

    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in store.usage.recent_reader_tasks():
        config = row_json(row, "config_json")
        model = row["model"]
        url = normalize_base_url(str(config.get("base_url") or ""))
        ids = routes.get((url, model))
        if not ids or config.get("model", model) != model:
            continue
        cid = str(config.get("channel_id") or "")
        if not cid and len(ids) == 1:
            cid = next(iter(ids))
        if cid in ids and len(groups[cid, model]) < _LIMIT:
            groups[cid, model].append(row)
    return ChannelRuntimeResponse(
        limit=_LIMIT,
        models=[_summarize(cid, model, rows) for (cid, model), rows in groups.items()],
    )
