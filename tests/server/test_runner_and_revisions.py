"""Phase 4 server tests: atomic ``Store.publish_revision``, ``reader.py`` resolving
``published_rev`` paths from ``store.files``, and ``TaskRunner`` end-to-end flows.
"""

from __future__ import annotations

import json
import time
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from conftest import (
    MINI_TEX,
    FakeEngine,
    failing_engine,
    make_app,
    upload_tex,
    wait_terminal,
)
from starlette.testclient import TestClient

from texlate.server.store import Store, StoreError, new_task_id
from texlate.xlat.pipeline import MockTranslator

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
            )
            got = store.get("t_rev0000000000001")
            assert got is not None
            assert got["published_rev"] == 1
            assert got["published_engine"] == "hjfy-pdflatex"
            files = store.files("t_rev0000000000001")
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
                )
            assert store.files("t_missing000000000") == {}
        finally:
            store.close()


class TestReaderPublishedRevResolution:
    """``reader.py`` resolves artifacts strictly from ``store.files`` (never root ``dual.json``)."""

    def test_reader_reads_published_rev_not_root_dual(
        self, tmp_path: Path, clean_env: pytest.MonkeyPatch  # noqa: ARG002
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
                )
            )
            r = c.get(f"/api/task/{tid}/reader")
            assert r.status_code == HTTPStatus.OK, r.text
            body = r.json()
            assert body["documents"]["translated"]["url"] == f"/api/files/{tid}/zh.pdf"
            assert body["documents"]["translated"]["version"] == "v_zh"
            dual_resp = c.get(f"/api/files/{tid}/dual.json")
            assert dual_resp.status_code == HTTPStatus.OK
            assert dual_resp.json()["chunks"][0]["zh"] == "REV2_TRUTH"
            assert c.get(f"/api/files/{tid}/zh.pdf").content == b"%PDF-1.4 zh-rev2"


class TestRunnerEndToEndRevisions:
    """``TaskRunner`` end-to-end: rev-1 build, failed retranslate rollback, engine-switch retry."""

    def test_failed_retranslate_preserves_rev1_and_engine_retry_skips_retranslation(
        self, tmp_path: Path, clean_env: pytest.MonkeyPatch  # noqa: ARG002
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
                    partial(c.app.state.store.events_since, tid, 0)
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

            # Mark partial to test retry with engine switch -> base/ & chunks preserved -> ZERO re-translation!
            c.portal.call(partial(c.app.state.store.transition, tid, "partial", force=True))
            fail_next["flag"] = False
            calls_before_retry = len(mock.calls)
            r_retry = c.post(
                f"/api/task/{tid}/retry", json={"options": {"engine": "xelatex"}}
            )
            assert r_retry.status_code == HTTPStatus.ACCEPTED, r_retry.text
            snap2 = wait_terminal(c, tid)
            assert snap2["status"] == "done"
            assert snap2["published_rev"] == 2  # noqa: PLR2004 -- rev-1 -> rev-2
            assert snap2["published_engine"] == "xelatex"
            assert len(mock.calls) == calls_before_retry
