"""FastAPI 应用装配入口（``create_app``）。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from http import HTTPStatus
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from texlate import __version__
from texlate.core.config import ENV_COMPILE_TIMEOUT
from texlate.core.logging import install_log_scrub
from texlate.llm.channels import ChannelStore
from texlate.server.auth import BYOK_FIELDS, server_salt
from texlate.server.events import EventBus
from texlate.server.http import (
    ApiError,
    JsonBodyCapMiddleware,
    SelectiveGZipMiddleware,
    _allowed_local_host,
    _loopback_peer,
    _private_peer,
    _route_path,
    _same_origin,
    _tailnet_peer,
    json_error,
    trust_private_peer,
    trust_tailnet,
    trusted_private_networks,
)
from texlate.server.routers import AppDeps, register_routers
from texlate.server.runner import (
    RunContext,
    TaskRunner,
    env_timeout,
)
from texlate.server.schemas import install_openapi_schemas
from texlate.server.settings import (
    SettingsStore,
    server_mode,
)
from texlate.server.settings import data_dir as default_data_dir
from texlate.server.staticfiles import mount_spa
from texlate.server.store import (
    Store,
    StoreError,
    TransitionError,
)
from texlate.server.sweep import (
    _sweep_orphan_task_dirs,
    retention_loop,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path

    from texlate.arxiv.cache import SourceCache
    from texlate.arxiv.fetch import Fetcher
    from texlate.compile.engine import Engine
    from texlate.llm.translator import Translator

__all__ = ["create_app"]

log = logging.getLogger(__name__)


def create_app(  # noqa: C901, PLR0913, PLR0915 -- 装配阶梯 + 闭包面平铺
    *,
    data_dir: Path | None = None,
    start_worker: bool = True,
    translator_factory: Callable[[RunContext], Translator] | None = None,
    fetcher: Fetcher | None = None,
    source_cache: SourceCache | None = None,
    engine_factory: Callable[[str], Engine] | None = None,
    babeldoc: str | None = None,
) -> FastAPI:
    """装配 app。``data_dir`` 缺省 ``TEXLATE_DATA_DIR``/``~/.texlate``。"""
    root = data_dir or default_data_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings_store = SettingsStore(root)
    channels_store = ChannelStore(root)
    # 缺席时初始化空渠道表
    channels_store.bootstrap()
    if server_mode() != "server" and trust_private_peer():
        log.warning(
            "TEXLATE_TRUST_PRIVATE_PEER 已启用：请确保容器端口仅映射回环地址（-p 127.0.0.1:8765:8765），"
            "切勿直接暴露到公网"
        )
    salt = server_salt(root)
    store = Store(root / "texlate.db")
    bus = EventBus(store)
    runner = TaskRunner(
        store,
        bus,
        root,
        settings_store=settings_store,
        channels_store=channels_store,
        translator_factory=translator_factory,
        fetcher=fetcher,
        source_cache=source_cache,
        engine_factory=engine_factory,
        babeldoc=babeldoc,
        compile_timeout=env_timeout(
            ENV_COMPILE_TIMEOUT, settings_store.load()["compile_timeout"]
        ),
    )
    spool_dir = root / "tmp" / "upload-spool"
    deps = AppDeps(
        root=root,
        store=store,
        bus=bus,
        runner=runner,
        settings_store=settings_store,
        channels_store=channels_store,
        salt=salt,
        spool_dir=spool_dir,
        babeldoc=babeldoc,
    )

    def _key_provider() -> list[str]:
        """当前需脱敏的 key 集合：渠道内联 key 与运行中请求头 key。"""
        keys = [c.api_key for c in channels_store.load().channels if c.api_key]
        keys.extend(s.api_key for s in runner.secrets.values())
        return [k for k in keys if k]

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            # uvicorn 日志配置就绪后再挂脱敏过滤器
            install_log_scrub(_key_provider)
            store.open()
            stack.callback(store.close)
            stack.push_async_callback(deps.aclose)
            stack.callback(bus.close_all)
            recovered = store.tasks.recover_startup()
            orphans = _sweep_orphan_task_dirs(store, root)
            # 清理进程异常退出遗留的上传临时件
            spool_dir.mkdir(parents=True, exist_ok=True)
            for stale in spool_dir.iterdir():
                with suppress(OSError):
                    stale.unlink()
            if recovered["interrupted"] or recovered["needs_auth"]:
                log.info("startup recovery: %s", recovered)
            if orphans:
                log.info("swept %d orphan task dir(s)", orphans)
            retention = asyncio.create_task(
                retention_loop(
                    store,
                    settings_store,
                    runner,
                    root / "tasks",
                    on_delete=deps.release_ip_quota,
                )
            )

            async def _cancel_retention() -> None:
                retention.cancel()
                with suppress(asyncio.CancelledError):
                    await retention

            stack.push_async_callback(_cancel_retention)
            if start_worker:
                runner.start()
            stack.push_async_callback(runner.stop)
            yield

    app = FastAPI(title="texlate-server", version=__version__, lifespan=lifespan)
    app.state.data_dir = root
    app.state.store = store
    app.state.bus = bus
    app.state.runner = runner
    app.state.settings_store = settings_store
    app.state.channels_store = channels_store
    app.state.babeldoc = babeldoc
    app.state.deps = deps

    # 须位于 request_gate_mw 内侧，在 FastAPI 读体前拦截超限 JSON
    app.add_middleware(JsonBodyCapMiddleware)

    @app.middleware("http")
    async def request_gate_mw(  # noqa: PLR0911 -- 逐层安全校验早退返回
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """入站安全闸：本地回环/Host 白名单、写操作跨站防护与服务端写鉴权（剥离 ``root_path``）。"""
        if server_mode() != "server":
            allow_tailnet = trust_tailnet()
            private_nets = trusted_private_networks()
            peer = request.client.host if request.client is not None else ""
            if not (
                _loopback_peer(request)
                or (allow_tailnet and _tailnet_peer(request))
                or _private_peer(request, private_nets)
            ):
                return json_error(403, f"peer {peer} not allowed", "forbidden")
            host = request.headers.get("host", "")
            if not host or not _allowed_local_host(host, allow_tailnet=allow_tailnet):
                return json_error(
                    403, f"host {host or '<absent>'} not allowed", "forbidden"
                )
        mutating = request.method in (
            "POST",
            "PUT",
            "DELETE",
            "PATCH",
        ) and _route_path(request.scope).startswith("/api")
        if not mutating:
            return await call_next(request)
        origin = request.headers.get("origin")
        if origin and origin in getattr(app.state, "cors_origins", ()):
            pass  # 部署方 CORS allowlist 显式放行的跨域源
        elif request.headers.get("sec-fetch-site") == "cross-site":
            return json_error(403, "cross-site request rejected", "forbidden")
        elif origin and not _same_origin(request, origin):
            return json_error(403, f"origin {origin} not allowed", "forbidden")
        if server_mode() == "server" and not request.headers.get("x-texlate-key"):
            return json_error(
                401,
                "服务端模式写操作需要提供 X-Texlate-Key",
                "auth_required",
            )
        return await call_next(request)

    @app.middleware("http")
    async def no_store_mw(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        resp = await call_next(request)
        if _route_path(request.scope).startswith("/api"):
            # 端点可通过 request.state.cache_control 覆盖（如内容寻址产物）；4xx/5xx 一律 no-store
            override = (
                getattr(request.state, "cache_control", None)
                if resp.status_code < HTTPStatus.BAD_REQUEST
                else None
            )
            resp.headers["Cache-Control"] = override or "no-store"
        return resp

    # 仅服务端模式配置了 cors_origins 时挂载；本地模式由 request_gate_mw 拦跨站
    _origins: list[str] = []
    if server_mode() == "server":
        _origins = list(settings_store.load().get("cors_origins") or [])
        if _origins:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=_origins,
                allow_methods=["GET", "POST", "PUT", "DELETE"],
                allow_headers=[
                    "content-type",
                    "idempotency-key",
                    "last-event-id",
                    *(spec.header for spec in BYOK_FIELDS),
                ],
            )
    app.state.cors_origins = _origins

    # 最外层挂载（Starlette 后注册先执行），跳过 Range/二进制/SSE
    app.add_middleware(SelectiveGZipMiddleware, minimum_size=1000)

    @app.exception_handler(ApiError)
    async def _api_error_handler(_req: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(exc.body, status_code=exc.status)

    @app.exception_handler(TransitionError)
    async def _transition_409(_req: Request, exc: TransitionError) -> JSONResponse:
        return json_error(409, str(exc), "invalid_transition")

    @app.exception_handler(StoreError)
    async def _store_500(_req: Request, exc: StoreError) -> JSONResponse:
        return json_error(500, str(exc), "internal")

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        """裸 ``HTTPException`` 归一到统一错误面（404/405 带 code）。"""
        code = (
            "not_found"
            if exc.status_code == HTTPStatus.NOT_FOUND
            else "method_not_allowed"
            if exc.status_code == HTTPStatus.METHOD_NOT_ALLOWED
            else None
        )
        resp = json_error(exc.status_code, str(exc.detail), code)
        for k, v in (exc.headers or {}).items():
            resp.headers[k] = v
        return resp

    @app.exception_handler(RequestValidationError)
    async def _validation_400(
        _req: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Pydantic 校验错误转为统一 400 错误体（畸形 JSON 归为 ``bad json``）。"""
        errors = exc.errors()
        if any(e.get("type") == "json_invalid" for e in errors):
            return json_error(400, "bad json", "invalid_request")
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
            for e in errors[:3]
        )
        return json_error(400, msgs or "请求参数校验失败", "invalid_request")

    register_routers(app, deps)
    install_openapi_schemas(app)
    mount_spa(app)

    return app
