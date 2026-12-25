"""``/api/channels*`` 强类型 FastAPI 路由：渠道配置读写 + 路由选择 + 预设 + 两段探针。

请求体与出参全部绑定 ``texlate.server.channels.schema`` 的 Pydantic v2 DTO，
使 FastAPI OpenAPI 契约完整导出强类型模型；``server`` 形态经 router 级
``Depends(_channels_gate)`` 整面 403（在请求体解析前即拦截）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Body, Depends, Request

from texlate.core.config import env_raw
from texlate.server.channels import (
    CHANNEL_PRESETS,
    ChannelPresetItem,
    ChannelPresetsResponse,
    ChannelProbeByIdRequest,
    ChannelProbeRequest,
    ChannelsPutRequest,
    ChannelsViewResponse,
    ModelEntry,
    ProbeReport,
    PublicChannel,
    RouteConfig,
    RouteUpdateRequest,
    credential_for,
    local_model_name,
    probe_channel,
)
from texlate.server.http import _JSON_BODY_CAP, _api_error, _cap_request_body
from texlate.server.settings import server_mode

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps


def _channels_gate() -> None:
    """Server 模式渠道面全关（channels.json/env 由部署方管理）。"""
    if server_mode() == "server":
        raise _api_error(
            403,
            "server 模式下渠道由部署方管理（channels.json/env），API 关闭",
            "forbidden",
        )


async def _json_body_guard(request: Request) -> None:
    """JSON 写端点体闸：流式 4MB 上界 + 非空请求体须 ``application/json``（CSRF 防线）。"""
    _cap_request_body(request, _JSON_BODY_CAP, "body_too_large", "body")
    raw = await request.body()
    if not raw:
        return
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise _api_error(
            415, "Content-Type 须为 application/json", "unsupported_media_type"
        )


_GATE_DEP = Depends(_channels_gate)
_JSON_GUARD_DEP = Depends(_json_body_guard)
_ROUTE_BODY_DEFAULT = Body(default_factory=RouteUpdateRequest)


def _view(deps: AppDeps) -> ChannelsViewResponse:
    """组装 ``channels.json`` 脱敏公开视图、当前路由决议与渠道级冷却列表。"""
    from texlate.server import channels as channels_pkg  # noqa: PLC0415

    data = deps.channels_store.load()
    resolved = deps.channels_store.resolve_route()
    return ChannelsViewResponse(
        channels=[PublicChannel.from_record(c) for c in data["channels"]],
        route=RouteConfig.model_validate(data["route"]),
        active_id=str(resolved["channel"]["id"]) if resolved else "",
        active_model=str(resolved["wire_model"]) if resolved else "",
        cooling=channels_pkg.cooldowns.cooled_channel_ids(data["channels"]),
    )


async def _probe_by_id(deps: AppDeps, payload: ChannelProbeByIdRequest) -> ProbeReport:
    """按渠道 id 解析凭据与模型列表、执行两段探针并将报告钉回 ``last_probe``。"""
    channels = deps.channels_store.load()["channels"]
    c = next((x for x in channels if x["id"] == payload.id), None)
    if c is None:
        raise _api_error(404, f"渠道不存在：{payload.id}", "not_found")
    key, _src = credential_for(c)
    if payload.models is not None:
        by_local = {local_model_name(m): m for m in c["models"]}
        models = [
            by_local.get(n, ModelEntry(model=n).model_dump()) for n in payload.models
        ]
    else:
        models = list(c["models"])
    report = await probe_channel(str(c["base_url"]), key, str(c["protocol"]), models)
    await asyncio.to_thread(deps.channels_store.record_probe, payload.id, report)
    return ProbeReport.model_validate(report)


def register(app: FastAPI, deps: AppDeps) -> None:
    """挂载 ``/api/channels*`` 强类型路由。"""
    router = APIRouter(
        prefix="/api/channels",
        tags=["channels"],
        dependencies=[_GATE_DEP],
    )

    @router.get("", response_model=ChannelsViewResponse)
    async def channels_get() -> ChannelsViewResponse:
        """获取脱敏渠道列表、期望路由、当前生效决议与冷却中的渠道 id。"""
        return _view(deps)

    @router.put(
        "",
        response_model=ChannelsViewResponse,
        dependencies=[_JSON_GUARD_DEP],
    )
    async def channels_put(payload: ChannelsPutRequest) -> ChannelsViewResponse:
        """整表替换写渠道配置（``ChannelStore.save`` 归一化与凭据保留语义）。"""
        try:
            await asyncio.to_thread(
                deps.channels_store.save,
                payload.channels,
                payload.route,
            )
        except (TypeError, ValueError) as e:
            raise _api_error(400, str(e), "invalid_request") from e
        return _view(deps)

    @router.post(
        "/route",
        response_model=ChannelsViewResponse,
        dependencies=[_JSON_GUARD_DEP],
    )
    async def channels_route(
        payload: Annotated[RouteUpdateRequest, _ROUTE_BODY_DEFAULT],
    ) -> ChannelsViewResponse:
        """更新路由选择（``channel_id`` + ``model``），渠道本体与凭据保持不动。"""
        try:
            await asyncio.to_thread(
                deps.channels_store.save,
                deps.channels_store.load()["channels"],
                payload,
            )
        except (TypeError, ValueError) as e:
            raise _api_error(400, str(e), "invalid_request") from e
        return _view(deps)

    @router.get("/presets", response_model=ChannelPresetsResponse)
    async def channels_presets() -> ChannelPresetsResponse:
        """返回服务商预设目录及对应 env 凭据是否已配置状态。"""
        return ChannelPresetsResponse(
            presets=[
                ChannelPresetItem(
                    id=str(p["id"]),
                    name=str(p["name"]),
                    protocol=str(p["protocol"]),
                    base_url=str(p["base_url"]),
                    models=list(p["models"]),
                    key_env=str(p["key_env"]),
                    has_env_key=bool(env_raw(str(p.get("key_env") or ""))),
                )
                for p in CHANNEL_PRESETS
            ]
        )

    @router.post(
        "/probe",
        response_model=ProbeReport,
        dependencies=[_JSON_GUARD_DEP],
    )
    async def channels_probe(payload: ChannelProbeRequest) -> ProbeReport:
        """两段行为探针：按渠道 id 探（含回钉 ``last_probe``）或裸端点显式 key 直探。"""
        if isinstance(payload, ChannelProbeByIdRequest):
            return await _probe_by_id(deps, payload)
        report = await probe_channel(
            payload.base_url,
            payload.api_key,
            payload.protocol,
            [m.model_dump() for m in payload.models],
        )
        return ProbeReport.model_validate(report)

    app.include_router(router)
