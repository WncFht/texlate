"""Task lifecycle, chunk pagination, slim, and hjfy-compat Pydantic v2 schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from texlate.server.schemas.common import (  # noqa: TC001 -- Pydantic runtime schema evaluation
    ChunkStatus,
    PublishedEngine,
    TargetLang,
    TaskKind,
    TaskStage,
    TaskStatus,
)


class TaskCounters(BaseModel):
    """Chunk progress and token counter summary."""

    total: int = 0
    done: int = 0
    cached: int = 0
    failed: int = 0
    tokens: int = 0


class TaskError(BaseModel):
    """Structured task error payload persisted in ``tasks.error_json``."""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str
    retryable: bool = False
    reject_at: str | None = None


class TaskUsage(BaseModel):
    """Aggregated LLM call / token / latency metrics for a task."""

    model: str = ""
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    latency_s: float = 0.0


class TaskSnapshot(BaseModel):
    """Full single-task snapshot (``GET /api/task/{task_id}`` and SSE ``snapshot`` frame)."""

    task_id: str
    kind: TaskKind
    status: TaskStatus
    progress: int
    message: str
    created_at: float
    updated_at: float
    counters: TaskCounters
    warnings: list[str] = Field(default_factory=list)
    error: TaskError | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)
    published_rev: int = 0
    published_engine: PublishedEngine | None = None
    last_seq: int = 0
    stage: TaskStage | None = None
    title: str | None = None
    arxiv_id: str | None = None
    target_lang: str | None = None
    model: str | None = None
    usage: TaskUsage | None = None
    queue_position: int | None = None
    options: dict[str, Any] | None = None
    glossary: str | None = None


class TaskListItem(BaseModel):
    """Compact task row returned by ``GET /api/tasks``."""

    task_id: str
    kind: TaskKind
    status: TaskStatus
    stage: TaskStage | None = None
    progress: int
    message: str
    title: str
    arxiv_id: str | None = None
    source_name: str
    target_lang: str
    model: str
    created_at: float
    updated_at: float
    counters: TaskCounters
    error: TaskError | None = None
    published_rev: int = 0
    published_engine: PublishedEngine | None = None
    last_seq: int


class TaskListResponse(BaseModel):
    """Paginated tenant task list response (``GET /api/tasks``)."""

    tasks: list[TaskListItem]
    total: int


class TranslateRequest(BaseModel):
    """Request body for ``POST /api/arxiv/{arxiv_id}/translate``."""

    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    target_lang: TargetLang | None = None
    glossary: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class RetryRequest(BaseModel):
    """Request body for ``POST /api/task/{task_id}/retry``."""

    model_config = ConfigDict(extra="forbid")

    main: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class AcceptedResponse(BaseModel):
    """Unified 202/200 response for task creation, upload, share import, and retry."""

    task_id: str
    status: TaskStatus
    events_url: str
    reader_url: str | None = None
    cache: str | None = None
    reused: bool | None = None


class TaskChunkRow(BaseModel):
    """Single chunk projection returned by ``GET /api/task/{task_id}/chunks``."""

    seq: int
    chunk_id: str
    kind: str
    status: ChunkStatus
    en: str
    zh: str


class TaskChunksPage(BaseModel):
    """Paginated or seq-filtered chunks response."""

    chunks: list[TaskChunkRow]
    total: int


class TaskCancelResponse(BaseModel):
    """Response for ``POST /api/task/{task_id}/cancel``."""

    task_id: str
    status: Literal["cancelled"] = "cancelled"


class TaskDeleteResponse(BaseModel):
    """Response for ``DELETE /api/task/{task_id}``."""

    task_id: str
    status: Literal["deleted"] = "deleted"


class RetranslateChunkResponse(BaseModel):
    """Response for ``POST /api/task/{task_id}/chunk/{seq}/retranslate``."""

    task_id: str
    seq: int
    status: Literal["queued"] = "queued"


class SlimReport(BaseModel):
    """Response for ``POST /api/tasks/slim``."""

    slimmed: int
    freed_bytes: int


class HjfyStatusResponse(BaseModel):
    """Response for ``GET /api/arxivStatus/{arxiv_id}``."""

    status: Literal["start", "finished", "failed", "error", "fault"]
    info: str
    progress: int
    task_id: str


class HjfyFilesData(BaseModel):
    """Nested ``data`` payload for ``GET /api/arxivFiles/{arxiv_id}``."""

    id: str
    title: str
    origin: str
    zhCN: str  # noqa: N815 -- hjfy compat wire key
    zhCNTar: str  # noqa: N815 -- hjfy compat wire key
    isDeepSeek: bool  # noqa: N815 -- hjfy compat wire key


class HjfyFilesResponse(BaseModel):
    """Response for ``GET /api/arxivFiles/{arxiv_id}``."""

    status: int
    msg: str
    data: HjfyFilesData


__all__ = [
    "AcceptedResponse",
    "HjfyFilesData",
    "HjfyFilesResponse",
    "HjfyStatusResponse",
    "RetranslateChunkResponse",
    "RetryRequest",
    "SlimReport",
    "TaskCancelResponse",
    "TaskChunkRow",
    "TaskChunksPage",
    "TaskCounters",
    "TaskDeleteResponse",
    "TaskError",
    "TaskListItem",
    "TaskListResponse",
    "TaskSnapshot",
    "TaskUsage",
    "TranslateRequest",
]
