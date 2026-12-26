"""Wave 2 Track 2A 回归测试：并行 ``en.pdf`` 预取、``seen_none`` 跨引擎去重与 ``reasoning_effort`` 透传。"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Any

import pytest
from conftest import MINI_TEX, RecordingEngine, mk_chunk_row, mk_store, mk_task_row

from texlate.compile.engine import CompRes, RouteDecision
from texlate.latex.api import parse_tex
from texlate.pipeline import tex_compile
from texlate.pipeline.config import PipelineCallbacks, RunConfig, RunResult
from texlate.server.events import EventBus
from texlate.server.runner import Secrets, TaskRunner
from texlate.server.runner import tex as runner_tex
from texlate.server.runner.translators import FallbackTranslator
from texlate.xlat.client import ChatError

if TYPE_CHECKING:
    from collections.abc import Coroutine
    from pathlib import Path

    from texlate.server.store import Store


def _fail_comp_res(engine: str) -> CompRes:
    return CompRes(
        ok=False,
        pdf=None,
        log_path=None,
        seconds=0.01,
        engine=engine,
        log_text="boom",
    )


class _FailPrimaryThenXeEngine(RecordingEngine):
    def compile(self, wdir: Path, main: str, **kw: object) -> CompRes:
        if self.name == "hjfy-pdflatex":
            return _fail_comp_res(self.name)
        return super().compile(wdir, main, **kw)  # type: ignore[arg-type]


async def _run_with_loop(runner: TaskRunner, tid: str, row: dict[str, Any]) -> None:
    runner._loop = asyncio.get_running_loop()  # noqa: SLF001
    runner._loop_tid = threading.get_ident()  # noqa: SLF001
    await runner_tex.run_tex_or_share(
        runner,
        tid,
        row,
        Secrets(api_key="sk-test", model="gpt-4o-mini"),
        threading.Event(),
        is_share_import=False,
    )


def _seed_upload_task(
    tmp_path: Path,
    *,
    options: dict[str, Any] | None = None,
    tex: str = MINI_TEX,
) -> tuple[TaskRunner, Store, str, dict[str, Any], Path]:
    store = mk_store(tmp_path)
    bus = EventBus(store)
    runner = TaskRunner(store, bus, tmp_path, engine_factory=RecordingEngine)  # type: ignore[arg-type]
    row = mk_task_row(
        store,
        kind="upload_tex",
        options={
            "resid_sweep": False,
            "logfix": False,
            "fixloop": False,
            **(options or {}),
        },
    )
    tid = str(row["id"])
    tdir = tmp_path / "tasks" / tid
    (tdir / "src").mkdir(parents=True)
    (tdir / "src" / ".fetch-done").write_text("", encoding="utf-8")
    (tdir / "base").mkdir(parents=True)
    (tdir / "base" / ".base-done").write_text("", encoding="utf-8")
    (tdir / "base" / "main.tex").write_text(tex, encoding="utf-8")
    store.tasks.update_fields(tid, main_tex="main.tex")
    row["main_tex"] = "main.tex"
    c0 = mk_chunk_row(0, chunk_id="cid-0", src_text="First para.", status="ok")
    c0["translation"] = "第一段。"
    store.chunks.insert_chunks(tid, [c0])
    store.flush_chunk_batch(
        tid,
        [("cid-0", {"status": "ok", "translation": "第一段。"})],
        [],
        {"total": 1, "done": 1, "cached": 0, "failed": 0, "tokens": 0, "progress": 85},
    )
    return runner, store, tid, row, tdir


def test_en_prefetch_overlaps_translate_and_is_reused_without_recompile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``en.pdf`` 预编译必须在 ``run_translate_stage`` 完成前启动，且被编译阶段直接复用不重编。"""
    runner, _store, tid, row, tdir = _seed_upload_task(tmp_path)
    en_started = threading.Event()
    en_calls: list[Path] = []
    seen_overlap = {"ok": False}

    def _fake_compile_en(
        _base_dir: Path,
        en_work: Path,
        out_en_pdf: Path,
        *_args: object,
        **_kwargs: object,
    ) -> tuple[Path | None, set[str]]:
        en_calls.append(en_work)
        en_started.set()
        out_en_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_en_pdf.write_bytes(b"%PDF-1.4 prefetched-en")
        return out_en_pdf, {"sig:en"}

    async def _fake_translate_stage(*_args: object, **_kwargs: object) -> None:
        # 等到 en 预取线程实际启动，证明与翻译阶段重叠执行
        assert await asyncio.to_thread(en_started.wait, 5.0)
        seen_overlap["ok"] = True

    monkeypatch.setattr(runner_tex, "compile_en_pdf", _fake_compile_en)
    monkeypatch.setattr(tex_compile, "compile_en_pdf", _fake_compile_en)
    monkeypatch.setattr(runner_tex, "run_translate_stage", _fake_translate_stage)

    asyncio.run(_run_with_loop(runner, tid, row))

    assert seen_overlap["ok"] is True
    assert len(en_calls) == 1
    assert "en-prefetch" in en_calls[0].parent.name
    # 预取临时目录在收尾后应已清理，而发布目录中的 en.pdf 保留完整内容
    assert not (tdir / "builds" / "rev-1-en-prefetch").exists()
    pub_en = tdir / "builds" / "rev-1-hjfy-pdflatex" / "en.pdf"
    assert pub_en.is_file()
    assert pub_en.read_bytes() == b"%PDF-1.4 prefetched-en"


def test_prefetched_none_en_pdf_does_not_recompile_on_primary_or_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """当预取 ``compile_en_pdf`` 返回 ``(None, sigs)`` 时，主引擎与 ``xelatex`` 回退均不得二次编译 ``en.pdf``。"""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "main.tex").write_text(MINI_TEX, encoding="utf-8")
    scans = {"main.tex": parse_tex(MINI_TEX)}
    work_dir = tmp_path / "work"
    en_calls = 0

    def _fail_compile_en(*_args: object, **_kwargs: object) -> tuple[None, set[str]]:
        nonlocal en_calls
        en_calls += 1
        return None, {"sig:missing-pkg"}

    monkeypatch.setattr(tex_compile, "compile_en_pdf", _fail_compile_en)

    async def _run() -> RunResult:
        prefetch = asyncio.create_task(asyncio.to_thread(_fail_compile_en))
        cfg = RunConfig(
            work_dir=work_dir,
            engine="auto",
            compile_en=True,
            resid_sweep=False,
            logfix_on=False,
            fixloop_on=False,
            engine_factory=_FailPrimaryThenXeEngine,  # type: ignore[arg-type]
        )
        return await tex_compile.compile_and_align_revision(
            base_dir=base_dir,
            work_dir=work_dir,
            rev=1,
            main_rel="main.tex",
            scans=scans,
            translations={},
            chunk_rows=[],
            config=cfg,
            callbacks=PipelineCallbacks(),
            en_prefetch_task=prefetch,
        )

    res = asyncio.run(_run())
    assert res.fallback_used is True
    assert res.engine == "xelatex"
    assert en_calls == 1


def test_en_prefetch_cancelled_and_awaited_when_translate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run_translate_stage`` 抛错或取消时，``en_task`` 必须收到中止信号并被回收，无任务泄漏。"""
    runner, _store, tid, row, tdir = _seed_upload_task(tmp_path)
    started = threading.Event()
    saw_cancel = threading.Event()
    captured_tasks: list[asyncio.Task[Any]] = []
    orig_create_task = asyncio.create_task

    def _spy_create_task(
        coro: Coroutine[object, object, object], *args: object, **kwargs: object
    ) -> asyncio.Task[object]:
        t = orig_create_task(coro, *args, **kwargs)  # type: ignore[arg-type]
        captured_tasks.append(t)
        return t

    def _blocking_compile_en(
        *_args: object,
        callbacks: PipelineCallbacks,
        **_kwargs: object,
    ) -> tuple[Path | None, set[str]]:
        started.set()
        for _ in range(200):
            if callbacks.cancelled():
                saw_cancel.set()
                return None, set()
            threading.Event().wait(0.01)
        return None, set()

    async def _boom_translate(*_args: object, **_kwargs: object) -> None:
        assert await asyncio.to_thread(started.wait, 5.0)
        msg = "translate failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(runner_tex.asyncio, "create_task", _spy_create_task)
    monkeypatch.setattr(runner_tex, "compile_en_pdf", _blocking_compile_en)
    monkeypatch.setattr(runner_tex, "run_translate_stage", _boom_translate)

    with pytest.raises(RuntimeError, match="translate failed"):
        asyncio.run(
            runner_tex.run_tex_or_share(
                runner,
                tid,
                row,
                Secrets(api_key="sk-test", model="gpt-4o-mini"),
                threading.Event(),
                is_share_import=False,
            )
        )

    assert captured_tasks
    assert all(t.done() for t in captured_tasks)
    assert saw_cancel.wait(2.0) is True
    assert not (tdir / "builds" / "rev-1-en-prefetch").exists()


def test_cross_engine_fallback_shares_seen_none_and_resid_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跨引擎回退应共享 ``seen_none`` 集合与 ``resid_cache``，避免重送已拒收残英。"""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "main.tex").write_text(MINI_TEX, encoding="utf-8")
    scans = {"main.tex": parse_tex(MINI_TEX)}
    work_dir = tmp_path / "work"
    seen_calls: list[tuple[bool, object, set[str] | None]] = []
    fake_resid_cache = object()

    class _DummyTr:
        model = "gpt-4o-mini"

        async def translate(self, **_kw: object) -> str:
            return "译文"

    async def _fake_sweep(
        _root: Path,
        _translator: object,
        *,
        cache: object = None,
        prefix: object = None,
        seen_none: set[str] | None = None,
    ) -> dict[str, int]:
        _ = prefix
        already = bool(seen_none and "kept span" in seen_none)
        seen_calls.append((already, cache, seen_none))
        if seen_none is not None:
            seen_none.add("kept span")
        return {
            "files": 1,
            "spans": 1,
            "uniq": 1,
            "calls": 0 if already else 1,
            "cache_hits": 0,
            "kept_en": 1,
            "replaced": 0,
        }

    monkeypatch.setattr(tex_compile, "sweep_tree", _fake_sweep)

    cfg = RunConfig(
        work_dir=work_dir,
        engine="auto",
        compile_en=False,
        resid_sweep=True,
        logfix_on=False,
        fixloop_on=False,
        engine_factory=_FailPrimaryThenXeEngine,  # type: ignore[arg-type]
    )
    res = asyncio.run(
        tex_compile.compile_and_align_revision(
            base_dir=base_dir,
            work_dir=work_dir,
            rev=1,
            main_rel="main.tex",
            scans=scans,
            translations={},
            chunk_rows=[],
            config=cfg,
            translator=_DummyTr(),  # type: ignore[arg-type]
            resid_cache=fake_resid_cache,
            callbacks=PipelineCallbacks(),
        )
    )
    assert res.fallback_used is True
    expected_attempts = 2
    assert len(seen_calls) == expected_attempts
    assert seen_calls[0][0] is False
    assert seen_calls[1][0] is True
    assert seen_calls[0][1] is fake_resid_cache
    assert seen_calls[1][1] is fake_resid_cache
    assert seen_calls[0][2] is seen_calls[1][2]


def test_fallback_translator_forwards_reasoning_effort() -> None:
    """``FallbackTranslator.translate`` 必须向主路径与备用路径透传 ``reasoning_effort``。"""
    seen: list[tuple[str, str | None]] = []

    class _Arm:
        def __init__(self, name: str, *, fail: bool = False) -> None:
            self.model = name
            self.channel_id = name
            self.client = object()
            self.fail = fail

        async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议参数面
            self,
            *,
            system: str,
            user: str,
            temperature: float,
            max_tokens: int,
            response_format: dict[str, str] | None = None,
            prompt_cache_key: str | None = None,
            reasoning_effort: str | None = None,
        ) -> str:
            _ = (
                system,
                user,
                temperature,
                max_tokens,
                response_format,
                prompt_cache_key,
            )
            seen.append((self.model, reasoning_effort))
            if self.fail:
                msg = "retryable failure"
                raise ChatError(msg, status=503, retryable=True)
            return "ok"

    fb = FallbackTranslator(_Arm("m1", fail=True), [_Arm("m2")])  # type: ignore[arg-type]
    out = asyncio.run(
        fb.translate(
            system="sys",
            user="usr",
            temperature=0.1,
            max_tokens=128,
            reasoning_effort="none",
        )
    )
    assert out == "ok"
    assert seen == [("m1", "none"), ("m2", "none")]


def test_should_prefetch_en_false_when_compile_and_align_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """即使 ``runner.engine_factory`` 已注入，若编排入口被 mock 也必须跳过预取。"""
    runner, _store, _tid, _row, _tdir = _seed_upload_task(tmp_path)
    route = RouteDecision(engines=("hjfy-pdflatex",))
    assert (
        runner_tex._should_prefetch_en(  # noqa: SLF001
            runner, is_share_import=False, route=route
        )
        is True
    )

    async def _mock_compile_and_align(**_kw: object) -> object:
        return None

    monkeypatch.setattr(
        runner_tex, "compile_and_align_revision", _mock_compile_and_align
    )
    assert (
        runner_tex._should_prefetch_en(  # noqa: SLF001
            runner, is_share_import=False, route=route
        )
        is False
    )


def test_en_prefetch_dir_cleaned_by_worker_after_outer_aborts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """外层先中止离开时不得在工作线程运行期间 ``rmtree``，由工作线程退出时自行清理。"""
    runner, _store, tid, row, tdir = _seed_upload_task(tmp_path)
    worker_started = threading.Event()
    allow_worker_exit = threading.Event()
    worker_exited = threading.Event()
    dir_existed_before_exit = {"ok": False}

    def _slow_compile_en(
        _base_dir: Path,
        en_work: Path,
        _out_en_pdf: Path,
        *_args: object,
        **_kwargs: object,
    ) -> tuple[Path | None, set[str]]:
        en_work.mkdir(parents=True, exist_ok=True)
        marker = en_work / "alive.txt"
        marker.write_text("busy", encoding="utf-8")
        worker_started.set()
        allow_worker_exit.wait(5.0)
        dir_existed_before_exit["ok"] = marker.is_file()
        worker_exited.set()
        return None, set()

    async def _boom_translate(*_args: object, **_kwargs: object) -> None:
        assert await asyncio.to_thread(worker_started.wait, 5.0)
        msg = "abort while worker active"
        raise RuntimeError(msg)

    monkeypatch.setattr(runner_tex, "compile_en_pdf", _slow_compile_en)
    monkeypatch.setattr(runner_tex, "run_translate_stage", _boom_translate)

    async def _scenario() -> None:
        task = asyncio.create_task(
            runner_tex.run_tex_or_share(
                runner,
                tid,
                row,
                Secrets(api_key="sk-test", model="gpt-4o-mini"),
                threading.Event(),
                is_share_import=False,
            )
        )
        with pytest.raises(RuntimeError, match="abort while worker active"):
            await task

        prefetch_dir = tdir / "builds" / "rev-1-en-prefetch"
        # 外层协程已返回但工作线程仍在运行：目录必须仍存在（无 rmtree 竞态）
        assert prefetch_dir.exists()
        allow_worker_exit.set()
        assert await asyncio.to_thread(worker_exited.wait, 5.0) is True
        assert dir_existed_before_exit["ok"] is True

        # 等待工作线程 finally 完成清理
        for _ in range(100):
            if not prefetch_dir.exists():
                break
            await asyncio.sleep(0.01)
        assert not prefetch_dir.exists()

    asyncio.run(_scenario())
