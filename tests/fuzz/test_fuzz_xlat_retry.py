"""``retry.py`` HTTP 退避退化策略对抗面 + 槽位机械共享脚手架。

覆盖 ``call_with_backoff`` 退化策略面：``max_tries<1`` 入口即拒
（``ValueError``）、错误自带 ``max_tries`` 收窄/不可放宽、
非 ``(ChatError, TimeoutError)`` 异常零翻身直接穿透、``retry_after``
对非 429 同样优先。
"""

from __future__ import annotations

import asyncio

import pytest

from texlate.llm.engine import repair as rp
from texlate.llm.gateway.client import ChatError, RetryableHTTPError
from texlate.llm.protocol import retry as rt

# ---------------------------------------------------------------- 私有面薄封装（供 test_fuzz_xlat_slots 共用）

_vst = rp._valid_slot_text  # noqa: SLF001 -- 私有契约正是被测面
_make_slots = rp._make_slots  # noqa: SLF001

_FUZZ_MED = 1500


def _recon(slots: dict[str, str], seq: list[tuple[str, str]]) -> str:
    """seq 平铺 oracle——``slot`` 项查 ``slots``、``ph``/``raw`` 原样回拼。"""
    return "".join(slots[p] if k == "slot" else p for k, p in seq)


# ---------------------------------------------------------------- call_with_backoff 退化面


class TestBackoffEdges:
    def test_zero_max_tries_rejected_without_calling(self) -> None:
        """``max_tries<1`` 入口即拒 ``ValueError``，``fn`` 零调用。"""
        calls: list[int] = []

        async def fn() -> str:
            calls.append(1)
            return "x"

        with pytest.raises(ValueError, match="max_tries"):
            asyncio.run(
                rt.call_with_backoff(
                    fn, policy=rt.RetryPolicy(max_tries=0, base_delay=0.0)
                )
            )
        assert calls == []

    def test_max_tries_one_never_sleeps(self) -> None:
        """``max_tries=1`` 首发即终试——retryable 错误直接抛。"""
        calls = 0

        async def flaky() -> str:
            nonlocal calls
            calls += 1
            msg = "boom"
            raise RetryableHTTPError(msg, status=500, retryable=True)

        with pytest.raises(RetryableHTTPError):
            asyncio.run(
                rt.call_with_backoff(
                    flaky, policy=rt.RetryPolicy(max_tries=1, base_delay=0.0)
                )
            )
        assert calls == 1

    def test_non_chaterror_exception_no_retry(self) -> None:
        """``except (ChatError, TimeoutError)`` 之外的原生异常零翻身直接穿透。"""
        calls = 0

        async def boom() -> str:
            nonlocal calls
            calls += 1
            msg = "bare crash"
            raise RuntimeError(msg)

        with pytest.raises(RuntimeError):
            asyncio.run(
                rt.call_with_backoff(
                    boom, policy=rt.RetryPolicy(max_tries=5, base_delay=0.0)
                )
            )
        assert calls == 1

    def test_error_own_max_tries_narrows_policy(self) -> None:
        """``e.max_tries`` 独立于 policy 收窄总试数。"""
        calls = 0

        async def one_shot() -> str:
            nonlocal calls
            calls += 1
            msg = "narrow"
            raise ChatError(msg, status=500, retryable=True, max_tries=1)

        with pytest.raises(ChatError):
            asyncio.run(
                rt.call_with_backoff(
                    one_shot, policy=rt.RetryPolicy(max_tries=5, base_delay=0.0)
                )
            )
        assert calls == 1

    def test_error_max_tries_cannot_widen_policy(self) -> None:
        """``min(policy, e.max_tries)``——错误 ``max_tries=99`` 不得放宽策略上限。"""
        calls = 0

        async def wide() -> str:
            nonlocal calls
            calls += 1
            msg = "wide"
            raise ChatError(msg, status=500, retryable=True, max_tries=99)

        with pytest.raises(ChatError):
            asyncio.run(
                rt.call_with_backoff(
                    wide, policy=rt.RetryPolicy(max_tries=2, base_delay=0.0)
                )
            )
        assert calls == 2  # noqa: PLR2004 -- policy 封顶

    def test_retry_after_honored_on_non_429(self, recorded_sleeps: list[float]) -> None:
        """``retry_after`` 优先于一切分类分支——500 携带也从其值。"""

        async def five_hundred() -> str:
            msg = "err"
            raise RetryableHTTPError(msg, status=500, retryable=True, retry_after=3.0)

        pol = rt.RetryPolicy(
            max_tries=2, base_delay=1.0, rate_limit_floor=9.0, timeout_floor=9.0
        )
        with pytest.raises(RetryableHTTPError):
            asyncio.run(rt.call_with_backoff(five_hundred, policy=pol))
        assert recorded_sleeps == [3.0]
