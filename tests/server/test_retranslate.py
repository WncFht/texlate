"""单块重译 job：``enqueue_retranslate`` → chunks.zh 更新 + dual.json 重写 + 失败不 fault。"""

from __future__ import annotations

import json
import time
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from conftest import (
    FakeEngine,
    live_app,
    make_app,
    mk_chunk_row,
    mk_task_row,
    upload_tex,
    wait_terminal,
)
from starlette.testclient import TestClient

from texlate.llm.gateway.client import ChatError
from texlate.llm.mock import MockTranslator
from texlate.server.store import Store

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

#: 重译标记串——MockTranslator(zh=…) 散文段替换桩，与初译「这是译文」可区分
_MARK = "重译标记"


class _MarkedTranslator:
    """``[compile_error]`` 语境切标记桩——主链初译与重译产出可区分。"""

    def __init__(self) -> None:
        self.plain = MockTranslator()
        self.marked = MockTranslator(zh=_MARK)

    async def translate(self, *, user: str, **kw: object) -> str:
        arm = self.marked if "[compile_error]" in user else self.plain
        return await arm.translate(user=user, **kw)


class _BoomTranslator:
    """``[compile_error]`` 语境抛传输错——``retranslate_chunk`` 归 ``None`` 臂。"""

    def __init__(self) -> None:
        self.plain = MockTranslator()

    async def translate(self, *, user: str, **kw: object) -> str:
        if "[compile_error]" in user:
            msg = "simulated transport failure"
            raise ChatError(msg)
        return await self.plain.translate(user=user, **kw)


def _store(db: Path) -> Store:
    """worker loop 线程外的只读观测口（conn 线程亲和，本线程另开实例）。"""
    s2 = Store(db)
    s2.open()
    return s2


def _wait_event(db: Path, tid: str, needle: str, timeout: float = 20.0) -> dict:
    """轮询 task_events 直到含 ``needle`` 的 log 行出现（job 终态观测面）。"""
    deadline = time.monotonic() + timeout
    evs: list[dict] = []
    while time.monotonic() < deadline:
        s2 = _store(db)
        try:
            evs = s2.events.events_since(tid, 0)
        finally:
            s2.close()
        hit = next(
            (e for e in evs if e["type"] == "log" and needle in str(e["data"])),
            None,
        )
        if hit is not None:
            return hit
        time.sleep(0.05)
    pytest.fail(f"no log event containing {needle!r}: {evs[-3:]}")


def _chunk(db: Path, tid: str, seq: int) -> dict:
    s2 = _store(db)
    try:
        return next(r for r in s2.all_chunks(tid) if int(r["seq"]) == seq)
    finally:
        s2.close()


def _retranslate_keeps_chunk(
    tmp_path: Path,
    *,
    needle: str,
    factory: Callable[[object], object] | None = None,
) -> tuple[FakeEngine, Path, str, dict, dict]:
    """失败臂公共流：upload→done→enqueue→等 ``needle`` 事件→原译保留/引擎零触碰。

    ``factory=None`` 即不注入 ``translator_factory``（无 BYOK 臂）；
    返回 ``(engine, db, tid, before, after)`` 供各钉补断言。
    """
    engine = FakeEngine()
    overrides: dict[str, object] = {
        "start_worker": True,
        "engine_factory": lambda _name: engine,
    }
    if factory is not None:
        overrides["translator_factory"] = factory
    app = make_app(tmp_path, **overrides)
    with TestClient(app) as c:
        tid = upload_tex(c)["task_id"]
        assert wait_terminal(c, tid)["status"] == "done"
        db = tmp_path / "data" / "texlate.db"
        before = _chunk(db, tid, 0)
        calls0 = len(engine.calls)
        c.portal.call(partial(c.app.state.runner.enqueue_retranslate, tid, 0))
        _wait_event(db, tid, needle)
        after = _chunk(db, tid, 0)
    assert after["translation"] == before["translation"]
    # 重译失败不重编——zh.pdf/产物面零触碰
    assert len(engine.calls) == calls0
    return engine, db, tid, before, after


class TestRetranslateJob:
    """``runner.enqueue_retranslate`` 串行域 job 的端到端口径。"""

    @pytest.fixture
    def retr_client(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> Iterator[tuple[TestClient, FakeEngine, Path]]:
        """MarkedTranslator + FakeEngine 的活 worker app；产出 (client, engine, db)。"""
        engine = FakeEngine()
        app = make_app(
            tmp_path,
            start_worker=True,
            translator_factory=lambda _ctx: _MarkedTranslator(),
            engine_factory=lambda _name: engine,
        )
        with TestClient(app) as c:
            yield c, engine, tmp_path / "data" / "texlate.db"

    def test_retranslate_updates_zh_dual_and_pdf(
        self,
        retr_client: tuple[TestClient, FakeEngine, Path],
    ) -> None:
        """重译落地：chunks.zh 换标记译 + zh/ 源树 + dual.json + zh.pdf 重编。"""
        c, engine, db = retr_client
        tid = upload_tex(c)["task_id"]
        snap = wait_terminal(c, tid)
        assert snap["status"] == "done"
        before = _chunk(db, tid, 0)
        assert _MARK not in str(before["translation"])
        calls0 = len(engine.calls)
        c.portal.call(partial(c.app.state.runner.enqueue_retranslate, tid, 0))
        _wait_event(db, tid, "chunk #0 已重译")
        after = _chunk(db, tid, 0)
        assert _MARK in str(after["translation"])
        assert after["status"] == "ok"
        assert after["error_code"] in (None, "")
        # 任务本体不迁终态——重译是终态后的旁路 job
        s2 = _store(db)
        try:
            row = s2.get(tid)
            assert row is not None
            assert row["status"] == "done"
            files = s2.files.list_files(tid)
        finally:
            s2.close()
        assert "zh_pdf" in files
        assert "dual_json" in files
        assert row["published_rev"] == 2  # noqa: PLR2004 -- rev-1 -> rev-2
        # zh.pdf 重编走过（FakeEngine 一记）+ builds/rev-2-<eng>/zh 源树 resplice 出标记译
        assert len(engine.calls) > calls0
        root = c.app.state.data_dir / "tasks" / tid
        dual_path = root / files["dual_json"]["path"]
        zh_dir = dual_path.parent / "zh"
        zh_blobs = "\n".join(
            f.read_text(encoding="utf-8", errors="replace")
            for f in zh_dir.rglob("*.tex")
        )
        assert _MARK in zh_blobs
        dual = json.loads(dual_path.read_text(encoding="utf-8"))
        zh0 = next(ch for ch in dual["chunks"] if int(ch["seq"]) == 0)
        assert _MARK in str(zh0["zh"])

    def test_transport_failure_keeps_translation_and_status(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        """传输崩 → error_code=provider_error 记名，原译/终态原样保留。"""
        _eng, db, tid, before, after = _retranslate_keeps_chunk(
            tmp_path,
            needle="传输层失败",
            factory=lambda _ctx: _BoomTranslator(),
        )
        assert after["status"] == before["status"]
        assert after["error_code"] == "provider_error"
        # 任务本体不迁终态——重译失败是终态后的旁路 job
        s2 = _store(db)
        try:
            row = s2.get(tid)
        finally:
            s2.close()
        assert row is not None
        assert row["status"] == "done"

    def test_no_key_skips_mock_overwrite(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        """无 BYOK key + 无注入厂 → 拒绝落 MockTranslator 占位译文（闸守真译）。

        M1 建行闸后无 key 建行即 ``needs_auth``、到不了 done——直建行造
        done 现场（chunk + splice 标记），``enqueue_retranslate`` 不带
        secrets 即无 key 臂；观测「无 BYOK」跳过重译、原译不被覆写。
        """
        engine = FakeEngine()
        app = make_app(
            tmp_path,
            start_worker=True,
            engine_factory=lambda _name: engine,
        )
        with TestClient(app) as c:
            store = c.app.state.store

            def setup() -> str:
                row = mk_task_row(store)
                tid = str(row["id"])
                store.chunks.insert_chunks(tid, [mk_chunk_row(0)])
                store.chunks.update_chunk(
                    tid, "c0", {"translation": "这是译文", "status": "ok"}
                )
                store.conn.commit()
                store.transition(tid, "done", force=True)
                base = c.app.state.data_dir / "tasks" / tid / "base"
                base.mkdir(parents=True)
                (base / "main.tex").write_text(
                    "\\documentclass{article}\\begin{document}hello\\end{document}\n",
                    encoding="utf-8",
                )
                return tid

            tid = c.portal.call(setup)
            db = tmp_path / "data" / "texlate.db"
            before = _chunk(db, tid, 0)
            c.portal.call(partial(c.app.state.runner.enqueue_retranslate, tid, 0))
            _wait_event(db, tid, "无 BYOK")
            after = _chunk(db, tid, 0)
        assert after["translation"] == before["translation"]
        assert len(engine.calls) == 0  # 跳过重译不触碰编译面


class TestEnqueueGates:
    """``enqueue_retranslate`` 闸与路由同口径：KeyError/ValueError 分流。"""

    def test_gates(
        self,
        tmp_path: Path,
        clean_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        engine = FakeEngine()
        app = make_app(
            tmp_path,
            start_worker=True,
            translator_factory=lambda _ctx: MockTranslator(),
            engine_factory=lambda _name: engine,
        )
        with TestClient(app) as c:
            runner = c.app.state.runner
            store = c.app.state.store
            with pytest.raises(KeyError):
                c.portal.call(partial(runner.enqueue_retranslate, "nope", 0))
            # ACTIVE 任务（queued）→ ValueError
            tid = c.portal.call(partial(mk_task_row, store))["id"]
            with pytest.raises(ValueError, match="not retranslatable"):
                c.portal.call(partial(runner.enqueue_retranslate, tid, 0))
            # done 但无 base/ 树 → ValueError
            c.portal.call(partial(store.transition, tid, "done", force=True))
            with pytest.raises(ValueError, match="base/"):
                c.portal.call(partial(runner.enqueue_retranslate, tid, 0))
            # done + base/ + 无该 seq → ValueError
            base = c.app.state.data_dir / "tasks" / tid / "base"
            base.mkdir(parents=True)
            with pytest.raises(ValueError, match="no chunk"):
                c.portal.call(partial(runner.enqueue_retranslate, tid, 9))


def test_retranslate_same_text_has_target_specific_publication_proof(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001 -- fixture 清理环境
) -> None:
    """旧页面的段号和新页面撞号时拒绝；同文重译仍有独立发布回执。"""
    app = live_app(tmp_path, lambda _: MockTranslator(zh="原译"))
    with TestClient(app) as client:
        tid = upload_tex(client)["task_id"]
        assert wait_terminal(client, tid)["status"] == "done"
        url = f"/api/task/{tid}"
        before = client.get(f"{url}/chunks?seqs=0").json()
        chunk_id = before["chunks"][0]["chunk_id"]
        dual_url = client.get(f"{url}/reader").json()["dual_url"]
        version = dual_url.split("version=")[-1]
        endpoint = f"{url}/chunk/0/retranslate"
        target = {"chunk_id": chunk_id, "dual_version": version}
        for stale in ({"chunk_id": "old"}, {"dual_version": "old"}):
            conflict = client.post(endpoint, params=target | stale)
            assert conflict.status_code == HTTPStatus.CONFLICT
            assert conflict.json()["code"] == "version_mismatch"

        ack = client.post(endpoint, params=target)
        assert ack.status_code == HTTPStatus.ACCEPTED, ack.text
        key = "X-Texlate-Retranslate-Cursor"
        cursor = ack.headers[key]
        _wait_event(tmp_path / "data" / "texlate.db", tid, "chunk #0 已重译")
        result = client.get(f"{url}/chunks?seqs=0", headers={key: cursor})
        assert result.json() == before
        assert result.headers[key] == cursor
        other = client.get(f"{url}/chunks?seqs=1", headers={key: cursor})
        assert key not in other.headers
        execution, seq, after = cursor.split(":")
        old = f"{int(execution) - 1}:{seq}:{after}"
        for target_seq in (0, 9999):
            stale = client.get(f"{url}/chunks?seqs={target_seq}", headers={key: old})
            assert stale.status_code == HTTPStatus.CONFLICT
