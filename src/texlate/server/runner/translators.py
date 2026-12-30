"""面向渠道路由的翻译器解析、用量计量与客户端连接池生命周期管理。"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import opt_switch, translator_mode
from texlate.core.contracts import DEFAULT_AUTO_GLOSSARY
from texlate.llm.channels import (
    ChannelRecord,
    ChannelStore,
    ModelEntry,
    cooldowns,
    credential_for,
    local_model_name,
    wire_model,
)
from texlate.llm.channels.validate import validate_model
from texlate.llm.gateway.client import (
    DEFAULT_MODEL,
    AuthError,
    BillingError,
    ChatClient,
    ChatError,
    EmptyContentError,
    EndpointNotFoundError,
    LengthTruncatedError,
    chain_usage_sink,
    normalize_base_url,
    provider_for_url,
)
from texlate.llm.mock import MockTranslator
from texlate.llm.protocol.adapters import adapter_for
from texlate.llm.translator import GatewayTranslator, call_translator
from texlate.pipeline.config import (
    auto_glossary_fn,
    drain_usage_meter,
    load_glossary,
    new_usage_meter,
    translator_clients,
)
from texlate.server.settings import SettingsStore, server_mode

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from texlate.llm.gateway.client import UsageRecord
    from texlate.llm.terms.glossary import Glossary
    from texlate.llm.translator import Translator
    from texlate.server.runner.state import RunContext, Secrets
    from texlate.server.store import Store

log = logging.getLogger(__name__)

FALLBACK_ARM_MAX: Final = 4


async def aclose_clients(clients: Iterable[ChatClient]) -> None:
    """安全关闭全部 ``ChatClient`` 的 HTTP 连接池。"""
    for c in clients:
        with contextlib.suppress(Exception):
            await c.aclose()


async def aclose_translator(tr: object | None) -> None:
    """关闭翻译器自身的 ``aclose()`` 钩子及暴露的全部 ``ChatClient`` 连接池。"""
    if tr is None:
        return
    clients = translator_clients(tr)
    aclose = getattr(tr, "aclose", None)
    if callable(aclose):
        with contextlib.suppress(Exception):
            await aclose()
    if clients:
        await aclose_clients(clients)


def _arm_label(tr: object) -> str:
    client = getattr(tr, "client", None)
    return f"{getattr(tr, 'model', '?')}@{getattr(client, 'base_url', '?')}"


def _arm_could_help(frm: object, to: object, e: ChatError) -> bool:
    """判定故障切换至备用路径是否有意义：载荷截断/空响应须交由语义层二分，不切换渠道。"""
    if isinstance(e, (LengthTruncatedError, EmptyContentError)):
        return False
    if e.retryable:
        return True
    if getattr(frm, "client", None) is getattr(to, "client", None):
        return False
    return isinstance(e, (AuthError, BillingError, EndpointNotFoundError))


class FallbackTranslator:
    """多路故障切换翻译器（主模型 → ``retry_model`` → 候选渠道回退路径）。"""

    def __init__(
        self,
        primary: GatewayTranslator,
        fallbacks: list[GatewayTranslator],
        *,
        on_switch: Callable[[GatewayTranslator, GatewayTranslator, ChatError], None]
        | None = None,
        on_error: Callable[[GatewayTranslator, ChatError], object] | None = None,
        on_served: Callable[[GatewayTranslator], None] | None = None,
    ) -> None:
        """配置主翻译路径与按优先级排列的回退路径列表。"""
        self._primary = primary
        self._fallbacks = list(fallbacks)
        self._on_switch = on_switch
        self._on_error = on_error
        self._on_served = on_served
        self.client = getattr(primary, "client", None)
        self.model = primary.model
        self.auto_glossary_fn = getattr(primary, "auto_glossary_fn", None)

    @property
    def clients(self) -> list[object]:
        """返回主路径与回退路径中去重后的底层客户端列表。"""
        out: list[object] = []
        for tr in (self._primary, *self._fallbacks):
            c = getattr(tr, "client", None)
            if c is not None and all(c is not seen for seen in out):
                out.append(c)
        return out

    async def aclose(self) -> None:
        """安全关闭主路径与全部回退路径持有的 ``ChatClient`` 连接池。"""
        await aclose_clients([c for c in self.clients if isinstance(c, ChatClient)])

    async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议参数面
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        """依次尝试主路径与回退路径，透传 ``prompt_cache_key`` 与 ``reasoning_effort``，在可重试或跨渠道错误时自动切换。"""
        arms = [self._primary, *self._fallbacks]
        for idx, tr in enumerate(arms):
            try:
                out = await call_translator(
                    tr,
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    prompt_cache_key=prompt_cache_key,
                    reasoning_effort=reasoning_effort,
                )
            except ChatError as e:
                if self._on_error is not None and not isinstance(
                    e, (LengthTruncatedError, EmptyContentError)
                ):
                    self._on_error(tr, e)
                nxt = arms[idx + 1] if idx + 1 < len(arms) else None
                if nxt is None or not _arm_could_help(tr, nxt, e):
                    raise
                log.warning(
                    "fallback: %s failed (%s) -> %s", _arm_label(tr), e, _arm_label(nxt)
                )
                if self._on_switch is not None:
                    self._on_switch(tr, nxt, e)
            else:
                if idx > 0 and self._on_served is not None:
                    self._on_served(tr)
                return out
        msg = "unreachable"
        raise ChatError(msg)  # pragma: no cover


def channel_of(
    data_dir: Path,
    secrets: Secrets,
    *,
    channels_store: ChannelStore | None = None,
) -> tuple[ChannelRecord | None, ModelEntry | None]:
    """从 v2 ``channels.json`` 解析 ``(ChannelRecord, ModelEntry)``。"""
    if secrets.pinned is not None:
        return secrets.pinned.channel, secrets.pinned.entry
    cstore = channels_store or ChannelStore(data_dir)
    if not cstore.path.is_file():
        return None, None
    channels = cstore.load().channels
    cid = str(secrets.channel_id or "")
    ch = next((c for c in channels if c.id == cid), None) if cid else None
    if ch is None:
        url = normalize_base_url(secrets.base_url)
        ch = next(
            (c for c in channels if normalize_base_url(c.base_url) == url),
            None,
        )
    if ch is None:
        return None, None
    model = str(secrets.model or "")
    entry = next((e for e in ch.models if wire_model(e) == model), None) or next(
        (e for e in ch.models if local_model_name(e) == model), None
    )
    return ch, entry


def _scope_limits(
    ch: ChannelRecord | None,
    entry: ModelEntry | None,
    wire: str,
    gcap: int,
) -> tuple[tuple[str, int | None], ...]:
    scopes: list[tuple[str, int | None]] = []
    if gcap > 0:
        scopes.append(("global", gcap))
    if ch is not None:
        if ch.max_concurrency:
            scopes.append((f"ch:{ch.id}", ch.max_concurrency))
        if entry is not None and entry.max_concurrency:
            scopes.append((f"ch:{ch.id}:{wire}", entry.max_concurrency))
    return tuple(scopes)


def _channel_arms(  # noqa: C901, PLR0913 -- 渠道回退优先级遍历
    data_dir: Path,
    secrets: Secrets,
    client: ChatClient,
    exclude: set[str],
    gcap: int,
    *,
    channels_store: ChannelStore | None = None,
    usage_sink: Callable[[UsageRecord], None] | None = None,
) -> list[GatewayTranslator]:
    if secrets.source == "header" or server_mode() != "local":
        return []
    cstore = channels_store or ChannelStore(data_dir)
    if not cstore.path.is_file():
        return []
    channels = sorted(
        (c for c in cstore.load().channels if c.enabled),
        key=lambda c: -c.priority,
    )
    active_id = str(secrets.channel_id or "")
    active_url = normalize_base_url(secrets.base_url)

    def _is_active(ch: ChannelRecord) -> bool:
        if active_id:
            return ch.id == active_id
        return normalize_base_url(ch.base_url) == active_url

    arms: list[GatewayTranslator] = []
    for ch in channels:
        if not _is_active(ch) or cooldowns.is_cooled(ch.id, ""):
            continue
        for entry in ch.models:
            if not entry.enabled:
                continue
            wire = wire_model(entry)
            if (
                not adapter_for(wire).supports_system
                or wire in exclude
                or cooldowns.is_cooled(ch.id, wire)
            ):
                continue
            exclude.add(wire)
            arms.append(
                GatewayTranslator(
                    client,
                    wire,
                    channel_id=ch.id,
                    limits=_scope_limits(ch, entry, wire, gcap),
                    reasoning_effort=entry.reasoning_effort,
                )
            )
    for ch in channels:
        if _is_active(ch) or cooldowns.is_cooled(ch.id, ""):
            continue
        entry = next((e for e in ch.models if e.enabled), None)
        if entry is None:
            continue
        wire = wire_model(entry)
        if not adapter_for(wire).supports_system or cooldowns.is_cooled(ch.id, wire):
            continue
        base_url = ch.base_url
        key, _src = credential_for(ch)
        if not key and provider_for_url(base_url) != "gateway":
            continue
        arm_client = ChatClient(
            base_url, key, dialect=ch.protocol or "auto", usage_sink=usage_sink
        )
        arms.append(
            GatewayTranslator(
                arm_client,
                wire,
                channel_id=ch.id,
                limits=_scope_limits(ch, entry, wire, gcap),
                reasoning_effort=entry.reasoning_effort,
            )
        )
    return arms


def _check_model_route(
    secrets: Secrets, ch: ChannelRecord | None, entry: ModelEntry | None
) -> None:
    # 队列恢复和历史重译会重新解析当前渠道。模型与所选渠道不匹配时，
    # 避免把本地任务原文交给新选中的云端，或把云端协议交给单段翻译器。
    if (
        secrets.channel_id
        and entry is None
        and (
            not adapter_for(secrets.model).supports_system
            or (
                ch is not None
                and any(
                    not adapter_for(wire_model(e)).supports_system for e in ch.models
                )
            )
        )
    ):
        msg = "模型与当前渠道不匹配，请切换回原翻译渠道后重试"
        raise AuthError(msg)


def resolve_translator(  # noqa: C901, PLR0913, PLR0915 -- 翻译器解析策略
    *,
    data_dir: Path,
    run_ctx: RunContext,
    options: Mapping[str, Any],
    settings_store: SettingsStore | None = None,
    channels_store: ChannelStore | None = None,
    translator_factory: Callable[[RunContext], Translator] | None = None,
    sink: Callable[[UsageRecord], None] | None = None,
    retry: bool = True,
    on_warning: Callable[[str, str], None] | None = None,
    on_served: Callable[[str], None] | None = None,
) -> Translator:
    """按优先级解析翻译器：注入工厂 → 模拟环境 → 渠道网关 → 缺 key 抛 ``AuthError``。"""
    if translator_factory is not None:
        tr = translator_factory(run_ctx)
        if sink is not None:
            attach_usage_sinks(tr, sink)
        return tr
    force = translator_mode()
    if force == "mock":
        return MockTranslator()
    secrets = run_ctx.secrets
    if force != "gateway" and not secrets.api_key:
        if on_warning is not None:
            on_warning(
                "mock_translator", "未配置 API key——翻译中止（请配置 key 后重试）"
            )
        msg = "未配置 API key——请在设置页或 X-Texlate-Key 头提供"
        raise AuthError(msg)

    model = secrets.model or DEFAULT_MODEL
    if secrets.pinned is not None or not adapter_for(model).allow_fallback:
        retry = False
    retry_model = ""
    if retry:
        rm = str(options.get("retry_model") or "").strip()
        if rm and rm != model and adapter_for(rm).supports_system:
            try:
                retry_model = validate_model(rm)
            except ValueError:
                if on_warning is not None:
                    on_warning("retry_model", f"options.retry_model {rm!r} 非法，忽略")
    ch, ch_entry = channel_of(data_dir, secrets, channels_store=channels_store)
    _check_model_route(secrets, ch, ch_entry)
    cid = ch.id if ch is not None else ""
    sstore = settings_store or SettingsStore(data_dir)
    gcap = int(sstore.load().get("concurrency") or 0)
    limits = _scope_limits(ch, ch_entry, model, gcap)
    effort = ch_entry.reasoning_effort if ch_entry is not None else ""

    client = ChatClient(
        secrets.base_url,
        secrets.api_key,
        dialect=secrets.dialect,
        usage_sink=sink,
    )
    ag_fn = (
        auto_glossary_fn(
            client,
            model,
            run_ctx.memo,
            "autogloss_terms",
            reasoning_effort=effort,
        )
        if adapter_for(model).supports_system
        and opt_switch(options, "auto_glossary", lambda: DEFAULT_AUTO_GLOSSARY)
        else None
    )
    primary = GatewayTranslator(
        client,
        model,
        channel_id=cid,
        limits=limits,
        reasoning_effort=effort,
        auto_glossary_fn=ag_fn,
    )
    arms: list[GatewayTranslator] = []
    if retry:
        if retry_model:
            rentry = (
                next((e for e in ch.models if wire_model(e) == retry_model), None)
                if ch is not None
                else None
            )
            arms.append(
                GatewayTranslator(
                    client,
                    retry_model,
                    channel_id=cid,
                    limits=_scope_limits(ch, rentry, retry_model, gcap),
                    reasoning_effort=rentry.reasoning_effort
                    if rentry is not None
                    else "",
                )
            )
        arms.extend(
            _channel_arms(
                data_dir,
                secrets,
                client,
                exclude={model, retry_model},
                gcap=gcap,
                channels_store=channels_store,
                usage_sink=sink,
            )
        )

    seen_switches: set[str] = set()

    def _on_switch(frm: GatewayTranslator, to: GatewayTranslator, e: ChatError) -> None:
        to_url = str(getattr(getattr(to, "client", None), "base_url", "") or "")
        if to_url in seen_switches:
            return
        seen_switches.add(to_url)
        frm_url = str(getattr(getattr(frm, "client", None), "base_url", "") or "")
        if on_warning is not None:
            on_warning(
                "channel_fallback",
                f"翻译回退：{frm.model}@{frm_url} 失败"
                f"({type(e).__name__} status={e.status})→ {to.model}@{to_url}",
            )

    def _on_served(arm: GatewayTranslator) -> None:
        if on_served is not None:
            on_served(_arm_label(arm))

    return FallbackTranslator(
        primary,
        arms[:FALLBACK_ARM_MAX],
        on_switch=_on_switch,
        on_error=lambda arm, e: cooldowns.mark_error(arm.channel_id, arm.model, e),
        on_served=_on_served,
    )


def load_task_glossary(
    base_dir: Path,
    cfg: Mapping[str, Any],
    options: Mapping[str, Any],
    *,
    on_warning: Callable[[str, str], None] | None = None,
) -> Glossary | None:
    """通过统一的 ``pipeline.config.load_glossary`` 加载任务术语表。"""
    gpath = str(cfg.get("glossary") or options.get("glossary") or "")
    gdir = str(cfg.get("glossary_dir") or "")
    raw_cats = options.get("arxiv_categories")
    cats = (
        [c for c in raw_cats if isinstance(c, str)]
        if isinstance(raw_cats, list)
        else []
    )
    return load_glossary(
        base_dir,
        gpath=gpath,
        gdir=gdir,
        categories=cats,
        on_warning=on_warning,
    )


def attach_usage_sinks(translator: object, sink: Callable[[UsageRecord], None]) -> None:
    """将 ``sink`` 幂等链入翻译器关联 ``ChatClient`` 的现有 ``usage_sink``（避免覆盖或双计）。"""
    for c in translator_clients(translator):
        c.usage_sink = chain_usage_sink(c.usage_sink, sink)


def record_usage_delta(
    store: Store,
    task_id: str,
    row: Mapping[str, Any],
    usage: dict[str, Any],
) -> dict[str, Any]:
    """清零并落库阶段用量增量（同事务自动同步 ``tasks.tokens``），返回本次增量快照。"""
    snap = drain_usage_meter(usage)
    if int(snap.get("calls", 0) or 0) > 0:
        store.usage.record_usage(task_id, model=str(row["model"]), **snap)
    return snap


def live_token_breakdown(
    usage: Mapping[str, Any],
    *,
    prior_prompt: int = 0,
    prior_completion: int = 0,
    prior_cached: int = 0,
) -> tuple[int, int, int, int]:
    """返回 ``(cur_real, live_prompt, live_completion, live_cached)``。"""
    cur_prompt = int(usage.get("prompt_tokens", 0) or 0)
    cur_completion = int(usage.get("completion_tokens", 0) or 0)
    cur_cached = int(usage.get("cached_tokens", 0) or 0)
    return (
        cur_prompt + cur_completion,
        prior_prompt + cur_prompt,
        prior_completion + cur_completion,
        prior_cached + cur_cached,
    )


__all__ = [
    "FALLBACK_ARM_MAX",
    "FallbackTranslator",
    "aclose_clients",
    "aclose_translator",
    "attach_usage_sinks",
    "channel_of",
    "drain_usage_meter",
    "live_token_breakdown",
    "load_task_glossary",
    "new_usage_meter",
    "record_usage_delta",
    "resolve_translator",
    "translator_clients",
]
