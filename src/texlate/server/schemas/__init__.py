"""服务端第 0 层 Pydantic v2 HTTP/SSE 契约模型包与 OpenAPI 定制安装器。

静态导出全部契约模型与常量，不导入 ``server/{store,http,routers,runner,app}``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi.openapi.utils import get_openapi

from texlate.server.schemas.common import (
    ACTIVE_STATUSES,
    CHUNK_STATUSES,
    CONCRETE_ENGINES,
    ENGINE_NAMES,
    ERROR_CODES,
    KIND_URL,
    RESERVED_OPTION_KEYS,
    RETRYABLE_STATUSES,
    SNAPSHOT_OPTS_DROP,
    SSE_EVENT_TYPES,
    STAGES,
    TARGET_LANGS,
    TASK_KINDS,
    TASK_STATUSES,
    TERMINAL_STATUSES,
    URL_KIND,
    ActiveStatus,
    ApiErrorBody,
    ChunkStatus,
    DbArtifactKind,
    EngineName,
    ErrorCode,
    OkResponse,
    PublishedEngine,
    RetryableStatus,
    SseEventType,
    TargetLang,
    TaskKind,
    TaskStage,
    TaskStatus,
    TerminalStatus,
    UrlArtifactKind,
    omit_none,
)
from texlate.server.schemas.discover import (
    FEED_INTERVALS,
    FEED_SORTS,
    AxCitation,
    AxSummary,
    DiscoverFeedResponse,
    DiscoverHit,
    DiscoverOverviewResponse,
    DiscoverPaper,
    FeedInterval,
    FeedSort,
)
from texlate.server.schemas.events import (
    TASK_EVENT_FRAME_ADAPTER,
    ChunkEventData,
    ChunkEventFrame,
    ChunkEventItem,
    DoneEventData,
    DoneEventFrame,
    DoneStats,
    ErrorEventData,
    ErrorEventFrame,
    FixloopCell,
    FixloopEventData,
    FixloopEventFrame,
    FixloopRound,
    LogEventData,
    LogEventFrame,
    LogfixEventData,
    LogfixEventFrame,
    ResyncEventData,
    ResyncEventFrame,
    SnapshotEventFrame,
    StageEventData,
    StageEventFrame,
    TaskEventFrame,
    WarningEventData,
    WarningEventFrame,
)
from texlate.server.schemas.files import FileEntry, FileManifestResponse
from texlate.server.schemas.meta import (
    CompilerAvailability,
    HealthResponse,
    LocalHealthResponse,
    ServerHealthResponse,
)
from texlate.server.schemas.reader import (
    Alignment,
    AlignmentHeights,
    AlignmentPair,
    AlignmentRegion,
    AlignResponse,
    DualChunk,
    DualDocMeta,
    DualDocuments,
    DualJson,
    GeomapMath,
    GeomapSent,
    Pos,
    ReaderDoc,
    ReaderDocuments,
    ReaderInfoResponse,
    ReaderMode,
    ReaderSide,
    ReaderViewKind,
    ReadingPositions,
    ReadingState,
    RegionCoord,
    SentMapV2,
    SentRect,
    SeqPosEntry,
)
from texlate.server.schemas.refs import (
    KeptRef,
    KeptRefPutRequest,
    KeptRefsResponse,
    KeptRefStatusResponse,
    RefLookupItem,
    RefMeta,
    RefsLookupRequest,
    RefsLookupResponse,
)
from texlate.server.schemas.settings import (
    SETTINGS_FIELDS,
    SettingsModel,
    SettingsPutRequest,
    SettingsResponse,
)
from texlate.server.schemas.share import SharePackResponse
from texlate.server.schemas.srccut import (
    LatexCutMode,
    LatexCutRequest,
    LatexCutResponse,
)
from texlate.server.schemas.tasks import (
    OPTIONS_JSON_CAP,
    AcceptedResponse,
    ArxivVersionsResponse,
    FrontMatterOptions,
    RetranslateChunkResponse,
    RetryRequest,
    SlimReport,
    StageUsage,
    TaskCancelResponse,
    TaskChunkRow,
    TaskChunksPage,
    TaskCore,
    TaskCounters,
    TaskDeleteResponse,
    TaskError,
    TaskListItem,
    TaskListResponse,
    TaskOptions,
    TaskSnapshot,
    TaskUsage,
    TranslateRequest,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from pydantic import BaseModel

_REF_TEMPLATE = "#/components/schemas/{model}"

#: 非路由签名直绑但需注入 ``components.schemas`` 的辅助模型（错误体、产物契约、双形态健康检查）。
_EXTRA_OPENAPI_MODELS: tuple[type[BaseModel], ...] = (
    ApiErrorBody,
    DualJson,
    GeomapMath,
    GeomapSent,
    LocalHealthResponse,
    SentMapV2,
    ServerHealthResponse,
)


def _merge_json_schema(
    target_schemas: dict[str, Any], name: str, raw: dict[str, Any]
) -> None:
    """将 Pydantic 生成的 JSON Schema 及其 ``$defs`` 合并写入 ``components.schemas``。"""
    defs = raw.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            target_schemas.setdefault(def_name, def_schema)
    target_schemas[name] = raw


def _collapse_omit_none(node: object) -> object:
    """递归处理 ``x-omit-none`` 标记：移除扩展键并将 ``anyOf: [T, null]`` 折叠为非空可选类型。"""
    if isinstance(node, list):
        return [_collapse_omit_none(item) for item in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {k: _collapse_omit_none(v) for k, v in node.items()}
    if not out.pop("x-omit-none", False):
        return out

    if out.get("default") is None:
        out.pop("default", None)

    any_of = out.get("anyOf")
    if isinstance(any_of, list):
        non_null = [sub for sub in any_of if sub != {"type": "null"}]
        if len(non_null) == 1 and isinstance(non_null[0], dict):
            single = non_null[0]
            out.pop("anyOf")
            # 保留外层元数据（如 title/description），合并唯一非空分支结构
            for k, v in single.items():
                out.setdefault(k, v)
        elif non_null:
            out["anyOf"] = non_null
    return out


def install_openapi_schemas(app: FastAPI) -> None:
    """为 FastAPI 应用安装确定性 OpenAPI 生成器。

    - 注入 ``TaskEventFrame`` 辨识联合模型及错误/产物/双形态健康检查模型；
    - 折叠带 ``x-omit-none`` 标记的可选字段，消除响应契约中的虚假 ``| null``；
    - 为 ``GET /api/task/{task_id}`` 200 响应声明 ``text/event-stream`` 流契约。
    """

    def _custom_openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            openapi_version=app.openapi_version,
            description=app.description,
            routes=app.routes,
        )
        components = schema.setdefault("components", {})
        schemas: dict[str, Any] = components.setdefault("schemas", {})

        ev_schema = TASK_EVENT_FRAME_ADAPTER.json_schema(ref_template=_REF_TEMPLATE)
        _merge_json_schema(schemas, "TaskEventFrame", ev_schema)

        for model in _EXTRA_OPENAPI_MODELS:
            raw = model.model_json_schema(ref_template=_REF_TEMPLATE)
            _merge_json_schema(schemas, model.__name__, raw)

        collapsed = _collapse_omit_none(schemas)
        if isinstance(collapsed, dict):
            components["schemas"] = dict(sorted(collapsed.items()))

        task_path = schema.get("paths", {}).get("/api/task/{task_id}", {})
        task_get = task_path.get("get")
        if isinstance(task_get, dict):
            resp_200 = task_get.setdefault("responses", {}).setdefault(
                "200", {"description": "Task Snapshot or SSE Stream"}
            )
            content = resp_200.setdefault("content", {})
            content["text/event-stream"] = {
                "schema": {"$ref": "#/components/schemas/TaskEventFrame"}
            }

        app.openapi_schema = schema
        return schema

    cast("Any", app).openapi = _custom_openapi


__all__ = [
    "ACTIVE_STATUSES",
    "CHUNK_STATUSES",
    "CONCRETE_ENGINES",
    "ENGINE_NAMES",
    "ERROR_CODES",
    "FEED_INTERVALS",
    "FEED_SORTS",
    "KIND_URL",
    "OPTIONS_JSON_CAP",
    "RESERVED_OPTION_KEYS",
    "RETRYABLE_STATUSES",
    "SETTINGS_FIELDS",
    "SNAPSHOT_OPTS_DROP",
    "SSE_EVENT_TYPES",
    "STAGES",
    "TARGET_LANGS",
    "TASK_EVENT_FRAME_ADAPTER",
    "TASK_KINDS",
    "TASK_STATUSES",
    "TERMINAL_STATUSES",
    "URL_KIND",
    "AcceptedResponse",
    "ActiveStatus",
    "AlignResponse",
    "Alignment",
    "AlignmentHeights",
    "AlignmentPair",
    "AlignmentRegion",
    "ApiErrorBody",
    "ArxivVersionsResponse",
    "AxCitation",
    "AxSummary",
    "ChunkEventData",
    "ChunkEventFrame",
    "ChunkEventItem",
    "ChunkStatus",
    "CompilerAvailability",
    "DbArtifactKind",
    "DiscoverFeedResponse",
    "DiscoverHit",
    "DiscoverOverviewResponse",
    "DiscoverPaper",
    "DoneEventData",
    "DoneEventFrame",
    "DoneStats",
    "DualChunk",
    "DualDocMeta",
    "DualDocuments",
    "DualJson",
    "EngineName",
    "ErrorCode",
    "ErrorEventData",
    "ErrorEventFrame",
    "FeedInterval",
    "FeedSort",
    "FileEntry",
    "FileManifestResponse",
    "FixloopCell",
    "FixloopEventData",
    "FixloopEventFrame",
    "FixloopRound",
    "FrontMatterOptions",
    "GeomapMath",
    "GeomapSent",
    "HealthResponse",
    "KeptRef",
    "KeptRefPutRequest",
    "KeptRefStatusResponse",
    "KeptRefsResponse",
    "LatexCutMode",
    "LatexCutRequest",
    "LatexCutResponse",
    "LocalHealthResponse",
    "LogEventData",
    "LogEventFrame",
    "LogfixEventData",
    "LogfixEventFrame",
    "OkResponse",
    "Pos",
    "PublishedEngine",
    "ReaderDoc",
    "ReaderDocuments",
    "ReaderInfoResponse",
    "ReaderMode",
    "ReaderSide",
    "ReaderViewKind",
    "ReadingPositions",
    "ReadingState",
    "RefLookupItem",
    "RefMeta",
    "RefsLookupRequest",
    "RefsLookupResponse",
    "RegionCoord",
    "ResyncEventData",
    "ResyncEventFrame",
    "RetranslateChunkResponse",
    "RetryRequest",
    "RetryableStatus",
    "SentMapV2",
    "SentRect",
    "SeqPosEntry",
    "ServerHealthResponse",
    "SettingsModel",
    "SettingsPutRequest",
    "SettingsResponse",
    "SharePackResponse",
    "SlimReport",
    "SnapshotEventFrame",
    "SseEventType",
    "StageEventData",
    "StageEventFrame",
    "StageUsage",
    "TargetLang",
    "TaskCancelResponse",
    "TaskChunkRow",
    "TaskChunksPage",
    "TaskCore",
    "TaskCounters",
    "TaskDeleteResponse",
    "TaskError",
    "TaskEventFrame",
    "TaskKind",
    "TaskListItem",
    "TaskListResponse",
    "TaskOptions",
    "TaskSnapshot",
    "TaskStage",
    "TaskStatus",
    "TaskUsage",
    "TerminalStatus",
    "TranslateRequest",
    "UrlArtifactKind",
    "WarningEventData",
    "WarningEventFrame",
    "install_openapi_schemas",
    "omit_none",
]
