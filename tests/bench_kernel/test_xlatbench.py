"""Exercise the fixed-model benchmark through ChatClient without a live gateway."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import httpx
import pytest
from kernel import paid
from specs import _shared, xlatbench

if TYPE_CHECKING:
    from collections.abc import Iterator

    Gateway = tuple[_shared.GatewayChat, list[dict], list[httpx.Response]]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gateway]:
    calls = []
    replies = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return replies.pop(0)

    # A nested pump.run on cold start fails immediately instead of hanging.
    with asyncio.Runner() as runner:
        monkeypatch.setattr(_shared, "_Pump", lambda: runner)
        http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: http)
        try:
            yield _shared.GatewayChat("https://test.invalid/v1"), calls, replies
        finally:
            runner.run(http.aclose())


def test_cold_start_rescues_same_model_with_stream(gateway: Gateway) -> None:
    cli, calls, replies = gateway
    replies.extend(
        [
            httpx.Response(502),
            httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"译"},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n",
            ),
        ]
    )
    result = xlatbench._wire_call(cli, "fixed", [])  # noqa: SLF001
    assert result["text"] == "译"
    assert result["via_stream"]
    assert [(c["model"], c.get("stream", False)) for c in calls] == [
        ("fixed", False),
        ("fixed", True),
    ]


@pytest.mark.usefixtures("broot")
def test_truncations_metered_before_retry_and_judgment(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli, calls, replies = gateway
    for text in ("", "你好"):
        replies.append(
            httpx.Response(
                200,
                json={
                    "model": "fixed",
                    "choices": [
                        {"message": {"content": text}, "finish_reason": "length"}
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        )
    rows = []
    ctx = SimpleNamespace(
        idc="S1",
        arm="fixed",
        variant="r1@v1",
        cell={"params": {"src": "Hello"}},
        params={"gap_s": 7, "max_tokens": 20, "retry_max_tokens": 40},
        emit=rows.append,
    )
    factory = paid.GatewayFactory(lambda: cli, prices={"in": 1, "out": 2})
    session = factory.session(ctx)
    ctx.gateway = lambda: session
    sleeps = []
    monkeypatch.setattr(
        xlatbench,
        "time",
        SimpleNamespace(
            monotonic=lambda: sum(sleeps),
            sleep=sleeps.append,
        ),
    )
    try:
        assert xlatbench._xlat(ctx) in {"ok", "partial"}  # noqa: SLF001
    finally:
        session.release_claim()
    assert [call["max_tokens"] for call in calls] == [20, 40]
    assert factory.meter.spent() == 2 * (10 + 2 * 5)
    (row,) = rows
    assert row["seconds"] == ctx.params["gap_s"]
    assert row["retried_32k"]
    assert not row["unmetered"]
    assert row["zh"] == "你好"
    assert row["finish"] == "length"
    assert (row["tok_in"], row["tok_out"]) == (10, 5)
