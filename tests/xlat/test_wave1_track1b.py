"""Wave 1 Track 1B 专项单元测试：方言/思考降级/TTL 缓存/截断防放大/缓存强化/logfix 并发。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from _xlatkit import chat_payload, json_resp, mock_client

from texlate.core.models import ChunkIn
from texlate.pipeline.config import materialize_prompt_prefix
from texlate.pipeline.logfix import judge_unknown_envs, retranslate_hits
from texlate.server.runner.state import Secrets, make_resid_segment_cache
from texlate.server.store import Store
from texlate.xlat import _dialects as dial
from texlate.xlat import client as cl
from texlate.xlat import pipeline as pl
from texlate.xlat import prompts, resid
from texlate.xlat.pipeline.repair import _make_repair_user
from texlate.xlat.pipeline.translator import GatewayTranslator, call_translator
from texlate.xlat.retry import RetryPolicy, call_with_backoff, no_contract_retry

if TYPE_CHECKING:
    from pathlib import Path

_MSGS = [
    {"role": "system", "content": "System instructions."},
    {"role": "user", "content": "Translate this."},
]


# ---------------------------------------------------------------- 1. Provider 方言与用量字段


class TestProviderAwareOpenAIDialect:
    def test_provider_for_url_openrouter_and_custom(self) -> None:
        assert cl.provider_for_url("https://openrouter.ai/api/v1") == "openrouter"
        assert cl.provider_for_url("https://eu.openrouter.ai/api") == "openrouter"
        assert cl.provider_for_url("https://api.o10.top/v1") == "custom"
        assert cl.PROVIDER_KEY_ENV["openrouter"] == "OPENROUTER_API_KEY"

    def test_deepseek_maps_reasoning_effort_to_thinking(self) -> None:
        _, _, b_off = dial.build_request(
            "openai",
            base_url="https://api.deepseek.com",
            api_key="k",
            model="deepseek-chat",
            messages=_MSGS,
            options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            stream=False,
            provider="deepseek",
        )
        assert b_off["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in b_off

        _, _, b_on = dial.build_request(
            "openai",
            base_url="https://api.deepseek.com",
            api_key="k",
            model="deepseek-reasoner",
            messages=_MSGS,
            options=cl.ChatOptions(reasoning_effort="high", max_tokens=512),
            stream=False,
            provider="deepseek",
        )
        assert b_on["thinking"] == {"type": "enabled"}
        assert "reasoning_effort" not in b_on
        assert b_on["max_tokens"] == dial.REASONING_ACTIVE_MIN_MAX_TOKENS

    def test_qwen_none_uses_enable_thinking_false(self) -> None:
        _, _, b_off = dial.build_request(
            "openai",
            base_url="https://dashscope.aliyuncs.com/compatible-mode",
            api_key="k",
            model="qwen3",
            messages=_MSGS,
            options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            stream=False,
            provider="qwen",
        )
        assert b_off["enable_thinking"] is False
        assert "reasoning_effort" not in b_off

        _, _, b_on = dial.build_request(
            "openai",
            base_url="https://dashscope.aliyuncs.com/compatible-mode",
            api_key="k",
            model="qwen3",
            messages=_MSGS,
            options=cl.ChatOptions(reasoning_effort="medium", max_tokens=512),
            stream=False,
            provider="qwen",
        )
        assert b_on.get("enable_thinking") is not True
        assert b_on["max_tokens"] == dial.REASONING_ACTIVE_MIN_MAX_TOKENS

    def test_openrouter_reasoning_and_cache_control(self) -> None:
        orig_msgs = [dict(m) for m in _MSGS]
        _, _, b_claude = dial.build_request(
            "openai",
            base_url="https://openrouter.ai/api",
            api_key="k",
            model="Anthropic/claude-3.7-sonnet",
            messages=orig_msgs,
            options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            stream=False,
            provider="openrouter",
        )
        assert b_claude["reasoning"] == {"enabled": False}
        assert "reasoning_effort" not in b_claude
        assert b_claude["messages"][0]["content"] == [
            {
                "type": "text",
                "text": "System instructions.",
                "cache_control": {"type": "ephemeral"},
            }
        ]
        # 绝不原地修改调用方入参
        assert orig_msgs[0]["content"] == "System instructions."

        _, _, b_gem = dial.build_request(
            "openai",
            base_url="https://openrouter.ai/api",
            api_key="k",
            model="google/gemini-2.5-pro",
            messages=orig_msgs,
            options=cl.ChatOptions(reasoning_effort="low", max_tokens=512),
            stream=False,
            provider="openrouter",
        )
        assert b_gem["reasoning"] == {"effort": "low"}
        assert isinstance(b_gem["messages"][0]["content"], list)
        assert b_gem["max_tokens"] == dial.REASONING_ACTIVE_MIN_MAX_TOKENS

        _, _, b_oa = dial.build_request(
            "openai",
            base_url="https://openrouter.ai/api",
            api_key="k",
            model="openai/gpt-5",
            messages=orig_msgs,
            options=cl.ChatOptions(reasoning_effort="high", max_tokens=512),
            stream=False,
            provider="openrouter",
        )
        assert b_oa["reasoning"] == {"effort": "high"}
        assert b_oa["messages"][0]["content"] == "System instructions."

    def test_custom_host_keeps_standard_reasoning_effort(self) -> None:
        _, _, body = dial.build_request(
            "openai",
            base_url="https://api.o10.top",
            api_key="k",
            model="anthropic/claude-sonnet-4",
            messages=_MSGS,
            options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            stream=False,
            provider=cl.provider_for_url("https://api.o10.top"),
        )
        assert body["reasoning_effort"] == "none"
        assert "reasoning" not in body
        assert "thinking" not in body
        assert body["messages"][0]["content"] == "System instructions."

    def test_openai_usage_cache_write_and_thoughts_token_count(self) -> None:
        u1 = dial._openai_usage(  # noqa: SLF001
            {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "prompt_tokens_details": {
                    "cached_tokens": 40,
                    "cache_write_tokens": 25,
                },
                "completion_tokens_details": {"thoughts_token_count": 17},
            }
        )
        assert (u1.cached_tokens, u1.cache_write_tokens, u1.reasoning_tokens) == (
            40,
            25,
            17,
        )

        u2 = dial._openai_usage(  # noqa: SLF001
            {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "cache_creation_input_tokens": 33,
                "thoughts_token_count": 19,
            }
        )
        assert (u2.cache_write_tokens, u2.reasoning_tokens) == (33, 19)


# ---------------------------------------------------------------- 2. reasoning_effort 渐进退让与 TTL 缓存


class TestEffortStepDownAndTTLCache:
    def test_invalid_value_none_steps_down_minimal_then_low(self) -> None:
        seen_efforts: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            eff = body.get("reasoning_effort", "<absent>")
            seen_efforts.append(eff)
            if eff == "none":
                return httpx.Response(
                    400,
                    text="{\"error\":{\"message\":\"Invalid value: 'none'. Supported values are: 'low', 'medium', 'high'.\"}}",
                )
            if eff == "minimal":
                return httpx.Response(
                    400,
                    text='{"error":{"message":"reasoning_effort must be one of low, medium, high"}}',
                )
            return json_resp(chat_payload("ok", model=body["model"]))

        c1 = mock_client(handler, base_url="https://api.example.com", api_key="k")
        r1 = asyncio.run(
            c1.chat(
                "gpt-5-test",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            )
        )
        assert r1.content == "ok"
        assert seen_efforts == ["none", "minimal", "low"]

        # 新建 ChatClient 实例命中进程级 floor 缓存，直发 low，0 次 400
        c2 = mock_client(handler, base_url="https://api.example.com", api_key="k")
        r2 = asyncio.run(
            c2.chat(
                "gpt-5-test",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            )
        )
        assert r2.content == "ok"
        assert seen_efforts == ["none", "minimal", "low", "low"]

    def test_step_down_low_exhausted_strips_effort(self) -> None:
        seen: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            eff = body.get("reasoning_effort", "<absent>")
            seen.append(eff)
            if eff in ("none", "minimal", "low"):
                return httpx.Response(
                    400,
                    text=f"{{\"error\":{{\"message\":\"Invalid value: '{eff}'. Supported values are: 'medium', 'high'.\"}}}}",
                )
            return json_resp(chat_payload("ok", model=body["model"]))

        c = mock_client(handler, base_url="https://api.example.com", api_key="k")
        r = asyncio.run(
            c.chat(
                "m-med-only",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            )
        )
        assert r.content == "ok"
        assert seen == ["none", "minimal", "low", "<absent>"]

    def test_process_level_capability_cache_shared_ttl_bounded_and_reset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [100.0]
        monkeypatch.setattr(cl.time, "monotonic", lambda: clock[0])

        calls = 0

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            body = json.loads(req.content)
            if "prompt_cache_key" in body:
                return httpx.Response(
                    400,
                    text='{"error":{"message":"Unknown parameter: prompt_cache_key"}}',
                )
            return json_resp(chat_payload("ok", model=body["model"]))

        opts = cl.ChatOptions(prompt_cache_key="texlate:1", max_tokens=512)
        c1 = mock_client(handler, base_url="https://api.example.com", api_key="k")
        asyncio.run(c1.chat("m-share", _MSGS, options=opts))
        assert calls == 2  # noqa: PLR2004

        # 另一个 ChatClient 实例共享缓存：直接剥离，只发 1 次
        c2 = mock_client(handler, base_url="https://api.example.com", api_key="k")
        asyncio.run(c2.chat("m-share", _MSGS, options=opts))
        assert calls == 3  # noqa: PLR2004

        # 超过 TTL（30 min）后重新探测
        clock[0] += 1801.0
        asyncio.run(c2.chat("m-share", _MSGS, options=opts))
        assert calls == 5  # noqa: PLR2004

        # reset_capability_cache 立即清空
        cl.reset_capability_cache()
        assert c2._unsupported_params == {}  # noqa: SLF001

        # 容量上限 256 淘汰
        for i in range(270):
            clock[0] += 0.01
            cl._record_unsupported_params(  # noqa: SLF001
                ("https://cap.test", f"m-{i}"), {"temperature"}
            )
        assert len(cl._GLOBAL_UNSUPPORTED_PARAMS) == 256  # noqa: PLR2004, SLF001
        assert ("https://cap.test", "m-0") not in cl._GLOBAL_UNSUPPORTED_PARAMS  # noqa: SLF001
        assert ("https://cap.test", "m-269") in cl._GLOBAL_UNSUPPORTED_PARAMS  # noqa: SLF001

    def test_qwen_enable_thinking_400_auto_stripped(self) -> None:
        seen_bodies: list[dict[str, Any]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            seen_bodies.append(body)
            if "enable_thinking" in body:
                return httpx.Response(
                    400,
                    text='{"error":{"message":"invalid parameter: enable_thinking"}}',
                )
            return json_resp(chat_payload("ok", model=body["model"]))

        c = mock_client(
            handler,
            base_url="https://dashscope.aliyuncs.com/compatible-mode",
            api_key="k",
        )
        r1 = asyncio.run(
            c.chat(
                "qwen-no-think",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            )
        )
        assert r1.content == "ok"
        assert "enable_thinking" in seen_bodies[0]
        assert "enable_thinking" not in seen_bodies[1]

        # 命中缓存后直发不含 enable_thinking 的请求
        r2 = asyncio.run(
            c.chat(
                "qwen-no-think",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            )
        )
        assert r2.content == "ok"
        assert len(seen_bodies) == 3  # noqa: PLR2004
        assert "enable_thinking" not in seen_bodies[2]

    def test_openrouter_mandatory_reasoning_steps_down_without_blacklisting_high(
        self,
    ) -> None:
        seen_reasoning: list[object] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            r = body.get("reasoning")
            seen_reasoning.append(r)
            if r == {"enabled": False}:
                return httpx.Response(
                    400,
                    text='{"error":{"message":"Reasoning is mandatory for this endpoint and cannot be disabled."}}',
                )
            if r == {"effort": "minimal"}:
                return httpx.Response(
                    400,
                    text="{\"error\":{\"message\":\"Invalid value: 'minimal'. Supported values are: 'low', 'medium', 'high'.\"}}",
                )
            return json_resp(chat_payload("ok", model=body["model"]))

        c = mock_client(handler, base_url="https://openrouter.ai/api", api_key="k")
        r1 = asyncio.run(
            c.chat(
                "vendor/mandatory-r",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="none", max_tokens=512),
            )
        )
        assert r1.content == "ok"
        assert seen_reasoning == [
            {"enabled": False},
            {"effort": "minimal"},
            {"effort": "low"},
        ]

        # 显式 high 请求未被全局拉黑，仍正常携带 reasoning.effort="high"
        r2 = asyncio.run(
            c.chat(
                "vendor/mandatory-r",
                _MSGS,
                options=cl.ChatOptions(reasoning_effort="high", max_tokens=512),
            )
        )
        assert r2.content == "ok"
        assert seen_reasoning[-1] == {"effort": "high"}

    def test_record_effort_floor_is_monotonic(self) -> None:
        key = ("https://mono.test", "m-floor")
        cl._record_effort_floor(key, "low")  # noqa: SLF001
        assert cl._get_effort_floor(key) == "low"  # noqa: SLF001
        # 并发乱序写入更低档位不得回退
        cl._record_effort_floor(key, "minimal")  # noqa: SLF001
        assert cl._get_effort_floor(key) == "low"  # noqa: SLF001
        cl._record_effort_floor(key, "none")  # noqa: SLF001
        assert cl._get_effort_floor(key) == "low"  # noqa: SLF001
        # 升级至 ""（完全剥离）后不得回退到 low
        cl._record_effort_floor(key, "")  # noqa: SLF001
        assert cl._get_effort_floor(key) == ""  # noqa: SLF001
        cl._record_effort_floor(key, "low")  # noqa: SLF001
        assert cl._get_effort_floor(key) == ""  # noqa: SLF001

    def test_first_nonzero_skips_empty_str_and_openrouter_cache_control_last_sys(
        self,
    ) -> None:
        assert dial._first_nonzero("", None, 0, 7) == 7  # noqa: PLR2004, SLF001
        assert dial._first_nonzero("", None, 0) == 0  # noqa: SLF001
        msgs = [
            {"role": "system", "content": "First system."},
            {"role": "system", "content": "   "},
            {"role": "system", "content": "Last system."},
            {"role": "user", "content": "Hello"},
        ]
        out = dial._with_openrouter_cache_control(msgs)  # noqa: SLF001
        assert out[0]["content"] == "First system."
        assert out[1]["content"] == "   "
        assert out[2]["content"] == [
            {
                "type": "text",
                "text": "Last system.",
                "cache_control": {"type": "ephemeral"},
            }
        ]


# ---------------------------------------------------------------- 3. 阶段分档 reasoning_effort


class TestStageTieredReasoningEffort:
    def test_call_translator_passes_effort_directly(self) -> None:
        seen: dict[str, Any] = {}

        class _ProtocolTr:
            async def translate(
                self,
                *,
                system: str,  # noqa: ARG002
                user: str,  # noqa: ARG002
                temperature: float,  # noqa: ARG002
                max_tokens: int,  # noqa: ARG002
                reasoning_effort: str | None = None,
            ) -> str:
                seen["effort"] = reasoning_effort
                return "done"

        out = asyncio.run(
            call_translator(
                _ProtocolTr(),  # type: ignore[arg-type]
                system="s",
                user="u",
                temperature=0.1,
                max_tokens=512,
                reasoning_effort="none",
            )
        )
        assert out == "done"
        assert seen["effort"] == "none"

    def test_gateway_translator_respects_channel_effort_over_stage_hint(self) -> None:
        seen_opts: list[cl.ChatOptions] = []

        class _FakeClient:
            async def chat(
                self,
                _model: str,
                _msgs: list[dict[str, str]],
                *,
                options: cl.ChatOptions,
            ) -> cl.ChatResult:
                seen_opts.append(options)
                return cl.ChatResult("ok", "", "stop", cl.Usage(), "m", 0.01)

        tr_auto = GatewayTranslator(_FakeClient(), "m", reasoning_effort="")  # type: ignore[arg-type]
        asyncio.run(
            call_translator(
                tr_auto,
                system="s",
                user="u",
                temperature=0.1,
                max_tokens=512,
                reasoning_effort="none",
            )
        )
        assert seen_opts[-1].reasoning_effort == "none"

        tr_pinned = GatewayTranslator(_FakeClient(), "m", reasoning_effort="high")  # type: ignore[arg-type]
        asyncio.run(
            call_translator(
                tr_pinned,
                system="s",
                user="u",
                temperature=0.1,
                max_tokens=512,
                reasoning_effort="none",
            )
        )
        assert seen_opts[-1].reasoning_effort == "high"


# ---------------------------------------------------------------- 4. no_contract_retry / 小 kind 紧装箱 / same_source


class TestAntiAmplificationAndPacking:
    def test_no_contract_retry_skips_blind_retry_only_inside_ctx(
        self, recorded_sleeps: list[float]
    ) -> None:
        attempts_ctx = 0

        async def _empty_ctx() -> str:
            nonlocal attempts_ctx
            attempts_ctx += 1
            msg = "empty"
            raise cl.EmptyContentError(msg)

        with pytest.raises(cl.EmptyContentError), no_contract_retry():
            asyncio.run(call_with_backoff(_empty_ctx, policy=RetryPolicy(max_tries=3)))
        assert attempts_ctx == 1
        assert recorded_sleeps == []

        # 单条路径（上下文外）保持正常重试语义
        attempts_normal = 0

        async def _empty_normal() -> str:
            nonlocal attempts_normal
            attempts_normal += 1
            msg = "empty"
            raise cl.EmptyContentError(msg)

        with pytest.raises(cl.EmptyContentError):
            asyncio.run(
                call_with_backoff(_empty_normal, policy=RetryPolicy(max_tries=3))
            )
        assert attempts_normal == 2  # noqa: PLR2004

    def test_small_kinds_pack_with_single_worker(self) -> None:
        chunks = [
            ChunkIn(f"cap{i}", f"Figure caption {i} text here.", "caption")
            for i in range(6)
        ]
        pipe = pl.XlatPipeline(
            pl.MockTranslator(),
            config=pl.PipelineConfig(concurrency=6, batch_max_chars=12000),
        )
        items = pipe._build_work_items(chunks, [])  # noqa: SLF001
        assert len(items) == 1
        assert items[0].kind == "batch"
        assert len(items[0].members) == 6  # noqa: PLR2004

    def test_make_repair_user_skips_echo_on_same_source(self) -> None:
        c = ChunkIn("c1", "Unchanged English source sentence.", "para")
        cfg = pl.PipelineConfig()
        u_echo = _make_repair_user(
            c, c.content, c.content, "same_source: identical", cfg=cfg
        )
        assert "[previous_translation]" not in u_echo

        u_diff = _make_repair_user(
            c, c.content, "  Unchanged English source sentence.  ", "other err", cfg=cfg
        )
        assert "[previous_translation]" not in u_diff

        u_keep = _make_repair_user(
            c, c.content, "部分译文缺占位符", "missing [[MATH_1]]", cfg=cfg
        )
        assert "[previous_translation]" in u_keep


# ---------------------------------------------------------------- 5. 缓存前缀一致 / resid / logfix / state


class TestPromptPrefixResidAndLogfix:
    def test_materialize_prompt_prefix_matches_pipeline_fallback(self) -> None:
        chunks = [
            ChunkIn("s1", "Opening section title", "section_title"),
            ChunkIn("p1", "First body paragraph " * 10, "para"),
        ]
        rows = [{"kind": c.kind, "src_text": c.content} for c in chunks]
        auto_terms = {"Transformer": "变换器"}

        pipe = pl.XlatPipeline(pl.MockTranslator())
        p_pipe = pipe._materialize(chunks, auto_terms=auto_terms)  # noqa: SLF001
        p_cfg = materialize_prompt_prefix(
            rows, tgt_lang="Chinese", src_lang="English", auto_terms=auto_terms
        )
        assert p_cfg.system == p_pipe.system
        assert p_cfg.cache_key == p_pipe.cache_key
        assert p_cfg.doc_glossary == {"Transformer": "变换器"}
        assert p_cfg.paper_ctx.startswith("Opening section title")
        assert len(p_cfg.paper_ctx) <= prompts.PAPER_CTX_MAX_CHARS

    def test_resid_warmup_wave_and_seen_none(self, tmp_path: Path) -> None:
        assert resid.RESID_BATCH_MAX_ITEMS == 32  # noqa: PLR2004
        tex = tmp_path / "a.tex"
        long_span = "This is a long residual English sentence " + ("detail " * 20)
        short_span = "Short residual English cell text here"
        tex.write_text(
            f"\\begin{{tabular}}{{l}}\n{long_span} \\\\\n{short_span} \\\\\n\\end{{tabular}}\n",
            encoding="utf-8",
        )
        order: list[int] = []
        efforts: list[str | None] = []

        class _Tr:
            async def translate(self, **kw: object) -> str:
                user = str(kw["user"])
                order.append(len(user))
                eff = kw.get("reasoning_effort")
                efforts.append(eff if isinstance(eff, str) else None)
                if "Short residual" in user:
                    return "no cjk kept english"
                return "中文残英译文"

        seen_none: set[str] = set()
        opts = resid.SweepOpts(batch_max_chars=120, concurrency=4)
        m1 = asyncio.run(resid.sweep_tree(tmp_path, _Tr(), opts, seen_none=seen_none))  # type: ignore[arg-type]
        assert m1["calls"] == 2  # noqa: PLR2004
        assert order[0] < order[1]  # 最短批优先单飞暖缓存
        assert all(e == "none" for e in efforts)
        assert any("Short residual" in s for s in seen_none)

        # 二次清扫传入 seen_none → 不再重复发送被拒的 short_span
        tex.write_text(
            f"\\begin{{tabular}}{{l}}\n{short_span} \\\\\n\\end{{tabular}}\n",
            encoding="utf-8",
        )
        m2 = asyncio.run(resid.sweep_tree(tmp_path, _Tr(), opts, seen_none=seen_none))  # type: ignore[arg-type]
        assert m2["calls"] == 0
        assert m2["kept_en"] == 1

    def test_logfix_retranslate_hits_concurrent_and_deterministic(self) -> None:
        active = 0
        peak = 0

        class _FakePipe:
            async def retranslate_chunk(
                self, c: ChunkIn, _fb: str
            ) -> pl.ChunkResult | None:
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                try:
                    # 反向延迟验证并发执行且最终按 hits 原序回填
                    idx = int(c.chunk_id.split(":")[1])
                    await asyncio.sleep(0.01 * (6 - idx))
                    if idx == 2:  # noqa: PLR2004
                        return None
                    if idx == 3:  # noqa: PLR2004
                        return pl.ChunkResult(
                            c.chunk_id, c.content, c.content, c.kind, status="fault"
                        )
                    return pl.ChunkResult(
                        c.chunk_id, c.content, f"译文{idx}", c.kind, status="ok"
                    )
                finally:
                    active -= 1

        chunk_ins = {f"0:{i}": ChunkIn(f"0:{i}", f"src {i}", "para") for i in range(6)}
        hits = {
            f"0:{i}": {"file": "main.tex", "line": i + 1, "head": "err"}
            for i in range(6)
        }
        run = SimpleNamespace(
            pipe=_FakePipe(),
            chunk_ins=chunk_ins,
            trans={0: {3: "old"}},
            sent_groups={},
        )
        rep = asyncio.run(retranslate_hits(run, hits, cap=5))  # type: ignore[arg-type]
        assert peak > 1
        assert peak <= 4  # noqa: PLR2004
        assert rep["retranslated"] == ["0:0", "0:1", "0:4"]
        assert rep["kept_transport_err"] == ["0:2"]
        assert rep["reverted_rules"] == ["0:3"]
        assert rep["over_cap"] == ["0:5"]
        assert run.trans[0][0] == "译文0"
        assert run.trans[0][4] == "译文4"
        assert 3 not in run.trans[0]  # noqa: PLR2004

    def test_logfix_retranslate_hits_isolates_unexpected_exception(self) -> None:
        class _FlakyPipe:
            async def retranslate_chunk(
                self, c: ChunkIn, _fb: str
            ) -> pl.ChunkResult | None:
                if c.chunk_id == "0:1":
                    msg = "boom"
                    raise RuntimeError(msg)
                return pl.ChunkResult(
                    c.chunk_id, c.content, f"ok-{c.chunk_id}", c.kind, status="ok"
                )

        chunk_ins = {f"0:{i}": ChunkIn(f"0:{i}", f"src {i}", "para") for i in range(3)}
        hits = {
            f"0:{i}": {"file": "main.tex", "line": i + 1, "head": "err"}
            for i in range(3)
        }
        run = SimpleNamespace(
            pipe=_FlakyPipe(), chunk_ins=chunk_ins, trans={}, sent_groups={}
        )
        rep = asyncio.run(retranslate_hits(run, hits, cap=5))  # type: ignore[arg-type]
        assert rep["retranslated"] == ["0:0", "0:2"]
        assert rep["kept_transport_err"] == ["0:1"]

    def test_judge_unknown_envs_passes_none_effort_and_8192_tokens(self) -> None:
        seen: dict[str, Any] = {}

        class _JudgeTr:
            async def translate(self, **kw: object) -> str:
                seen.update(kw)
                return '{"myenv": false}'

        res = asyncio.run(judge_unknown_envs({"myenv": "code()"}, _JudgeTr()))  # type: ignore[arg-type]
        assert res == {"myenv": False}
        assert seen["max_tokens"] == 8192  # noqa: PLR2004
        assert seen["reasoning_effort"] == "none"

    def test_make_resid_segment_cache_decoupled_from_tuning_knobs(
        self, tmp_path: Path
    ) -> None:
        store = Store(tmp_path / "r.db")
        store.open()
        try:
            sec = Secrets(base_url="https://api.example.com", api_key="k", model="m")
            c1 = make_resid_segment_cache(
                store, model="m", target_lang="zh-CN", secrets=sec, options={}
            )
            c2 = make_resid_segment_cache(
                store,
                model="m",
                target_lang="zh-CN",
                secrets=sec,
                options={
                    "auto_glossary": True,
                    "glossary": str(tmp_path / "other.yaml"),
                },
            )
            assert c1._prefix == c2._prefix  # type: ignore[attr-defined]  # noqa: SLF001
        finally:
            store.close()
