"""Layer-0 Pydantic v2 HTTP/SSE contract schemas & OpenAPI schema installer.

Static exports only (zero ``def __getattr__``); imports zero modules from
``server/{store,http,routers,runner,app}``.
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
    DualChunk,
    DualDocMeta,
    DualDocuments,
    DualJson,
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
from texlate.server.schemas.settings import SettingsPutRequest, SettingsResponse
from texlate.server.schemas.share import SharePackResponse
from texlate.server.schemas.srccut import (
    LatexCutMode,
    LatexCutRequest,
    LatexCutResponse,
)
from texlate.server.schemas.tasks import (
    AcceptedResponse,
    HjfyFilesData,
    HjfyFilesResponse,
    HjfyStatusResponse,
    RetranslateChunkResponse,
    RetryRequest,
    SlimReport,
    TaskCancelResponse,
    TaskChunkRow,
    TaskChunksPage,
    TaskCounters,
    TaskDeleteResponse,
    TaskError,
    TaskListItem,
    TaskListResponse,
    TaskSnapshot,
    TaskUsage,
    TranslateRequest,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from pydantic import BaseModel

_REF_TEMPLATE = "#/components/schemas/{model}"

#: Extra Pydantic models injected into ``components.schemas`` even when routes
#: parse JSON via ``_read_body`` or stream via SSE/artifacts.
_EXTRA_OPENAPI_MODELS: tuple[type[BaseModel], ...] = (
    ApiErrorBody,
    DualJson,
    TranslateRequest,
    RetryRequest,
    SettingsPutRequest,
    ReadingState,
    RefsLookupRequest,
    KeptRefPutRequest,
    LatexCutRequest,
    LocalHealthResponse,
    ServerHealthResponse,
)


def _merge_json_schema(
    target_schemas: dict[str, Any], name: str, raw: dict[str, Any]
) -> None:
    """Merge a Pydantic JSON schema and its ``$defs`` into ``components.schemas``."""
    defs = raw.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            target_schemas.setdefault(def_name, def_schema)
    target_schemas[name] = raw


def install_openapi_schemas(app: FastAPI) -> None:
    """Attach deterministic OpenAPI customization injecting SSE & auxiliary schemas.

    - Injects ``TaskEventFrame`` (discriminated union), ``ApiErrorBody``, ``DualJson``,
      and request/health models into ``components.schemas`` with sorted keys.
    - Annotates ``GET /api/task/{task_id}`` 200 response with ``text/event-stream``
      referencing ``#/components/schemas/TaskEventFrame``.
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

        # Inject TaskEventFrame discriminated union
        ev_schema = TASK_EVENT_FRAME_ADAPTER.json_schema(ref_template=_REF_TEMPLATE)
        _merge_json_schema(schemas, "TaskEventFrame", ev_schema)

        # Inject extra models (error body, artifact schemas, request DTOs)
        for model in _EXTRA_OPENAPI_MODELS:
            raw = model.model_json_schema(ref_template=_REF_TEMPLATE)
            _merge_json_schema(schemas, model.__name__, raw)

        # Deterministic sorted component schemas
        components["schemas"] = dict(sorted(schemas.items()))

        # Advertise text/event-stream on GET /api/task/{task_id}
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
    "RESERVED_OPTION_KEYS",
    "RETRYABLE_STATUSES",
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
    "Alignment",
    "AlignmentHeights",
    "AlignmentPair",
    "AlignmentRegion",
    "ApiErrorBody",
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
    "HealthResponse",
    "HjfyFilesData",
    "HjfyFilesResponse",
    "HjfyStatusResponse",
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
    "SeqPosEntry",
    "ServerHealthResponse",
    "SettingsPutRequest",
    "SettingsResponse",
    "SharePackResponse",
    "SlimReport",
    "SnapshotEventFrame",
    "SseEventType",
    "StageEventData",
    "StageEventFrame",
    "TargetLang",
    "TaskCancelResponse",
    "TaskChunkRow",
    "TaskChunksPage",
    "TaskCounters",
    "TaskDeleteResponse",
    "TaskError",
    "TaskEventFrame",
    "TaskKind",
    "TaskListItem",
    "TaskListResponse",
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
]
