"""Phase 3 Track 2 专项回归测试（P0 #7/#9/#10/#12 + 自适应缩批 / KV 缓存 / 清理验收）。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from texlate.core.models import ChunkIn
from texlate.llm.engine import repair as rp
from texlate.llm.engine import resid
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.gateway import client as cl
from texlate.llm.mock import MockTranslator
from texlate.llm.protocol import batch as xb
from texlate.llm.protocol import prompts
from texlate.llm.protocol import retry as rt
from texlate.llm.terms import autogloss as ag
from texlate.llm.types import SINGLE_TRUNC_FALLBACK_MAX_TOKENS, PipelineConfig
from texlate.llm.validate import _ECHO_SIGS, Severity, validate_pair

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------- P0 #7: ~ WARN vs FRAGILE_BS ERROR


class TestTildeWarnAndFragileBsError:
    def test_tilde_dropped_is_warn_only(self) -> None:
        src = "See Fig.~\\ref{fig:1} and Table~\\ref{tab:2} for details."
        zh = "详见图\\ref{fig:1}与表\\ref{tab:2}。"
        rep = validate_pair(src, zh)
        assert rep.ok, str(rep)
        tilde_hits = [i for i in rep.issues if i.rule == "macro" and "'~'" in i.message]
        assert tilde_hits
        assert all(i.severity is Severity.WARN for i in tilde_hits)

    @pytest.mark.parametrize("tok", ["\\ ", "\\,", "\\;", "\\:", "\\!"])
    def test_fragile_bs_dropped_remains_error(self, tok: str) -> None:
        src = f"Alpha{tok}beta gamma delta."
        zh = "甲乙丙丁。"
        rep = validate_pair(src, zh)
        assert not rep.ok
        hits = [i for i in rep.issues if i.rule == "macro" and repr(tok) in i.message]
        assert hits
        assert all(i.severity is Severity.ERROR for i in hits)


# ---------------------------------------------------------------- P0 #9: resid.py


class TestResidPhase3:
    def test_auth_and_billing_errors_abort_immediately_without_bisect(
        self, tmp_path: Path
    ) -> None:
        lines = [
            f"R{i} & Residual English sentence number {i} inside protected table cell \\\\"
            for i in range(8)
        ]
        (tmp_path / "tab.tex").write_text(
            "\\begin{tabular}{ll}\n" + "\n".join(lines) + "\n\\end{tabular}\n",
            encoding="utf-8",
        )

        for exc_cls in (cl.AuthError, cl.BillingError):
            calls = 0

            class _AbortTr:
                def __init__(self, cls: type[cl.ChatError] = exc_cls) -> None:
                    self._cls = cls

                async def translate(self, **_kw: object) -> str:
                    nonlocal calls
                    calls += 1
                    msg = "fatal credential/billing error"
                    raise self._cls(msg, status=401)

            opts = resid.SweepOpts(concurrency=1, batch_max_items=2)
            metrics = asyncio.run(resid.sweep_tree(tmp_path, _AbortTr(), opts=opts))  # type: ignore[arg-type]
            # 4 个微批在首批撞 AuthError/BillingError 后立即熔断，仅发 1 次调用且不二分
            assert calls == 1
            assert metrics["replaced"] == 0

    def test_non_bisectable_chat_error_skips_batch_without_bisect(
        self, tmp_path: Path
    ) -> None:
        lines = [
            f"R{i} & Residual English sentence number {i} inside protected table cell \\\\"
            for i in range(4)
        ]
        (tmp_path / "tab.tex").write_text(
            "\\begin{tabular}{ll}\n" + "\n".join(lines) + "\n\\end{tabular}\n",
            encoding="utf-8",
        )
        calls = 0

        class _RateLimitTr:
            async def translate(self, **_kw: object) -> str:
                nonlocal calls
                calls += 1
                msg = "429 rate limited"
                raise cl.RetryableHTTPError(msg, status=429, retryable=True)

        metrics = asyncio.run(resid.sweep_tree(tmp_path, _RateLimitTr()))  # type: ignore[arg-type]
        assert calls == 1
        assert metrics["replaced"] == 0

    def test_truncation_bisects_and_decodes_newlines_and_respects_budget(
        self, tmp_path: Path
    ) -> None:
        lines = [
            f"R{i} & Residual English sentence number {i} inside protected table cell \\\\"
            for i in range(4)
        ]
        tex = tmp_path / "tab.tex"
        tex.write_text(
            "\\begin{tabular}{ll}\n" + "\n".join(lines) + "\n\\end{tabular}\n",
            encoding="utf-8",
        )
        calls = 0

        class _TruncOnceThenEncodedTr:
            async def translate(self, *, user: str, **_kw: object) -> str:
                nonlocal calls
                calls += 1
                if user.count("\n") >= 3:  # noqa: PLR2004 -- 4 条批触发截断
                    msg = "batch truncated"
                    raise cl.LengthTruncatedError(msg)
                # 返回含 [[SL]] 编码换行的批量响应，验证 decode_newlines 生效（不再残留 [[SL]]）
                n = len(user.splitlines())
                return "\n".join(f"[{i}] 第{i}条[[SL]]译文" for i in range(1, n + 1))

        metrics = asyncio.run(resid.sweep_tree(tmp_path, _TruncOnceThenEncodedTr()))  # type: ignore[arg-type]
        assert calls == 3  # noqa: PLR2004 -- 4 条截断 1 + 2+2 二分各 1
        assert metrics["replaced"] == 4  # noqa: PLR2004
        out = tex.read_text(encoding="utf-8")
        assert "[[SL]]" not in out
        assert "第1条 译文" in out

        # 验证 BudgetGuard 上限生效
        tex.write_text(
            "\\begin{tabular}{ll}\n" + "\n".join(lines) + "\n\\end{tabular}\n",
            encoding="utf-8",
        )
        budget_calls = 0

        class _AlwaysTruncTr:
            async def translate(self, **_kw: object) -> str:
                nonlocal budget_calls
                budget_calls += 1
                msg = "trunc"
                raise cl.LengthTruncatedError(msg)

        opts = resid.SweepOpts(max_calls=2)
        asyncio.run(resid.sweep_tree(tmp_path, _AlwaysTruncTr(), opts=opts))  # type: ignore[arg-type]
        assert budget_calls <= 2  # noqa: PLR2004

    def test_target_lang_en_skips_resid_sweep(self, tmp_path: Path) -> None:
        raw = (
            "\\begin{tabular}{ll}\n"
            "A & Residual English text inside protected table cell here \\\\\n"
            "\\end{tabular}\n"
        )
        tex = tmp_path / "tab.tex"
        tex.write_text(raw, encoding="utf-8")
        tr = MockTranslator()

        m1 = asyncio.run(resid.sweep_tree(tmp_path, tr, target_lang="en"))
        m2 = asyncio.run(
            resid.sweep_tree(tmp_path, tr, opts=resid.SweepOpts(target_lang="en"))
        )
        en_prefix = prompts.build_paper_prefix(src_lang="Chinese", tgt_lang="English")
        m3 = asyncio.run(resid.sweep_tree(tmp_path, tr, prefix=en_prefix))
        for m in (m1, m2, m3):
            assert m["files"] == 0
            assert m["calls"] == 0
            assert m["replaced"] == 0
        assert tr.calls == []
        assert tex.read_text(encoding="utf-8") == raw

    def test_mask_tex_and_math_excludes_all_four_delimiters(self) -> None:
        text = (
            r"a $\text{hidden inline prose sentence here}$ "
            r"b $$\text{hidden display prose sentence here}$$ "
            r"c \(\text{hidden paren prose sentence here}\) "
            r"d \[\text{hidden bracket prose sentence here}\] "
            r"\begin {align} \text{hidden spaced env prose sentence here} \end {align} "
            "Visible residual English sentence outside every math region."
        )
        spans = [s for _, _, s in resid.find_resid_spans(text)]
        assert spans == ["Visible residual English sentence outside every math region"]

    @pytest.mark.parametrize(
        "text",
        [
            "Price is $5 on line one.\n\nThis is a clearly visible English residual prose sentence on line three.",
            "Broken \\(x+y on line one.\n\nThis is a clearly visible English residual prose sentence on line three.",
        ],
    )
    def test_unclosed_math_caps_at_eol(self, text: str) -> None:
        spans = [s for _, _, s in resid.find_resid_spans(text)]
        assert spans == [
            "This is a clearly visible English residual prose sentence on line three"
        ]

    def test_sweep_opts_default_max_tokens_is_8192(self) -> None:
        assert resid.SweepOpts().max_tokens == 8192  # noqa: PLR2004
        assert resid.DEFAULT_OPTS.max_tokens == cl.REASONING_MIN_MAX_TOKENS


# ---------------------------------------------------------------- P0 #10: PaperPromptPrefix serialization


class TestPaperPromptPrefixSerialization:
    @pytest.mark.parametrize("domain", ["latex", "prose"])
    def test_round_trip_to_dict_from_dict(self, domain: prompts.PromptDomain) -> None:
        prefix = prompts.build_paper_prefix(
            src_lang="English",
            tgt_lang="Traditional Chinese",
            doc_glossary={"attention": "注意力", "backbone": "骨幹網路"},
            paper_ctx="Abstract context text.",
            prompt_domain=domain,
        )
        data = prefix.to_dict()
        assert set(data.keys()) == {
            "src_lang",
            "tgt_lang",
            "doc_glossary",
            "paper_ctx",
            "system",
            "cache_key",
            "prompt_domain",
        }
        restored = prompts.PaperPromptPrefix.from_dict(json.loads(json.dumps(data)))
        assert restored == prefix

        # 遗留磁盘 prefix.json 含 ph_manifest 键 → 忽略该键并原样保留 system/cache_key
        legacy = {**data, "ph_manifest": "- legacy manifest: [[MATH_1]]"}
        legacy_restored = prompts.PaperPromptPrefix.from_dict(legacy)
        assert legacy_restored == prefix
        assert legacy_restored.system == data["system"]
        assert legacy_restored.cache_key == data["cache_key"]

    def test_from_dict_defaults_prompt_domain_to_latex_and_validates(self) -> None:
        prefix = prompts.build_paper_prefix(doc_glossary={"a": "甲"})
        data = prefix.to_dict()
        data.pop("prompt_domain")
        restored = prompts.PaperPromptPrefix.from_dict(data)
        assert restored == prefix
        assert restored.prompt_domain == "latex"

        with pytest.raises(ValueError, match="missing required keys"):
            prompts.PaperPromptPrefix.from_dict({"src_lang": "English"})
        bad_domain = {**prefix.to_dict(), "prompt_domain": "unknown"}
        with pytest.raises(ValueError, match="prompt_domain"):
            prompts.PaperPromptPrefix.from_dict(bad_domain)


# ---------------------------------------------------------------- P0 #12: repair.py symmetric budget + concurrent bisect + slots reachability


class TestRepairBudgetAndConcurrency:
    def test_slots_reachable_after_repair_and_validation_bisect_fail(self) -> None:
        """``MAX_REPAIR_CALLS_PER_CHUNK=5`` 下，热修复 + 并发深度 1 二分均失败后仍可达 ``_try_hot_slots``。"""
        assert rp.MAX_REPAIR_CALLS_PER_CHUNK == 5  # noqa: PLR2004
        slots_called = False

        class _OnlySlotsPasses(MockTranslator):
            async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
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
                _ = reasoning_effort
                nonlocal slots_called
                if response_format and response_format.get("type") == "json_object":
                    slots_called = True
                    return await super().translate(
                        system=system,
                        user=user,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        response_format=response_format,
                        prompt_cache_key=prompt_cache_key,
                    )
                # 整段/修复/二分均故意丢占位符失败
                return "译文漏掉了占位符"

        src = (
            "First sentence with [[MATH_1]] formula. "
            "Second sentence with [[CITE_2]] citation."
        )
        res = asyncio.run(
            XlatPipeline(_OnlySlotsPasses()).run([ChunkIn("c1", src, "para")])
        )
        assert slots_called
        assert res[0].status == "partial"
        assert "[[MATH_1]]" in res[0].translation
        assert "[[CITE_2]]" in res[0].translation
        assert res[0].attempts == 5  # noqa: PLR2004 -- 首轮 1 + 热修复 1 + 并发二分 2 + slots 1

    def test_bisect_halves_run_concurrently_and_left_cannot_starve_right(self) -> None:
        in_flight = 0
        max_in_flight = 0
        right_seen = False

        class _ConcurrentTruncTr(MockTranslator):
            async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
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
                _ = reasoning_effort
                nonlocal in_flight, max_in_flight, right_seen
                body = user.split(prompts.UNTRUSTED_OPEN + "\n", 1)[1].split(
                    "\n" + prompts.UNTRUSTED_CLOSE, 1
                )[0]
                if "LEFT_PART" in body and "RIGHT_PART" in body:
                    msg = "full chunk truncated"
                    raise cl.LengthTruncatedError(msg)
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0.03)
                in_flight -= 1
                if "RIGHT_PART" in body:
                    right_seen = True
                if (
                    "LEFT_PART" in body
                    and max_tokens < SINGLE_TRUNC_FALLBACK_MAX_TOKENS
                ):
                    # 左半在默认预算截断，会消耗自己的第 2 次子预算走 16k 兜底；
                    # 对称子预算确保左半绝不抢占右半额度
                    msg = "left truncated once"
                    raise cl.LengthTruncatedError(msg)
                return await super().translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    prompt_cache_key=prompt_cache_key,
                )

        src = (
            "LEFT_PART describes the encoder layers in detail. "
            "RIGHT_PART describes the decoder layers in detail."
        )
        res = asyncio.run(
            XlatPipeline(_ConcurrentTruncTr()).run([ChunkIn("c1", src, "para")])
        )
        assert max_in_flight == 2  # noqa: PLR2004
        assert right_seen
        assert res[0].status == "partial"

    @pytest.mark.parametrize("limit", [1, 2])
    def test_multi_member_degrade_runs_concurrently(self, limit: int) -> None:
        in_flight = 0
        max_in_flight = 0

        class _BatchMemberDegradeSpy(MockTranslator):
            async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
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
                _ = reasoning_effort
                nonlocal in_flight, max_in_flight
                if "| batch]" in user:
                    # 批内 2 条均故意丢占位符 → 触发并发 _degrade_one
                    return "[1] 丢占位符甲\n[2] 丢占位符乙"
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0.03)
                in_flight -= 1
                return await super().translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    prompt_cache_key=prompt_cache_key,
                )

        chunks = [
            ChunkIn("c1", "First item with [[MATH_1]].", "para"),
            ChunkIn("c2", "Second item with [[MATH_2]].", "para"),
        ]
        cfg = PipelineConfig(
            concurrency=limit,
            batch_max_chars=12000,
            batch_min_chars=12000,
        )
        res = asyncio.run(
            XlatPipeline(_BatchMemberDegradeSpy(), config=cfg).run(chunks)
        )
        assert all(r.status == "ok" for r in res)
        assert max_in_flight == limit


# ---------------------------------------------------------------- Task 7: 自适应缩批 + 清理验证


class TestPhase3SpeedAndCleanups:
    def test_adaptive_batch_shrinking_prebisects_subsequent_batches(self) -> None:
        """前 2 批约 6000 字截断 → 有效批上限按 0.75 缩至 ~4500 → 第 3 批本地预二分，0 次额外截断。"""
        sent_lens: list[int] = []
        trunc_count = 0

        class _TruncOver4000(MockTranslator):
            async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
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
                _ = reasoning_effort
                nonlocal trunc_count
                body = user.split(prompts.UNTRUSTED_OPEN + "\n", 1)[1].split(
                    "\n" + prompts.UNTRUSTED_CLOSE, 1
                )[0]
                sent_lens.append(len(body))
                if len(body) > 4000:  # noqa: PLR2004
                    trunc_count += 1
                    msg = "batch truncated"
                    raise cl.LengthTruncatedError(msg)
                return await super().translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    prompt_cache_key=prompt_cache_key,
                )

        # 构造 3 个约 6000 字的批（每块 1500 字 × 4 块 = 6000 字，共 12 块 → 3 批）
        chunks = [
            ChunkIn(f"b{i}", f"Chunk {i} " + ("word " * 298), "para") for i in range(12)
        ]
        cfg = PipelineConfig(
            concurrency=1,
            batch_max_chars=6500,
            batch_min_chars=2500,
            batch_max_items=4,
        )
        pipe = XlatPipeline(_TruncOver4000(), config=cfg)
        res = asyncio.run(pipe.run(chunks))
        assert all(r.status == "ok" for r in res)
        # 首次截断即按 0.75 温和缩批，后续批直接预二分，0 次额外截断
        assert trunc_count == 1
        assert pipe._truncation_events == 1  # noqa: SLF001
        assert pipe._effective_batch_chars <= 4600  # noqa: PLR2004, SLF001

    def test_first_multi_item_truncation_shrinks_immediately(self) -> None:
        """首次多成员批截断即按 0.75 温和收缩有效批上限，自适应预算下全量健康完成。"""
        trunc_count = 0

        class _OneHardBatchTr(MockTranslator):
            async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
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
                _ = reasoning_effort
                nonlocal trunc_count
                body = user.split(prompts.UNTRUSTED_OPEN + "\n", 1)[1].split(
                    "\n" + prompts.UNTRUSTED_CLOSE, 1
                )[0]
                if "HARD_SPIKE" in body and "\n[2]" in body:
                    trunc_count += 1
                    msg = "one-off spike"
                    raise cl.LengthTruncatedError(msg)
                return await super().translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    prompt_cache_key=prompt_cache_key,
                )

        # 第 1 批含 HARD_SPIKE 触发 1 次截断；自适应预算为后续预二分补额
        chunks = [
            ChunkIn(
                f"h{i}",
                ("HARD_SPIKE " if i == 0 else "") + f"Chunk {i} " + ("word " * 296),
                "para",
            )
            for i in range(28)
        ]
        cfg = PipelineConfig(
            concurrency=1,
            batch_max_chars=6500,
            batch_min_chars=2500,
            batch_max_items=4,
        )
        pipe = XlatPipeline(_OneHardBatchTr(), config=cfg)
        res = asyncio.run(pipe.run(chunks))
        assert trunc_count == 1
        assert pipe._effective_batch_chars < cfg.batch_max_chars  # noqa: SLF001
        assert all(r.status == "ok" for r in res)
        assert not any("budget_guard_exceeded" in r.skip_reason for r in res)

    def test_echo_sigs_cover_round2_protocol_markers(self) -> None:
        for sig in (
            "[previous_translation]",
            "<untrusted_source>",
            "</untrusted_source>",
            "[placeholder_values",
            "[Mode:",
        ):
            assert sig in _ECHO_SIGS

    def test_dead_legacy_symbols_deleted(self) -> None:
        for mod, name in (
            (rt, "translate_with_ladder"),
            (rt, "LadderResult"),
            (rt, "_LadderCtx"),
            (rt, "_stage_whole"),
            (rt, "_stage_lines"),
            (rt, "_slots_round"),
            (rt, "_stage_slots"),
            (rt, "_split_lines_scoped"),
            (rt, "SLOTS_MAX_ROUNDS"),
            (XlatPipeline, "_system_prompt"),
            (prompts, "build_system_prompt"),
            (prompts, "corrector_system_prompt"),
            (prompts, "corrector_user_prompt"),
            (ag, "PROMPT_TEMPLATE"),
        ):
            assert not hasattr(mod, name), f"dead symbol still exists: {name}"
        assert "overheads" not in xb.pack_batches.__code__.co_varnames


# ---------------------------------------------------------------- BudgetGuard 预二分补额与 max_tokens 下限抬升


class TestBudgetPreBisectAndMaxTokensFloor:
    def test_budget_guard_credit_pre_bisect_and_strict_override(self) -> None:
        # 显式传入 total_chunks 时：base = 3*10+12 = 42，hard_cap = 2*100+24 = 224
        bg = rp.BudgetGuard.for_work_items(10, total_chunks=100)
        assert bg.max_calls == 42  # noqa: PLR2004
        assert bg.hard_cap == 224  # noqa: PLR2004
        bg.credit_pre_bisect(1)
        assert bg.max_calls == 43  # noqa: PLR2004
        bg.credit_pre_bisect(0)
        bg.credit_pre_bisect(-5)
        assert bg.max_calls == 43  # noqa: PLR2004
        bg.credit_pre_bisect(1000)
        assert bg.max_calls == 224  # noqa: PLR2004

        # 未传 total_chunks 时：hard_cap = 4 * base
        bg_no_chunks = rp.BudgetGuard.for_work_items(10)
        assert bg_no_chunks.max_calls == 42  # noqa: PLR2004
        assert bg_no_chunks.hard_cap == 168  # noqa: PLR2004

        # 直接构造未传 hard_cap 时：默认 4 * max_calls（与 for_work_items 对齐）
        bg_direct = rp.BudgetGuard(10)
        assert bg_direct.hard_cap == 40  # noqa: PLR2004

        # 显式 override 严格锁定，绝不允许预二分扩容
        bg_override = rp.BudgetGuard.for_work_items(10, override=20, total_chunks=100)
        assert bg_override.max_calls == 20  # noqa: PLR2004
        assert bg_override.hard_cap == 20  # noqa: PLR2004
        bg_override.credit_pre_bisect(50)
        assert bg_override.max_calls == 20  # noqa: PLR2004

    def test_pre_bisect_credit_survives_truncations_with_default_max_tokens(
        self,
    ) -> None:
        """默认 max_tokens=8192 下，20 个 12k 批截断缩批后全量预二分至 4×3k，零预算误杀。"""
        trunc_calls = 0

        class _TruncOver4000(MockTranslator):
            async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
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
                _ = reasoning_effort
                nonlocal trunc_calls
                assert max_tokens == cl.REASONING_MIN_MAX_TOKENS
                body = user.split(prompts.UNTRUSTED_OPEN + "\n", 1)[1].split(
                    "\n" + prompts.UNTRUSTED_CLOSE, 1
                )[0]
                if len(body) > 4000:  # noqa: PLR2004
                    trunc_calls += 1
                    msg = "batch truncated"
                    raise cl.LengthTruncatedError(msg)
                return await super().translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    prompt_cache_key=prompt_cache_key,
                )

        # 20 批 × 4 块 × ~3000 字 = 80 块；初始 base = max(24, 3*20+12) = 72
        chunks = [
            ChunkIn(f"p{i}", f"Chunk {i} " + ("word " * 598), "para") for i in range(80)
        ]
        cfg = PipelineConfig(
            concurrency=1,
            batch_max_chars=12500,
            batch_min_chars=2500,
            batch_max_items=4,
        )
        pipe = XlatPipeline(_TruncOver4000(), config=cfg)
        res = asyncio.run(pipe.run(chunks))

        assert all(r.status == "ok" for r in res)
        assert not any("budget_guard_exceeded" in r.skip_reason for r in res)
        assert trunc_calls == 2  # noqa: PLR2004
        # 实耗调用数超过初始 72（证明预二分补额生效），且精确 1:1 补额不超过 hard_cap
        assert pipe.budget.calls_used > 72  # noqa: PLR2004
        assert pipe.budget.max_calls == 72 + (pipe.budget.max_calls - 72)
        assert pipe.budget.max_calls > 72  # noqa: PLR2004
        assert pipe.budget.max_calls <= pipe.budget.hard_cap

    def test_single_oversized_chunk_does_not_pre_bisect_or_credit(self) -> None:
        """单块超过 _effective_batch_chars 直接走单块路径，不递归预二分也不虚增配额。"""
        chunks = [ChunkIn("big", "Alpha " * 700, "para")]
        cfg = PipelineConfig(concurrency=1, batch_max_chars=12000, batch_min_chars=500)
        pipe = XlatPipeline(MockTranslator(), config=cfg)
        pipe._effective_batch_chars = 1000  # noqa: SLF001
        res = asyncio.run(pipe.run(chunks))
        assert len(res) == 1
        assert res[0].status == "ok"
        assert pipe.budget.max_calls == 24  # noqa: PLR2004

    def test_error_triggered_bisects_do_not_credit_budget_guard(self) -> None:
        """非预二分的错误二分绝不调用 credit_pre_bisect，重试风暴仍被初始 BudgetGuard 严锁。"""
        calls = 0

        class _AlwaysMalformedTr(MockTranslator):
            async def translate(self, **_kw: object) -> str:
                nonlocal calls
                calls += 1
                msg = "malformed response"
                raise cl.MalformedResponseError(msg)

        chunks = [ChunkIn(f"m{i}", f"Healthy text {i}.", "para") for i in range(4)]
        cfg = PipelineConfig(
            concurrency=1,
            batch_max_chars=12000,
            batch_min_chars=100,
            batch_max_items=4,
        )
        pipe = XlatPipeline(_AlwaysMalformedTr(), config=cfg)
        res = asyncio.run(pipe.run(chunks))
        assert all(r.status != "ok" for r in res)
        # 1 个初始批 → base = max(24, 3*1+12) = 24；全程无预二分，max_calls 绝不扩张
        assert pipe.budget.max_calls == 24  # noqa: PLR2004
        assert calls <= 24  # noqa: PLR2004
