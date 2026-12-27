"""state：原子落盘 / append-only state.jsonl / 续跑 round-trip / 崩溃截断恢复 / 缓存键与隔离。"""

import json
import logging
import stat
import sys
from pathlib import Path

import pytest

from texlate.xlat import state as st

_PRIVATE_MODE = 0o600


def _read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(ln)
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]


class TestAtomicJson:
    def test_mode_600_and_content(self, tmp_path: Path) -> None:
        p = tmp_path / "x.json"
        st.atomic_json(p, {"a": 1})
        assert json.loads(p.read_text(encoding="utf-8")) == {"a": 1}
        if sys.platform != "win32":  # win32 chmod 近 no-op——mode 位断言无意义
            mode = stat.S_IMODE(p.stat().st_mode)
            assert mode == _PRIVATE_MODE

    def test_no_leftover_tmp(self, tmp_path: Path) -> None:
        p = tmp_path / "x.json"
        st.atomic_json(p, {"a": 1})
        st.atomic_json(p, {"a": 2})  # 覆盖写也不留 tmp
        leftovers = [f.name for f in tmp_path.iterdir() if ".tmp" in f.name]
        assert leftovers == []

    def test_creates_parent_dirs(self, tmp_path: Path) -> None:
        p = tmp_path / "deep" / "nested" / "x.json"
        st.atomic_json(p, [1])
        assert p.exists()


class TestStateStore:
    @pytest.mark.parametrize("field", ["model", "pipeline_version", "target_lang"])
    def test_resume_filters_each_run(self, tmp_path: Path, field: str) -> None:
        scope = {"model": "m", "pipeline_version": "v1", "target_lang": "zh-CN"}
        first = st.StateStore(tmp_path, **scope)
        first.start(1)
        first.record(
            st.ChunkRecord(
                chunk_id="one", source="Hello", translation="你好", kind="para"
            )
        )
        first.finish()
        other = st.StateStore(tmp_path, **{**scope, field: "other"})
        assert other.load() == (set(), {})
        other.start(1)
        other.record(
            st.ChunkRecord(
                chunk_id="one", source="Hello", translation="Hallo", kind="para"
            )
        )
        other.finish()
        assert first.load()[1]["one"].translation == "你好"
        assert other.load()[1]["one"].translation == "Hallo"

    def test_schema_and_resume_roundtrip(self, tmp_path: Path) -> None:
        store = st.StateStore(tmp_path, model="m", pipeline_version="v1")
        store.start(2)
        store.record(
            st.ChunkRecord(
                chunk_id="c1",
                source="src1",
                translation="译文1",
                kind="para",
                batched=True,
                batch_id="batch_0000",
                attempts=1,
            )
        )
        store.record(
            st.ChunkRecord(
                chunk_id="c2",
                source="src2",
                translation="src2",
                status="skipped",
                skipped=True,
                skip_reason="boom",
            ),
            error={"error": "boom"},
        )
        store.finish()

        p = tmp_path / "state.jsonl"
        assert p.exists()
        assert not (tmp_path / "state.json").exists()
        if sys.platform != "win32":
            assert stat.S_IMODE(p.stat().st_mode) == _PRIVATE_MODE

        rows = _read_jsonl(p)
        assert rows[0]["type"] == "meta"
        assert rows[0]["version"] == st.STATE_VERSION
        assert rows[0]["model"] == "m"
        assert rows[0]["total_chunks"] == 2  # noqa: PLR2004 -- schema 断言
        assert [r["record"]["chunk_id"] for r in rows if r["type"] == "chunk"] == [
            "c1",
            "c2",
        ]
        assert rows[-1]["type"] == "finish"
        assert rows[-1]["finished_at"]
        assert (tmp_path / "errors_report.json").exists()
        errs = json.loads((tmp_path / "errors_report.json").read_text(encoding="utf-8"))
        assert errs[0]["chunk_id"] == "c2"

        # 续跑：新实例同目录 → completed/results 回来
        store2 = st.StateStore(tmp_path)
        completed, recs = store2.load()
        assert completed == {"c1", "c2"}
        assert recs["c1"].translation == "译文1"
        assert recs["c1"].batched
        assert recs["c2"].skipped
        assert recs["c2"].skip_reason == "boom"

    def test_append_only_preserves_inode_no_rewrite(self, tmp_path: Path) -> None:
        """record() 纯追加写入（同 inode，只增不重写），消除 O(N^2) 写放大。"""
        store = st.StateStore(tmp_path)
        store.start(3)
        p = tmp_path / "state.jsonl"
        ino0 = p.stat().st_ino
        size0 = p.stat().st_size
        for i in range(3):
            store.record(st.ChunkRecord(chunk_id=f"c{i}", source="s", translation="t"))
            assert p.stat().st_ino == ino0
            assert p.stat().st_size > size0
            size0 = p.stat().st_size

    def test_truncated_trailing_line_recovers_prior_chunks(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """崩溃截断末行只 warn 跳过，不隔离整文件；续跑 record 新块不粘连残行。"""
        store = st.StateStore(tmp_path)
        store.start(2)
        store.record(st.ChunkRecord(chunk_id="c1", source="s1", translation="t1"))
        p = tmp_path / "state.jsonl"
        with p.open("a", encoding="utf-8") as fh:
            fh.write(
                '{"type":"chunk","record":{"chunk_id":"c2","sou'
            )  # 模拟半行崩溃（无 \n）
        with caplog.at_level(logging.WARNING, logger="texlate.xlat.state"):
            resumed = st.StateStore(tmp_path)
            completed, recs = resumed.load()
        assert completed == {"c1"}
        assert recs["c1"].translation == "t1"
        assert p.exists()  # 未被隔离
        assert list(tmp_path.glob("state-invalid-*.jsonl")) == []
        assert any("skipped" in r.message for r in caplog.records)

        # 续跑继续写 c2 后重载：必须先补换行再写，不能粘进残行导致 c2 丢失
        resumed.record(st.ChunkRecord(chunk_id="c2", source="s2", translation="t2"))
        completed2, recs2 = st.StateStore(tmp_path).load()
        assert completed2 == {"c1", "c2"}
        assert recs2["c1"].translation == "t1"
        assert recs2["c2"].translation == "t2"

    def test_truncated_mid_utf8_trailing_line_recovers_and_resumes(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """末行截断在多字节 UTF-8 序列中间：逐行解码只跳过坏行，不隔离整档且续跑可读回。"""
        store = st.StateStore(tmp_path)
        store.start(2)
        store.record(st.ChunkRecord(chunk_id="c1", source="s1", translation="译文1"))
        p = tmp_path / "state.jsonl"
        # "中" = b"\xe4\xb8\xad" —— 故意截在 2 字节处且无换行
        with p.open("ab") as fh:
            fh.write(
                b'{"type":"chunk","record":{"chunk_id":"c2","translation":"\xe4\xb8'
            )
        with caplog.at_level(logging.WARNING, logger="texlate.xlat.state"):
            resumed = st.StateStore(tmp_path)
            completed, recs = resumed.load()
        assert completed == {"c1"}
        assert recs["c1"].translation == "译文1"
        assert p.exists()
        assert list(tmp_path.glob("state-invalid-*.jsonl")) == []

        resumed.record(st.ChunkRecord(chunk_id="c2", source="s2", translation="译文2"))
        completed2, recs2 = st.StateStore(tmp_path).load()
        assert completed2 == {"c1", "c2"}
        assert recs2["c2"].translation == "译文2"

    def test_clean_run_no_errors_report(self, tmp_path: Path) -> None:
        """零 error 的干净跑不落独立 ``errors_report.json``。"""
        store = st.StateStore(tmp_path)
        store.start(1)
        store.record(st.ChunkRecord(chunk_id="c1", source="s", translation="t"))
        store.finish()
        assert not (tmp_path / "errors_report.json").exists()

    def test_corrupt_state_restarts(self, tmp_path: Path) -> None:
        p = tmp_path / "state.jsonl"
        p.write_text("{not json\n", encoding="utf-8")
        completed, recs = st.StateStore(tmp_path).load()
        assert completed == set()
        assert recs == {}
        # 与 load_cache 同口径：全档无有效行时改名隔离留诊断现场
        assert not p.exists()
        quarantined = list(tmp_path.glob("state-invalid-*.jsonl"))
        assert len(quarantined) == 1
        assert quarantined[0].read_text(encoding="utf-8") == "{not json\n"

    def test_version_mismatch_warns_and_proceeds(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """version ≠ STATE_VERSION → warn 记档、按当前格式尽力解析（非损坏不隔离）。"""
        store = st.StateStore(tmp_path)
        store.start(1)
        store.record(st.ChunkRecord(chunk_id="c1", source="s", translation="t"))
        store.finish()
        p = tmp_path / "state.jsonl"
        rows = _read_jsonl(p)
        rows[0]["version"] = "9.9"
        p.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
            encoding="utf-8",
        )
        with caplog.at_level(logging.WARNING, logger="texlate.xlat.state"):
            completed, recs = st.StateStore(tmp_path).load()
        assert completed == {"c1"}
        assert recs["c1"].translation == "t"
        assert p.exists()  # 版本差不隔离
        assert any("9.9" in r.message for r in caplog.records)

    def test_malformed_state_quarantined(self, tmp_path: Path) -> None:
        """JSON 合法但非 dict 行（全档零有效行）→ 隔离回空。"""
        p = tmp_path / "state.jsonl"
        p.write_text(json.dumps(["not", "a", "dict"]) + "\n", encoding="utf-8")
        completed, recs = st.StateStore(tmp_path).load()
        assert completed == set()
        assert recs == {}
        assert not p.exists()
        assert len(list(tmp_path.glob("state-invalid-*.jsonl"))) == 1

    def test_deep_state_quarantined(self, tmp_path: Path) -> None:
        """超深嵌套 JSON → RecursionError（非 JSONDecodeError）同样走隔离。"""
        p = tmp_path / "state.jsonl"
        p.write_text("[" * 50000 + "]" * 50000 + "\n", encoding="utf-8")
        completed, recs = st.StateStore(tmp_path).load()
        assert completed == set()
        assert recs == {}
        assert not p.exists()
        assert len(list(tmp_path.glob("state-invalid-*.jsonl"))) == 1

    def test_save_maps(self, tmp_path: Path) -> None:
        store = st.StateStore(tmp_path)
        store.save_maps(
            chunks_map={"c1": "src"},
            placeholders_map={"c1": ["[[MATH_1]]"]},
            term_dict={"attention": "注意力"},
        )
        assert (tmp_path / "chunks_map.json").exists()
        assert (tmp_path / "placeholders_map.json").exists()
        assert (tmp_path / "term_dict.json").exists()

    def test_save_every_batches_flush(self, tmp_path: Path) -> None:
        store = st.StateStore(tmp_path, save_every=2)
        store.start(2)
        store.record(st.ChunkRecord(chunk_id="c1", source="s", translation="t"))
        # 未到 save_every——state.jsonl 里只有 start() 写的 meta 行
        rows = _read_jsonl(tmp_path / "state.jsonl")
        assert [r["type"] for r in rows] == ["meta"]
        store.record(st.ChunkRecord(chunk_id="c2", source="s", translation="t"))
        rows = _read_jsonl(tmp_path / "state.jsonl")
        assert [r["record"]["chunk_id"] for r in rows if r["type"] == "chunk"] == [
            "c1",
            "c2",
        ]


class TestCache:
    def test_keys_deterministic_and_distinct(self) -> None:
        k1 = st.segment_key("src", "para")
        assert st.segment_key("src", "para") == k1
        assert st.segment_key("src", "caption") != k1
        assert st.segment_key("src2", "para") != k1
        assert st.segment_key("src", "para", invalidation_tags=["accent"]) != k1
        assert st.segment_key("src", "para", masked_snapshot="x") != k1

    def test_dead_json_disk_cache_removed(self) -> None:
        """遗留 JSON 磁盘缓存原型已删除，统一由上层 SQLite / 内存缓存承载。"""
        assert not hasattr(st, "file_cache_key")
        assert not hasattr(st, "load_cache")
        assert not hasattr(st.StateStore, "cache_path")
        assert not hasattr(st.StateStore, "load_cache")
        assert not hasattr(st.StateStore, "save_cache")
