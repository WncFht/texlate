"""BYOK 凭证决议（header/env 回落）与租户指纹。"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.llm.channels.routing import Cooldowns, RoutedChannel
    from texlate.llm.channels.store import ChannelStore

from texlate.llm.channels.credentials import (
    credential_is_ready,
    env_base_url,
    env_dialect,
    env_model,
    lookup_env_api_key,
    resolve_local_credential,
    routed_key_source,
)
from texlate.llm.channels.routing import select_exact_route
from texlate.llm.channels.validate import (
    validate_base_url,
    validate_dialect,
    validate_model,
)
from texlate.llm.gateway.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    env_key_for_url,
)
from texlate.server.settings import server_mode

SALT_FILE = "server_salt"


def env_key_for(base_url: str) -> str:
    """按 provider 映射读 env key——委托 ``xlat.client.env_key_for_url`` 单源。"""
    return env_key_for_url(base_url)


@dataclass(frozen=True, slots=True)
class _ByokField:
    """BYOK 单字段的请求头/环境变量决议规格（仅 ``api_key`` 不做格式校验）。"""

    attr: str
    header: str
    env: Callable[[str], str]
    validate: Callable[[str], str] | None
    default: str


#: deps 读头、resolve_auth 回落与 CORS allow_headers 的唯一字段定义源
BYOK_FIELDS: tuple[_ByokField, ...] = (
    _ByokField("api_key", "x-texlate-key", env_key_for, None, ""),
    _ByokField(
        "base_url",
        "x-texlate-base-url",
        lambda _url: env_base_url(),
        validate_base_url,
        DEFAULT_BASE_URL,
    ),
    _ByokField(
        "model",
        "x-texlate-model",
        lambda _url: env_model(),
        validate_model,
        DEFAULT_MODEL,
    ),
    _ByokField(
        "dialect",
        "x-texlate-dialect",
        lambda _url: env_dialect(),
        validate_dialect,
        "auto",
    ),
)

_BYOK_SPEC = {spec.attr: spec for spec in BYOK_FIELDS}


_SALT_LOCK = threading.Lock()


def server_salt(root: Path) -> str:
    """读取或通过 ``O_CREAT|O_EXCL`` 原子生成 0600 租户指纹盐（空白文件视为未初始化）。"""
    path = root / SALT_FILE
    try:
        salt = path.read_text(encoding="utf-8").strip()
    except OSError:
        salt = ""
    if salt:
        return salt
    new_salt = secrets.token_hex(16)
    with _SALT_LOCK:
        # 生成耗熵不持锁；锁内重读——等待期他线程可能已写妥
        try:
            salt = path.read_text(encoding="utf-8").strip()
        except OSError:
            salt = ""
        if salt:
            return salt
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # 他进程胜方 open→write 之间文件短暂为空；超时则视为无人写的空白文件并重建
            for _ in range(100):
                time.sleep(0.005)
                try:
                    salt = path.read_text(encoding="utf-8").strip()
                except OSError:
                    salt = ""
                if salt:
                    return salt
            path.write_text(new_salt, encoding="utf-8", newline="")
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new_salt)
        path.chmod(0o600)
        return new_salt


@dataclass(frozen=True, slots=True)
class AuthContext:
    """单次请求解析后的有效凭据（仅驻留内存）；``source`` 为 ``header|channel|env|none``。"""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    dialect: str = "auto"
    source: str = "none"
    tenant: str = "local"
    channel_id: str = ""
    pinned: RoutedChannel | None = field(default=None, repr=False)
    settings: dict[str, Any] = field(default_factory=dict)


def _resolve_field(
    spec: _ByokField,
    header_value: str,
    base_url: str = "",
) -> str:
    """非 key 字段按 header > env > 缺省回落，并对 env 值幂等复验。"""
    assert spec.validate is not None  # noqa: S101 -- api_key 走独立分支，表内保证非空
    if header_value:
        return spec.validate(header_value)
    env = spec.env(base_url)
    if env:
        return spec.validate(env)
    return spec.default


def tenant_for(api_key: str, *, mode: str, salt: str) -> str:
    """Local 恒返回 ``local``；server 返回 ``k_ + sha256(key+salt)[:12]``。"""
    if mode != "server":
        return "local"
    return "k_" + hashlib.sha256((api_key + salt).encode()).hexdigest()[:12]


def resolve_auth(  # noqa: PLR0913 -- 凭据四级阶梯逐级一支 + header 四槽/headers/mode/salt/key_env 钩即决议面
    settings: dict[str, Any],
    *,
    header_key: str = "",
    header_base_url: str = "",
    header_model: str = "",
    header_dialect: str = "",
    headers: Mapping[str, str] | None = None,
    mode: str = "local",
    salt: str = "",
    key_env_lookup: Callable[[str], str] | None = None,
) -> AuthContext:
    """按 header > 渠道 ``key_env`` > provider env 解析凭据（server 无 header key 不回落 env）。"""
    if headers is not None:
        header_in = {
            spec.attr: str(headers.get(spec.header) or "") for spec in BYOK_FIELDS
        }
    else:
        header_in = {
            "api_key": header_key,
            "base_url": header_base_url,
            "model": header_model,
            "dialect": header_dialect,
        }
    url_spec = _BYOK_SPEC["base_url"]
    base_url = _resolve_field(url_spec, header_in["base_url"])
    env_url = url_spec.env("")
    model = _resolve_field(_BYOK_SPEC["model"], header_in["model"], base_url)
    dialect = _resolve_field(_BYOK_SPEC["dialect"], header_in["dialect"], base_url)

    if header_in["api_key"]:
        api_key, source = header_in["api_key"], "header"
    elif mode == "server":
        api_key, source = "", "none"
    else:
        # 跨端点隔离：请求头显式指定了其他端点却未带 key 时，不回灌环境变量凭据。
        try:
            env_norm = validate_base_url(env_url) if env_url else ""
        except ValueError:
            # 畸形 TEXLATE_BASE_URL 仅视为不匹配，不升格为 400
            env_norm = ""
        env_ok = not header_in["base_url"] or (bool(env_norm) and base_url == env_norm)
        api_key, source = lookup_env_api_key(
            base_url,
            key_env_lookup=key_env_lookup,
            allow_provider_env=env_ok,
        )

    return AuthContext(
        api_key=api_key,
        base_url=base_url,
        model=model,
        dialect=dialect,
        source=source,
        tenant=tenant_for(api_key, mode=mode, salt=salt),
        settings=settings,
    )


def routed_auth(
    routed: RoutedChannel,
    *,
    settings: dict[str, Any] | None = None,
    mode: str = "local",
    salt: str = "",
    pinned: bool = False,
) -> AuthContext:
    """将渠道路由结果转换为 ``AuthContext``（``TEXLATE_DIALECT`` 优先于渠道 protocol）。"""
    ch = routed.channel
    key = routed.api_key
    source = routed_key_source(routed.key_source)
    return AuthContext(
        api_key=key,
        base_url=ch.base_url,
        model=routed.wire_model,
        dialect=str(env_dialect() or ch.protocol or "auto"),
        source=source,
        tenant=tenant_for(key, mode=mode, salt=salt),
        channel_id=ch.id,
        pinned=routed if pinned else None,
        settings=settings or {},
    )


def pinned_auth(
    channels: ChannelStore,
    channel_id: object,
    model: str,
    *,
    headers: Mapping[str, str] | None = None,
    settings: dict[str, Any] | None = None,
) -> AuthContext:
    """建任务及恢复时绑定同一渠道与线上模型，禁止凭据或端点覆盖。"""
    if (
        server_mode() != "local"
        or (headers and any(spec.header in headers for spec in BYOK_FIELDS))
        or env_base_url()
        or env_model()
        or env_dialect()
    ):
        msg = "仅本地模式可指定渠道，且不能同时使用 BYOK 或环境变量覆盖端点、模型或协议"
        raise ValueError(msg)
    route = (
        select_exact_route(channels.load().channels, channel_id, model)
        if isinstance(channel_id, str)
        else None
    )
    if route is None:
        msg = "请选择已启用的渠道和该渠道的线上模型"
        raise ValueError(msg)
    return routed_auth(route, settings=settings, pinned=True)


def auth_is_ready(auth: AuthContext, *, allow_loopback_keyless: bool = False) -> bool:
    """判定 ``AuthContext`` 是否具备发起翻译请求的凭据条件。"""
    return credential_is_ready(
        auth.source, auth.base_url, allow_loopback_keyless=allow_loopback_keyless
    )


def local_readiness_state(
    channels_store: ChannelStore,
    *,
    active_cooldowns: Cooldowns | None = None,
) -> tuple[dict[str, Any], bool]:
    """返回 ``(env_override 字典, credential_ready 布尔)`` 供 ``/api/health`` 序列化。"""
    st = resolve_local_credential(channels_store, active_cooldowns=active_cooldowns)
    env_override: dict[str, Any] = {
        "active": st.env_active,
        "base_url": st.env_base_url,
        "model": st.env_model,
        "effective_model": st.effective_model,
    }
    return env_override, st.credential_ready
