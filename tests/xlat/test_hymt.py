"""Hy-MT3 单段请求和校验，离线运行。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from _xlatkit import chat_payload, json_resp, mock_client

from texlate.core.models import ChunkIn
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.protocol import hymt
from texlate.llm.translator import GatewayTranslator
from texlate.llm.types import PipelineConfig
from texlate.llm.validate import pair_feedback

if TYPE_CHECKING:
    import httpx


def test_hymt_temporary_tags() -> None:
    source = r"Use [[TEX_1]] with \texttt{foo_bar} and \emph{[[REF_1]]}."
    message, table = hymt.encode(source, "Chinese", retry=False)
    body = message.split("\n\n", 1)[1]
    assert body == "Use [[TEX_1]] with [[TEX_2]] and [[TEX_3]][[REF_1]][[TEX_4]]."
    assert hymt.decode(body, table) == source
    assert hymt.decode(body.replace("[[TEX_2]]", ""), table) is None
    assert hymt.decode(body + "[[TEX_2]]", table) is None


def test_hymt_single_wire_retry_and_cache() -> None:
    requests: list[dict[str, Any]] = []
    chunks = [
        ChunkIn("a", r"Use \texttt{foo_bar}.", "para"),
        ChunkIn("b", "Test [[REF_1]].", "para"),
        ChunkIn("c", "Test [[REF_1]].", "para"),
    ]

    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        requests.append(body)
        text = body["messages"][0]["content"].split("\n\n", 1)[1]
        answers = {
            "Use [[TEX_1]].": "使用。",
            chunks[0].content: r"使用 \texttt{foo_bar}。",
            chunks[1].content: "测试 [[REF_1]]。",
        }
        return json_resp(chat_payload(answers[text]))

    glossary_calls = []

    async def no_terms(_texts: list[str]) -> dict[str, str]:
        glossary_calls.append(_texts)
        return {}

    client = mock_client(handle, base_url="http://127.0.0.1:19696", api_key="")
    tr = GatewayTranslator(client, "tencent/Hy-MT3-1.8B-Q8", reasoning_effort="high")
    cache: dict[str, str] = {}
    cfg = PipelineConfig(auto_glossary_fn=no_terms)
    pipe = XlatPipeline(tr, config=cfg, cache=cache, validator=pair_feedback)
    for _ in range(2):
        results = asyncio.run(pipe.run(chunks))
        assert [r.translation for r in results] == [
            r"使用 \texttt{foo_bar}。",
            "测试 [[REF_1]]。",
            "测试 [[REF_1]]。",
        ]
        assert all(r.status == "ok" for r in results)
    assert not glossary_calls
    assert len(requests) == 3  # noqa: PLR2004
    for body in requests:
        assert body.keys() == {"model", "messages", "temperature", "seed", "max_tokens"}
        assert body["temperature"] == 0
        assert body["max_tokens"] == 300  # noqa: PLR2004
        assert body["seed"] == 7  # noqa: PLR2004
        (message,) = body["messages"]
        assert message["role"] == "user"
        assert "previous_translation" not in message["content"]
    assert pipe.seg_key(chunks[0]) != XlatPipeline(
        GatewayTranslator(client, "deepseek-v4.1-flash")
    ).seg_key(chunks[0])


def test_hymt_retry_keeps_line_end_without_sending_it() -> None:
    sent = []

    def handle(req: httpx.Request) -> httpx.Response:
        user = json.loads(req.content)["messages"][0]["content"]
        sent.append(user.split("\n\n", 1)[1])
        return json_resp(chat_payload("中文标题"))

    client = mock_client(handle, base_url="http://127.0.0.1:19696", api_key="")
    tr = GatewayTranslator(client, "hy-mt3-1.8b")
    chunk = ChunkIn("a", "Heading\n    ", "caption")
    pipe = XlatPipeline(tr)
    (result,) = asyncio.run(pipe.run([chunk]))
    assert result.translation == "中文标题\n    "
    assert sent == ["Heading[[SL]]    ", "Heading"]


def test_retry_relabels_repeated_markers_and_indentation() -> None:
    source = "Word [[MATH_58]][[SL]]    next [[MATH_58]][[SL]]  more."
    user, table = hymt.encode(source, "Chinese", retry=True)
    body = user.split("\n\n", 1)[1]
    assert body == "Word [[TEX_1]][[TEX_2]]next [[TEX_3]][[TEX_4]]more."
    assert hymt.decode(body, table) == source
    assert hymt.decode(body.replace("[[TEX_2]]", "[[TEX_4]]"), table) is None
