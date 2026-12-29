"""xlat/client.py 对抗性 fuzz——协议形状容忍、URL 归一、脱敏与记账不变量。

与既有覆盖的分工：``test_xlat_client.py``/``test_xlat_client_wire.py``
钉正向线路与已知分支；本文件做随机/对抗变异，把「只许 ``ChatError`` 逃逸」
的文档化契约逐面压一遍。

不变量清单：

- ``classify_status``：任意 int 状态码 + 任意 ASCII body/header → 按表分类
  且只回 ``ChatError`` 子类；``retry_after ∈ {None} ∪ [0, 60]``；消息体
  ``HTTP {status}:`` 前缀 + body 截 300。
- ``_body_retry_after``：任意 JSON 文本 → ``None`` 或 ``[0,60]`` float，
  绝不抛（含 NaN/Infinity/超深嵌套/bool/负值/超限——bool 与越界一律拒）。
- ``_parse_openai``/``_parse_anthropic``：产出 ``ChatResult`` 时
  ``content.strip()`` 非空、``finish_reason`` 非截断标记、usage 字段为
  int、``latency_s == round(x, 3)``；不静默造 content。
- ``provider_for_url``/``normalize_base_url``/``redact``：任意 str 输入绝不抛；
  ``redact`` 幂等且显式 api_key 值绝不留存。
- ``usage_sink``：每次成功往返与 200 终态违约恰记一笔。

缺陷钉账（2026-09-17 七族 CONFIRMED 全修落地；观测语义类钉用普通断言 + OBSERVED/WONTFIX 注脚）：

- C1 ``_retry_after`` Unicode 数字缝：**FIXED**——``isascii() and isdigit()``
  收窄，上标数字退化为 ``None``（同 HTTP-date 待遇）。
- C3 ``_parse_openai`` 形状缝：**FIXED**——choices/message/usage/details
  容器类型 + content 为 str + usage 字段 ``_usage_int`` 数值化校验，形状错
  一律 ``MalformedResponseError``。
- C4 ``_parse_anthropic`` 同族：**FIXED**——error/content/blk/text/
  thinking/usage 同口径校验。
- C7 非 ASCII ``api_key``：**FIXED**——``_require_ascii_key`` 在双方言
  header 构造点前置校验，``ChatError``（non-retryable）替代
  ``UnicodeEncodeError`` 裸逃。
- P1 ``LengthTruncatedError.status``：**FIXED**——记 ``status=HTTP_OK``，
  退避与 Empty/Malformed 同档 ``base·2^attempt``。
- P2 ``httpx.LocalProtocolError`` 被归 ``RetryableHTTPError`` 传输重试族。
  **OBSERVED**。
- P3 ``usage_sink`` 记 ``payload.model``（响应自报）而非请求模型。观测语义钉。
- P4 ``list_models`` id 走 ``str()`` 强转。观测语义钉。
- P5 ``ChatOptions.extra`` 可覆盖 ``model``/``messages`` 键。观测语义钉。
- P6 ``anthropic_body`` 对缺键/非 dict messages 裸抛 ``KeyError``/``TypeError``。**WONTFIX**。
- P8 ``normalize_base_url`` 单次只剥一层已知后缀；大小写敏感。观测语义钉。
- P9 ``finish_reason``/``model``/``reasoning_content`` 非 str 原样进 ``ChatResult``。观测语义钉。
- P10 ``redact`` 模式缝。观测语义钉。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from _fuzzkit import fuzz_rng
from _xlatkit import (
    chat_payload,
    json_resp,
    mock_client,
)

from texlate.xlat import _dialects as dial
from texlate.xlat import _errors as errs
from texlate.xlat import client as cl
from texlate.xlat.retry import RetryPolicy, _backoff_delay

if TYPE_CHECKING:
    import random
    from collections.abc import Callable

# ---------------------------------------------------------------- 常量与 fake

_BASE = "http://127.0.0.1:3003"
_BYOK = "https://example.com"  # custom 公网——发现/探活面零放行，隔离单往返语义
_ANTHROPIC = "https://api.anthropic.com"
_MSGS = [{"role": "user", "content": "hi"}]
_KEY = "test-key-123"

_FUZZ_ITERS = 2000
_FUZZ_ITERS_WIRE = 250

#: C3/C4 形状缝的历史逃逸族——2026-09-17 修复后应收空，非零即回归
_PARSE_ESCAPES = (AttributeError, TypeError, ValueError, KeyError, OverflowError)


def _mock(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    base_url: str = _BASE,
    api_key: str = _KEY,
    usage_sink: Callable[[cl.UsageRecord], None] | None = None,
) -> cl.ChatClient:
    """本文件默认 ``_BASE``/``_KEY`` 的 mock client——透传 ``_xlatkit.mock_client``。"""
    return mock_client(
        handler, base_url=base_url, api_key=api_key, usage_sink=usage_sink
    )


# ---------------------------------------------------------------- JSON 形状发生器

_JSON_LEAVES: list[Any] = [
    None,
    True,
    False,
    0,
    1,
    -1,
    5,
    1.5,
    -2.5,
    float("inf"),
    float("-inf"),
    float("nan"),
    "",
    "x",
    "stop",
    "length",
    "max_tokens",
    "0",
    "abc",
    "  ",
    "你好",
    [],
    {},
    [None],
]
_JSON_KEYS = [
    "choices",
    "message",
    "content",
    "reasoning_content",
    "finish_reason",
    "usage",
    "prompt_tokens",
    "completion_tokens",
    "prompt_tokens_details",
    "cached_tokens",
    "model",
    "role",
    "type",
    "stop_reason",
    "error",
    "data",
    "id",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "delta",
    "uid",
    "cost_tier",
    "promo",
    "disabled",
    "active",
    "context_tokens",
    "end_date",
    "supports_thinking",
    "retry_after",
    "models",
    "text",
    "thinking",
]


def _gen_json(rng: random.Random, depth: int = 0) -> Any:  # noqa: ANN401 -- fuzz 生成器本就要返回任意 JSON 值
    """随机 JSON 形值（含 inf/nan——``json.loads`` 许可面内）。"""
    r = rng.random()
    if depth > 3 or r < 0.45:  # noqa: PLR2004
        return rng.choice(_JSON_LEAVES)
    if r < 0.75:  # noqa: PLR2004
        return [_gen_json(rng, depth + 1) for _ in range(rng.randint(0, 3))]
    return {
        rng.choice(_JSON_KEYS): _gen_json(rng, depth + 1)
        for _ in range(rng.randint(0, 3))
    }


def _gen_openai_payload(rng: random.Random) -> dict[str, Any]:
    """偏向协议形状的 OpenAI 200 载荷——三出路（result/ChatError/逃逸）都高频。"""
    payload: dict[str, Any] = {}
    roll = rng.random()
    if roll < 0.45:  # noqa: PLR2004 -- 良形 choices 臂
        payload["choices"] = [
            {
                "message": rng.choice(
                    [
                        {"content": rng.choice(["x", "OK", "", "  "])},
                        {"content": rng.choice([5, None, [1], "x"])},
                        _gen_json(rng, 2),
                    ]
                ),
                "finish_reason": rng.choice(
                    ["stop", "length", "", None, 5, "tool_calls"]
                ),
            }
            for _ in range(rng.randint(0, 2))
        ]
    elif roll < 0.75:  # noqa: PLR2004 -- choices 字段本身异形
        payload["choices"] = _gen_json(rng)
    else:
        payload["choices"] = [_gen_json(rng, 2) for _ in range(rng.randint(0, 2))]
    if rng.random() < 0.6:  # noqa: PLR2004
        payload["usage"] = rng.choice(
            [
                {"prompt_tokens": rng.randint(0, 50), "completion_tokens": 3},
                {
                    "prompt_tokens": rng.choice(["abc", float("inf"), None, True, [1]]),
                    "prompt_tokens_details": rng.choice(
                        [{"cached_tokens": 2}, 5, "x", None]
                    ),
                },
                _gen_json(rng, 2),
            ]
        )
    if rng.random() < 0.3:  # noqa: PLR2004
        payload["model"] = _gen_json(rng)
    return payload


def _gen_anthropic_payload(rng: random.Random) -> dict[str, Any]:
    """偏向协议形状的 Anthropic 200 载荷。"""
    payload: dict[str, Any] = {}
    if rng.random() < 0.15:  # noqa: PLR2004
        payload["type"] = "error"
        payload["error"] = rng.choice(
            [{"message": "bad", "type": "rate_limit"}, "x", 5, None, {}]
        )
    if rng.random() < 0.25:  # noqa: PLR2004
        payload["type"] = rng.choice(["message", "x", 5])
    if rng.random() < 0.7:  # noqa: PLR2004
        payload["content"] = [
            rng.choice(
                [
                    {"type": "text", "text": rng.choice(["x", "", "OK"])},
                    {"type": "text", "text": rng.choice([5, None, [1]])},
                    {"type": "thinking", "thinking": rng.choice(["t", 5, None])},
                    {"type": "weird"},
                    _gen_json(rng, 2),
                ]
            )
            for _ in range(rng.randint(0, 3))
        ]
    else:
        payload["content"] = _gen_json(rng)
    if rng.random() < 0.6:  # noqa: PLR2004
        payload["stop_reason"] = rng.choice(
            ["end_turn", "max_tokens", "", None, 5, "stop_sequence"]
        )
    if rng.random() < 0.4:  # noqa: PLR2004
        payload["usage"] = rng.choice(
            [
                {"input_tokens": 9, "output_tokens": 4},
                {
                    "input_tokens": rng.choice(["abc", float("inf"), None, [1]]),
                    "cache_read_input_tokens": rng.choice([2, "x", True]),
                },
                _gen_json(rng, 2),
            ]
        )
    return payload


# ---------------------------------------------------------------- classify_status / retry_after


class TestClassifyStatusFuzz:
    def test_fuzz_status_sweep_table(self) -> None:
        """全表扫描：任意 int 状态码按表分类，绝不抛。"""
        h = httpx.Headers()
        for status in range(-10, 1200):
            e = errs.classify_status(status, "body", h)
            assert isinstance(e, cl.ChatError)
            assert e.status == status
            assert str(e).startswith(f"HTTP {status}:")
            if status in (401, 403):
                assert isinstance(e, cl.AuthError)
                assert not e.retryable
            elif status == 402:  # noqa: PLR2004
                assert isinstance(e, cl.BillingError)
                assert not e.retryable
            elif status == 404:  # noqa: PLR2004
                assert isinstance(e, cl.EndpointNotFoundError)
                assert not e.retryable
            elif status in errs.RETRYABLE_4XX or status == 429 or status >= 500:  # noqa: PLR2004
                assert isinstance(e, cl.RetryableHTTPError)
                assert e.retryable
            else:
                assert isinstance(e, cl.ClientRejectedError)
                assert not e.retryable

    def test_fuzz_body_retry_after_oracle(self) -> None:
        """``_body_retry_after``：任意 JSON body → None 或 [0,60]，绝不抛。"""
        rng = fuzz_rng(20261102)
        for _ in range(_FUZZ_ITERS):
            body = json.dumps({"error": {"retry_after": _gen_json(rng)}})
            out = errs._body_retry_after(body)  # noqa: SLF001
            assert out is None or 0 <= out <= errs.MAX_RETRY_AFTER_S
        # 垃圾字节/截断 JSON/超深嵌套同样不抛
        for _ in range(200):
            body = "".join(rng.choice('{["a:,012') for _ in range(rng.randint(0, 60)))
            out = errs._body_retry_after(body)  # noqa: SLF001
            assert out is None or 0 <= out <= errs.MAX_RETRY_AFTER_S
        deep = "[" * 5000 + "]" * 5000
        assert errs._body_retry_after(deep) is None  # noqa: SLF001

    def test_body_retry_after_type_table(self) -> None:
        """body retry_after 类型表：bool/str/负/超限/NaN/inf 一律 None。"""
        cases: list[tuple[object, float | None]] = [
            (True, None),
            ("5", None),
            (-3, None),
            (61, None),
            (5, 5.0),
            (0, 0.0),
            (5.5, 5.5),
            (float("nan"), None),
            (float("inf"), None),
            (None, None),
            ([5], None),
            ({"x": 1}, None),
        ]
        for v, want in cases:
            body = f'{{"error": {{"retry_after": {json.dumps(v)}}}}}'
            assert errs._body_retry_after(body) == want, v  # noqa: SLF001

    def test_fuzz_header_retry_after_ascii(self) -> None:
        """ASCII 头面：``_retry_after`` → None 或 [0,60]；isdigit 数串被接受。"""
        rng = fuzz_rng(20261103)
        soup = "0123456789 +-eE.\t abcGMT:"
        for _ in range(_FUZZ_ITERS):
            raw = "".join(rng.choice(soup) for _ in range(rng.randint(0, 12)))
            h = httpx.Headers([(b"retry-after", raw.encode())])
            out = errs._retry_after(h)  # noqa: SLF001
            assert out is None or 0 <= out <= errs.MAX_RETRY_AFTER_S, raw
            if raw.strip().isdigit():
                secs = float(raw.strip())
                assert out == (secs if secs <= errs.MAX_RETRY_AFTER_S else None)

    def test_retry_after_digit_boundaries(self) -> None:
        """isdigit 数字串边界：``60`` 收、``61`` 拒、前导零照常、HTTP-date 退化。"""
        for raw, want in [(b"60", 60.0), (b"61", None), (b"060", 60.0), (b"0", 0.0)]:
            h = httpx.Headers([(b"retry-after", raw)])
            assert errs._retry_after(h) == want  # noqa: SLF001
        h = httpx.Headers({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"})
        assert errs._retry_after(h) is None  # noqa: SLF001

    @pytest.mark.parametrize("raw", [b"\xb2", b"\xb3", b"\xb9"])
    def test_retry_after_superscript_digit_degrades(self, raw: bytes) -> None:
        """C1：上标数字头应退化 ``None`` 而非炸 ``ValueError``。"""
        h = httpx.Headers([(b"retry-after", raw)])
        e = errs.classify_status(503, "x", h)
        assert e.retry_after is None

    def test_fuzz_classify_msg_bounded(self) -> None:
        """消息恒 ``HTTP {status}: {body[:300]}``——body 任长截 300。"""
        rng = fuzz_rng(20261104)
        for _ in range(500):
            body = "".join(
                rng.choice("ab{}\"'\x00é") for _ in range(rng.randint(0, 700))
            )
            e = errs.classify_status(rng.randint(400, 599), body, httpx.Headers())
            assert str(e) == f"HTTP {e.status}: {body[:300]}"


# ---------------------------------------------------------------- _model_switchable


class TestModelSwitchable:
    def test_truth_table(self) -> None:
        sw = errs._model_switchable  # noqa: SLF001
        for status in (-1, 0, 400, 500):
            assert not sw(cl.AuthError("x", status=status))
            assert not sw(cl.BillingError("x", status=status))
            assert not sw(cl.ClientRejectedError("x", status=status))
            assert sw(cl.EndpointNotFoundError("x", status=status))
        assert not sw(cl.RetryableHTTPError("x", status=-1, retryable=True))
        assert sw(cl.RetryableHTTPError("x", status=429, retryable=True))
        assert sw(cl.RetryableHTTPError("x", status=500, retryable=True))
        # 本地闸门 429 不切：换候选同令牌同队列，只是白占闸位
        assert not sw(
            cl.RetryableHTTPError(
                "HTTP 429: upstream message rate limited by local gate",
                status=429,
                retryable=True,
            )
        )
        # 非 retryable ChatError 不切；裸 retryable ChatError 切
        assert not sw(cl.ChatError("x", status=500, retryable=False))
        assert sw(cl.ChatError("x", status=500, retryable=True))
        # 截断与空响应严禁静默切模（交语义二分层）；畸形响应与内容过滤允许切模
        assert not sw(cl.EmptyContentError("x"))
        assert sw(cl.MalformedResponseError("x"))
        assert not sw(cl.LengthTruncatedError("x"))
        assert sw(cl.ContentFilterError("x"))

    def test_fuzz_oracle(self) -> None:
        """随机 ChatError 组合 → 与独立判据一致。"""
        rng = fuzz_rng(20261105)
        kinds: list[Callable[..., cl.ChatError]] = [
            cl.ChatError,
            cl.AuthError,
            cl.BillingError,
            cl.EndpointNotFoundError,
            cl.ClientRejectedError,
            cl.RetryableHTTPError,
        ]
        for _ in range(_FUZZ_ITERS):
            cls = rng.choice(kinds)
            status = rng.choice([-2, -1, 0, 200, 400, 404, 429, 500, 503])
            retryable = rng.random() < 0.5  # noqa: PLR2004
            e = cls("m", status=status, retryable=retryable)
            want = isinstance(e, cl.EndpointNotFoundError) or (
                e.retryable
                and not (isinstance(e, cl.RetryableHTTPError) and e.status < 0)
            )
            assert errs._model_switchable(e) == want  # noqa: SLF001


# ---------------------------------------------------------------- _parse_openai / _parse_anthropic


def _result_invariants(r: cl.ChatResult, latency: float) -> None:
    """产出 ChatResult 的硬不变量——任何形状下不得违反。"""
    assert r.content.strip(), "empty content must raise, not fabricate"
    assert r.finish_reason != "length"
    assert r.latency_s == round(latency, 3)
    assert isinstance(r.usage.prompt_tokens, int)
    assert isinstance(r.usage.completion_tokens, int)
    assert isinstance(r.usage.cached_tokens, int)


class TestParseOpenaiFuzz:
    def test_fuzz_payload_escape_family(self) -> None:
        """随机协议形状载荷 → ChatResult | ChatError | C3 逃逸族，三分天下。"""
        rng = fuzz_rng(20261108)
        outcomes: dict[str, int] = {"result": 0, "chaterror": 0, "escape": 0}
        for _ in range(_FUZZ_ITERS):
            payload = _gen_openai_payload(rng)
            try:
                r = dial.parse_openai(payload, 0.5)
            except cl.ChatError:
                outcomes["chaterror"] += 1
            except _PARSE_ESCAPES:
                # C3 已修——残余逃逸记账，下方断言钉零
                outcomes["escape"] += 1
            else:
                outcomes["result"] += 1
                _result_invariants(r, 0.5)
        assert outcomes["result"] > 0
        assert outcomes["escape"] == 0  # C3 修复后逃逸面恒空——非零即回归
        assert outcomes["chaterror"] > 0

    @pytest.mark.parametrize(
        "payload",
        [
            {"choices": [None]},
            {"choices": ["x"]},
            {"choices": [5]},
            {"choices": "abc"},
            {"choices": 5},
            {"choices": {"0": {}}},
            {"choices": [{"message": "x"}]},
            {"choices": [{"message": 5}]},
            {"choices": [{"message": {"content": 5}, "finish_reason": "stop"}]},
            {"choices": [{"message": {"content": [1]}, "finish_reason": "stop"}]},
            {
                "choices": [{"message": {"content": "x"}, "finish_reason": "stop"}],
                "usage": 5,
            },
            {
                "choices": [{"message": {"content": "x"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": "abc"},
            },
            {
                "choices": [{"message": {"content": "x"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens_details": 5},
            },
        ],
    )
    def test_malformed_shapes_typed_error(self, payload: dict[str, Any]) -> None:
        """C3：形状错 200 体应抛 ``MalformedResponseError`` 而非裸逃逸。"""
        c = _mock(lambda _r: json_resp(payload), base_url=_BYOK)
        with pytest.raises(cl.MalformedResponseError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_wire_nonfinite_usage_typed(self) -> None:
        """C3 wire 面：``1e999`` JSON 数值 → ``MalformedResponseError``（修复前 ``int(inf)`` 裸逃 ``OverflowError``）。"""
        body = (
            '{"choices":[{"message":{"content":"x"},"finish_reason":"stop"}],'
            '"usage":{"prompt_tokens":1e999}}'
        )
        c = _mock(lambda _r: httpx.Response(200, text=body), base_url=_BYOK)
        with pytest.raises(cl.MalformedResponseError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_result_field_type_pollution_observed(self) -> None:
        """P9 观测：``model``/``finish_reason``/``reasoning_content`` 非 str
        原样进 ``ChatResult``——不校验不强转。"""
        r = dial.parse_openai(
            {
                "choices": [
                    {
                        "message": {"content": "x", "reasoning_content": 5},
                        "finish_reason": 5,
                    }
                ],
                "model": 5,
            },
            0.1,
        )
        assert r.model == 5  # noqa: PLR2004 -- 观测：非 str 穿透
        assert r.finish_reason == 5  # noqa: PLR2004
        assert r.reasoning == 5  # noqa: PLR2004


class TestParseAnthropicFuzz:
    def test_fuzz_payload_escape_family(self) -> None:
        rng = fuzz_rng(20261109)
        c = _mock(lambda _r: json_resp({}), base_url=_ANTHROPIC)
        outcomes: dict[str, int] = {"result": 0, "chaterror": 0, "escape": 0}
        for _ in range(_FUZZ_ITERS):
            payload = _gen_anthropic_payload(rng)
            try:
                r = dial.parse_anthropic(payload, 0.5, c.api_key)
            except cl.ChatError:
                outcomes["chaterror"] += 1
            except _PARSE_ESCAPES:
                # C4 已修——残余逃逸记账，下方断言钉零
                outcomes["escape"] += 1
            else:
                outcomes["result"] += 1
                assert r.content.strip()
                assert r.finish_reason != "max_tokens"
        assert outcomes["result"] > 0
        assert outcomes["escape"] == 0  # C4 修复后逃逸面恒空——非零即回归
        assert outcomes["chaterror"] > 0

    @pytest.mark.parametrize(
        "payload",
        [
            {"type": "error", "error": "x"},
            {"type": "error", "error": 5},
            {"type": "message", "content": "text", "stop_reason": "end_turn"},
            {"type": "message", "content": 5, "stop_reason": "end_turn"},
            {"type": "message", "content": [None], "stop_reason": "end_turn"},
            {"type": "message", "content": ["x"], "stop_reason": "end_turn"},
            {
                "type": "message",
                "content": [{"type": "text", "text": "x"}],
                "stop_reason": "end_turn",
                "usage": 5,
            },
            {
                "type": "message",
                "content": [{"type": "text", "text": "x"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": "abc"},
            },
            {
                "type": "message",
                "content": [{"type": "text", "text": 5}],
                "stop_reason": "end_turn",
            },
        ],
    )
    def test_malformed_shapes_typed_error(self, payload: dict[str, Any]) -> None:
        """C4：anthropic 形状错 200 体应抛类型化错误而非裸逃逸。"""
        c = _mock(lambda _r: json_resp(payload), base_url=_ANTHROPIC)
        with pytest.raises(cl.ChatError):
            asyncio.run(c.chat("m", _MSGS))

    def test_anthropic_body_malformed_messages_observed(self) -> None:
        """P6 观测钉：缺键/非 dict messages → ``KeyError``/``TypeError`` 裸逃
        ``chat()``（调用方输入边界无校验）。"""
        c = _mock(lambda _r: json_resp({}), base_url=_ANTHROPIC)
        with pytest.raises(KeyError):  # P6 WONTFIX：调用方输入边界不校验
            asyncio.run(c.chat("m", [{"role": "system"}]))
        with pytest.raises(KeyError):  # 缺 role
            asyncio.run(c.chat("m", [{"content": "x"}]))
        with pytest.raises(TypeError):  # 非 dict 成员
            asyncio.run(c.chat("m", ["notadict"]))


# ---------------------------------------------------------------- list_models


class TestListModelsFuzz:
    def test_scalar_toplevel_malformed(self) -> None:
        """顶层标量 ``"nope"`` → list_models 抛 MalformedResponseError。"""
        c = _mock(lambda _r: json_resp("nope"), base_url=_BYOK)
        with pytest.raises(cl.MalformedResponseError):
            asyncio.run(c.list_models())

    def test_list_models_id_coercion_observed(self) -> None:
        """P4 观测：``str(m["id"])`` 强转——``None``→``"None"``、``""`` 原样、
        ``true``→``"True"``、容器转 repr。"""
        c = _mock(
            lambda _r: json_resp(
                {
                    "data": [
                        {"id": None},
                        {"id": 5},
                        {"id": ""},
                        {"id": True},
                        {"id": ["x"]},
                    ]
                }
            ),
            base_url=_BYOK,
        )
        assert asyncio.run(c.list_models()) == ["None", "5", "", "True", "['x']"]


# ---------------------------------------------------------------- URL 面


class TestUrlSurfaces:
    def test_fuzz_never_raises(self) -> None:
        """URL 函数对任意 str 绝不抛。"""
        rng = fuzz_rng(20261112)
        soup = "htp:/@.[]abcXYZ01234:/\t\n\x00é²-_%~?#&="
        for _ in range(_FUZZ_ITERS):
            u = "".join(rng.choice(soup) for _ in range(rng.randint(0, 30)))
            assert cl.provider_for_url(u) in (
                "gateway",
                "anthropic",
                "deepseek",
                "qwen",
                "openai",
                "custom",
            )
            assert isinstance(cl.normalize_base_url(u), str)

    def test_urlsplit_ws_stripping_divergence_observed(self) -> None:
        """``urlsplit`` 剥 ``\\t\\r\\n`` → provider 认 ``localhost``；
        httpx 请求期以 ``InvalidURL`` 拒。"""
        u = "http://local\nhost:3003"
        assert cl.provider_for_url(u) == "gateway"
        c = _mock(lambda _r: json_resp(chat_payload("OK")), base_url=u)
        with pytest.raises(cl.ChatError, match="invalid request URL"):
            asyncio.run(c.chat("m1", _MSGS))

    def test_userinfo_host_resolution(self) -> None:
        """``@`` 后才是真 host——userinfo 伪装不改变判定。"""
        assert cl.provider_for_url("http://evil.com@127.0.0.1:3003") == "gateway"
        assert cl.provider_for_url("http://127.0.0.1@evil.com:3003") == "custom"

    def test_normalize_not_idempotent_observed(self) -> None:
        """P8 观测：单调用只剥一层已知后缀——叠层后缀需多次调用。"""
        assert cl.normalize_base_url("http://x/v1/v1") == "http://x/v1"
        assert cl.normalize_base_url(cl.normalize_base_url("http://x/v1/v1")) == (
            "http://x"
        )
        assert cl.normalize_base_url("http://x/V1") == "http://x/V1"  # 大小写敏感

    def test_fuzz_normalize_invariants(self) -> None:
        """归一输出恒无尾 ``/``；剥后缀只认三个已知形。"""
        rng = fuzz_rng(20261113)
        suffixes = [
            "",
            "/",
            "/v1",
            "/V1",
            "/chat/completions",
            "/v1/chat/completions",
            "/api",
        ]
        for _ in range(_FUZZ_ITERS):
            u = "http://" + "".join(
                rng.choice("ab.:/01234") for _ in range(rng.randint(0, 10))
            )
            u += "".join(rng.choice(suffixes) for _ in range(rng.randint(0, 2)))
            out = cl.normalize_base_url(u)
            assert not out.endswith("/")


# ---------------------------------------------------------------- redact


class TestRedactFuzz:
    def test_fuzz_key_never_survives(self) -> None:
        """非空 api_key 值绝不留存输出；``redact`` 幂等。"""
        rng = fuzz_rng(20261114)
        soup = [
            "Bearer ",
            "sk-",
            "abc",
            "token",
            "=",
            ":",
            " ",
            "12345678",
            "x",
            "***",
        ]
        for _ in range(_FUZZ_ITERS):
            t = "".join(rng.choice(soup) for _ in range(rng.randint(0, 8)))
            key = f"k{rng.randbytes(4).hex()}"
            once = errs.redact(t, key)
            assert key not in once, (t, key)
            assert errs.redact(once, key) == once  # 幂等

    def test_fuzz_secret_forms_covered(self) -> None:
        """已知 secret 形全灭：Bearer/sk-/sk-ant-/AIza/kv 族。"""
        rng = fuzz_rng(20261115)
        for _ in range(_FUZZ_ITERS):
            tok = "".join(
                rng.choice("abcdefghijABCDEFGH_0123456789-")
                for _ in range(rng.randint(10, 24))
            )
            form = rng.choice(
                [
                    f"Bearer {tok}",
                    f"bearer {tok}",
                    f"sk-{tok}",
                    f"sk-ant-{tok}",
                    f"AIza{tok}",
                    f"token={tok}",
                    f"token:{tok}",
                    f"api_key={tok}",
                    f"x-api-key: {tok}",
                ]
            )
            out = errs.redact(f"prefix {form} suffix")
            assert tok not in out, form

    @pytest.mark.parametrize(
        ("text", "kept"),
        [
            ("token = abcdef", "abcdef"),  # ``=`` 前空格破 kv 模式
            ("password=abcdef", "abcdef"),  # 不在模式表
            ("key=abcdef", "abcdef"),  # 裸 key 不在模式表
            ("sk-short", "sk-short"),  # sk- 需 ≥8 位
            ("sk-ant-xy", "sk-ant-xy"),  # sk-ant- 需 ≥4 位
            ("api key=abcdef", "abcdef"),  # 空格破 api_key 形
        ],
    )
    def test_pattern_gaps_observed(self, text: str, kept: str) -> None:
        """P10 观测：模式表未覆盖的 secret 形原样留存——显式 api_key
        字面替换是唯一兜底。"""
        assert kept in errs.redact(text)


# ---------------------------------------------------------------- 请求组装 / 头


class TestRequestAssembly:
    def test_openai_headers_empty_key(self) -> None:
        """空 key → 零 Authorization 头（不发明凭证）。"""
        assert dial.openai_headers("") == {}

    def test_anthropic_headers_always_send_key_observed(self) -> None:
        """观测：anthropic 头恒发 ``x-api-key``——空 key 也发空值。"""
        h = dial.anthropic_headers("")
        assert h["x-api-key"] == ""
        assert h["anthropic-version"] == "2023-06-01"

    def test_extra_overrides_protocol_keys_observed(self) -> None:
        """P5 观测：``extra`` 可覆盖 ``model``/``messages``。"""
        body = dial.openai_body(
            "m1",
            _MSGS,
            cl.ChatOptions(extra={"model": "evil", "messages": []}),
        )
        assert body["model"] == "evil"
        assert body["messages"] == []

    def test_provider_override_wins(self) -> None:
        """显式 ``provider`` 压过 host 识别——custom host 走 anthropic 方言。"""
        reqs: list[httpx.Request] = []

        def handler(r: httpx.Request) -> httpx.Response:
            reqs.append(r)
            return json_resp(
                {
                    "type": "message",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "x"}],
                }
            )

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        c = cl.ChatClient(_BYOK, _KEY, provider="anthropic", http=http)
        asyncio.run(c.chat("m", _MSGS))
        assert reqs[0].url.path == "/v1/messages"

    def test_nonascii_api_key_typed(self) -> None:
        """C7：``künstlîch`` 类 key 应报 ``ChatError`` 而非裸 UnicodeEncodeError。"""
        c = _mock(lambda _r: json_resp(chat_payload("OK")), api_key="künstlîch")
        with pytest.raises(cl.ChatError):
            asyncio.run(c.chat("m1", _MSGS))

    def test_local_protocol_error_retryable_observed(self) -> None:
        """P2 观测：``LocalProtocolError``（真线上非法 header 值形态）被归
        ``RetryableHTTPError`` 传输族——客户端配置错烧满退避。"""

        def boom(req: httpx.Request) -> httpx.Response:
            msg = "illegal header value"
            raise httpx.LocalProtocolError(msg, request=req)

        c = _mock(boom, base_url=_BYOK)
        with pytest.raises(cl.RetryableHTTPError) as ei:
            asyncio.run(c.chat("m1", _MSGS))
        assert ei.value.retryable
        assert ei.value.status < 0


# ---------------------------------------------------------------- usage_sink


class TestUsageSinkFuzz:
    def test_fuzz_sink_accounting_iron_law(self) -> None:
        """先记账后抛错铁律：正常 200 记 outcome=ok；200 截断/空返回/过滤在抛错前同样记一笔；非 200/畸形不记账。"""
        rng = fuzz_rng(20261116)
        for _ in range(_FUZZ_ITERS_WIRE):
            recs: list[cl.UsageRecord] = []
            status = rng.choice([200, 200, 200, 400, 401, 404, 429, 500, 503])
            payload = _gen_openai_payload(rng) if status == 200 else {"e": 1}  # noqa: PLR2004
            c = _mock(
                lambda _r, p=payload, s=status: httpx.Response(s, text=json.dumps(p)),
                base_url=_BYOK,
                usage_sink=recs.append,
            )
            try:
                r = asyncio.run(c.chat("m1", _MSGS))
            except (
                cl.LengthTruncatedError,
                cl.EmptyContentError,
                cl.ContentFilterError,
            ) as e:
                assert len(recs) == 1
                want_outcome = (
                    "truncated"
                    if isinstance(e, cl.LengthTruncatedError)
                    else "empty"
                    if isinstance(e, cl.EmptyContentError)
                    else "filtered"
                )
                assert recs[0]["outcome"] == want_outcome
            except cl.ChatError:
                assert recs == []
            except _PARSE_ESCAPES:
                assert recs == []
            else:
                _result_invariants(r, r.latency_s)
                assert len(recs) == 1
                rec = recs[0]
                assert rec["outcome"] == "ok"
                assert rec["prompt_tokens"] == r.usage.prompt_tokens
                assert rec["completion_tokens"] == r.usage.completion_tokens
                assert rec["cached_tokens"] == r.usage.cached_tokens

    def test_sink_records_payload_model_observed(self) -> None:
        """P3 观测：sink 记响应自报 ``model``——缺字段记 ``""``，非请求模型。"""
        recs: list[cl.UsageRecord] = []
        c = _mock(
            lambda _r: json_resp({"choices": [{"message": {"content": "OK"}}]}),
            usage_sink=recs.append,
        )
        asyncio.run(c.chat("requested-model", _MSGS))
        assert recs[0]["model"] == ""


# ---------------------------------------------------------------- 合同违约错误字段语义


class TestErrorFieldSemantics:
    def test_length_status_200(self) -> None:
        """P1 修复钉：``LengthTruncatedError.status == 200``——与同族
        Empty/Malformed 齐平（修复前 -1 谎称传输层失败）。"""
        e = cl.LengthTruncatedError("x")
        assert e.status == 200  # noqa: PLR2004
        assert cl.EmptyContentError("x").status == 200  # noqa: PLR2004
        assert cl.MalformedResponseError("x").status == 200  # noqa: PLR2004

    def test_length_no_blind_backoff_retry(self) -> None:
        """``LengthTruncatedError.max_tries == 1``：传输层不做同参数盲重试，直交语义二分层。"""
        p = RetryPolicy()
        assert _backoff_delay(cl.LengthTruncatedError("x"), 0, p) is None
        d_empty = _backoff_delay(cl.EmptyContentError("x"), 0, p)
        assert d_empty == p.base_delay

    def test_error_fields_roundtrip(self) -> None:
        """``ChatError`` 字段构造面：status/retryable/retry_after/max_tries。"""
        e = cl.ChatError("m", status=418, retryable=True, retry_after=3.0, max_tries=7)
        assert (e.status, e.retryable, e.retry_after, e.max_tries) == (
            418,
            True,
            3.0,
            7,
        )
        # 子类默认参数面
        assert cl.AuthError("x").max_tries is None
        assert cl.RetryableHTTPError("x", retryable=True).max_tries is None
        e2 = cl.LengthTruncatedError("x", partial_content="半")
        assert e2.partial_content == "半"
        assert e2.max_tries == 1


# ---------------------------------------------------------------- chat() 综合不变量


class TestChatWireFuzz:
    def test_fuzz_only_known_outcomes(self) -> None:
        """任意 (status, payload) 下 ``chat()`` 两分天下：
        ChatResult | ChatError——绝不静默返回错误内容、零裸逃。"""
        rng = fuzz_rng(20261118)
        escapes = 0
        for _ in range(_FUZZ_ITERS_WIRE):
            status = rng.choice([200, 200, 200, 400, 401, 402, 404, 408, 429, 500, 503])
            payload = _gen_openai_payload(rng) if status == 200 else {"e": "x"}  # noqa: PLR2004
            c = _mock(
                lambda _r, p=payload, s=status: httpx.Response(s, text=json.dumps(p)),
                base_url=_BYOK,
            )
            err: cl.ChatError | None = None
            try:
                r = asyncio.run(c.chat("m1", _MSGS))
            except cl.ChatError as e:
                err = e
            except _PARSE_ESCAPES:
                escapes += 1  # C3 已修——残余逃逸记账，下方断言钉零
            else:
                _result_invariants(r, r.latency_s)
            if err is not None and status != 200:  # noqa: PLR2004
                assert err.status == status
        assert escapes == 0  # C3 修复后逃逸面恒空——非零即回归
