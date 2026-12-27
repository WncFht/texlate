"""pipeline Translator 协议 + 网关适配域。

``Translator`` 是最小编排协议：真路径 = ``GatewayTranslator``（ChatClient +
HTTP 退避 + scope 并发限流 + ``prompt_cache_key`` 透传，已废除 8k→32k 盲放大），
mock 路径 = ``.mock.MockTranslator``。
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import re
import threading
from typing import TYPE_CHECKING, Any, Protocol

from texlate.core.nets import JSON_FENCE_RX
from texlate.xlat.client import (
    ChatClient,
    ChatError,
    ChatOptions,
)
from texlate.xlat.hymt import is_hymt
from texlate.xlat.retry import RetryPolicy, call_with_backoff

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

# ---------------------------------------------------------------- scope 信号量池


class _ScopePool:
    """``(running loop, scope)`` → ``asyncio.Semaphore`` 分桶池——进程级限流面。

    ``asyncio.Semaphore`` 是 loop-affine（首次阻塞 acquire 绑当时
    loop）——ephemeral loop（doc 路 ``asyncio.run``）与主 loop 的同名
    scope 必须分桶，跨 loop 复用即 "attached to a different loop"。
    """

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


#: 进程级 scope 信号量池单例——服务/渠道/模型三层并发上限的承载件
_scope_pool = _ScopePool()

# ---------------------------------------------------------------- Translator 协议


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


def _fn_accepts_kw(fn: Callable[..., object], name: str) -> bool:
    """检查可调用对象是否接受指定关键字参数。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if name in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _fn_accepts_cache_key(fn: Callable[..., object]) -> bool:
    """检查可调用对象是否接受 ``prompt_cache_key`` 关键字参数。"""
    return _fn_accepts_kw(fn, "prompt_cache_key")


@functools.lru_cache(maxsize=128)
def _type_accepts_cache_key(cls: type) -> bool:
    """按 ``Translator`` 类型缓存 ``prompt_cache_key`` 签名判定，避免每次调用反复 ``inspect.signature``。"""
    fn = getattr(cls, "translate", None)
    return callable(fn) and _fn_accepts_kw(fn, "prompt_cache_key")


@functools.lru_cache(maxsize=128)
def _type_accepts_reasoning_effort(cls: type) -> bool:
    """按 ``Translator`` 类型缓存 ``reasoning_effort`` 签名判定。"""
    fn = getattr(cls, "translate", None)
    return callable(fn) and _fn_accepts_kw(fn, "reasoning_effort")


def _accepts_cache_key(translator: object) -> bool:
    """检查 ``translator.translate`` 是否接受 ``prompt_cache_key``（常规实例命中类型缓存）。"""
    inst_dict = getattr(translator, "__dict__", None)
    if isinstance(inst_dict, dict) and "translate" in inst_dict:
        fn = inst_dict["translate"]
        return callable(fn) and _fn_accepts_kw(fn, "prompt_cache_key")
    return _type_accepts_cache_key(type(translator))


def _accepts_reasoning_effort(translator: object) -> bool:
    """检查 ``translator.translate`` 是否接受 ``reasoning_effort``（常规实例命中类型缓存）。"""
    inst_dict = getattr(translator, "__dict__", None)
    if isinstance(inst_dict, dict) and "translate" in inst_dict:
        fn = inst_dict["translate"]
        return callable(fn) and _fn_accepts_kw(fn, "reasoning_effort")
    return _type_accepts_reasoning_effort(type(translator))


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
    if prompt_cache_key is not None and _accepts_cache_key(translator):
        kwargs["prompt_cache_key"] = prompt_cache_key
    if reasoning_effort is not None and _accepts_reasoning_effort(translator):
        kwargs["reasoning_effort"] = reasoning_effort
    return await translator.translate(**kwargs)


#: LLM 输出裸 C0 控制符（``\x09\x0a\x0d`` 合法空白保留）——剥除防 JSON 解析拒收与 TeX 编译报错
_C0_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class GatewayTranslator:
    """``ChatClient`` 的 Translator 适配：HTTP 退避 + scope 限流 + ``prompt_cache_key`` 透传。

    遇到 ``LengthTruncatedError`` 不再盲目放大 ``8k → 32k`` 重试，而是直接上抛交由
    上层语义二分（批拆半 / 单块按句二分）在热前缀上拆分处理。
    """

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
        if is_hymt(self.model):
            return ChatOptions(temperature=0, max_tokens=max_tokens, extra={"seed": 7})
        # 渠道显式配置的非空 reasoning_effort 始终优先；仅自动/未配置时接受阶段档位提示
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
        if is_hymt(self.model):
            if system or response_format:
                msg = "Hy-MT3 只支持单段翻译"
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
