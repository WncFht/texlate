"""SSE 事件帧辨识联合模型，与服务端发射的全部事件严格一一对应。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from texlate.server.schemas.common import (
    ChunkStatus,
    TaskStage,
    TaskStatus,
    omit_none,
)
from texlate.server.schemas.tasks import (  # noqa: TC001 -- Pydantic 运行时求值
    TaskSnapshot,
)


class StageEventData(BaseModel):
    """``event: stage`` 载荷。"""

    stage: TaskStage
    progress: int
    message: str
    at: float


class ChunkEventItem(BaseModel):
    """``event: chunk`` 中的单块状态增量。"""

    seq: int
    status: ChunkStatus
    error_code: str | None = omit_none()


class ChunkEventData(BaseModel):
    """``event: chunk`` 载荷。"""

    done: int
    total: int
    cached: int
    failed: int
    items: list[ChunkEventItem]
    tokens: int | None = omit_none()
    prompt_tokens: int | None = omit_none()
    completion_tokens: int | None = omit_none()
    cached_tokens: int | None = omit_none()


class LogEventData(BaseModel):
    """``event: log`` 载荷。"""

    line: str


class WarningEventData(BaseModel):
    """``event: warning`` 载荷。"""

    code: str
    message: str


class ErrorEventData(BaseModel):
    """``event: error`` 载荷。"""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str
    retryable: bool
    stage: TaskStage | None = None
    chunk_seq: int | None = None


class DoneStats(BaseModel):
    """``event: done`` 中的完成汇总统计。"""

    model_config = ConfigDict(extra="allow")

    tokens: int = 0
    seconds: float = 0.0
    chunks_failed: int = 0


class DoneEventData(BaseModel):
    """``event: done`` 载荷。"""

    status: TaskStatus | Literal["deleted"]
    artifacts: dict[str, str]
    stats: DoneStats


class ResyncEventData(BaseModel):
    """``Last-Event-ID`` 落后于事件保留窗口时推送的 ``event: resync`` 载荷。"""

    gap_after: int
    resume_from: int


class FixloopRound(BaseModel):
    """单轮编译修复循环摘要。"""

    model_config = ConfigDict(extra="allow")

    round: int
    n_errors: int | None = omit_none()
    category: str | None = omit_none()
    sec: float | None = omit_none()
    died: bool | None = omit_none()


class FixloopCell(BaseModel):
    """编译修复循环汇总单元。"""

    model_config = ConfigDict(extra="allow")

    verdict: str | None = omit_none()
    rounds: list[FixloopRound] = Field(default_factory=list)
    setup: list[Any] | None = omit_none()
    installed: list[str] | None = omit_none()
    fallback_engine: str | None = omit_none()
    overlay_files: list[str] | None = omit_none()
    floor_restored: bool | None = omit_none()
    actions: list[Any] | None = omit_none()


class FixloopEventData(BaseModel):
    """``event: fixloop`` 载荷。"""

    model_config = ConfigDict(extra="allow")

    phase: Literal["round", "done"] = "done"
    round: FixloopRound | None = omit_none()
    cell: FixloopCell | None = omit_none()


class LogfixEventData(BaseModel):
    """``event: logfix`` 载荷。"""

    model_config = ConfigDict(extra="allow")

    phase: Literal["start", "progress", "done"] = "done"
    message: str | None = omit_none()
    enabled: bool | None = omit_none()
    cap: int | None = omit_none()
    errors: int | None = omit_none()
    retranslated: int | None = omit_none()
    fallback: int | None = omit_none()
    note: str | None = omit_none()


class SnapshotEventFrame(BaseModel):
    """SSE ``snapshot`` 初始快照帧（``id: 0``）。"""

    event: Literal["snapshot"]
    data: TaskSnapshot


class StageEventFrame(BaseModel):
    """SSE ``stage`` 阶段推进帧。"""

    event: Literal["stage"]
    data: StageEventData


class ChunkEventFrame(BaseModel):
    """SSE ``chunk`` 分块进度帧。"""

    event: Literal["chunk"]
    data: ChunkEventData


class LogEventFrame(BaseModel):
    """SSE ``log`` 日志帧。"""

    event: Literal["log"]
    data: LogEventData


class WarningEventFrame(BaseModel):
    """SSE ``warning`` 告警帧。"""

    event: Literal["warning"]
    data: WarningEventData


class ErrorEventFrame(BaseModel):
    """SSE ``error`` 错误帧。"""

    event: Literal["error"]
    data: ErrorEventData


class DoneEventFrame(BaseModel):
    """SSE ``done`` 终态完成帧。"""

    event: Literal["done"]
    data: DoneEventData


class ResyncEventFrame(BaseModel):
    """SSE ``resync`` 缺口重同步帧。"""

    event: Literal["resync"]
    data: ResyncEventData


class FixloopEventFrame(BaseModel):
    """SSE ``fixloop`` 编译修复帧。"""

    event: Literal["fixloop"]
    data: FixloopEventData


class LogfixEventFrame(BaseModel):
    """SSE ``logfix`` 日志定向修复帧。"""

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
