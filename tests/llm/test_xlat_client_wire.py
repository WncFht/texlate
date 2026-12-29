r"""``ChatClient`` 线路层离线测试——``httpx.MockTransport`` 全 fake，不触真网关。

覆盖 test_xlat_client 之外的线路面：``chat``/``list_models``
的请求构造、响应解析与错误分类；anthropic 与 responses 方言全线
套件（请求组装/响应解析/错误归约）同归此。

seam 是既有的 ``http`` 构造参数（外部 client 注入、不自持）——
``ChatClient(base_url, key, http=httpx.AsyncClient(transport=MockTransport))``。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from _xlatkit import (
    chat_payload,
    connect_error,
    json_resp,
    mock_client,
    recording,
)

from texlate.llm.gateway import client as cl

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

BASE = "http://127.0.0.1:3003"
KEY = "test-key-123"
_MSGS = [{"role": "user", "content": "hello"}]

_REQS: list[httpx.Request] = []


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    base_url: str = BASE,
    api_key: str = KEY,
    *,
    dialect: str | None = None,
) -> cl.ChatClient:
    """本文件默认 BASE/KEY 的 mock client（外部 http，aclose 不关）。"""
    return mock_client(
        handler,
        base_url=base_url,
        api_key=api_key,
        dialect=dialect,
    )


def _recording(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Callable[[httpx.Request], httpx.Response]:
    """包一层把请求录进 _REQS（请求体/头断言用）。"""
    return recording(handler, _REQS)


@pytest.fixture(autouse=True)
def _clear_reqs() -> Iterator[None]:
    _REQS.clear()
    yield
    _REQS.clear()


# ---------------------------------------------------------------- chat


class TestChat:
    def test_success_shape(self) -> None:
        c = _client(
            _recording(
                lambda _r: json_resp(
                    chat_payload(
                        usage={
                            "prompt_tokens": 11,
                            "completion_tokens": 7,
                            "prompt_tokens_details": {"cached_tokens": 5},
                        }
                    )
                )
            )
        )
        r = asyncio.run(c.chat("m1", _MSGS, options=cl.ChatOptions(max_tokens=99)))
        assert r.content == "你好世界"
        assert r.finish_reason == "stop"
        assert r.model == "m1"
        assert r.usage.prompt_tokens == 11  # noqa: PLR2004
        assert r.usage.cached_tokens == 5  # noqa: PLR2004
        assert r.latency_s >= 0

        req = _REQS[0]
        assert req.url.path == "/v1/chat/completions"
        assert req.headers["authorization"] == f"Bearer {KEY}"
        body = json.loads(req.content)
        assert body == {
            "model": "m1",
            "messages": _MSGS,
            "max_tokens": 99,
        }

    def test_body_none_fields_omitted(self) -> None:
        """ChatOptions 的 None 字段不落盘；extra 合并进顶层。"""
        c = _client(_recording(lambda _r: json_resp(chat_payload())))
        asyncio.run(
            c.chat(
                "m1",
                _MSGS,
                options=cl.ChatOptions(
                    temperature=0.2,
                    response_format={"type": "json_object"},
                    extra={"stream_options": {"include_usage": True}},
                ),
            )
        )
        body = json.loads(_REQS[0].content)
        assert body["temperature"] == 0.2  # noqa: PLR2004
        assert body["response_format"] == {"type": "json_object"}
        assert body["stream_options"] == {"include_usage": True}
        assert "max_tokens" not in body
        assert "stream" not in body  # 非流式不写 stream 键

    def test_error_status_classified(self) -> None:
        cases = {
            401: cl.AuthError,
            402: cl.BillingError,
            404: cl.EndpointNotFoundError,
            429: cl.RetryableHTTPError,
            500: cl.RetryableHTTPError,
            400: cl.ClientRejectedError,
        }
        for status, exc_t in cases.items():
            c = _client(lambda _r, s=status: json_resp({"error": "x"}, status=s))
            with pytest.raises(exc_t):
                asyncio.run(c.chat("m1", _MSGS))

    def test_429_retry_after_end_to_end(self) -> None:
        body = {"error": {"message": "slow down", "retry_after": 16}}
        c = _client(lambda _r: json_resp(body, status=429))
        with pytest.raises(cl.RetryableHTTPError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.retry_after == 16.0  # noqa: PLR2004
        assert ei.value.status == 429  # noqa: PLR2004

    def test_transport_error_retryable(self) -> None:
        c = _client(connect_error("refused"))
        with pytest.raises(cl.RetryableHTTPError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.status == -1
        assert "transport error" in str(ei.value)

    def test_non_json_200(self) -> None:
        c = _client(lambda _r: httpx.Response(200, text="<html>oops</html>"))
        with pytest.raises(cl.ChatError, match="non-JSON"):
            asyncio.run(c.chat("m1", _MSGS))

    def test_no_choices(self) -> None:
        c = _client(lambda _r: json_resp({"choices": []}))
        with pytest.raises(cl.ChatError, match="no choices"):
            asyncio.run(c.chat("m1", _MSGS))

    def test_length_truncated_with_partial(self) -> None:
        c = _client(lambda _r: json_resp(chat_payload("半截译文", finish="length")))
        with pytest.raises(cl.LengthTruncatedError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.partial_content == "半截译文"
        assert ei.value.retryable

    def test_length_truncated_empty(self) -> None:
        c = _client(lambda _r: json_resp(chat_payload("", finish="length")))
        with pytest.raises(cl.LengthTruncatedError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.partial_content == ""

    def test_empty_content(self) -> None:
        c = _client(lambda _r: json_resp(chat_payload("   ")))
        with pytest.raises(cl.EmptyContentError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_reasoning_field(self) -> None:
        c = _client(lambda _r: json_resp(chat_payload("正文", reasoning="思考链")))
        r = asyncio.run(c.chat("m1", _MSGS))
        assert r.content == "正文"
        assert r.reasoning == "思考链"


# ---------------------------------------------------------------- anthropic 方言


class TestAnthropicDialect:
    def test_messages_endpoint_and_shape(self) -> None:
        payload = {
            "model": "claude-x",
            "type": "message",
            "stop_reason": "end_turn",
            "content": [
                {"type": "thinking", "thinking": "想"},
                {"type": "text", "text": "译"},
            ],
            "usage": {
                "input_tokens": 9,
                "output_tokens": 4,
                "cache_read_input_tokens": 3,
            },
        }
        c = _client(
            _recording(lambda _r: json_resp(payload)),
            base_url="https://api.anthropic.com",
        )
        msgs = [
            {"role": "system", "content": "sys prompt"},
            {"role": "user", "content": "hi"},
        ]
        r = asyncio.run(c.chat("claude-x", msgs))

        req = _REQS[0]
        assert req.url.path == "/v1/messages"
        assert req.headers["x-api-key"] == KEY
        assert req.headers["anthropic-version"] == "2023-06-01"
        assert "authorization" not in req.headers

        body = json.loads(req.content)
        assert body["system"] == [
            {
                "type": "text",
                "text": "sys prompt",
                "cache_control": {"type": "ephemeral"},
            }
        ]  # system 抽顶层并标 cache_control: ephemeral
        assert [m["role"] for m in body["messages"]] == ["user"]
        assert body["max_tokens"] == cl.REASONING_MIN_MAX_TOKENS  # 默认预算

        assert r.content == "译"
        assert r.reasoning == "想"
        assert r.usage.prompt_tokens == 12  # noqa: PLR2004 -- 9 + 3 总输入归一
        assert r.usage.cached_tokens == 3  # noqa: PLR2004

    def test_error_payload(self) -> None:
        c = _client(
            lambda _r: json_resp(
                {"type": "error", "error": {"type": "overloaded", "message": "x"}}
            ),
            base_url="https://api.anthropic.com",
        )
        with pytest.raises(cl.ChatError, match="overloaded"):
            asyncio.run(c.chat("m", _MSGS))

    def test_max_tokens_stop(self) -> None:
        c = _client(
            lambda _r: json_resp(
                {
                    "type": "message",
                    "stop_reason": "max_tokens",
                    "content": [{"type": "text", "text": "半"}],
                }
            ),
            base_url="https://api.anthropic.com",
        )
        with pytest.raises(cl.LengthTruncatedError) as ei:
            asyncio.run(c.chat("m", _MSGS))
        assert ei.value.partial_content == "半"


# ---------------------------------------------------------------- responses 方言

_RESPONSES_OK = {
    "id": "resp_1",
    "status": "completed",
    "model": "m1",
    "output": [
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "译"}],
        }
    ],
    "usage": {
        "input_tokens": 11,
        "output_tokens": 7,
        "input_tokens_details": {"cached_tokens": 3},
    },
}


class TestResponsesDialect:
    """Responses 方言：``/v1/responses`` + instructions/input 体 + output/status 解析。

    ``dialect="responses"`` 面向 responses-only 反代等 host 识别不了的
    BYOK 端点——请求组装/响应解析/错误归约三方各有钉点。
    """

    def test_request_shape(self) -> None:
        def handler(_r: httpx.Request) -> httpx.Response:
            return json_resp(_RESPONSES_OK)

        c = _client(_recording(handler), dialect="responses")
        msgs = [
            {"role": "system", "content": "s1"},
            {"role": "system", "content": "s2"},
            {"role": "user", "content": "u"},
            {"role": "assistant", "content": "a"},
        ]
        asyncio.run(
            c.chat(
                "m1",
                msgs,
                options=cl.ChatOptions(
                    max_tokens=64,
                    response_format={"type": "json_object"},
                    extra={"reasoning": {"effort": "high"}},
                ),
            )
        )
        req = _REQS[0]
        assert req.url.path == "/v1/responses"
        assert req.headers["authorization"] == f"Bearer {KEY}"
        body = json.loads(req.content)
        assert body["model"] == "m1"
        assert body["instructions"] == "s1\ns2"
        assert [i["role"] for i in body["input"]] == ["user", "assistant"]
        assert body["input"][0]["content"] == [{"type": "input_text", "text": "u"}]
        assert body["input"][1]["content"] == [{"type": "output_text", "text": "a"}]
        assert body["max_output_tokens"] == 64  # noqa: PLR2004
        assert body["text"] == {"format": {"type": "json_object"}}
        assert body["reasoning"] == {"effort": "high"}
        assert "messages" not in body
        assert "max_tokens" not in body

    def test_parse_completed(self) -> None:
        payload = {
            "status": "completed",
            "model": "m1",
            "output": [
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "想"}],
                },
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "译"}],
                },
            ],
            "usage": {
                "input_tokens": 11,
                "output_tokens": 7,
                "input_tokens_details": {"cached_tokens": 3},
            },
        }
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        r = asyncio.run(c.chat("m1", _MSGS))
        assert r.content == "译"
        assert r.reasoning == "想"
        assert r.finish_reason == "stop"
        assert r.usage.prompt_tokens == 11  # noqa: PLR2004
        assert r.usage.completion_tokens == 7  # noqa: PLR2004
        assert r.usage.cached_tokens == 3  # noqa: PLR2004
        assert r.model == "m1"

    def test_incomplete_maps_length(self) -> None:
        """``incomplete`` + 非 filter reason → ``LengthTruncatedError`` 带 partial。"""
        payload = {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "半"}],
                }
            ],
        }
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.LengthTruncatedError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.partial_content == "半"

    def test_incomplete_content_filter(self) -> None:
        payload = {
            "status": "incomplete",
            "incomplete_details": {"reason": "content_filter"},
            "output": [],
        }
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.ContentFilterError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_refusal_block(self) -> None:
        payload = {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "refusal", "refusal": "拒答"}],
                }
            ],
        }
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.ContentFilterError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_failed_status(self) -> None:
        payload = {
            "status": "failed",
            "error": {"code": "server_error", "message": "boom"},
        }
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.ChatError, match="boom"):
            asyncio.run(c.chat("m1", _MSGS))

    def test_top_level_error_object(self) -> None:
        payload = {"type": "error", "error": {"code": "x", "message": "bad"}}
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.ChatError, match="bad"):
            asyncio.run(c.chat("m1", _MSGS))

    def test_empty_content(self) -> None:
        payload = {"status": "completed", "output": []}
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.EmptyContentError):
            asyncio.run(c.chat("m1", _MSGS))

    @pytest.mark.parametrize(
        "payload",
        [
            {"status": "completed", "output": "not-a-list"},
            {"status": "queued", "output": []},
            {"status": "completed", "output": [5]},
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": 5}],
                    }
                ],
            },
        ],
    )
    def test_malformed_shapes(self, payload: dict[str, Any]) -> None:
        """output 非 list / 非终态 status / 非 dict 成员 / text 非 str → Malformed。"""
        c = _client(lambda _r: json_resp(payload), dialect="responses")
        with pytest.raises(cl.MalformedResponseError):
            asyncio.run(c.chat("m1", _MSGS))


# ---------------------------------------------------------------- models


class TestModelEndpoints:
    def test_list_models(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            assert req.url.path == "/v1/models"
            assert req.method == "GET"
            return json_resp({"data": [{"id": "a"}, {"id": "b"}, {"noid": 1}]})

        c = _client(handler)
        assert asyncio.run(c.list_models()) == ["a", "b"]

    def test_list_models_error(self) -> None:
        c = _client(lambda _r: json_resp({"e": 1}, status=401))
        with pytest.raises(cl.AuthError):
            asyncio.run(c.list_models())


# ---------------------------------------------------------------- 生命周期


class TestOwnership:
    def test_external_http_not_closed(self) -> None:
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: json_resp({}))
        )
        c = cl.ChatClient(BASE, KEY, http=http)
        asyncio.run(c.aclose())
        assert not http.is_closed  # 外部 client 不自持

    def test_owned_http_closed(self) -> None:
        c = cl.ChatClient(BASE, KEY)
        asyncio.run(c.aclose())
        assert c._http.is_closed  # noqa: SLF001 -- 自持 client 确已关闭

    def test_async_with(self) -> None:
        async def go() -> cl.ChatClient:
            async with cl.ChatClient(BASE, KEY) as c:
                pass
            return c

        c = asyncio.run(go())
        assert c._http.is_closed  # noqa: SLF001


# ---------------------------------------------------------------- 传输/合同边界（audit 2026-09-17）


class TestTransportAndContract:
    def test_decoding_error_wrapped_retryable(self) -> None:
        """gzip 损坏同款 ``DecodingError``——RequestError 非 TransportError，曾逃逸 ChatError 契约。"""

        def boom(req: httpx.Request) -> httpx.Response:
            err = httpx.DecodingError("corrupt gzip", request=req)
            raise err

        c = _client(boom)
        with pytest.raises(cl.RetryableHTTPError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.retryable
        assert ei.value.status < 0  # 传输族 status=-1 → 降级臂不切模

    def test_invalid_url_non_retryable(self) -> None:
        """坏 base_url 的 ``InvalidURL`` 是 plain Exception——曾逃逸成 crash 类。"""
        c = _client(
            lambda _r: json_resp(chat_payload()), base_url="http://host:badport"
        )
        with pytest.raises(cl.ChatError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert not ei.value.retryable
        assert not isinstance(ei.value, cl.RetryableHTTPError)

    def test_error_body_api_key_redacted(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """网关回显 Authorization 头 → api_key 不得进异常消息与日志。"""
        key = "sk-test-secret-abcdef123456"

        def echo(req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                500,
                text=f'{{"error": "upstream rejected auth {req.headers["authorization"]}"}}',
            )

        c = _client(echo, api_key=key)
        with pytest.raises(cl.ChatError) as ei, caplog.at_level("WARNING"):
            asyncio.run(c.chat("m1", _MSGS))
        assert key not in str(ei.value)
        assert "***" in str(ei.value)
        assert key not in caplog.text  # 降级臂 log.warning 同样过 redact

    def test_non_json_200_malformed_retryable(self) -> None:
        """200 + 非 JSON 体（代理 HTML 错误页）→ retryable 合同违约而非永久 skipped。"""
        c = _client(lambda _r: httpx.Response(200, text="<html>proxy oops</html>"))
        with pytest.raises(cl.MalformedResponseError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.retryable
        assert ei.value.status == 200  # noqa: PLR2004 -- 记真实 HTTP 码
        assert ei.value.max_tries == 2  # noqa: PLR2004 -- 只翻身一次

    def test_non_object_json_200_malformed(self) -> None:
        """200 + JSON list（非协议 dict）→ MalformedResponseError 而非 AttributeError。"""
        c = _client(lambda _r: json_resp(["m1", "m2"]))
        with pytest.raises(cl.MalformedResponseError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_no_choices_malformed(self) -> None:
        """200 + choices 空 → MalformedResponseError（曾是不重试的 ChatError）。"""
        c = _client(lambda _r: json_resp({"choices": [], "usage": {}}))
        with pytest.raises(cl.MalformedResponseError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_list_models_malformed_payloads(self) -> None:
        """list_models 三种畸形：list 顶层 / 非 JSON / data 非 list。"""
        for resp in (
            json_resp(["m1"]),
            httpx.Response(200, text="<html>"),
            json_resp({"data": {"x": 1}}),
        ):
            c = _client(lambda _r, r=resp: r)
            with pytest.raises(cl.MalformedResponseError):
                asyncio.run(c.list_models())

    def test_list_models_filters_malformed_members(self) -> None:
        """data 成员按 dict+id 过滤——裸字符串成员不再有 "id" in m 子串误判。"""
        c = _client(
            lambda _r: json_resp({"data": [{"id": "ok"}, "junk", 5, {"noid": 1}]})
        )
        assert asyncio.run(c.list_models()) == ["ok"]

    def test_anthropic_error_payload_redacted(self) -> None:
        """anthropic ``type==error`` 的 200 体——message 里的 key 过 redact。"""
        key = "sk-ant-secret-xyz-9999"
        payload = {
            "type": "error",
            "error": {"type": "overloaded_error", "message": f"key {key} rejected"},
        }
        c = _client(
            lambda _r: json_resp(payload),
            base_url="https://api.anthropic.com",
            api_key=key,
        )
        with pytest.raises(cl.ChatError) as ei:
            asyncio.run(c.chat("claude-x", _MSGS))
        assert key not in str(ei.value)
        assert "overloaded_error" in str(ei.value)

    def test_malformed_base_url_no_crash_at_init(self) -> None:
        """畸形 base_url：构造/provider 识别不炸——请求期以非重试 ChatError 报出。"""
        bad = "http://[bad::url"
        assert cl.provider_for_url(bad) == "custom"
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: json_resp({}))
        )
        c = cl.ChatClient(bad, KEY, http=http)
        with pytest.raises(cl.ChatError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert not ei.value.retryable


class TestReasoningEffortDialects:
    """Bug 4B 回归：``ChatOptions.reasoning_effort`` 三方言各自翻译，Anthropic 隔离不发裸键。"""

    def test_responses_emits_reasoning_object(self) -> None:
        c = _client(
            _recording(lambda _r: json_resp(_RESPONSES_OK)), dialect="responses"
        )
        asyncio.run(
            c.chat("m1", _MSGS, options=cl.ChatOptions(reasoning_effort="high"))
        )
        body = json.loads(_REQS[0].content)
        assert body["reasoning"] == {"effort": "high"}
        assert "reasoning_effort" not in body

    def test_openai_emits_reasoning_effort_field(self) -> None:
        c = _client(_recording(lambda _r: json_resp(chat_payload())), dialect="openai")
        asyncio.run(
            c.chat("m1", _MSGS, options=cl.ChatOptions(reasoning_effort="medium"))
        )
        body = json.loads(_REQS[0].content)
        assert body["reasoning_effort"] == "medium"
        assert "reasoning" not in body

    def test_anthropic_isolates_reasoning_effort(self) -> None:
        anthro_ok = {
            "model": "claude-x",
            "type": "message",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "译"}],
            "usage": {"input_tokens": 5, "output_tokens": 3},
        }
        c = _client(
            _recording(lambda _r: json_resp(anthro_ok)),
            base_url="https://api.anthropic.com",
            dialect="anthropic",
        )
        asyncio.run(
            c.chat("claude-x", _MSGS, options=cl.ChatOptions(reasoning_effort="high"))
        )
        body = json.loads(_REQS[0].content)
        assert "reasoning" not in body
        assert "reasoning_effort" not in body

    def test_gateway_translator_and_autogloss_do_not_leak_reasoning_to_anthropic(
        self,
    ) -> None:
        from texlate.llm.terms import autogloss as ag  # noqa: PLC0415
        from texlate.llm.translator import GatewayTranslator  # noqa: PLC0415

        anthro_text = {
            "model": "claude-x",
            "type": "message",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": '[{"src":"LLM","tgt":"大模型"}]'}],
            "usage": {"input_tokens": 5, "output_tokens": 3},
        }
        c = _client(
            _recording(lambda _r: json_resp(anthro_text)),
            base_url="https://api.anthropic.com",
            dialect="anthropic",
        )
        gt = GatewayTranslator(c, "claude-x", reasoning_effort="high")
        out = asyncio.run(
            gt.translate(system="sys", user="hi", temperature=0.1, max_tokens=128)
        )
        assert "大模型" in out
        terms = asyncio.run(
            ag.extract_terms(
                ["LLM systems"], c, model="claude-x", reasoning_effort="high"
            )
        )
        assert terms == {"LLM": "大模型"}
        assert len(_REQS) == 2  # noqa: PLR2004
        for req in _REQS:
            body = json.loads(req.content)
            assert "reasoning" not in body
            assert "reasoning_effort" not in body


class TestScopePoolBackoffRelease:
    """Bug 4A 回归：429 backoff sleep 期间释放 ``_scope_pool`` 槽位，不饿死同池健康请求。"""

    def test_backoff_sleep_releases_scope_slot(self) -> None:
        from texlate.llm.protocol.retry import RetryPolicy  # noqa: PLC0415
        from texlate.llm.translator import GatewayTranslator  # noqa: PLC0415

        events: list[str] = []
        attempts = {"slow": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            tag = body["messages"][-1]["content"]
            if tag == "slow":
                attempts["slow"] += 1
                if attempts["slow"] == 1:
                    events.append("slow_429")
                    return json_resp(
                        {"error": {"message": "rate", "retry_after": 0.15}},
                        status=429,
                    )
                events.append("slow_ok")
                return json_resp(chat_payload("慢成"))
            events.append("fast_ok")
            return json_resp(chat_payload("快成"))

        c = _client(handler, base_url="http://pool.test", dialect="openai")
        policy = RetryPolicy(
            max_tries=2, base_delay=0.05, rate_limit_floor=0.15, max_delay=0.3
        )
        limits = (("ch:test-backoff-release", 1),)
        t_slow = GatewayTranslator(c, "m1", policy=policy, limits=limits)
        t_fast = GatewayTranslator(c, "m1", policy=policy, limits=limits)

        async def run_both() -> tuple[str, str]:
            task1 = asyncio.create_task(
                t_slow.translate(
                    system="s", user="slow", temperature=0.1, max_tokens=64
                )
            )
            await asyncio.sleep(0.02)
            task2 = asyncio.create_task(
                t_fast.translate(
                    system="s", user="fast", temperature=0.1, max_tokens=64
                )
            )
            return await asyncio.gather(task1, task2)

        r1, r2 = asyncio.run(run_both())
        assert (r1, r2) == ("慢成", "快成")
        # 关键断言：fast 在 slow 退避 sleep 期间拿到槽位并完成，早于 slow 二次尝试
        assert events == ["slow_429", "fast_ok", "slow_ok"]
