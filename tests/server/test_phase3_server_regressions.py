"""Phase 3 Track 3 服务端与存储回归测试。

覆盖：
- P0 #13：``TaskRunner.stop()`` 排空在跑任务后再返回，避免 ``store.close()`` 竞态；
- P0 #14：``DELETE /api/task/{id}`` 与 ``_sweep_delete`` 保护在途重译任务；
- P0 #15：``unpack_zip`` 真流式拦截伪造 ``file_size=1`` 与超限 zip-bomb，及 ``srccut``/``bibexport`` 有界读；
- Store ``isolation_level=None`` + 可重入 ``_tx()`` + 非 v6 库快速失败 + ``CacheRepo.prune``
  + ``wal_checkpoint`` + ``queue_position`` + ``KeptRepo`` 字节文案；
- 删 ``json_body_guard`` 后 413/415 仍由 ``JsonBodyCapMiddleware`` 完整执守；
- ``routers/refs.py`` 统一返回 ``invalid_request``。
"""

from __future__ import annotations

import asyncio
import io
import struct
import time
import zipfile
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from texlate.arxiv.unpack import UnpackError
from texlate.server import upload
from texlate.server.app import create_app
from texlate.server.events import EventBus
from texlate.server.reader import bibexport, srccut
from texlate.server.runner.core import TaskRunner
from texlate.server.settings import SettingsStore
from texlate.server.store import Store, StoreError, new_task_id
from texlate.server.sweep import _sweep_delete, sweep_once

if TYPE_CHECKING:
    from pathlib import Path


def _make_forged_size_zip(member_name: str, payload: bytes, forged_size: int) -> bytes:
    """构造 ``ZIP_DEFLATED`` 归档并伪造本地头与中央目录中的 ``file_size`` 字段。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member_name, payload)
    raw = bytearray(buf.getvalue())
    raw[22:26] = struct.pack("<I", forged_size)
    cd = raw.index(b"PK\x01\x02")
    raw[cd + 24 : cd + 28] = struct.pack("<I", forged_size)
    return bytes(raw)


def _make_zip(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, blob in members:
            zf.writestr(name, blob)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_runner_stop_drains_active_task_before_store_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0 #13：``TaskRunner.stop()`` 必须先取消并等在跑任务退出，再由 lifespan 关闭 Store。"""
    store = Store(tmp_path / "texlate.db")
    store.open()
    bus = EventBus(store)
    runner = TaskRunner(store, bus, tmp_path)
    started = asyncio.Event()
    cleanup_finished = False
    store_access_ok = False

    async def _slow_execute(
        self: TaskRunner,
        task_id: str,
        row: dict[str, Any],
        secrets: Any,  # noqa: ANN401
        cancel_flag: Any,  # noqa: ANN401
    ) -> None:
        nonlocal cleanup_finished, store_access_ok
        _ = (row, secrets)
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            # 模拟任务取消收尾期间对 SQLite 的最终写入
            await asyncio.sleep(0.05)
            assert cancel_flag.is_set()
            self.store.transition(
                task_id, "interrupted", force=True, message="graceful stop"
            )
            store_access_ok = True
            cleanup_finished = True
            raise

    monkeypatch.setattr(TaskRunner, "_execute_task", _slow_execute)
    tid = new_task_id()
    store.create_task(
        task_id=tid,
        kind="upload_tex",
        target_lang="zh-CN",
        model="stub",
    )
    runner.start()
    runner.enqueue(tid)
    await asyncio.wait_for(started.wait(), timeout=2.0)

    await runner.stop()
    # stop() 返回时子任务已完成清理且未孤儿化，此时关闭 store 不会发生竞态
    assert cleanup_finished is True
    assert store_access_ok is True
    assert runner._current is None  # noqa: SLF001
    row = store.get(tid)
    assert row is not None
    assert row["status"] == "interrupted"
    store.close()


def test_delete_task_rejects_inflight_retranslate(tmp_path: Path) -> None:
    """P0 #14：``DELETE /api/task/{id}`` 在任务处于在途重译队列时必须返回 409 并保全数据。"""
    tid = new_task_id()
    seed = Store(tmp_path / "texlate.db")
    seed.open()
    try:
        seed.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model="stub",
        )
        seed.transition(tid, "done", force=True)
        seed.chunks.insert_chunks(
            tid,
            [
                {
                    "seq": 0,
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "byte_start": 0,
                    "byte_end": 5,
                    "kind": "para",
                    "src_text": "Hello",
                }
            ],
        )
    finally:
        seed.close()
    base_dir = tmp_path / "tasks" / tid / "base"
    base_dir.mkdir(parents=True)
    (base_dir / "main.tex").write_text("Hello", encoding="utf-8")

    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        r_retr = client.post(f"/api/task/{tid}/chunk/0/retranslate")
        assert r_retr.status_code == HTTPStatus.ACCEPTED
        assert tid in app.state.runner.inflight_task_ids()

        resp = client.delete(f"/api/task/{tid}")
        assert resp.status_code == HTTPStatus.CONFLICT
        assert resp.json()["code"] == "invalid_transition"
        assert client.get(f"/api/task/{tid}").status_code == HTTPStatus.OK
        assert base_dir.is_dir()


@pytest.mark.asyncio
async def test_sweep_delete_skips_inflight_retranslate(tmp_path: Path) -> None:
    """P0 #14：``_sweep_delete`` 与 ``sweep_once`` 必须跳过正在重译/排队的终态任务。"""
    store = Store(tmp_path / "texlate.db")
    store.open()
    try:
        settings_store = SettingsStore(tmp_path)
        settings_store.save({"retention_days": 1})
        bus = EventBus(store)
        runner = TaskRunner(store, bus, tmp_path)

        tid_inflight = new_task_id()
        tid_expired = new_task_id()
        old_ts = time.time() - 10 * 86400
        for tid in (tid_inflight, tid_expired):
            store.create_task(
                task_id=tid,
                kind="upload_tex",
                target_lang="zh-CN",
                model="stub",
            )
            store.transition(tid, "done", force=True)
            store.conn.execute(
                "UPDATE tasks SET finished_at = ?, updated_at = ? WHERE id = ?",
                (old_ts, old_ts, tid),
            )
            store.chunks.insert_chunks(
                tid,
                [
                    {
                        "seq": 0,
                        "chunk_id": "c0",
                        "src_file": "main.tex",
                        "byte_start": 0,
                        "byte_end": 5,
                        "kind": "para",
                        "src_text": "Hello",
                    }
                ],
            )
            (tmp_path / "tasks" / tid / "base").mkdir(parents=True)

        runner.enqueue_retranslate(tid_inflight, 0)
        assert tid_inflight in runner.inflight_task_ids()

        await _sweep_delete(store, settings_store, tmp_path / "tasks", runner=runner)
        assert store.get(tid_inflight) is not None
        assert (tmp_path / "tasks" / tid_inflight / "base").is_dir()
        assert store.get(tid_expired) is None

        # sweep_once 顺带执行缓存裁剪与 WAL 检查点
        store.cache.flush_puts([("stale-k", "译文", "m", "zh-CN")])
        store.conn.execute(
            "UPDATE translation_cache SET last_hit_at = ? WHERE key = ?",
            (time.time() - 120 * 86400, "stale-k"),
        )
        await sweep_once(store, settings_store, runner, tmp_path / "tasks")
        assert store.cache.cache_get("stale-k") is None
    finally:
        store.close()


def test_unpack_zip_forged_file_size_and_streaming_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0 #15：伪造 ``file_size=1`` 的 zip-bomb 与真实解压超限均被真流式解压立即拦截且不留半成品。"""
    payload = b"A" * (128 * 1024)

    # 1) 伪造头部 file_size=1 的 zip-bomb
    forged_bomb = _make_forged_size_zip("bomb.tex", payload, forged_size=1)
    forged_zip = tmp_path / "forged.zip"
    forged_zip.write_bytes(forged_bomb)
    with zipfile.ZipFile(forged_zip) as zf:
        assert zf.getinfo("bomb.tex").file_size == 1
    dest_forged = tmp_path / "out_forged"
    with pytest.raises(UnpackError):
        upload.unpack_zip_path(forged_zip, dest_forged)
    assert not (dest_forged / "bomb.tex").exists()

    # 2) 单文件真实解压超 MAX_FILE_BYTES（64KB 真流式计数中止）
    real_zip = tmp_path / "real.zip"
    real_zip.write_bytes(_make_zip([("huge.tex", payload)]))
    monkeypatch.setattr(upload, "MAX_FILE_BYTES", 8192)
    dest_file_cap = tmp_path / "out_file_cap"
    with pytest.raises(UnpackError, match="max file size"):
        upload.unpack_zip_path(real_zip, dest_file_cap)
    assert not (dest_file_cap / "huge.tex").exists()

    # 3) 多文件合计真实解压超 INFLATED_CAP 预算
    multi_zip = tmp_path / "multi.zip"
    multi_zip.write_bytes(_make_zip([("a.tex", b"A" * 6000), ("b.tex", b"B" * 6000)]))
    monkeypatch.setattr(upload, "MAX_FILE_BYTES", 1024 * 1024)
    monkeypatch.setattr(upload, "INFLATED_CAP", 10000)
    dest_total_cap = tmp_path / "out_total_cap"
    with pytest.raises(UnpackError, match="inflated size exceeds cap"):
        upload.unpack_zip_path(multi_zip, dest_total_cap)
    assert not (dest_total_cap / "b.tex").exists()


def test_srccut_and_bibexport_bounded_archive_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0 #15：``srccut._BlobSrc`` 与 ``bibexport._iter_member_texts`` 对超大归档成员有界拦截。"""
    big_zip = tmp_path / "big.zip"
    big_zip.write_bytes(
        _make_zip(
            [("huge.tex", b"X" * 4096), ("small.bib", b"@article{k1, title={Ok}}\n")]
        )
    )

    monkeypatch.setattr("texlate.core.archive.ARCHIVE_MEMBER_CAP", 512)
    with srccut._BlobSrc(big_zip) as blob_src:  # noqa: SLF001
        assert blob_src.member("huge.tex") is None
        assert blob_src.member("small.bib") == b"@article{k1, title={Ok}}\n"

    monkeypatch.setattr(bibexport, "_ARCHIVE_MEMBER_CAP", 512)
    members = dict(bibexport._iter_member_texts_path(big_zip, "big.zip"))  # noqa: SLF001
    assert "huge.tex" not in members
    assert "small.bib" in members


def test_store_tx_reentrant_and_rejects_old_version(tmp_path: Path) -> None:
    """Store：``isolation_level=None``、可重入 ``_tx()`` 与 ``user_version=2`` 快速失败。"""
    old_db = tmp_path / "v2.db"
    s_init = Store(old_db)
    s_init.open()
    s_init.conn.execute("PRAGMA user_version = 2")
    s_init.close()

    with pytest.raises(RuntimeError, match="unsupported database schema version 2"):
        Store(old_db).open()

    store = Store(tmp_path / "v6.db")
    store.open()
    try:
        assert store.conn.isolation_level is None
        assert store.conn.execute("PRAGMA user_version").fetchone()[0] == 6  # noqa: PLR2004
        idx_names = {
            r[1] for r in store.conn.execute("PRAGMA index_list(translation_cache)")
        }
        assert "idx_cache_last_hit" in idx_names
        event_idx_names = {
            r[1] for r in store.conn.execute("PRAGMA index_list(task_events)")
        }
        assert "idx_events_task_type_seq" in event_idx_names

        tid_ok = new_task_id()
        with store._tx():  # noqa: SLF001
            store.create_task(
                task_id=tid_ok, kind="arxiv", target_lang="zh-CN", model="m1"
            )
            with store._tx():  # noqa: SLF001
                store.tasks.update_fields(tid_ok, title="nested-ok")
        assert (store.get(tid_ok) or {}).get("title") == "nested-ok"

        tid_fail = new_task_id()

        def _failing_nested_tx() -> None:
            with store._tx():  # noqa: SLF001
                store.create_task(
                    task_id=tid_fail, kind="arxiv", target_lang="zh-CN", model="m1"
                )
                with store._tx():  # noqa: SLF001
                    store.tasks.update_fields(tid_fail, title="should-rollback")
                msg = "boom"
                raise RuntimeError(msg)

        with pytest.raises(RuntimeError, match="boom"):
            _failing_nested_tx()
        assert store.get(tid_fail) is None
    finally:
        store.close()


def test_store_prune_wal_checkpoint_queue_position_and_kept_msg(
    tmp_path: Path,
) -> None:
    """Store：``CacheRepo.prune``、``wal_checkpoint``、``queue_position`` 与 ``kept_put`` 错误文案。"""
    store = Store(tmp_path / "store.db")
    store.open()
    try:
        now = time.time()
        store.cache.flush_puts(
            [
                ("k_old", "t0", "m", "zh-CN"),
                ("k_1", "t1", "m", "zh-CN"),
                ("k_2", "t2", "m", "zh-CN"),
                ("k_3", "t3", "m", "zh-CN"),
                ("k_4", "t4", "m", "zh-CN"),
            ]
        )
        for key, ts in (
            ("k_old", now - 100 * 86400),
            ("k_1", now - 40),
            ("k_2", now - 30),
            ("k_3", now - 20),
            ("k_4", now - 10),
        ):
            store.conn.execute(
                "UPDATE translation_cache SET last_hit_at = ? WHERE key = ?",
                (ts, key),
            )
        removed = store.cache.prune(max_age_days=90, max_rows=2)
        assert removed == 3  # noqa: PLR2004
        assert store.cache.cache_get("k_old") is None
        assert store.cache.cache_get("k_1") is None
        assert store.cache.cache_get("k_2") is None
        assert store.cache.cache_get("k_3") == "t3"
        assert store.cache.cache_get("k_4") == "t4"

        cp = store.wal_checkpoint("PASSIVE")
        assert len(cp) == 3  # noqa: PLR2004

        tid_q1 = new_task_id()
        tid_q2 = new_task_id()
        tid_hdr = new_task_id()
        store.create_task(task_id=tid_q1, kind="arxiv", target_lang="zh-CN", model="m1")
        store.create_task(task_id=tid_q2, kind="arxiv", target_lang="zh-CN", model="m1")
        store.create_task(
            task_id=tid_hdr,
            kind="arxiv",
            target_lang="zh-CN",
            model="m1",
            auth_source="header",
        )
        assert store.snapshot(tid_q1, artifacts={})["queue_position"] == 1
        assert store.snapshot(tid_q2, artifacts={})["queue_position"] == 2  # noqa: PLR2004
        assert "queue_position" not in store.snapshot(tid_hdr, artifacts={})

        store.tasks.update_fields(tid_q1, tokens=777)
        store.chunks.insert_chunks(
            tid_q1,
            [
                {
                    "seq": 0,
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "byte_start": 0,
                    "byte_end": 5,
                    "kind": "para",
                    "src_text": "Hi",
                }
            ],
        )
        with store._tx():  # noqa: SLF001 -- test fixture verifying tokens preserved
            store.chunks.update_chunk(
                tid_q1, "c0", {"status": "ok", "translation": "你好"}
            )
            counts = store.chunks.chunk_counts(tid_q1)
            store.tasks._set_fields(  # noqa: SLF001 -- test fixture verifying tokens preserved
                tid_q1,
                {
                    "total_chunks": counts["total"],
                    "done_chunks": counts["done"],
                    "cached_chunks": 0,
                    "failed_chunks": counts["failed"],
                    "progress": 100,
                },
            )
        assert (store.get(tid_q1) or {}).get("tokens") == 777  # noqa: PLR2004

        with pytest.raises(StoreError, match="bytes"):
            store.kept.kept_put(tid_q1, "big", {"text": "中" * 30000})
    finally:
        store.close()


def test_middleware_enforces_413_415_and_refs_uses_invalid_request(
    tmp_path: Path,
) -> None:
    """删除 ``json_body_guard`` 后，413/415 仍由中间件执守；``refs`` 统一返回 ``invalid_request``。"""
    tid = new_task_id()
    seed = Store(tmp_path / "texlate.db")
    seed.open()
    try:
        seed.create_task(task_id=tid, kind="arxiv", target_lang="zh-CN", model="m1")
    finally:
        seed.close()

    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        r415 = client.put(
            "/api/settings",
            content=b'{"concurrency": 2}',
            headers={"content-type": "text/plain"},
        )
        assert r415.status_code == HTTPStatus.UNSUPPORTED_MEDIA_TYPE
        assert r415.json()["code"] == "unsupported_media_type"

        huge = b'{"x":"' + (b"a" * (4 * 1024 * 1024 + 64)) + b'"}'
        r413 = client.put(
            "/api/settings",
            content=huge,
            headers={"content-type": "application/json"},
        )
        assert r413.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        assert r413.json()["code"] == "body_too_large"

        r_bad = client.get(f"/api/task/{tid}/refs.bib?all=notanint")
        assert r_bad.status_code == HTTPStatus.BAD_REQUEST
        assert r_bad.json()["code"] == "invalid_request"


def test_retry_task_rejects_inflight_retranslate(tmp_path: Path) -> None:
    """R2 Major #1：``POST /api/task/{id}/retry`` 遇在途重译任务须在转态与清理前返回 409。"""
    tid = new_task_id()
    seed = Store(tmp_path / "texlate.db")
    seed.open()
    try:
        seed.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model="stub",
        )
        seed.transition(tid, "done", force=True)
        seed.chunks.insert_chunks(
            tid,
            [
                {
                    "seq": 0,
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "byte_start": 0,
                    "byte_end": 5,
                    "kind": "para",
                    "src_text": "Hello",
                }
            ],
        )
    finally:
        seed.close()
    base_dir = tmp_path / "tasks" / tid / "base"
    base_dir.mkdir(parents=True)
    (base_dir / "main.tex").write_text("Hello", encoding="utf-8")

    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        r_retr = client.post(f"/api/task/{tid}/chunk/0/retranslate")
        assert r_retr.status_code == HTTPStatus.ACCEPTED
        assert tid in app.state.runner.inflight_task_ids()

        resp = client.post(f"/api/task/{tid}/retry", json={"main": "other.tex"})
        assert resp.status_code == HTTPStatus.CONFLICT
        assert resp.json()["code"] == "invalid_transition"
        assert client.get(f"/api/task/{tid}").json()["status"] == "done"
        assert (base_dir / "main.tex").is_file()


def test_cache_prune_step_chunks_deletions(tmp_path: Path) -> None:
    """R2 Major #4：``prune_step`` 每事务最多删 ``batch_size`` 行，``prune`` 分批清空。"""
    store = Store(tmp_path / "chunk_prune.db")
    store.open()
    try:
        old_ts = time.time() - 120 * 86400
        store.cache.flush_puts([(f"old_{i}", f"t{i}", "m", "zh-CN") for i in range(5)])
        store.conn.execute("UPDATE translation_cache SET last_hit_at = ?", (old_ts,))
        assert store.cache.prune_step(max_age_days=90, max_rows=100, batch_size=2) == 2  # noqa: PLR2004
        assert store.cache.prune_step(max_age_days=90, max_rows=100, batch_size=2) == 2  # noqa: PLR2004
        assert store.cache.prune_step(max_age_days=90, max_rows=100, batch_size=2) == 1
        assert store.cache.prune_step(max_age_days=90, max_rows=100, batch_size=2) == 0
    finally:
        store.close()


def test_store_tx_savepoint_isolates_inner_rollback(tmp_path: Path) -> None:
    """R2 Minor：嵌套 ``_tx()`` 捕获内层异常仅回滚 ``SAVEPOINT``，外层事务仍正常提交。"""
    store = Store(tmp_path / "sp.db")
    store.open()
    try:
        tid_outer = new_task_id()
        tid_inner = new_task_id()

        def _inner_fail() -> None:
            with store._tx():  # noqa: SLF001
                store.create_task(
                    task_id=tid_inner,
                    kind="arxiv",
                    target_lang="zh-CN",
                    model="m1",
                )
                msg = "inner-boom"
                raise RuntimeError(msg)

        with store._tx():  # noqa: SLF001
            store.create_task(
                task_id=tid_outer, kind="arxiv", target_lang="zh-CN", model="m1"
            )
            with pytest.raises(RuntimeError, match="inner-boom"):
                _inner_fail()
            store.tasks.update_fields(tid_outer, title="outer-survived")
        assert (store.get(tid_outer) or {}).get("title") == "outer-survived"
        assert store.get(tid_inner) is None
    finally:
        store.close()


def test_unpack_zip_rejects_existing_symlink_target(tmp_path: Path) -> None:
    """R2 Minor：``unpack_zip`` 不得跟随已存在的符号链接目标覆写外部文件。"""
    dest = tmp_path / "dest"
    dest.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("KEEP", encoding="utf-8")
    (dest / "evil.tex").symlink_to(outside)

    archive = tmp_path / "evil.zip"
    archive.write_bytes(_make_zip([("evil.tex", b"OVERWRITE")]))
    warnings = upload.unpack_zip_path(archive, dest)
    assert "reject_dir_clash:evil.tex" in warnings
    assert outside.read_text(encoding="utf-8") == "KEEP"


def test_reconcile_parsed_chunks_resets_changed_placeholders_and_preserves_unchanged(
    tmp_path: Path,
) -> None:
    """解析器升级（如 ``[[MATH_0]]``→``[[DMATH_0]]``）时，仅重置变化块并保留未变 ``ok`` 译文。"""
    store = Store(tmp_path / "rec.db")
    store.open()
    try:
        tid = new_task_id()
        store.create_task(task_id=tid, kind="arxiv", target_lang="zh-CN", model="m1")
        old_rows = [
            {
                "seq": 0,
                "chunk_id": "c0",
                "src_file": "main.tex",
                "byte_start": 0,
                "byte_end": 20,
                "kind": "para",
                "src_text": "Pure prose chunk.",
            },
            {
                "seq": 1,
                "chunk_id": "c1",
                "src_file": "main.tex",
                "byte_start": 21,
                "byte_end": 50,
                "kind": "para",
                "src_text": "Equation [[MATH_0]] end.",
            },
        ]
        store.chunks.insert_chunks(tid, old_rows)
        store.flush_chunk_batch(
            tid,
            [
                ("c0", {"status": "ok", "translation": "纯正文分块。"}),
                ("c1", {"status": "ok", "translation": "公式 [[MATH_0]] 结束。"}),
            ],
            [],
            {"total": 2, "done": 2, "cached": 0, "failed": 0, "progress": 85},
        )
        # 相同签名 → 零写盘无重置
        total, reset = store.chunks.reconcile_parsed_chunks(tid, old_rows)
        assert (total, reset) == (2, 0)

        # c1 占位符升级为 [[DMATH_0]] → c0 保留 ok，c1 归位 pending
        new_rows = [
            old_rows[0],
            {**old_rows[1], "src_text": "Equation [[DMATH_0]] end."},
        ]
        total, reset = store.chunks.reconcile_parsed_chunks(tid, new_rows)
        assert (total, reset) == (2, 1)
        after = {r["chunk_id"]: r for r in store.all_chunks(tid)}
        assert after["c0"]["status"] == "ok"
        assert after["c0"]["translation"] == "纯正文分块。"
        assert after["c1"]["status"] == "pending"
        assert after["c1"]["translation"] is None
        assert after["c1"]["src_text"] == "Equation [[DMATH_0]] end."
        snap = store.snapshot(tid, artifacts={}) or {}
        assert snap["counters"]["done"] == 1
        assert snap["counters"]["failed"] == 0
    finally:
        store.close()


def test_events_clear_warnings_drops_stale_warnings_on_retry(tmp_path: Path) -> None:
    """``retry`` 重跑清除上轮遗留 ``warning`` 事件，避免旧轮次告警与新轮次叠加显示。"""
    store = Store(tmp_path / "warn.db")
    store.open()
    try:
        tid = new_task_id()
        store.create_task(task_id=tid, kind="arxiv", target_lang="zh-CN", model="m1")
        store.events.append_event(
            tid, "warning", {"code": "chunks_failed", "message": "53 块回退原文"}
        )
        assert len((store.snapshot(tid, artifacts={}) or {})["warnings"]) == 1
        removed = store.events.clear_warnings(tid)
        assert removed == 1
        assert (store.snapshot(tid, artifacts={}) or {})["warnings"] == []
        store.events.append_event(
            tid, "warning", {"code": "chunks_failed", "message": "1 块回退原文"}
        )
        assert (store.snapshot(tid, artifacts={}) or {})["warnings"] == [
            "[chunks_failed] 1 块回退原文"
        ]
    finally:
        store.close()
