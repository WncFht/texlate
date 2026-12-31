"""段缓存必须复现模型实际使用的论文前缀。"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING

import pytest
from conftest import mk_chunk_row, mk_store

from texlate.pipeline.config import PROMPT_PREFIX_FILE, load_prompt_prefix
from texlate.server.events import EventBus
from texlate.server.runner import Secrets, TaskRunner
from texlate.server.runner.translate import run_translate_stage
from texlate.server.store import new_task_id

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from texlate.llm.protocol.prompts import PaperPromptPrefix


class _Recorder:
    model = "deepseek-v4.1-flash"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.automatic = True
        self.empty = False
        self.timeout = False
        self.extractions = 0

    async def translate(self, *, system: str, **_kwargs: object) -> str:
        self.calls.append(system)
        return "这是符合条件的完整译文。"

    @property
    def auto_glossary_fn(
        self,
    ) -> Callable[[list[str]], Awaitable[dict[str, str]]] | None:
        return self.extract if self.automatic else None

    async def extract(self, _texts: list[str]) -> dict[str, str]:
        if self.timeout:
            raise TimeoutError
        if self.empty:
            return {}
        self.extractions += 1
        return {"reward": f"奖励{self.extractions}"}


@pytest.mark.usefixtures("clean_env")
def test_warm_cache_recovers_actual_prefix(tmp_path: Path) -> None:
    store = mk_store(tmp_path)
    runner = TaskRunner(store, EventBus(store), tmp_path)
    tr = _Recorder()

    def run(
        *,
        article: str = "Learning with rewards in control.",
        channel: str = "ch-a",
        tenant: str = "local",
        bypass: bool = False,
        context: bool = True,
    ) -> tuple[PaperPromptPrefix, int]:
        tid = new_task_id()
        row = store.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh-CN",
            model=tr.model,
            tenant=tenant,
            options={
                "auto_glossary": tr.automatic,
                "no_seg_cache": bypass,
                "context_guidance": context,
            },
        )
        root = tmp_path / "tasks" / tid
        (root / "base").mkdir(parents=True)
        store.chunks.insert_chunks(
            tid,
            [
                mk_chunk_row(0, kind="abstract", src_text=article),
                mk_chunk_row(
                    1, kind="para", src_text="The reward is optimal for this policy."
                ),
            ],
        )
        prefix, cache, _is_mock = asyncio.run(
            run_translate_stage(
                runner,
                tid,
                row,
                Secrets(model=tr.model, channel_id=channel),
                root,
                {},
                None,
                threading.Event(),
                translator=tr,
            )
        )
        assert prefix is not None
        assert load_prompt_prefix(root / "export-state" / PROMPT_PREFIX_FILE) == prefix
        return prefix, cache.hits

    try:
        tr.empty = True
        empty, hits = run()
        assert not empty.doc_glossary
        assert hits == 0
        tr.calls.clear()
        assert run() == (empty, 2)
        assert not tr.calls
        tr.empty = False
        tr.timeout = True
        assert run() == (empty, 2)
        assert not tr.calls
        tr.timeout = False
        tr.calls.clear()
        cold, hits = run()
        assert hits == 0
        assert cold.doc_glossary == {"reward": "奖励1"}
        assert set(tr.calls) == {cold.system}
        tr.calls.clear()
        assert run() == (cold, 2)
        assert tr.extractions == 1
        assert not tr.calls
        for other, hits in (
            run(channel="ch-b"),
            run(tenant="other"),
            run(article="The economics of reward."),
            run(context=False),
            run(bypass=True),
        ):
            assert hits == 0
            assert other.doc_glossary != cold.doc_glossary
        assert run() == (cold, 2)

        # 未启用自动词表时，只受当前实际系统提示影响。
        tr.automatic = False
        first, _ = run()
        assert not first.doc_glossary
        _, hits = run(article="An unrelated subject.")
        assert hits == 0
        first_plain, _ = run(context=False)
        assert run(article="Another subject.", context=False) == (first_plain, 1)
    finally:
        store.close()
