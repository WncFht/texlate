"""翻译阶段事件只报告发生的工作，修复请求沿用最新进度。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import pytest
from conftest import mk_chunk_row, mk_store

from texlate.llm.mock import MockTranslator
from texlate.pipeline.config import new_usage_meter
from texlate.server.events import EventBus
from texlate.server.runner import Secrets, TaskRunner
from texlate.server.runner.translate import run_translate_stage
from texlate.server.schemas import ChunkEventData
from texlate.server.store import new_task_id

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (TimeoutError(), "术语提取超时"),
        (ValueError(), "术语提取失败"),
        ({}, "未提取到术语"),
        ({"reward": "奖励"}, "已提取 1 个术语"),
    ],
)
async def test_translation_progress(
    tmp_path: Path, result: Exception | dict[str, str], expected: str
) -> None:
    store = mk_store(tmp_path)
    runner = TaskRunner(store, EventBus(store), tmp_path)
    meter = new_usage_meter()

    class Translator:
        model = "deepseek-v4.1-flash"

        async def auto_glossary_fn(self, _texts: list[str]) -> dict[str, str]:
            if isinstance(result, Exception):
                raise result
            return result

        async def translate(self, **_kwargs: object) -> str:
            meter[0]["by_stage"]["retry"] = {"calls": 2}
            return "这是符合条件的完整译文。"

    async def run() -> list[str]:
        tid = new_task_id()
        row = store.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model=Translator.model,
            options={"auto_glossary": True},
        )
        root = tmp_path / "tasks" / tid
        (root / "base").mkdir(parents=True)
        store.chunks.insert_chunks(
            tid, [mk_chunk_row(0, src_text="The reward is optimal for this policy.")]
        )
        await run_translate_stage(
            runner,
            tid,
            row,
            Secrets(model=Translator.model),
            root,
            {},
            None,
            threading.Event(),
            translator=Translator(),
            usage_meter=meter,
        )
        stages = [
            e["data"] for e in store.events.events_since(tid, 0) if e["type"] == "stage"
        ]
        assert all(s["stage"] == "translating" for s in stages)
        progress = [s["progress"] for s in stages]
        assert progress == sorted(progress)
        return [s["message"] for s in stages]

    try:
        messages = await run()
        assert "正在提取全文术语" in messages
        assert expected in messages[2]
        assert "翻译正文" in messages[2]
        assert "累计 2 次修复请求" in messages[-1]
        if isinstance(result, dict) and result:
            assert not any("提取" in msg for msg in await run())
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize(
    ("error", "notice"),
    [
        (TimeoutError(), "术语提取超时，继续翻译正文"),
        (ValueError("boom"), "术语提取失败，继续翻译正文"),
    ],
)
async def test_autogloss_error_transitions_to_translating(
    tmp_path: Path, error: Exception, notice: str
) -> None:
    store = mk_store(tmp_path)
    runner = TaskRunner(store, EventBus(store), tmp_path)

    class Translator:
        model = "deepseek-v4.1-flash"

        async def auto_glossary_fn(self, _texts: list[str]) -> dict[str, str]:
            raise error

        async def translate(self, **_kwargs: object) -> str:
            return "这是符合条件的完整译文。"

    try:
        tid = new_task_id()
        row = store.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model=Translator.model,
            options={"auto_glossary": True},
        )
        root = tmp_path / "tasks" / tid
        (root / "base").mkdir(parents=True)
        store.chunks.insert_chunks(
            tid,
            [
                mk_chunk_row(0, src_text="The reward is optimal for this policy."),
                mk_chunk_row(1, src_text="The value function converges rapidly."),
            ],
        )
        await run_translate_stage(
            runner,
            tid,
            row,
            Secrets(model=Translator.model),
            root,
            {},
            None,
            threading.Event(),
            translator=Translator(),
        )
        stages = [
            e["data"] for e in store.events.events_since(tid, 0) if e["type"] == "stage"
        ]
        messages = [s["message"] for s in stages]
        progress = [s["progress"] for s in stages]
        assert progress == sorted(progress)
        assert notice in messages
        assert messages.count("正在翻译正文") == 1
        notice_idx = messages.index(notice)
        translating_idx = messages.index("正在翻译正文")
        assert notice_idx < translating_idx < len(messages) - 1
        assert stages[translating_idx]["progress"] > stages[notice_idx]["progress"]
        assert messages[-1] == "翻译完成"
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_env")
async def test_chunk_event_carries_cumulative_token_breakdown(
    tmp_path: Path,
) -> None:
    store = mk_store(tmp_path)
    runner = TaskRunner(store, EventBus(store), tmp_path)
    meter = new_usage_meter()

    class Translator:
        model = "deepseek-v4.1-flash"

        async def translate(self, **_kwargs: object) -> str:
            meter[1](
                {
                    "stage": "translate",
                    "outcome": "ok",
                    "prompt_tokens": 1200,
                    "completion_tokens": 300,
                    "cached_tokens": 600,
                    "latency_s": 0.4,
                }
            )
            return "这是符合条件的完整译文。"

    try:
        tid = new_task_id()
        row = store.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model=Translator.model,
            options={"auto_glossary": False},
        )
        store.usage.record_usage(
            tid,
            model=Translator.model,
            calls=1,
            prompt_tokens=800,
            completion_tokens=100,
            cached_tokens=200,
            latency_s=0.2,
        )
        root = tmp_path / "tasks" / tid
        (root / "base").mkdir(parents=True)
        store.chunks.insert_chunks(
            tid, [mk_chunk_row(0, src_text="The reward is optimal for this policy.")]
        )
        await run_translate_stage(
            runner,
            tid,
            row,
            Secrets(model=Translator.model),
            root,
            {},
            None,
            threading.Event(),
            translator=Translator(),
            usage_meter=meter,
        )
        chunks = [
            e["data"] for e in store.events.events_since(tid, 0) if e["type"] == "chunk"
        ]
        assert chunks
        last = chunks[-1]
        expected_prompt = 2000
        expected_completion = 400
        expected_cached = 800
        assert last["prompt_tokens"] == expected_prompt
        assert last["completion_tokens"] == expected_completion
        assert last["cached_tokens"] == expected_cached
        parsed = ChunkEventData.model_validate(last)
        assert parsed.prompt_tokens == expected_prompt
        assert parsed.completion_tokens == expected_completion
        assert parsed.cached_tokens == expected_cached
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize("use_mock", [False, True])
async def test_chunk_event_omits_token_breakdown_when_mock_or_zero(
    tmp_path: Path,
    *,
    use_mock: bool,
) -> None:
    store = mk_store(tmp_path)
    runner = TaskRunner(store, EventBus(store), tmp_path)

    class ZeroTranslator:
        model = "deepseek-v4.1-flash"

        async def translate(self, **_kwargs: object) -> str:
            return "这是符合条件的完整译文。"

    translator = MockTranslator() if use_mock else ZeroTranslator()
    model_name = "mock" if use_mock else ZeroTranslator.model
    try:
        tid = new_task_id()
        row = store.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model=model_name,
            options={"auto_glossary": False},
        )
        root = tmp_path / "tasks" / tid
        (root / "base").mkdir(parents=True)
        store.chunks.insert_chunks(
            tid, [mk_chunk_row(0, src_text="The reward is optimal for this policy.")]
        )
        await run_translate_stage(
            runner,
            tid,
            row,
            Secrets(model=model_name),
            root,
            {},
            None,
            threading.Event(),
            translator=translator,
        )
        chunks = [
            e["data"] for e in store.events.events_since(tid, 0) if e["type"] == "chunk"
        ]
        assert chunks
        for frame in chunks:
            assert "prompt_tokens" not in frame
            assert "completion_tokens" not in frame
            assert "cached_tokens" not in frame
    finally:
        store.close()
