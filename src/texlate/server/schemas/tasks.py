"""任务生命周期、分块分页、任务选项与清理接口的 Pydantic v2 模型。"""

from __future__ import annotations

import json
from typing import Any, Final, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
)

from texlate.core.contracts import DEFAULT_AUTO_GLOSSARY
from texlate.server.schemas.common import (
    RESERVED_OPTION_KEYS,
    ChunkStatus,
    EngineName,
    ErrorCode,
    PublishedEngine,
    TargetLang,
    TaskKind,
    TaskStage,
    TaskStatus,
    omit_none,
)

#: ``options`` 落库序列化上限（64KB），防止超大自由键值污染 ``tasks.options_json``。
OPTIONS_JSON_CAP: Final[int] = 65536


class TaskCounters(BaseModel):
    """任务分块进度与 token 计数摘要。"""

    total: int = 0
    done: int = 0
    cached: int = 0
    failed: int = 0
    tokens: int = 0


class TaskError(BaseModel):
    """持久化在 ``tasks.error_json`` 中的结构化错误对象。"""

    model_config = ConfigDict(extra="allow")

    code: ErrorCode
    message: str
    retryable: bool = False
    reject_at: str | None = omit_none()


class StageUsage(BaseModel):
    """单个调用阶段（translate/retry/autogloss/env_judge/resid/logfix/llmfix/retranslate）的用量明细。"""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    truncated_calls: int = 0
    latency_s: float = 0.0


class TaskUsage(BaseModel):
    """任务级 LLM 调用次数、token、缓存命中率、分阶段明细与耗时聚合统计。"""

    model: str = ""
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    truncated_calls: int = 0
    cache_hit_rate: float = 0.0
    latency_s: float = 0.0
    by_stage: dict[str, StageUsage] = Field(default_factory=dict)


class FrontMatterOptions(BaseModel):
    """论文前置内容（摘要/标题/作者）翻译开关。"""

    model_config = ConfigDict(extra="forbid")

    abstract: bool | None = omit_none()
    title: bool | None = omit_none()
    author: bool | None = omit_none()


class TaskOptions(BaseModel):
    """任务提交、重试与快照回显的强类型可选参数集合。"""

    model_config = ConfigDict(extra="allow")

    context_guidance: bool | None = omit_none()
    auto_glossary: bool | None = omit_none()
    concurrency: StrictInt | None = omit_none()
    engine: EngineName | None = omit_none()
    prefer: Literal["reuse", "fresh"] | None = omit_none()
    source: Literal["eprint", "html"] | None = omit_none()
    share_pack: bool | None = omit_none()
    front_matter: FrontMatterOptions | None = omit_none()
    main: str | None = omit_none()
    glossary: str | None = omit_none()
    channel_id: str | None = omit_none()
    retry_model: str | None = omit_none()
    fixloop: bool | None = omit_none()
    logfix: bool | None = omit_none()
    fixloop_llm: bool | None = omit_none()
    env_judge: bool | None = omit_none()
    resid_sweep: bool | None = omit_none()
    seq_marks: bool | None = omit_none()
    qps: StrictInt | None = omit_none()
    pages: str | None = omit_none()
    dual: bool | None = omit_none()
    alternating: bool | None = omit_none()
    send_temperature: bool | None = omit_none()
    custom_system_prompt: str | None = omit_none()

    @field_validator("engine", "prefer", "source", mode="before")
    @classmethod
    def _empty_to_none(cls, v: object) -> object:
        return None if v == "" else v

    @field_validator("channel_id", mode="before")
    @classmethod
    def _non_blank_channel_id(cls, v: object) -> object:
        if v is None or (isinstance(v, str) and not v.strip()):
            msg = "channel_id 须为非空渠道 ID"
            raise ValueError(msg)
        return v

    @field_validator("concurrency", mode="after")
    @classmethod
    def _clamp_concurrency(cls, v: int | None) -> int | None:
        return None if v is None else max(1, min(16, v))

    def cleaned(
        self,
        *,
        inject_defaults: bool = False,
        extra_glossary: str | None = None,
    ) -> dict[str, Any]:
        """导出归一化选项字典：剥离系统保留键、按需注入默认值并检查序列化上限。"""
        data = {
            k: v
            for k, v in self.model_dump(exclude_unset=True, exclude_none=True).items()
            if k not in RESERVED_OPTION_KEYS
        }
        if extra_glossary:
            data["glossary"] = extra_glossary
        if inject_defaults:
            data.setdefault("source", "eprint")
            data.setdefault("auto_glossary", DEFAULT_AUTO_GLOSSARY)
        raw = json.dumps(data, ensure_ascii=False)
        if len(raw.encode("utf-8")) > OPTIONS_JSON_CAP:
            msg = f"options 序列化超 {OPTIONS_JSON_CAP}B"
            raise ValueError(msg)
        return data


class TaskCore(BaseModel):
    """任务列表行与完整快照共享的公共契约字段。"""

    task_id: str
    kind: TaskKind
    status: TaskStatus
    progress: int
    message: str
    created_at: float
    updated_at: float
    counters: TaskCounters
    published_rev: int
    last_seq: int
    readable: bool = False
    shareable: bool = False
    last_read_at: float | None = omit_none()
    error: TaskError | None = None
    published_engine: PublishedEngine | None = None
    stage: TaskStage | None = None
    arxiv_id: str | None = None

    def dump_wire(self) -> dict[str, Any]:
        """序列化为线载荷：仅省略带 ``x-omit-none`` 的空字段，保留显式 ``null`` 契约。"""
        data = self.model_dump()
        for name, info in type(self).model_fields.items():
            extra = info.json_schema_extra
            if (
                data.get(name) is None
                and isinstance(extra, dict)
                and extra.get("x-omit-none")
            ):
                data.pop(name, None)
        return data


class TaskSnapshot(TaskCore):
    """单任务完整快照（``GET /api/task/{task_id}`` 与 SSE ``snapshot`` 帧）。"""

    warnings: list[str]
    artifacts: dict[str, str]
    title: str | None = omit_none()
    source_name: str | None = omit_none()
    target_lang: TargetLang | None = omit_none()
    model: str | None = omit_none()
    usage: TaskUsage | None = omit_none()
    queue_position: int | None = omit_none()
    options: dict[str, Any] | None = omit_none()
    glossary: str | None = omit_none()


class TaskListItem(TaskCore):
    """任务列表精简行（``GET /api/tasks``）。"""

    title: str
    source_name: str
    target_lang: TargetLang
    model: str


class TaskListResponse(BaseModel):
    """分页任务列表响应（``GET /api/tasks``）。"""

    tasks: list[TaskListItem]
    total: int


class TranslateRequest(BaseModel):
    """``POST /api/arxiv/{arxiv_id}/translate`` 请求体。"""

    model_config = ConfigDict(extra="ignore")

    model: str | None = omit_none()
    target_lang: TargetLang | None = omit_none()
    glossary: str | None = omit_none()
    options: TaskOptions = Field(default_factory=TaskOptions)

    @field_validator("target_lang", mode="before")
    @classmethod
    def _empty_lang_to_none(cls, v: object) -> object:
        return None if v == "" else v

    @field_validator("options", mode="before")
    @classmethod
    def _none_options_to_dict(cls, v: object) -> object:
        return {} if v is None else v


class RetryRequest(BaseModel):
    """``POST /api/task/{task_id}/retry`` 请求体。"""

    model_config = ConfigDict(extra="forbid")

    main: str | None = omit_none()
    options: TaskOptions = Field(default_factory=TaskOptions)


class AcceptedResponse(BaseModel):
    """任务创建、上传、共享导入与重试的统一 202/200 响应。"""

    task_id: str
    status: TaskStatus
    events_url: str
    reader_url: str | None = omit_none()
    cache: str | None = omit_none()
    reused: bool | None = omit_none()


class TaskChunkRow(BaseModel):
    """``GET /api/task/{task_id}/chunks`` 返回的单条分块视图。"""

    seq: int
    chunk_id: str
    kind: str
    status: ChunkStatus
    en: str
    zh: str


class TaskChunksPage(BaseModel):
    """分块分页或按序号集合查询响应。"""

    chunks: list[TaskChunkRow]
    total: int


class TaskCancelResponse(BaseModel):
    """``POST /api/task/{task_id}/cancel`` 响应。"""

    task_id: str
    status: Literal["cancelled"] = "cancelled"


class TaskDeleteResponse(BaseModel):
    """``DELETE /api/task/{task_id}`` 响应。"""

    task_id: str
    status: Literal["deleted"] = "deleted"


class RetranslateChunkResponse(BaseModel):
    """``POST /api/task/{task_id}/chunk/{seq}/retranslate`` 响应。"""

    task_id: str
    seq: int
    status: Literal["queued"] = "queued"


class SlimReport(BaseModel):
    """``POST /api/tasks/slim`` 产物瘦身统计响应。"""

    slimmed: int
    freed_bytes: int


class ArxivVersionsResponse(BaseModel):
    """``GET /api/arxiv/{arxiv_id}/versions`` 版本发现响应。"""

    arxiv_id: str
    latest: int | None
    versions: list[str]


__all__ = [
    "OPTIONS_JSON_CAP",
    "AcceptedResponse",
    "ArxivVersionsResponse",
    "FrontMatterOptions",
    "RetranslateChunkResponse",
    "RetryRequest",
    "SlimReport",
    "StageUsage",
    "TaskCancelResponse",
    "TaskChunkRow",
    "TaskChunksPage",
    "TaskCore",
    "TaskCounters",
    "TaskDeleteResponse",
    "TaskError",
    "TaskListItem",
    "TaskListResponse",
    "TaskOptions",
    "TaskSnapshot",
    "TaskUsage",
    "TranslateRequest",
]
