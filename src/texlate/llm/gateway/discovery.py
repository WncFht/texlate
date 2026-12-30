"""端点归一、网络信任域常量与模型枚举原语。"""

from __future__ import annotations

import ipaddress
import json
from typing import TYPE_CHECKING, Any

from texlate.core.text import scrub
from texlate.llm.gateway.dialects import (
    ChatOptions,
    ChatResult,
    dialect_headers,
)
from texlate.llm.gateway.errors import (
    _TRANSPORT_ERRORS,
    MalformedResponseError,
    _transport_error,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from texlate.llm.gateway.client import ChatClient

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")


def normalize_base_url(base_url: str) -> str:
    """宽容归一：剥尾 `/`、`/chat/completions`、`/v1` 后缀，得到裸服务根。"""
    url = base_url.strip().rstrip("/")
    for suffix in ("/v1/chat/completions", "/chat/completions", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


async def get_json(  # noqa: PLR0913 -- 端点/鉴权/方言显式入参
    http: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    path: str,
    status_gate: Callable[[httpx.Response], None],
    *,
    dialect: str = "openai",
) -> tuple[Any, str]:
    """``GET {base_url}{path}``，返回 ``(parsed_json, 脱敏前 200 字符摘要)``。"""
    try:
        resp = await http.get(
            f"{base_url}{path}",
            headers=dialect_headers(dialect, api_key),
        )
    except _TRANSPORT_ERRORS as e:
        raise _transport_error(e) from e
    status_gate(resp)
    snippet = scrub(resp.text[:200], api_key, strict=True)
    try:
        return resp.json(), snippet
    except (json.JSONDecodeError, RecursionError) as e:
        msg = f"non-JSON response: {snippet}"
        raise MalformedResponseError(msg) from e


def model_ids_from(items: object) -> list[str] | None:
    """提取 ``/v1/models`` 的 ``data`` 模型 id 列表；非 list 返回 ``None``。"""
    if not isinstance(items, list):
        return None
    return [str(m["id"]) for m in items if isinstance(m, dict) and "id" in m]


async def list_models(client: ChatClient) -> list[str]:
    """`GET /v1/models` → 模型 id 列表。"""
    data, snippet = await client.get_json("/v1/models")
    if not isinstance(data, dict):
        msg = f"non-object JSON response: {snippet}"
        raise MalformedResponseError(msg)
    # data 缺失/None/空值视为合法空集
    ids = model_ids_from(data.get("data") or [])
    if ids is None:
        msg = f"unexpected data field: {snippet}"
        raise MalformedResponseError(msg)
    return ids


async def probe_chat(
    client: ChatClient,
    uid: str,
    messages: list[dict[str, str]],
    opts: ChatOptions,
    *,
    req_timeout: httpx.Timeout | None = None,
) -> ChatResult:
    """``client.probe_chat`` 委托入口：指定模型直发，绕开退避。"""
    return await client.probe_chat(uid, messages, opts, req_timeout=req_timeout)
