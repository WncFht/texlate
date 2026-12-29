r"""HTTP 指数退避、decode 前结构 token 审计与 decode 后译文评估原语。"""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from texlate.llm.gateway.errors import (
    HTTP_TOO_MANY_REQUESTS,
    ChatError,
    EmptyContentError,
    MalformedResponseError,
    RetryableHTTPError,
)
from texlate.llm.protocol.placeholders import (
    MEDSP,
    NBSP,
    NEGSP,
    PARA_NEWLINE,
    SOFT_NEWLINE,
    SOFT_SPACE,
    THICKSP,
    THINSP,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

log = logging.getLogger(__name__)

#: 多成员批路径开关：启用后 EmptyContentError / MalformedResponseError 跳过同尺寸重试，直接交由二分拆分
NO_CONTRACT_RETRY: ContextVar[bool] = ContextVar(
    "texlate_no_contract_retry", default=False
)


@contextmanager
def no_contract_retry() -> Iterator[None]:
    """在当前异步上下文内禁用契约违约类错误（空响应/畸形响应）的同尺寸重试。"""
    token = NO_CONTRACT_RETRY.set(True)
    try:
        yield
    finally:
        NO_CONTRACT_RETRY.reset(token)


@dataclass
class RetryPolicy:
    """HTTP 层退避参数。"""

    max_tries: int = 5
    base_delay: float = 1.0
    rate_limit_floor: float = 5.0
    timeout_floor: float = 10.0
    max_delay: float = 180.0


def _backoff_delay(e: BaseException, attempt: int, p: RetryPolicy) -> float | None:
    """计算下次重试等待秒数；返回 ``None`` 表示不再重试。"""
    if NO_CONTRACT_RETRY.get() and isinstance(
        e, (EmptyContentError, MalformedResponseError)
    ):
        return None
    limit = p.max_tries
    if isinstance(e, ChatError) and e.max_tries is not None:
        limit = min(limit, e.max_tries)
    if attempt >= limit - 1:
        return None
    delay: float | None = None
    if isinstance(e, ChatError):
        if e.retryable:
            if e.retry_after is not None:
                delay = e.retry_after
            elif e.status == HTTP_TOO_MANY_REQUESTS:
                delay = max(p.rate_limit_floor, p.base_delay * (3**attempt))
            elif (
                e.status < 0
                or "timeout" in str(e).lower()
                or "timed out" in str(e).lower()
            ):
                delay = max(p.timeout_floor, p.base_delay * (2**attempt))
            else:
                delay = p.base_delay * (2**attempt)
    else:
        # 裸 TimeoutError 等传输层错误
        delay = max(p.timeout_floor, p.base_delay * (2**attempt))
    if delay is not None:
        delay = min(delay, p.max_delay)
    return delay


async def call_with_backoff[T](
    fn: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy | None = None,
    on_retry: Callable[[int, BaseException, float], None] | None = None,
) -> T:
    """指数退避调用；``ChatError.retryable=False`` 立即抛出。"""
    p = policy or RetryPolicy()
    if p.max_tries < 1:
        msg = f"call_with_backoff: max_tries={p.max_tries} < 1"
        raise ValueError(msg)
    last: BaseException | None = None
    for attempt in range(p.max_tries):
        try:
            return await fn()
        except (ChatError, TimeoutError) as e:
            last = e
            delay = _backoff_delay(e, attempt, p)
            if delay is None:
                if isinstance(e, TimeoutError) and not isinstance(e, ChatError):
                    msg = f"timeout after {attempt + 1} tries"
                    raise RetryableHTTPError(msg, retryable=True) from e
                raise
            if on_retry:
                on_retry(attempt, e, delay)
            await asyncio.sleep(delay)
    if last is not None:
        raise last
    msg = "call_with_backoff: unreachable"
    raise ChatError(msg)


#: 须在 decode_newlines 前对账的八族 token（解码后变成普通字符，post-decode 校验全盲）
_DECODE_FAM_TOKENS: tuple[str, ...] = (
    SOFT_NEWLINE,
    PARA_NEWLINE,
    SOFT_SPACE,
    NBSP,
    THINSP,
    MEDSP,
    THICKSP,
    NEGSP,
)

#: 仅豁免 [[NBSP]] 丢失（in>out）；凭空铸出任何 token（in<out）一律硬败
_BENIGN_MISS_TOKENS: frozenset[str] = frozenset({NBSP})


def bare_token_audit(shown_src: str, zh_raw: str) -> str:
    """Decode 前逐族核对 ``shown_src`` 与 ``zh_raw`` 的八族 token 多重集，返回违规描述或 ``""``。"""
    bad: list[str] = []
    forgiven: list[str] = []
    for tok in _DECODE_FAM_TOKENS:
        i_n, o_n = shown_src.count(tok), zh_raw.count(tok)
        if i_n == o_n:
            continue
        if tok in _BENIGN_MISS_TOKENS and i_n > o_n:
            forgiven.append(f"{tok}(in={i_n},out={o_n})")
        else:
            bad.append(f"{tok}(in={i_n},out={o_n})")
    if forgiven:
        log.info(
            "bare_token_audit: benign missing tokens forgiven: %s",
            ", ".join(forgiven),
        )
    if not bad:
        return ""
    return "structural token multiset mismatch: " + ", ".join(bad)


#: 折叠模型退化产生的 20+ 连排标点
_PUNCT_RUN_RX = re.compile(r"[.。…，]{20,}")


def clean_generated_spaces(src: str, zh: str) -> str:
    """去掉模型额外插入、会让 pdfTeX 报错的零宽空格，原文含此字符时保留。"""
    return zh if "\u200b" in src else zh.replace("\u200b", "")


def assess_answer(
    src: str,
    zh: str,
    *,
    audit_err: str = "",
    repair_fn: Callable[[str, str], tuple[str, list[str]]] | None,
    validate_fn: Callable[[str, str], str],
) -> tuple[str, str, list[str]]:
    """Decode 后统一评估：坍缩标点清理 → 占位符抄回修复 → ``audit_err or validate_fn``。"""
    zh = _PUNCT_RUN_RX.sub(".", clean_generated_spaces(src, zh))
    warnings: list[str] = []
    if repair_fn is not None:
        zh, recovered = repair_fn(src, zh)
        if recovered:
            warnings.append(f"recovered copied placeholders: {', '.join(recovered)}")
    return zh, audit_err or validate_fn(src, zh), warnings
