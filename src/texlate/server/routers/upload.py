"""上传路由：``/api/upload`` 接收 multipart 载荷，按内容魔数分发至对应任务类型。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import Request, Response  # noqa: TC002 -- FastAPI 注册期解析端点签名注解

from texlate.compile.toolchain import find_tool
from texlate.core.fs import safe_filename
from texlate.server.http import (
    _FILENAME_MAX,
    ApiError,
    UploadPart,
    _discard_part,
    _form_options,
    _form_text,
    _parse_multipart,
    _require_file_part,
    build_accepted,
)
from texlate.server.schemas.tasks import AcceptedResponse
from texlate.server.store import new_task_id
from texlate.server.upload import sniff_upload_path

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps


def _check_upload_route(route: str, babeldoc: str | None, filename: str) -> None:
    """校验魔数路由：``unknown`` 返回 400，``upload_pdf`` 缺少 babeldoc 返回 501。"""
    if route == "unknown":
        raise ApiError(400, f"无法识别上传格式: {filename}", "unsupported_format")
    if route == "upload_pdf" and babeldoc is None:
        raise ApiError(
            501,
            "babeldoc 未安装：pipx install babeldoc / uv tool install babeldoc",
            "unsupported_format",
        )


def _sniff_upload_path(path: Path, filename: str) -> str:
    """在工作线程内流式嗅探上传格式（避免事件循环阻塞与 80MB 整读）。"""
    return sniff_upload_path(path, filename)


def _upload_fields(
    request: Request, form: dict[str, str | UploadPart], deps: AppDeps
) -> tuple[str, str, dict[str, Any]]:
    """表单字段 → ``(model, target_lang, options)``；非法 → ``ApiError``。"""
    options = _form_options(form)
    model, target_lang = deps.resolve_model_lang(
        request, _form_text(form, "model"), _form_text(form, "target_lang"), options
    )
    if _form_text(form, "main"):
        options["main"] = _form_text(form, "main")
    return model, target_lang, options


def register(app: FastAPI, deps: AppDeps) -> None:
    """挂载上传端点。"""

    @app.post(
        "/api/upload",
        response_model=AcceptedResponse,
        response_model_exclude_none=True,
        responses={202: {"model": AcceptedResponse}},
    )
    async def upload(request: Request, response: Response) -> AcceptedResponse:
        """Multipart 上传：魔数路由 upload_tex/upload_pdf/docx/epub。"""
        form = await _parse_multipart(request, deps.spool_dir)
        file = _require_file_part(form)
        try:
            filename = file.filename or "upload.bin"
            route = await asyncio.to_thread(_sniff_upload_path, file.path, filename)
            _check_upload_route(route, deps.babeldoc or find_tool("babeldoc"), filename)
            model, target_lang, options = _upload_fields(request, form, deps)
            # 白名单放行 '.'，显式拒绝 '..' 与超 NAME_MAX 名以防 500
            safe = safe_filename(filename)
            if safe in (".", "..") or len(safe) > _FILENAME_MAX:
                raise ApiError(400, f"unsafe filename: {filename!r}", "invalid_request")
            task_id = new_task_id()
            updir = deps.task_dir(task_id) / "upload"

            def _stage() -> None:
                updir.mkdir(parents=True, exist_ok=True)
                file.path.replace(updir / (safe or "upload.bin"))

            try:
                await asyncio.to_thread(_stage)
                row, status, extra = deps.create_and_enqueue(
                    request,
                    kind=route,
                    arxiv_id=None,
                    source_name=filename,
                    title=filename,
                    model=model,
                    target_lang=target_lang,
                    options=options,
                    prefer="fresh",
                    cache_key=None,
                    task_id=task_id,
                    incoming_bytes=file.size,
                )
            except Exception:
                await deps.drop_task_dir(task_id)
                raise
            if str(row["id"]) != task_id:
                await deps.drop_task_dir(task_id)
            response.status_code = status
            return build_accepted(row, extra)
        finally:
            _discard_part(file)
