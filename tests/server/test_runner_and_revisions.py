"""Phase 4 server tests: atomic ``Store.publish_revision``, ``reader.py`` resolving
``published_rev`` paths from ``store.files``, and ``TaskRunner`` end-to-end flows.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from conftest import (
    MINI_TEX,
    FakeEngine,
    failing_engine,
    make_app,
    mk_chunk_row,
    mk_store,
    mk_task_row,
    upload_tex,
    wait_terminal,
)
from starlette.testclient import TestClient

from texlate.llm.mock import MockTranslator
from texlate.server import common
from texlate.server.runner import tex as runner_tex
from texlate.server.store import RevisionInput, Store, StoreError, new_task_id

if TYPE_CHECKING:
    from pathlib import Path


class TestPublishRevisionAtomicity:
    """Single-transaction ``Store.publish_revision`` atomicity."""

    def test_publish_revision_atomic_commit_and_rev_increment(
        self, tmp_path: Path
    ) -> None:
        store = Store(tmp_path / "t.db")
        store.open()
        try:
            row = store.create_task(
                task_id="t_rev0000000000001",
                kind="upload_tex",
                target_lang="zh-CN",
                model="m",
            )
            assert row["published_rev"] == 0
            assert row["published_engine"] is None

            tdir = tmp_path / "tasks" / "t_rev0000000000001"
            b1 = tdir / "builds" / "rev-1-hjfy-pdflatex"
            b1.mkdir(parents=True)
            (b1 / "zh.pdf").write_bytes(b"%PDF-1.4 r1")
            (b1 / "dual.json").write_text('{"version":1,"chunks":[]}', encoding="utf-8")

            store.publish_revision(
                "t_rev0000000000001",
                1,
                "hjfy-pdflatex",
                {
                    "zh_pdf": "builds/rev-1-hjfy-pdflatex/zh.pdf",
                    "dual_json": "builds/rev-1-hjfy-pdflatex/dual.json",
                },
                data_dir=tdir,
                is_mock=False,
            )
            got = store.get("t_rev0000000000001")
            assert got is not None
            assert got["published_rev"] == 1
            assert got["published_engine"] == "hjfy-pdflatex"
            files = store.files.list_files("t_rev0000000000001")
            assert files["zh_pdf"]["rev"] == 1
            assert files["zh_pdf"]["path"] == "builds/rev-1-hjfy-pdflatex/zh.pdf"
            assert files["dual_json"]["rev"] == 1

            # Missing task rolls back completely (zero orphan rows in files table)
            with pytest.raises(StoreError, match="task not found"):
                store.publish_revision(
                    "t_missing000000000",
                    1,
                    "xelatex",
                    {"zh_pdf": "builds/rev-1-xelatex/zh.pdf"},
                    is_mock=False,
                )
            assert store.files.list_files("t_missing000000000") == {}
        finally:
            store.close()

    def test_concurrent_candidates_and_retry_generation(self, tmp_path: Path) -> None:
        store = mk_store(tmp_path)
        row = mk_task_row(store)
        tid = row["id"]
        store.transition(tid, "compiling", force=True)
        barrier = threading.Barrier(2)

        def publish(label: str) -> str | None:
            connection = mk_store(tmp_path)
            try:
                barrier.wait(timeout=5)
                connection.publish_revision(
                    tid,
                    1,
                    "xelatex",
                    {"zh_pdf": label},
                    execution_no=row["execution_no"],
                    chunk_rows=[mk_chunk_row(0, status="ok", translation=label)],
                    is_mock=False,
                )
            except StoreError as exc:
                if "stale publication" not in str(exc):
                    raise
                return None
            finally:
                connection.close()
            return label

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(publish, ("a", "b")))
        (winner,) = [result for result in results if result]
        assert store.files.list_files(tid)["zh_pdf"]["path"] == winner
        assert store.all_chunks(tid)[0]["translation"] == winner
        assert store.get(tid)["done_chunks"] == 1

        store.transition(tid, "cancelled")
        with pytest.raises(StoreError, match="stale publication"):
            store.publish_revision(
                tid, 2, "xelatex", {}, execution_no=row["execution_no"], is_mock=False
            )
        retry = store.transition(tid, "queued")
        store.transition(tid, "compiling", force=True)
        with pytest.raises(StoreError, match="stale publication"):
            store.publish_revision(
                tid, 2, "xelatex", {}, execution_no=row["execution_no"], is_mock=False
            )

        # 触发器在块与版本已更新后中止写文件，验证事务能完整回滚。
        store.conn.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON files BEGIN SELECT RAISE(ABORT, 'failed'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="failed"):
            store.publish_revision(
                tid,
                2,
                "other",
                {"zh_pdf": "wrong"},
                execution_no=retry["execution_no"],
                chunk_rows=[],
                revision_input=RevisionInput("inputs-new", "other.tex"),
                is_mock=True,
            )
        assert store.files.list_files(tid)["zh_pdf"]["path"] == winner
        assert store.all_chunks(tid)[0]["translation"] == winner
        assert store.get(tid)["published_rev"] == 1
        assert store.get(tid)["published_input"] is None
        assert store.get(tid)["main_tex"] == row["main_tex"]
        assert store.get(tid)["is_mock"] == row["is_mock"]
        assert store.get(tid)["done_chunks"] == 1
        store.close()


class TestReaderPublishedRevResolution:
    """``reader.py`` resolves artifacts strictly from ``store.files`` (never root ``dual.json``)."""

    def test_reader_reads_published_rev_not_root_dual(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002
    ) -> None:
        app = make_app(tmp_path)
        with TestClient(app) as c:
            store = c.app.state.store
            tid = new_task_id()
            c.portal.call(
                partial(
                    store.create_task,
                    task_id=tid,
                    kind="upload_tex",
                    target_lang="zh-CN",
                    model="m",
                )
            )
            c.portal.call(partial(store.transition, tid, "done", force=True))
            tdir = c.app.state.data_dir / "tasks" / tid
            b2 = tdir / "builds" / "rev-2-xelatex"
            b2.mkdir(parents=True)
            # Put a DEC0Y legacy root dual.json that MUST be ignored
            (tdir / "dual.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "documents": {},
                        "chunks": [{"seq": 0, "en": "OLD", "zh": "STALE_ROOT"}],
                    }
                ),
                encoding="utf-8",
            )
            # Put authoritative rev-2 dual.json + PDFs in builds/rev-2-xelatex/
            (b2 / "en.pdf").write_bytes(b"%PDF-1.4 en-rev2")
            (b2 / "zh.pdf").write_bytes(b"%PDF-1.4 zh-rev2")
            (b2 / "dual.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "documents": {
                            "original": {"version": "v_en", "pages": 1},
                            "translated": {"version": "v_zh", "pages": 1},
                        },
                        "alignment": {"kind": "pages"},
                        "chunks": [{"seq": 0, "en": "Hello", "zh": "REV2_TRUTH"}],
                    }
                ),
                encoding="utf-8",
            )
            c.portal.call(
                partial(
                    store.publish_revision,
                    tid,
                    2,
                    "xelatex",
                    {
                        "en_pdf": "builds/rev-2-xelatex/en.pdf",
                        "zh_pdf": "builds/rev-2-xelatex/zh.pdf",
                        "dual_json": "builds/rev-2-xelatex/dual.json",
                    },
                    data_dir=tdir,
                    is_mock=False,
                )
            )
            r = c.get(f"/api/task/{tid}/reader")
            assert r.status_code == HTTPStatus.OK, r.text
            body = r.json()
            zh_sha = hashlib.sha256(b"%PDF-1.4 zh-rev2").hexdigest()
            en_sha = hashlib.sha256(b"%PDF-1.4 en-rev2").hexdigest()
            dual_sha = hashlib.sha256((b2 / "dual.json").read_bytes()).hexdigest()
            assert (
                body["documents"]["translated"]["url"]
                == f"/api/files/{tid}/zh.pdf?version={zh_sha}"
            )
            assert (
                body["documents"]["original"]["url"]
                == f"/api/files/{tid}/en.pdf?version={en_sha}"
            )
            assert body["dual_url"] == f"/api/files/{tid}/dual.json?version={dual_sha}"
            assert body["documents"]["translated"]["version"] == "v_zh"
            dual_resp = c.get(body["dual_url"])
            assert dual_resp.status_code == HTTPStatus.OK
            assert dual_resp.json()["chunks"][0]["zh"] == "REV2_TRUTH"
            assert c.get(body["documents"]["translated"]["url"]).content == (
                b"%PDF-1.4 zh-rev2"
            )

    def test_seqpos_known_shas_and_atomic_json_compact(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.compile.align import assemble  # noqa: PLC0415
        from texlate.core.fs import atomic_json  # noqa: PLC0415

        pretty = tmp_path / "pretty.json"
        compact = tmp_path / "compact.json"
        payload = {"a": 1, "b": [2, 3]}
        atomic_json(pretty, payload)
        atomic_json(compact, payload, compact=True)
        assert '\n  "a": 1' in pretty.read_text(encoding="utf-8")
        assert compact.read_text(encoding="utf-8") == '{"a":1,"b":[2,3]}\n'

        en_pdf = tmp_path / "en.pdf"
        zh_pdf = tmp_path / "zh.pdf"
        dual_path = tmp_path / "dual.json"
        cache_path = tmp_path / "seqpos.json"
        en_pdf.write_bytes(b"%PDF-1.4 en")
        zh_pdf.write_bytes(b"%PDF-1.4 zh")
        dual = {"version": 1, "documents": {}, "chunks": [{"seq": 0, "en": "a"}]}
        atomic_json(dual_path, dual, compact=True)
        cached_fp = {
            "v": assemble.SEQPOS_CACHE_VERSION,
            "en_sha256": "en-sqlite-sha",
            "zh_sha256": "zh-sqlite-sha",
            "dual_sha256": "dual-sqlite-sha",
            "geometry": True,
        }
        atomic_json(
            cache_path,
            {
                "v": assemble.SEQPOS_CACHE_VERSION,
                "fingerprint": cached_fp,
                "seqpos": {"0": {}},
            },
            compact=True,
        )

        hash_calls: list[str] = []
        orig_sha = assemble._sha256_file  # noqa: SLF001

        def _spy_sha(path: Path) -> str:
            hash_calls.append(path.name)
            return orig_sha(path)

        monkeypatch.setattr(assemble, "_sha256_file", _spy_sha)
        # 全部 known_shas 非空 → 零次磁盘哈希
        hit = assemble.align_for_build(
            en_pdf,
            zh_pdf,
            dual_path,
            cache_path,
            dual=dual,
            known_shas=("en-sqlite-sha", "zh-sqlite-sha", "dual-sqlite-sha"),
        )
        assert hit is not None
        assert hit.seqpos == {"0": {}}
        assert hash_calls == []

        # 部分为空串/None → 仅对该文件回退 _sha256_file
        monkeypatch.setattr(
            assemble,
            "_compute_alignment",
            lambda *_args, **_kwargs: (
                {"0": {"o": {"page": 1, "fraction": 0.1}}},
                None,
            ),
        )
        res = assemble.align_for_build(
            en_pdf,
            zh_pdf,
            dual_path,
            cache_path,
            dual=dual,
            known_shas=("", None, "dual-sqlite-sha"),
        )
        assert res is not None
        assert res.seqpos == {"0": {"o": {"page": 1, "fraction": 0.1}}}
        assert hash_calls == ["en.pdf", "zh.pdf"]
        # 缓存落盘应为紧凑 JSON
        assert "\n  " not in cache_path.read_text(encoding="utf-8")


def test_slim_excludes_only_the_task_being_cleaned(
    tmp_path: Path, clean_env: pytest.MonkeyPatch
) -> None:
    """暂停第一项清理，另一项仍可重译且随后被清理线程跳过。"""
    app = make_app(tmp_path)
    with TestClient(app) as c, ThreadPoolExecutor(max_workers=1) as pool:
        store = app.state.store
        root = app.state.data_dir / "tasks"

        def seed() -> list[str]:
            for _ in range(2):
                tid = mk_task_row(store, kind="upload_tex")["id"]
                store.chunks.insert_chunks(tid, [mk_chunk_row(0)])
                store.transition(tid, "partial", force=True)
                (root / tid / "base").mkdir(parents=True)
                (root / tid / "base/main.tex").write_text("Hello", encoding="utf-8")
            return store.tasks.terminal_task_ids("local")

        first, other = c.portal.call(seed)
        entered = threading.Event()
        release = threading.Event()
        walk = common.slim_task_dir

        def paused(
            path: Path, keep: set[str], dirs: tuple[str, ...], *, dry: bool
        ) -> int:
            entered.set()
            assert release.wait(5)
            return walk(path, keep, dirs, dry=dry)

        clean_env.setattr(common, "slim_task_dir", paused)
        slim = pool.submit(c.post, "/api/tasks/slim")
        try:
            assert entered.wait(5)
            url = f"/api/task/{first}"
            assert c.post(f"{url}/retry").status_code == HTTPStatus.CONFLICT
            retr = f"{url}/chunk/0/retranslate"
            assert c.post(retr).status_code == HTTPStatus.CONFLICT
            r = c.post(f"/api/task/{other}/chunk/0/retranslate")
            assert r.status_code == HTTPStatus.ACCEPTED
            candidate = root / other / "builds" / ".candidate-test"
            candidate.mkdir(parents=True)
            (candidate / "dual.json").write_text("{}", encoding="utf-8")
        finally:
            release.set()
        slim.result().raise_for_status()
        assert (candidate / "dual.json").is_file()
        assert c.post(retr).status_code == HTTPStatus.ACCEPTED


class TestRunnerEndToEndRevisions:
    """``TaskRunner`` end-to-end: rev-1 build, failed retranslate rollback, engine-switch retry."""

    def test_retry_after_slim_prepares_missing_base(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002
    ) -> None:
        def fail_before_translation(_ctx: object) -> None:
            msg = "translator setup failed"
            raise RuntimeError(msg)

        app = make_app(
            tmp_path,
            start_worker=True,
            translator_factory=fail_before_translation,
            engine_factory=lambda _name: FakeEngine(),
        )
        with TestClient(app) as c:
            tid = upload_tex(c, MINI_TEX)["task_id"]
            assert wait_terminal(c, tid)["status"] == "fault"
            rows = c.portal.call(c.app.state.store.all_chunks, tid)
            assert rows
            assert c.post("/api/tasks/slim").status_code == HTTPStatus.OK
            root = c.app.state.data_dir / "tasks" / tid
            assert not (root / "base").exists()
            c.app.state.runner.translator_factory = lambda _ctx: MockTranslator()
            assert (
                c.post(f"/api/task/{tid}/retry", json={}).status_code
                == HTTPStatus.ACCEPTED
            )
            assert wait_terminal(c, tid)["status"] == "done"
            assert (root / "base" / ".base-done").is_file()
            assert [
                r["chunk_id"] for r in c.portal.call(c.app.state.store.all_chunks, tid)
            ] == [r["chunk_id"] for r in rows]

    @pytest.mark.parametrize("outcome", ["cancel", "fail", "mock", "success"])
    def test_retry_isolates_published_inputs(  # noqa: PLR0915
        self, tmp_path: Path, clean_env: pytest.MonkeyPatch, outcome: str
    ) -> None:
        app = make_app(
            tmp_path,
            start_worker=True,
            translator_factory=lambda _ctx: MockTranslator(zh="旧稿"),
            engine_factory=lambda _name: FakeEngine(),
        )
        with TestClient(app) as c:
            tid = upload_tex(c, MINI_TEX)["task_id"]
            assert wait_terminal(c, tid)["status"] == "done"
            store = c.app.state.store
            root = c.app.state.data_dir / "tasks" / tid
            if outcome != "mock":
                c.portal.call(partial(store.transition, tid, "partial", force=True))
            c.portal.call(partial(store.tasks.update_fields, tid, cache_key="original"))
            before = c.portal.call(partial(store.get, tid))
            old_rows = c.portal.call(partial(store.all_chunks, tid))
            files = c.portal.call(partial(store.files.list_files, tid))
            reader = c.get(f"/api/task/{tid}/reader").raise_for_status().json()
            urls = [
                reader["documents"]["translated"]["url"],
                reader["dual_url"],
                f"/api/files/{tid}/zh-src.zip",
            ]
            original = [c.get(url).raise_for_status().content for url in urls]
            (root / "src" / "other.tex").write_text(
                MINI_TEX.replace("Intro", "Other"), encoding="utf-8"
            )
            runner = c.app.state.runner
            runner.translator_factory = lambda _ctx: MockTranslator(zh="新稿")
            entered = threading.Event()

            async def pause_compile(**_kwargs: object) -> None:
                entered.set()
                await asyncio.Event().wait()

            if outcome == "cancel":
                clean_env.setattr(
                    runner_tex, "compile_and_align_revision", pause_compile
                )
            elif outcome != "success":
                runner.engine_factory = failing_engine
            payload = (
                {}
                if outcome == "mock"
                else {
                    "main": "other.tex",
                    "options": {"front_matter": {"title": False}},
                }
            )
            assert (
                c.post(f"/api/task/{tid}/retry", json=payload).status_code
                == HTTPStatus.ACCEPTED
            )
            if outcome == "cancel":
                assert entered.wait(5)
                assert c.portal.call(partial(store.all_chunks, tid)) == old_rows
                assert c.post(f"/api/task/{tid}/cancel").status_code == HTTPStatus.OK
            snap = wait_terminal(c, tid)
            after = c.portal.call(partial(store.get, tid))
            assert c.get(f"/api/task/{tid}/reader").status_code == HTTPStatus.OK
            assert all((root / rec["path"]).is_file() for rec in files.values())
            if outcome == "success":
                assert after["main_tex"] == "other.tex"
                assert after["cache_key"] is None
                assert snap["published_rev"] == before["published_rev"] + 1
                assert {
                    r["src_file"] for r in c.portal.call(partial(store.all_chunks, tid))
                } == {"other.tex"}
                self._rebuild_after_slim(c, tid, snap["published_rev"])
                return
            assert after["cache_key"] is None
            assert snap["status"] == ("cancelled" if outcome == "cancel" else "fault")
            assert after["main_tex"] == before["main_tex"]
            assert after["is_mock"] == before["is_mock"]
            assert snap["published_rev"] == before["published_rev"]
            assert c.portal.call(partial(store.all_chunks, tid)) == old_rows
            assert c.portal.call(partial(store.files.list_files, tid)) == files
            assert [c.get(url).raise_for_status().content for url in urls] == original
            if outcome == "fail":
                runner.engine_factory = lambda _name: FakeEngine()
                runner.translator_factory = lambda _ctx: pytest.fail("offline rebuild")
                self._rebuild_after_slim(c, tid, snap["published_rev"])
                rebuilt = c.portal.call(partial(store.get, tid))
                assert rebuilt["main_tex"] == before["main_tex"]
                assert (
                    json.loads(rebuilt["options_json"])["front_matter"]
                    == json.loads(before["options_json"])["front_matter"]
                )
                assert json.loads(rebuilt["options_json"])["main"] == before["main_tex"]

    def _rebuild_after_slim(self, c: TestClient, tid: str, rev: int) -> None:
        store = c.app.state.store
        c.portal.call(partial(store.transition, tid, "partial", force=True))
        c.portal.call(partial(store.tasks.update_fields, tid, cache_key="old-engine"))
        assert c.post("/api/tasks/slim").status_code == HTTPStatus.OK
        retry = c.post(
            f"/api/task/{tid}/retry", json={"options": {"engine": "xelatex"}}
        )
        assert retry.status_code == HTTPStatus.ACCEPTED
        assert wait_terminal(c, tid)["published_rev"] == rev + 1
        assert c.portal.call(partial(store.get, tid))["cache_key"] is None

    def test_failed_retranslate_preserves_rev1_and_engine_retry_skips_retranslation(  # noqa: PLR0915
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002
    ) -> None:
        mock = MockTranslator()
        fail_next = {"flag": False}

        def _engine_factory(name: str) -> object:
            if fail_next["flag"]:
                return failing_engine(name)
            return FakeEngine()

        app = make_app(
            tmp_path,
            start_worker=True,
            translator_factory=lambda _ctx: mock,
            engine_factory=_engine_factory,
        )
        with TestClient(app) as c:
            tid = upload_tex(c, MINI_TEX)["task_id"]
            snap1 = wait_terminal(c, tid)
            assert snap1["status"] == "done"
            assert snap1["published_rev"] == 1
            calls_after_rev1 = len(mock.calls)
            assert calls_after_rev1 >= 1

            # Trigger retranslate with failing compiler -> published_rev MUST stay 1!
            fail_next["flag"] = True
            c.portal.call(partial(c.app.state.runner.enqueue_retranslate, tid, 0))
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                evs = c.portal.call(
                    partial(c.app.state.store.events.events_since, tid, 0)
                )
                if any(
                    e["type"] == "log"
                    and ("未出 pdf" in str(e["data"]) or "重译编译" in str(e["data"]))
                    for e in evs
                ):
                    break
                time.sleep(0.05)
            snap_after_fail = c.get(f"/api/task/{tid}").json()
            assert snap_after_fail["status"] == "done"
            assert snap_after_fail["published_rev"] == 1
            assert c.get(f"/api/task/{tid}/reader").status_code == HTTPStatus.OK

            # 上次重建失败后的定期清理也必须保留旧稿和重建证据。
            c.portal.call(
                partial(c.app.state.store.transition, tid, "fault", force=True)
            )
            assert c.post("/api/tasks/slim").status_code == HTTPStatus.OK
            fail_next["flag"] = False
            calls_before_retry = len(mock.calls)
            store = c.app.state.store
            before_rows = c.portal.call(partial(store.all_chunks, tid))
            original_files = c.portal.call(partial(store.files.list_files, tid))
            task_root = c.app.state.data_dir / "tasks" / tid
            first = (task_root / original_files["dual_json"]["path"]).parent
            first_pdf = (first / "zh.pdf").read_bytes()

            def offline(_ctx: object) -> MockTranslator:
                msg = "offline rebuild loaded translator"
                raise AssertionError(msg)

            c.app.state.runner.translator_factory = offline

            r_retry = c.post(
                f"/api/task/{tid}/retry", json={"options": {"engine": "xelatex"}}
            )
            assert r_retry.status_code == HTTPStatus.ACCEPTED, r_retry.text
            snap2 = wait_terminal(c, tid)
            assert snap2["status"] == "done"
            assert snap2["published_rev"] == 2  # noqa: PLR2004 -- rev-1 -> rev-2
            assert snap2["published_engine"] == "xelatex"
            assert len(mock.calls) == calls_before_retry
            assert c.portal.call(partial(store.all_chunks, tid)) == before_rows
            second_files = c.portal.call(partial(store.files.list_files, tid))
            second = (task_root / second_files["dual_json"]["path"]).parent
            assert (first / "zh.pdf").read_bytes() == first_pdf
            assert (second / "revision.json").read_bytes() == (
                first / "revision.json"
            ).read_bytes()

            # 缺少修订证据时保留可读历史文件，不回退到模型。
            (second / "revision.json").unlink()
            c.portal.call(partial(store.transition, tid, "partial", force=True))
            retry = c.post(
                f"/api/task/{tid}/retry", json={"options": {"engine": "hjfy-pdflatex"}}
            )
            assert retry.status_code == HTTPStatus.CONFLICT
            assert retry.json()["code"] == "revision_unavailable"
            retx = c.post(f"/api/task/{tid}/chunk/0/retranslate")
            assert retx.status_code == HTTPStatus.CONFLICT
            assert retx.json()["code"] == "revision_unavailable"
            rejected = wait_terminal(c, tid)
            assert rejected["status"] == "partial"
            assert rejected["published_rev"] == snap2["published_rev"]
            assert c.portal.call(partial(store.files.list_files, tid)) == second_files
            assert c.portal.call(partial(store.all_chunks, tid)) == before_rows
            assert c.get(f"/api/task/{tid}/reader").status_code == HTTPStatus.OK

    def test_retranslate_failed_and_pending_chunk_recounts_tasks_and_sse(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002
    ) -> None:
        """P2 regression: retranslate updates chunk row BEFORE recounting tasks & SSE chunk event."""
        app = make_app(
            tmp_path,
            start_worker=True,
            translator_factory=lambda _ctx: MockTranslator(zh="修复译文"),
            engine_factory=lambda _name: FakeEngine(),
        )
        with TestClient(app) as c:
            tid = upload_tex(c, MINI_TEX)["task_id"]
            snap = wait_terminal(c, tid)
            assert snap["status"] == "done"
            store = c.app.state.store
            chunks = c.portal.call(partial(store.all_chunks, tid))
            assert chunks
            total = len(chunks)
            c0_id = str(chunks[0]["chunk_id"])

            def _wait_chunk_ev(after_idx: int) -> dict:
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    evs = c.portal.call(partial(store.events.events_since, tid, 0))[
                        after_idx:
                    ]
                    hit = next((e for e in evs if e["type"] == "chunk"), None)
                    if hit is not None:
                        return hit
                    time.sleep(0.05)
                pytest.fail("timed out waiting for retranslate chunk SSE event")

            def _update_chunk(chunk_id: str, fields: dict[str, object]) -> None:
                with store._tx():  # noqa: SLF001 -- test fixture direct update
                    store.chunks.update_chunk(tid, chunk_id, fields)
                    counts = store.chunks.chunk_counts(tid)
                    store.tasks._set_fields(  # noqa: SLF001 -- test fixture direct update
                        tid,
                        {
                            "total_chunks": counts["total"],
                            "done_chunks": counts["done"],
                            "cached_chunks": 0,
                            "failed_chunks": counts["failed"],
                            "progress": 100,
                            "tokens": 0,
                        },
                    )

            # Case 1: mark chunk 0 as failed -> tasks.failed_chunks = 1; retranslate -> failed_chunks = 0
            c.portal.call(
                partial(
                    _update_chunk,
                    c0_id,
                    {"status": "failed", "error_code": "provider_error"},
                )
            )
            before_fail = c.get(f"/api/task/{tid}").json()
            assert before_fail["counters"]["failed"] == 1
            assert before_fail["counters"]["done"] == total

            ev_before = len(c.portal.call(partial(store.events.events_since, tid, 0)))
            c.portal.call(partial(c.app.state.runner.enqueue_retranslate, tid, 0))
            ev1 = _wait_chunk_ev(ev_before)
            assert ev1["data"]["failed"] == 0
            assert ev1["data"]["done"] == total
            after_fail = c.get(f"/api/task/{tid}").json()
            assert after_fail["counters"]["failed"] == 0
            assert after_fail["counters"]["done"] == total

            # Case 2: mark chunk 0 as pending -> tasks.done_chunks = total - 1; retranslate -> done_chunks = total
            c.portal.call(
                partial(
                    _update_chunk,
                    c0_id,
                    {"status": "pending", "translation": None},
                )
            )
            before_pend = c.get(f"/api/task/{tid}").json()
            assert before_pend["counters"]["done"] == total - 1

            ev_before2 = len(c.portal.call(partial(store.events.events_since, tid, 0)))
            c.portal.call(partial(c.app.state.runner.enqueue_retranslate, tid, 0))
            ev2 = _wait_chunk_ev(ev_before2)
            assert ev2["data"]["done"] == total
            assert ev2["data"]["failed"] == 0
            after_pend = c.get(f"/api/task/{tid}").json()
            assert after_pend["counters"]["done"] == total
            assert after_pend["counters"]["failed"] == 0


class TestUnifiedAutoGlossaryWiring:
    """P1 regression: ``resolve_translator(sink=...)`` -> ``_CancellableTranslator`` -> ``XlatPipeline``."""

    def test_auto_glossary_fn_flows_through_cancellable_to_xlat_pipeline(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import asyncio  # noqa: PLC0415

        from texlate.llm.engine.runner import XlatPipeline  # noqa: PLC0415
        from texlate.llm.gateway.client import ChatClient  # noqa: PLC0415
        from texlate.llm.terms import autogloss as ag_mod  # noqa: PLC0415
        from texlate.pipeline.doc import _CancellableTranslator  # noqa: PLC0415
        from texlate.server.runner import (  # noqa: PLC0415
            FallbackTranslator,
            RunContext,
            Secrets,
            new_usage_meter,
            resolve_translator,
        )

        data_dir = tmp_path / "data"
        data_dir.mkdir()
        secrets = Secrets(
            api_key="sk-test-autogloss",
            base_url="http://127.0.0.1:9999/v1",
            model="deepseek-chat",
        )
        run_ctx = RunContext(
            task_id=new_task_id(),
            row={},
            secrets=secrets,
            root=tmp_path / "task",
        )
        _meter, sink = new_usage_meter()

        # Disabled by default -> auto_glossary_fn is None
        tr_off = resolve_translator(
            data_dir=data_dir,
            run_ctx=run_ctx,
            options={"auto_glossary": False},
            sink=sink,
        )
        assert isinstance(tr_off, FallbackTranslator)
        assert tr_off.auto_glossary_fn is None

        # Enabled -> FallbackTranslator -> _CancellableTranslator -> XlatPipeline picks it up!
        tr = resolve_translator(
            data_dir=data_dir,
            run_ctx=run_ctx,
            options={"auto_glossary": True},
            sink=sink,
        )
        assert isinstance(tr, FallbackTranslator)
        assert tr.auto_glossary_fn is not None

        wrapped = _CancellableTranslator(tr, lambda: False, model="deepseek-chat")
        assert hasattr(wrapped, "auto_glossary_fn")
        assert wrapped.auto_glossary_fn is tr.auto_glossary_fn

        pipe = XlatPipeline(wrapped)
        assert pipe.cfg.auto_glossary_fn is tr.auto_glossary_fn

        extract_calls: list[dict[str, object]] = []

        async def _fake_extract(
            texts: list[str],
            client: ChatClient,
            *,
            model: str = "",
            reasoning_effort: str = "",
            **_kw: object,
        ) -> dict[str, str]:
            extract_calls.append(
                {
                    "texts": list(texts),
                    "client_is_chat": isinstance(client, ChatClient),
                    "sink_matches": client.usage_sink is sink,
                    "model": model,
                    "reasoning_effort": reasoning_effort,
                }
            )
            return {"attention": "注意力"}

        monkeypatch.setattr(ag_mod, "extract_terms", _fake_extract)

        async def _invoke() -> tuple[dict[str, str], dict[str, str]]:
            fn = pipe.cfg.auto_glossary_fn
            assert fn is not None
            first = await fn(["Attention is all you need"])
            second = await fn(["Second call should hit memo"])
            return first, second

        r1, r2 = asyncio.run(_invoke())
        assert r1 == {"attention": "注意力"}
        assert r2 == {"attention": "注意力"}
        assert run_ctx.memo["autogloss_terms"] == {"attention": "注意力"}
        assert len(extract_calls) == 1
        assert extract_calls[0]["client_is_chat"] is True
        assert extract_calls[0]["sink_matches"] is True
        assert extract_calls[0]["model"] == "deepseek-chat"
