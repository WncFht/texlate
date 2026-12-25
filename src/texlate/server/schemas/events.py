"""Typed SSE event frame discriminated union strictly matching emitted events.

Every variant in ``TaskEventFrame`` corresponds 1:1 to an event emitted by
``server/runner.py``, ``server/events.py``, or ``server/routers/tasks.py``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from texlate.server.schemas.common import (  # noqa: TC001 -- Pydantic runtime schema evaluation
    ChunkStatus,
    TaskStage,
    TaskStatus,
)
from texlate.server.schemas.tasks import (  # noqa: TC001 -- Pydantic runtime schema evaluation
    TaskSnapshot,
)


class StageEventData(BaseModel):
    """Payload for ``event: stage``."""

    stage: TaskStage
    progress: int
    message: str
    at: float


class ChunkEventItem(BaseModel):
    """Per-chunk status delta inside ``event: chunk``."""

    seq: int
    status: ChunkStatus
    error_code: str | None = None


class ChunkEventData(BaseModel):
    """Payload for ``event: chunk``."""

    done: int
    total: int
    cached: int
    failed: int
    items: list[ChunkEventItem]


class LogEventData(BaseModel):
    """Payload for ``event: log``."""

    line: str


class WarningEventData(BaseModel):
    """Payload for ``event: warning``."""

    code: str
    message: str


class ErrorEventData(BaseModel):
    """Payload for ``event: error``."""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str
    retryable: bool
    stage: TaskStage | None = None
    chunk_seq: int | None = None


class DoneStats(BaseModel):
    """Completion stats summary inside ``event: done``."""

    model_config = ConfigDict(extra="allow")

    tokens: int = 0
    seconds: float = 0.0
    chunks_failed: int = 0


class DoneEventData(BaseModel):
    """Payload for ``event: done``."""

    status: TaskStatus | Literal["deleted"]
    artifacts: dict[str, str]
    stats: DoneStats


class ResyncEventData(BaseModel):
    """Payload for ``event: resync`` when ``Last-Event-ID`` fell behind retention."""

    gap_after: int
    resume_from: int


class FixloopRound(BaseModel):
    """Single fixloop iteration summary."""

    model_config = ConfigDict(extra="allow")

    round: int
    n_errors: int | None = None
    category: str | None = None
    sec: float | None = None
    died: bool | None = None


class FixloopCell(BaseModel):
    """Completed fixloop summary cell."""

    model_config = ConfigDict(extra="allow")

    verdict: str | None = None
    rounds: list[FixloopRound] = Field(default_factory=list)
    setup: list[Any] | None = None
    installed: list[str] | None = None
    fallback_engine: str | None = None
    overlay_files: list[str] | None = None
    floor_restored: bool | None = None
    actions: list[Any] | None = None


class FixloopEventData(BaseModel):
    """Payload for ``event: fixloop``."""

    model_config = ConfigDict(extra="allow")

    phase: Literal["round", "done"] = "done"
    round: FixloopRound | None = None
    cell: FixloopCell | None = None


class LogfixEventData(BaseModel):
    """Payload for ``event: logfix``."""

    model_config = ConfigDict(extra="allow")

    phase: Literal["start", "progress", "done"] = "done"
    message: str | None = None
    enabled: bool | None = None
    cap: int | None = None
    errors: int | None = None
    retranslated: int | None = None
    fallback: int | None = None
    note: str | None = None


class SnapshotEventFrame(BaseModel):
    """SSE ``snapshot`` frame (synthetic initial frame, ``id: 0``)."""

    event: Literal["snapshot"]
    data: TaskSnapshot


class StageEventFrame(BaseModel):
    """SSE ``stage`` frame."""

    event: Literal["stage"]
    data: StageEventData


class ChunkEventFrame(BaseModel):
    """SSE ``chunk`` frame."""

    event: Literal["chunk"]
    data: ChunkEventData


class LogEventFrame(BaseModel):
    """SSE ``log`` frame."""

    event: Literal["log"]
    data: LogEventData


class WarningEventFrame(BaseModel):
    """SSE ``warning`` frame."""

    event: Literal["warning"]
    data: WarningEventData


class ErrorEventFrame(BaseModel):
    """SSE ``error`` frame."""

    event: Literal["error"]
    data: ErrorEventData


class DoneEventFrame(BaseModel):
    """SSE ``done`` frame."""

    event: Literal["done"]
    data: DoneEventData


class ResyncEventFrame(BaseModel):
    """SSE ``resync`` frame."""

    event: Literal["resync"]
    data: ResyncEventData


class FixloopEventFrame(BaseModel):
    """SSE ``fixloop`` frame."""

    event: Literal["fixloop"]
    data: FixloopEventData


class LogfixEventFrame(BaseModel):
    """SSE ``logfix`` frame."""

    event: Literal["logfix"]
    data: LogfixEventData


TaskEventFrame = Annotated[
    SnapshotEventFrame
    | StageEventFrame
    | ChunkEventFrame
    | LogEventFrame
    | WarningEventFrame
    | ErrorEventFrame
    | DoneEventFrame
    | ResyncEventFrame
    | FixloopEventFrame
    | LogfixEventFrame,
    Field(discriminator="event"),
]

TASK_EVENT_FRAME_ADAPTER: TypeAdapter[Any] = TypeAdapter(TaskEventFrame)

__all__ = [
    "TASK_EVENT_FRAME_ADAPTER",
    "ChunkEventData",
    "ChunkEventFrame",
    "ChunkEventItem",
    "DoneEventData",
    "DoneEventFrame",
    "DoneStats",
    "ErrorEventData",
    "ErrorEventFrame",
    "FixloopCell",
    "FixloopEventData",
    "FixloopEventFrame",
    "FixloopRound",
    "LogEventData",
    "LogEventFrame",
    "LogfixEventData",
    "LogfixEventFrame",
    "ResyncEventData",
    "ResyncEventFrame",
    "SnapshotEventFrame",
    "StageEventData",
    "StageEventFrame",
    "TaskEventFrame",
    "WarningEventData",
    "WarningEventFrame",
]
