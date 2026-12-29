"""固定模型不会在失败时将原文发往备用模型或渠道。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from texlate.channels.routing import Cooldowns, select_route
from texlate.channels.schema import ChannelRecord, ModelEntry, RouteConfig
from texlate.channels.store import ChannelStore
from texlate.server.runner import RunContext, Secrets, resolve_translator, translators
from texlate.xlat.client import AuthError, ChatClient

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("model", ["hy-mt3-1.8b", "deepseek/deepseek-v4.1-flash"])
def test_pinned_model_never_falls_back(
    model: str,
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def no_arms(*_args: object, **_kwargs: object) -> None:
        pytest.fail("tried to resolve cloud fallback")

    async def fail(
        _client: ChatClient, wire: str, *_args: object, **_kwargs: object
    ) -> None:
        calls.append(wire)
        msg = "denied"
        raise AuthError(msg)

    monkeypatch.setattr(translators, "_channel_arms", no_arms)
    monkeypatch.setattr(ChatClient, "chat", fail)
    secrets = Secrets(api_key="local", model=model, base_url="http://127.0.0.1:19696")
    tr = resolve_translator(
        data_dir=tmp_path,
        run_ctx=RunContext("t_test", {}, secrets, tmp_path),
        options={"retry_model": "another", "auto_glossary": True},
    )
    if model.startswith("hy-"):
        assert getattr(tr, "auto_glossary_fn", None) is None
    with pytest.raises(AuthError):
        asyncio.run(
            tr.translate(system="", user="source", temperature=0, max_tokens=200)
        )
    assert calls == [model]


def test_queued_local_task_cannot_follow_new_cloud_route(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    secrets = Secrets(
        model="hy-mt3-1.8b",
        base_url="https://api.example.org/v1",
        api_key="test",
        channel_id="cloud",
    )
    with pytest.raises(AuthError, match="切换回原翻译渠道"):
        resolve_translator(
            data_dir=tmp_path,
            run_ctx=RunContext("t_test", {}, secrets, tmp_path),
            options={},
        )


def test_local_route_does_not_select_cloud_during_cooldown() -> None:

    model = "hy-mt3-1.8b"
    local = ChannelRecord(
        id="local",
        name="local",
        base_url="http://127.0.0.1:19696/v1",
        models=[ModelEntry(model=model)],
    )
    cloud = ChannelRecord(
        id="cloud",
        name="cloud",
        base_url="https://api.example.org/v1",
        models=[ModelEntry(model="flash")],
    )
    cooldowns = Cooldowns()
    route = RouteConfig(channel_id="auto", model=model)
    channels = [cloud, local]
    chosen = select_route(channels, route, active_cooldowns=cooldowns)
    assert chosen is not None
    assert chosen.channel.id == "local"
    cooldowns.mark("local", "", 60)
    assert select_route(channels, route, active_cooldowns=cooldowns) is None


def test_local_agent_requires_selection_and_never_switches_cli(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    agent = ChannelRecord(
        id="agent",
        preset="local-agent",
        base_url="http://127.0.0.1:19696/v1",
        api_key="local",
        models=[ModelEntry(model="codex-local"), ModelEntry(model="claude-local")],
    )
    cloud = ChannelRecord(
        id="cloud",
        base_url="https://example.org",
        api_key="test",
        models=[ModelEntry(model="primary"), ModelEntry(model="secondary")],
    )
    channels = [agent, cloud]
    cd = Cooldowns()
    route = select_route(channels, RouteConfig(), active_cooldowns=cd)
    assert route is not None
    assert route.channel.id == "cloud"
    cd.mark("agent", "claude-local", 60)
    pinned = RouteConfig(channel_id="agent", model="claude-local")
    assert select_route(channels, pinned, active_cooldowns=cd) is None

    ChannelStore(tmp_path).save(channels)
    for ch, retry_model, expected in (
        (agent, "claude-local", []),
        (cloud, "", ["secondary"]),
    ):
        secret = Secrets(
            channel_id=ch.id,
            base_url=ch.base_url,
            model=ch.models[0].model,
            api_key=ch.api_key,
        )
        tr = resolve_translator(
            data_dir=tmp_path,
            run_ctx=RunContext("t_test", {}, secret, tmp_path),
            options={"retry_model": retry_model},
        )
        assert isinstance(tr, translators.FallbackTranslator)
        assert [arm.model for arm in tr._fallbacks] == expected  # noqa: SLF001
        asyncio.run(tr.aclose())
