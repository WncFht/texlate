"""Phase 3 P0 #11：``channels/probe.py`` 错误分类与 ``channels/routing.py`` 截断冷却守卫。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from texlate.llm.channels import probe as ch_probe
from texlate.llm.channels.routing import Cooldowns, select_route
from texlate.llm.channels.schema import ChannelRecord, ModelEntry, RouteConfig
from texlate.llm.gateway.client import (
    AuthError,
    BillingError,
    ChatClient,
    ChatOptions,
    ChatResult,
    ContentFilterError,
    EmptyContentError,
    EndpointNotFoundError,
    LengthTruncatedError,
    RetryableHTTPError,
)

if TYPE_CHECKING:
    import pytest


class TestProbeErrorVerdicts:
    def test_empty_content_error_classified_as_empty(self) -> None:
        err = EmptyContentError("empty content in response")
        verdict, detail = ch_probe._probe_error_verdict(err, "sk-secret")  # noqa: SLF001
        assert verdict == "empty"
        assert "empty content" in detail

    def test_length_truncated_usable_partial_preserved(self) -> None:
        err = LengthTruncatedError(
            "finish_reason=length: output truncated",
            partial_content="该 [[MATH_1]] 范数满足 [[MATH_2]] \\le 1，参见 [[CITE_1]]。",
        )
        verdict, detail = ch_probe._probe_error_verdict(err, "sk-secret")  # noqa: SLF001
        assert verdict == "usable"
        assert "finish=length" in detail

    def test_length_truncated_empty_partial_is_empty(self) -> None:
        err = LengthTruncatedError(
            "finish_reason=length with empty content",
            partial_content="",
        )
        verdict, _detail = ch_probe._probe_error_verdict(err, "sk-secret")  # noqa: SLF001
        assert verdict == "empty"

    def test_length_truncated_missing_placeholder_is_placeholder_lost(self) -> None:
        err = LengthTruncatedError(
            "finish_reason=length: output truncated",
            partial_content="该 [[MATH_1]] 范数满足条件。",
        )
        verdict, _detail = ch_probe._probe_error_verdict(err, "sk-secret")  # noqa: SLF001
        assert verdict == "placeholder_lost"

    def test_length_truncated_no_cjk_is_no_cjk(self) -> None:
        err = LengthTruncatedError(
            "finish_reason=length: output truncated",
            partial_content="The [[MATH_1]] norm satisfies [[MATH_2]] see [[CITE_1]].",
        )
        verdict, _detail = ch_probe._probe_error_verdict(err, "sk-secret")  # noqa: SLF001
        assert verdict == "no_cjk"

    def test_probe_channel_handles_empty_and_length_truncated_end_to_end(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _fake_list_models(_self: ChatClient) -> list[str]:
            return ["m-empty", "m-trunc-ok", "m-trunc-lost"]

        async def _fake_probe_chat(
            _self: ChatClient,
            uid: str,
            _messages: list[dict[str, str]],
            _opts: ChatOptions,
            *,
            req_timeout: object = None,
        ) -> ChatResult:
            _ = req_timeout
            if uid == "m-empty":
                msg = "empty response"
                raise EmptyContentError(msg)
            if uid == "m-trunc-ok":
                msg = "truncated"
                raise LengthTruncatedError(
                    msg,
                    partial_content="[[MATH_1]] 范数 [[MATH_2]] 参见 [[CITE_1]]",
                )
            msg = "truncated lost"
            raise LengthTruncatedError(msg, partial_content="仅保留中文无占位符")

        monkeypatch.setattr(ChatClient, "list_models", _fake_list_models)
        monkeypatch.setattr(ChatClient, "probe_chat", _fake_probe_chat)

        report = asyncio.run(
            ch_probe.probe_channel(
                "https://api.example.com",
                "sk-test",
                "openai",
                [
                    ModelEntry(model="m-empty"),
                    ModelEntry(model="m-trunc-ok"),
                    ModelEntry(model="m-trunc-lost"),
                ],
            )
        )
        assert report.models["m-empty"].verdict == "empty"
        assert report.models["m-trunc-ok"].verdict == "usable"
        assert "finish=length" in report.models["m-trunc-ok"].detail
        assert report.models["m-trunc-lost"].verdict == "placeholder_lost"


class TestCooldownsTruncationGuard:
    def test_mark_error_ignores_truncation_and_empty_content(self) -> None:
        cd = Cooldowns()
        assert (
            cd.mark_error(
                "ch1", "gpt-5", LengthTruncatedError("truncated", partial_content="x")
            )
            == 0.0
        )
        assert cd.mark_error("ch1", "gpt-5", EmptyContentError("empty")) == 0.0
        assert cd.mark_error("ch1", "gpt-5", ContentFilterError("filtered")) == 0.0
        assert not cd.is_cooled("ch1", "gpt-5")
        assert not cd.is_cooled("ch1", "")

    def test_mark_error_still_cools_auth_billing_and_404(self) -> None:
        cd = Cooldowns()
        assert cd.mark_error("ch_auth", "m", AuthError("401", status=401)) > 0
        assert cd.is_cooled("ch_auth", "")

        assert cd.mark_error("ch_bill", "m", BillingError("402", status=402)) > 0
        assert cd.is_cooled("ch_bill", "")

        assert (
            cd.mark_error("ch_404", "m-bad", EndpointNotFoundError("404", status=404))
            > 0
        )
        assert cd.is_cooled("ch_404", "m-bad")
        assert not cd.is_cooled("ch_404", "m-good")

        assert (
            cd.mark_error(
                "ch_429",
                "m-rate",
                RetryableHTTPError("429", status=429, retryable=True),
            )
            > 0
        )
        assert cd.is_cooled("ch_429", "m-rate")

    def test_mark_sweeps_expired_without_deadlock(self) -> None:
        cd = Cooldowns()
        cd._until[("expired_ch", "")] = 0.0  # noqa: SLF001 -- 预置过期条目
        cd.mark("fresh_ch", "m1", 60.0)
        assert ("expired_ch", "") not in cd._until  # noqa: SLF001
        assert cd.is_cooled("fresh_ch", "m1")

    def test_select_route_skips_channel_when_all_models_disabled(self) -> None:
        disabled_ch = ChannelRecord(
            id="ch-disabled",
            name="disabled",
            base_url="https://api.example.com/v1",
            enabled=True,
            models=[ModelEntry(model="m1", enabled=False)],
        )
        assert select_route([disabled_ch], RouteConfig(channel_id="auto")) is None
