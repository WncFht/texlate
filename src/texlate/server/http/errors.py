"""HTTP 错误异常、响应辅助、构建戳与选项序列化校验（``server/http/errors.py``）。"""

from __future__ import annotations

import json
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from fastapi.responses import JSONResponse

from texlate.core.config import utc_now
from texlate.server.schemas.tasks import OPTIONS_JSON_CAP, AcceptedResponse

if TYPE_CHECKING:
    from texlate.server.schemas.common import ErrorCode


@lru_cache(maxsize=1)
def _probe_git_commit() -> str:
    """``git rev-parse --short HEAD``（包路径定位仓根）；非 git 安装/无 git → ``""``。"""
    git = shutil.which("git")
    if git is None:
        return ""
    try:
        out = subprocess.run(  # noqa: S603 -- argv[0] 是 which 定位的绝对路径
            [git, "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


#: ``/api/health`` 构建面：进程启动时刻（commit 由 ``_probe_git_commit`` 惰性探测并缓存）。
_STARTED_AT = utc_now()

#: 会产出 ``dual.json``（→ reader 可用）的任务 kind。
_DUAL_JSON_KINDS: Final = frozenset(
    {"arxiv", "share", "upload_tex", "upload_pdf", "arxiv_html"}
)


class ApiError(Exception):
    """全服务端统一公共 API 错误异常（经 FastAPI 全局异常处理器转为 ``ApiErrorBody`` JSON）。"""

    def __init__(
        self,
        status: int,
        detail: str,
        code: ErrorCode | None = None,
        **fields: object,
    ) -> None:
        """记录 HTTP 状态码、消息、强类型错误码及附加顶层字段（如 409 ``task_id``）。"""
        self.status = status
        self.detail = detail
        self.code = code
        body: dict[str, Any] = {"detail": detail}
        if code is not None:
            body["code"] = code
        body.update(fields)
        self.body = body
        super().__init__(detail)


def json_error(status: int, detail: str, code: ErrorCode | None = None) -> JSONResponse:
    """ASGI 中间件与全局异常处理器专用的 JSON 错误响应（路由层应 ``raise ApiError``）。"""
    body: dict[str, Any] = {"detail": detail}
    if code is not None:
        body["code"] = code
    return JSONResponse(body, status_code=status)


def options_json_checked(options: dict[str, Any]) -> str:
    """``options`` → JSON 串：不可序列化或超 ``OPTIONS_JSON_CAP`` → ``ApiError(400)``。"""
    try:
        raw = json.dumps(options, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise ApiError(400, f"options 须可 JSON 序列化: {e}", "invalid_request") from e
    if len(raw.encode("utf-8")) > OPTIONS_JSON_CAP:
        raise ApiError(400, f"options 序列化超 {OPTIONS_JSON_CAP}B", "invalid_request")
    return raw


def build_accepted(row: dict[str, Any], extra: dict[str, Any]) -> AcceptedResponse:
    """构造 202/200 任务接受响应模型（状态码由路由 ``response.status_code`` 设置）。"""
    tid = str(row["id"])
    return AcceptedResponse(
        task_id=tid,
        status=row["status"],
        events_url=f"/api/task/{tid}",
        reader_url=(
            f"/api/task/{tid}/reader" if str(row["kind"]) in _DUAL_JSON_KINDS else None
        ),
        **extra,
    )


__all__ = [
    "_STARTED_AT",
    "ApiError",
    "_probe_git_commit",
    "build_accepted",
    "json_error",
    "options_json_checked",
]
