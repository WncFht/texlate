"""单任务选择渠道不改默认路由，失败、重启和重译不能改发其他渠道。"""

from __future__ import annotations

import asyncio
import json
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from conftest import get_row, make_app, mk_api_task, mk_chunk_row
from starlette.testclient import TestClient

from texlate.server.runner import (
    FallbackTranslator,
    RunContext,
    Secrets,
    aclose_translator,
    resolve_translator,
)

if TYPE_CHECKING:
    from pathlib import Path

ARXIV = "2401.00004"
PATH = f"/api/arxiv/{ARXIV}/translate"
REQUEST = {"model": "wire", "options": {"channel_id": "second"}}
DEFAULT = {
    "id": "first",
    "base_url": "https://first.example.org",
    "api_key": "first-secret",
    "models": [{"model": "wire", "reasoning_effort": "high"}],
}
SELECTED = {
    "id": "second",
    "base_url": "https://second.example.org",
    "protocol": "responses",
    "api_key": "second-secret",
    "models": [
        {"model": "alias", "redirect_model": "wire", "reasoning_effort": "high"},
        {"model": "disabled", "enabled": False},
        {"model": "backup"},
    ],
}


def _configure(client: TestClient, **changes: object) -> None:
    client.app.state.runner.channels_store.save(
        [DEFAULT, {**SELECTED, **changes}],
        route={"channel_id": "first", "model": "wire"},
    )


def test_channel_route_and_cache(client: TestClient) -> None:
    _configure(client)
    runner = client.app.state.runner
    tid = mk_api_task(client, ARXIV, **REQUEST)
    row = get_row(client, tid)
    assert row
    assert "second-secret" not in json.dumps(row)
    assert json.loads(row["options_json"])["reasoning_effort"] == "high"
    assert client.get(f"/api/task/{tid}").json()["options"]["channel_id"] == "second"
    sec = runner.secrets[tid]
    assert sec.channel_id == "second"
    assert sec.model == "wire"
    assert sec.base_url == SELECTED["base_url"]
    assert sec.api_key == SELECTED["api_key"]
    assert sec.dialect == "responses"
    tr = resolve_translator(
        data_dir=runner.data_dir,
        run_ctx=RunContext(tid, row, sec, runner.task_dir(tid)),
        options={"retry_model": "backup"},
    )
    assert isinstance(tr, FallbackTranslator)
    assert tr._primary.reasoning_effort == "high"  # noqa: SLF001
    assert not tr._fallbacks  # noqa: SLF001
    asyncio.run(aclose_translator(tr))
    other = mk_api_task(client, ARXIV, model="wire", options={"channel_id": "first"})
    default = mk_api_task(client, ARXIV)
    assert runner.secrets[default].api_key == DEFAULT["api_key"]
    assert runner.channels_store.load().route.channel_id == "first"
    tasks = (tid, other, default)
    assert len({get_row(client, t)["cache_key"] for t in tasks}) == len(tasks)
    assert client.post(PATH, json=REQUEST).status_code == HTTPStatus.CONFLICT


def test_missing_channel_key_requires_original_channel(client: TestClient) -> None:
    _configure(client, api_key="")
    tid = mk_api_task(client, ARXIV, **REQUEST)
    assert get_row(client, tid)["status"] == "needs_auth"
    retry = f"/api/task/{tid}/retry"
    assert client.post(retry).status_code == HTTPStatus.UNAUTHORIZED
    assert (
        client.post(retry, headers={"X-Texlate-Key": "other"}).status_code
        == HTTPStatus.BAD_REQUEST
    )
    _configure(client)
    assert client.post(retry).status_code == HTTPStatus.ACCEPTED
    assert client.app.state.runner.secrets[tid].api_key == SELECTED["api_key"]


def test_local_agent_default_stays_pinned_after_route_change(
    client: TestClient,
) -> None:
    runner = client.app.state.runner
    _configure(
        client,
        preset="local-agent",
        base_url="http://127.0.0.1:19696/v1",
        protocol="openai",
        api_key="local",
        models=[{"model": "codex-local"}, {"model": "claude-local"}],
    )
    runner.channels_store.update_route({"channel_id": "second", "model": "codex-local"})
    tid = mk_api_task(client, ARXIV)
    runner.channels_store.update_route({"channel_id": "first", "model": "wire"})
    restored = runner.pinned_secrets(get_row(client, tid))
    assert restored is not None
    assert (restored.channel_id, restored.model) == ("second", "codex-local")
    explicit = mk_api_task(
        client, ARXIV, model="claude-local", options={"channel_id": "second"}
    )
    assert runner.secrets[explicit].model == "claude-local"


def test_upload_retry_and_retranslate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    result = client.post(
        "/api/upload",
        files={
            "file": (
                "main.tex",
                b"\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n",
            )
        },
        data={"model": "wire", "options": json.dumps(REQUEST["options"])},
    )
    assert result.status_code == HTTPStatus.ACCEPTED
    tid = result.json()["task_id"]
    runner = client.app.state.runner
    store = runner.store
    assert runner.secrets[tid].api_key == SELECTED["api_key"]
    client.portal.call(partial(store.transition, tid, "fault", force=True))
    retry = f"/api/task/{tid}/retry"
    assert (
        client.post(retry, json={"options": {"channel_id": "first"}}).status_code
        == HTTPStatus.BAD_REQUEST
    )
    _configure(client, enabled=False)
    assert client.post(retry).status_code == HTTPStatus.BAD_REQUEST
    assert get_row(client, tid)["status"] == "fault"
    _configure(client, api_key="rotated")
    assert client.post(retry).status_code == HTTPStatus.ACCEPTED
    assert runner.secrets[tid].api_key == "rotated"
    client.portal.call(partial(store.transition, tid, "done", force=True))
    client.portal.call(store.chunks.insert_chunks, tid, [mk_chunk_row(0)])
    captured: list[Secrets] = []
    monkeypatch.setattr(
        runner, "enqueue_retranslate", lambda _id, _seq, sec: captured.append(sec)
    )
    chunk = f"/api/task/{tid}/chunk/0/retranslate"
    assert client.post(chunk).status_code == HTTPStatus.ACCEPTED
    assert captured[0].api_key == "rotated"
    runner.channels_store.save([DEFAULT])
    assert client.post(chunk).status_code == HTTPStatus.BAD_REQUEST
    assert len(captured) == 1


@pytest.mark.parametrize(
    ("channel", "model"),
    [
        ("unknown", "wire"),
        ("auto", "wire"),
        ("", "wire"),
        (None, "wire"),
        ("second", "alias"),
        ("second", "disabled"),
        ("second", ""),
        ("second", "missing"),
    ],
)
def test_invalid_route(client: TestClient, channel: str | None, model: str) -> None:
    _configure(client)
    r = client.post(PATH, json={"options": {"channel_id": channel}, "model": model})
    assert r.status_code == HTTPStatus.BAD_REQUEST
    assert not client.app.state.runner.secrets


@pytest.mark.parametrize(
    "name", ["TEXLATE_BASE_URL", "TEXLATE_MODEL", "TEXLATE_DIALECT"]
)
def test_overrides(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _configure(client)
    for header in ("Key", "Model", "Base-Url", "Dialect"):
        r = client.post(PATH, json=REQUEST, headers={f"X-Texlate-{header}": "auto"})
        assert r.status_code == HTTPStatus.BAD_REQUEST
    monkeypatch.setenv(
        name, "https://example.org" if name == "TEXLATE_BASE_URL" else "auto"
    )
    assert client.post(PATH, json=REQUEST).status_code == HTTPStatus.BAD_REQUEST


def test_server_rejects_selection(server_client: TestClient) -> None:
    r = server_client.post(PATH, json=REQUEST, headers={"X-Texlate-Key": "test"})
    assert r.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.usefixtures("clean_env")
def test_replay_uses_original_route_or_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(make_app(tmp_path)) as client:
        _configure(client)
        tid = mk_api_task(client, ARXIV, **REQUEST)
        other = mk_api_task(
            client, ARXIV, model="wire", options={"channel_id": "first"}
        )
        client.app.state.runner.channels_store.save(
            [
                {**DEFAULT, "base_url": "https://changed.example.org"},
                {**SELECTED, "api_key": "new-secret"},
            ],
            route={"channel_id": "first", "model": "wire"},
        )
    calls: list[tuple[str, str]] = []

    async def fake_run(
        _runner: object,
        task_id: str,
        _row: object,
        secrets: Secrets,
        *_args: object,
        **_kw: object,
    ) -> None:
        calls.append((task_id, secrets.api_key))

    monkeypatch.setattr("texlate.server.runner.core.run_tex_or_share", fake_run)
    with TestClient(make_app(tmp_path, start_worker=True)) as client:
        client.portal.call(client.app.state.runner._queue.join)  # noqa: SLF001
        assert calls == [(tid, "new-secret")]
        assert get_row(client, other)["status"] == "fault"
