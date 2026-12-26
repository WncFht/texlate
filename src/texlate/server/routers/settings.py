"""settings 路由：public 读面 + 合并写（任务策略/外观/配额键）。

端点面全部归 ``routers/channels.py``（渠道表/路由/探针/预设）——
``/api/settings/test`` 探活与 ``/api/providers`` 预设目录已撤。
server 形态写路径由 ``_settings_write_gate`` 关闭（settings.json/env 管理）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Body, Depends, Response
from fastapi.responses import JSONResponse

from texlate.server.http import _api_error, _json_error, json_body_guard
from texlate.server.schemas.settings import SettingsPutRequest, SettingsResponse
from texlate.server.settings import (
    SettingsStore,
    server_mode,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps

#: server 形态 ``GET /api/settings`` 摘键：前端不消费且泄漏部署拓扑
#: （``glossary_dir`` 宿主文件系统路径、``cors_origins`` 部署方跨域策略）。
#: ``quota_*`` 保留——多租户下配额上限是租户自身策略面，非拓扑。
_SERVER_SETTINGS_HIDDEN = frozenset({"cors_origins", "glossary_dir"})


def _settings_write_gate() -> None:
    """Server 模式 settings 写路径关闭（§4.1：PUT settings 是本地单机默认形态）。

    多租户形态下 settings.json 是部署方全局配置——租户可写即可改
    配额/CORS/glossary_dir 越部署方管理面。server 形态的写管理走
    settings.json 文件 / env / CLI。
    """
    if server_mode() == "server":
        raise _api_error(
            403,
            "server 模式下 settings 由部署方管理（settings.json/env），API 写关闭",
            "forbidden",
        )


_WRITE_GATE_DEP = Depends(_settings_write_gate)
_JSON_GUARD_DEP = Depends(json_body_guard)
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
        dependencies=[_WRITE_GATE_DEP, _JSON_GUARD_DEP],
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
