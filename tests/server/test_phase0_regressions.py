"""Phase 0（止血清场）W0-1 / W0-2 / W0-3 后端最小回归测试。"""

from __future__ import annotations

import asyncio
import json
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from conftest import mk_api_task
from pydantic import ValidationError

from texlate.compile.engine import CompRes, InjectRejectError
from texlate.compile.fix import ops_bib
from texlate.compile.fix.types import FixContext
from texlate.compile.log.texlog import parse_log_text
from texlate.compile.toolchain import HJFY_PDFLATEX_SPEC, asset_for
from texlate.core.cache import LruTtlCache
from texlate.core.models import ChunkIn
from texlate.latex.api import parse_tex
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.gateway.client import ChatClient
from texlate.llm.gateway.discovery import get_json
from texlate.llm.mock import MockTranslator
from texlate.llm.terms import autogloss as ag
from texlate.llm.types import DEFAULT_CONCURRENCY
from texlate.pipeline.config import RunConfig, chunk_db_id
from texlate.pipeline.tex.artifacts import _build_tlxs_sent_groups
from texlate.pipeline.tex.logfix import (
    alogfix_round,
    logfix_event_summary,
    resplice_files,
)
from texlate.pipeline.tex.retranslate import retranslate_chunk
from texlate.server.events import EventBus
from texlate.server.http import errors as http_errors
from texlate.server.routers import discover as discover_mod
from texlate.server.routers.deps import AppDeps
from texlate.server.runner.core import TaskRunner
from texlate.server.schemas.events import FixloopEventData, LogfixEventData
from texlate.server.schemas.meta import HealthResponse
from texlate.server.store import Store
from texlate.server.sweep import _sweep_delete

if TYPE_CHECKING:
    from pathlib import Path

    from starlette.testclient import TestClient

_KEY = {"X-Texlate-Key": "sk-test"}
_EXPECTED_RETR_COUNT = 2
_NON_CONTIG_SEQ = 10


# ---------------------------------------------------------------- W0-1


def test_logfix_event_summary_and_strict_schema(tmp_path: Path) -> None:
    """``logfix_event_summary`` 投影整数计数，``LogfixEventData`` 禁额外字段，``FixloopEventData`` 禁 ``round``。"""
    rep = {
        "enabled": True,
        "cap": 5,
        "errors": 4,
        "retranslated": ["0:1", "0:2"],
        "fallback_src": ["0:2"],
        "reverted_rules": ["0:2", "0:3"],
        "note": "partial",
        "hits": {"0:1": {"file": "main.tex"}},
    }
    summary = logfix_event_summary(rep)
    assert summary == {
        "errors": 4,
        "retranslated": 2,
        "fallback": 2,
        "enabled": True,
        "cap": 5,
        "note": "partial",
    }
    # enabled=None must not coerce to False
    assert "enabled" not in logfix_event_summary({"errors": 0, "enabled": None})
    validated = LogfixEventData.model_validate({"phase": "done", **summary})
    assert validated.retranslated == _EXPECTED_RETR_COUNT
    assert validated.fallback == _EXPECTED_RETR_COUNT
    assert validated.cap == 5  # noqa: PLR2004

    with pytest.raises(ValidationError):
        LogfixEventData.model_validate({"phase": "done", "hits": {}})
    with pytest.raises(ValidationError):
        FixloopEventData.model_validate({"phase": "round"})
    with pytest.raises(ValidationError):
        FixloopEventData.model_validate({"phase": "done", "unexpected": 1})

    store = Store(tmp_path / "tasks.db")
    store.open()
    try:
        bus = EventBus(store)
        row = store.create_task(
            task_id="t_logfix_0001",
            kind="arxiv",
            target_lang="zh-CN",
            model="m",
            arxiv_id="2401.00001",
            source_name="2401.00001",
            title="",
            config={},
            options={},
            auth_source="header",
            tenant="t",
        )
        tid = str(row["id"])
        runner = TaskRunner(store, bus, tmp_path)
        runner.emit_logfix(tid, rep, "sk-secret")
        evs = store.events.events_since(tid, 0)
        assert len(evs) == 1
        assert evs[0]["type"] == "logfix"
        assert evs[0]["data"] == {"phase": "done", **summary}
    finally:
        store.close()


# ---------------------------------------------------------------- W0-2


def test_resplice_files_continuous_math_ids_and_reject_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resplice_files`` 跨文件连续分配 ``math_id_start``，透传 ``expect_cjk``，不吞 ``InjectRejectError``。"""
    f0 = tmp_path / "main.tex"
    f1 = tmp_path / "sec.tex"
    src0 = (
        "\\documentclass{article}\n\\begin{document}\n"
        "Alpha paragraph with math $x+1$ long enough to segment.\n"
        "\\end{document}\n"
    )
    src1 = "Beta paragraph with math $y+2$ long enough to segment.\n"
    f0.write_text(src0, encoding="utf-8")
    f1.write_text(src1, encoding="utf-8")
    s0, s1 = parse_tex(src0), parse_tex(src1)
    cid0 = chunk_db_id("main.tex", s0.chunks[0].span.start, s0.chunks[0].span.end)
    cid1 = chunk_db_id("sec.tex", s1.chunks[0].span.start, s1.chunks[0].span.end)
    scans = {"main.tex": s0, "sec.tex": s1}
    trans = {
        cid0: "甲段含公式 [[MATH_1]] 中文译文。",
        cid1: "乙段含公式 [[MATH_1]] 中文译文。",
    }
    spans_by_file: dict[str, dict[str, tuple[int, int]]] = {}
    captured_prep: dict[str, Any] = {}

    def _fake_prepare(
        work: Path,
        main_rel: str,
        engine_name: str,
        *,
        expect_cjk: bool = True,
        seq_marks: bool = False,
    ) -> dict[str, object]:
        captured_prep.update(
            work=work,
            main_rel=main_rel,
            engine=engine_name,
            expect_cjk=expect_cjk,
            seq_marks=seq_marks,
        )
        return {}

    monkeypatch.setattr("texlate.pipeline.tex.logfix.prepare_build", _fake_prepare)
    resplice_files(
        scans,
        trans,
        tmp_path,
        "main.tex",
        {"main.tex", "sec.tex"},
        spans_by_file=spans_by_file,
        engine_name="hjfy-pdflatex",
        seq_marks=True,
    )
    assert captured_prep["expect_cjk"] is True
    assert "\\TlxMB{1}" in f0.read_text(encoding="utf-8")
    assert "\\TlxMB{2}" in f1.read_text(encoding="utf-8")

    # Reject must propagate from resplice_files and still invalidate main spans
    def _reject(*_a: object, **_kw: object) -> dict[str, object]:
        raise InjectRejectError(reason="latex209")

    monkeypatch.setattr("texlate.pipeline.tex.logfix.prepare_build", _reject)
    with pytest.raises(InjectRejectError, match="latex209"):
        resplice_files(
            scans,
            trans,
            tmp_path,
            "main.tex",
            {"main.tex"},
            spans_by_file=spans_by_file,
            engine_name="hjfy-pdflatex",
            seq_marks=True,
        )
    assert "main.tex" not in spans_by_file

    # expect_cjk=False propagates cleanly
    monkeypatch.setattr("texlate.pipeline.tex.logfix.prepare_build", _fake_prepare)
    resplice_files(
        scans,
        trans,
        tmp_path,
        "main.tex",
        {"main.tex"},
        spans_by_file=spans_by_file,
        engine_name="hjfy-pdflatex",
        expect_cjk=False,
        seq_marks=True,
    )
    assert captured_prep["expect_cjk"] is False

    # alogfix_round catches InjectRejectError and records rep["note"] safely
    monkeypatch.setattr("texlate.pipeline.tex.logfix.prepare_build", _fake_prepare)
    resplice_files(
        scans,
        trans,
        tmp_path,
        "main.tex",
        {"main.tex"},
        spans_by_file=spans_by_file,
        engine_name="hjfy-pdflatex",
        seq_marks=False,
    )
    monkeypatch.setattr("texlate.pipeline.tex.logfix.prepare_build", _reject)
    bad_src = f0.read_text(encoding="utf-8")
    bad_line = next(i + 1 for i, ln in enumerate(bad_src.splitlines()) if "甲段" in ln)
    log_text = f"(./main.tex\n! Missing $ inserted.\nl.{bad_line} x\n"
    comp_bad = CompRes(
        engine="hjfy-pdflatex",
        ok=False,
        log_text=log_text,
        parsed_log=parse_log_text(log_text, project_root=tmp_path),
        rc=1,
    )
    pipe = XlatPipeline(MockTranslator(zh="新译文"))
    chunk_ins = {
        cid0: ChunkIn(
            chunk_id=cid0,
            content=s0.chunks[0].content,
            kind="para",
        )
    }
    rep, _res, v_lf = asyncio.run(
        alogfix_round(
            scans=scans,
            translations=trans,
            chunk_ins=chunk_ins,
            pipe=pipe,
            work=tmp_path,
            main_rel="main.tex",
            res=comp_bad,
            cap=1,
            recompile=lambda: pytest.fail("must not recompile after reject"),
            engine_name="hjfy-pdflatex",
            spans_by_file=spans_by_file,
            seq_marks=True,
        )
    )
    assert v_lf is None
    assert "inject rejected: latex209" in rep["note"]


def test_retranslate_non_contiguous_seq_uses_hit_index(tmp_path: Path) -> None:
    """``retranslate_chunk`` 按命中索引写回 ``updated_rows``，而非 ``target_seq`` 数组下标。"""
    base = tmp_path / "base"
    base.mkdir()
    src = "Paragraph long enough to form a single translation chunk.\n"
    (base / "main.tex").write_text(
        f"\\documentclass{{article}}\n\\begin{{document}}\n{src}\\end{{document}}\n",
        encoding="utf-8",
    )
    scan = parse_tex((base / "main.tex").read_text(encoding="utf-8"))
    chunk = scan.chunks[0]
    cid = chunk_db_id("main.tex", chunk.span.start, chunk.span.end)
    rows = [
        {
            "seq": _NON_CONTIG_SEQ,
            "chunk_id": cid,
            "src_file": "main.tex",
            "byte_start": chunk.span.start,
            "byte_end": chunk.span.end,
            "src_text": chunk.content,
            "kind": chunk.context,
            "status": "ok",
            "translation": "旧译文",
        }
    ]
    # Use a dummy failing translator? We want past updated_rows[target_idx] without needing real TeX.
    # Passing an existing work_dir with a failing engine stops after updating updated_rows (no IndexError).
    res = asyncio.run(
        retranslate_chunk(
            work_dir=tmp_path / "work",
            base_dir=base,
            main_rel="main.tex",
            target_seq=_NON_CONTIG_SEQ,
            chunk_rows=rows,
            translations={cid: "旧译文"},
            published_rev=1,
            engine_name="xelatex",
            translator=MockTranslator(zh="新译文"),
            config=RunConfig(work_dir=tmp_path / "work"),
            scans={"main.tex": scan},
        )
    )
    # Non-contiguous seq=10 must never raise IndexError (or fail with wrong row lookup).
    assert res.seq == _NON_CONTIG_SEQ
    assert res.chunk_id == cid


def test_build_tlxs_sent_groups_expands_nested_placeholders() -> None:
    """``_build_tlxs_sent_groups`` 递归展开嵌套占位符（而非浅层单遍 ``PH_RX.sub``）。"""
    rows = [
        {
            "seq": 0,
            "chunk_id": "c0",
            "src_text": "See [[OUT_1]] for details.",
            "translation": "参见 [[OUT_1]] 详情。",
            "status": "ok",
            "sent_groups": [[0, 26, 0, 18]],
        }
    ]
    frag_of = {
        "c0": {
            "[[OUT_1]]": "[[IN_2]]",
            "[[IN_2]]": r"\begin{equation}x=1\end{equation}",
        }
    }
    assert _build_tlxs_sent_groups(rows, frag_of) == {}

    # Billion-laughs / self-referential cycle must terminate under seen+budget guard
    bomb_rows = [
        {
            "seq": 0,
            "chunk_id": "c_bomb",
            "src_text": "See [[MATH_0]] end.",
            "translation": "参见 [[MATH_0]] 完。",
            "status": "ok",
            "sent_groups": [[0, 19, 0, 16]],
        }
    ]
    bomb_frag = {"c_bomb": {"[[MATH_0]]": "[[MATH_0]] [[MATH_0]]"}}
    _build_tlxs_sent_groups(bomb_rows, bomb_frag)


def test_task_chunks_uses_zh_slot_for_fallback_rows(client: TestClient) -> None:
    """``GET /api/task/{id}/chunks`` 对 ``fallback_orig`` 行返回空串 ``zh``，不泄露英文原文。"""
    tid = mk_api_task(client, "2401.00051", headers=_KEY)
    client.portal.call(
        partial(
            client.app.state.store.chunks.insert_chunks,
            tid,
            [
                {
                    "seq": 0,
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "byte_start": 0,
                    "byte_end": 5,
                    "src_text": "English source",
                    "kind": "para",
                    "status": "fallback_orig",
                    "translation": "English source",
                }
            ],
        )
    )
    body = client.get(f"/api/task/{tid}/chunks").json()
    assert body["chunks"][0]["en"] == "English source"
    assert body["chunks"][0]["zh"] == ""


def test_ip_quota_releases_on_delete_and_uses_default_concurrency(
    server_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """删任务释放 per-IP 配额桶；缺省并发引用 ``DEFAULT_CONCURRENCY``（非硬编码 ``3``）。"""
    server_client.portal.call(
        partial(
            server_client.app.state.settings_store.save,
            {"quota_max_tasks": 1},
        )
    )
    orig_load = server_client.app.state.settings_store.load
    monkeypatch.setattr(
        server_client.app.state.settings_store,
        "load",
        lambda: {**orig_load(), "concurrency": 0},
    )
    key_b = {"X-Texlate-Key": "sk-quota-b"}
    key_c = {"X-Texlate-Key": "sk-quota-c"}
    tid = mk_api_task(server_client, "2401.00093", headers=key_b)
    row = server_client.portal.call(server_client.app.state.store.get, tid)
    assert json.loads(row["config_json"])["concurrency"] == DEFAULT_CONCURRENCY

    blocked = server_client.post(
        "/api/arxiv/2401.00094/translate", json={}, headers=key_c
    )
    assert blocked.status_code == HTTPStatus.TOO_MANY_REQUESTS

    # Cancel first task; server_client runs with start_worker=False so clear queued slot before delete
    assert (
        server_client.post(f"/api/task/{tid}/cancel", headers=key_b).status_code
        == HTTPStatus.OK
    )
    server_client.app.state.runner._queued_counts.pop(tid, None)  # noqa: SLF001
    assert (
        server_client.delete(f"/api/task/{tid}", headers=key_b).status_code
        == HTTPStatus.OK
    )
    after = server_client.post(
        "/api/arxiv/2401.00094/translate", json={}, headers=key_c
    )
    assert after.status_code == HTTPStatus.ACCEPTED
    # Sweep on_delete releases quota; stale DB entry is pruned lazily on check_quota;
    # zero-byte task under bytes-only quota does not enter ip_quota.
    store = server_client.app.state.store
    deps = AppDeps(
        root=server_client.app.state.data_dir,
        store=store,
        bus=server_client.app.state.bus,
        runner=server_client.app.state.runner,
        settings_store=server_client.app.state.settings_store,
        channels_store=server_client.app.state.channels_store,
        salt="s",
        spool_dir=server_client.app.state.data_dir / "spool",
        babeldoc=None,
    )
    server_client.portal.call(
        partial(
            server_client.app.state.settings_store.save,
            {"retention_days": 1, "quota_max_tasks": 0, "quota_max_bytes": 1000},
        )
    )
    # Zero-byte request under bytes-only quota must not enter ip_quota
    fake_req = type(
        "Req",
        (),
        {
            "headers": {"x-texlate-key": "sk-quota-z"},
            "client": type("C", (), {"host": "10.0.0.9"})(),
            "state": type("S", (), {})(),
        },
    )()
    server_client.portal.call(
        partial(
            deps.create_and_enqueue,
            fake_req,
            kind="arxiv",
            arxiv_id="2401.00096",
            source_name="2401.00096",
            title="",
            model="m",
            target_lang="zh-CN",
            options={},
            prefer="fresh",
            cache_key=None,
            incoming_bytes=0,
        )
    )
    assert "10.0.0.9" not in deps.ip_quota

    tid_exp = mk_api_task(server_client, "2401.00095", headers=key_b)
    deps.record_ip_quota("10.0.0.1", tid_exp, 100)
    server_client.portal.call(partial(store.transition, tid_exp, "done", force=True))
    server_client.app.state.runner._queued_counts.pop(tid_exp, None)  # noqa: SLF001
    server_client.portal.call(
        lambda: (
            store.conn.execute(
                "UPDATE tasks SET finished_at = 1.0, updated_at = 1.0 WHERE id = ?",
                (tid_exp,),
            ),
            store.conn.commit(),
        )
    )
    server_client.portal.call(
        partial(
            _sweep_delete,
            store,
            server_client.app.state.settings_store,
            server_client.app.state.data_dir / "tasks",
            runner=server_client.app.state.runner,
            on_delete=deps.release_ip_quota,
        )
    )
    assert tid_exp not in deps.task_peer

    deps.record_ip_quota("127.0.0.1", "t_phantom_deleted", 50)
    auth = type(
        "A",
        (),
        {"tenant": "t_empty", "settings": {"quota_max_tasks": 1, "quota_max_bytes": 0}},
    )()
    server_client.portal.call(deps.check_quota, auth, 0, "127.0.0.1")
    assert "t_phantom_deleted" not in deps.task_peer


def test_snapshot_outside_fixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖快照外 6 处修复：aarch64 映射、Anthropic headers、biber 透传、autogloss 目标语言。"""
    # 1. Linux aarch64 -> arm64 asset lookup
    url, _sha, _bin = asset_for(HJFY_PDFLATEX_SPEC, "Linux", "aarch64")
    assert "linux-aarch64" in url

    # 2. Anthropic headers in gateway discovery.get_json
    seen_headers: dict[str, str] = {}

    def _handler(req: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(req.headers))
        return httpx.Response(200, json={"data": []})

    async def _call() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http:
            await get_json(
                http,
                "https://api.anthropic.com",
                "sk-ant-test",
                "/v1/models",
                lambda _r: None,
                dialect="anthropic",
            )

    asyncio.run(_call())
    assert seen_headers.get("x-api-key") == "sk-ant-test"
    assert seen_headers.get("anthropic-version") == "2023-06-01"
    assert "authorization" not in seen_headers

    # 3. ops_bib._run_biber_all forwards env and extra_rw from eng
    (tmp_path / "main.bcf").write_text("", encoding="utf-8")
    seen_biber: dict[str, Any] = {}

    def _fake_biber(stem: str, **kw: object) -> tuple[int, str, float, bool]:
        seen_biber["stem"] = stem
        seen_biber.update(kw)
        return 0, "", 0.0, False

    class _FakeEng:
        texmfhome = tmp_path / "texmf"

        def env(self) -> dict[str, str]:
            return {"TEXMFHOME": str(self.texmfhome)}

    monkeypatch.setattr(ops_bib, "find_tool", lambda _n: "/usr/bin/biber")
    monkeypatch.setattr(ops_bib, "run_biber", _fake_biber)
    ctx = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="xelatex",
        engine_family="xelatex",
    )
    res = ops_bib._run_biber_all(ctx, _FakeEng())  # type: ignore[arg-type]  # noqa: SLF001
    assert res.applied is True
    assert seen_biber["env"] == {"TEXMFHOME": str(tmp_path / "texmf")}
    assert seen_biber["extra_rw"] == [tmp_path / "texmf"]

    # 4. autogloss target_lang parameterized
    seen_sys: list[str] = []

    def _ag_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_sys.append(body["messages"][0]["content"])
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [{"message": {"content": "[]"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    async def _run_ag() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_ag_handler)
        ) as http:
            client = ChatClient("http://mock.local:3033", "k", http=http)
            await ag.extract_terms(
                ["A long enough sentence about neural networks."],
                client,
                target_lang="Traditional Chinese",
            )

    asyncio.run(_run_ag())
    assert "Traditional Chinese" in seen_sys[0]
    assert "Simplified Chinese" not in seen_sys[0]
    assert "大语言模型" not in seen_sys[0]
    assert "Simplified Chinese" in ag._build_system_prompt("   ")  # noqa: SLF001


# ---------------------------------------------------------------- W0-3


def test_discover_and_local_health_exclude_none_and_lazy_git_commit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``discover``/local ``health`` 不泄漏 ``null``，``health`` 带 ``mode``，``_probe_git_commit`` 惰性缓存。"""
    local_h = client.get("/api/health").json()
    assert local_h["mode"] == "local"
    assert all(v is not None for v in local_h.values())
    from pydantic import TypeAdapter  # noqa: PLC0415

    assert TypeAdapter(HealthResponse).validate_python(local_h).mode == "local"

    # Discover excludes null fields (direct dict return, no JSONResponse bypass)
    monkeypatch.setattr(
        client.app.state.deps,
        "discover_overview_cache",
        LruTtlCache(ttl=60, max_entries=8),
    )

    async def _fake_overview(_client: object, _aid: str) -> dict[str, Any]:
        return {"available": True, "title": None, "summary": "ok"}

    monkeypatch.setattr(discover_mod, "_fetch_overview", _fake_overview)
    ov = client.get("/api/discover/overview/2401.00001").json()
    assert "title" not in ov
    assert ov["summary"] == "ok"

    # _probe_git_commit is lru_cached
    http_errors._probe_git_commit.cache_clear()  # noqa: SLF001
    calls = 0

    def _fake_which(_name: str) -> str | None:
        nonlocal calls
        calls += 1
        return None

    try:
        monkeypatch.setattr("texlate.server.http.errors.shutil.which", _fake_which)
        assert http_errors._probe_git_commit() == ""  # noqa: SLF001
        assert http_errors._probe_git_commit() == ""  # noqa: SLF001
        assert calls == 1
    finally:
        http_errors._probe_git_commit.cache_clear()  # noqa: SLF001


def test_server_health_explicit_mode_and_exclude_none(
    server_client: TestClient,
) -> None:
    """server ``/api/health`` 带显式 ``mode="server"`` 且不泄漏 ``null``。"""
    server_h = server_client.get("/api/health").json()
    assert server_h["mode"] == "server"
    assert all(v is not None for v in server_h.values())


def test_event_bus_skips_store_get_for_non_final_done(tmp_path: Path) -> None:
    """``EventBus.stream`` 仅在最后一条 ``done`` 事件时查询 SQLite 终态。"""
    store = Store(tmp_path / "tasks.db")
    store.open()
    try:
        bus = EventBus(store)
        row = store.create_task(
            task_id="t_bus_0001",
            kind="arxiv",
            target_lang="zh-CN",
            model="m",
            arxiv_id="2401.00002",
            source_name="2401.00002",
            title="",
            config={},
            options={},
            auth_source="header",
            tenant="t",
        )
        tid = str(row["id"])
        bus.publish(tid, "done", {"status": "failed"})
        bus.publish(tid, "stage", {"stage": "parsing"})
        store.transition(tid, "done", force=True)
        bus.publish(tid, "done", {"status": "done"})

        get_calls = 0
        orig_get = store.get

        def _counting_get(task_id: str) -> dict[str, Any] | None:
            nonlocal get_calls
            get_calls += 1
            return orig_get(task_id)

        store.get = _counting_get  # type: ignore[method-assign]

        async def _run() -> list[dict[str, Any]]:
            return [ev async for ev in bus.stream(tid, last_event_id=0)]

        out = asyncio.run(_run())
        assert [ev["type"] for ev in out] == ["stage", "done"]
        assert get_calls == 1
    finally:
        store.close()
