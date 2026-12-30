"""选择性 GZip 出站压缩中间件与 ``GET /api/tasks`` 错误摘要截断测试。"""

from __future__ import annotations

from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from conftest import mk_api_task, reg_artifact
from fastapi import FastAPI
from fastapi.responses import Response
from starlette.testclient import TestClient

from texlate.server.http import SelectiveGZipMiddleware

if TYPE_CHECKING:
    from starlette.types import ASGIApp

ARXIV = "2401.00021"
_TASK_COUNT = 10
_ERROR_MSG_MAX = 300


def _make_pdf_bytes(size: int = 4096) -> bytes:
    """构造可压缩、长度 >= ``size`` 的伪 PDF 载荷，用于验证不会被 GZip 压缩。"""
    header = b"%PDF-1.4\n"
    return header + (b"0123456789ABCDEF\n" * ((size // 17) + 1))[: size - len(header)]


class TestSelectiveGZip:
    def test_pdf_full_response_not_gzipped_keeps_accept_ranges(
        self, client: TestClient
    ) -> None:
        tid = mk_api_task(client, ARXIV)
        payload = _make_pdf_bytes(4096)
        reg_artifact(client, tid, "zh_pdf", "zh.pdf", payload)

        r = client.get(
            f"/api/files/{tid}/zh.pdf",
            headers={"Accept-Encoding": "gzip"},
        )
        assert r.status_code == HTTPStatus.OK
        assert r.headers["content-type"] == "application/pdf"
        assert "content-encoding" not in r.headers
        assert r.headers.get("accept-ranges") == "bytes"
        assert r.headers.get("content-length") == str(len(payload))
        assert r.content == payload

    def test_pdf_range_response_206_not_gzipped(self, client: TestClient) -> None:
        tid = mk_api_task(client, ARXIV)
        payload = _make_pdf_bytes(4096)
        reg_artifact(client, tid, "zh_pdf", "zh.pdf", payload)

        r = client.get(
            f"/api/files/{tid}/zh.pdf",
            headers={"Range": "bytes=0-63", "Accept-Encoding": "gzip"},
        )
        assert r.status_code == HTTPStatus.PARTIAL_CONTENT
        assert "content-encoding" not in r.headers
        assert r.headers.get("content-range") == f"bytes 0-63/{len(payload)}"
        assert r.headers.get("accept-ranges") == "bytes"
        assert r.headers.get("content-length") == "64"
        assert r.content == payload[:64]

    def test_json_tasks_list_still_gzipped(self, client: TestClient) -> None:
        for i in range(_TASK_COUNT):
            mk_api_task(client, f"2401.{i:05d}")

        r = client.get("/api/tasks", headers={"Accept-Encoding": "gzip"})
        assert r.status_code == HTTPStatus.OK
        assert r.headers["content-type"].startswith("application/json")
        assert r.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in r.headers.get("vary", "").lower()
        assert len(r.json()["tasks"]) == _TASK_COUNT

    def test_sse_stream_not_gzipped(self, client: TestClient) -> None:
        tid = mk_api_task(client, ARXIV, headers={"X-Texlate-Key": "sk-test"})
        bus = client.app.state.bus
        client.portal.call(
            partial(client.app.state.store.transition, tid, "done", force=True)
        )
        # seq=1 为锚点；Last-Event-ID=1 确定性重放超阈值 stage 与 done，验证跳过 GZip。
        client.portal.call(partial(bus.publish, tid, "stage", {"stage": "init"}))
        client.portal.call(
            partial(bus.publish, tid, "stage", {"stage": "parsing", "pad": "x" * 2048})
        )
        client.portal.call(partial(bus.publish, tid, "done", {"status": "done"}))
        with client.stream(
            "GET",
            f"/api/task/{tid}",
            headers={
                "Accept": "text/event-stream",
                "Accept-Encoding": "gzip",
                "Last-Event-ID": "1",
            },
        ) as r:
            assert r.status_code == HTTPStatus.OK
            assert r.headers["content-type"].startswith("text/event-stream")
            assert "content-encoding" not in r.headers
            events = [ln[7:] for ln in r.iter_lines() if ln.startswith("event:")]
        assert events == ["snapshot", "stage", "done"]

    @pytest.mark.parametrize(
        ("media_type", "expect_gzip"),
        [
            ("application/pdf", False),
            ("application/zip", False),
            ("application/gzip", False),
            ("application/x-gzip", False),
            ("application/x-tar", False),
            ("application/octet-stream", False),
            ("text/event-stream; charset=utf-8", False),
            ("image/png", False),
            ("image/webp", False),
            ("font/woff2", False),
            ("audio/mpeg", False),
            ("video/mp4", False),
            ("image/svg+xml", True),
            ("image/svg+xml; charset=utf-8", True),
            ("text/html; charset=utf-8", True),
            ("text/css", True),
            ("application/javascript", True),
            ("application/json", True),
        ],
    )
    def test_mime_selection_and_range_bypass(
        self,
        media_type: str,
        expect_gzip: bool,  # noqa: FBT001 -- pytest parametrize 注入布尔参数
    ) -> None:
        mini = FastAPI()
        body = b"a" * 2048

        @mini.get("/item")
        async def item() -> Response:
            return Response(content=body, media_type=media_type)

        wrapped: ASGIApp = SelectiveGZipMiddleware(mini, minimum_size=1000)
        with TestClient(wrapped) as c:
            r = c.get("/item", headers={"Accept-Encoding": "gzip"})
            assert r.status_code == HTTPStatus.OK
            if expect_gzip:
                assert r.headers.get("content-encoding") == "gzip"
            else:
                assert "content-encoding" not in r.headers
            assert r.content == body

            # 携带 Range 头时（大小写不敏感）即使 MIME 可压缩也须旁路 GZip。
            r_range = c.get(
                "/item", headers={"Accept-Encoding": "gzip", "rAnGe": "bytes=0-9"}
            )
            assert r_range.status_code == HTTPStatus.OK
            assert "content-encoding" not in r_range.headers

    def test_head_and_bodyless_statuses_bypass_gzip(self) -> None:
        mini = FastAPI()
        body = b"a" * 2048

        @mini.get("/item")
        @mini.head("/item")
        async def item() -> Response:
            return Response(content=body, media_type="text/plain")

        @mini.get("/no-content")
        async def no_content() -> Response:
            return Response(status_code=HTTPStatus.NO_CONTENT)

        @mini.get("/not-modified")
        async def not_modified() -> Response:
            return Response(status_code=HTTPStatus.NOT_MODIFIED)

        wrapped: ASGIApp = SelectiveGZipMiddleware(mini, minimum_size=1000)
        with TestClient(wrapped) as c:
            r_head = c.head("/item", headers={"Accept-Encoding": "gzip"})
            assert r_head.status_code == HTTPStatus.OK
            assert "content-encoding" not in r_head.headers
            assert r_head.headers.get("content-length") == str(len(body))

            r_204 = c.get("/no-content", headers={"Accept-Encoding": "gzip"})
            assert r_204.status_code == HTTPStatus.NO_CONTENT
            assert "content-encoding" not in r_204.headers

            r_304 = c.get("/not-modified", headers={"Accept-Encoding": "gzip"})
            assert r_304.status_code == HTTPStatus.NOT_MODIFIED
            assert "content-encoding" not in r_304.headers


class TestTasksListErrorTruncation:
    def test_list_truncates_oversized_error_message_keeps_snapshot_full(
        self, client: TestClient
    ) -> None:
        tid = mk_api_task(client, ARXIV)
        full_msg = "E" * 250 + "MIDDLE" + "Z" * 20000
        err = {
            "code": "compile",
            "message": full_msg,
            "retryable": True,
            "reject_at": "xelatex",
        }
        client.portal.call(
            partial(
                client.app.state.store.transition,
                tid,
                "fault",
                force=True,
                error=err,
            )
        )

        list_items = client.get("/api/tasks", params={"status": "fault"}).json()[
            "tasks"
        ]
        assert len(list_items) == 1
        list_err = list_items[0]["error"]
        assert list_err["code"] == "compile"
        assert list_err["retryable"] is True
        assert list_err["reject_at"] == "xelatex"
        assert list_err["message"] == full_msg[:_ERROR_MSG_MAX] + "…"
        assert len(list_err["message"]) == _ERROR_MSG_MAX + 1

        snap_err = client.get(f"/api/task/{tid}").json()["error"]
        assert snap_err == err

    def test_list_keeps_exact_300_char_error_message(self, client: TestClient) -> None:
        tid = mk_api_task(client, ARXIV)
        exact_msg = "x" * 300
        client.portal.call(
            partial(
                client.app.state.store.transition,
                tid,
                "fault",
                force=True,
                error={"code": "compile", "message": exact_msg, "retryable": False},
            )
        )

        list_err = client.get("/api/tasks", params={"status": "fault"}).json()["tasks"][
            0
        ]["error"]
        assert list_err["message"] == exact_msg
