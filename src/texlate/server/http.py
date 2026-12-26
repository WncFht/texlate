"""HTTP 请求层：multipart 流式落盘、请求体上限守卫、同源/Host 校验与统一错误响应。

与应用状态解耦的纯辅助模块（Store/runner 由 ``routers/deps.py`` 的 ``AppDeps`` 注入），
供 ``create_app`` 中间件与 ``server/routers/`` 各路由模块共用。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import secrets
import shutil
import subprocess
from contextlib import suppress
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from python_multipart.exceptions import ParseError as _MultipartParseError
from starlette.datastructures import Headers
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.middleware.gzip import GZipResponder

from texlate.core.config import ENV_TRUST_TAILNET, env_flag, utc_now
from texlate.server.schemas.common import ENGINE_NAMES, RESERVED_OPTION_KEYS
from texlate.server.settings import UPLOAD_CAP, server_mode
from texlate.xlat.client import LOOPBACK_HOSTS

if TYPE_CHECKING:
    from typing import BinaryIO

    from fastapi import Request
    from starlette.datastructures import FormData
    from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _probe_git_commit() -> str:
    """``git rev-parse --short HEAD``（包路径定位仓根）；非 git 安装/无 git → ``""``。

    import 期一次性探测——build 戳语义是「加载的代码」而非「现在磁盘上的
    代码」，模块常量恰好钉住进程起跑时的构建。
    """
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


#: ``/api/health`` 构建面：进程加载的代码 commit + 进程启动时刻
#: （长驻 ``texlate web`` 服旧码的 stale-实例识别——M3 smoke B3）
_BUILD_COMMIT = _probe_git_commit()
_STARTED_AT = utc_now()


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
    """``raise`` 侧统一错误面——``_json_error`` 的 raise 孪生。

    body 形状同 ``_json_error``：``{"detail": …, "code"?}``；``**fields``
    并入 body 承载附加字段（409 带 ``task_id`` 之类）。
    """
    body: dict[str, Any] = {"detail": detail}
    if code:
        body["code"] = code
    body.update(fields)
    return _ApiError(status, body)


@dataclass(frozen=True, slots=True)
class UploadPart:
    """multipart 文件字段——流式落盘后的 spool 引用（不进 RAM）。

    ``path`` 是 ``_parse_multipart`` 在 data_dir spool 目录落的临时文件；
    消费端 ``Path.replace`` 走改名（同文件系统零拷贝），处理完毕或异常
    由调用方兜底 ``unlink(missing_ok=True)``——已 rename 走的 no-op。
    """

    filename: str
    path: Path
    size: int


def _spool_part(src: BinaryIO, dst: Path, budget: int) -> int:
    """``src`` fileobj → ``dst`` 流式拷贝（64KB 块），返回写入字节数。

    超 ``budget`` 即中断抛 413（文件字段合计额度在 ``_parse_multipart``
    累计）；任何失败清掉半成品 dst——TOCTOU 无所谓，dst 名是本调用独占
    的随机串。
    """
    written = 0
    try:
        with dst.open("wb") as out:
            while True:
                # max(1, …)：budget 耗尽后再读 1B 探溢出——read(≤0) 会
                # 全量回拉剩余流，把有界读打成无界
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
        raise _api_error(413, f"upload > {UPLOAD_CAP}B", "upload_too_large")
    return written


_MULTIPART_OVERHEAD = 65536
_FILENAME_MAX = 255  # POSIX NAME_MAX（字节）——净化名全 ASCII，len 即字节数

#: JSON 写端点请求体大小上限（4MB），与 multipart 上传的 ``UPLOAD_CAP`` 独立。
_JSON_BODY_CAP = 4 << 20


def _cap_request_body(request: Request, cap: int, code: str, label: str) -> None:
    """为 ``request`` 的 receive 通道附加流式字节上限，累计超 ``cap`` 返回 413。

    在 ``Content-Length`` 缺席（chunked / HTTP2）时作为流式读体上限兜底，
    同时保持文件字段流式写入 spool 而不整块加载进内存。
    """
    inner = request._receive  # noqa: SLF001 -- starlette 无公开 receive 包装口
    seen = 0

    async def capped() -> Message:
        nonlocal seen
        msg = await inner()
        seen += len(msg.get("body", b""))
        if seen > cap:
            raise _api_error(413, f"{label} > {cap}B", code)
        return msg

    request._receive = capped  # noqa: SLF001 -- 同上：替换实例 receive 通道


async def _parse_multipart(
    request: Request, spool_dir: Path
) -> dict[str, str | UploadPart]:
    """``multipart/form-data`` → ``{name: str | UploadPart}``。

    走 starlette ``request.form()``（python-multipart 是 core 依赖）；
    ``Content-Length`` 超 ``UPLOAD_CAP + overhead`` 先 413 不读体。
    ``Content-Length`` 缺席（chunked/HTTP2）预检失效——``_cap_request_body``
    的流式字节闸对 str/文件全部字段合计上界，超界即 413。文件字段流式
    落 ``spool_dir`` 临时文件（``_spool_part`` 64KB 块拷贝，剩余额度有界，
    累计超 ``UPLOAD_CAP`` 即 413）——``val.read()`` 全量回拉 RAM 的旧面
    取消，峰值内存随并发数不再按整文件翻倍。
    """
    clen = request.headers.get("content-length", "")
    if clen.isdigit() and int(clen) > UPLOAD_CAP + _MULTIPART_OVERHEAD:
        raise _api_error(413, f"upload > {UPLOAD_CAP}B", "upload_too_large")
    _cap_request_body(
        request, UPLOAD_CAP + _MULTIPART_OVERHEAD, "upload_too_large", "upload"
    )
    # starlette 的 multipart 判定是 media-type token byte-equal——带参数时
    # ``MULTIPART/FORM-DATA; boundary=X``（RFC 9110 大小写不敏感）被当非
    # multipart 清空表单。就地归一媒体 token（参数原样保留）：
    # ``scope["headers"]`` 与缓存 ``request._headers`` 共享同一 list 对象，
    # 原地改写才能让随后 ``request.form()`` 的判定看到（``MutableHeaders``/
    # ``Headers.raw`` 在 starlette 1.6 都是防御性复制，改了不生效）。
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
        # python-multipart 引擎错（boundary 不符/伪 boundary 行/参数畸形）——
        # starlette 只包自家回调侧 MultiPartException，引擎错直穿成 500
        raise _api_error(400, f"malformed multipart: {e}", "invalid_request") from e
    return await _collect_form(form, spool_dir)


async def _collect_form(form: FormData, spool_dir: Path) -> dict[str, str | UploadPart]:
    """逐字段收集：文件流式落 spool、str 直收；中途失败就地回收已落盘件。

    异常面（累计额度 413/体闸/cancel）下调用方只收到异常拿不到 ``out``
    ——已 spool 的 ``.part-*`` 不留给启动清扫（长跑进程在反复超限的多
    文件上传下会攒孤儿），逐件 ``unlink`` 后原异常透传。
    """
    out: dict[str, str | UploadPart] = {}
    file_bytes = 0
    try:
        for name, val in form.multi_items():
            if isinstance(val, StarletteUploadFile):
                await val.seek(0)
                tmp = spool_dir / f".part-{secrets.token_hex(8)}"
                size = await asyncio.to_thread(
                    _spool_part, val.file, tmp, UPLOAD_CAP - file_bytes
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
    """兜底清理 spool 件——已 rename 走则 ``unlink`` no-op，仍躺 spool 收掉。

    upload/share 两域 multipart 消费面的 finally 幂等清理共用本件
    （自 ``routers/upload.py`` 归位）。
    """
    with suppress(OSError):
        file.path.unlink(missing_ok=True)


def _require_file_part(form: dict[str, str | UploadPart]) -> UploadPart:
    """校验 ``file`` 表单字段：缺失、非文件字段或空文件时清理临时文件并返回 400。"""
    file = form.get("file")
    if not isinstance(file, UploadPart):
        raise _api_error(400, "multipart field 'file' required", "invalid_request")
    if file.size == 0:
        _discard_part(file)
        raise _api_error(400, "empty upload", "invalid_request")
    return file


def _form_options(form: dict[str, str | UploadPart]) -> dict[str, Any]:
    """``options`` 字段 → 清洗后 dict：坏 JSON → 400；非 object → ``{}``。"""
    options_raw = _form_text(form, "options")
    try:
        options = json.loads(options_raw) if options_raw else {}
    except (ValueError, RecursionError):
        raise _api_error(400, "options 字段不是合法 JSON", "invalid_request") from None
    if not isinstance(options, dict):
        options = {}
    return _clean_task_options(options)


#: 使用 multipart 上传上限而非 JSON 上限的写路径。
_MULTIPART_PATHS = frozenset({"/api/upload", "/api/share/import"})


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
    """ASGI 层 JSON 写端点体长与媒体类型保护。

    在 FastAPI 解析请求体前生效（避免 FastAPI 捕获底层异常并改写为 400）：
    - 含 ``Content-Length`` 且超 ``_JSON_BODY_CAP`` 直接返回 413；
    - 否则有界读取请求体（累计超 ``_JSON_BODY_CAP`` 即中止并返回 413）；
    - 非空请求体须为 ``application/json``，否则返回 415；
    - 通过校验后将已读字节一次性重放给下游路由。
    """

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


def _should_skip_gzip(content_type: str) -> bool:
    """判断响应 ``Content-Type`` 是否应跳过 GZip 压缩。"""
    media = content_type.partition(";")[0].strip().lower()
    if media == "image/svg+xml":
        return False
    return media in _GZIP_SKIP_TYPES or media.startswith(_GZIP_SKIP_PREFIXES)


#: 跳过 GZip 压缩的响应状态码（无响应体或字节范围分段响应）。
_GZIP_SKIP_STATUSES = frozenset(
    {
        HTTPStatus.NO_CONTENT,
        HTTPStatus.NOT_MODIFIED,
        HTTPStatus.PARTIAL_CONTENT,
    }
)


class SelectiveGZipMiddleware:
    """选择性 GZip 出站压缩中间件。

    - ``HEAD`` 请求、携带 ``Range`` 头或未声明支持 ``gzip`` 时直接透传，避免破坏
      ``206 Partial Content`` 与字节范围流式读取；
    - 在 ``http.response.start`` 阶段检查状态码（跳过 204/304/206）、已有
      ``Content-Encoding`` 与 ``Content-Type``，对 PDF、压缩包、音视频、字体、
      栅格图片及 SSE 跳过压缩，保留 ``Accept-Ranges`` 与原始 ``Content-Length``；
    - 其余符合条件的响应交由 Starlette ``GZipResponder`` 压缩。
    """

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
                    responder = GZipResponder(self.app, self.minimum_size)
                    responder.send = send
            if responder is not None:
                await responder.send_with_compression(message)
            else:
                await send(message)

        await self.app(scope, receive, selective_send)


#: 任务 options 的系统保留键（单源在 ``server.schemas.common``）。
_RESERVED_OPTION_KEYS = RESERVED_OPTION_KEYS

#: options.engine 白名单（单源在 ``server.schemas.common`` / ``compile.engine.route``）。
_ENGINE_NAMES = ENGINE_NAMES

#: ``options`` 落库序列化上限（64KB），防止超大自由键值污染 ``tasks.options_json``。
_OPTIONS_JSON_CAP = 65536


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
    """校验并规范化任务 ``options``（就地改写并返回）：剔除保留键并校验白名单字段。

    ``engine`` 须在 ``_ENGINE_NAMES`` 白名单内；``concurrency`` 须可转为整数并限制在 1–16。
    ``inject_defaults=False`` 用于 retry 合并路径：仅校验请求体实际携带的键，
    不注入默认 ``source``，避免覆盖存量 ``html`` 任务的取源方式。
    """
    for k in _RESERVED_OPTION_KEYS:
        options.pop(k, None)
    engine = str(options.get("engine") or "auto")
    if engine not in _ENGINE_NAMES:
        raise _api_error(
            400, f"options.engine ∈ {sorted(_ENGINE_NAMES)}", "invalid_request"
        )
    # 取源方式校验：eprint（默认，源码压缩包链路）或 html（ar5iv DOM 链路）
    # 与 arxiv 获取层「取源」同词；值规范化回写，worker 侧恒可读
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
            # ``int(1e999)``/Infinity 抛 OverflowError——与 settings
            # ``_check_concurrency`` 同口径归一 400，漏了会 500
            raise _api_error(
                400, "options.concurrency 须为整数（clamp 1–16）", "invalid_request"
            ) from None
    _options_json_checked(options)
    return options


def _json_error(status: int, detail: str, code: str | None = None) -> JSONResponse:
    """``{"detail": str, "code"?}`` 统一错误面。"""
    body: dict[str, Any] = {"detail": detail}
    if code:
        body["code"] = code
    return JSONResponse(body, status_code=status)


def _route_path(scope: Scope) -> str:
    """``scope["path"]`` 剥 ``root_path`` → 路由匹配路径视图。

    starlette ``_utils.get_route_path`` 逐行 vendored——``_utils`` 是私件
    （下划线模块无稳定性承诺），starlette 至今无公开口做这层剥离。
    ``request.url.path`` 含 ``root_path``：``--root-path``/反代子路径部署下
    ``/tex/api/…`` 会骗过 ``/api`` 前缀闸而路由照样命中——入站闸与
    ``Cache-Control`` 判定必须用剥离后的视图。
    """
    path: str = scope["path"]
    root_path = scope.get("root_path", "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def _host_only(host: str) -> str:
    """``Host`` 头剥端口 → 小写主机名（``[::1]:p`` 与裸 ``::1`` 都收）。"""
    h = host.strip().lower()
    if h.startswith("["):
        return h[1:].split("]", 1)[0]
    if h.count(":") > 1:
        return h  # 裸 IPv6（无括号写法）
    return h.split(":", 1)[0]


_TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def trust_tailnet() -> bool:
    """本地模式下是否显式信任 Tailscale 内网来源（``TEXLATE_TRUST_TAILNET``）。"""
    return env_flag(ENV_TRUST_TAILNET, default=False)


def _is_tailnet_ip(value: str) -> bool:
    """判断 IP 字面量是否属于 Tailscale CGNAT IPv4 或 Tailscale IPv6 网段。"""
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in _TAILNET_V4
    return addr in _TAILNET_V6


def _tailnet_peer(request: Request) -> bool:
    """TCP 对端（或经回环反代透传的客户端地址）属于 Tailscale 内网。"""
    peer = request.client.host if request.client is not None else ""
    return bool(peer) and _is_tailnet_ip(peer)


def _allowed_local_host(host: str, *, allow_tailnet: bool = False) -> bool:
    """本地模式 Host 白名单校验：默认仅回环，开启 Tailnet 信任后放行 ``*.ts.net`` 与 Tailnet IP。"""
    host_only = _host_only(host)
    if host_only in LOOPBACK_HOSTS:
        return True
    if not allow_tailnet:
        return False
    return host_only.endswith(".ts.net") or _is_tailnet_ip(host_only)


def _loopback_peer(request: Request) -> bool:
    """TCP 对端回环判定——网络层事实，伪造 ``Host`` 绕不过。

    非 IP 字面量/缺席（UDS、in-process testclient）视为本机：真 TCP
    ``getpeername`` 恒返回 IP，非 IP 值只能来自非网络传输。IPv4-mapped
    IPv6（``::ffff:127.0.0.1``，``::`` 双栈监听下的 IPv4 对端）归一再判。
    """
    peer = request.client.host if request.client is not None else ""
    if not peer:
        return True
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return True
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return addr.is_loopback


def _loopback_bind(host: str) -> bool:
    """``--host`` 绑定地址回环判定（cli/``__main__`` 启动警告用）。

    可解析 IP 看 ``is_loopback``；主机名形态查白名单——``0.0.0.0``/``::``
    与无法定性的主机名一律按非回环论。
    """
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        h = _host_only(host)
        return h in LOOPBACK_HOSTS or h.endswith(".localhost")


def _exposed_bind_warning(host: str) -> str | None:
    """非回环绑定 + local 形态 → 警告文案；否则 ``None``。

    local 形态 API 无鉴权（Host 闸只防 DNS rebinding）——非回环绑定把
    建任务/PUT settings/读产物暴露给整个可达网段。返文案不自带输出：
    两入口各走自己的 stderr 通道（``cli.web`` 用 ``typer.echo``；
    ``__main__`` 无 typer 依赖用 ``print``）。
    """
    if server_mode() == "server" or _loopback_bind(host):
        return None
    return (
        f"警告：--host {host} 非回环绑定，local 形态 API 无鉴权——"
        "可达网段内任何人可建任务/改 settings；多租户部署请用"
        " TEXLATE_MODE=server（X-Texlate-Key 鉴权）"
    )


def _same_origin(request: Request, origin: str) -> bool:
    """``Origin`` 与请求 scheme+Host（含端口）严格一致——同源判定。"""
    o = urlsplit(origin)
    return (
        o.scheme == request.url.scheme
        and o.netloc.lower() == request.headers.get("host", "").lower()
    )


#: 会产出 ``dual.json``（→ reader 可用）的任务 kind。docx/epub 走
#: export 双语插译没有 dual.json——``_accepted`` 对它们不发 reader_url。
_DUAL_JSON_KINDS = frozenset(
    {"arxiv", "share", "upload_tex", "upload_pdf", "arxiv_html"}
)


def _accepted(row: dict[str, Any], status: int, extra: dict[str, Any]) -> JSONResponse:
    """202/200 任务响应统一形状（§2.1）。

    ``reader_url`` 只发给会产 ``dual.json`` 的 kind（``_DUAL_JSON_KINDS``）——
    docx/epub 的 reader 端点恒 404，发链接是空诺。
    """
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
