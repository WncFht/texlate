"""本地回环、Tailnet 信任、容器网关对端信任、Host 白名单与同源校验（``server/http/security.py``）。"""

from __future__ import annotations

import ipaddress
import logging
import socket
import struct
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from texlate.core.config import (
    ENV_TRUST_PRIVATE_PEER,
    ENV_TRUST_TAILNET,
    env_flag,
    env_raw,
)
from texlate.llm.gateway.client import LOOPBACK_HOSTS
from texlate.server.settings import server_mode

if TYPE_CHECKING:
    from fastapi import Request

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

log = logging.getLogger(__name__)

_TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_PROC_ROUTE = Path("/proc/net/route")
_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
_FALSE_WORDS = frozenset({"0", "false", "no", "off", ""})


def _host_only(host: str) -> str:
    """``Host`` 头剥端口 → 小写主机名；拒绝 userinfo、畸形括号与非数字端口。"""
    h = host.strip().lower()
    if not h or "@" in h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        rest = h[end + 1 :] if end > 1 else "!"
        valid = not rest or (rest.startswith(":") and rest[1:].isdigit())
        return h[1:end] if valid else ""
    if h.count(":") > 1:
        return h  # 裸 IPv6（无括号写法）
    if ":" in h:
        name, port = h.split(":", 1)
        return name if port.isdigit() else ""
    return h


def trust_tailnet() -> bool:
    """本地模式下是否显式信任 Tailscale 内网来源（``TEXLATE_TRUST_TAILNET``）。"""
    return env_flag(ENV_TRUST_TAILNET, default=False)


def _default_gateway_v4() -> frozenset[IPNetwork]:
    """从 ``/proc/net/route`` 解析默认路由 IPv4 网关（非 Linux 或读取失败返回空集）。"""
    try:
        text = _PROC_ROUTE.read_text(encoding="ascii", errors="ignore")
    except OSError:
        return frozenset()
    nets: set[IPNetwork] = set()
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 8:  # noqa: PLR2004 -- /proc/net/route 至少含 Mask 列
            continue
        dest_hex, gw_hex, flags_hex, mask_hex = cols[1], cols[2], cols[3], cols[7]
        if dest_hex != "00000000" or mask_hex != "00000000" or gw_hex == "00000000":
            continue
        try:
            if (int(flags_hex, 16) & 0x3) != 0x3:  # noqa: PLR2004 -- RTF_UP | RTF_GATEWAY
                continue
            gw_ip = socket.inet_ntoa(struct.pack("=I", int(gw_hex, 16)))
            nets.add(ipaddress.ip_network(f"{gw_ip}/32"))
        except (ValueError, OSError, struct.error):
            continue
    return frozenset(nets)


def trusted_private_networks() -> frozenset[IPNetwork]:
    """解析 ``TEXLATE_TRUST_PRIVATE_PEER`` 允许的容器桥接对端网段。

    真值（``1/true/yes/on``）仅自动解析本机默认路由 IPv4 网关；
    显式逗号分隔 IP/CIDR 仅接受非全网的私有或链路本地网段。
    """
    raw = env_raw(ENV_TRUST_PRIVATE_PEER)
    low = raw.lower()
    if low in _FALSE_WORDS:
        return frozenset()
    if low in _TRUE_WORDS:
        return _default_gateway_v4()
    nets: set[IPNetwork] = set()
    for tok in raw.split(","):
        item = tok.strip()
        if not item:
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            log.warning("忽略非法 TEXLATE_TRUST_PRIVATE_PEER 项：%s", item)
            continue
        if (
            net.prefixlen > 0
            and (net.is_private or net.is_link_local)
            and not net.is_unspecified
            and not net.is_multicast
        ):
            nets.add(net)
        else:
            log.warning("拒绝过宽或非私有 TEXLATE_TRUST_PRIVATE_PEER 项：%s", item)
    return frozenset(nets)


def trust_private_peer() -> bool:
    """本地模式下是否实际存在可信任的容器桥接对端网段。"""
    return bool(trusted_private_networks())


def _private_peer(
    request: Request, networks: frozenset[IPNetwork] | None = None
) -> bool:
    """TCP 对端命中 ``TEXLATE_TRUST_PRIVATE_PEER`` 允许网段（兼容 IPv4-mapped IPv6）。"""
    allowed = trusted_private_networks() if networks is None else networks
    if not allowed:
        return False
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
    return any(addr in net for net in allowed)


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
