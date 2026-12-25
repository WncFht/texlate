"""Server Layer-0 canonical constants, Literal enums, and shared API DTOs.

Single source of truth for status/stage/kind/engine/language/error-code/artifact-kind
enums and option-filtering sets across ``server/`` and generated OpenAPI/TypeScript
contracts. Imports ONLY stdlib, ``pydantic``, and ``compile.engine.route``.
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from texlate.compile.engine.route import ENGINE_NAMES

#: Ordered 11-state task lifecycle constants (single source of truth).
ACTIVE_STATUSES: Final[tuple[str, ...]] = (
    "queued",
    "fetching",
    "parsing",
    "translating",
    "compiling",
)
TERMINAL_STATUSES: Final[tuple[str, ...]] = (
    "done",
    "partial",
    "fault",
    "cancelled",
    "interrupted",
    "needs_auth",
)
TASK_STATUSES: Final[tuple[str, ...]] = (*ACTIVE_STATUSES, *TERMINAL_STATUSES)
RETRYABLE_STATUSES: Final[tuple[str, ...]] = (
    "fault",
    "partial",
    "cancelled",
    "interrupted",
    "needs_auth",
)

#: Active execution stages (``snapshot.stage``).
STAGES: Final[tuple[str, ...]] = ("fetching", "parsing", "translating", "compiling")

#: Known task kinds.
TASK_KINDS: Final[tuple[str, ...]] = (
    "arxiv",
    "arxiv_html",
    "upload_tex",
    "upload_pdf",
    "docx",
    "epub",
    "share",
)

#: Concrete TeX compiler engines (ordered, derived from ``compile.engine.route.ENGINE_NAMES``).
CONCRETE_ENGINES: Final[tuple[str, ...]] = tuple(
    e for e in ENGINE_NAMES if e != "auto"
)

#: Supported target languages (ordered).
TARGET_LANGS: Final[tuple[str, ...]] = ("zh-CN", "zh-TW", "en")

#: Canonical task / API error codes.
ERROR_CODES: Final[tuple[str, ...]] = (
    "arxiv_fetch",
    "invalid_arxiv_id",
    "no_latex_source",
    "no_html_source",
    "not_found",
    "parse",
    "translate",
    "provider_auth",
    "provider_rate",
    "provider_timeout",
    "provider_error",
    "validate",
    "placeholder_mismatch",
    "compile",
    "inject_reject",
    "route_reject",
    "fixloop_exhausted",
    "fixloop_reject",
    "internal",
    "auth_required",
    "unsupported_format",
    "upload_too_large",
    "timeout",
    "scanned_pdf",
    "babeldoc_translate",
    "zero_tokens",
    "degraded",
    "env_judge",
    "logfix_reverted",
    "share_verify",
    "share_miss",
)

#: Chunk row status values.
CHUNK_STATUSES: Final[tuple[str, ...]] = ("pending", "ok", "fallback_orig", "failed")

#: All SSE event types emitted by ``server/`` (zero phantom events).
SSE_EVENT_TYPES: Final[tuple[str, ...]] = (
    "snapshot",
    "stage",
    "chunk",
    "log",
    "warning",
    "error",
    "done",
    "resync",
    "fixloop",
    "logfix",
)

#: DB artifact kind <-> HTTP URL kind bidirectional allowlist (single source of truth).
KIND_URL: Final[dict[str, str]] = {
    "src_tar": "src.tar",
    "en_pdf": "en.pdf",
    "zh_pdf": "zh.pdf",
    "dual_pdf": "dual.pdf",
    "dual_json": "dual.json",
    "zh_src_zip": "zh-src.zip",
    "compile_log": "compile.log",
    "md_zip": "md",
    "zh_docx": "zh.docx",
    "zh_epub": "zh.epub",
    "src_html": "src.html",
    "en_html": "en.html",
    "zh_html": "zh.html",
    "share_zip": "share.zip",
}
URL_KIND: Final[dict[str, str]] = {v: k for k, v in KIND_URL.items()}

#: Task ``options`` system-reserved keys stripped from user request payloads.
RESERVED_OPTION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "reuse_hit",
        "arxiv_categories",
        "engine_resolved",
        "route_engines",
        "share",
        "mock_run",
        "no_seg_cache",
        "served_by",
        "reasoning_effort",
    }
)

#: Task ``options`` keys stripped from ``snapshot.options`` responses.
SNAPSHOT_OPTS_DROP: Final[frozenset[str]] = RESERVED_OPTION_KEYS | frozenset(
    {"idempotency_key"}
)

# ---------------------------------------------------------------- Literal aliases

ActiveStatus = Literal[
    "queued", "fetching", "parsing", "translating", "compiling"
]
TerminalStatus = Literal[
    "done", "partial", "fault", "cancelled", "interrupted", "needs_auth"
]
TaskStatus = Literal[
    "queued",
    "fetching",
    "parsing",
    "translating",
    "compiling",
    "done",
    "partial",
    "fault",
    "cancelled",
    "interrupted",
    "needs_auth",
]
RetryableStatus = Literal[
    "fault", "partial", "cancelled", "interrupted", "needs_auth"
]
TaskStage = Literal["fetching", "parsing", "translating", "compiling"]
TaskKind = Literal[
    "arxiv",
    "arxiv_html",
    "upload_tex",
    "upload_pdf",
    "docx",
    "epub",
    "share",
]
EngineName = Literal["auto", "hjfy-pdflatex", "xelatex"]
PublishedEngine = Literal["hjfy-pdflatex", "xelatex", "html", "babeldoc"]
TargetLang = Literal["zh-CN", "zh-TW", "en"]
ErrorCode = Literal[
    "arxiv_fetch",
    "invalid_arxiv_id",
    "no_latex_source",
    "no_html_source",
    "not_found",
    "parse",
    "translate",
    "provider_auth",
    "provider_rate",
    "provider_timeout",
    "provider_error",
    "validate",
    "placeholder_mismatch",
    "compile",
    "inject_reject",
    "route_reject",
    "fixloop_exhausted",
    "fixloop_reject",
    "internal",
    "auth_required",
    "unsupported_format",
    "upload_too_large",
    "timeout",
    "scanned_pdf",
    "babeldoc_translate",
    "zero_tokens",
    "degraded",
    "env_judge",
    "logfix_reverted",
    "share_verify",
    "share_miss",
]
ChunkStatus = Literal["pending", "ok", "fallback_orig", "failed"]
SseEventType = Literal[
    "snapshot",
    "stage",
    "chunk",
    "log",
    "warning",
    "error",
    "done",
    "resync",
    "fixloop",
    "logfix",
]
DbArtifactKind = Literal[
    "src_tar",
    "en_pdf",
    "zh_pdf",
    "dual_pdf",
    "dual_json",
    "zh_src_zip",
    "compile_log",
    "md_zip",
    "zh_docx",
    "zh_epub",
    "src_html",
    "en_html",
    "zh_html",
    "share_zip",
]
UrlArtifactKind = Literal[
    "src.tar",
    "en.pdf",
    "zh.pdf",
    "dual.pdf",
    "dual.json",
    "zh-src.zip",
    "compile.log",
    "md",
    "zh.docx",
    "zh.epub",
    "src.html",
    "en.html",
    "zh.html",
    "share.zip",
]


# ---------------------------------------------------------------- Shared DTOs


class ApiErrorBody(BaseModel):
    """Unified JSON error payload returned on non-2xx responses."""

    model_config = ConfigDict(extra="allow")

    detail: str
    code: str | None = None
    task_id: str | None = None


class OkResponse(BaseModel):
    """Simple boolean acknowledgement payload."""

    ok: bool = True


__all__ = [
    "ACTIVE_STATUSES",
    "CHUNK_STATUSES",
    "CONCRETE_ENGINES",
    "ENGINE_NAMES",
    "ERROR_CODES",
    "KIND_URL",
    "RESERVED_OPTION_KEYS",
    "RETRYABLE_STATUSES",
    "SNAPSHOT_OPTS_DROP",
    "SSE_EVENT_TYPES",
    "STAGES",
    "TARGET_LANGS",
    "TASK_KINDS",
    "TASK_STATUSES",
    "TERMINAL_STATUSES",
    "URL_KIND",
    "ActiveStatus",
    "ApiErrorBody",
    "ChunkStatus",
    "DbArtifactKind",
    "EngineName",
    "ErrorCode",
    "OkResponse",
    "PublishedEngine",
    "RetryableStatus",
    "SseEventType",
    "TargetLang",
    "TaskKind",
    "TaskStage",
    "TaskStatus",
    "TerminalStatus",
    "UrlArtifactKind",
]
