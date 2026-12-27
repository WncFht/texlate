"""本机模型历史按上游模型归因及隔离。"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.testclient import TestClient


def _configure(client: TestClient, *ids: str) -> None:
    channels = [
        {
            "id": cid,
            "base_url": "https://api.deepseek.com",
            "models": [{"model": "alias", "redirect_model": "wire"}],
        }
        for cid in ids
    ]
    result = client.put("/api/channels", json={"channels": channels})
    assert result.status_code == HTTPStatus.OK, result.text


def _sample(client: TestClient, tid: str, *, cid: str = "", **fields: object) -> None:
    store = client.app.state.store
    config = {"base_url": "https://api.deepseek.com/v1/", "model": "wire"}
    if cid:
        config["channel_id"] = cid
    store.tasks.create_task(
        task_id=tid, kind="arxiv", target_lang="zh-CN", model="wire", config=config
    )
    data = {"started_at": 10, "finished_at": 20, "status": "done", **fields}
    store.tasks.update_fields(tid, **data)
    if data["status"] != "failed":
        store.usage.record_usage(
            tid,
            model="wire",
            calls=5,
            prompt_tokens=30,
            completion_tokens=60,
            latency_s=6,
            truncated_calls=1,
            by_stage={"retry": {"calls": 2}},
        )
        for kind in ("dual_json", "zh_html"):
            store.files.put_file(tid, kind, kind)


def test_runtime_attribution(client: TestClient) -> None:
    _configure(client, "ch-a")

    def seed() -> None:
        _sample(client, "default", status="partial")
        _sample(
            client,
            "pin",
            cid="ch-a",
            status="failed",
            finished_at=30,
            error_json='{"code":"provider_auth"}',
        )
        _sample(client, "preflight", status="failed", error_json='{"code":"parse"}')
        _sample(client, "import", started_at=None)
        _sample(client, "mock", is_mock=1)
        _sample(client, "other", tenant="other")
        _sample(client, "header", auth_source="header")
        _sample(client, "removed", cid="deleted")
        _sample(
            client,
            "moved",
            config_json='{"channel_id":"ch-a","base_url":"https://old.example"}',
        )
        _sample(client, "no-usage")
        client.app.state.store.conn.execute(
            "DELETE FROM task_usage WHERE task_id='no-usage'"
        )
        _sample(client, "fallback", options_json='{"served_by":{"another":1}}')
        _sample(client, "switched")
        client.app.state.store.events.append_event(
            "switched", "warning", {"code": "channel_fallback"}
        )

    client.portal.call(seed)
    result = client.get("/api/channels/runtime").json()
    assert result == {
        "limit": 20,
        "models": [
            {
                "channel_id": "ch-a",
                "model": "wire",
                "tasks": 2,
                "readable": 1,
                "failed": 1,
                "avg_duration_s": 15,
                "calls": 5,
                "retries": 2,
                "truncated_calls": 1,
                "last_success_at": 20,
                "last_failure_at": 30,
            }
        ],
    }
    _configure(client, "ch-a", "ch-b")
    (pinned,) = client.get("/api/channels/runtime").json()["models"]
    assert pinned["channel_id"] == "ch-a"
    assert pinned["tasks"] == pinned["failed"] == 1
    assert pinned["last_success_at"] is None


def test_runtime_limit_per_model(client: TestClient) -> None:
    _configure(client, "ch-a", "ch-b")
    assert client.get("/api/channels/runtime").json()["models"] == []

    def seed() -> None:
        _sample(client, "old", cid="ch-b")
        for i in range(21):
            _sample(client, f"task-{i}", cid="ch-a", finished_at=30 + i)

    client.portal.call(seed)
    recent, older = client.get("/api/channels/runtime").json()["models"]
    assert (recent["tasks"], recent["last_success_at"], recent["avg_duration_s"]) == (
        20,
        50,
        30.5,
    )
    assert older["channel_id"] == "ch-b"
    assert older["tasks"] == 1


def test_runtime_server_gate(server_client: TestClient) -> None:
    assert (
        server_client.get("/api/channels/runtime").status_code == HTTPStatus.FORBIDDEN
    )
