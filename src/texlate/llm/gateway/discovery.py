"""xlat 端点归一与模型枚举原语。

``xlat.client`` 内部子模块：``normalize_base_url`` 端点归一、
``LOOPBACK_HOSTS`` / ``TAILNET_V4`` 网络信任域常量、``get_json`` /
``model_ids_from`` / ``list_models`` / ``probe_chat``。
叶子不引 ``client``（环断）。
"""

from __future__ import annotations

import ipaddress
import json
from typing import TYPE_CHECKING, Any

from texlate.core.text import scrub
from texlate.llm.gateway.dialects import (
    ChatOptions,
    ChatResult,
    openai_headers,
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

# ---------------------------------------------------------------- 端点归一 / 信任域

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
#: tailnet CGNAT 段（与 ``channels.validate._is_plaintext_ok_host`` 同信任域）
TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")


def normalize_base_url(base_url: str) -> str:
    """宽容归一：剥尾 `/`、`/chat/completions`、`/v1` 后缀，得到裸服务根。"""
    url = base_url.strip().rstrip("/")
    for suffix in ("/v1/chat/completions", "/chat/completions", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


# ---------------------------------------------------------------- 枚举与探活


async def get_json(
    http: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    path: str,
    status_gate: Callable[[httpx.Response], None],
) -> tuple[Any, str]:
    """``GET {base_url}{path}`` → (parsed JSON, 脱敏 body 摘要)。

    传输/HTTP 状态/JSON 解析错误按 ``_chat_once`` 同口径分类抛出；
    返回的 ``snippet``（响应体前 200 字符脱敏）留给调用方拼形状错误消息。
    """
    try:
        resp = await http.get(
            f"{base_url}{path}",
            headers=openai_headers(api_key),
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
    """``/v1/models`` 的 ``data`` 成员 → 模型 id 列；非 list 回 ``None``。

    ``list_models``（上方）与渠道探针 ``probe_channel`` 的同一形状合同
    ——list 闸 + dict+``id`` 逐成员过滤 + ``str()`` 强转。
    """
    if not isinstance(items, list):
        return None
    return [str(m["id"]) for m in items if isinstance(m, dict) and "id" in m]


async def list_models(client: ChatClient) -> list[str]:
    """`GET /v1/models` → 模型 id 列表。"""
    data, snippet = await client.get_json("/v1/models")
    if not isinstance(data, dict):
        msg = f"non-object JSON response: {snippet}"
        raise MalformedResponseError(msg)
    # ``or []``：``data`` 缺失/None/空值按空集过闸（非畸形）——与 providers
    # 侧 ``data.get("data")`` 直取的 None 失败口径刻意不同，勿并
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
