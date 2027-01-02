"""统一 mock 与真实模型的 ``chunk`` SSE 发射器（``server/runner/emitter.py``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from texlate.server.runner.translators import live_token_breakdown

if TYPE_CHECKING:
    from collections.abc import Mapping

    from texlate.server.runner.core import TaskRunner

__all__ = ["ChunkEventEmitter", "TokenBreakdown"]


class TokenBreakdown(NamedTuple):
    """区分落库 ``db_tokens`` 与前端直播 ``sse_tokens`` 的单次用量快照。"""

    db_tokens: int | None
    sse_tokens: int | None
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int


class ChunkEventEmitter:
    """聚合 live token 记账与 ``chunk`` SSE 帧发射（mock 与真实模型统一发射 ``tokens``）。"""

    def __init__(
        self,
        runner: TaskRunner,
        task_id: str,
        row: Mapping[str, Any],
        usage: Mapping[str, Any],
        *,
        is_mock: bool,
    ) -> None:
        """初始化基线用量快照（续跑/重译时叠加历史 token；mock 模式跳过查库）。"""
        self._runner = runner
        self._task_id = task_id
        self._usage = usage
        self.is_mock = is_mock
        self.tokens_est = int(row.get("tokens") or 0)
        if is_mock:
            self._prior_prompt = 0
            self._prior_completion = 0
            self._prior_cached = 0
            self._prior_real = 0
        else:
            prior = runner.store.usage.usage_for(task_id)
            self._prior_prompt = int(prior["prompt_tokens"]) if prior else 0
            self._prior_completion = int(prior["completion_tokens"]) if prior else 0
            self._prior_cached = int(prior["cached_tokens"]) if prior else 0
            self._prior_real = self._prior_prompt + self._prior_completion

    def add_mock_tokens(self, source: str, translation: str) -> None:
        """Mock 模式下按字符数估算新增 token。"""
        if self.is_mock:
            self.tokens_est += (len(source) + len(translation)) // 4

    def breakdown(self) -> TokenBreakdown:
        """计算当前时刻的落库与 SSE token 拆解。"""
        if self.is_mock:
            return TokenBreakdown(self.tokens_est, self.tokens_est, 0, 0, 0)
        live_real, live_prompt, live_completion, live_cached = live_token_breakdown(
            self._usage,
            prior_prompt=self._prior_prompt,
            prior_completion=self._prior_completion,
            prior_cached=self._prior_cached,
        )
        db_tokens = self._prior_real + live_real if live_real > 0 else None
        sse_tokens = (
            self._prior_real + live_real
            if (live_prompt + live_completion) > 0
            else None
        )
        return TokenBreakdown(
            db_tokens, sse_tokens, live_prompt, live_completion, live_cached
        )

    def emit(  # noqa: PLR0913 -- SSE chunk 载荷显式字段面
        self,
        *,
        done: int,
        total: int,
        cached: int,
        failed: int,
        items: list[dict[str, Any]],
        progress: int | None = None,
        breakdown: TokenBreakdown | None = None,
    ) -> None:
        """发射 ``chunk`` SSE 帧。"""
        tb = self.breakdown() if breakdown is None else breakdown
        payload: dict[str, Any] = {
            "done": done,
            "total": total,
            "cached": cached,
            "failed": failed,
            "items": items,
        }
        if progress is not None:
            payload["progress"] = progress
        if tb.sse_tokens is not None:
            payload["tokens"] = tb.sse_tokens
        if not self.is_mock and (tb.prompt_tokens > 0 or tb.completion_tokens > 0):
            payload["prompt_tokens"] = tb.prompt_tokens
            payload["completion_tokens"] = tb.completion_tokens
            payload["cached_tokens"] = tb.cached_tokens
        self._runner.bus.publish(self._task_id, "chunk", payload)
