"""LLM 客户端：OpenAI / Anthropic / Responses 三方言与错误分类。"""

from __future__ import annotations

import inspect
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
    env_raw,
)
from texlate.core.text import scrub
from texlate.llm.gateway.dialects import (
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
from texlate.llm.gateway.discovery import (
    LOOPBACK_HOSTS,
    TAILNET_V4,
    get_json,
    list_models,
    normalize_base_url,
)
from texlate.llm.gateway.errors import (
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
    _transport_error,
    classify_status,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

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
    "LengthTruncatedError",
    "MalformedResponseError",
    "RetryableHTTPError",
    "Usage",
    "UsageOutcome",
    "UsageRecord",
    "UsageSinkChain",
    "XlatError",
    "apply_reasoning_policy",
    "chain_usage_sink",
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

#: read=300 覆盖网关排队期的 TTFB（单次 read 间隔计时，非全程预算）
DEFAULT_TIMEOUT = httpx.Timeout(180.0, connect=10.0, read=300.0)

DEFAULT_BASE_URL = "http://127.0.0.1:3033"
DEFAULT_MODEL = "swe-2-medium"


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
        host = ""  # 畸形 URL 归 "custom"，交请求期 InvalidURL→ChatError 报出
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
    """优先读 ``TEXLATE_API_KEY``，否则按已决议端点匹配 ``PROVIDER_KEY_ENV``。"""
    api_key = env_raw(ENV_API_KEY)
    if api_key:
        return api_key
    env_name = PROVIDER_KEY_ENV.get(provider_for_url(base_url), ENV_API_KEY)
    return env_raw(env_name)


def env_credentials() -> tuple[str, str, str, str]:
    """读取 ``TEXLATE_*`` 凭证四元组 ``(base_url, api_key, model, dialect)``（未校验）。"""
    base_url = env_raw(ENV_BASE_URL)
    return (
        base_url,
        env_key_for_url(base_url or DEFAULT_BASE_URL),
        env_raw(ENV_MODEL),
        env_raw(ENV_DIALECT),
    )


_PROVIDER_DIALECT: dict[str, str] = {
    "anthropic": "anthropic",
}
_DIALECT_VALUES = frozenset({"openai", "anthropic", "responses"})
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


UsageOutcome = Literal["ok", "truncated", "empty", "filtered"]

_ERROR_USAGE_OUTCOMES: tuple[tuple[type[ChatError], UsageOutcome], ...] = (
    (LengthTruncatedError, "truncated"),
    (EmptyContentError, "empty"),
    (ContentFilterError, "filtered"),
)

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


def _same_sink(
    a: Callable[[UsageRecord], None], b: Callable[[UsageRecord], None]
) -> bool:
    """判定两个 sink 是否同一回调（兼容 Python 绑定方法每次访问新建包装对象）。"""
    if a is b:
        return True
    return (
        inspect.ismethod(a)
        and inspect.ismethod(b)
        and a.__self__ is b.__self__
        and a.__func__ is b.__func__
    )


def _sink_items(
    sink: Callable[[UsageRecord], None],
) -> tuple[Callable[[UsageRecord], None], ...]:
    """展平单回调或 ``UsageSinkChain`` 为元组。"""
    return sink.sinks if isinstance(sink, UsageSinkChain) else (sink,)


class UsageSinkChain:
    """组合多个 ``usage_sink`` 回调，去重并逐项异常隔离地顺序派发。"""

    __slots__ = ("_sinks",)

    def __init__(self, sinks: Iterable[Callable[[UsageRecord], None]] = ()) -> None:
        """初始化回调链并去重。"""
        self._sinks: tuple[Callable[[UsageRecord], None], ...] = ()
        for sink in sinks:
            self.add(sink)

    @property
    def sinks(self) -> tuple[Callable[[UsageRecord], None], ...]:
        """当前已挂载的回调元组。"""
        return self._sinks

    def add(self, sink: Callable[[UsageRecord], None]) -> Self:
        """幂等追加回调（嵌套链自动展平）。"""
        unique = list(self._sinks)
        for item in _sink_items(sink):
            if not any(_same_sink(existing, item) for existing in unique):
                unique.append(item)
        if len(unique) != len(self._sinks):
            self._sinks = tuple(unique)
        return self

    def __call__(self, rec: UsageRecord) -> None:
        """按注册顺序逐个调用全部回调，单个回调异常不影响下游记账。"""
        for sink in self._sinks:
            try:
                sink(rec)
            except Exception:
                log.exception("usage_sink item failed")


def chain_usage_sink(
    existing: Callable[[UsageRecord], None] | None,
    sink: Callable[[UsageRecord], None],
) -> Callable[[UsageRecord], None]:
    """将 ``sink`` 对称展平并幂等链入 ``existing``（不原地修改已有链，便于作用域恢复）。"""
    if existing is None:
        return sink
    existing_items = _sink_items(existing)
    if not existing_items:
        return sink
    new_items = [
        item
        for item in _sink_items(sink)
        if not any(_same_sink(cur, item) for cur in existing_items)
    ]
    if not new_items:
        return existing
    return UsageSinkChain((*existing_items, *new_items))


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
#: 低档 reasoning_effort 拒收时的退让阶梯（避免直接剥离回落默认思考）
_EFFORT_STEP_DOWN: dict[str, str] = {
    "none": "minimal",
    "minimal": "low",
    "low": "",
}
_EFFORT_RANK: dict[str, int] = {"none": 0, "minimal": 1, "low": 2}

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
    # OpenRouter 拒绝关闭强制思考时按取值退让，避免误剥离显式 high 请求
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


class ChatClient:
    """异步 chat 客户端，支持 OpenAI / Anthropic / Responses 三方言。"""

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
    ) -> None:
        """按 ``base_url`` 推导 provider/方言；传入外部 ``http`` 时不接管其关闭。"""
        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key
        self.provider = provider or provider_for_url(base_url)
        self.dialect = _dialect_for(self.provider, dialect)
        self._own = http is None
        self._http = http or httpx.AsyncClient(
            timeout=timeout or DEFAULT_TIMEOUT,
            headers={"Content-Type": "application/json"},
        )
        self.usage_sink = usage_sink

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

    async def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        options: ChatOptions | None = None,
    ) -> ChatResult:
        """一次 chat 调用。"""
        return await self._chat_once(model, messages, options or ChatOptions())

    def _request_plan(
        self,
        model: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """方言 → (url, headers, body) 三元组。"""
        return build_request(
            self.dialect,
            base_url=self.base_url,
            api_key=self.api_key,
            model=model,
            messages=messages,
            options=opts,
            provider=self.provider,
        )

    def _parse_payload(self, payload: dict[str, Any], latency: float) -> ChatResult:
        """方言 → 解析器分发。"""
        return parse_response(self.dialect, payload, latency, self.api_key)

    def _status_gate(self, resp: httpx.Response) -> None:
        """非 200 → ``classify_status`` 分类抛错；``_chat_once``/``get_json`` 同源。"""
        if resp.status_code != HTTP_OK:
            raise classify_status(
                resp.status_code,
                scrub(resp.text, self.api_key, strict=True),
                resp.headers,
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
                result.model or fallback_model,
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
        # 仅检受控参数名，读原始 resp.text 避免短 api_key 脱敏误伤参数名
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
        """单次 chat 往返（支持 400 可选参数降级）；``req_timeout=None`` 时不透传，避免关闭 httpx 默认超时。"""
        kw: dict[str, Any] = {"timeout": req_timeout} if req_timeout is not None else {}
        effective_opts = self._apply_capability_cache(model, opts)

        for _ in range(6):
            t0 = time.monotonic()
            url, headers, body = self._request_plan(model, messages, effective_opts)
            try:
                resp = await self._http.post(url, headers=headers, json=body, **kw)
            except _TRANSPORT_ERRORS as e:
                raise _transport_error(e) from e
            latency = time.monotonic() - t0

            if resp.status_code == HTTP_BAD_REQUEST:
                redacted = scrub(resp.text, self.api_key, strict=True)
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
                msg = f"non-JSON response: {scrub(resp.text[:200], self.api_key, strict=True)}"
                raise MalformedResponseError(msg) from e
            if not isinstance(payload, dict):
                msg = f"non-object JSON response: {scrub(resp.text[:200], self.api_key, strict=True)}"
                raise MalformedResponseError(msg)
            try:
                result = self._parse_payload(payload, latency)
            except ChatError as e:
                self.emit_usage(
                    error=e, fallback_model=model, latency_s=round(latency, 3)
                )
                raise
            self.emit_usage(result, fallback_model=model)
            return result

        msg = "_chat_once: unreachable"
        raise ChatError(msg)

    async def get_json(self, path: str) -> tuple[Any, str]:
        """``GET {base_url}{path}`` → (parsed JSON, 脱敏摘要)。"""
        return await get_json(
            self._http,
            self.base_url,
            self.api_key,
            path,
            self._status_gate,
            dialect=self.dialect,
        )

    async def list_models(self) -> list[str]:
        """`GET /v1/models` → 模型 id 列表，委托 ``discovery.list_models``。"""
        return await list_models(self)

    async def probe_chat(
        self,
        uid: str,
        messages: list[dict[str, str]],
        opts: ChatOptions,
        *,
        req_timeout: httpx.Timeout | None = None,
    ) -> ChatResult:
        """指定模型直发一次 chat（绕开退避）。"""
        return await self._chat_once(uid, messages, opts, req_timeout=req_timeout)
