"""settings 路由：读取与局部更新（server 模式关闭写路径）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Body, Depends, Response
from fastapi.responses import JSONResponse

from texlate.server.http import _api_error, _json_error
from texlate.server.schemas.settings import SettingsPutRequest, SettingsResponse
from texlate.server.settings import (
    SettingsStore,
    server_mode,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps

#: server 模式隐藏部署拓扑键（保留 quota_* 供租户查看）
_SERVER_SETTINGS_HIDDEN = frozenset({"cors_origins", "glossary_dir"})


def _settings_write_gate() -> None:
    """Server 模式禁止通过 API 修改全局 ``settings.json``。"""
    if server_mode() == "server":
        raise _api_error(
            403,
            "server 模式下 settings 由部署方管理（settings.json/env），API 写关闭",
            "forbidden",
        )


_WRITE_GATE_DEP = Depends(_settings_write_gate)
_SETTINGS_BODY_DEFAULT = Body(default_factory=SettingsPutRequest)


def register(app: FastAPI, deps: AppDeps) -> None:
    """挂载 settings 端点。"""

    @app.get(
        "/api/settings",
        response_model=SettingsResponse,
        response_model_exclude_none=True,
    )
    async def settings_get() -> dict[str, Any]:
        """public_settings：server 摘部署拓扑键。"""
        data = deps.settings_store.public()
        if server_mode() == "server":
            for k in _SERVER_SETTINGS_HIDDEN:
                data.pop(k, None)
        return data

    @app.put(
        "/api/settings",
        response_model=SettingsResponse,
        response_model_exclude_none=True,
        dependencies=[_WRITE_GATE_DEP],
    )
    async def settings_put(
        payload: Annotated[SettingsPutRequest, _SETTINGS_BODY_DEFAULT],
    ) -> Response:
        """合并更新（0600 原子写）。

        键白名单 = ``SettingsStore.FIELDS``；未识别键不落盘，并在响应
        ``ignored`` 字段中回显。
        """
        allowed = set(SettingsStore.FIELDS)
        raw = payload.model_dump(exclude_unset=True)
        ignored = sorted(set(raw) - allowed)
        body = {k: v for k, v in raw.items() if k in allowed}
        try:
            await asyncio.to_thread(deps.settings_store.save, body)
        except (TypeError, ValueError) as e:
            return _json_error(400, str(e), "invalid_request")
        resp = deps.settings_store.public()
        if ignored:
            resp["ignored"] = ignored
        return JSONResponse(resp)
