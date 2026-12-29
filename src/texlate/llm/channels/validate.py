"""LLM 渠道与请求参数边界校验：``base_url``、``model`` 与 ``dialect``。

供渠道数据层（``texlate.llm.channels``）、服务端鉴权层（``texlate.server.auth``）
及各路由模块共享，不含任何服务端状态或 HTTP 框架依赖。
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from texlate.llm.gateway.client import (
    API_DIALECTS,
    LOOPBACK_HOSTS,
    TAILNET_V4,
    normalize_base_url,
)

#: 模型名最大长度限制。
MODEL_MAX_LEN = 200


def _is_plaintext_ok_host(hostname: str) -> bool:
    """判断主机名是否允许明文 HTTP（回环地址或 Tailscale 内网主机）。"""
    h = hostname.lower()
    if h in LOOPBACK_HOSTS or h.endswith(".ts.net"):
        return True
    try:
        return ipaddress.ip_address(h) in TAILNET_V4
    except ValueError:
        return False


def validate_base_url(value: str) -> str:
    """校验并归一化 ``base_url``：拒绝 userinfo/query/fragment 及远程明文 HTTP。"""
    v = value.strip().rstrip("/")
    if any(c.isspace() or not c.isprintable() for c in v):
        msg = "invalid base_url（含空白/控制字符）"
        raise ValueError(msg)
    u = urlsplit(v)
    try:
        port = u.port
    except ValueError as e:
        msg = "invalid base_url（端口非法）"
        raise ValueError(msg) from e
    if (
        u.scheme not in ("https", "http")
        or not u.hostname
        or "@" in u.netloc
        or (port is None and u.netloc.endswith(":"))
        or u.query
        or u.fragment
    ):
        msg = "invalid base_url（不含 userinfo/query/fragment 的裸服务根）"
        raise ValueError(msg)
    if u.scheme == "http" and not _is_plaintext_ok_host(u.hostname):
        msg = "远程 API 强制 HTTPS；仅 localhost 或 tailnet 可用 HTTP"
        raise ValueError(msg)
    return normalize_base_url(v)


def validate_model(value: str) -> str:
    """校验模型名：非空、不超过长度上限且不含控制字符。"""
    v = value.strip()
    if not v or len(v) > MODEL_MAX_LEN or not v.isprintable():
        msg = "invalid model（空/超 200 字符/含控制字符）"
        raise ValueError(msg)
    return v


def validate_dialect(value: str) -> str:
    """校验 API 协议方言：``auto|openai|anthropic|responses``。"""
    v = value.strip().lower()
    if v not in API_DIALECTS:
        msg = f"invalid dialect（expect {'|'.join(sorted(API_DIALECTS))}）"
        raise ValueError(msg)
    return v
