"""Regression tests for Wave 3B Track 3B-2: all 8 L2/L3 P0 bugs + CLI/server parity fixes."""

from __future__ import annotations

import asyncio
import json
import tarfile
import threading
import zipfile
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import pytest
from conftest import (
    MINI_TEX,
    make_targz,
    mk_chunk_row,
    mk_store,
    mk_task_row,
    reg_artifact,
    store_call,
)

from texlate.latex.model import Chunk, ScanResult, Span
from texlate.llm.gateway.client import ChatClient, UsageRecord
from texlate.pipeline import share as pipe_share
from texlate.pipeline.config import BuildArtifacts, RunResult
from texlate.pipeline.doc import _CancellableTranslator
from texlate.pipeline.html import emit_html_artifacts
from texlate.pipeline.share import (
    ShareManifest,
    reconcile_share_chunks,
    share_pack_publish,
)
from texlate.server.events import EventBus
from texlate.server.reader import srccut
from texlate.server.runner import (
    Secrets,
    TaskRunner,
    new_usage_meter,
)
from texlate.server.runner.tex import run_tex_or_share
from texlate.server.runner.translate import (
    apply_env_judge,
)
from texlate.server.store import new_task_id

if TYPE_CHECKING:
    from pathlib import Path

    from starlette.testclient import TestClient


# ---------------------------------------------------------------- P0 #1: new_usage_meter TypedDict


def test_p0_1_new_usage_meter_indexes_typed_dict() -> None:
    """P0 #1: ``new_usage_meter`` reads ``UsageRecord`` TypedDict keys and tracks stage breakdown."""
    meter, sink = new_usage_meter()
    rec1: UsageRecord = {
        "model": "gpt-4o-mini",
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "cached_tokens": 30,
        "cache_write_tokens": 15,
        "reasoning_tokens": 10,
        "latency_s": 0.42,
        "stage": "translate",
        "outcome": "ok",
    }
    rec2: UsageRecord = {
        "model": "gpt-4o-mini",
        "prompt_tokens": 80,
        "completion_tokens": 25,
        "cached_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 20,
        "latency_s": 0.18,
        "stage": "retry",
        "outcome": "truncated",
    }
    sink(rec1)
    sink(rec2)
    assert meter == {
        "calls": 2,
        "prompt_tokens": 200,
        "completion_tokens": 70,
        "cached_tokens": 30,
        "cache_write_tokens": 15,
        "reasoning_tokens": 30,
        "truncated_calls": 1,
        "latency_s": pytest.approx(0.60),
        "by_stage": {
            "translate": {
                "calls": 1,
                "prompt_tokens": 120,
                "completion_tokens": 45,
                "cached_tokens": 30,
                "cache_write_tokens": 15,
                "reasoning_tokens": 10,
                "truncated_calls": 0,
                "latency_s": pytest.approx(0.42),
            },
            "retry": {
                "calls": 1,
                "prompt_tokens": 80,
                "completion_tokens": 25,
                "cached_tokens": 0,
                "cache_write_tokens": 0,
                "reasoning_tokens": 20,
                "truncated_calls": 1,
                "latency_s": pytest.approx(0.18),
            },
        },
    }


# ---------------------------------------------------------------- P0 #2: _execute_task cancel


def test_p0_2_execute_task_pre_cancelled_no_attribute_error(tmp_path: Path) -> None:
    """P0 #2: pre-cancelled task transitions cleanly without calling nonexistent ``_handle_cancel``."""
    store = mk_store(tmp_path)
    bus = EventBus(store)
    runner = TaskRunner(store, bus, tmp_path)

    # Case A: cancel_flag already set while DB status is still queued
    row_a = mk_task_row(store)
    tid_a = str(row_a["id"])
    flag_a = threading.Event()
    flag_a.set()
    asyncio.run(runner._execute_task(tid_a, row_a, Secrets(model="m"), flag_a))  # noqa: SLF001
    got_a = store.get(tid_a)
    assert got_a is not None
    assert got_a["status"] == "cancelled"

    # Case B: DB status already cancelled before execution begins
    row_b = mk_task_row(store)
    tid_b = str(row_b["id"])
    store.transition(tid_b, "cancelled", message="已取消")
    flag_b = threading.Event()
    asyncio.run(runner._execute_task(tid_b, row_b, Secrets(model="m"), flag_b))  # noqa: SLF001
    got_b = store.get(tid_b)
    assert got_b is not None
    assert got_b["status"] == "cancelled"


# ---------------------------------------------------------------- P0 #3: srccut dual.json & handle close


def test_p0_3_srccut_resolves_revisioned_dual_json_and_closes_archives(
    client: TestClient, tmp_path: Path
) -> None:
    """P0 #3: ``routers/srccut.py`` resolves revisioned ``dual_json`` and ``_Cutter`` closes archives."""
    store = client.app.state.store
    row = store_call(client, mk_task_row, store)
    tid = str(row["id"])
    tdir = client.app.state.data_dir / "tasks" / tid
    tdir.mkdir(parents=True, exist_ok=True)
    # Chunk has NO base/ file and NO root dual.json; only revisioned builds/rev-2-xelatex/dual.json
    store_call(
        client,
        store.chunks.insert_chunks,
        tid,
        [
            {
                "seq": 0,
                "chunk_id": "c0",
                "src_file": "main.tex",
                "byte_start": 0,
                "byte_end": 10,
                "kind": "para",
                "src_text": "Hello world.",
            }
        ],
    )
    reg_artifact(
        client,
        tid,
        "dual_json",
        "builds/rev-2-xelatex/dual.json",
        json.dumps(
            {
                "version": 1,
                "chunks": [
                    {
                        "seq": 0,
                        "src_file": "main.tex",
                        "en": "Hello [[CITE_1]].",
                        "ph": {"[[CITE_1]]": "\\cite{foo}"},
                        "kind": "para",
                        "status": "ok",
                    }
                ],
            }
        ).encode("utf-8"),
    )
    assert not (tdir / "dual.json").exists()
    r = client.post(f"/api/task/{tid}/latex", json={"seqs": [0], "gaps": False})
    assert r.status_code == HTTPStatus.OK, r.text
    body = r.json()
    assert body["approx"] is True
    assert "\\cite{foo}" in body["latex"]

    # Verify _BlobSrc / _Cutter closes TarFile and ZipFile handles cleanly
    tar_path = tmp_path / "src.tar.gz"
    tar_path.write_bytes(make_targz({"main.tex": MINI_TEX}))
    with srccut._Cutter(tmp_path, tar_path, None) as cutter_tar:  # noqa: SLF001
        assert cutter_tar.resolve("main.tex")[1] == "tar"
        assert cutter_tar._blob is not None  # noqa: SLF001
        tf = cutter_tar._blob._tf  # noqa: SLF001
        assert isinstance(tf, tarfile.TarFile)
        assert not tf.closed
    assert tf.closed
    assert cutter_tar._blob._tf is None  # noqa: SLF001

    zip_path = tmp_path / "src.zip"
    with zipfile.ZipFile(zip_path, "w") as zf_w:
        zf_w.writestr("main.tex", MINI_TEX)
    with srccut._Cutter(tmp_path, zip_path, None) as cutter_zip:  # noqa: SLF001
        assert cutter_zip.resolve("main.tex")[1] == "tar"
        assert cutter_zip._blob is not None  # noqa: SLF001
        zf = cutter_zip._blob._zf  # noqa: SLF001
        assert isinstance(zf, zipfile.ZipFile)
        assert zf.fp is not None
    assert zf.fp is None
    assert cutter_zip._blob._zf is None  # noqa: SLF001


# ---------------------------------------------------------------- P0 #4: Unified L2 CancelledError


def test_p0_4_l2_cooperative_cancellation_raises_cancelled_error(
    tmp_path: Path,
) -> None:
    """P0 #4: ``pipeline/{share,html,doc}`` all raise ``asyncio.CancelledError`` on cancel."""
    # 1. pipeline/share.py: reconcile_share_chunks
    dual = tmp_path / "dual.json"
    dual.write_text(
        json.dumps({"chunks": [{"src_file": "main.tex", "en": "Hi", "zh": "你好"}]}),
        encoding="utf-8",
    )
    with pytest.raises(asyncio.CancelledError):
        reconcile_share_chunks(
            dual,
            [
                {
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "src_text": "Hi",
                    "status": "pending",
                }
            ],
            should_cancel=lambda: True,
        )

    # 2. pipeline/html.py: emit_html_artifacts
    src_html = tmp_path / "index.html"
    src_html.write_text(
        "<html><body><article class='ltx_document'>"
        "<p class='ltx_p'>Hello world paragraph.</p>"
        "</article></body></html>",
        encoding="utf-8",
    )
    with pytest.raises(asyncio.CancelledError):
        emit_html_artifacts(
            src_html,
            tmp_path / "out-html",
            [
                {
                    "chunk_id": "p0",
                    "src_text": "Hello",
                    "translation": "你好",
                    "seq": 0,
                    "src_file": "index.html",
                    "kind": "para",
                    "status": "ok",
                }
            ],
            arxiv_id="2401.00001",
            should_cancel=lambda: True,
        )

    # 3. pipeline/doc.py: _CancellableTranslator.translate
    class _DummyTr:
        async def translate(self, **_kw: object) -> str:
            return "never"

    wrapped = _CancellableTranslator(_DummyTr(), should_cancel=lambda: True)  # type: ignore[arg-type]
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            wrapped.translate(system="s", user="u", temperature=0.0, max_tokens=16)
        )


# ---------------------------------------------------------------- P0 #5: _merge_options


def test_p0_5_merge_options_preserves_mock_run_and_served_by(tmp_path: Path) -> None:
    """P0 #5: ``_merge_options`` reads fresh DB options so ``mock_run``/``served_by`` are never erased."""
    store = mk_store(tmp_path)
    bus = EventBus(store)
    runner = TaskRunner(store, bus, tmp_path)
    row = mk_task_row(store, options={"engine": "auto"})
    tid = str(row["id"])
    stale_row = dict(row)

    # Simulate another stage persisting mock_run and served_by directly to DB
    runner.merge_options(tid, dict(row), mock_run=1, served_by={"m@u": 3})

    # Now update prefer using the stale_row snapshot
    merged = runner.merge_options(tid, stale_row, prefer="fresh")
    assert merged["mock_run"] == 1
    assert merged["served_by"] == {"m@u": 3}
    assert merged["prefer"] == "fresh"

    fresh = store.get(tid)
    assert fresh is not None
    db_opts = json.loads(str(fresh["options_json"]))
    assert db_opts["mock_run"] == 1
    assert db_opts["served_by"] == {"m@u": 3}
    assert db_opts["prefer"] == "fresh"
    assert json.loads(str(stale_row["options_json"])) == db_opts


# ---------------------------------------------------------------- P0 #6: scrubbed tasks.message


def test_p0_6_unexpected_exception_scrubs_tasks_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0 #6: unhandled exception scrubs API key from BOTH ``tasks.message`` and ``error_json``."""
    store = mk_store(tmp_path)
    bus = EventBus(store)
    runner = TaskRunner(store, bus, tmp_path)
    row = mk_task_row(store)
    tid = str(row["id"])
    secret_key = "sk-live-super-secret-token-987654"  # noqa: S105 -- test fixture secret

    async def _boom(*_a: object, **_k: object) -> None:
        msg = f"upstream crash bearing {secret_key}"
        raise RuntimeError(msg)

    from texlate.server.runner import core as runner_core  # noqa: PLC0415

    monkeypatch.setattr(runner_core, "run_tex_or_share", _boom)
    asyncio.run(
        runner._execute_task(  # noqa: SLF001
            tid, row, Secrets(api_key=secret_key, model="m"), threading.Event()
        )
    )
    got = store.get(tid)
    assert got is not None
    assert got["status"] == "fault"
    assert secret_key not in str(got["message"])
    assert secret_key not in str(got["error_json"])


# ---------------------------------------------------------------- P0 #7 & #8: usage/close + logfix sync


def test_p0_7_and_8_compile_closes_llm_and_lf_merges_usage_and_syncs_logfix_chunks(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0 #7 & #8: close ``llm_tr``/``lf_translator``, record both usages, and sync logfix chunks."""
    store = mk_store(tmp_path)
    bus = EventBus(store)
    closed_clients: list[str] = []

    class _TrackedClient(ChatClient):
        def __init__(self, label: str) -> None:
            super().__init__("http://127.0.0.1:1", "sk-test")
            self._label = label

        async def aclose(self) -> None:
            closed_clients.append(self._label)
            await super().aclose()

    class _TrackedTranslator:
        def __init__(self, label: str) -> None:
            self.client = _TrackedClient(label)
            self.model = "gpt-4o-mini"

        async def translate(self, **_kw: object) -> str:
            return "译文"

    created: list[_TrackedTranslator] = []

    def _factory(_ctx: object) -> _TrackedTranslator:
        tr = _TrackedTranslator(f"tr-{len(created)}")
        created.append(tr)
        return tr

    runner = TaskRunner(store, bus, tmp_path, translator_factory=_factory)
    row = mk_task_row(
        store,
        kind="upload_tex",
        options={"fixloop_llm": True, "logfix": True, "resid_sweep": False},
    )
    tid = str(row["id"])
    tdir = tmp_path / "tasks" / tid
    (tdir / "src").mkdir(parents=True)
    (tdir / "src" / ".fetch-done").write_text("", encoding="utf-8")
    (tdir / "base").mkdir(parents=True)
    (tdir / "base" / ".base-done").write_text("", encoding="utf-8")
    (tdir / "base" / "main.tex").write_text(MINI_TEX, encoding="utf-8")
    store.tasks.update_fields(tid, main_tex="main.tex")
    row["main_tex"] = "main.tex"
    c0 = mk_chunk_row(0, chunk_id="cid-0", src_text="First para.", status="ok")
    c0["translation"] = "旧译文"
    c1 = mk_chunk_row(1, chunk_id="cid-1", src_text="Second para.", status="ok")
    c1["translation"] = "坏译文"
    store.chunks.insert_chunks(tid, [c0, c1])
    store.flush_chunk_batch(
        tid,
        [
            ("cid-0", {"status": "ok", "translation": "旧译文"}),
            ("cid-1", {"status": "ok", "translation": "坏译文"}),
        ],
        [],
        {"total": 2, "done": 2, "cached": 0, "failed": 0, "tokens": 0, "progress": 85},
    )

    async def _fake_translate_stage(
        *_a: object, **_k: object
    ) -> tuple[None, None, bool]:
        return None, None, False

    async def _fake_compile(**kw: object) -> RunResult:
        # 单任务唯一 Translator 共享给 translate / resid_sweep / logfix / llm_hook
        assert len(created) == 1
        tr = created[0]
        assert kw.get("translator") is tr
        cfg = kw.get("config")
        assert cfg is not None
        assert getattr(cfg, "llm_hook", None) is not None
        assert getattr(cfg.llm_hook, "translator", None) is tr  # type: ignore[union-attr]
        assert tr.client.usage_sink is not None
        for stage, p_tok in (("llmfix", 111), ("logfix", 222)):
            tr.client.usage_sink(
                {
                    "model": "gpt-4o-mini",
                    "prompt_tokens": p_tok,
                    "completion_tokens": 10,
                    "cached_tokens": 5,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "latency_s": 0.25,
                    "stage": stage,
                    "outcome": "ok",
                }
            )
        # Logfix repaired cid-0 and reverted cid-1 (removed from updated_translations)
        return RunResult(
            status="clean",
            engine="hjfy-pdflatex",
            rev=1,
            main_rel="main.tex",
            artifacts=BuildArtifacts(1, "hjfy-pdflatex", tdir),
            stats={
                "effective_rows": [
                    {**c0, "translation": "新修复译文"},
                    {
                        **c1,
                        "status": "fallback_orig",
                        "translation": c1["src_text"],
                        "error_code": "logfix_reverted",
                    },
                ]
            },
        )

    from texlate.server.runner import tex as runner_tex  # noqa: PLC0415

    monkeypatch.setattr(runner_tex, "run_translate_stage", _fake_translate_stage)
    monkeypatch.setattr(runner_tex, "compile_and_align_revision", _fake_compile)

    asyncio.run(
        run_tex_or_share(
            runner,
            tid,
            row,
            Secrets(api_key="sk-test", model="gpt-4o-mini"),
            threading.Event(),
            is_share_import=False,
        )
    )

    # P0 #7: 单任务唯一 translator 正确关闭且全阶段用量并入 task_usage + tasks.tokens
    assert closed_clients == ["tr-0"]
    usage = store.usage.usage_for(tid)
    assert usage is not None
    assert {
        "calls": usage["calls"],
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "cached_tokens": usage["cached_tokens"],
    } == {
        "calls": 2,
        "prompt_tokens": 333,
        "completion_tokens": 20,
        "cached_tokens": 10,
    }
    assert set(usage["by_stage"]) == {"llmfix", "logfix"}
    task_row = store.get(tid)
    assert task_row is not None
    expected_total_tokens = 333 + 20
    assert task_row["tokens"] == expected_total_tokens

    # P0 #8: SQLite chunks synced with logfix repair (cid-0) & revert (cid-1)
    by_cid = {r["chunk_id"]: r for r in store.all_chunks(tid)}
    assert by_cid["cid-0"]["status"] == "ok"
    assert by_cid["cid-0"]["translation"] == "新修复译文"
    assert by_cid["cid-0"]["error_code"] is None
    assert by_cid["cid-1"]["status"] == "fallback_orig"
    assert by_cid["cid-1"]["translation"] == "Second para."
    assert by_cid["cid-1"]["error_code"] == "logfix_reverted"


# ---------------------------------------------------------------- Parity & polish regressions


def test_task_retry_main_preserves_published_rev_and_engine(
    client: TestClient, tmp_path: Path
) -> None:
    """A queued main switch leaves the previous publication intact."""
    store = client.app.state.store
    tid = new_task_id()

    async def setup() -> None:
        store.create_task(
            task_id=tid,
            kind="arxiv",
            target_lang="zh-CN",
            model="m",
            arxiv_id="2401.00001",
        )
        store.tasks.update_fields(tid, main_tex="old.tex")
        store.publish_revision(
            tid,
            3,
            "xelatex",
            {
                "zh_pdf": {
                    "path": "builds/rev-3-xelatex/zh.pdf",
                    "bytes": 10,
                    "sha256": "aa",
                }
            },
            is_mock=False,
        )
        store.transition(tid, "fault", force=True)

    client.portal.call(setup)
    (tmp_path / "data" / "tasks" / tid / "base").mkdir(parents=True, exist_ok=True)
    r = client.post(f"/api/task/{tid}/retry", json={"main": "new.tex"})
    assert r.status_code == HTTPStatus.ACCEPTED, r.text

    async def check() -> dict[str, Any] | None:
        return store.get(tid)

    got = client.portal.call(check)
    assert got is not None
    assert got["published_rev"] == 3  # noqa: PLR2004
    assert got["published_engine"] == "xelatex"
    assert got["main_tex"] == "old.tex"


def test_share_pack_publish_unpacks_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``share_pack_publish`` verifies the packed bundle via ``_verify_packed_share`` without unpacking."""
    work = tmp_path / "work"
    work.mkdir()
    with zipfile.ZipFile(work / "zh-src.zip", "w") as zf:
        zf.writestr("main.tex", MINI_TEX)
    (work / "dual.json").write_text('{"chunks": []}', encoding="utf-8")

    orig_unpack = pipe_share.unpack_share
    orig_verify = pipe_share._verify_packed_share  # noqa: SLF001
    unpack_calls = 0
    verify_calls = 0

    def _counting_unpack(path: Path, dest: Path) -> ShareManifest:
        nonlocal unpack_calls
        unpack_calls += 1
        return orig_unpack(path, dest)

    def _counting_verify(path: Path) -> ShareManifest:
        nonlocal verify_calls
        verify_calls += 1
        return orig_verify(path)

    monkeypatch.setattr(pipe_share, "unpack_share", _counting_unpack)
    monkeypatch.setattr(pipe_share, "_verify_packed_share", _counting_verify)
    manifest = {
        "arxiv_id": "2401.00001",
        "version": "v1",
        "model": "gpt-4o-mini",
        "prompt_ver": "p1",
        "target_lang": "zh-CN",
        "glossary_hash": "",
        "pipeline_ver": "v2",
    }
    bundle, mf = share_pack_publish(work, manifest, tmp_path / "out")
    assert bundle.is_file()
    assert mf.share_key
    assert unpack_calls == 0
    assert verify_calls == 1


def test_env_judge_drops_blocked_env_chunk_in_sqlite(tmp_path: Path) -> None:
    """Server ``_apply_env_judge`` marks blocked unknown-env chunks as ``fallback_orig/env_judge``."""
    store = mk_store(tmp_path)
    bus = EventBus(store)
    runner = TaskRunner(store, bus, tmp_path)
    row = mk_task_row(store)
    tid = str(row["id"])

    from texlate.pipeline.config import chunk_db_id  # noqa: PLC0415

    cid_code = chunk_db_id("main.tex", 0, 12)
    cid_prose = chunk_db_id("main.tex", 20, 35)
    store.chunks.insert_chunks(
        tid,
        [
            mk_chunk_row(
                0, chunk_id=cid_code, src_text="x = 1; y = 2", byte_start=0, byte_end=12
            ),
            mk_chunk_row(
                1,
                chunk_id=cid_prose,
                src_text="Prose sentence.",
                byte_start=20,
                byte_end=35,
            ),
        ],
    )
    store.flush_chunk_batch(
        tid,
        [
            (cid_code, {"status": "ok", "translation": "x = 1；y = 2"}),
            (cid_prose, {"status": "ok", "translation": "散文句子。"}),
        ],
        [],
        {"total": 2, "done": 2, "cached": 0, "failed": 0, "tokens": 0, "progress": 85},
    )
    scans = {
        "main.tex": ScanResult(
            chunks=[
                Chunk(
                    id=0,
                    context="body",
                    span=Span(0, 12),
                    content="x = 1; y = 2",
                    env="mycode",
                ),
                Chunk(
                    id=1,
                    context="body",
                    span=Span(20, 35),
                    content="Prose sentence.",
                    env="myprose",
                ),
            ],
            vtex="",
            protected_tex="",
            ph_map={},
            macros={},
        )
    }

    class _JudgeTr:
        async def translate(self, **_kw: object) -> str:
            return json.dumps({"mycode": False, "myprose": True})

    asyncio.run(
        apply_env_judge(
            runner,
            tid,
            row,
            scans,
            _JudgeTr(),
            {"env_judge": True},  # type: ignore[arg-type]
        )
    )
    by_cid = {r["chunk_id"]: r for r in store.all_chunks(tid)}
    assert by_cid[cid_code]["status"] == "fallback_orig"
    assert by_cid[cid_code]["error_code"] == "env_judge"
    assert by_cid[cid_code]["translation"] == "x = 1; y = 2"
    assert by_cid[cid_prose]["status"] == "ok"
    assert by_cid[cid_prose]["translation"] == "散文句子。"


def test_compat_routes_deleted_404(client: TestClient) -> None:
    """Deleted hjfy compat routes ``/api/arxivStatus`` and ``/api/arxivFiles`` return 404."""
    assert client.get("/api/arxivStatus/2401.00001").status_code == HTTPStatus.NOT_FOUND
    assert client.get("/api/arxivFiles/2401.00001").status_code == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("rows", "failed", "compile_clean", "expected"),
    [
        (
            [
                {"status": "fallback_orig", "error_code": "provider_error"},
                {"status": "fallback_orig", "error_code": "provider_error"},
            ],
            2,
            True,
            "含 2 段因接口异常保留原文",
        ),
        (
            [
                {"status": "failed", "error_code": "validate"},
                {"status": "fallback_orig", "error_code": "placeholder_mismatch"},
            ],
            2,
            True,
            "含 2 段校验未通过保留原文",
        ),
        (
            [
                {"status": "fallback_orig", "error_code": "provider_error"},
                {"status": "failed", "error_code": "validate"},
            ],
            2,
            True,
            "含 2 段保留原文",
        ),
        ([], 0, False, "编译有警告"),
        (
            [{"status": "fallback_orig", "error_code": "provider_error"}],
            1,
            False,
            "含 1 段因接口异常保留原文，编译有警告",
        ),
    ],
)
def test_partial_compile_message_is_factual(
    rows: list[dict[str, str]],
    failed: int,
    compile_clean: bool,  # noqa: FBT001 -- pytest.mark.parametrize argument
    expected: str,
) -> None:
    """Partial compile message reports factual chunk/warning summaries without jargon."""
    from texlate.server.runner.tex import _partial_compile_message  # noqa: PLC0415

    msg = _partial_compile_message(rows, failed=failed, compile_clean=compile_clean)
    assert msg == expected
    assert "判据未全绿" not in msg
