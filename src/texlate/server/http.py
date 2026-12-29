"""HTTP 请求层门面：重导出拆分为 ``_http_errors`` / ``_multipart`` / ``_middleware`` / ``_security`` 的公共符号。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from texlate.server._http_errors import (
    _BUILD_COMMIT,
    _DUAL_JSON_KINDS,
    _ENGINE_NAMES,
    _OPTIONS_JSON_CAP,
    _RESERVED_OPTION_KEYS,
    _STARTED_AT,
    _accepted,
    _api_error,
    _ApiError,
    _clean_task_options,
    _json_error,
    _options_json_checked,
    _probe_git_commit,
)
from texlate.server._middleware import (
    _GZIP_SKIP_PREFIXES,
    _GZIP_SKIP_STATUSES,
    _GZIP_SKIP_TYPES,
    _JSON_BODY_CAP,
    _MULTIPART_PATHS,
    JsonBodyCapMiddleware,
    SelectiveGZipMiddleware,
    _read_bounded_json_body,
    _route_path,
    _should_skip_gzip,
)
from texlate.server._multipart import (
    _FILENAME_MAX,
    _MULTIPART_OVERHEAD,
    UploadPart,
    _cap_request_body,
    _collect_form,
    _discard_part,
    _form_options,
    _form_text,
    _require_file_part,
    _spool_part,
)
from texlate.server._multipart import (
    _parse_multipart as _parse_multipart_impl,
)
from texlate.server._security import (
    _TAILNET_V4,
    _TAILNET_V6,
    _allowed_local_host,
    _exposed_bind_warning,
    _host_only,
    _is_tailnet_ip,
    _loopback_bind,
    _loopback_peer,
    _same_origin,
    _tailnet_peer,
    trust_tailnet,
)
from texlate.server.settings import UPLOAD_CAP

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import Request


async def _parse_multipart(
    request: Request, spool_dir: Path
) -> dict[str, str | UploadPart]:
    """转发至 ``_multipart._parse_multipart``，读取本门面当前的 ``UPLOAD_CAP``（兼容测试补丁）。"""
    return await _parse_multipart_impl(request, spool_dir, upload_cap=UPLOAD_CAP)


__all__ = [
    "UPLOAD_CAP",
    "_BUILD_COMMIT",
    "_DUAL_JSON_KINDS",
    "_ENGINE_NAMES",
    "_FILENAME_MAX",
    "_GZIP_SKIP_PREFIXES",
    "_GZIP_SKIP_STATUSES",
    "_GZIP_SKIP_TYPES",
    "_JSON_BODY_CAP",
    "_MULTIPART_OVERHEAD",
    "_MULTIPART_PATHS",
    "_OPTIONS_JSON_CAP",
    "_RESERVED_OPTION_KEYS",
    "_STARTED_AT",
    "_TAILNET_V4",
    "_TAILNET_V6",
    "JsonBodyCapMiddleware",
    "SelectiveGZipMiddleware",
    "UploadPart",
    "_ApiError",
    "_accepted",
    "_allowed_local_host",
    "_api_error",
    "_cap_request_body",
    "_clean_task_options",
    "_collect_form",
    "_discard_part",
    "_exposed_bind_warning",
    "_form_options",
    "_form_text",
    "_host_only",
    "_is_tailnet_ip",
    "_json_error",
    "_loopback_bind",
    "_loopback_peer",
    "_options_json_checked",
    "_parse_multipart",
    "_probe_git_commit",
    "_read_bounded_json_body",
    "_require_file_part",
    "_route_path",
    "_same_origin",
    "_should_skip_gzip",
    "_spool_part",
    "_tailnet_peer",
    "trust_tailnet",
]
