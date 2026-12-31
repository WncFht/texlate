"""Retry engine-switch preservation, ``share.zip`` artifact registration, and chunk retranslate.

- ``POST /api/task/{id}/retry`` body ``options.engine`` ≠ 上轮持久化的
  ``engine_resolved`` → 保留引擎无关的 ``base/`` 与已译 chunks，清 ``engine_resolved``；
  换 ``main`` 或 ``mock_run`` 则清 ``base/``+``builds/``+派生产物并重置 ``published_rev``。
- ``POST /api/task/{id}/share/pack`` 成功后 ``tasks/{id}/share.zip``
  落盘 + files 登记 ``share_zip`` → manifest/下载路由可达。
- ``POST /api/task/{id}/chunk/{seq}/retranslate``：202 入队 + 守卫
  矩阵（非 done/partial 409、未知任务/seq 404、header 源缺 key 401）。
"""

from __future__ import annotations

import json
import zipfile
from http import HTTPStatus
from typing import TYPE_CHECKING

from conftest import make_zip, mk_chunk_row

from texlate.server.routers import share
from texlate.server.store import new_task_id

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from starlette.testclient import TestClient

    from texlate.pipeline.share import ShareManifest
    from texlate.server.store import Store

ARXIV = "2401.00001"


class TestRetryEngineWipe:
    """``options.engine`` ≠ ``engine_resolved`` → 换 main 同档清废。"""

    def _seed(
        self,
        client: TestClient,
        store: Store,
        tmp_path: Path,
        *,
        published_engine: str | None = "hjfy-pdflatex",
    ) -> tuple[str, Path]:
        """fault 任务 + published_engine + chunks + 目录 + 产物行/磁盘件。"""
        tid = new_task_id()

        async def setup() -> None:
            store.create_task(
                task_id=tid,
                kind="arxiv",
                target_lang="zh-CN",
                model="m",
                arxiv_id=ARXIV,
            )
            store.tasks.update_fields(
                tid, main_tex="main.tex", published_engine=published_engine
            )
            store.chunks.insert_chunks(tid, [mk_chunk_row(0), mk_chunk_row(1)])
            store.transition(tid, "fault", force=True, error={"code": "compile"})

        client.portal.call(setup)
        tdir = tmp_path / "data" / "tasks" / tid
        for d in ("src", "base", "zh", "build-en", "build-zh"):
            (tdir / d).mkdir(parents=True)

        async def register() -> None:
            for kind, name in (
                ("src_tar", "src.tar"),
                ("en_pdf", "en.pdf"),
                ("zh_pdf", "zh.pdf"),
            ):
                (tdir / name).write_bytes(b"old")
                store.files.put_file(tid, kind, name, data_dir=tdir)

        client.portal.call(register)
        return tid, tdir

    def test_engine_change_wipes(self, client: TestClient, tmp_path: Path) -> None:
        """tectonic → xelatex：chunks/目录/派生产物与换 main 同档抹除。"""
        store = client.app.state.store
        tid, tdir = self._seed(client, store, tmp_path)
        r = client.post(
            f"/api/task/{tid}/retry", json={"options": {"engine": "xelatex"}}
        )
        assert r.status_code == HTTPStatus.ACCEPTED, r.text

        async def inspect() -> None:
            # Phase 4 engine-agnostic base/: engine switch preserves chunks & base/ (zero re-translation!)
            assert len(store.all_chunks(tid)) == 2  # noqa: PLR2004 -- 两块种子保留免重译
            assert store.files.file_record(tid, "src_tar") is not None
            assert store.get(tid)["status"] == "queued"
            opts = json.loads(str(store.get(tid)["options_json"]))
            assert opts["engine"] == "xelatex"
            assert "engine_resolved" not in opts

        client.portal.call(inspect)
        assert (tdir / "base").is_dir()
        assert (tdir / "src.tar").is_file()
        assert (tdir / "src").is_dir()

    def test_same_engine_keeps(self, client: TestClient, tmp_path: Path) -> None:
        """显式带与 resolved 同值的 engine → 一切保留。"""
        store = client.app.state.store
        tid, tdir = self._seed(client, store, tmp_path)
        r = client.post(
            f"/api/task/{tid}/retry", json={"options": {"engine": "hjfy-pdflatex"}}
        )
        assert r.status_code == HTTPStatus.ACCEPTED, r.text

        async def inspect() -> None:
            assert len(store.all_chunks(tid)) == 2  # noqa: PLR2004 -- 两块种子
            assert store.files.file_record(tid, "zh_pdf") is not None

        client.portal.call(inspect)
        assert (tdir / "zh.pdf").is_file()
        assert (tdir / "base").is_dir()

    def test_no_engine_keeps(self, client: TestClient, tmp_path: Path) -> None:
        """body 不带 engine → 一切保留。"""
        store = client.app.state.store
        tid, tdir = self._seed(client, store, tmp_path)
        r = client.post(f"/api/task/{tid}/retry", json={})
        assert r.status_code == HTTPStatus.ACCEPTED, r.text

        async def inspect() -> None:
            assert len(store.all_chunks(tid)) == 2  # noqa: PLR2004 -- 两块种子
            assert store.files.file_record(tid, "zh_pdf") is not None

        client.portal.call(inspect)
        assert (tdir / "base").is_dir()

    def test_engine_without_resolved_wipes(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """上轮未落 ``published_engine``（从未跑到编译）→ 显式 engine 保留已译块切换引擎。"""
        store = client.app.state.store
        tid, tdir = self._seed(client, store, tmp_path, published_engine=None)
        r = client.post(
            f"/api/task/{tid}/retry", json={"options": {"engine": "xelatex"}}
        )
        assert r.status_code == HTTPStatus.ACCEPTED, r.text

        async def inspect() -> None:
            # Phase 4: engine-agnostic base/ preserves translated chunks across engine switches
            assert len(store.all_chunks(tid)) == 2  # noqa: PLR2004 -- 两块种子保留免重译
            opts = json.loads(str(store.get(tid)["options_json"]))
            assert opts["engine"] == "xelatex"
            assert "engine_resolved" not in opts

        client.portal.call(inspect)
        assert (tdir / "base").is_dir()

    def test_retry_engine_auto_keeps_chunks(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """Bug 5 回归：retry 传 ``engine='auto'`` 不清盘（无论是否已落 published_engine）。"""
        store = client.app.state.store
        for resolved in ("hjfy-pdflatex", None):
            tid, tdir = self._seed(client, store, tmp_path, published_engine=resolved)
            r = client.post(
                f"/api/task/{tid}/retry", json={"options": {"engine": "auto"}}
            )
            assert r.status_code == HTTPStatus.ACCEPTED, r.text

            async def inspect(tid: str = tid) -> None:
                assert len(store.all_chunks(tid)) == 2  # noqa: PLR2004 -- 两块种子
                assert store.files.file_record(tid, "zh_pdf") is not None

            client.portal.call(inspect)
            assert (tdir / "zh.pdf").is_file()
            assert (tdir / "base").is_dir()


class TestShareZipArtifact:
    """``POST share/pack`` → ``tasks/{id}/share.zip`` 镜像 + ``share_zip`` 登记。"""

    def _seed_done(self, client: TestClient, tmp_path: Path) -> tuple[str, Path]:
        """done 任务 + ``REQUIRED_ARTIFACTS``（zh-src.zip + dual.json）。"""
        store = client.app.state.store
        tid = new_task_id()

        async def setup() -> None:
            store.create_task(
                task_id=tid,
                kind="arxiv",
                target_lang="zh-CN",
                model="m",
                arxiv_id=ARXIV,
            )
            store.transition(tid, "done", force=True)

        client.portal.call(setup)
        tdir = tmp_path / "data" / "tasks" / tid
        tdir.mkdir(parents=True)
        (tdir / "zh-src.zip").write_bytes(
            make_zip({"main.tex": "\\documentclass{article}"})
        )
        (tdir / "dual.json").write_text('{"chunks": []}', encoding="utf-8")
        return tid, tdir

    def test_pack_registers_share_zip(self, client: TestClient, tmp_path: Path) -> None:
        store = client.app.state.store
        tid, tdir = self._seed_done(client, tmp_path)
        r = client.post(f"/api/task/{tid}/share/pack")
        assert r.status_code == HTTPStatus.OK, r.text
        body = r.json()
        assert body["share_key"]
        assert body["url"].endswith(".share.zip")

        assert (tdir / "share.zip").is_file()

        async def inspect() -> None:
            rec = store.files.file_record(tid, "share_zip")
            assert rec is not None
            assert rec["path"] == "share.zip"
            assert rec["bytes"] == (tdir / "share.zip").stat().st_size

        client.portal.call(inspect)

        manifest = client.get(f"/api/files/{tid}").json()["artifacts"]
        assert manifest["share_zip"]["url"] == f"/api/files/{tid}/share.zip"

        dl = client.get(f"/api/files/{tid}/share.zip")
        assert dl.status_code == HTTPStatus.OK
        assert dl.headers["content-type"] == "application/zip"

    def test_pack_tracks_published_revision(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """重译发布后旧包立即失效，即使共享键未变，再打包也必须读取新版。"""
        store = client.app.state.store
        tid, tdir = self._seed_done(client, tmp_path)
        endpoint = f"/api/task/{tid}/share/pack"

        async def publish(rev: int) -> None:
            row = store.get(tid)
            store.publish_revision(
                tid,
                rev,
                "xelatex",
                {"dual_json": f"dual-{rev}.json", "zh_src_zip": "zh-src.zip"},
                data_dir=tdir,
                retranslate=rev > 1,
                execution_no=row["execution_no"] if rev > 1 else None,
                is_mock=False,
            )

        (tdir / "dual-1.json").write_bytes(b'{"rev":1}')
        client.portal.call(publish, 1)

        async def set_key() -> None:
            store.tasks.update_fields(tid, cache_key="original")

        client.portal.call(set_key)
        first = client.post(endpoint)
        assert first.status_code == HTTPStatus.OK
        assert client.portal.call(store.files.file_record, tid, "share_zip")["rev"] == 1

        (tdir / "dual-2.json").write_bytes(b'{"rev":2}')
        client.portal.call(publish, 2)
        assert client.portal.call(store.get, tid)["cache_key"] is None
        assert (
            client.get(f"/api/files/{tid}/share.zip").status_code
            == HTTPStatus.NOT_FOUND
        )
        second = client.post(endpoint)
        assert second.json()["share_key"] == first.json()["share_key"]
        with zipfile.ZipFile(tdir / "share.zip") as bundle:
            assert bundle.read("dual.json") == b'{"rev":2}'
        assert client.post(endpoint).json() == second.json()

    def test_pack_keeps_its_own_zip_when_same_key_is_overwritten(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """模拟另一任务在发布后、镜像登记前覆盖同名包。初次打包和再打包均须交付本任务内容。"""
        tid, root = self._seed_done(client, tmp_path)
        _, other = self._seed_done(client, tmp_path)
        (root / "dual.json").write_bytes(b'{"task":"A"}')
        (other / "dual.json").write_bytes(b'{"task":"B"}')
        publish = share.share_pack_publish

        def overwrite(
            work_dir: Path,
            manifest: dict[str, object],
            out_dir: Path,
            *,
            artifact_paths: dict[str, Path] | None,
            mirror_path: Path,
        ) -> tuple[Path, ShareManifest]:
            result = publish(
                work_dir,
                manifest,
                out_dir,
                artifact_paths=artifact_paths,
                mirror_path=mirror_path,
            )
            publish(other, manifest, out_dir)
            return result

        endpoint = f"/api/task/{tid}/share/pack"
        monkeypatch.setattr(share, "share_pack_publish", overwrite)
        for _ in range(2):
            response = client.post(endpoint)
            assert response.status_code == HTTPStatus.OK, response.text
            assert response.json()["bytes"] == (root / "share.zip").stat().st_size
            with zipfile.ZipFile(root / "share.zip") as bundle:
                assert bundle.read("dual.json") == b'{"task":"A"}'
            monkeypatch.setattr(share, "share_pack_publish", publish)

    def test_repack_recovers_registration(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """手工摘行后再次打包，恢复镜像与登记。"""
        store = client.app.state.store
        tid, tdir = self._seed_done(client, tmp_path)
        assert client.post(f"/api/task/{tid}/share/pack").status_code == (HTTPStatus.OK)

        async def wipe() -> None:
            store.files.delete_file(tid, "share_zip")
            (tdir / "share.zip").unlink()

        client.portal.call(wipe)

        r = client.post(f"/api/task/{tid}/share/pack")
        assert r.status_code == HTTPStatus.OK, r.text
        assert (tdir / "share.zip").is_file()

        async def inspect() -> None:
            assert store.files.file_record(tid, "share_zip") is not None

        client.portal.call(inspect)


class TestRetranslate:
    """``POST /task/{id}/chunk/{seq}/retranslate`` 202 + 守卫矩阵。"""

    def _seed(self, client: TestClient, *, status: str = "done", **kw: object) -> str:
        store = client.app.state.store
        tid = new_task_id()

        async def setup() -> None:
            store.create_task(
                task_id=tid, kind="arxiv", target_lang="zh-CN", model="m", **kw
            )
            store.chunks.insert_chunks(tid, [mk_chunk_row(0), mk_chunk_row(1)])
            store.transition(tid, status, force=True)

        client.portal.call(setup)
        return tid

    def _spy(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list:
        """``runner.enqueue_retranslate`` 桩 → 调用记录（不入队真 job）。"""
        calls: list[tuple] = []

        def fake(task_id: str, seq: int, secrets: object) -> None:
            calls.append((task_id, seq, secrets))

        monkeypatch.setattr(client.app.state.runner, "enqueue_retranslate", fake)
        return calls

    def test_202_enqueues(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = self._spy(client, monkeypatch)
        tid = self._seed(client)
        r = client.post(f"/api/task/{tid}/chunk/0/retranslate")
        assert r.status_code == HTTPStatus.ACCEPTED, r.text
        assert r.json() == {"task_id": tid, "seq": 0, "status": "queued"}
        assert len(calls) == 1
        assert calls[0][0] == tid
        assert calls[0][1] == 0

    def test_partial_ok(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._spy(client, monkeypatch)
        tid = self._seed(client, status="partial")
        r = client.post(f"/api/task/{tid}/chunk/1/retranslate")
        assert r.status_code == HTTPStatus.ACCEPTED, r.text

    def test_active_409(self, client: TestClient) -> None:
        """translating (ACTIVE)→ 409 invalid_state."""
        tid = self._seed(client, status="translating")
        r = client.post(f"/api/task/{tid}/chunk/0/retranslate")
        assert r.status_code == HTTPStatus.CONFLICT

    def test_fault_409(self, client: TestClient) -> None:
        """fault 终态也不可重译（仅 done/partial）→ 409。"""
        tid = self._seed(client, status="fault")
        r = client.post(f"/api/task/{tid}/chunk/0/retranslate")
        assert r.status_code == HTTPStatus.CONFLICT

    def test_unknown_task_404(self, client: TestClient) -> None:
        r = client.post(f"/api/task/{new_task_id()}/chunk/0/retranslate")
        assert r.status_code == HTTPStatus.NOT_FOUND

    def test_bad_seq_404(self, client: TestClient) -> None:
        tid = self._seed(client)
        r = client.post(f"/api/task/{tid}/chunk/99/retranslate")
        assert r.status_code == HTTPStatus.NOT_FOUND
        r2 = client.post(f"/api/task/{tid}/chunk/-1/retranslate")
        assert r2.status_code == HTTPStatus.NOT_FOUND

    def test_header_auth_missing_key_401(self, client: TestClient) -> None:
        """``auth_source=header`` 缺 X-Texlate-Key → 401（retry 同口径）。"""
        tid = self._seed(client, auth_source="header")
        r = client.post(f"/api/task/{tid}/chunk/0/retranslate")
        assert r.status_code == HTTPStatus.UNAUTHORIZED

    def test_header_auth_with_key_202(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """重带 key → 正常入队（secrets 走 header 决议）。"""
        calls = self._spy(client, monkeypatch)
        tid = self._seed(client, auth_source="header")
        r = client.post(
            f"/api/task/{tid}/chunk/0/retranslate",
            headers={"X-Texlate-Key": "sk-test"},
        )
        assert r.status_code == HTTPStatus.ACCEPTED, r.text
        assert len(calls) == 1
        assert calls[0][2].api_key == "sk-test"
