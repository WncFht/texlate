"""arxiv_html 链 worker e2e：fetch→DOM chunk→translate→emit DOM+dual.json。"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from _arxivkit import FIXTURE
from conftest import (
    FakeEngine,
    FakeFetcher,
    make_app,
    wait_terminal,
)
from starlette.testclient import TestClient

from texlate.arxiv.cache import SourceCache
from texlate.llm.mock import MockTranslator

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def html_client(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """arxiv_html 路 e2e：``seams.fetch_html`` 缝回 FIXTURE，Mock 翻译。"""
    clean_env.setattr("texlate.pipeline.html.fetch_html", lambda *_a, **_k: FIXTURE)
    app = make_app(
        tmp_path,
        start_worker=True,
        translator_factory=lambda _ctx: MockTranslator(),
        engine_factory=lambda _name: FakeEngine(),
        fetcher=FakeFetcher(b""),
        source_cache=SourceCache(tmp_path / "src-cache"),
    )
    with TestClient(app) as c:
        yield c


class _RealTranslator:
    """非 MockTranslator 的最小真实翻译替身（is_mock 归属回归用）。"""

    model = "deepseek-v4.1-flash"

    def __init__(self) -> None:
        self._inner = MockTranslator()

    async def translate(self, **kwargs: object) -> str:
        return await self._inner.translate(**kwargs)  # type: ignore[arg-type]


def _post_html(client: TestClient, arxiv_id: str = "2401.00009") -> str:
    r = client.post(
        f"/api/arxiv/{arxiv_id}/translate",
        json={"options": {"source": "html"}},
    )
    assert r.status_code == HTTPStatus.ACCEPTED, r.text
    return str(r.json()["task_id"])


class TestArxivHtmlE2E:
    def test_done_artifacts(self, html_client: TestClient) -> None:
        tid = _post_html(html_client)
        snap = wait_terminal(html_client, tid)
        assert snap["status"] == "done"
        arts = snap["artifacts"]
        assert "en_html" in arts
        assert "zh_html" in arts
        assert "dual_json" in arts

    def test_en_zh_dom_anchors(self, html_client: TestClient) -> None:
        """双侧 DOM 带同源 ``data-chunk`` 锚（DomPane PageGeom 契约）。"""
        tid = _post_html(html_client)
        wait_terminal(html_client, tid)
        en = html_client.get(f"/api/files/{tid}/en.html")
        zh = html_client.get(f"/api/files/{tid}/zh.html")
        assert en.status_code == HTTPStatus.OK
        assert zh.status_code == HTTPStatus.OK
        assert 'data-chunk="S1.p1"' in en.text
        assert 'data-chunk="S1.p1"' in zh.text
        # support 块（bibitem/figure）两侧同锚——几何序含它们
        assert 'data-chunk="bib.b1"' in en.text
        assert 'data-chunk="bib.b1"' in zh.text

    def test_zh_dom_swapped(self, html_client: TestClient) -> None:
        """zh 侧译文回插：Mock 中文串进块体，原文句子被替换。"""
        tid = _post_html(html_client)
        wait_terminal(html_client, tid)
        zh = html_client.get(f"/api/files/{tid}/zh.html")
        assert "Item text one." not in zh.text  # 译文替换块内文
        en = html_client.get(f"/api/files/{tid}/en.html")
        assert "Item text one." in en.text  # en 侧保持原文
        # footnote 块只换 .ltx_note_content 子树——mark/触发包装留存
        assert 'class="ltx_note_mark"' in zh.text
        assert 'class="ltx_note_outer"' in zh.text
        assert "Note text here." not in zh.text  # note 体已被译文换掉

    def test_dual_json_dom_shape(self, html_client: TestClient) -> None:
        tid = _post_html(html_client)
        wait_terminal(html_client, tid)
        doc = html_client.get(f"/api/files/{tid}/dual.json").json()
        assert doc["version"] == 1
        assert doc["documents"]["translated"]["pages"] >= 1
        assert doc["documents"]["original"]["version"]
        assert doc["alignment"] == {"kind": "pages"}
        assert doc["chunks"]
        chunk0 = doc["chunks"][0]
        assert {"seq", "src_file", "en", "zh", "kind"} <= set(chunk0)

    def test_reader_dom_view(self, html_client: TestClient) -> None:
        tid = _post_html(html_client)
        wait_terminal(html_client, tid)
        manifest = html_client.get(f"/api/files/{tid}").json()
        zh_sha = manifest["artifacts"]["zh_html"]["sha256"]
        assert zh_sha
        r = html_client.get(f"/api/task/{tid}/reader")
        assert r.status_code == HTTPStatus.OK
        doc = r.json()
        assert doc["view"] == "dom"
        assert (
            doc["documents"]["translated"]["url"]
            == f"/api/files/{tid}/zh.html?version={zh_sha}"
        )

    def test_no_html_source_fault(
        self,
        html_client: TestClient,
        clean_env: pytest.MonkeyPatch,
    ) -> None:
        """``HtmlNotAvailableError`` → ``no_html_source`` fault + retryable=False."""
        from texlate.arxiv.html import HtmlNotAvailableError  # noqa: PLC0415

        def _na(*_a: object, **_k: object) -> str:
            aid = "2401.00010"
            raise HtmlNotAvailableError(aid, status=HTTPStatus.NOT_FOUND)

        clean_env.setattr("texlate.pipeline.html.fetch_html", _na)
        tid = _post_html(html_client, "2401.00010")
        snap = wait_terminal(html_client, tid)
        assert snap["status"] == "fault"
        assert snap["error"]["code"] == "no_html_source"
        assert snap["error"]["retryable"] is False

    def test_explicit_version_preserved_and_cache_key_isolated(
        self,
        html_client: TestClient,
        clean_env: pytest.MonkeyPatch,
    ) -> None:
        """显式 ``vN`` 在 ``arxiv_html`` 拉取与落库时不被 canonical ``v2`` 覆盖，且与不同版本/源隔离。"""
        calls: list[tuple[str, int | None]] = []
        fixture_with_v2 = FIXTURE.replace(
            "<head>",
            '<head><link rel="canonical" href="https://arxiv.org/html/2401.00009v2">',
            1,
        )

        def _fetch(
            base: str, *, version: int | None = None, fetcher: object = None
        ) -> str:
            _ = fetcher
            calls.append((base, version))
            return fixture_with_v2

        clean_env.setattr("texlate.pipeline.html.fetch_html", _fetch)

        tid_v1 = _post_html(html_client, "2401.00009v1")
        snap_v1 = wait_terminal(html_client, tid_v1)
        assert snap_v1["status"] == "done"
        assert snap_v1["arxiv_id"] == "2401.00009v1"
        assert calls == [("2401.00009", 1)]

        # 同论文 v2 与 v1 的 html 任务互不复用
        tid_v2 = _post_html(html_client, "2401.00009v2")
        snap_v2 = wait_terminal(html_client, tid_v2)
        assert snap_v2["status"] == "done"
        assert snap_v2["arxiv_id"] == "2401.00009v2"
        assert tid_v2 != tid_v1
        assert calls == [("2401.00009", 1), ("2401.00009", 2)]

        # 同版本 v1 的 eprint 与 html 任务 cache_key 隔离（另建任务而非复用）
        r_eprint = html_client.post(
            "/api/arxiv/2401.00009v1/translate",
            json={"options": {"source": "eprint"}},
        )
        assert r_eprint.status_code == HTTPStatus.ACCEPTED
        tid_eprint = str(r_eprint.json()["task_id"])
        assert tid_eprint != tid_v1
        wait_terminal(html_client, tid_eprint)
        store = html_client.app.state.store  # type: ignore[attr-defined]
        assert html_client.portal is not None
        rows = html_client.portal.call(
            lambda: [store.get(tid_v1), store.get(tid_v2), store.get(tid_eprint)]
        )
        assert len({r["cache_key"] for r in rows}) == len(rows)

    def test_retry_flips_is_mock_atomically_on_publish(
        self, html_client: TestClient
    ) -> None:
        """mock 任务重试换真实 translator：is_mock 随发布事务翻 0。"""
        tid = _post_html(html_client)
        assert wait_terminal(html_client, tid)["status"] == "done"
        store = html_client.app.state.store  # type: ignore[attr-defined]
        assert html_client.portal.call(lambda: store.get(tid)["is_mock"]) == 1

        runner = html_client.app.state.runner  # type: ignore[attr-defined]
        runner.translator_factory = lambda _ctx: _RealTranslator()
        r = html_client.post(f"/api/task/{tid}/retry", json={})
        assert r.status_code == HTTPStatus.ACCEPTED, r.text
        assert wait_terminal(html_client, tid)["status"] == "done"
        assert html_client.portal.call(lambda: store.get(tid)["is_mock"]) == 0

    def test_published_retry_with_mock_keeps_is_mock_until_publish(
        self, html_client: TestClient, clean_env: pytest.MonkeyPatch
    ) -> None:
        """已发布真实任务以 mock 重试且编译失败：翻译阶段不得提前写 is_mock。"""
        runner = html_client.app.state.runner  # type: ignore[attr-defined]
        runner.translator_factory = lambda _ctx: _RealTranslator()
        tid = _post_html(html_client)
        assert wait_terminal(html_client, tid)["status"] == "done"
        store = html_client.app.state.store  # type: ignore[attr-defined]
        assert html_client.portal.call(lambda: store.get(tid)["is_mock"]) == 0

        runner.translator_factory = lambda _ctx: MockTranslator()

        def _boom(*_a: object, **_k: object) -> object:
            msg = "emit failed"
            raise RuntimeError(msg)

        clean_env.setattr("texlate.server.runner.other.emit_html_artifacts", _boom)
        html_client.portal.call(lambda: store.transition(tid, "partial", force=True))
        r = html_client.post(f"/api/task/{tid}/retry", json={})
        assert r.status_code == HTTPStatus.ACCEPTED, r.text
        snap = wait_terminal(html_client, tid)
        assert snap["status"] == "fault"
        assert snap["published_rev"] == 1
        assert html_client.portal.call(lambda: store.get(tid)["is_mock"]) == 0
