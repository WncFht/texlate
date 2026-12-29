"""ASGI 中间件：JSON 请求体上限守卫、选择性 GZip 压缩与路由路径视图（``server/http/middleware.py``）。"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipResponder

from texlate.server.http.errors import _json_error

if TYPE_CHECKING:
    from fastapi.responses import JSONResponse
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: JSON 写端点请求体大小上限（4MB），与 multipart 上传的 ``UPLOAD_CAP`` 独立。
_JSON_BODY_CAP = 4 << 20

#: 使用 multipart 上传上限而非 JSON 上限的写路径。
_MULTIPART_PATHS = frozenset({"/api/upload", "/api/share/import"})

#: 跳过 GZip 压缩的精确媒体类型（已压缩二进制、通用字节流与 SSE 流式响应）。
_GZIP_SKIP_TYPES = frozenset(
    {
        "application/pdf",
        "application/zip",
        "application/gzip",
        "application/x-gzip",
        "application/x-tar",
        "application/octet-stream",
        "text/event-stream",
    }
)

#: 跳过 GZip 压缩的媒体类型前缀（保留 ``image/svg+xml`` 等文本矢量可压缩）。
_GZIP_SKIP_PREFIXES = ("image/", "font/", "audio/", "video/")

#: 跳过 GZip 压缩的响应状态码（无响应体或字节范围分段响应）。
_GZIP_SKIP_STATUSES = frozenset(
    {
        HTTPStatus.NO_CONTENT,
        HTTPStatus.NOT_MODIFIED,
        HTTPStatus.PARTIAL_CONTENT,
    }
)


def _route_path(scope: Scope) -> str:
    """``scope["path"]`` 剥 ``root_path`` → 路由匹配路径视图（vendored starlette 语义）。"""
    path: str = scope["path"]
    root_path = scope.get("root_path", "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


async def _read_bounded_json_body(
    receive: Receive, cap: int, ctype: str
) -> tuple[bytes, bool, JSONResponse | None]:
    """有界读取 JSON 写端点请求体；超限返回 413 响应，非法媒体类型返回 415 响应。"""
    chunks: list[bytes] = []
    seen = 0
    disconnected = False
    while True:
        msg = await receive()
        if msg.get("type") == "http.disconnect":
            disconnected = True
            break
        chunk = msg.get("body", b"")
        if chunk:
            seen += len(chunk)
            if seen > cap:
                return (
                    b"",
                    False,
                    _json_error(413, f"body > {cap}B", "body_too_large"),
                )
            if ctype != "application/json":
                return (
                    b"",
                    False,
                    _json_error(
                        415,
                        "Content-Type 须为 application/json",
                        "unsupported_media_type",
                    ),
                )
            chunks.append(chunk)
        if not msg.get("more_body", False):
            break
    body = b"".join(chunks)
    if body.strip() == b"null":
        return b"", False, _json_error(400, "body 须为 JSON object", "invalid_request")
    return body, disconnected, None


class JsonBodyCapMiddleware:
    """ASGI 层 JSON 写端点体长与媒体类型保护。"""

    def __init__(self, app: ASGIApp) -> None:
        """保存下游 ASGI 应用。"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """拦截超限或非 JSON 写请求，其余透传至下游应用。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "")
        path = _route_path(scope)
        if (
            method not in ("POST", "PUT", "DELETE", "PATCH")
            or not path.startswith("/api")
            or path in _MULTIPART_PATHS
        ):
            await self.app(scope, receive, send)
            return
        cap = _JSON_BODY_CAP
        headers = Headers(scope=scope)
        clen = headers.get("content-length", "")
        if clen.isdigit() and int(clen) > cap:
            resp = _json_error(413, f"body > {cap}B", "body_too_large")
            await resp(scope, receive, send)
            return
        ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        body, disconnected, err_resp = await _read_bounded_json_body(
            receive, cap, ctype
        )
        if err_resp is not None:
            await err_resp(scope, receive, send)
            return
        sent = False

        async def replay_receive() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                if disconnected:
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


def _should_skip_gzip(content_type: str) -> bool:
    """判断响应 ``Content-Type`` 是否应跳过 GZip 压缩。"""
    media = content_type.partition(";")[0].strip().lower()
    if media == "image/svg+xml":
        return False
    return media in _GZIP_SKIP_TYPES or media.startswith(_GZIP_SKIP_PREFIXES)


class SelectiveGZipMiddleware:
    """选择性 GZip 出站压缩中间件（跳过 Range/206、204/304、二进制媒体与 SSE）。"""

    def __init__(self, app: ASGIApp, minimum_size: int = 1000) -> None:
        """保存下游 ASGI 应用与最小压缩字节阈值。"""
        self.app = app
        self.minimum_size = minimum_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """按请求方法、请求头与响应头决定是否启用 GZip 压缩。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if (
            scope.get("method") == "HEAD"
            or "range" in headers
            or "gzip" not in headers.get("accept-encoding", "").lower()
        ):
            await self.app(scope, receive, send)
            return

        responder: GZipResponder | None = None
        decided = False

        async def selective_send(message: Message) -> None:
            nonlocal responder, decided
            if not decided and message["type"] == "http.response.start":
                decided = True
                resp_headers = Headers(raw=message.get("headers", []))
                ctype = resp_headers.get("content-type", "")
                if (
                    message["status"] not in _GZIP_SKIP_STATUSES
                    and "content-encoding" not in resp_headers
                    and not _should_skip_gzip(ctype)
                ):
                    responder = GZipResponder(
                        self.app, self.minimum_size, compresslevel=4
                    )
                    responder.send = send
            if responder is not None:
                await responder.send_with_compression(message)
            else:
                await send(message)

        await self.app(scope, receive, selective_send)
