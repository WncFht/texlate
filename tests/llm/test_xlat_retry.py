"""retry 与槽位切分单测：HTTP 退避节奏 + ``repair._make_slots`` 长短散文切分。"""

import asyncio

import pytest

from texlate.llm.engine import repair as rp
from texlate.llm.gateway.client import (
    AuthError,
    EmptyContentError,
    RetryableHTTPError,
)
from texlate.llm.protocol import retry as rt


def _policy(
    *,
    max_tries: int = 3,
    rate_limit_floor: float = 0.0,
    timeout_floor: float = 0.0,
) -> rt.RetryPolicy:
    """零延迟策略——floor 全归零，退避节奏靠断言不靠真睡。"""
    return rt.RetryPolicy(
        max_tries=max_tries,
        base_delay=0.0,
        rate_limit_floor=rate_limit_floor,
        timeout_floor=timeout_floor,
    )


class TestBackoff:
    def test_success_first_try(self) -> None:
        async def go() -> str:
            return "ok"

        assert asyncio.run(rt.call_with_backoff(go, policy=_policy())) == "ok"

    def test_retryable_then_success(self) -> None:
        calls = {"n": 0}

        async def flaky() -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                msg = "boom"
                raise RetryableHTTPError(msg, status=500, retryable=True)
            return "ok"

        retries: list[tuple[int, BaseException, float]] = []

        def on_retry(a: int, e: BaseException, d: float) -> None:
            retries.append((a, e, d))

        out = asyncio.run(
            rt.call_with_backoff(flaky, policy=_policy(), on_retry=on_retry)
        )
        assert out == "ok"
        assert calls["n"] == 2  # noqa: PLR2004 -- 第 2 次成功
        assert len(retries) == 1

    def test_non_retryable_raises_immediately(self) -> None:
        calls = {"n": 0}

        async def bad() -> str:
            calls["n"] += 1
            msg = "no auth"
            raise AuthError(msg, status=401)

        with pytest.raises(AuthError):
            asyncio.run(rt.call_with_backoff(bad, policy=_policy()))
        assert calls["n"] == 1

    def test_exhaustion_raises(self) -> None:
        async def always() -> str:
            msg = "server dead"
            raise RetryableHTTPError(msg, status=503, retryable=True)

        with pytest.raises(RetryableHTTPError):
            asyncio.run(rt.call_with_backoff(always, policy=_policy(max_tries=2)))

    def test_empty_content_retried_once_then_raises(self) -> None:
        """T7a：EmptyContentError retryable 但 max_tries=2——只翻身一次。"""
        calls = {"n": 0}

        async def empty() -> str:
            calls["n"] += 1
            msg = "empty content"
            raise EmptyContentError(msg)

        with pytest.raises(EmptyContentError):
            asyncio.run(rt.call_with_backoff(empty, policy=_policy(max_tries=5)))
        assert calls["n"] == 2  # noqa: PLR2004 -- 首发 + 一次翻身

    def test_empty_content_second_try_success(self) -> None:
        """第一次空、第二次出正文 → 正常返回（reasoning 模型偶发空响应）。"""
        calls = {"n": 0}

        async def flaky() -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                msg = "empty content"
                raise EmptyContentError(msg)
            return "ok"

        out = asyncio.run(rt.call_with_backoff(flaky, policy=_policy()))
        assert out == "ok"
        assert calls["n"] == 2  # noqa: PLR2004 -- 第二试成功

    def test_429_floor_and_retry_after(self, recorded_sleeps: list[float]) -> None:
        """429 → 3^attempt 且 ≥rate_limit_floor；Retry-After 从其值。"""

        async def rate_limited() -> str:
            msg = "slow down"
            raise RetryableHTTPError(msg, status=429, retryable=True)

        pol = rt.RetryPolicy(
            max_tries=3, base_delay=1.0, rate_limit_floor=5.0, timeout_floor=0.0
        )
        with pytest.raises(RetryableHTTPError):
            asyncio.run(rt.call_with_backoff(rate_limited, policy=pol))
        assert recorded_sleeps == [5.0, 5.0]

        recorded_sleeps.clear()

        async def retry_after_err() -> str:
            msg = "with header"
            raise RetryableHTTPError(msg, status=429, retryable=True, retry_after=2.5)

        with pytest.raises(RetryableHTTPError):
            asyncio.run(rt.call_with_backoff(retry_after_err, policy=pol))
        assert recorded_sleeps == [2.5, 2.5]

    def test_timeout_floor(self, recorded_sleeps: list[float]) -> None:
        async def slow() -> str:
            raise TimeoutError

        pol = rt.RetryPolicy(
            max_tries=2, base_delay=1.0, rate_limit_floor=0.0, timeout_floor=10.0
        )
        with pytest.raises(RetryableHTTPError, match="timeout") as exc_info:
            asyncio.run(rt.call_with_backoff(slow, policy=pol))
        assert exc_info.value.retryable is True
        assert recorded_sleeps == [10.0]


def test_make_slots_bisects_long_prose() -> None:
    """超 ``SLOT_MAX_CHARS`` 散文段按句界拆连续槽位。"""
    sentence = "This is a fairly long sentence chunk with words. "
    seg = sentence * (rp.SLOT_MAX_CHARS // len(sentence) + 2)
    encoded = seg + "[[MATH_1]]tail words"
    slots, seq = rp._make_slots(encoded)  # noqa: SLF001
    assert len(slots) >= 2  # noqa: PLR2004 -- 二分生效
    assert all(len(v) <= rp.SLOT_MAX_CHARS for v in slots.values())
    kinds = [k for k, _ in seq]
    assert kinds == ["slot"] * (len(slots) - 1) + ["ph", "slot"]
    joined = "".join(slots[p] for k, p in seq if k == "slot")
    assert joined.replace("\n", "") == (seg + "tail words").replace("\n", "")


def test_make_slots_short_prose_unsplit() -> None:
    """短散文不二分——每段散文 run 各成一槽。"""
    slots, seq = rp._make_slots("short prose [[MATH_1]] tail")  # noqa: SLF001
    assert len(slots) == 2  # noqa: PLR2004
    assert [k for k, _ in seq] == ["slot", "ph", "slot"]


def test_remove_only_generated_zero_width_spaces() -> None:
    for src, expected in [("source", "测试"), ("source\u200b", "测\u200b试")]:
        zh, error, _ = rt.assess_answer(
            src,
            "测\u200b试",
            repair_fn=None,
            validate_fn=lambda _s, z, want=expected: "" if z == want else "dirty",
        )
        assert zh == expected
        assert not error
