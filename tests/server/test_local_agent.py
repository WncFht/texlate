"""仅用临时渠道文件和模拟的 CLI 输出验证本机适配。"""

from __future__ import annotations

import json
from http import HTTPStatus
from importlib import import_module
from pathlib import Path
from runpy import run_path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from texlate.channels.store import ChannelStore

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "macos"
CHAT = "/v1/chat/completions"


@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return import_module("codex_translate")


@pytest.mark.parametrize(
    ("model", "command", "payload"),
    [
        ("codex-local", "codex", {"type": "turn.completed"}),
        ("claude-local", "claude", {"result": "译文"}),
        (
            "agy-local",
            "agy",
            {"event": "result", "result": {"status": "SUCCESS", "response": "译文"}},
        ),
        ("zcode-local", "node", {"response": "译文"}),
    ],
)
def test_cli_dispatch(
    bridge: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    command: str,
    payload: dict,
) -> None:
    monkeypatch.setattr(bridge, "installed", lambda _: True)
    spawn = AsyncMock()
    monkeypatch.setattr(bridge.asyncio, "create_subprocess_exec", spawn)
    proc = spawn.return_value
    proc.returncode = 0

    def respond(stdin: bytes) -> tuple[bytes, bytes]:
        argv = spawn.await_args.args
        assert argv[0] == command
        if command == "codex":
            assert argv[1] == "exec"
            assert {"-m", "--model", model}.isdisjoint(argv)
            Path(argv[argv.index("-o") + 1]).write_text("译文", encoding="utf-8")
        if command == "agy":
            prompt = json.loads(stdin)["message"]["content"]
        elif command == "node":
            prompt = argv[argv.index("--prompt") + 1]
        else:
            prompt = stdin.decode()
        assert "原文" in prompt
        return json.dumps(payload).encode(), b""

    proc.communicate.side_effect = respond
    with TestClient(bridge.app) as client:
        res = client.post(
            CHAT,
            json={"model": model, "messages": [{"role": "user", "content": "原文"}]},
        )
    assert res.status_code == HTTPStatus.OK
    assert res.json()["model"] == model
    assert res.json()["choices"][0]["message"]["content"] == "译文"
    spawn.assert_awaited_once()


def test_missing_runner_does_not_call_another_cli(
    bridge: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bridge, "installed", lambda name: name == "claude")
    spawn = AsyncMock()
    monkeypatch.setattr(bridge.asyncio, "create_subprocess_exec", spawn)
    with TestClient(bridge.app) as client:
        models = client.get("/v1/models").json()["data"]
        assert [item["id"] for item in models] == ["claude-local"]
        res = client.post(CHAT, json={"model": "codex-local", "messages": []})
        assert res.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        res = client.post(CHAT, json={"model": "unknown", "messages": []})
        assert res.status_code == HTTPStatus.NOT_FOUND
    spawn.assert_not_awaited()


@pytest.fixture
def install_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[Path, list[str]], None]:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return run_path(str(SCRIPTS / "install.py"))["add_local_channel"]


def test_install_preserves_existing_default(
    tmp_path: Path,
    install_channel: Callable[[Path, list[str]], None],
) -> None:
    store = ChannelStore(tmp_path)
    store.save(
        [
            {
                "id": "user",
                "base_url": "https://example.org",
                "models": [{"model": "chosen"}],
                "api_key": "example",
            }
        ],
        route={"channel_id": "user", "model": "chosen"},
    )
    before = store.path.read_bytes()
    install_channel(tmp_path, ["codex-local"])
    assert store.path.read_bytes() == before


def test_install_only_defaults_to_available_codex(
    tmp_path: Path,
    install_channel: Callable[[Path, list[str]], None],
) -> None:
    store = ChannelStore(tmp_path)
    install_channel(tmp_path, [])
    assert not store.path.exists()
    install_channel(tmp_path, ["claude-local", "codex-local"])
    saved = store.load()
    assert saved.route.channel_id == saved.channels[0].id
    assert saved.route.model == "codex-local"
    assert [m.model for m in saved.channels[0].models] == [
        "claude-local",
        "codex-local",
    ]

    other = tmp_path / "other"
    install_channel(other, ["claude-local"])
    assert ChannelStore(other).resolve_route() is None
