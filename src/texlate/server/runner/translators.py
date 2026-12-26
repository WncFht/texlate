"""面向渠道路由的翻译器解析、用量计量与客户端连接池生命周期管理。"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any, Final

from texlate.channels import (
    ChannelRecord,
    ChannelStore,
    ModelEntry,
    cooldowns,
    credential_for,
    local_model_name,
    wire_model,
)
from texlate.channels.validate import validate_model
from texlate.core.config import opt_switch, translator_mode
from texlate.pipeline.config import auto_glossary_fn, load_glossary
from texlate.server._ttlcache import LoopClientPool
from texlate.server.settings import SettingsStore, server_mode
from texlate.xlat.client import (
    DEFAULT_MODEL,
    AuthError,
    BillingError,
    ChatClient,
    ChatError,
    EndpointNotFoundError,
    normalize_base_url,
    provider_for_url,
)
from texlate.xlat.pipeline import GatewayTranslator, MockTranslator

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping
    from pathlib import Path

    from texlate.server.runner.state import RunContext, Secrets
    from texlate.xlat.client import UsageRecord
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)

FALLBACK_ARM_MAX: Final = 4


def new_usage_meter() -> tuple[dict[str, Any], Callable[[UsageRecord], None]]:
    """创建用量累计字典及对应的 ``ChatClient.usage_sink`` 回调。

    ``UsageRecord`` 是 ``TypedDict``（运行时为 ``dict``），按键名直接累加字段。
    """
    meter: dict[str, Any] = {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
        "latency_s": 0.0,
    }

    def sink(rec: UsageRecord) -> None:
        meter["calls"] += 1
        meter["prompt_tokens"] += int(rec["prompt_tokens"])
        meter["completion_tokens"] += int(rec["completion_tokens"])
        meter["cached_tokens"] += int(rec.get("cached_tokens", 0) or 0)
        meter["latency_s"] += float(rec["latency_s"])

    return meter, sink


def merge_usage_meters(dst: dict[str, Any], src: Mapping[str, Any] | None) -> None:
    """将 ``src`` 中的用量计数就地累加到 ``dst``。"""
    if not src:
        return
    dst["calls"] += int(src.get("calls", 0) or 0)
    dst["prompt_tokens"] += int(src.get("prompt_tokens", 0) or 0)
    dst["completion_tokens"] += int(src.get("completion_tokens", 0) or 0)
    dst["cached_tokens"] += int(src.get("cached_tokens", 0) or 0)
    dst["latency_s"] += float(src.get("latency_s", 0.0) or 0.0)


def translator_clients(tr: object) -> list[ChatClient]:
    """收集翻译器或其包装对象下持有的全部 ``ChatClient`` 实例。"""
    raw = getattr(tr, "clients", None)
    if raw is not None:
        return [c for c in raw if isinstance(c, ChatClient)]
    single = getattr(tr, "client", None)
    return [single] if isinstance(single, ChatClient) else []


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

    @property
    def clients(self) -> list[object]:
        """返回主路径与回退路径中去重后的底层客户端列表。"""
        out: list[object] = []
        for tr in (self._primary, *self._fallbacks):
            c = getattr(tr, "client", None)
            if c is not None and all(c is not seen for seen in out):
                out.append(c)
        return out

    async def translate(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
    ) -> str:
        """依次尝试主路径与回退路径，在可重试或跨渠道错误时自动切换。"""
        arms = [self._primary, *self._fallbacks]
        for idx, tr in enumerate(arms):
            try:
                out = await tr.translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                )
            except ChatError as e:
                if self._on_error is not None:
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


class PerCallTranslator:
    """按事件循环隔离 ``ChatClient`` 连接池的翻译器（供 ``LlmFixer`` 与文档异步翻译使用）。"""

    def __init__(  # noqa: PLR0913
        self,
        base_url: str,
        api_key: str,
        model: str,
        sink: Callable[[UsageRecord], None],
        *,
        retry_model: str = "",
        dialect: str = "auto",
        channel_id: str = "",
        limits: tuple[tuple[str, int | None], ...] = (),
        reasoning_effort: str = "",
        auto_glossary_fn: Callable[[list[str]], Awaitable[dict[str, str]]]
        | None = None,
    ) -> None:
        """配置事件循环级连接池翻译器参数。"""
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self.model = model
        self._retry_model = retry_model
        self._dialect = dialect
        self._channel_id = channel_id
        self._limits = limits
        self._reasoning_effort = reasoning_effort
        self.auto_glossary_fn = auto_glossary_fn
        self._sink = sink
        self._pool: LoopClientPool[ChatClient] = LoopClientPool(
            self._make_client, label="per-call"
        )

    @property
    def clients(self) -> list[ChatClient]:
        """返回当前存活的事件循环级 ``ChatClient`` 列表。"""
        return self._pool.live()

    def _make_client(self) -> ChatClient:
        return ChatClient(
            self._base_url,
            self._api_key,
            usage_sink=self._sink,
            dialect=self._dialect,
        )

    async def aclose(self) -> None:
        """关闭绑定到当前事件循环的客户端。"""
        await self._pool.aclose_current()

    async def translate(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
    ) -> str:
        """通过事件循环级客户端执行翻译，可重试失败时回退至 ``retry_model``。"""
        client = self._pool.get()
        primary = GatewayTranslator(
            client,
            self._model,
            channel_id=self._channel_id,
            limits=self._limits,
            reasoning_effort=self._reasoning_effort,
            auto_glossary_fn=self.auto_glossary_fn,
        )
        try:
            return await primary.translate(
                system=system,
                user=user,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
        except ChatError as e:
            if not self._retry_model or not e.retryable:
                raise
            log.warning(
                "retry_model: primary %s failed (%s) -> %s",
                self._model,
                e,
                self._retry_model,
            )
        return await GatewayTranslator(
            client,
            self._retry_model,
            channel_id=self._channel_id,
            limits=self._limits,
            reasoning_effort=self._reasoning_effort,
        ).translate(
            system=system,
            user=user,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )


def channel_of(
    data_dir: Path,
    secrets: Secrets,
    *,
    channels_store: ChannelStore | None = None,
) -> tuple[ChannelRecord | None, ModelEntry | None]:
    """从 v2 ``channels.json`` 解析 ``(ChannelRecord, ModelEntry)``。"""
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
            if wire in exclude or cooldowns.is_cooled(ch.id, wire):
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
        if cooldowns.is_cooled(ch.id, wire):
            continue
        base_url = ch.base_url
        key, _src = credential_for(ch)
        if not key and provider_for_url(base_url) != "gateway":
            continue
        arm_client = ChatClient(base_url, key, dialect=ch.protocol or "auto")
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


def ephemeral_auto_glossary_fn(
    run_ctx: RunContext,
    options: Mapping[str, Any],
    *,
    sink: Callable[[UsageRecord], None],
    model: str,
    reasoning_effort: str = "",
) -> Callable[[list[str]], Awaitable[dict[str, str]]] | None:
    """为 ``PerCallTranslator`` 构造按需创建临时客户端的自动术语抽取回调。"""
    if not opt_switch(options, "auto_glossary", lambda: False):
        return None
    base_url = run_ctx.secrets.base_url
    api_key = run_ctx.secrets.api_key
    dialect = run_ctx.secrets.dialect
    memo = run_ctx.memo

    async def _fn(texts: list[str]) -> dict[str, str]:
        from texlate.xlat.autogloss import extract_terms  # noqa: PLC0415

        if "autogloss_terms" not in memo:
            async with ChatClient(
                base_url,
                api_key,
                usage_sink=sink,
                dialect=dialect,
            ) as tmp_client:
                memo["autogloss_terms"] = await extract_terms(
                    texts,
                    tmp_client,
                    model=model,
                    reasoning_effort=reasoning_effort,
                )
        return memo["autogloss_terms"]

    return _fn


def resolve_translator(  # noqa: C901, PLR0913 -- 翻译器解析策略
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
        return translator_factory(run_ctx)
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
    retry_model = ""
    if retry:
        rm = str(options.get("retry_model") or "").strip()
        if rm and rm != model:
            try:
                retry_model = validate_model(rm)
            except ValueError:
                if on_warning is not None:
                    on_warning("retry_model", f"options.retry_model {rm!r} 非法，忽略")
    ch, ch_entry = channel_of(data_dir, secrets, channels_store=channels_store)
    cid = ch.id if ch is not None else ""
    sstore = settings_store or SettingsStore(data_dir)
    gcap = int(sstore.load().get("concurrency") or 0)
    limits = _scope_limits(ch, ch_entry, model, gcap)
    effort = ch_entry.reasoning_effort if ch_entry is not None else ""

    if sink is not None:
        return PerCallTranslator(
            secrets.base_url,
            secrets.api_key,
            model,
            sink,
            retry_model=retry_model,
            dialect=secrets.dialect,
            channel_id=cid,
            limits=limits,
            reasoning_effort=effort,
            auto_glossary_fn=ephemeral_auto_glossary_fn(
                run_ctx,
                options,
                sink=sink,
                model=model,
                reasoning_effort=effort,
            ),
        )

    client = ChatClient(secrets.base_url, secrets.api_key, dialect=secrets.dialect)
    primary = GatewayTranslator(
        client,
        model,
        channel_id=cid,
        limits=limits,
        reasoning_effort=effort,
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
                f"（{type(e).__name__} status={e.status}）→ {to.model}@{to_url}",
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


def make_auto_glossary_fn(
    options: Mapping[str, Any],
    clients: list[ChatClient],
    model: str,
    memo: dict[str, Any],
    reasoning_effort: str = "",
) -> Callable[[list[str]], Awaitable[dict[str, str]]] | None:
    """当选项启用 ``auto_glossary`` 且存在可用 ``ChatClient`` 时装配自动术语抽取回调。"""
    if not opt_switch(options, "auto_glossary", lambda: False) or not clients:
        return None
    return auto_glossary_fn(
        clients[0], model, memo, "autogloss_terms", reasoning_effort=reasoning_effort
    )


__all__ = [
    "FALLBACK_ARM_MAX",
    "FallbackTranslator",
    "PerCallTranslator",
    "aclose_clients",
    "aclose_translator",
    "channel_of",
    "ephemeral_auto_glossary_fn",
    "load_task_glossary",
    "make_auto_glossary_fn",
    "merge_usage_meters",
    "new_usage_meter",
    "resolve_translator",
    "translator_clients",
]
