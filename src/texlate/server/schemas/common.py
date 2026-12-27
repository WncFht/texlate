"""服务端第 0 层基础常量、Literal 枚举、可选省略字段辅助与通用 DTO。

作为任务状态、阶段、类型、编译引擎、目标语言、错误码、产物映射与选项过滤集合的
唯一定义源，仅依赖标准库、``pydantic`` 与 ``compile.engine.route``。
"""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from texlate.compile.engine.route import ENGINE_NAMES

#: 11 态任务生命周期有序常量。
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

#: 运行阶段枚举（``snapshot.stage``）。
STAGES: Final[tuple[str, ...]] = ("fetching", "parsing", "translating", "compiling")

#: 支持的任务类型枚举。
TASK_KINDS: Final[tuple[str, ...]] = (
    "arxiv",
    "arxiv_html",
    "upload_tex",
    "upload_pdf",
    "docx",
    "epub",
    "share",
)

#: 具体 TeX 编译引擎列表（排除 ``auto``）。
CONCRETE_ENGINES: Final[tuple[str, ...]] = tuple(e for e in ENGINE_NAMES if e != "auto")

#: 支持的目标语言列表。
TARGET_LANGS: Final[tuple[str, ...]] = ("zh-CN", "zh-TW", "en")

#: 规范化任务与 API 错误码列表。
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

#: 分块行状态枚举。
CHUNK_STATUSES: Final[tuple[str, ...]] = ("pending", "ok", "fallback_orig", "failed")

#: 服务端发射的全部 SSE 事件类型。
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

#: 数据库产物 kind 与 HTTP 下载路径后缀的双向白名单映射。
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

#: 任务 ``options`` 的系统保留键（用户入参提交时剥离）。
RESERVED_OPTION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "rebuild_only",
        "reuse_hit",
        "arxiv_categories",
        "route_engines",
        "share",
        "mock_run",
        "no_seg_cache",
        "served_by",
        "reasoning_effort",
    }
)

#: ``snapshot.options`` 回显时剥离的内部键集合。
SNAPSHOT_OPTS_DROP: Final[frozenset[str]] = RESERVED_OPTION_KEYS | frozenset(
    {"idempotency_key"}
)

# ---------------------------------------------------------------- Literal 类型别名

ActiveStatus = Literal["queued", "fetching", "parsing", "translating", "compiling"]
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
RetryableStatus = Literal["fault", "partial", "cancelled", "interrupted", "needs_auth"]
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


def omit_none(*, default: object = None, **kwargs: Any) -> Any:  # noqa: ANN401 -- 透传 pydantic.Field 动态签名
    """声明值为 ``None`` 时在 JSON 响应中省略（而非输出 ``null``）的可选字段。

    OpenAPI 导出器据此将 ``anyOf: [T, {"type": "null"}]`` 折叠为非空可选字段
    ``prop?: T``，与 ``response_model_exclude_none=True`` 语义严格一致。
    """
    extra = dict(kwargs.pop("json_schema_extra", None) or {})
    extra["x-omit-none"] = True
    return Field(default=default, json_schema_extra=extra, **kwargs)


# ---------------------------------------------------------------- 通用响应模型


class ApiErrorBody(BaseModel):
    """非 2xx HTTP 响应的统一 JSON 错误体。"""

    model_config = ConfigDict(extra="allow")

    detail: str
    code: str | None = omit_none()
    task_id: str | None = omit_none()


class OkResponse(BaseModel):
    """简单成功确认响应。"""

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
    "omit_none",
]
