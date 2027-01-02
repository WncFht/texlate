"""本地回环、Tailnet 信任、Host 白名单与同源校验（``server/http/security.py``）。"""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from texlate.core.config import (
    ENV_TRUST_PRIVATE_PEER,
    ENV_TRUST_TAILNET,
    env_flag,
)
from texlate.llm.gateway.client import LOOPBACK_HOSTS
from texlate.server.settings import server_mode

if TYPE_CHECKING:
    from fastapi import Request

_TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_PRIVATE_V4 = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


def _host_only(host: str) -> str:
    """``Host`` 头剥端口 → 小写主机名（``[::1]:p`` 与裸 ``::1`` 都收）。"""
    h = host.strip().lower()
    if h.startswith("["):
        return h[1:].split("]", 1)[0]
    if h.count(":") > 1:
        return h  # 裸 IPv6（无括号写法）
    return h.split(":", 1)[0]


def trust_tailnet() -> bool:
    """本地模式下是否显式信任 Tailscale 内网来源（``TEXLATE_TRUST_TAILNET``）。"""
    return env_flag(ENV_TRUST_TAILNET, default=False)


def trust_private_peer() -> bool:
    """本地模式下是否放行 RFC1918 私有网段对端（供容器桥接 NAT 使用，不放宽 Host 校验）。"""
    return env_flag(ENV_TRUST_PRIVATE_PEER, default=False)


def _private_peer(request: Request) -> bool:
    """TCP 对端属于 RFC1918 私有 IPv4 网段（兼容 IPv4-mapped IPv6）。"""
    peer = request.client.host if request.client is not None else ""
    if not peer:
        return False
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return isinstance(addr, ipaddress.IPv4Address) and any(
        addr in net for net in _PRIVATE_V4
    )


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
    """TCP 对端属于 Tailscale 内网。"""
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
    """TCP 对端回环判定——网络层事实，伪造 ``Host`` 绕不过。"""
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
    """``--host`` 绑定地址回环判定（cli/``__main__`` 启动警告用）。"""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        h = _host_only(host)
        return h in LOOPBACK_HOSTS or h.endswith(".localhost")


def _exposed_bind_warning(host: str) -> str | None:
    """非回环绑定 + local 形态 → 警告文案；否则 ``None``。"""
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
