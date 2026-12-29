r"""Phase 2 Wave 2 Track D 集成回归测试（排版锚点、冻结前缀、译前判定、统一 LlmFixer 与单源账务）。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from conftest import RecordingEngine

from texlate.channels import probe as ch_probe
from texlate.channels import schema as ch_schema
from texlate.compile.engine import prepare_build
from texlate.compile.fixops.types import FixContext
from texlate.compile.texlog import parse_log_text
from texlate.latex.api import parse_tex
from texlate.latex.model import Chunk, ScanResult, Span
from texlate.latex.reconstruct import reconstruct, seq_mark_issues, strip_seq_marks
from texlate.pipeline._artifacts import compile_en_pdf, zip_zh_sources
from texlate.pipeline.config import PipelineCallbacks, RunConfig, RunResult, chunk_db_id
from texlate.pipeline.llmfix import LlmFixer
from texlate.pipeline.logfix import judge_unknown_envs
from texlate.pipeline.share import PIPELINE_SCHEMA, PIPELINE_VERSION, share_manifest
from texlate.pipeline.tex import run_tex_pipeline
from texlate.server.events import EventBus
from texlate.server.runner import (
    FallbackTranslator,
    Secrets,
    TaskRunner,
    make_segment_cache,
)
from texlate.server.runner.translate import run_translate_stage
from texlate.server.store import Store, new_task_id
from texlate.xlat.client import (
    CURRENT_USAGE_STAGE,
    REASONING_EFFORTS,
    ChatClient,
    ChatError,
    ChatOptions,
    ChatResult,
    EmptyContentError,
    LengthTruncatedError,
    Usage,
)
from texlate.xlat.pipeline import GatewayTranslator
from texlate.xlat.prompts import PROMPT_VERSION

if TYPE_CHECKING:
    from pathlib import Path

_MINI_DOC = (
    "\\documentclass{article}\n"
    "\\title{Sample Paper Title}\n"
    "\\begin{document}\n"
    "\\section{Introduction}\n"
    "First paragraph of English prose long enough to form a real translation chunk.\n"
    "\\end{document}\n"
)


# ---------------------------------------------------------------- R7: 存量 DB 无损升级与单源账务


class TestStoreUpgradeAndSingleSourceUsage:
    """R7：``PRAGMA user_version < 2`` 无损升级旧库 + ``record_usage`` 同事务同步 ``tasks.tokens``。"""

    def test_preexisting_db_user_version_0_upgrades_cleanly(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "legacy.db"
        # 构造旧版 user_version=0 库：task_usage 仅含老 8 列，保留 1 条存量任务与用量
        raw = sqlite3.connect(str(db_path))
        raw.executescript(
            """
            CREATE TABLE tasks (
              id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'done',
              stage TEXT, progress INTEGER NOT NULL DEFAULT 100, message TEXT NOT NULL DEFAULT '',
              title TEXT NOT NULL DEFAULT '', arxiv_id TEXT, source_name TEXT NOT NULL DEFAULT '',
              main_tex TEXT NOT NULL DEFAULT '', target_lang TEXT NOT NULL, model TEXT NOT NULL,
              config_json TEXT NOT NULL DEFAULT '{}', options_json TEXT NOT NULL DEFAULT '{}',
              auth_source TEXT NOT NULL DEFAULT 'none', tenant TEXT NOT NULL DEFAULT 'local',
              cache_key TEXT, idempotency_key TEXT, is_mock INTEGER NOT NULL DEFAULT 0,
              total_chunks INTEGER NOT NULL DEFAULT 0, done_chunks INTEGER NOT NULL DEFAULT 0,
              cached_chunks INTEGER NOT NULL DEFAULT 0, failed_chunks INTEGER NOT NULL DEFAULT 0,
              tokens INTEGER NOT NULL DEFAULT 500, error_json TEXT, worker_id TEXT,
              published_rev INTEGER NOT NULL DEFAULT 0, published_engine TEXT,
              created_at REAL NOT NULL, updated_at REAL NOT NULL,
              started_at REAL, finished_at REAL
            );
            CREATE TABLE task_usage (
              task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
              model TEXT NOT NULL DEFAULT '',
              calls INTEGER NOT NULL DEFAULT 0,
              prompt_tokens INTEGER NOT NULL DEFAULT 0,
              completion_tokens INTEGER NOT NULL DEFAULT 0,
              cached_tokens INTEGER NOT NULL DEFAULT 0,
              latency_s REAL NOT NULL DEFAULT 0,
              updated_at REAL NOT NULL
            );
            INSERT INTO tasks (id, kind, target_lang, model, created_at, updated_at)
              VALUES ('t_0000000000000001', 'arxiv', 'zh-CN', 'deepseek-chat', 1.0, 1.0);
            INSERT INTO task_usage
              (task_id, model, calls, prompt_tokens, completion_tokens, cached_tokens, latency_s, updated_at)
              VALUES ('t_0000000000000001', 'deepseek-chat', 5, 350, 150, 175, 2.5, 1.0);
            """
        )
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
        raw.close()

        store = Store(db_path)
        store.open()
        try:
            ver = store.conn.execute("PRAGMA user_version").fetchone()[0]
            assert ver == 6  # noqa: PLR2004 -- schema 版本 6
            legacy = store.get("t_0000000000000001")
            assert legacy is not None
            assert legacy["published_input"] is None
            cols = {r[1] for r in store.conn.execute("PRAGMA table_info(task_usage)")}
            assert {
                "cache_write_tokens",
                "reasoning_tokens",
                "truncated_calls",
                "by_stage_json",
            } <= cols
            # 存量数据完整保留，且派生 cache_hit_rate 正确
            usage = store.usage.usage_for("t_0000000000000001")
            assert usage is not None
            assert usage["prompt_tokens"] == 350  # noqa: PLR2004
            assert usage["completion_tokens"] == 150  # noqa: PLR2004
            assert usage["cached_tokens"] == 175  # noqa: PLR2004
            assert usage["cache_hit_rate"] == pytest.approx(0.5)
            assert usage["reasoning_tokens"] == 0
            assert usage["truncated_calls"] == 0
            assert usage["by_stage"] == {}
        finally:
            store.close()

        # 二次打开幂等无异常
        store2 = Store(db_path)
        store2.open()
        assert store2.conn.execute("PRAGMA user_version").fetchone()[0] == 6  # noqa: PLR2004
        store2.close()

    def test_preexisting_db_missing_is_mock_and_all_five_usage_cols_upgrades_cleanly(
        self, tmp_path: Path
    ) -> None:
        """R2-B1 回归：老库既缺 ``tasks.is_mock`` 又缺 5 个 ``task_usage`` 新列时无损升级并回填 ``is_mock``。"""
        db_path = tmp_path / "very_old.db"
        raw = sqlite3.connect(str(db_path))
        raw.executescript(
            """
            CREATE TABLE tasks (
              id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'done',
              stage TEXT, progress INTEGER NOT NULL DEFAULT 100, message TEXT NOT NULL DEFAULT '',
              title TEXT NOT NULL DEFAULT '', arxiv_id TEXT, source_name TEXT NOT NULL DEFAULT '',
              main_tex TEXT NOT NULL DEFAULT '', target_lang TEXT NOT NULL, model TEXT NOT NULL,
              config_json TEXT NOT NULL DEFAULT '{}', options_json TEXT NOT NULL DEFAULT '{}',
              auth_source TEXT NOT NULL DEFAULT 'none', tenant TEXT NOT NULL DEFAULT 'local',
              cache_key TEXT, idempotency_key TEXT,
              total_chunks INTEGER NOT NULL DEFAULT 0, done_chunks INTEGER NOT NULL DEFAULT 0,
              cached_chunks INTEGER NOT NULL DEFAULT 0, failed_chunks INTEGER NOT NULL DEFAULT 0,
              tokens INTEGER NOT NULL DEFAULT 0, error_json TEXT, worker_id TEXT,
              published_rev INTEGER NOT NULL DEFAULT 0, published_engine TEXT,
              created_at REAL NOT NULL, updated_at REAL NOT NULL,
              started_at REAL, finished_at REAL
            );
            CREATE TABLE task_usage (
              task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
              model TEXT NOT NULL DEFAULT '',
              calls INTEGER NOT NULL DEFAULT 0,
              prompt_tokens INTEGER NOT NULL DEFAULT 0,
              completion_tokens INTEGER NOT NULL DEFAULT 0,
              latency_s REAL NOT NULL DEFAULT 0,
              updated_at REAL NOT NULL
            );
            INSERT INTO tasks
              (id, kind, status, target_lang, model, options_json, cache_key, created_at, updated_at)
              VALUES
              ('t_0000000000000010', 'arxiv', 'done', 'zh-CN', 'm1', '{"mock_run": true}', 'ck_mock', 1.0, 1.0),
              ('t_0000000000000011', 'arxiv', 'done', 'zh-CN', 'm1', '{"mock_run": false}', 'ck_real', 1.0, 1.0),
              ('t_0000000000000012', 'arxiv', 'done', 'zh-CN', 'm1', 'not-valid-json', 'ck_bad', 1.0, 1.0);
            """
        )
        raw.close()

        store = Store(db_path)
        store.open()
        try:
            task_cols = {r[1] for r in store.conn.execute("PRAGMA table_info(tasks)")}
            assert "is_mock" in task_cols
            usage_cols = {
                r[1] for r in store.conn.execute("PRAGMA table_info(task_usage)")
            }
            assert {
                "cached_tokens",
                "cache_write_tokens",
                "reasoning_tokens",
                "truncated_calls",
                "by_stage_json",
            } <= usage_cols

            # 回填验证：mock_run: true → is_mock=1；其余（含损坏 JSON）→ 0
            r_mock = store.get("t_0000000000000010")
            r_real = store.get("t_0000000000000011")
            r_bad = store.get("t_0000000000000012")
            assert r_mock is not None
            assert r_mock["is_mock"] == 1
            assert r_real is not None
            assert r_real["is_mock"] == 0
            assert r_bad is not None
            assert r_bad["is_mock"] == 0

            # find_reusable / create_task / record_usage 全通
            assert store.tasks.find_reusable("ck_mock") is None
            reused = store.tasks.find_reusable("ck_real")
            assert reused is not None
            assert reused["id"] == "t_0000000000000011"

            new_tid = new_task_id()
            store.create_task(
                task_id=new_tid,
                kind="upload_tex",
                target_lang="zh-CN",
                model="deepseek-chat",
            )
            store.usage.record_usage(
                new_tid,
                model="deepseek-chat",
                calls=1,
                prompt_tokens=100,
                completion_tokens=40,
                cached_tokens=50,
                latency_s=0.3,
            )
            u = store.usage.usage_for(new_tid)
            assert u is not None
            assert u["cached_tokens"] == 50  # noqa: PLR2004
        finally:
            store.close()

    def test_record_usage_merges_stages_and_syncs_tasks_tokens_atomically(
        self, tmp_path: Path
    ) -> None:
        store = Store(tmp_path / "t.db")
        store.open()
        try:
            tid = new_task_id()
            store.create_task(
                task_id=tid,
                kind="upload_tex",
                target_lang="zh-CN",
                model="deepseek-chat",
            )
            store.usage.record_usage(
                tid,
                model="deepseek-chat",
                calls=3,
                prompt_tokens=1000,
                completion_tokens=400,
                cached_tokens=500,
                cache_write_tokens=100,
                reasoning_tokens=120,
                truncated_calls=1,
                by_stage={
                    "translate": {
                        "calls": 2,
                        "prompt_tokens": 700,
                        "completion_tokens": 300,
                        "cached_tokens": 400,
                        "cache_write_tokens": 100,
                        "reasoning_tokens": 80,
                        "truncated_calls": 0,
                        "latency_s": 1.2,
                    },
                    "retry": {
                        "calls": 1,
                        "prompt_tokens": 300,
                        "completion_tokens": 100,
                        "cached_tokens": 100,
                        "cache_write_tokens": 0,
                        "reasoning_tokens": 40,
                        "truncated_calls": 1,
                        "latency_s": 0.8,
                    },
                },
                latency_s=2.0,
            )
            # 模拟后续 retranslate 阶段增量记账
            store.usage.record_usage(
                tid,
                model="deepseek-chat",
                calls=1,
                prompt_tokens=200,
                completion_tokens=100,
                cached_tokens=120,
                cache_write_tokens=0,
                reasoning_tokens=30,
                truncated_calls=0,
                by_stage={
                    "retranslate": {
                        "calls": 1,
                        "prompt_tokens": 200,
                        "completion_tokens": 100,
                        "cached_tokens": 120,
                        "cache_write_tokens": 0,
                        "reasoning_tokens": 30,
                        "truncated_calls": 0,
                        "latency_s": 0.5,
                    }
                },
                latency_s=0.5,
            )
            usage = store.usage.usage_for(tid)
            assert usage is not None
            assert usage["calls"] == 4  # noqa: PLR2004
            assert usage["prompt_tokens"] == 1200  # noqa: PLR2004
            assert usage["completion_tokens"] == 500  # noqa: PLR2004
            assert usage["cached_tokens"] == 620  # noqa: PLR2004
            assert usage["cache_write_tokens"] == 100  # noqa: PLR2004
            assert usage["reasoning_tokens"] == 150  # noqa: PLR2004
            assert usage["truncated_calls"] == 1
            assert usage["cache_hit_rate"] == pytest.approx(round(620 / 1200, 4))
            assert set(usage["by_stage"]) == {"translate", "retry", "retranslate"}

            # tasks.tokens 同事务精确等于 prompt_tokens + completion_tokens
            row = store.get(tid)
            assert row is not None
            assert row["tokens"] == 1700  # noqa: PLR2004
        finally:
            store.close()


# ---------------------------------------------------------------- 缓存解耦 & 渠道契约


class TestCacheDecouplingAndChannels:
    """缓存键与 ``__version__`` / ``base_url`` 解耦，渠道推理档与探测参数对齐。"""

    def test_share_pipeline_version_decoupled_and_no_dup_prompt_version(self) -> None:
        assert PIPELINE_SCHEMA == "texlate-p2"
        assert PIPELINE_VERSION == PIPELINE_SCHEMA
        assert PROMPT_VERSION not in PIPELINE_VERSION
        man = share_manifest(
            arxiv_base="2401.00001",
            version=1,
            model="m",
            target_lang="zh-CN",
            glossary_hash="",
            options={},
        )
        assert man["prompt_ver"] == PROMPT_VERSION
        assert man["pipeline_ver"] == PIPELINE_SCHEMA

    def test_segment_cache_scoped_to_relay(self, tmp_path: Path) -> None:
        store = Store(tmp_path / "t.db")
        store.open()
        try:
            c1 = make_segment_cache(
                store,
                base_dir=tmp_path / "base",
                model="deepseek-chat",
                target_lang="zh-CN",
                secrets=Secrets(api_key="sk-1", base_url="https://relay-a.example/v1"),
                cfg={},
                options={},
                reasoning_effort="none",
            )
            c2 = make_segment_cache(
                store,
                base_dir=tmp_path / "base",
                model="deepseek-chat",
                target_lang="zh-CN",
                secrets=Secrets(api_key="sk-1", base_url="https://relay-b.example/v1"),
                cfg={},
                options={},
                reasoning_effort="none",
            )
            c1["seg-k"] = "译文"
            c2["seg-k"] = "译文"
            assert c1.drain()[0][0] != c2.drain()[0][0]
        finally:
            store.close()

    def test_channels_reasoning_efforts_synced_and_probe_respects_effort(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert ch_schema.REASONING_EFFORTS == REASONING_EFFORTS
        assert ch_schema.REASONING_EFFORTS == (
            "none",
            "minimal",
            "low",
            "medium",
            "high",
            "max",
        )
        for eff in ("none", "minimal"):
            m = ch_schema.ModelEntry.model_validate(
                {"model": "m1", "reasoning_effort": eff}
            )
            assert m.reasoning_effort == eff

        captured: list[dict[str, Any]] = []

        async def _fake_list_models(self: ChatClient) -> list[str]:
            _ = self
            return ["m-reason", "m-plain"]

        async def _fake_probe_chat(
            self: ChatClient,
            model: str,
            messages: list[dict[str, str]],
            opts: ChatOptions,
            *,
            req_timeout: httpx.Timeout | None = None,
        ) -> ChatResult:
            _ = (self, messages, req_timeout)
            captured.append(
                {
                    "model": model,
                    "temperature": opts.temperature,
                    "reasoning_effort": opts.reasoning_effort,
                }
            )
            return ChatResult(
                content="这是 [[MATH_1]] 与 [[MATH_2]]，参见 [[CITE_1]]。",
                reasoning="",
                finish_reason="stop",
                usage=Usage(),
                model=model,
                latency_s=0.1,
            )

        monkeypatch.setattr(ChatClient, "list_models", _fake_list_models)
        monkeypatch.setattr(ChatClient, "probe_chat", _fake_probe_chat)

        entries = [
            ch_schema.ModelEntry(model="m-reason", reasoning_effort="high"),
            ch_schema.ModelEntry(model="m-plain", reasoning_effort="none"),
        ]
        rep = asyncio.run(
            ch_probe.probe_channel(
                "http://127.0.0.1:9999", "sk-test", "openai", entries
            )
        )
        assert rep.models["m-reason"].verdict == "usable"
        assert rep.models["m-plain"].verdict == "usable"
        by_model = {c["model"]: c for c in captured}
        assert by_model["m-reason"]["reasoning_effort"] == "high"
        assert by_model["m-reason"]["temperature"] is None
        assert by_model["m-plain"]["reasoning_effort"] == "none"
        assert by_model["m-plain"]["temperature"] == pytest.approx(0.1)


# ---------------------------------------------------------------- 译前 env_judge + 统一 LlmFixer + Fallback cache_key


class TestPreTranslationEnvJudgeAndUnifiedFixer:
    """``env_judge`` 译前拦截、统一 ``LlmFixer`` 跨线程桥接与 ``FallbackTranslator`` 缓存键透传。"""

    def test_judge_unknown_envs_stage_and_params(self) -> None:
        seen: list[dict[str, Any]] = []

        class _JudgeTr:
            async def translate(self, **kw: object) -> str:
                seen.append({"stage": CURRENT_USAGE_STAGE.get(), **kw})
                return json.dumps({"mycode": False})

        verdicts = asyncio.run(judge_unknown_envs({"mycode": "x = 1"}, _JudgeTr()))  # type: ignore[arg-type]
        assert verdicts == {"mycode": False}
        assert len(seen) == 1
        assert seen[0]["stage"] == "env_judge"
        assert seen[0]["temperature"] == pytest.approx(0.1)
        assert seen[0]["max_tokens"] == 8192  # noqa: PLR2004

    def test_server_translate_stage_runs_env_judge_before_translation(
        self, tmp_path: Path
    ) -> None:
        store = Store(tmp_path / "t.db")
        store.open()
        try:
            bus = EventBus(store)
            tid = new_task_id()
            row = store.create_task(
                task_id=tid,
                kind="upload_tex",
                target_lang="zh-CN",
                model="deepseek-chat",
                options={"env_judge": True},
            )
            cid_code = chunk_db_id("main.tex", 0, 20)
            cid_prose = chunk_db_id("main.tex", 30, 110)
            prose_src = (
                "A normal English prose paragraph that should definitely be translated."
            )
            store.chunks.insert_chunks(
                tid,
                [
                    {
                        "seq": 0,
                        "chunk_id": cid_code,
                        "src_file": "main.tex",
                        "byte_start": 0,
                        "byte_end": 20,
                        "kind": "env_text",
                        "src_text": "CODE_TOKEN_NEVER_XLAT",
                    },
                    {
                        "seq": 1,
                        "chunk_id": cid_prose,
                        "src_file": "main.tex",
                        "byte_start": 30,
                        "byte_end": 110,
                        "kind": "para",
                        "src_text": prose_src,
                    },
                ],
            )
            scans = {
                "main.tex": ScanResult(
                    chunks=[
                        Chunk(
                            id=0,
                            context="env_text",
                            span=Span(0, 20),
                            content="CODE_TOKEN_NEVER_XLAT",
                            env="mycode",
                        ),
                        Chunk(
                            id=1,
                            context="para",
                            span=Span(30, 110),
                            content=prose_src,
                            env=None,
                        ),
                    ],
                    vtex="",
                    protected_tex="",
                    ph_map={},
                    macros={},
                )
            }
            calls: list[tuple[str, str]] = []

            class _SpyTr:
                model = "deepseek-chat"

                async def translate(self, **kw: object) -> str:
                    stage = CURRENT_USAGE_STAGE.get()
                    user = str(kw["user"])
                    calls.append((stage, user))
                    if stage == "env_judge":
                        return json.dumps({"mycode": False})
                    return "一段应当被正常翻译的英文正文段落。"

            runner = TaskRunner(
                store, bus, tmp_path, translator_factory=lambda _c: _SpyTr()
            )  # type: ignore[arg-type]
            tdir = tmp_path / "tasks" / tid
            (tdir / "base").mkdir(parents=True)

            prefix, _seg_cache = asyncio.run(
                run_translate_stage(
                    runner,
                    tid,
                    row,
                    Secrets(api_key="sk-test", model="deepseek-chat"),
                    tdir,
                    scans,
                    None,
                    __import__("threading").Event(),
                )
            )
            assert prefix is not None
            # 被 env_judge 拦截的代码块绝不出现在 translate 阶段调用中
            translate_calls = [u for st, u in calls if st == "translate"]
            assert translate_calls
            assert all("CODE_TOKEN_NEVER_XLAT" not in u for u in translate_calls)
            by_cid = {r["chunk_id"]: r for r in store.all_chunks(tid)}
            assert by_cid[cid_code]["status"] == "fallback_orig"
            assert by_cid[cid_code]["error_code"] == "env_judge"
            assert by_cid[cid_prose]["status"] == "ok"
        finally:
            store.close()

    def test_llm_fixer_bridges_via_run_coroutine_threadsafe_and_tags_stage(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n\\badcs\n\\end{document}\n",
            encoding="utf-8",
        )
        ctx = FixContext(
            wdir=tmp_path,
            main_rel="main.tex",
            engine_name="hjfy-pdflatex",
            engine_family="pdftex",
        )
        pl = parse_log_text(
            "! Undefined control sequence.\nl.3 \\badcs\n", project_root=tmp_path
        )
        recorded: list[tuple[str, int]] = []

        class _LoopBoundTr:
            model = "deepseek-chat"

            async def translate(self, **kw: object) -> str:
                _ = kw
                recorded.append(
                    (CURRENT_USAGE_STAGE.get(), id(asyncio.get_running_loop()))
                )
                return json.dumps(
                    {
                        "patches": [
                            {"file": "main.tex", "old": "\\badcs", "new": "fixed"}
                        ]
                    }
                )

        async def _run() -> None:
            loop = asyncio.get_running_loop()
            fixer = LlmFixer(translator=_LoopBoundTr(), loop=loop)  # type: ignore[arg-type]
            act = await asyncio.to_thread(fixer, ctx, pl)
            assert act.applied is True
            assert recorded == [("llmfix", id(loop))]
            assert "fixed" in (tmp_path / "main.tex").read_text(encoding="utf-8")

        asyncio.run(_run())

    def test_llm_fixer_fails_fast_on_dead_or_same_loop(self, tmp_path: Path) -> None:
        """R2-m5 回归：绑定 loop 未运行或在 loop 线程内同步调用时立即抛 ``RuntimeError``（不死锁 70s）。"""

        class _DummyTr:
            model = "m"

            async def translate(self, **_kw: object) -> str:
                return "{}"

        # 1) 未运行的 loop
        stopped_loop = asyncio.new_event_loop()
        stopped_loop.close()
        fixer_dead = LlmFixer(translator=_DummyTr(), loop=stopped_loop)  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="not running"):
            fixer_dead._run_ask("sys", "usr")  # noqa: SLF001

        # 2) 在已绑定 loop 线程内同步调用
        async def _same_thread() -> None:
            loop = asyncio.get_running_loop()
            fixer_same = LlmFixer(translator=_DummyTr(), loop=loop)  # type: ignore[arg-type]
            with pytest.raises(RuntimeError, match=r"same|thread|bound"):
                fixer_same._run_ask("sys", "usr")  # noqa: SLF001

        asyncio.run(_same_thread())
        _ = tmp_path

    def test_cached_and_resumed_real_run_never_corrupts_tasks_tokens(
        self, tmp_path: Path
    ) -> None:
        """R2-M2 回归：100% 缓存命中或续跑实测任务绝不用 ``char // 4`` 估算覆写 ``tasks.tokens``。"""
        store = Store(tmp_path / "tok.db")
        store.open()
        try:
            bus = EventBus(store)
            tid = new_task_id()
            row = store.create_task(
                task_id=tid,
                kind="upload_tex",
                target_lang="zh-CN",
                model="deepseek-chat",
            )
            cid = chunk_db_id("main.tex", 0, 80)
            src_text = (
                "A real English paragraph that hits the translation cache cleanly."
            )
            store.chunks.insert_chunks(
                tid,
                [
                    {
                        "seq": 0,
                        "chunk_id": cid,
                        "src_file": "main.tex",
                        "byte_start": 0,
                        "byte_end": 80,
                        "kind": "para",
                        "src_text": src_text,
                    }
                ],
            )
            # 模拟续跑任务：先前真实 LLM 调用已记账 777 tokens
            store.usage.record_usage(
                tid,
                model="deepseek-chat",
                calls=1,
                prompt_tokens=600,
                completion_tokens=177,
                latency_s=0.4,
            )
            row = store.get(tid) or row
            assert row["tokens"] == 777  # noqa: PLR2004

            # 预填段级缓存，使本次跑 100% 缓存命中（0 LLM 调用）
            tdir = tmp_path / "tasks" / tid
            (tdir / "base").mkdir(parents=True)
            secrets = Secrets(api_key="sk-test", model="deepseek-chat")
            seg_cache = make_segment_cache(
                store,
                base_dir=tdir / "base",
                model="deepseek-chat",
                target_lang="zh-CN",
                secrets=secrets,
                cfg={},
                options={},
                reasoning_effort="",
            )
            from texlate.xlat.pipeline import ChunkIn, XlatPipeline  # noqa: PLC0415

            class _NeverCalledTr:
                model = "deepseek-chat"

                async def translate(self, **_kw: object) -> str:
                    msg = "should not call LLM on 100% cache hit"
                    raise AssertionError(msg)

            pipeline = XlatPipeline(_NeverCalledTr())  # type: ignore[arg-type]
            chunk = ChunkIn(cid, src_text, "para")
            seg_cache.bind_document([chunk], pipeline.cfg, None)
            key = pipeline.seg_key(chunk)
            seg_cache[key] = "一段完整命中段级缓存的中文译文段落。"
            store.cache.flush_puts(seg_cache.drain())

            runner = TaskRunner(
                store, bus, tmp_path, translator_factory=lambda _c: _NeverCalledTr()
            )  # type: ignore[arg-type]
            asyncio.run(
                run_translate_stage(
                    runner,
                    tid,
                    row,
                    secrets,
                    tdir,
                    {},
                    None,
                    __import__("threading").Event(),
                )
            )
            after = store.get(tid)
            assert after is not None
            assert after["cached_chunks"] == 1
            # 真实用量 777 必须纹丝不动，绝不被 char // 4 估算值覆写
            assert after["tokens"] == 777  # noqa: PLR2004
        finally:
            store.close()

    def test_fallback_translator_forwards_prompt_cache_key_to_arms(self) -> None:
        seen_keys: list[tuple[str, str | None]] = []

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
                    reasoning_effort,
                )
                seen_keys.append((self.model, prompt_cache_key))
                if self.fail:
                    msg = "retryable boom"
                    raise ChatError(msg, status=503, retryable=True)
                return "译文"

        fb = FallbackTranslator(_Arm("m1", fail=True), [_Arm("m2")])  # type: ignore[arg-type]
        out = asyncio.run(
            fb.translate(
                system="sys",
                user="usr",
                temperature=0.2,
                max_tokens=100,
                prompt_cache_key="texlate:abc123",
            )
        )
        assert out == "译文"
        assert seen_keys == [("m1", "texlate:abc123"), ("m2", "texlate:abc123")]


# ---------------------------------------------------------------- 锚点导言 + CLI 用量报告


class TestAnchorsAndCliUsageReport:
    """``compile_en_pdf`` 导言注入、``ANCHOR_PREAMBLE`` 零误报失衡、CLI ``report['usage']``。"""

    def test_compile_en_pdf_injects_anchor_preamble_and_zip_keeps_marks(
        self, tmp_path: Path
    ) -> None:
        base_dir = tmp_path / "base"
        base_dir.mkdir()
        (base_dir / "main.tex").write_text(_MINI_DOC, encoding="utf-8")
        scans = {"main.tex": parse_tex(_MINI_DOC)}
        eng = RecordingEngine("hjfy-pdflatex")
        en_work = tmp_path / "en"
        en_pdf, _sigs = compile_en_pdf(
            base_dir,
            en_work,
            tmp_path / "en.pdf",
            "main.tex",
            eng,  # type: ignore[arg-type]
            scans,
            seq_marks=True,
            timeout=30.0,
            fixloop_on=False,
            callbacks=PipelineCallbacks(),
            probe_fn=lambda *_a, **_k: None,
        )
        assert en_pdf is not None
        en_tex = (en_work / "main.tex").read_text(encoding="utf-8")
        assert "\\DeclareRobustCommand{\\TLXCB}" in en_tex
        assert "\\TLXCB{" in en_tex
        assert seq_mark_issues(en_tex) == []

        # zh 侧 prepare_build 注入导言后，seq_mark_issues 零误报且 zip_zh_sources 保留全部锚点
        zh_dir = tmp_path / "zh"
        zh_dir.mkdir()
        zh_tex = reconstruct(scans["main.tex"], {0: "一段中文自然段。"}, mark_seq0=0)
        (zh_dir / "main.tex").write_text(zh_tex, encoding="utf-8")
        prepare_build(
            zh_dir, "main.tex", "hjfy-pdflatex", expect_cjk=True, seq_marks=True
        )
        prepared = (zh_dir / "main.tex").read_text(encoding="utf-8")
        assert seq_mark_issues(prepared) == []
        assert "\\DeclareRobustCommand{\\TLXCE}" in strip_seq_marks(prepared)
        zip_path = zip_zh_sources(zh_dir, tmp_path / "zh-src.zip")
        import zipfile  # noqa: PLC0415

        with zipfile.ZipFile(zip_path) as zf:
            zipped = zf.read("main.tex").decode("utf-8")
        assert "\\TLXCB{" in zipped
        assert "\\DeclareRobustCommand{\\TLXCE}" in zipped

    def test_resplice_keeps_anchor_preamble_and_invalidates_main_spans(
        self, tmp_path: Path
    ) -> None:
        """R1-M3/M4 回归：主文件剥锚后仍注入导言区供子文件使用，且 ``prepare_build`` 后失效主文件旧区间。"""
        from texlate.pipeline.logfix import (  # noqa: PLC0415
            LogAttr,
            TreeRun,
            resplice_files,
        )
        from texlate.xlat.pipeline import MockTranslator, XlatPipeline  # noqa: PLC0415

        main_src = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First paragraph in main file long enough to segment.\n\n"
            "Second paragraph in main file long enough to segment.\n"
            "\\end{document}\n"
        )
        main_p = tmp_path / "main.tex"
        main_p.write_text(main_src, encoding="utf-8")
        res = parse_tex(main_src)
        # 故意在块 0 塞入孤立 \TLXCE{} 触发 main.tex 剥锚降级
        trun = TreeRun(
            scans=[(main_p, res)],
            trans={0: {0: "译文一 \\TLXCE{} 坏锚。", 1: "第二段正常中文译文。"}},
            chunk_ins={},
            pipe=XlatPipeline(MockTranslator()),
            engine_name="hjfy-pdflatex",
        )
        resplice_files(trun, tmp_path, "main.tex", {0}, seq_marks=True)
        disk = main_p.read_text(encoding="utf-8")
        # R1-M3: 即使 main.tex 剥锚，prepare_build 仍须收到 seq_marks=True 并注入导言区
        assert "\\DeclareRobustCommand{\\TLXCB}" in disk
        # R1-M4: main.tex 的旧拼接区间必须已被失效，LogAttr 重新对齐后准确归因到块 1
        assert 0 not in trun.spans
        attr = LogAttr(trun, tmp_path)
        attr.file_state(0)
        line_c1 = next(
            i + 1
            for i, ln in enumerate(disk.splitlines())
            if "第二段正常中文译文" in ln
        )
        assert attr.attribute(0, line_c1) == 1

    def test_run_tex_pipeline_attaches_usage_report_for_gateway_translator(
        self, tmp_path: Path
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.tex").write_text(_MINI_DOC, encoding="utf-8")

        def _handler(request: httpx.Request) -> httpx.Response:
            _ = request
            return httpx.Response(
                200,
                json={
                    "model": "deepseek-chat",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "第一段英文正文译文，长度足够形成自然中文段落。",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 500,
                        "completion_tokens": 80,
                        "prompt_tokens_details": {"cached_tokens": 250},
                        "completion_tokens_details": {"reasoning_tokens": 20},
                    },
                },
            )

        async def _go() -> RunResult:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(_handler)
            ) as http_client:
                client = ChatClient(
                    "http://127.0.0.1:9999", "sk-test", http=http_client
                )
                tr = GatewayTranslator(client, "deepseek-chat")
                cfg = RunConfig(
                    work_dir=tmp_path / "work",
                    engine="hjfy-pdflatex",
                    model="deepseek-chat",
                    resid_sweep=False,
                    logfix_on=False,
                    fixloop_on=False,
                    compile_en=False,
                    engine_factory=RecordingEngine,  # type: ignore[arg-type]
                )
                return await run_tex_pipeline(src, cfg, translator=tr)

        res = asyncio.run(_go())
        assert "usage" in res.report
        u = res.report["usage"]
        assert u["calls"] >= 1
        assert u["prompt_tokens"] >= 500  # noqa: PLR2004
        assert u["cached_tokens"] >= 250  # noqa: PLR2004
        assert u["reasoning_tokens"] >= 20  # noqa: PLR2004
        assert u["cache_hit_rate"] == pytest.approx(0.5)
        assert "translate" in u["by_stage"]

    def test_fallback_translator_does_not_failover_on_truncation_or_empty(
        self,
    ) -> None:
        """截断/空响应须直接上抛交语义层二分，不切备用渠道且不触发渠道冷却。"""
        for exc_cls in (LengthTruncatedError, EmptyContentError):
            backup_called = False
            cooldown_called = False

            class _Primary:
                model = "primary-m"
                client = object()

                async def translate(self, **_kw: object) -> str:
                    msg = "truncated"
                    raise exc_cls(msg)  # noqa: B023

            class _Backup:
                model = "backup-m"
                client = object()

                async def translate(self, **_kw: object) -> str:
                    nonlocal backup_called
                    backup_called = True
                    return "should not be reached"

            def _on_err(_arm: object, _e: object) -> None:
                nonlocal cooldown_called
                cooldown_called = True

            fb = FallbackTranslator(
                _Primary(),  # type: ignore[arg-type]
                [_Backup()],  # type: ignore[arg-type]
                on_error=_on_err,
            )
            with pytest.raises(exc_cls):
                asyncio.run(
                    fb.translate(
                        system="s",
                        user="u",
                        temperature=0.1,
                        max_tokens=1024,
                    )
                )
            assert not backup_called
            assert not cooldown_called
