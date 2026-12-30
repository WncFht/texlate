"""§3.2/§3.3/§3.4 store 层：状态机守卫、启动恢复、cache_key 索引、事件重放。"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest
from conftest import mk_chunk_row, mk_task_row

from texlate.server.store import (
    ERROR_CODES,
    Store,
    StoreError,
    TransitionError,
    new_task_id,
    valid_task_id,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_TASK_ID_LEN = 18  # "t_" + 16 hex


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    """内存级 tmp 库；非 autouse。"""
    s = Store(tmp_path / "t.db")
    s.open()
    yield s
    s.close()


def test_resume_checks_kind_and_refreshes_spans(store: Store) -> None:
    """同 ID 和原文下，位置变化只刷新位置，类型变化需重译。"""
    tid = mk_task_row(store)["id"]
    row = mk_chunk_row(0)
    store.chunks.replace_revision(
        tid, [dict(row, status="ok", translation="译文", warnings='["w"]', attempts=1)]
    )
    moved = dict(row, src_file="other.tex", byte_start=10, byte_end=19)
    assert store.chunks.reconcile_parsed_chunks(tid, [moved]) == (1, 0)
    (saved,) = store.all_chunks(tid)
    assert saved.items() >= moved.items()
    assert saved["translation"] == "译文"
    assert saved["attempts"] == 1
    assert saved["warnings"] == '["w"]'

    changed = dict(moved, kind="title")
    assert store.chunks.reconcile_parsed_chunks(tid, [changed]) == (1, 1)
    (reset,) = store.all_chunks(tid)
    assert reset["kind"] == "title"
    assert reset["status"] == "pending"
    assert reset["translation"] is None
    assert store.get(tid)["done_chunks"] == 0


class TestTaskId:
    def test_shape(self) -> None:
        tid = new_task_id()
        assert tid.startswith("t_")
        assert len(tid) == _TASK_ID_LEN
        assert valid_task_id(tid)

    def test_rejects(self) -> None:
        assert not valid_task_id("")
        assert not valid_task_id("t_")  # 长度不够
        assert not valid_task_id("t_" + "z" * 16)  # 非 hex
        assert not valid_task_id("x_" + "0" * 16)
        assert not valid_task_id("t_../etc/passwd0")


class TestStateMachine:
    def test_create_defaults(self, store: Store) -> None:
        row = mk_task_row(store)
        assert row["status"] == "queued"
        assert row["auth_source"] == "none"
        assert row["tenant"] == "local"

    def test_cancel_active_ok(self, store: Store) -> None:
        row = mk_task_row(store)
        out = store.transition(row["id"], "cancelled")
        assert out["status"] == "cancelled"

    @pytest.mark.parametrize(
        "src", ["fault", "partial", "cancelled", "interrupted", "needs_auth"]
    )
    def test_retry_from_terminal(self, store: Store, src: str) -> None:
        row = mk_task_row(store)
        store.transition(row["id"], src, force=True)
        out = store.transition(row["id"], "queued")
        assert out["status"] == "queued"

    def test_retry_from_done_rejected(self, store: Store) -> None:
        row = mk_task_row(store)
        store.transition(row["id"], "done", force=True)
        with pytest.raises(TransitionError):
            store.transition(row["id"], "queued")

    def test_cancel_terminal_rejected(self, store: Store) -> None:
        row = mk_task_row(store)
        store.transition(row["id"], "done", force=True)
        with pytest.raises(TransitionError):
            store.transition(row["id"], "cancelled")

    def test_forward_needs_force(self, store: Store) -> None:
        row = mk_task_row(store)
        with pytest.raises(TransitionError):
            store.transition(row["id"], "translating")
        out = store.transition(row["id"], "translating", force=True)
        assert out["status"] == "translating"

    def test_missing_task(self, store: Store) -> None:
        with pytest.raises(StoreError):
            store.transition("t_" + "0" * 16, "cancelled")

    def test_queued_clears_error(self, store: Store) -> None:
        row = mk_task_row(store)
        store.transition(row["id"], "fault", force=True, error={"code": "parse"})
        out = store.transition(row["id"], "queued")
        assert out["error_json"] is None
        assert out["finished_at"] is None


class TestRecoverStartup:
    def test_active_to_interrupted(self, store: Store) -> None:
        row = mk_task_row(store)
        store.transition(row["id"], "translating", force=True)
        out = store.tasks.recover_startup()
        assert out == {"interrupted": 1, "needs_auth": 0}
        assert store.get(row["id"])["status"] == "interrupted"

    def test_header_source_to_needs_auth(self, store: Store) -> None:
        row = mk_task_row(store, auth_source="header")
        store.transition(row["id"], "compiling", force=True)
        out = store.tasks.recover_startup()
        assert out == {"interrupted": 0, "needs_auth": 1}
        assert store.get(row["id"])["status"] == "needs_auth"

    def test_queued_untouched(self, store: Store) -> None:
        row = mk_task_row(store)
        store.tasks.recover_startup()
        assert store.get(row["id"])["status"] == "queued"


class TestCacheKey:
    def test_unique_while_active(self, store: Store) -> None:
        mk_task_row(store, cache_key="ck1")
        with pytest.raises(sqlite3.IntegrityError):
            mk_task_row(store, cache_key="ck1")

    def test_done_frees_key(self, store: Store) -> None:
        row = mk_task_row(store, cache_key="ck2")
        store.transition(row["id"], "done", force=True)
        mk_task_row(store, cache_key="ck2")  # 不撞

    def test_find_active_and_reusable(self, store: Store) -> None:
        row = mk_task_row(store, cache_key="ck3")
        assert store.tasks.find_active_by_cache_key("ck3")["id"] == row["id"]
        assert store.tasks.find_reusable("ck3") is None
        store.transition(row["id"], "done", force=True)
        assert store.tasks.find_active_by_cache_key("ck3") is None
        assert store.tasks.find_reusable("ck3")["id"] == row["id"]

    def test_find_reusable_excludes_partial(self, store: Store) -> None:
        """partial 是降级交付不克隆——毒传播先例 t_f74894ebc691aaf4。"""
        row = mk_task_row(store, cache_key="ckp")
        store.transition(row["id"], "partial", force=True)
        assert store.tasks.find_reusable("ckp") is None
        store.transition(row["id"], "done", force=True)
        assert store.tasks.find_reusable("ckp")["id"] == row["id"]


def _chunk(seq: int) -> dict:
    return {
        "seq": seq,
        "chunk_id": f"c{seq}",
        "src_file": "a.tex",
        "byte_start": seq,
        "byte_end": seq + 1,
        "kind": "text",
        "src_text": f"t{seq}",
    }


class TestChunks:
    def test_insert_and_counts(self, store: Store) -> None:
        row = mk_task_row(store)
        store.chunks.insert_chunks(row["id"], [_chunk(0), _chunk(1)])
        assert store.chunks.has_chunks(row["id"])
        counts = store.chunks.chunk_counts(row["id"])
        assert counts == {"total": 2, "done": 0, "failed": 0}

    def test_flush_batch_counters(self, store: Store) -> None:
        row = mk_task_row(store)
        store.chunks.insert_chunks(row["id"], [_chunk(i) for i in range(3)])
        store.flush_chunk_batch(
            row["id"],
            [
                ("c0", {"status": "ok", "translation": "译0", "attempts": 1}),
                ("c1", {"status": "fallback_orig", "attempts": 1}),
                ("c2", {"status": "failed", "error_code": "validate"}),
            ],
            [("k1", "译0", "m", "zh-CN")],
            {"total": 3, "done": 3, "cached": 1, "failed": 2, "tokens": 7},
        )
        counts = store.chunks.chunk_counts(row["id"])
        # done = 已处理（ok+fallback_orig+failed）；failed = fallback_orig+failed
        assert counts == {"total": 3, "done": 3, "failed": 2}
        out = store.get(row["id"])
        assert out["done_chunks"] == 3  # noqa: PLR2004 - 三块样本
        assert out["failed_chunks"] == 2  # noqa: PLR2004 - fallback+failed
        assert out["cached_chunks"] == 1
        assert out["tokens"] == 7  # noqa: PLR2004 - flush 写入 token 合计
        chunks = {c["chunk_id"]: c for c in store.all_chunks(row["id"])}
        assert chunks["c0"]["translation"] == "译0"
        assert chunks["c1"]["status"] == "fallback_orig"
        assert chunks["c2"]["error_code"] == "validate"
        assert store.cache.cache_get("k1") == "译0"

    def test_warnings_persisted(self, store: Store) -> None:
        """T3：chunk warnings 落 chunks.warnings（JSON 列）。"""
        row = mk_task_row(store)
        store.chunks.insert_chunks(row["id"], [_chunk(0)])
        store.flush_chunk_batch(
            row["id"],
            [
                (
                    "c0",
                    {
                        "status": "fallback_orig",
                        "warnings": json.dumps(
                            ["slots unanswered"], ensure_ascii=False
                        ),
                        "attempts": 3,
                    },
                )
            ],
            [],
            {"total": 1, "done": 1, "failed": 1},
        )
        chunk = store.all_chunks(row["id"])[0]
        assert json.loads(chunk["warnings"]) == ["slots unanswered"]


class TestErrorCodes:
    def test_inject_reject_listed(self) -> None:
        """T7b：inject_reject 是合法错误码（inject 拒翻 → fault 落它）。"""
        assert "inject_reject" in ERROR_CODES


class TestIdempotencyKey:
    def test_create_extracts_column(self, store: Store) -> None:
        """options.idempotency_key 建行时提升为一等列（find_by_idempotency 走列查）。"""
        row = mk_task_row(store, options={"idempotency_key": "k-new"})
        assert row["idempotency_key"] == "k-new"
        assert store.tasks.find_by_idempotency("local", "k-new")["id"] == row["id"]
        assert store.tasks.find_by_idempotency("local", "nope") is None
        assert store.tasks.find_by_idempotency("other", "k-new") is None  # 租户隔离
        assert mk_task_row(store)["idempotency_key"] is None


class TestHotQueryPlans:
    """钉查询计划——热查询退成全表扫时索引形同虚设。"""

    def _plan(self, store: Store, sql: str, params: tuple) -> list[str]:
        return [
            str(r[3]) for r in store.conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)
        ]

    def test_idem_uses_composite(self, store: Store) -> None:
        plan = self._plan(
            store,
            "SELECT * FROM tasks WHERE tenant = ? AND idempotency_key = ?"
            " ORDER BY created_at DESC LIMIT 1",
            ("local", "k"),
        )
        assert any("idx_tasks_idem" in p for p in plan), plan

    def test_cachekey_uses_partial(self, store: Store) -> None:
        plan = self._plan(
            store,
            "SELECT * FROM tasks WHERE cache_key = ?"
            " AND status IN ('done','partial') ORDER BY created_at DESC LIMIT 1",
            ("ck",),
        )
        assert any("idx_tasks_cachekey" in p for p in plan), plan

    def test_warnings_uses_composite(self, store: Store) -> None:
        plan = self._plan(
            store,
            "SELECT data FROM task_events WHERE task_id = ? AND type = 'warning'"
            " ORDER BY seq DESC LIMIT ?",
            ("t_0000000000000000", 200),
        )
        assert any("idx_events_task_type_seq" in p for p in plan), plan


class TestUsage:
    def test_record_and_snapshot(self, store: Store) -> None:
        """T4：record_usage upsert 累加 + snapshot 带 usage。"""
        row = mk_task_row(store)
        assert store.usage.usage_for(row["id"]) is None
        snap = store.snapshot(row["id"], artifacts={})
        assert "usage" not in snap
        store.usage.record_usage(
            row["id"],
            model="m1",
            calls=2,
            prompt_tokens=100,
            completion_tokens=50,
            cached_tokens=20,
            latency_s=1.5,
        )
        store.usage.record_usage(
            row["id"],
            model="m1",
            calls=1,
            prompt_tokens=10,
            completion_tokens=5,
            cached_tokens=4,
            latency_s=0.5,
        )
        u = store.usage.usage_for(row["id"])
        assert u is not None
        assert u["calls"] == 3  # noqa: PLR2004 -- 2+1 upsert 累加
        assert u["prompt_tokens"] == 110  # noqa: PLR2004
        assert u["completion_tokens"] == 55  # noqa: PLR2004
        assert u["cached_tokens"] == 24  # noqa: PLR2004
        assert u["latency_s"] == pytest.approx(2.0)
        snap = store.snapshot(row["id"], artifacts={})
        assert snap["usage"]["calls"] == 3  # noqa: PLR2004

    def test_ddl_includes_current_columns_and_idem_index(self, tmp_path: Path) -> None:
        """新建库 DDL 直接包含全部列与 ``idx_tasks_idem`` 索引。"""
        s = Store(tmp_path / "fresh.db")
        s.open()
        try:
            usage_cols = {
                str(r["name"]) for r in s.conn.execute("PRAGMA table_info(task_usage)")
            }
            task_cols = {
                str(r["name"]) for r in s.conn.execute("PRAGMA table_info(tasks)")
            }
            chunk_cols = {
                str(r["name"]) for r in s.conn.execute("PRAGMA table_info(chunks)")
            }
            indexes = {
                str(r["name"])
                for r in s.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            assert "cached_tokens" in usage_cols
            assert "sent_groups" in chunk_cols
            assert {"idempotency_key", "published_rev", "published_engine"} <= task_cols
            assert "idx_tasks_idem" in indexes
            assert "idx_events_task_type_seq" in indexes
            assert s.conn.execute("PRAGMA user_version").fetchone()[0] == 7  # noqa: PLR2004
        finally:
            s.close()

    def test_incompatible_schema_version_rejected(self, tmp_path: Path) -> None:
        """存量非 v6 库快速失败，且合法 v6 库二次打开幂等。"""
        db_path = tmp_path / "v3.db"
        s_init = Store(db_path)
        s_init.open()
        s_init.conn.execute("PRAGMA user_version = 3")
        s_init.close()

        s_bad = Store(db_path)
        with pytest.raises(RuntimeError, match="unsupported database schema version 3"):
            s_bad.open()

        fresh = tmp_path / "v6.db"
        s1 = Store(fresh)
        s1.open()
        s1.close()
        s2 = Store(fresh)
        s2.open()
        try:
            assert s2.conn.execute("PRAGMA user_version").fetchone()[0] == 7  # noqa: PLR2004
        finally:
            s2.close()

    def test_migrate_v6_to_v7_backfills_last_read_at(self, tmp_path: Path) -> None:
        import sqlite3  # noqa: PLC0415

        from texlate.server.store.common import DDL  # noqa: PLC0415

        db_path = tmp_path / "texlate.db"
        v6_ddl = DDL.replace("  last_read_at REAL\n", "").replace(
            "started_at REAL, finished_at REAL,\n",
            "started_at REAL, finished_at REAL\n",
        )
        conn = sqlite3.connect(str(db_path))
        conn.executescript(v6_ddl)
        conn.execute(
            "INSERT INTO tasks (id, kind, status, target_lang, model, created_at, updated_at)"
            " VALUES ('t_0011223344556677', 'arxiv', 'done', 'zh-CN', 'm', 1.0, 2.0)"
        )
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
        conn.close()

        pos = tmp_path / "tasks" / "t_0011223344556677" / "reading.json"
        pos.parent.mkdir(parents=True)
        pos.write_text("{}", encoding="utf-8")
        expected_mtime = pos.stat().st_mtime

        s = Store(db_path)
        s.open()
        try:
            assert s.conn.execute("PRAGMA user_version").fetchone()[0] == 7  # noqa: PLR2004
            row = s.get("t_0011223344556677")
            assert row is not None
            assert row["last_read_at"] == expected_mtime
        finally:
            s.close()


class TestCachePutBatch:
    def test_empty_batch_is_noop(self, store: Store) -> None:
        store.cache.cache_put_batch([])
        count = store.conn.execute("SELECT COUNT(*) FROM translation_cache").fetchone()[
            0
        ]
        assert count == 0

    def test_multi_item_insert_and_upsert_preserves_hit_count_and_created_at(
        self, store: Store
    ) -> None:
        store.cache.cache_put_batch(
            [
                ("k1", "译1", "m1", "zh-CN"),
                ("k2", "译2", "m1", "zh-CN"),
                ("k3", "译3", "m2", "ja-JP"),
            ]
        )
        assert store.cache.cache_get("k1") == "译1"
        assert store.cache.cache_get("k2") == "译2"
        assert store.cache.cache_get("k3") == "译3"
        store.cache._drain_cache_hits()  # noqa: SLF001 -- 强制落盘验证冲突保留

        before = store.conn.execute(
            "SELECT hit_count, created_at FROM translation_cache WHERE key = 'k1'"
        ).fetchone()
        assert before["hit_count"] == 1

        # 再次写入冲突键：更新译件字段，保留 hit_count 与 created_at
        store.cache.cache_put_batch(
            [
                ("k1", "新译1", "m2", "zh-CN"),
                ("k4", "译4", "m2", "zh-CN"),
            ]
        )
        after = store.conn.execute(
            "SELECT translation, model, hit_count, created_at"
            " FROM translation_cache WHERE key = 'k1'"
        ).fetchone()
        assert after["translation"] == "新译1"
        assert after["model"] == "m2"
        assert after["hit_count"] == 1
        assert after["created_at"] == before["created_at"]
        assert store.cache.cache_get("k4") == "译4"


class TestEvents:
    def test_seq_monotonic(self, store: Store) -> None:
        row = mk_task_row(store)
        s1 = store.events.append_event(row["id"], "stage", {"stage": "parsing"})
        s2 = store.events.append_event(row["id"], "chunk", {"done": 1})
        assert s1 == 1
        assert s2 == s1 + 1
        assert store.events.last_seq(row["id"]) == s2

    def test_events_since(self, store: Store) -> None:
        row = mk_task_row(store)
        store.events.append_event(row["id"], "a", {})
        store.events.append_event(row["id"], "b", {"x": 1})
        evs = store.events.events_since(row["id"], 1)
        assert [e["type"] for e in evs] == ["b"]
        assert evs[0]["data"] == {"x": 1}


class TestSnapshot:
    def test_schema(self, store: Store) -> None:
        row = mk_task_row(store, title="T", arxiv_id="2401.00001")
        snap = store.snapshot(row["id"], artifacts={"zh_pdf": "/x"})
        assert snap["task_id"] == row["id"]
        assert snap["status"] == "queued"
        assert snap["artifacts"] == {"zh_pdf": "/x"}
        assert snap["counters"]["total"] == 0
        assert snap["error"] is None
        assert snap["readable"] is False
        assert snap["shareable"] is False
        assert snap["last_seq"] == 0

    def test_warnings_replayed(self, store: Store) -> None:
        """snapshot.warnings 重放 task_events 的 warning 事件（非恒空）。"""
        row = mk_task_row(store)
        assert store.snapshot(row["id"], artifacts={})["warnings"] == []
        store.events.append_event(row["id"], "stage", {"stage": "translating"})
        store.events.append_event(
            row["id"], "warning", {"code": "chunks_failed", "message": "2 块回退原文"}
        )
        store.events.append_event(
            row["id"], "warning", {"code": "mock_translator", "message": "占位"}
        )
        snap = store.snapshot(row["id"], artifacts={})
        assert snap["warnings"] == [
            "[chunks_failed] 2 块回退原文",
            "[mock_translator] 占位",
        ]
        assert snap["last_seq"] == 3  # noqa: PLR2004 -- stage+warning×2
