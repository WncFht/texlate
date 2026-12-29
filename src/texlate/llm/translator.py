"""``Translator`` 最小编排协议与 ``GatewayTranslator`` 网关适配器。"""

from __future__ import annotations

import asyncio
import re
import threading
from typing import TYPE_CHECKING, Any, Protocol

from texlate.core.text import JSON_FENCE_RX
from texlate.llm.gateway.client import (
    ChatClient,
    ChatError,
    ChatOptions,
)
from texlate.llm.protocol.adapters import adapter_for
from texlate.llm.protocol.retry import RetryPolicy, call_with_backoff

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable


class _ScopePool:
    """按 ``(running loop, scope)`` 分桶的信号量池（避免 ``Semaphore`` 跨 loop 绑定报错）。"""

    def __init__(self) -> None:
        self._buckets: dict[
            tuple[int, str], tuple[asyncio.Semaphore, int, asyncio.AbstractEventLoop]
        ] = {}
        self._lock = threading.Lock()

    def _sem(
        self, loop: asyncio.AbstractEventLoop, scope: str, cap: int
    ) -> asyncio.Semaphore:
        key = (id(loop), scope)
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None or bucket[1] != cap or bucket[2] is not loop:
                bucket = (asyncio.Semaphore(cap), cap, loop)
                self._buckets[key] = bucket
                dead = [
                    k
                    for k, b in self._buckets.items()
                    if b[2] is not loop and b[2].is_closed()
                ]
                for k in dead:
                    del self._buckets[k]
            return bucket[0]

    async def acquire(
        self, scopes: Iterable[tuple[str, int | None]]
    ) -> Callable[[], None]:
        """按序 acquire 全部 ``(scope, cap)``（cap 空/<=0 跳过）；返回 release 闭包。"""
        loop = asyncio.get_running_loop()
        sems = [
            self._sem(loop, scope, int(cap)) for scope, cap in scopes if cap and cap > 0
        ]
        acquired: list[asyncio.Semaphore] = []
        try:
            for sem in sems:
                await sem.acquire()
                acquired.append(sem)
        except BaseException:
            for sem in reversed(acquired):
                sem.release()
            raise

        def _release() -> None:
            for sem in reversed(acquired):
                sem.release()

        return _release


_scope_pool = _ScopePool()


class Translator(Protocol):
    """最小编排面：给定 system+user 出译文（支持可选 ``prompt_cache_key`` 透传）。"""

    async def translate(  # noqa: PLR0913 -- 翻译协议参数面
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
        """返回译文原文。"""
        ...


async def call_translator(  # noqa: PLR0913 -- 统一透传 Translator.translate 参数
    translator: Translator,
    *,
    system: str,
    user: str,
    temperature: float,
    max_tokens: int,
    response_format: dict[str, str] | None = None,
    prompt_cache_key: str | None = None,
    reasoning_effort: str | None = None,
) -> str:
    """统一调用 ``translator.translate``，按需透传可选 ``response_format``、``prompt_cache_key`` 与 ``reasoning_effort``。"""
    kwargs: dict[str, Any] = {
        "system": system,
        "user": user,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if response_format is not None:
        kwargs["response_format"] = response_format
    if prompt_cache_key is not None:
        kwargs["prompt_cache_key"] = prompt_cache_key
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort
    return await translator.translate(**kwargs)


#: 剥除裸 C0 控制符（保留 \t\n\r），防 JSON 解析拒收与 TeX 编译报错
_C0_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class GatewayTranslator:
    """``ChatClient`` 适配：HTTP 退避 + scope 限流 + ``prompt_cache_key`` 透传；截断直接上抛。"""

    def __init__(  # noqa: PLR0913 -- client/model + policy/chain/limit/effort 独立旋钮
        self,
        client: ChatClient,
        model: str,
        *,
        policy: RetryPolicy | None = None,
        channel_id: str = "",
        limits: tuple[tuple[str, int | None], ...] = (),
        reasoning_effort: str = "",
        auto_glossary_fn: Callable[[list[str]], Awaitable[dict[str, str]]]
        | None = None,
    ) -> None:
        """绑定 client+model；``policy`` 覆盖默认 HTTP 退避参数。"""
        self.client = client
        self.model = model
        self.channel_id = channel_id
        self.limits = limits
        self.policy = policy or RetryPolicy()
        self.reasoning_effort = reasoning_effort
        self.auto_glossary_fn = auto_glossary_fn

    def _options(
        self,
        *,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ChatOptions:
        adapter = adapter_for(self.model)
        if adapter.fixed_temperature is not None:
            return ChatOptions(
                temperature=adapter.fixed_temperature,
                max_tokens=max_tokens,
                extra=dict(adapter.fixed_extra),
            )
        # 渠道显式 reasoning_effort 优先，未配置时才用阶段提示
        effective_effort = self.reasoning_effort or (reasoning_effort or "")
        return ChatOptions(
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            reasoning_effort=effective_effort,
            prompt_cache_key=prompt_cache_key,
        )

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
        """一次翻译调用（内部仅做传输层 HTTP 退避，截断立即上抛交语义二分层）。"""
        messages = [{"role": "user", "content": user}]
        if not adapter_for(self.model).supports_system:
            if system or response_format:
                msg = f"{self.model} 只支持单段翻译"
                raise ChatError(msg)
        else:
            messages.insert(0, {"role": "system", "content": system})

        async def _go() -> str:
            release = await _scope_pool.acquire(self.limits)
            try:
                r = await self.client.chat(
                    self.model,
                    messages,
                    options=self._options(
                        temperature=temperature,
                        max_tokens=max_tokens,
                        response_format=response_format,
                        prompt_cache_key=prompt_cache_key,
                        reasoning_effort=reasoning_effort,
                    ),
                )
                return _C0_RX.sub("", r.content)
            finally:
                release()

        return await call_with_backoff(_go, policy=self.policy)

    async def aclose(self) -> None:
        """关自持 ``ChatClient``——须在消费侧存活 loop 内 await（幂等）。"""
        await self.client.aclose()


def _strip_json_fence(raw: str) -> str:
    """剥掉整段 ``` 围栏；非围栏原文原样返回。"""
    m = JSON_FENCE_RX.match(raw)
    return m.group("body") if m else raw
