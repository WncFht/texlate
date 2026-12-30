"""multipart 流式落盘、表单字段校验与上传体上限守卫（``server/http/multipart.py``）。"""

from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from python_multipart.exceptions import ParseError as _MultipartParseError
from starlette.datastructures import UploadFile as StarletteUploadFile

from texlate.server.http.errors import ApiError
from texlate.server.schemas.tasks import TaskOptions
from texlate.server.settings import UPLOAD_CAP

if TYPE_CHECKING:
    from pathlib import Path
    from typing import BinaryIO

    from fastapi import Request
    from starlette.datastructures import FormData
    from starlette.types import Message

    from texlate.server.schemas.common import ErrorCode

_MULTIPART_OVERHEAD = 65536
_FILENAME_MAX = 255  # POSIX NAME_MAX（字节）——净化名全 ASCII，len 即字节数


@dataclass(frozen=True, slots=True)
class UploadPart:
    """multipart 文件字段——流式落盘后的 spool 引用（不进 RAM）。"""

    filename: str
    path: Path
    size: int


def _spool_part(
    src: BinaryIO, dst: Path, budget: int, *, upload_cap: int | None = None
) -> int:
    """``src`` fileobj → ``dst`` 流式拷贝（64KB 块），超 ``budget`` 即抛 413 并清半成品。"""
    cap = UPLOAD_CAP if upload_cap is None else upload_cap
    written = 0
    try:
        with dst.open("wb") as out:
            while True:
                # max(1, …)：budget 耗尽后再读 1B 探溢出——read(≤0) 会全量回拉剩余流
                chunk = src.read(min(1 << 16, max(1, budget - written + 1)))
                if not chunk:
                    break
                written += len(chunk)
                out.write(chunk)
                if written > budget:
                    break
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    if written > budget:
        dst.unlink(missing_ok=True)
        raise ApiError(413, f"upload > {cap}B", "upload_too_large")
    return written


def _cap_request_body(request: Request, cap: int, code: ErrorCode, label: str) -> None:
    """为 ``request`` 的 receive 通道附加流式字节上限，累计超 ``cap`` 返回 413。"""
    inner = request._receive  # noqa: SLF001 -- starlette 无公开 receive 包装口
    seen = 0

    async def capped() -> Message:
        nonlocal seen
        msg = await inner()
        seen += len(msg.get("body", b""))
        if seen > cap:
            raise ApiError(413, f"{label} > {cap}B", code)
        return msg

    request._receive = capped  # noqa: SLF001 -- 同上：替换实例 receive 通道


async def _parse_multipart(
    request: Request, spool_dir: Path, *, upload_cap: int | None = None
) -> dict[str, str | UploadPart]:
    """``multipart/form-data`` → ``{name: str | UploadPart}``（流式上限与落盘）。"""
    cap = UPLOAD_CAP if upload_cap is None else upload_cap
    clen = request.headers.get("content-length", "")
    if clen.isdigit() and int(clen) > cap + _MULTIPART_OVERHEAD:
        raise ApiError(413, f"upload > {cap}B", "upload_too_large")
    _cap_request_body(request, cap + _MULTIPART_OVERHEAD, "upload_too_large", "upload")
    # starlette 的 multipart 判定是 media-type token byte-equal——原地归一大小写。
    ctype = request.headers.get("content-type", "")
    media, sep, params = ctype.partition(";")
    if media.strip().lower() == "multipart/form-data" and (
        media.strip() != "multipart/form-data"
    ):
        normalized = f"multipart/form-data{sep}{params}".encode("latin-1")
        raw_headers = request.scope["headers"]
        for i, (k, _v) in enumerate(raw_headers):
            if k == b"content-type":
                raw_headers[i] = (k, normalized)
                break
    try:
        form = await request.form()
    except _MultipartParseError as e:
        raise ApiError(400, f"malformed multipart: {e}", "invalid_request") from e
    return await _collect_form(form, spool_dir, upload_cap=cap)


async def _collect_form(
    form: FormData, spool_dir: Path, *, upload_cap: int | None = None
) -> dict[str, str | UploadPart]:
    """逐字段收集：文件流式落 spool、str 直收；中途失败就地回收已落盘件。"""
    cap = UPLOAD_CAP if upload_cap is None else upload_cap
    out: dict[str, str | UploadPart] = {}
    file_bytes = 0
    try:
        for name, val in form.multi_items():
            if isinstance(val, StarletteUploadFile):
                await val.seek(0)
                tmp = spool_dir / f".part-{secrets.token_hex(8)}"
                size = await asyncio.to_thread(
                    _spool_part,
                    val.file,
                    tmp,
                    cap - file_bytes,
                    upload_cap=cap,
                )
                file_bytes += size
                out[name] = UploadPart(filename=val.filename or "", path=tmp, size=size)
            elif isinstance(val, str):
                out[name] = val
    except BaseException:
        for val in out.values():
            if isinstance(val, UploadPart):
                with suppress(OSError):
                    val.path.unlink()
        raise
    return out


def _form_text(form: dict[str, str | UploadPart], name: str) -> str:
    """表单文本字段（文件字段同名时按缺省处理）。"""
    val = form.get(name)
    return val if isinstance(val, str) else ""


def _discard_part(file: UploadPart) -> None:
    """兜底清理 spool 件——已 rename 走则 ``unlink`` no-op。"""
    with suppress(OSError):
        file.path.unlink(missing_ok=True)


def _require_file_part(form: dict[str, str | UploadPart]) -> UploadPart:
    """校验 ``file`` 表单字段：缺失、非文件字段或空文件时清理临时文件并返回 400。"""
    file = form.get("file")
    if not isinstance(file, UploadPart):
        raise ApiError(400, "multipart field 'file' required", "invalid_request")
    if file.size == 0:
        _discard_part(file)
        raise ApiError(400, "empty upload", "invalid_request")
    return file


def _form_options(form: dict[str, str | UploadPart]) -> dict[str, Any]:
    """``options`` 字段 → 经 ``TaskOptions`` 清洗后的 dict：坏 JSON/校验失败 → 400；非 object → ``{}``。"""
    options_raw = _form_text(form, "options")
    try:
        options = json.loads(options_raw) if options_raw else {}
    except (ValueError, RecursionError):
        raise ApiError(400, "options 字段不是合法 JSON", "invalid_request") from None
    if not isinstance(options, dict):
        options = {}
    try:
        return TaskOptions.model_validate(options).cleaned(inject_defaults=True)
    except ValueError as e:
        errors = getattr(e, "errors", None)
        if callable(errors):
            detail = "; ".join(
                f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
                for err in errors()[:3]
            )
        else:
            detail = str(e)
        raise ApiError(400, detail or "options 校验失败", "invalid_request") from e
