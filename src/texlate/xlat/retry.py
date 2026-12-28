r"""重试与译文后评原语：HTTP 指数退避、裸结构 token 审计与 decode 后统一评估。

提供三项核心原语供 ``xlat.pipeline`` 与 ``xlat.autogloss`` 共用：

1. ``call_with_backoff`` —— HTTP 层指数退避：``base_delay·2^attempt``；
   429/限流走 ``3^attempt``（下限 5s）；超时下限 10s；尊重 ``Retry-After``；
   ``retryable=False`` 的错误（401/403/402/404/其余 4xx）立即抛出。
2. ``bare_token_audit`` —— decode 前对账：核验八族换行/脆弱空白 token 多重集，
   赦免 ``[[NBSP]]`` 丢失、拦截锻造 token 注入。
3. ``assess_answer`` —— decode 后统一评估：坍缩标点清理 → 占位符抄回修复 →
   校验回调汇总。
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._errors import (
    HTTP_TOO_MANY_REQUESTS,
    ChatError,
    EmptyContentError,
    MalformedResponseError,
    RetryableHTTPError,
)
from .placeholders import (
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


# ---------------------------------------------------------------- HTTP 退避


@dataclass
class RetryPolicy:
    """HTTP 层退避参数（docs/spec/translate.md：3~5 试、429 ³ 阶、timeout 下限 10s）。"""

    max_tries: int = 5
    base_delay: float = 1.0
    rate_limit_floor: float = 5.0
    timeout_floor: float = 10.0
    # 单次睡眠硬顶：3^attempt/2^attempt 无盖时风暴期高 attempt 会睡数小时
    # （2026-09-24 soak 实证：429 风暴后 12 格全沉 ~160min、上游恢复仍不出井）。
    # 拉满的是试次持久性，不是单次睡眠长度。
    max_delay: float = 180.0


def _backoff_delay(e: BaseException, attempt: int, p: RetryPolicy) -> float | None:
    """本次失败应睡多久；``None`` = 不重试（non-retryable 或已是最后一试）。

    ``ChatError.max_tries`` 收窄该错误自己的总尝试数（EmptyContentError
    只翻身一次——连续空响应不是瞬时抖动，不值得烧满 policy 上限）。
    多成员批路径经 ``no_contract_retry()`` 禁用契约违约类的盲目同尺寸重试。
    """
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
    """指数退避调用。``ChatError.retryable=False`` 的错误立即抛。

    延迟：``base·2^attempt``；429 → ``base·3^attempt`` 且 ≥ ``rate_limit_floor``；
    timeout → ≥ ``timeout_floor``；``Retry-After`` 头从其值（>60s 已在 client 层拒掉）。
    """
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


# ---------------------------------------------------------------- 译文对账与后评

#: 换行/脆弱空白八族 token——``decode_newlines`` 把它们还原成非 token 字符
#: （``\n``/``\n\n``/``\ ``/``~``/``\,``/``\:``/``\;``/``\!``），post-decode
#: 的 ``diff``/拦截网对它们全盲：模型凭空铸 token（``[[NEGSP]]``→``\!`` 落进
#: 文本域是数学模式专属命令、编译炸弹）或丢 token（``[[SL]]`` 丢→吞换行）都
#: 是静默注入/丢失，只能前置到 decode 前按「模型所见输入 vs 原始应答」逐族
#: 对账。哨兵族 ``[[__TEXLATE_*_LIT*__]]`` 对 ANY_PH_RX 对称不可见故不计；
#: ``*_RAW`` 族 decode 后仍是 token 形，归 leftover/diff 网管辖。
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

#: 丢失向宽容族——``[[NBSP]]`` 丢失只少一个 ``~`` 防断行空格（CJK 译文里几乎
#: 不可见，与 ``validate/cs.py`` 丢 ``~`` 降级 WARN 同口径）。只赦 in>out（丢）；
#: in<out（凭空铸 token）维持硬败——``\!``/``\:`` 类落入文本域是编译炸弹。
_BENIGN_MISS_TOKENS: frozenset[str] = frozenset({NBSP})


def bare_token_audit(shown_src: str, zh_raw: str) -> str:
    """Decode 前对账：``shown_src`` 与生应答 ``zh_raw`` 的八族 token 多重集须逐族相等。

    ``shown_src`` 取各调用点实际发给模型的文本形态——批/单块修复是
    ``encode_newlines`` 产物，logfix 重译是未编码原文（模型所见不同，期望
    多重集随之不同）。返回违规描述（``""``=通过），走各路径现成的校验失败通道。

    ``_BENIGN_MISS_TOKENS`` 族只赦「丢」（in>out）；「多」（in<out）一切族
    硬败——锻造标记不可放行。赦免计数走 ``log.info`` 留观测面。
    """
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


#: 模型输出退化坍缩标记：20+ 连排句读标点 → 坍成单 ``.``（BabelDOC
#: ``il_translator_llm_only.py`` :754 同款清理；合法 LaTeX 源不产 20+
#: 连排点——TOC 点线是编译期生成，源文本无此形态）。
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
    """Decode 后统一后评：坍缩标点清理 → 占位符抄回修复 → ``audit_err or validate``。

    ``zh`` 取各调用点 decode 产物（``decode_newlines``/槽位装配/二分拼合）；
    ``audit_err`` 是 decode 前 ``bare_token_audit`` 的对账结果（无该闸的路径省略）。
    返回 ``(zh, err, warnings)``——``err`` 空串即通过；``warnings``（修复抄回记录）
    只在调用方采纳该件时并入账本，被拒件不留 "recovered" 伪报。
    """
    zh = _PUNCT_RUN_RX.sub(".", clean_generated_spaces(src, zh))
    warnings: list[str] = []
    if repair_fn is not None:
        zh, recovered = repair_fn(src, zh)
        if recovered:
            warnings.append(f"recovered copied placeholders: {', '.join(recovered)}")
    return zh, audit_err or validate_fn(src, zh), warnings
