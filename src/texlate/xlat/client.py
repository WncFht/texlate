"""LLM 客户端：OpenAI/Anthropic/Responses 三方言、免费模型发现与错误分类。

- 默认后端 ``http://127.0.0.1:3033``（本地 OpenAI 兼容网关），运行时按
  ``/panel/api/models`` ∩ ``/v1/models`` 动态筛选并探活免费模型；
- reasoning 模型（swe-2-*/deepseek/kimi-k3/inkling）的 ``reasoning_content``
  与 ``content`` 分字段返回且共同计入 ``max_tokens``；
- ``dialect`` 支持 ``auto|openai|anthropic|responses``，``auto`` 按主机名推导；
- 支持可选流式回退（``stream_fallback`` / ``TEXLATE_STREAM_FALLBACK``，默认关闭）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal, Self, TypedDict
from urllib.parse import urlsplit

import httpx

from texlate.core.config import (
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_DIALECT,
    ENV_GATEWAY_KEY,
    ENV_MODEL,
    ENV_STREAM_FALLBACK,
    env_flag,
    env_raw,
)
from texlate.xlat._dialects import (
    REASONING_EFFORTS,
    REASONING_MIN_MAX_TOKENS,
    ChatOptions,
    ChatResult,
    Usage,
    apply_reasoning_policy,
    build_request,
    dialect_headers,
    parse_response,
)
from texlate.xlat._discovery import (
    DEFAULT_MODEL_PREFERENCE,
    FALLBACK_MAX_CANDIDATES,
    LOOPBACK_HOSTS,
    TAILNET_V4,
    FreeModel,
    discover_free_models,
    get_json,
    is_free_gateway_url,
    list_models,
    normalize_base_url,
    panel_models,
    probe_model,
    rank_models,
)
from texlate.xlat._errors import (
    _TRANSPORT_ERRORS,
    HTTP_BAD_REQUEST,
    HTTP_OK,
    AuthError,
    BillingError,
    ChatError,
    ClientRejectedError,
    ContentFilterError,
    EmptyContentError,
    EndpointNotFoundError,
    LengthTruncatedError,
    MalformedResponseError,
    RetryableHTTPError,
    XlatError,
    _model_switchable,
    _stream_rescuable,
    _transport_error,
    classify_status,
    redact,
)
from texlate.xlat.stream import StreamEvent, _sse_line_events, _stream_rescue

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

__all__ = [
    "API_DIALECTS",
    "CURRENT_USAGE_STAGE",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT",
    "LOOPBACK_HOSTS",
    "PROVIDER_KEY_ENV",
    "REASONING_EFFORTS",
    "REASONING_MIN_MAX_TOKENS",
    "TAILNET_V4",
    "AuthError",
    "BillingError",
    "ChatClient",
    "ChatError",
    "ChatOptions",
    "ChatResult",
    "ClientRejectedError",
    "ContentFilterError",
    "EmptyContentError",
    "EndpointNotFoundError",
    "FreeModel",
    "LengthTruncatedError",
    "MalformedResponseError",
    "RetryableHTTPError",
    "StreamEvent",
    "Usage",
    "UsageOutcome",
    "UsageRecord",
    "XlatError",
    "apply_reasoning_policy",
    "dialect_for_url",
    "dialect_headers",
    "env_credentials",
    "env_key_for_url",
    "normalize_base_url",
    "provider_for_url",
    "reset_capability_cache",
    "usage_stage",
]

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 常量

#: read=300 给 bg 类请求的闸内排队留余量——网关 fg/bg 分级下 bg 可排队
#: ~120s 才开始出首字节，read 覆盖 TTFB（每次 read 间隔计时，非全程预算）
DEFAULT_TIMEOUT = httpx.Timeout(180.0, connect=10.0, read=300.0)

#: 网关默认端点/模型——server.settings 与 fixloop.llm_hook 的兜底共同
#: 引这里，防两处字面量漂移（settings 侧是 UX 缺省，hook 侧是 env 兜底，
#: 指向同一网关事实）。默认本地网关；任意 OpenAI 兼容端点可经
#: TEXLATE_BASE_URL / server Settings 页覆盖
DEFAULT_BASE_URL = "http://127.0.0.1:3033"
DEFAULT_MODEL = DEFAULT_MODEL_PREFERENCE[0]

#: ``chat`` 流式回退路径开关 env（``ChatClient(stream_fallback=)`` 显式值优先）。
#: 默认关：失败路径请求数钉在回退路径合同内（半死网关不放大）；网关非流式
#: 路由退化（2026-09-19 非流式全模型 502、stream 独活形态）时操作员一键开——
#: 名本体注册在 ``core.config``，同名回引


# ---------------------------------------------------------------- provider 识别（host→provider，照 texglot providers.py）


_EXACT_HOST_PROVIDER: dict[str, str] = {
    "api.anthropic.com": "anthropic",
    "api.deepseek.com": "deepseek",
    "api.openai.com": "openai",
    "openrouter.ai": "openrouter",
    "dashscope.aliyuncs.com": "qwen",
    "dashscope-intl.aliyuncs.com": "qwen",
    "dashscope-us.aliyuncs.com": "qwen",
}


def provider_for_url(base_url: str) -> str:
    """Hostname → provider id。原则：按可信 API host 识别，绝不看模型名。"""
    try:
        host = (urlsplit(base_url).hostname or "").lower()
    except ValueError:
        host = ""  # 畸形 URL 按未知 host 处理（落空到 "custom"），请求期 InvalidURL→ChatError 再报
    if host in LOOPBACK_HOSTS:
        return "gateway"
    if exact := _EXACT_HOST_PROVIDER.get(host):
        return exact
    if host.endswith(".openrouter.ai"):
        return "openrouter"
    if re.fullmatch(
        r"[a-z0-9-]+\.(?:cn-beijing|ap-southeast-1|ap-northeast-1"
        r"|eu-central-1|cn-hongkong)\.maas\.aliyuncs\.com",
        host,
    ):
        return "qwen"
    if host.endswith(".openai.azure.com"):
        return "openai"
    return "custom"


#: provider → 环境变量名（BYOK 读 key 的约定，docs/spec/translate.md）
PROVIDER_KEY_ENV: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "gateway": ENV_GATEWAY_KEY,
    "custom": ENV_API_KEY,
}


def env_key_for_url(base_url: str) -> str:
    """``TEXLATE_API_KEY`` 直读，空则按 ``PROVIDER_KEY_ENV[provider_for_url(base_url)]`` 兜底专名 env。

    provider 键兜底单源——server ``env_key_for`` 与 fixloop ``_env_key_for``
    曾各带一份同逻辑副本（``llm_hook`` 注记「正式单源待提升 ``xlat.client``」）。
    调用方须传**已决议**端点（默认网关也算）才够得着
    ``TEXLATE_GATEWAY_KEY``/``DASHSCOPE_API_KEY`` 等专名 env。
    """
    api_key = env_raw(ENV_API_KEY)
    if api_key:
        return api_key
    env_name = PROVIDER_KEY_ENV.get(provider_for_url(base_url), ENV_API_KEY)
    return env_raw(env_name)


def env_credentials() -> tuple[str, str, str, str]:
    """``TEXLATE_*`` 凭证四件套统一读法 → ``(base_url, api_key, model, dialect)``。

    ``api_key`` 走 ``env_key_for_url``（``TEXLATE_API_KEY`` 优先 + provider
    专名 env 兜底）；provider 按 ``base_url or DEFAULT_BASE_URL`` 决议——
    env 未配端点时默认网关的 ``TEXLATE_GATEWAY_KEY`` 也读得到。
    model/dialect 原样透传——校验归各调用面边界（``validate_*``）。
    """
    base_url = env_raw(ENV_BASE_URL)
    return (
        base_url,
        env_key_for_url(base_url or DEFAULT_BASE_URL),
        env_raw(ENV_MODEL),
        env_raw(ENV_DIALECT),
    )


#: provider → 请求方言（"openai" = /v1/chat/completions；"anthropic" = /v1/messages）
_PROVIDER_DIALECT: dict[str, str] = {
    "anthropic": "anthropic",
}
#: 显式方言值（settings/header/env/ctor 白名单；"auto" = 按 host 推导）
_DIALECT_VALUES = frozenset({"openai", "anthropic", "responses"})
#: settings 写径枚举——含 ``auto`` 缺省值；``ChatClient(dialect=)`` 同款
API_DIALECTS = frozenset({"auto"} | _DIALECT_VALUES)


def _dialect_for(provider: str, dialect: str | None) -> str:
    """生效方言：``auto``/空 → provider 映射；显式值校验原样，非法 ValueError。"""
    if dialect in (None, "", "auto"):
        return _PROVIDER_DIALECT.get(provider, "openai")
    if dialect in _DIALECT_VALUES:
        return dialect
    msg = f"unknown dialect {dialect!r}（expect {sorted(API_DIALECTS)}）"
    raise ValueError(msg)


def dialect_for_url(base_url: str, dialect: str | None = None) -> str:
    """按 base_url + 配置值推生效方言——``ChatClient`` 外的展示面（doctor 等）共用。"""
    return _dialect_for(provider_for_url(base_url), dialect)


#: 单次 HTTP 200 记账终态词表
UsageOutcome = Literal["ok", "truncated", "empty", "filtered"]

#: HTTP 200 终态违约异常 → 记账 outcome 映射
_ERROR_USAGE_OUTCOMES: tuple[tuple[type[ChatError], UsageOutcome], ...] = (
    (LengthTruncatedError, "truncated"),
    (EmptyContentError, "empty"),
    (ContentFilterError, "filtered"),
)

#: 当前调用所属阶段上下文变量（默认 ``translate``），各调用面经 ``usage_stage`` 打标
CURRENT_USAGE_STAGE: ContextVar[str] = ContextVar(
    "texlate_usage_stage", default="translate"
)


@contextmanager
def usage_stage(stage: str) -> Iterator[None]:
    """在上下文内标记 LLM 用量记账阶段（autogloss/env_judge/translate/retry/resid/logfix/llmfix/retranslate）。"""
    token = CURRENT_USAGE_STAGE.set(stage)
    try:
        yield
    finally:
        CURRENT_USAGE_STAGE.reset(token)


class UsageRecord(TypedDict):
    """``usage_sink`` 回调载荷——每次 HTTP 200 往返（含截断/空返回/过滤）的记账单元。"""

    model: str
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cache_write_tokens: int
    reasoning_tokens: int
    latency_s: float
    stage: str
    outcome: UsageOutcome


_CONTEXT_LIMIT_MARKERS: tuple[str, ...] = (
    "context_length_exceeded",
    "maximum context length",
    "context window",
    "exceeds the limit",
    "too many tokens",
)
_PARAM_REJECT_MARKERS: tuple[str, ...] = (
    "unknown",
    "unsupported",
    "unrecognized",
    "invalid",
    "unexpected",
    "not allowed",
    "not supported",
    "extra_forbidden",
    "additional properties",
)


_PARAM_NAME_UNSUPPORTED_MARKERS: tuple[str, ...] = (
    "unsupported parameter",
    "unknown parameter",
    "unrecognized request argument",
    "extra_forbidden",
    "additional properties",
    "unexpected keyword",
    "unknown field",
    "unrecognized field",
)
_VALUE_REJECT_MARKERS: tuple[str, ...] = (
    "invalid value",
    "supported values",
    "must be one of",
    "not a valid",
    "valid values",
    "allowed values",
    "not one of",
    "expected one of",
)
#: ``reasoning_effort`` 低档值拒绝时的渐进退让阶梯（避免直接剥离回落至默认 medium 思考）
_EFFORT_STEP_DOWN: dict[str, str] = {
    "none": "minimal",
    "minimal": "low",
    "low": "",
}
_EFFORT_RANK: dict[str, int] = {"none": 0, "minimal": 1, "low": 2}

#: 进程级能力降级缓存 TTL（30 分钟）与容量上限
_CAP_CACHE_TTL_S = 1800.0
_CAP_CACHE_MAX_ENTRIES = 256
_CAP_CACHE_LOCK = threading.Lock()
_GLOBAL_UNSUPPORTED_PARAMS: dict[tuple[str, str], tuple[set[str], float]] = {}
_GLOBAL_EFFORT_FLOOR: dict[tuple[str, str], tuple[str, float]] = {}


def reset_capability_cache() -> None:
    """清空进程级 LLM 能力降级缓存（供测试隔离与运行时重置）。"""
    with _CAP_CACHE_LOCK:
        _GLOBAL_UNSUPPORTED_PARAMS.clear()
        _GLOBAL_EFFORT_FLOOR.clear()


def _prune_cache[V](cache: dict[tuple[str, str], tuple[V, float]], now: float) -> None:
    """清理过期条目并按最旧时间戳淘汰至 ``_CAP_CACHE_MAX_ENTRIES`` 以内（调用方须持锁）。"""
    expired = [k for k, (_v, ts) in cache.items() if now - ts > _CAP_CACHE_TTL_S]
    for k in expired:
        del cache[k]
    while len(cache) >= _CAP_CACHE_MAX_ENTRIES:
        oldest_key = min(cache, key=lambda k: cache[k][1])
        del cache[oldest_key]


def _get_unsupported_params(key: tuple[str, str]) -> set[str]:
    with _CAP_CACHE_LOCK:
        entry = _GLOBAL_UNSUPPORTED_PARAMS.get(key)
        if entry is None:
            return set()
        bad, ts = entry
        if time.monotonic() - ts > _CAP_CACHE_TTL_S:
            _GLOBAL_UNSUPPORTED_PARAMS.pop(key, None)
            return set()
        return set(bad)


def _record_unsupported_params(key: tuple[str, str], bad: set[str]) -> None:
    with _CAP_CACHE_LOCK:
        now = time.monotonic()
        entry = _GLOBAL_UNSUPPORTED_PARAMS.get(key)
        cur: set[str] = set()
        if entry is not None:
            existing, ts = entry
            if now - ts <= _CAP_CACHE_TTL_S:
                cur.update(existing)
            else:
                _GLOBAL_UNSUPPORTED_PARAMS.pop(key, None)
        cur.update(bad)
        if key not in _GLOBAL_UNSUPPORTED_PARAMS:
            _prune_cache(_GLOBAL_UNSUPPORTED_PARAMS, now)
        _GLOBAL_UNSUPPORTED_PARAMS[key] = (cur, now)


def _get_effort_floor(key: tuple[str, str]) -> str | None:
    with _CAP_CACHE_LOCK:
        entry = _GLOBAL_EFFORT_FLOOR.get(key)
        if entry is None:
            return None
        floor, ts = entry
        if time.monotonic() - ts > _CAP_CACHE_TTL_S:
            _GLOBAL_EFFORT_FLOOR.pop(key, None)
            return None
        return floor


def _record_effort_floor(key: tuple[str, str], floor: str) -> None:
    """单调上调 ``reasoning_effort`` 退让下限（防并发乱序回退）。"""
    with _CAP_CACHE_LOCK:
        now = time.monotonic()
        entry = _GLOBAL_EFFORT_FLOOR.get(key)
        if entry is not None:
            cur_floor, ts = entry
            if now - ts <= _CAP_CACHE_TTL_S:
                if _EFFORT_RANK.get(floor, 99) <= _EFFORT_RANK.get(cur_floor, 99):
                    return
            else:
                _GLOBAL_EFFORT_FLOOR.pop(key, None)
        if key not in _GLOBAL_EFFORT_FLOOR:
            _prune_cache(_GLOBAL_EFFORT_FLOOR, now)
        _GLOBAL_EFFORT_FLOOR[key] = (floor, now)


def _is_reasoning_value_rejection(
    body: dict[str, Any], opts: ChatOptions, err_text: str
) -> bool:
    """判断 HTTP 400 是否拒绝 ``reasoning_effort`` 的取值（而非参数名本身不支持）。"""
    eff = (opts.reasoning_effort or "").strip().lower()
    if eff not in _EFFORT_STEP_DOWN:
        return False
    low = err_text.lower()
    if (
        any(m in low for m in _CONTEXT_LIMIT_MARKERS)
        or any(m in low for m in _PARAM_NAME_UNSUPPORTED_MARKERS)
        or ("reasoning_effort" not in body and "reasoning" not in body)
    ):
        return False
    # OpenRouter 对强制思考模型拒绝关闭思考（reasoning.enabled=false）时走取值退让，
    # 避免全局拉黑 reasoning_effort 导致显式 high 请求被误剥离。
    if (
        eff == "none"
        and "reasoning" in body
        and any(
            m in low for m in ("cannot be disabled", "mandatory", "disabling reasoning")
        )
    ):
        return True
    quoted_eff = any(q in low for q in (f"'{eff}'", f'"{eff}"', f"`{eff}`"))
    mentions_reasoning = (
        "reasoning_effort" in low or "reasoning" in low or "effort" in low
    )
    if not mentions_reasoning:
        return quoted_eff and any(m in low for m in _VALUE_REJECT_MARKERS)
    return any(m in low for m in _VALUE_REJECT_MARKERS) or (
        quoted_eff and ("does not support" in low or "not supported" in low)
    )


def _detect_unsupported_params(body: dict[str, Any], err_text: str) -> set[str]:
    """从 HTTP 400 响应体识别被上游拒绝的可选请求参数（仅检查本次实际发送的字段）。"""
    low = err_text.lower()
    if any(m in low for m in _CONTEXT_LIMIT_MARKERS):
        return set()
    bad: set[str] = set()
    if "prompt_cache_key" in body and "prompt_cache_key" in low:
        bad.add("prompt_cache_key")
    if "enable_thinking" in body and "enable_thinking" in low:
        bad.add("reasoning_effort")
    if ("reasoning_effort" in body or "reasoning" in body or "thinking" in body) and (
        "reasoning_effort" in low
        or (
            any(tok in low for tok in ("reasoning", "thinking"))
            and any(sig in low for sig in _PARAM_REJECT_MARKERS)
        )
    ):
        bad.add("reasoning_effort")
    if "temperature" in body and "temperature" in low:
        bad.add("temperature")
    return bad


# ---------------------------------------------------------------- 客户端


class ChatClient:
    """异步 chat 客户端：OpenAI 兼容 / Anthropic 双方言 + 网关免费集发现。

    用法::

        async with ChatClient("http://127.0.0.1:3033", "sk-your-key") as c:
            r = await c.chat("your-model", messages, temperature=0.2, max_tokens=8192)
    """

    def __init__(  # noqa: PLR0913 -- endpoint/key + provider/dialect/timeout/http + usage_sink 全是独立旋钮
        self,
        base_url: str,
        api_key: str = "",
        *,
        provider: str | None = None,
        dialect: str | None = None,
        timeout: httpx.Timeout | None = None,
        http: httpx.AsyncClient | None = None,
        usage_sink: Callable[[UsageRecord], None] | None = None,
        stream_fallback: bool | None = None,
    ) -> None:
        """按 base_url 自动识别 provider/方言；`http` 传入外部 client 时不自持。

        ``dialect``：``None``/``""``/``"auto"`` → 按 provider 推导；显式值
        （``_DIALECT_VALUES``）面向 host 识别不了的 BYOK 异形端点——
        responses-only 反代、非 ``api.anthropic.com`` 的 anthropic 兼容代理。
        ``stream_fallback``：``None`` → ``TEXLATE_STREAM_FALLBACK`` env
        （默认关——失败路径请求数钉在回退路径合同内）；开则 ``chat`` 在
        「非流式路由死亡」形错误上经 ``chat_stream`` 兜底补发。
        """
        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key
        self.provider = provider or provider_for_url(base_url)
        self.dialect = _dialect_for(self.provider, dialect)
        self._own = http is None
        self._http = http or httpx.AsyncClient(
            timeout=timeout or DEFAULT_TIMEOUT,
            headers={"Content-Type": "application/json"},
        )
        #: 每次成功 ``chat()`` 后调用的记账回调（可后挂——worker 侧接线点）
        self.usage_sink = usage_sink
        #: ``chat`` 流式回退路径开关（见 ``ENV_STREAM_FALLBACK`` 注记）
        self.stream_fallback = (
            stream_fallback
            if stream_fallback is not None
            else env_flag(ENV_STREAM_FALLBACK, default=False)
        )
        #: 免费集回退路径 memoize：None=未跑过发现；[]=非内置网关或发现失败
        self._free_uids: list[str] | None = None
        self._discovery_lock = asyncio.Lock()

    @property
    def _unsupported_params(self) -> dict[tuple[str, str], set[str]]:
        """当前未过期的进程级能力降级缓存快照（兼容既有调试与单测观察面）。"""
        with _CAP_CACHE_LOCK:
            now = time.monotonic()
            return {
                k: set(v)
                for k, (v, ts) in _GLOBAL_UNSUPPORTED_PARAMS.items()
                if now - ts <= _CAP_CACHE_TTL_S
            }

    async def __aenter__(self) -> Self:
        """进入 async with——返回自身。"""
        return self

    async def __aexit__(self, *_exc: object) -> None:
        """退出 async with——关闭自持 http client。"""
        await self.aclose()

    async def aclose(self) -> None:
        """关闭底层 http client（仅当自持时）。"""
        if self._own:
            await self._http.aclose()

    # ------------------------------------------------------------ 公开 API

    async def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        options: ChatOptions | None = None,
    ) -> ChatResult:
        """一次 chat 调用；模型回退链 + 流式回退路径双保险。

        候选序 = 请求模型 → ``fallback_candidates`` 的免费集（偏好序、
        惰性发现、memoize；BYOK/公网端点恒空、零探测）。模型级失败
        （``_model_switchable``：404 摘除/429/5xx/空响应/截断）按序
        换候选各补一发；传输/auth/计费/请求级错误不切模直接上抛。

        流式回退路径（opt-in：``stream_fallback`` 旋钮/``TEXLATE_STREAM_FALLBACK``
        开才生效，默认关——失败路径请求数钉在回退路径合同内）：对
        ``_stream_rescuable`` 判定的「非流式路由死亡」形错误（传输族/5xx，
        2026-09-19 网关非流式全模型 502、stream 独活实证），非切模型级
        错误原地经 ``chat_stream`` 补一发（无候选可枚举）；切模型级错误
        先走降级枚举，非流式链全员阵亡后再给最后一个路由死亡形的模型
        补一发。补发失败一律回落原错误链语义（``last`` 上抛不变）。
        ``probe_model`` 走 ``_chat_once`` 直发、刻意不经此路径——流式
        半死网关上探活会挂死，须保持单发快败。
        """
        opts = options or ChatOptions()
        try:
            return await self._chat_once(model, messages, opts)
        except ChatError as e:
            if not _model_switchable(e):
                # 非切模型级错误只有「路由死亡」形（传输族）值得流式回退路径原地
                # 补一发；auth/计费/4xx/畸形 URL 等判死错误直接上抛
                return await self._rescue_or_raise(model, messages, opts, e)
            log.warning("model %s 失败（%s）→ 枚举免费集降级候选", model, e)
            return await self._chat_fallback(model, messages, opts, e)

    async def _rescue_or_raise(
        self,
        model: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
        err: ChatError,
    ) -> ChatResult:
        """非切模型级错误的流式回退路径兜底——补发成功回结果，否则原错误上抛。"""
        rescued = await _stream_rescue(self, model, messages, opts, err)
        if rescued is not None:
            return rescued
        raise err

    async def _chat_fallback(
        self,
        model: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
        first_err: ChatError,
    ) -> ChatResult:
        """模型回退链执行体：枚举免费集逐候选补发，全灭后流式补最后一发。

        中途见过「路由死亡」形错误（``_stream_rescuable``）就记下该模型，
        非流式链全员阵亡后给它经 ``chat_stream`` 补一发（2026-09-19 网关
        非流式 502、stream 独活的事故形态）；补发也死 → 上抛 ``last``
        （最后观察错误语义不变）。
        """
        last = first_err
        rescue_target: tuple[str, ChatError] | None = (
            (model, first_err) if _stream_rescuable(first_err) else None
        )
        for uid in await self.fallback_candidates():
            if uid == model:
                continue
            try:
                return await self._chat_once(uid, messages, opts)
            except ChatError as e:
                if not _model_switchable(e):
                    return await self._rescue_or_raise(uid, messages, opts, e)
                if _stream_rescuable(e):
                    rescue_target = (uid, e)
                log.warning("model %s 失败（%s）→ 换下一免费集候选", uid, e)
                last = e
        if rescue_target is not None:
            rescued = await _stream_rescue(
                self, rescue_target[0], messages, opts, rescue_target[1]
            )
            if rescued is not None:
                return rescued
        raise last

    def _request_plan(
        self,
        model: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
        *,
        stream: bool,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """方言 → (url, headers, body) 三元组——``_chat_once``/``chat_stream`` 同源。"""
        return build_request(
            self.dialect,
            base_url=self.base_url,
            api_key=self.api_key,
            model=model,
            messages=messages,
            options=opts,
            stream=stream,
            provider=self.provider,
        )

    def _parse_payload(self, payload: dict[str, Any], latency: float) -> ChatResult:
        """方言 → 解析器分发。"""
        return parse_response(self.dialect, payload, latency, self.api_key)

    def _status_gate(self, resp: httpx.Response) -> None:
        """非 200 → ``classify_status`` 分类抛错；``_chat_once``/``chat_stream``/``_get_json`` 同源。"""
        if resp.status_code != HTTP_OK:
            raise classify_status(
                resp.status_code, redact(resp.text, self.api_key), resp.headers
            )

    def _apply_capability_cache(self, model: str, opts: ChatOptions) -> ChatOptions:
        """按 ``(base_url, model)`` 能力降级缓存剥离不支持参数并应用 ``reasoning_effort`` 退让下限。"""
        cap_key = (self.base_url, model)
        bad = _get_unsupported_params(cap_key)
        effort = opts.reasoning_effort
        if "reasoning_effort" in bad:
            effort = ""
        else:
            floor = _get_effort_floor(cap_key)
            eff_norm = (effort or "").strip().lower()
            if (
                floor is not None
                and eff_norm in _EFFORT_RANK
                and (
                    floor == "" or _EFFORT_RANK.get(floor, 99) > _EFFORT_RANK[eff_norm]
                )
            ):
                effort = floor
        if not bad and effort == opts.reasoning_effort:
            return opts
        return replace(
            opts,
            prompt_cache_key=(
                None if "prompt_cache_key" in bad else opts.prompt_cache_key
            ),
            reasoning_effort=effort,
            temperature=None if "temperature" in bad else opts.temperature,
        )

    def emit_usage(
        self,
        result: ChatResult | None = None,
        *,
        error: ChatError | None = None,
        fallback_model: str = "",
        latency_s: float = 0.0,
    ) -> None:
        """向 ``usage_sink`` 记账：成功往返记 ``ok``，HTTP 200 终态违约记 ``truncated/empty/filtered``。"""
        sink = self.usage_sink
        if sink is None:
            return
        if result is not None:
            model, usage, lat, outcome = (
                result.model,
                result.usage,
                result.latency_s,
                "ok",
            )
        else:
            if error is None or not isinstance(error.usage, Usage):
                return
            outcome_hit: UsageOutcome | None = None
            for cls, name in _ERROR_USAGE_OUTCOMES:
                if isinstance(error, cls):
                    outcome_hit = name
                    break
            if outcome_hit is None:
                return
            model = error.model or fallback_model
            usage, lat, outcome = error.usage, latency_s, outcome_hit
        try:
            sink(
                {
                    "model": model,
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "cached_tokens": usage.cached_tokens,
                    "cache_write_tokens": usage.cache_write_tokens,
                    "reasoning_tokens": usage.reasoning_tokens,
                    "latency_s": lat,
                    "stage": CURRENT_USAGE_STAGE.get(),
                    "outcome": outcome,
                }
            )
        except Exception:
            log.exception("usage_sink failed")  # 记账回调绝不拖垮调用

    def _try_downgrade_400(
        self,
        model: str,
        body: dict[str, Any],
        opts: ChatOptions,
        effective_opts: ChatOptions,
        err_text: str,
    ) -> ChatOptions | None:
        """分析 400 拒收原因，返回降级后的新 ``ChatOptions``（无法降级返回 ``None``）。"""
        cap_key = (self.base_url, model)
        # 先区分「拒收 reasoning_effort 低档取值」vs「拒收参数名本身」
        if _is_reasoning_value_rejection(body, effective_opts, err_text):
            cur_eff = (effective_opts.reasoning_effort or "").strip().lower()
            stepped = _EFFORT_STEP_DOWN[cur_eff]
            _record_effort_floor(cap_key, stepped)
            next_opts = self._apply_capability_cache(model, opts)
            if next_opts != effective_opts:
                log.info(
                    "endpoint (%s, %s) 拒收 reasoning_effort=%r → 退让为 %r 重试",
                    self.base_url,
                    model,
                    cur_eff,
                    stepped,
                )
                return next_opts
        # 仅提取受控参数名枚举，直接检原始 resp.text 防短 api_key 脱敏误伤参数名
        bad = _detect_unsupported_params(body, err_text)
        if bad:
            _record_unsupported_params(cap_key, bad)
            next_opts = self._apply_capability_cache(model, opts)
            if next_opts != effective_opts:
                log.info(
                    "endpoint (%s, %s) 拒收可选参数 %s → 缓存并剥离重试",
                    self.base_url,
                    model,
                    sorted(bad),
                )
                return next_opts
        return None

    async def _chat_once(
        self,
        model: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
        *,
        req_timeout: httpx.Timeout | None = None,
    ) -> ChatResult:
        """单模型单次 chat 往返。支持按 ``(base_url, model)`` 自动降级 400 可选参数与先记账后抛错。

        ``req_timeout`` 为单次请求覆盖（探活收紧用）；None = 跟随 client 默认——
        绝不传 ``None`` 进 ``post()``（httpx 的 None 是「关超时」而非「默认」）。
        """
        kw: dict[str, Any] = {"timeout": req_timeout} if req_timeout is not None else {}
        effective_opts = self._apply_capability_cache(model, opts)

        for _ in range(6):
            t0 = time.monotonic()
            url, headers, body = self._request_plan(
                model, messages, effective_opts, stream=False
            )
            try:
                resp = await self._http.post(url, headers=headers, json=body, **kw)
            except _TRANSPORT_ERRORS as e:
                raise _transport_error(e) from e
            latency = time.monotonic() - t0

            if resp.status_code == HTTP_BAD_REQUEST:
                redacted = redact(resp.text, self.api_key)
                err = classify_status(resp.status_code, redacted, resp.headers)
                if isinstance(err, ClientRejectedError):
                    next_opts = self._try_downgrade_400(
                        model, body, opts, effective_opts, resp.text
                    )
                    if next_opts is not None:
                        effective_opts = next_opts
                        continue
                raise err

            self._status_gate(resp)
            try:
                payload = resp.json()
            except (json.JSONDecodeError, RecursionError) as e:
                msg = f"non-JSON response: {redact(resp.text[:200], self.api_key)}"
                raise MalformedResponseError(msg) from e
            if not isinstance(payload, dict):
                msg = (
                    f"non-object JSON response: {redact(resp.text[:200], self.api_key)}"
                )
                raise MalformedResponseError(msg)
            try:
                result = self._parse_payload(payload, latency)
            except ChatError as e:
                self.emit_usage(
                    error=e, fallback_model=model, latency_s=round(latency, 3)
                )
                raise
            self.emit_usage(result)
            return result

        msg = "_chat_once: unreachable"
        raise ChatError(msg)

    # ------------------------------------------------------------ 流式 API

    async def chat_stream(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        options: ChatOptions | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """SSE 流式：逐 delta yield StreamEvent，终帧收 done（三方言各自事件族）。

        B4a 实测注意：swe-2 系是假流式——上游缓存后转发，delta 全挤在末 ~0.3s，
        TTFT≈总时长，stream 不能当进度信号；价值在两块——``stream_options.
        include_usage`` 拿末帧 usage 记账、非流式路由死亡时独活兜底。

        现状：生产消费方 = ``chat`` 的流式回退路径（``_chat_via_stream``，
        opt-in：``stream_fallback``/``TEXLATE_STREAM_FALLBACK`` 开才生效，
        见模块 docstring 注记）；其余仍仅 tests/smoke 消费。
        """
        opts = self._apply_capability_cache(model, options or ChatOptions())
        url, headers, body = self._request_plan(model, messages, opts, stream=True)
        try:
            async with self._http.stream(
                "POST",
                url,
                headers=headers,
                json=body,
            ) as resp:
                if resp.status_code != HTTP_OK:
                    await resp.aread()  # 流式响应须先收齐 body 才有 .text 拼错误消息
                self._status_gate(resp)
                async for line in resp.aiter_lines():
                    events, done = _sse_line_events(self.dialect, self.api_key, line)
                    for ev in events:
                        yield ev
                    if done:
                        return
        except _TRANSPORT_ERRORS as e:
            raise _transport_error(e) from e

    # ------------------------------------------------------------ 发现与探活委托

    async def get_json(self, path: str) -> tuple[Any, str]:
        """``GET {base_url}{path}`` → (parsed JSON, 脱敏摘要)。"""
        return await get_json(
            self._http, self.base_url, self.api_key, path, self._status_gate
        )

    async def list_models(self) -> list[str]:
        """`GET /v1/models` → 模型 id 列表，委托 ``_discovery.list_models``。"""
        return await list_models(self)

    async def panel_models(self) -> list[dict[str, Any]]:
        """`GET /panel/api/models` → 面板模型表，委托 ``_discovery.panel_models``。"""
        return await panel_models(self)

    async def probe_model(self, uid: str) -> FreeModel:
        """探活单模型：一次最小 chat 往返，委托 ``_discovery.probe_model``。"""
        return await probe_model(self, uid)

    async def probe_chat(
        self,
        uid: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
        *,
        req_timeout: httpx.Timeout | None = None,
    ) -> ChatResult:
        """指定模型直发一次 chat（绕开 ``chat`` 回退路径与退避）。"""
        return await self._chat_once(uid, messages, opts, req_timeout=req_timeout)

    async def discover_free_models(
        self, *, probe: bool = True, max_probe: int = 12
    ) -> list[FreeModel]:
        """免费集动态发现，委托 ``_discovery.discover_free_models``。"""
        return await discover_free_models(self, probe=probe, max_probe=max_probe)

    async def fallback_candidates(self) -> list[str]:
        """免费集降级候选 uid 表（偏好序、惰性发现、memoize，非内置网关恒空）。"""
        if not is_free_gateway_url(self.base_url):
            return []
        if self._free_uids is None:
            async with self._discovery_lock:
                if self._free_uids is None:
                    try:
                        self._free_uids = rank_models(await self.discover_free_models())
                    except Exception as e:  # noqa: BLE001 -- 发现失败静默退化，绝不挡 chat
                        log.warning("免费集发现失败（%s）——模型降级臂停用", e)
                        self._free_uids = []
        return self._free_uids[:FALLBACK_MAX_CANDIDATES]
