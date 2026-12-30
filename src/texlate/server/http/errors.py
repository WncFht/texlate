"""HTTP 错误响应、构建戳、任务接受响应与选项校验辅助（``server/http/errors.py``）。"""

from __future__ import annotations

import json
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi.responses import JSONResponse

from texlate.core.config import utc_now
from texlate.server.schemas.common import ENGINE_NAMES, RESERVED_OPTION_KEYS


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

#: 任务 options 的系统保留键（单源在 ``server.schemas.common``）。
_RESERVED_OPTION_KEYS = RESERVED_OPTION_KEYS

#: options.engine 白名单（单源在 ``server.schemas.common`` / ``compile.engine.route``）。
_ENGINE_NAMES = ENGINE_NAMES

#: ``options`` 落库序列化上限（64KB），防止超大自由键值污染 ``tasks.options_json``。
_OPTIONS_JSON_CAP = 65536

#: 会产出 ``dual.json``（→ reader 可用）的任务 kind。
_DUAL_JSON_KINDS = frozenset(
    {"arxiv", "share", "upload_tex", "upload_pdf", "arxiv_html"}
)


class _ApiError(Exception):
    """携带完整 JSON body 的 API 错误（409 需带 task_id 等附加字段）。"""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        """Body 直出为响应体。"""
        self.status = status
        self.body = body
        super().__init__(str(body.get("detail", status)))


def _api_error(
    status: int, detail: str, code: str | None = None, **fields: object
) -> _ApiError:
    """``raise`` 侧统一错误面——``_json_error`` 的 raise 孪生。"""
    body: dict[str, Any] = {"detail": detail}
    if code:
        body["code"] = code
    body.update(fields)
    return _ApiError(status, body)


def _json_error(status: int, detail: str, code: str | None = None) -> JSONResponse:
    """``{"detail": str, "code"?}`` 统一错误面。"""
    body: dict[str, Any] = {"detail": detail}
    if code:
        body["code"] = code
    return JSONResponse(body, status_code=status)


def _options_json_checked(options: dict[str, Any]) -> str:
    """``options`` → JSON 串：不可序列化或超 ``_OPTIONS_JSON_CAP`` → 400。"""
    try:
        raw = json.dumps(options, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise _api_error(
            400, f"options 须可 JSON 序列化: {e}", "invalid_request"
        ) from e
    if len(raw.encode()) > _OPTIONS_JSON_CAP:
        raise _api_error(
            400, f"options 序列化超 {_OPTIONS_JSON_CAP}B", "invalid_request"
        )
    return raw


def _clean_task_options(
    options: dict[str, Any], *, inject_defaults: bool = True
) -> dict[str, Any]:
    """校验并规范化任务 ``options``（就地改写并返回）：剔除保留键并校验白名单字段。"""
    for k in _RESERVED_OPTION_KEYS:
        options.pop(k, None)
    engine = str(options.get("engine") or "auto")
    if engine not in _ENGINE_NAMES:
        raise _api_error(
            400, f"options.engine ∈ {sorted(_ENGINE_NAMES)}", "invalid_request"
        )
    if inject_defaults or "source" in options:
        source = str(options.get("source") or "eprint")
        if source not in ("eprint", "html"):
            raise _api_error(400, "options.source ∈ eprint|html", "invalid_request")
        options["source"] = source
    if inject_defaults:
        options.setdefault("auto_glossary", True)
    if "concurrency" in options:
        try:
            options["concurrency"] = max(1, min(16, int(options["concurrency"])))
        except (TypeError, ValueError, OverflowError):
            raise _api_error(
                400, "options.concurrency 须为整数（clamp 1–16）", "invalid_request"
            ) from None
    _options_json_checked(options)
    return options


def _accepted(row: dict[str, Any], status: int, extra: dict[str, Any]) -> JSONResponse:
    """202/200 任务响应统一形状。"""
    tid = str(row["id"])
    body = {
        "task_id": tid,
        "status": row["status"],
        "events_url": f"/api/task/{tid}",
        **extra,
    }
    if str(row["kind"]) in _DUAL_JSON_KINDS:
        body["reader_url"] = f"/api/task/{tid}/reader"
    return JSONResponse(body, status_code=status)
