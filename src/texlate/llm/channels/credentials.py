"""本地凭据环境变量、回环判定与 ``LocalCredentialState`` 单源决议（无 ``server`` 依赖）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from texlate.core.config import ENV_BASE_URL, ENV_DIALECT, ENV_MODEL, env_raw
from texlate.llm.channels.validate import (
    validate_base_url,
    validate_dialect,
    validate_model,
)
from texlate.llm.gateway.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LOOPBACK_HOSTS,
    env_key_for_url,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.llm.channels.routing import Cooldowns
    from texlate.llm.channels.store import ChannelStore


def env_base_url() -> str:
    """``TEXLATE_BASE_URL`` env 兜底（未配置返回空）。"""
    return env_raw(ENV_BASE_URL)


def env_model() -> str:
    """``TEXLATE_MODEL`` env 兜底；非空值过 ``validate_model`` 防日志注入。"""
    v = env_raw(ENV_MODEL)
    return validate_model(v) if v else ""


def env_dialect() -> str:
    """``TEXLATE_DIALECT`` env 兜底；非空值过 ``validate_dialect``。"""
    v = env_raw(ENV_DIALECT)
    return validate_dialect(v) if v else ""


def is_loopback_url(base_url: str) -> bool:
    """判断 ``base_url`` 主机是否属于本机回环地址（复用 ``LOOPBACK_HOSTS``）。"""
    try:
        host = (urlsplit(base_url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOOPBACK_HOSTS


def credential_is_ready(
    source: str, base_url: str, *, allow_loopback_keyless: bool = False
) -> bool:
    """判定凭据来源与端点是否具备发起翻译请求的条件。"""
    if source != "none":
        return True
    return allow_loopback_keyless and is_loopback_url(base_url)


def routed_key_source(key_source: str) -> str:
    """将渠道 ``key_source`` 归一为 ``channel|env|none``。"""
    return {
        "channel": "channel",
        "provider_env": "env",
        "none": "none",
    }.get(key_source, "env" if key_source.startswith("env:") else key_source)


def lookup_env_api_key(
    base_url: str,
    *,
    key_env_lookup: Callable[[str], str] | None = None,
    allow_provider_env: bool = True,
) -> tuple[str, str]:
    """按渠道专属 ``key_env`` > provider 环境变量解析 API Key，返回 ``(api_key, source)``。"""
    if key_env_lookup is not None:
        # 渠道专属 key_env 已绑定注册端点，不受跨端点隔离限制
        env_name = key_env_lookup(base_url)
        if env_name:
            key = env_raw(env_name)
            if key:
                return key, "env"
    if allow_provider_env:
        key = env_key_for_url(base_url)
        if key:
            return key, "env"
    return "", "none"


@dataclass(frozen=True, slots=True)
class LocalCredentialState:
    """Local 模式的统一凭据与覆盖状态（供 ``/api/health``、CLI 启动摘要、``export`` 与 ``doctor`` 共用）。"""

    env_active: bool
    env_base_url: bool
    env_model: bool
    effective_model: str
    effective_base_url: str
    api_key: str
    dialect: str
    credential_ready: bool
    reason: str
    cooling: bool = False


def _resolve_env_local(
    key_env_lookup: Callable[[str], str],
) -> tuple[str, str, str, str, str] | None:
    """解析 local 模式纯环境变量凭据；任一 env 非法则返回 ``None``。"""
    try:
        raw_url = env_base_url()
        base_url = validate_base_url(raw_url) if raw_url else DEFAULT_BASE_URL
        model = env_model() or DEFAULT_MODEL
        dialect = env_dialect() or "auto"
    except ValueError:
        return None
    api_key, source = lookup_env_api_key(base_url, key_env_lookup=key_env_lookup)
    return base_url, model, dialect, api_key, source


def resolve_local_credential(
    channels_store: ChannelStore,
    *,
    active_cooldowns: Cooldowns | None = None,
) -> LocalCredentialState:
    """计算 local 模式的环境变量覆盖态、有效端点/模型与凭据就绪态（与 ``AppDeps.auth`` 同源）。"""
    has_env_url = bool(env_base_url())
    raw_env_model = env_raw(ENV_MODEL)
    has_env_model = bool(raw_env_model)
    active = has_env_url or has_env_model
    env_cred = _resolve_env_local(channels_store.key_env_for)

    if active:
        if env_cred is not None:
            base_url, model, dialect, api_key, source = env_cred
            ready = credential_is_ready(
                source, base_url, allow_loopback_keyless=has_env_url
            )
        else:
            base_url, model, dialect, api_key, ready = (
                env_base_url(),
                raw_env_model,
                "auto",
                "",
                False,
            )
        return LocalCredentialState(
            env_active=True,
            env_base_url=has_env_url,
            env_model=has_env_model,
            effective_model=model,
            effective_base_url=base_url,
            api_key=api_key,
            dialect=dialect,
            credential_ready=ready,
            reason="env_override" if ready else "env_missing_key",
        )

    routed = channels_store.resolve_route(active_cooldowns=active_cooldowns)
    if routed is not None:
        source = routed_key_source(routed.key_source)
        ch = routed.channel
        ready = credential_is_ready(source, ch.base_url, allow_loopback_keyless=True)
        reason = (
            "channel"
            if source != "none"
            else ("channel_loopback" if ready else "missing")
        )
        return LocalCredentialState(
            env_active=False,
            env_base_url=False,
            env_model=False,
            effective_model=routed.wire_model,
            effective_base_url=ch.base_url,
            api_key=routed.api_key,
            dialect=str(env_dialect() or ch.protocol or "auto"),
            credential_ready=ready,
            reason=reason,
        )

    data = channels_store.load()
    from texlate.llm.channels import (  # noqa: PLC0415 -- 读取模块级 cooldowns 响应运行期替换
        routing as routing_mod,
    )

    cd = active_cooldowns if active_cooldowns is not None else routing_mod.cooldowns
    cooled_enabled = any(
        c.enabled
        and (
            cd.is_cooled(c.id, "")
            or any(
                m.enabled and cd.is_cooled(c.id, m.redirect_model or m.model)
                for m in c.models
            )
        )
        for c in data.channels
    )
    if env_cred is not None and env_cred[4] != "none":
        base_url, model, dialect, api_key, _source = env_cred
        return LocalCredentialState(
            env_active=False,
            env_base_url=False,
            env_model=False,
            effective_model=model,
            effective_base_url=base_url,
            api_key=api_key,
            dialect=dialect,
            credential_ready=True,
            reason="env_key_only",
            cooling=cooled_enabled,
        )
    return LocalCredentialState(
        env_active=False,
        env_base_url=False,
        env_model=False,
        effective_model="",
        effective_base_url="",
        api_key="",
        dialect="auto",
        credential_ready=False,
        reason="cooling" if cooled_enabled else "missing",
        cooling=cooled_enabled,
    )


__all__ = [
    "LocalCredentialState",
    "credential_is_ready",
    "env_base_url",
    "env_dialect",
    "env_model",
    "is_loopback_url",
    "lookup_env_api_key",
    "resolve_local_credential",
    "routed_key_source",
]
