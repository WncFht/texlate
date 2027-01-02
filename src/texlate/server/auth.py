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

    from texlate.llm.channels.routing import RoutedChannel
    from texlate.llm.channels.store import ChannelStore

from texlate.core.config import (
    ENV_BASE_URL,
    ENV_DIALECT,
    ENV_MODEL,
    env_raw,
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


def env_base_url() -> str:
    """``TEXLATE_BASE_URL`` env 兜底（未配置返回空）。"""
    return env_raw(ENV_BASE_URL)


def env_model() -> str:
    """``TEXLATE_MODEL`` env 兜底；非空值过 ``validate_model`` 防日志注入。"""
    v = env_raw(ENV_MODEL)
    return validate_model(v) if v else ""


def env_dialect() -> str:
    """``TEXLATE_DIALECT`` env 兜底——非空值过 ``validate_dialect``（同 env_model 口径）。"""
    v = env_raw(ENV_DIALECT)
    return validate_dialect(v) if v else ""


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

    key_spec = _BYOK_SPEC["api_key"]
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
        api_key, source = "", "none"
        if key_env_lookup is not None:
            # 渠道专属 key_env 已绑定注册端点，不受跨端点隔离限制
            env_name = key_env_lookup(base_url)
            if env_name:
                api_key = env_raw(env_name)
                if api_key:
                    source = "env"
        if not api_key and env_ok:
            api_key = key_spec.env(base_url)
            if api_key:
                source = "env"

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
    src = routed.key_source
    source = {
        "channel": "channel",
        "provider_env": "env",
        "none": "none",
    }.get(src, "env" if src.startswith("env:") else src)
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


def local_readiness_state(
    channels_store: ChannelStore,
) -> tuple[dict[str, Any], bool]:
    """计算 local 模式的环境变量覆盖态与凭据就绪态（与 ``AppDeps.auth`` 严格同源）。"""
    has_env_url = bool(env_base_url())
    raw_env_model = env_raw(ENV_MODEL)
    has_env_model = bool(raw_env_model)
    active = has_env_url or has_env_model
    routed: RoutedChannel | None = None
    try:
        auth: AuthContext | None = resolve_auth(
            {}, mode="local", key_env_lookup=channels_store.key_env_for
        )
    except ValueError:
        auth = None
    if not active:
        routed = channels_store.resolve_route()
        if routed is not None:
            auth = routed_auth(routed, mode="local")
    if active:
        effective_model = auth.model if auth is not None else raw_env_model
    else:
        effective_model = (
            auth.model if (auth is not None and routed is not None) else ""
        )
    env_override: dict[str, Any] = {
        "active": active,
        "base_url": has_env_url,
        "model": has_env_model,
        "effective_model": effective_model,
    }
    credential = auth is not None and auth.source != "none"
    return env_override, credential
