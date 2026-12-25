"""渠道路由决议、凭据三级阶梯、鉴权构造与进程内两级冷却断路器。

冷却是进程态（``cooldowns`` 模块级单例）：``(channel_id, wire_model)``
与 ``channel_id`` 两级 ``monotonic`` 到期戳——渠道级失败（auth/billing/
传输死）标渠道键，模型级失败（404/429/5xx）标模型键；路由求值期自动
过滤冷却中的候选组合，进程重启清零。
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import env_raw
from texlate.server.auth import AuthContext, env_dialect, tenant_for
from texlate.server.channels.schema import local_model_name, wire_model
from texlate.xlat.client import (
    AuthError,
    BillingError,
    ChatError,
    ContentFilterError,
    EndpointNotFoundError,
    RetryableHTTPError,
    env_key_for_url,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: 冷却 TTL 分级（秒）：凭据终态长冷、模型摘除/不可恢复故障中冷、可重试故障短冷。
_COOLDOWN_AUTH_S: Final = 300.0
_COOLDOWN_MODEL_S: Final = 600.0
_COOLDOWN_RETRYABLE_S: Final = 60.0


class Cooldowns:
    """``(channel_id, wire_model)`` / ``channel_id`` 两级进程内冷却表。

    线程安全：``mark`` / ``is_cooled`` 可跨 worker 线程并发调用；过期条目
    在写入时惰性清理，避免长跑进程无界增长。
    """

    def __init__(self) -> None:
        """初始化空冷却表与互斥锁。"""
        self._until: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    def mark(self, channel_id: str, wire: str, ttl: float) -> None:
        """标冷却：``wire=""`` 表示渠道级冷却，非空表示模型级冷却。"""
        if not channel_id or ttl <= 0:
            return
        self._sweep()
        with self._lock:
            self._until[(channel_id, wire)] = time.monotonic() + ttl

    def is_cooled(self, channel_id: str, wire: str) -> bool:
        """渠道级或指定模型级任一处于冷却期 → ``True``。"""
        now = time.monotonic()
        with self._lock:
            ch_until = self._until.get((channel_id, ""), 0.0)
            m_until = self._until.get((channel_id, wire), 0.0)
        return ch_until > now or m_until > now

    def clear(self) -> None:
        """清空全部冷却记录。"""
        with self._lock:
            self._until.clear()

    def cooled_channel_ids(self, channels: Sequence[Mapping[str, Any]]) -> list[str]:
        """返回处于渠道级冷却中的渠道 id 列表（保持原顺序）。"""
        return [str(c["id"]) for c in channels if self.is_cooled(str(c["id"]), "")]

    def mark_error(self, channel_id: str, wire: str, e: ChatError) -> float:
        """根据错误分级落冷却戳并返回 TTL（``0.0`` 表示不冷却）。

        - 渠道级（``wire=""``）：``AuthError`` / ``BillingError``（300s）与
          传输死 ``RetryableHTTPError(status<0)``（60s）。
        - 不标冷却：``ContentFilterError``（块内容触发，不牵连同模型他块）。
        - 模型级：``EndpointNotFoundError``（600s）、可重试故障（60s）、其余（600s）。
        """
        if not channel_id:
            return 0.0
        if isinstance(e, (AuthError, BillingError)):
            ttl, scope_wire = _COOLDOWN_AUTH_S, ""
        elif isinstance(e, RetryableHTTPError) and e.status < 0:
            ttl, scope_wire = _COOLDOWN_RETRYABLE_S, ""
        elif isinstance(e, ContentFilterError):
            return 0.0
        elif isinstance(e, EndpointNotFoundError):
            ttl, scope_wire = _COOLDOWN_MODEL_S, wire
        elif e.retryable:
            ttl, scope_wire = _COOLDOWN_RETRYABLE_S, wire
        else:
            ttl, scope_wire = _COOLDOWN_MODEL_S, wire
        self.mark(channel_id, scope_wire, ttl)
        return ttl

    def _sweep(self) -> None:
        now = time.monotonic()
        with self._lock:
            dead = [k for k, until in self._until.items() if until <= now]
            for k in dead:
                del self._until[k]


#: 进程级冷却表单例——跨 ChannelStore 实例与任务共享近期失败史。
cooldowns = Cooldowns()


def credential_for(channel: Mapping[str, Any]) -> tuple[str, str]:
    """Channel → ``(api_key, source)`` 三级凭据阶梯：inline > key_env > provider env。

    ``source`` 记档值（``channel`` / ``env:<NAME>`` / ``provider_env`` / ``none``）
    用于审计与告警归因；key 原值绝不进日志。
    """
    key = str(channel.get("api_key") or "")
    if key:
        return key, "channel"
    env_name = str(channel.get("key_env") or "")
    if env_name:
        key = env_raw(env_name)
        if key:
            return key, f"env:{env_name}"
    key = env_key_for_url(str(channel.get("base_url") or ""))
    if key:
        return key, "provider_env"
    return "", "none"


def routed_auth(
    routed: Mapping[str, Any],
    *,
    settings: dict[str, Any] | None = None,
    mode: str = "local",
    salt: str = "",
) -> AuthContext:
    """将路由决议包转换为 ``AuthContext``（请求径与重放径单源）。

    ``TEXLATE_DIALECT`` env 逃生舱优先级高于渠道 ``protocol``。
    """
    ch = routed["channel"]
    key = str(routed["api_key"] or "")
    src = str(routed["key_source"])
    source = {
        "channel": "channel",
        "provider_env": "env",
        "none": "none",
    }.get(src, "env" if src.startswith("env:") else src)
    return AuthContext(
        api_key=key,
        base_url=str(ch["base_url"]),
        model=str(routed["wire_model"]),
        dialect=str(env_dialect() or ch["protocol"] or "auto"),
        source=source,
        tenant=tenant_for(key, mode=mode, salt=salt),
        channel_id=str(ch["id"]),
        settings=settings or {},
    )


def _routed_bundle(ch: Mapping[str, Any], entry: Mapping[str, Any]) -> dict[str, Any]:
    """组装 ``select_route`` 决议包。"""
    key, src = credential_for(ch)
    return {
        "channel": dict(ch),
        "entry": dict(entry),
        "api_key": key,
        "key_source": src,
        "wire_model": wire_model(entry),
    }


def select_route(  # noqa: C901 -- 钉渠道 / 显式模型匹配 / 兜底三级 + 冷却过滤平铺
    channels: Sequence[Mapping[str, Any]],
    route: Mapping[str, Any],
    *,
    active_cooldowns: Cooldowns | None = None,
) -> dict[str, Any] | None:
    """按优先级与冷却状态决议当前生效渠道与线上模型名；无可用候选 → ``None``。

    决议规则：
    1. 仅考虑 ``enabled=True`` 渠道；若 ``route.channel_id != "auto"`` 则锁定该渠道。
    2. 按 ``priority`` 降序遍历（同分保原序）。
    3. 第一遍：若 ``route.model`` 非空，优先命中显式配置该本地名或线上名的 enabled 条目。
    4. 第二遍：兜底选最高优先级非冷却渠道的首个 enabled 模型（全禁则首条；无模型表且
       ``want`` 非空时按裸名直发）。
    5. 渠道级或模型级处于冷却中的候选一律跳过。
    """
    cd = active_cooldowns if active_cooldowns is not None else cooldowns
    candidates = [c for c in channels if c.get("enabled")]
    if not candidates:
        return None
    pinned_id = str(route.get("channel_id") or "auto")
    if pinned_id != "auto":
        pinned = next((c for c in candidates if c["id"] == pinned_id), None)
        candidates = [pinned] if pinned is not None else []
    candidates.sort(key=lambda c: -int(c["priority"]))
    want = str(route.get("model") or "")

    for ch in candidates:
        cid = str(ch["id"])
        if cd.is_cooled(cid, ""):
            continue
        entry = next(
            (
                e
                for e in ch["models"]
                if e["enabled"]
                and want
                and (local_model_name(e) == want or wire_model(e) == want)
            ),
            None,
        )
        if entry is None or cd.is_cooled(cid, wire_model(entry)):
            continue
        return _routed_bundle(ch, entry)

    for ch in candidates:
        cid = str(ch["id"])
        if cd.is_cooled(cid, ""):
            continue
        ch_models = ch["models"]
        if ch_models:
            entry = next((e for e in ch_models if e["enabled"]), ch_models[0])
        else:
            entry = {
                "model": want,
                "redirect_model": "",
                "enabled": True,
                "max_concurrency": None,
                "reasoning_effort": "",
            }
        if not local_model_name(entry) and not want:
            continue
        if cd.is_cooled(cid, wire_model(entry)):
            continue
        return _routed_bundle(ch, entry)
    return None
