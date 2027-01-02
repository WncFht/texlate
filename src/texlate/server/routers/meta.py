"""meta 路由：``/api/health`` 统一就绪探活与本地 ``/api/tools/install-hjfy`` 安装入口。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from texlate import __version__
from texlate.compile import toolchain
from texlate.llm import channels as channels_pkg
from texlate.server.auth import local_readiness_state
from texlate.server.http import _STARTED_AT, ApiError, _probe_git_commit
from texlate.server.schemas.meta import HealthResponse, InstallToolResponse
from texlate.server.settings import server_mode
from texlate.server.store import StoreError

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps

log = logging.getLogger(__name__)


def register(app: FastAPI, deps: AppDeps) -> None:
    """挂载 meta 与本地工具安装端点。"""

    @app.get(
        "/api/health",
        response_model=HealthResponse,
        response_model_exclude_none=True,
    )
    async def health() -> dict[str, Any]:
        """``{mode, ok}`` 探活最小集；server 附加 ``db``/``queue_depth``；local 附加完整就绪面。"""
        if server_mode() == "server":
            # 探库失败仅降级 db=False，不返 503
            db_ok = True
            queue_depth: int | None = None
            try:
                queue_depth = len(deps.store.tasks.queued_rows())
            except (StoreError, sqlite3.Error) as e:
                log.warning("health db probe failed: %s", e)
                db_ok = False
            return {
                "mode": "server",
                "ok": True,
                "db": db_ok,
                "queue_depth": queue_depth,
            }
        has_hjfy = toolchain.resolve_tool("hjfy-pdflatex") is not None
        has_xelatex = toolchain.find_tool("xelatex") is not None
        tex_packages = await asyncio.to_thread(toolchain.probe_tex_packages)
        pymupdf = toolchain.probe_pymupdf()
        env_override, credential = local_readiness_state(
            deps.channels_store, active_cooldowns=channels_pkg.cooldowns
        )
        return {
            "mode": "local",
            "ok": True,
            "version": __version__,
            "commit": _probe_git_commit(),
            "started_at": _STARTED_AT,
            "compilers": {
                "hjfy-pdflatex": has_hjfy,
                "xelatex": has_xelatex,
                "babeldoc": (deps.babeldoc or toolchain.find_tool("babeldoc"))
                is not None,
                "tex_packages": tex_packages,
                "pymupdf": pymupdf,
            },
            "env_override": env_override,
            "ready": {
                "compiler": (has_hjfy or has_xelatex) and tex_packages,
                "credential": credential,
            },
            "platform": toolchain.platform_key(),
            "data_dir": str(deps.root),
        }

    @app.post(
        "/api/tools/install-hjfy",
        response_model=InstallToolResponse,
    )
    async def install_hjfy() -> InstallToolResponse:
        """Local 模式专属：单飞按需下载/升级钉版 ``hjfy-pdflatex``（fail-closed）。"""
        if server_mode() != "local":
            raise ApiError(403, "仅 local 模式支持在线安装本地工具", "forbidden")
        spec = toolchain.HJFY_PDFLATEX_SPEC
        try:
            outcome = await asyncio.to_thread(toolchain.ensure_or_upgrade_tool, spec)
        except toolchain.DownloadDisabledError as e:
            raise ApiError(400, str(e), "download_disabled") from None
        except toolchain.INSTALL_ERRORS as e:
            raise ApiError(
                500, f"hjfy-pdflatex 安装失败：{e}", "install_failed"
            ) from None
        return InstallToolResponse(
            ok=True, path=str(outcome.path), version=outcome.version or spec.version
        )
