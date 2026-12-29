"""渠道路由选择、三级凭据解析与进程内两级冷却熔断器。

冷却状态为进程内单例（``cooldowns``），按 ``(channel_id, wire_model)`` 与
``channel_id`` 两级记录到期时间戳；路由选择时自动跳过处于冷却期的候选。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.channels.schema import (
    ChannelRecord,
    ModelEntry,
    RouteConfig,
    local_model_name,
    wire_model,
)
from texlate.core.config import env_raw
from texlate.xlat.client import (
    AuthError,
    BillingError,
    ChatError,
    ContentFilterError,
    EmptyContentError,
    EndpointNotFoundError,
    LengthTruncatedError,
    RetryableHTTPError,
    env_key_for_url,
)
from texlate.xlat.hymt import is_hymt

if TYPE_CHECKING:
    from collections.abc import Sequence

#: 冷却时长分级（秒）：凭据错误长冷却、模型不可用长冷却、可重试故障短冷却。
_COOLDOWN_AUTH_S: Final = 300.0
_COOLDOWN_MODEL_S: Final = 600.0
_COOLDOWN_RETRYABLE_S: Final = 60.0


@dataclass(frozen=True, slots=True)
class RoutedChannel:
    """路由决议结果：选中的渠道记录、模型条目、已解析凭据与线上模型名。"""

    channel: ChannelRecord
    entry: ModelEntry
    api_key: str
    key_source: str
    wire_model: str


class Cooldowns:
    """``(channel_id, wire_model)`` 与 ``channel_id`` 两级进程内冷却表。

    线程安全，写入时自动清理过期条目以避免内存无限增长。
    """

    def __init__(self) -> None:
        """初始化空冷却表与互斥锁。"""
        self._until: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    def mark(self, channel_id: str, wire: str, ttl: float) -> None:
        """标记冷却：``wire=""`` 为渠道级冷却，非空为模型级冷却。"""
        if not channel_id or ttl <= 0:
            return
        self._sweep()
        with self._lock:
            self._until[(channel_id, wire)] = time.monotonic() + ttl

    def is_cooled(self, channel_id: str, wire: str) -> bool:
        """渠道级或指定模型级任一处于冷却期时返回 ``True``。"""
        now = time.monotonic()
        with self._lock:
            ch_until = self._until.get((channel_id, ""), 0.0)
            m_until = self._until.get((channel_id, wire), 0.0)
        return ch_until > now or m_until > now

    def clear(self) -> None:
        """清空全部冷却记录。"""
        with self._lock:
            self._until.clear()

    def cooled_channel_ids(self, channels: Sequence[ChannelRecord]) -> list[str]:
        """返回处于渠道级冷却中的渠道 id 列表（保持原有顺序）。"""
        return [c.id for c in channels if self.is_cooled(c.id, "")]

    def mark_error(self, channel_id: str, wire: str, e: ChatError) -> float:
        """按错误类型记录冷却并返回冷却时长（``0.0`` 表示不冷却）。

        - 渠道级（``wire=""``）：认证/计费错误（300s）或网络传输错误（60s）。
        - 不冷却：内容审核拒绝（``ContentFilterError``）、输出截断
          （``LengthTruncatedError``）与单次空响应（``EmptyContentError``），
          防止任意调用方因输入过大或推理截断误冷却健康模型。
        - 模型级：模型不存在（600s）、可重试错误（60s）或其他错误（600s）。
        """
        if not channel_id:
            return 0.0
        if isinstance(e, (AuthError, BillingError)):
            ttl, scope_wire = _COOLDOWN_AUTH_S, ""
        elif isinstance(e, RetryableHTTPError) and e.status < 0:
            ttl, scope_wire = _COOLDOWN_RETRYABLE_S, ""
        elif isinstance(
            e, (ContentFilterError, LengthTruncatedError, EmptyContentError)
        ):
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


#: 进程级冷却表单例，跨任务共享近期失败记录。
cooldowns = Cooldowns()


def credential_for(channel: ChannelRecord) -> tuple[str, str]:
    """按三级优先级解析渠道凭据：内联 key > 绑定环境变量 > 服务商默认环境变量。

    返回值 ``(api_key, source)`` 中 ``source`` 取值为
    ``channel`` / ``env:<NAME>`` / ``provider_env`` / ``none``。
    """
    if channel.api_key:
        return channel.api_key, "channel"
    if channel.key_env:
        key = env_raw(channel.key_env)
        if key:
            return key, f"env:{channel.key_env}"
    key = env_key_for_url(channel.base_url)
    if key:
        return key, "provider_env"
    return "", "none"


def _routed_bundle(ch: ChannelRecord, entry: ModelEntry) -> RoutedChannel:
    """组装 ``select_route`` 返回的强类型路由结果。"""
    key, src = credential_for(ch)
    return RoutedChannel(
        channel=ch.model_copy(deep=True),
        entry=entry.model_copy(deep=True),
        api_key=key,
        key_source=src,
        wire_model=wire_model(entry),
    )


def select_exact_route(
    channels: Sequence[ChannelRecord], channel_id: str, model: str
) -> RoutedChannel | None:
    """显式任务只接受指定渠道的启用线上模型，不按别名、优先级或冷却状态切换。"""
    for ch in channels:
        if ch.enabled and ch.id == channel_id and ch.id != "auto":
            for entry in ch.models:
                if entry.enabled and wire_model(entry) == model:
                    return _routed_bundle(ch, entry)
    return None


def select_route(  # noqa: C901 -- 固定渠道、显式模型匹配与回退三级清晰平铺
    channels: Sequence[ChannelRecord],
    route: RouteConfig,
    *,
    active_cooldowns: Cooldowns | None = None,
) -> RoutedChannel | None:
    """按优先级与冷却状态选择当前生效渠道与模型；无可用候选时返回 ``None``。

    选择规则：
    1. 仅考虑已启用的渠道；若 ``route.channel_id != "auto"`` 则仅允许该渠道。
       本机 Agent 需指定渠道；指定模型不可用时，不切换到其它 CLI。
    2. 按 ``priority`` 降序遍历（同优先级保持原有顺序）。
    3. 第一轮：若 ``route.model`` 非空，优先命中配置了该本地名或线上名的启用模型。
    4. 第二轮：回退到最高优先级未冷却渠道的首个启用模型（全部停用则取首条；
       若渠道未配置模型列表且 ``route.model`` 非空，则按裸模型名直发）。
    5. 处于渠道级或模型级冷却中的候选均跳过。
    """
    cd = active_cooldowns if active_cooldowns is not None else cooldowns
    candidates = [
        c
        for c in channels
        if c.enabled
        and (
            c.preset != "local-agent"
            if route.channel_id == "auto"
            else c.id == route.channel_id
        )
    ]
    candidates.sort(key=lambda c: -c.priority)
    want = route.model

    for ch in candidates:
        if cd.is_cooled(ch.id, ""):
            continue
        entry = next(
            (
                e
                for e in ch.models
                if e.enabled
                and want
                and (local_model_name(e) == want or wire_model(e) == want)
            ),
            None,
        )
        if entry is None or cd.is_cooled(ch.id, wire_model(entry)):
            continue
        return _routed_bundle(ch, entry)

    # 指定本地模型后，即使渠道冷却也不把它的请求改发其他模型。
    if is_hymt(want):
        return None

    for ch in candidates:
        if cd.is_cooled(ch.id, ""):
            continue
        if ch.preset == "local-agent" and (
            want or not any(e.enabled for e in ch.models)
        ):
            continue
        if ch.models:
            entry = next((e for e in ch.models if e.enabled), ch.models[0])
        elif want:
            entry = ModelEntry(model=want)
        else:
            continue
        if cd.is_cooled(ch.id, wire_model(entry)):
            continue
        return _routed_bundle(ch, entry)
    return None
