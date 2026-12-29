"""扁平单类 ``XlatPipeline`` 编排器（取代原 5-Mixin 与假 ``TYPE_CHECKING`` 桩）。

职责闭环：
1. 物化唯一冻结 ``PaperPromptPrefix``（支持外部传入预构建 ``prefix`` 供
   ``logfix``/``retranslate``/``resid_sweep`` 0% 冷启动复用）；
2. 路由与直通网：续跑装载 + 纯占位符 / ``[[BIB_`` / 非词法块直通 + 超长块切分；
3. 批前缓存预热 + 篇内 ``seg_key`` 同文去重（只译一次、结果扇出回填全部重复块）；
4. 最短非空工作项单飞热身 → N worker 并发消费队列；
5. 批截断 / 批解析失败优先二分拆批（``K/2 + K/2``，不雪崩为 K 路单翻），
   单块校验失败转 ``repair.translate_or_repair_chunk``（≤4 次/块 + ``BudgetGuard``）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, NamedTuple, cast

from texlate.core.models import ChunkIn
from texlate.core.sent_split import normalize_sent_groups
from texlate.xlat import hymt, placeholders, prompts
from texlate.xlat._errors import HTTP_UNAUTHORIZED, is_transient_provider_error
from texlate.xlat.authgate import AuthGate, AuthTrippedError, _kind_of
from texlate.xlat.batch import (
    encode_batch_members,
    pack_batches,
    parse_batch_response,
    split_long_chunk,
)
from texlate.xlat.client import (
    CURRENT_USAGE_STAGE,
    ChatError,
    ContentFilterError,
    EmptyContentError,
    LengthTruncatedError,
    MalformedResponseError,
    usage_stage,
)
from texlate.xlat.pipeline.ledger import (
    _FatalLedger,
    ledger_call,
    ledger_veto,
    make_passthrough_result,
    make_skip_result,
)
from texlate.xlat.pipeline.repair import BudgetGuard, translate_or_repair_chunk
from texlate.xlat.pipeline.translator import call_translator
from texlate.xlat.pipeline.types import (
    ChunkResult,
    PipelineConfig,
)
from texlate.xlat.retry import (
    assess_answer,
    bare_token_audit,
    clean_generated_spaces,
    no_contract_retry,
)
from texlate.xlat.sent_groups import (
    annotate_source_sentences,
    parse_sentence_groups,
    sent_groups_enabled,
    strip_sentence_markers,
)
from texlate.xlat.state import StateStore, segment_key
from texlate.xlat.validate.main import pair_feedback
from texlate.xlat.validate.veto import apply_veto, has_veto

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline.translator import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

log = logging.getLogger(__name__)

#: ``WorkItem.payload`` 的 kind↔形态 union
WorkPayload = ChunkIn | tuple[int, list[ChunkIn]] | tuple[ChunkIn, list[ChunkIn]]
#: 批截断后自适应缩批系数（首次截断即温和缩至触发截断批字符数的 75%）
_ADAPTIVE_SHRINK_RATIO = 0.75
#: 触发自适应缩批所需的最小多成员截断事件数（首次截断即缩批避免连续撞截断）
_ADAPTIVE_SHRINK_MIN_EVENTS = 1


class WorkItem(NamedTuple):
    """工作单元 tagged union：``batch`` / ``split`` / ``single``。"""

    kind: str  # "batch" | "split" | "single"
    payload: WorkPayload

    @property
    def seq(self) -> int:
        """``batch`` 批序号。"""
        return cast("tuple[int, list[ChunkIn]]", self.payload)[0]

    @property
    def members(self) -> list[ChunkIn]:
        """``batch`` 成员列表。"""
        return list(cast("tuple[int, list[ChunkIn]]", self.payload)[1])

    @property
    def parent(self) -> ChunkIn:
        """``split`` 父块（记账 id 属主）。"""
        return cast("tuple[ChunkIn, list[ChunkIn]]", self.payload)[0]

    @property
    def pieces(self) -> list[ChunkIn]:
        """``split`` 片段序列。"""
        return list(cast("tuple[ChunkIn, list[ChunkIn]]", self.payload)[1])

    @property
    def chunk(self) -> ChunkIn:
        """``single`` 载荷块。"""
        return cast("ChunkIn", self.payload)

    def affected(self) -> list[ChunkIn]:
        """本单元覆盖的 ChunkIn（auth 闸/worker crash 兜底记账用）。"""
        if self.kind == "batch":
            return self.members
        if self.kind == "split":
            return [self.parent]
        return [self.chunk]

    def char_weight(self) -> int:
        """本单元总源文本字符数（最短非空项热身选择用）。"""
        return sum(len(c.content) for c in self.affected())


def _is_non_lexical(text: str) -> bool:
    """L2 非词法兜底网：剥除所有 ``[[TYPE_n]]`` 后无任何字母/汉字字符则直通原文。"""
    stripped = placeholders.ANY_PH_RX.sub("", text)
    return not any(ch.isalpha() for ch in stripped)


def _clone_for_duplicate(dup: ChunkIn, rep: ChunkResult) -> ChunkResult:
    """将代表块的翻译结果扇出克隆给篇内同文重复块。"""
    cloned = ChunkResult(
        chunk_id=dup.chunk_id,
        source=dup.content,
        translation=rep.translation,
        kind=dup.kind,
        status=rep.status,
        batched=rep.batched,
        batch_id=rep.batch_id,
        skip_reason=rep.skip_reason,
        attempts=0,
        warnings=[*rep.warnings],
        error_kind=rep.error_kind,
        sent_groups=normalize_sent_groups(rep.sent_groups),
    )
    cloned._veto_checked = rep._veto_checked  # noqa: SLF001
    cloned._auth_recorded = True  # noqa: SLF001
    return cloned


class XlatPipeline:
    """扁平异步翻译编排器：物化冻结前缀 → 批前缓存/去重 → 最短热身 → 二分批译 → 有界修复。"""

    def __init__(  # noqa: PLR0913 -- 依赖注入面全集
        self,
        translator: Translator,
        *,
        config: PipelineConfig | None = None,
        glossary: Glossary | None = None,
        state: StateStore | None = None,
        validator: Callable[[str, str], str] | None = None,
        cache: dict[str, str] | None = None,
        on_result: Callable[[ChunkResult], None] | None = None,
        prefix: PaperPromptPrefix | None = None,
        reconcile_fn: Callable[[ChunkIn, str], str] | None = None,
    ) -> None:
        """组装编排器；可传入预构建 ``prefix`` 与可选 ``reconcile_fn``（用于 EPUB marker 调和前置）。"""
        self.translator = translator
        self._hymt = hymt.is_hymt(getattr(translator, "model", "") or "")
        self.cfg = config or PipelineConfig()
        self._slots = asyncio.Semaphore(self.cfg.concurrency)
        if config is None:
            auto_fn = getattr(translator, "auto_glossary_fn", None)
            if auto_fn is not None:
                self.cfg.auto_glossary_fn = cast(
                    "Callable[[list[str]], Awaitable[dict[str, str]]]", auto_fn
                )
        self.glossary = glossary
        self.state = state
        self.validator = validator or (lambda s, z: placeholders.diff(s, z).describe())
        self.cache = cache
        self.on_result = on_result
        self.reconcile_fn = reconcile_fn
        self.auth_gate = AuthGate(self.cfg.auth_fail_threshold)
        #: 是否由外部显式注入冻结前缀（True 时 ``run()`` 直接复用，False 时每次 ``run()`` 按文档物化）
        self._pinned_prefix = prefix is not None
        #: 冻结的论文级前缀（``run()`` 物化或外部注入；全阶段复用）
        self.prefix: PaperPromptPrefix | None = prefix
        #: 任务级自适应调用预算闸（``run()`` 按初始工作单元数重设）
        self.budget: BudgetGuard = BudgetGuard.for_work_items(
            0, override=self.cfg.max_calls
        )
        #: 运行时自适应批字符上限（遇截断后自动收缩，避免后续同规模批重复撞截断）
        self._effective_batch_chars: int = self.cfg.batch_max_chars
        #: 多成员批截断事件计数（≥2 次才缩批，避免单次异常硬块拖垮后续健康批）
        self._truncation_events: int = 0
        self._dedup_followers: dict[str, list[ChunkIn]] = {}

    # ------------------------------------------------------------ 前缀物化与缓存

    @property
    def use_sent_groups(self) -> bool:
        """当前翻译管线是否启用译期句级标记。"""
        return sent_groups_enabled(
            translation_only=self._hymt, prompt_domain=self.cfg.prompt_domain
        )

    @property
    def doc_glossary(self) -> dict[str, str]:
        """当前文档物化后的术语表只读视图。"""
        return dict(self.prefix.doc_glossary) if self.prefix else {}

    def _ensure_prefix(self) -> PaperPromptPrefix:
        if self.prefix is None:
            return self._materialize([])
        return self.prefix

    async def _auto_glossary(self, chunks: list[ChunkIn]) -> dict[str, str]:
        """``auto_glossary_fn`` 抽取层——优先将摘要与节标题置前供单批 12k 抽取，失败降级 ``{}``。"""
        fn = self.cfg.auto_glossary_fn
        if fn is None:
            return {}
        abstracts = [c.content for c in chunks if c.kind == "abstract"]
        titles = [c.content for c in chunks if c.kind == "section_title"]
        others = [
            c.content for c in chunks if c.kind not in ("abstract", "section_title")
        ]
        ordered = abstracts + titles + others
        try:
            terms = await fn(ordered)
        except Exception as e:  # noqa: BLE001 -- 增强件失败只告警不致死
            log.warning("auto-glossary extraction failed → 无 auto 层续跑: %s", e)
            return {}
        return terms or {}

    def _materialize(
        self, chunks: list[ChunkIn], auto_terms: dict[str, str] | None = None
    ) -> PaperPromptPrefix:
        """文档级物化并冻结 ``PaperPromptPrefix``——全篇跑批期间 system 逐字节恒定。"""
        if self._hymt:
            self.prefix = prompts.PaperPromptPrefix(
                system="",
                cache_key="",
                src_lang=self.cfg.src_lang,
                tgt_lang=self.cfg.tgt_lang,
                doc_glossary={},
                paper_ctx="",
                prompt_domain=self.cfg.prompt_domain,
            )
            return self.prefix
        self.prefix = prompts.document_prefix(
            ((c.kind, c.content) for c in chunks),
            src_lang=self.cfg.src_lang,
            tgt_lang=self.cfg.tgt_lang,
            glossary=self.glossary,
            auto_terms=auto_terms,
            prompt_domain=self.cfg.prompt_domain,
            context_guidance=self.cfg.context_guidance,
        )
        return self.prefix

    def seg_key(self, c: ChunkIn) -> str:
        """同名标记在不同文件可对应不同原值，去重和缓存必须核对当前块的绑定。"""
        fragments = c.ph_fragments or {}
        bindings = [
            (tok, fragments.get(tok)) for tok in placeholders.find_all(c.content)
        ]
        return segment_key(
            c.content,
            c.kind,
            invalidation_tags=(
                getattr(self.translator, "model", ""),
                self.cfg.tgt_lang,
                self.cfg.prompt_domain,
            )
            if self._hymt
            else (),
            masked_snapshot=repr((self.cfg.context_guidance, bindings)),
        )

    def _cache_store(self, c: ChunkIn, zh: str, *, veto_checked: bool = False) -> None:
        """写入段级缓存；过不了否决网的译文拒写防毒化。"""
        if self.cache is None or (not veto_checked and has_veto(c.content, zh)):
            return
        self.cache[self.seg_key(c)] = zh

    def _cache_hit(self, c: ChunkIn, batch_id: str = "") -> ChunkResult | None:
        """查询段级缓存；命中旧毒条目则清除并回 ``None`` 自愈。"""
        if self.cache is None:
            return None
        key = self.seg_key(c)
        if key not in self.cache:
            return None
        zh = clean_generated_spaces(c.content, self.cache[key])
        if has_veto(c.content, zh):
            del self.cache[key]
            log.warning("evicted poisoned cache entry for %s", c.chunk_id)
            return None
        return ChunkResult(
            chunk_id=c.chunk_id,
            source=c.content,
            translation=zh,
            kind=c.kind,
            status="ok",
            batch_id=batch_id,
        )

    def _repair_fn(
        self, c: ChunkIn
    ) -> Callable[[str, str], tuple[str, list[str]]] | None:
        """占位符抄回修复闭包：缺失占位符的原文片段唯一命中时换回 token。"""
        frags = c.ph_fragments
        if not frags:
            return None
        frags_map = frags

        def _repair(src_text: str, zh: str) -> tuple[str, list[str]]:
            todo = {
                ph: frags_map[ph]
                for ph in placeholders.diff(src_text, zh).missing
                if ph in frags_map
            }
            return placeholders.recover_copied_tokens(zh, todo)

        return _repair

    # ------------------------------------------------------------ 账本收口

    @staticmethod
    def _skip(
        c: ChunkIn, reason: str, batch_id: str = "", *, kind: str = ""
    ) -> ChunkResult:
        return make_skip_result(c, reason, batch_id, kind=kind)

    @staticmethod
    def _passthrough_result(
        c: ChunkIn, *, warnings: list[str] | None = None
    ) -> ChunkResult:
        return make_passthrough_result(c, warnings=warnings)

    def _emit(self, r: ChunkResult) -> None:
        if self.state is not None:
            self.state.record(
                r.to_record(),
                error=({"error": r.skip_reason} if r.fell_back else None),
            )
        if self.on_result is not None:
            self.on_result(r)

    def _ledger_outcome(self, fatal: _FatalLedger, r: ChunkResult) -> None:
        if not r._veto_checked:  # noqa: SLF001
            ledger_veto(fatal, r)
        if not r._auth_recorded:  # noqa: SLF001
            r._auth_recorded = True  # noqa: SLF001
            ledger_call(fatal, r, "auth_gate.record", self.auth_gate.record)
        ledger_call(fatal, r, "emit", self._emit)

    def _collect(
        self,
        results: list[ChunkResult],
        done_map: dict[str, ChunkResult],
        fatal: _FatalLedger,
    ) -> None:
        """结果入账、扇出篇内重复块并落盘。"""
        for r in results:
            done_map[r.chunk_id] = r
            self._ledger_outcome(fatal, r)
            followers = self._dedup_followers.pop(r.chunk_id, None)
            if followers:
                for dup in followers:
                    dup_res = _clone_for_duplicate(dup, r)
                    done_map[dup.chunk_id] = dup_res
                    self._ledger_outcome(fatal, dup_res)

    # ------------------------------------------------------------ 批量与二分路径

    async def _one_batch(
        self, members: list[ChunkIn], batch_id: str
    ) -> list[ChunkResult]:
        """一批：缓存短路 → 实发子集走 ``[n]`` 批协议（截断/解析失败优先二分）。"""
        out: dict[int, ChunkResult] = {}
        send: list[tuple[int, ChunkIn]] = []
        for i, c in enumerate(members):
            if hit := self._cache_hit(c, batch_id):
                out[i] = hit
            else:
                send.append((i, c))
        if send:
            out.update(await self._batch_exec(send, batch_id))
        return [out[i] for i in range(len(members))]

    async def _bisect_batch(
        self, send: list[tuple[int, ChunkIn]], batch_id: str
    ) -> dict[int, ChunkResult]:
        """将失败批二分拆为 ``K/2 + K/2`` 并在热前缀上并发执行。"""
        mid = len(send) // 2
        left_res, right_res = await asyncio.gather(
            self._batch_exec(send[:mid], f"{batch_id}a"),
            self._batch_exec(send[mid:], f"{batch_id}b"),
        )
        return left_res | right_res

    def _on_batch_truncated(self, batch_id: str, batch_chars: int) -> None:
        """记录多成员批截断事件；第 2 次起按 0.75 温和缩批。"""
        self._truncation_events += 1
        if self._truncation_events < _ADAPTIVE_SHRINK_MIN_EVENTS:
            return
        floor = max(self.cfg.batch_min_chars, self.cfg.batch_max_chars // 4)
        shrunk = max(floor, int(batch_chars * _ADAPTIVE_SHRINK_RATIO))
        if shrunk < self._effective_batch_chars:
            log.info(
                "batch %s (%d chars) truncated (event #%d) → adaptive batch cap %d → %d",
                batch_id,
                batch_chars,
                self._truncation_events,
                self._effective_batch_chars,
                shrunk,
            )
            self._effective_batch_chars = shrunk

    async def _batch_exec(  # noqa: C901, PLR0911, PLR0912, PLR0915 -- 批执行 + 自适应预二分 + 截断/解析失败二分 + 并发成员修复
        self, send: list[tuple[int, ChunkIn]], batch_id: str
    ) -> dict[int, ChunkResult]:
        """实发子集的批量往返：超自适应上限先本地预二分，截断或解析失败二分，多成员修复并发。"""
        if len(send) == 1:
            i, c = send[0]
            return {i: await self._degrade_one(c, batch_id)}

        batch_chars = sum(len(c.content) for _i, c in send)
        if batch_chars > self._effective_batch_chars:
            if self.budget.exhausted and self.budget.max_calls >= self.budget.hard_cap:
                log.warning(
                    "batch %s budget_guard_exceeded (%d/%d) → fallback_orig",
                    batch_id,
                    self.budget.calls_used,
                    self.budget.max_calls,
                )
                return {
                    i: self._skip(
                        c,
                        "budget_guard_exceeded: fallback to original",
                        batch_id,
                        kind="validate",
                    )
                    for i, c in send
                }
            log.debug(
                "batch %s (%d chars > effective %d) → pre-bisect before LLM call",
                batch_id,
                batch_chars,
                self._effective_batch_chars,
            )
            self.budget.credit_pre_bisect(1)
            return await self._bisect_batch(send, batch_id)

        if not self.budget.try_consume():
            log.warning(
                "batch %s budget_guard_exceeded (%d/%d) → fallback_orig",
                batch_id,
                self.budget.calls_used,
                self.budget.max_calls,
            )
            return {
                i: self._skip(
                    c,
                    "budget_guard_exceeded: fallback to original",
                    batch_id,
                    kind="validate",
                )
                for i, c in send
            }

        prefix = self._ensure_prefix()
        members = [c for _i, c in send]
        use_sent_groups = self.use_sent_groups
        annotated = [
            annotate_source_sentences(c.content, c.kind)
            if use_sent_groups
            else (c.content, [])
            for c in members
        ]
        payload, enc_members = encode_batch_members([text for text, _sp in annotated])
        user = self.cfg.source_message(members, payload)

        raw: str | None = None
        should_bisect = False
        degrade_singles = False
        try:
            # 父批拆分前释放许可，子批、单译和修复共同遵守任务并发。
            async with self._slots:
                with usage_stage("translate"), no_contract_retry():
                    raw = await call_translator(
                        self.translator,
                        system=prefix.system,
                        user=user,
                        temperature=self.cfg.temperature,
                        max_tokens=self.cfg.max_tokens,
                        prompt_cache_key=prefix.cache_key,
                    )
        except LengthTruncatedError:
            self._on_batch_truncated(batch_id, batch_chars)
            should_bisect = True
        except (
            EmptyContentError,
            ContentFilterError,
            MalformedResponseError,
        ) as e:
            log.debug(
                "batch %s (%d items) hit %s → bisect",
                batch_id,
                len(send),
                type(e).__name__,
            )
            should_bisect = True
        except (ChatError, TimeoutError) as e:
            if is_transient_provider_error(e):
                # 瞬时 provider/传输错误（超时/429/5xx/断流）：复用单块路径重试，不整批直弃
                log.warning(
                    "batch %s (%d items) hit transient %s → degrade to singles",
                    batch_id,
                    len(send),
                    type(e).__name__,
                )
                degrade_singles = True
            else:
                return {
                    i: self._skip(c, str(e), batch_id, kind=_kind_of(e))
                    for i, c in send
                }
        except Exception as e:  # noqa: BLE001 -- 非协议级崩溃亦不盲目二分，整批安全回退
            log.debug("batch %s crashed (%s) → skip", batch_id, e)
            return {
                i: self._skip(c, f"batch crash: {e}", batch_id, kind=_kind_of(e))
                for i, c in send
            }

        if should_bisect:
            return await self._bisect_batch(send, batch_id)
        if degrade_singles:
            # 批级瞬时 provider 失败拆单恢复：在 hard_cap 内补足单块基线配额，避免 32 块批打穿整篇预算
            self.budget.credit_pre_bisect(len(send))
            return await self._degrade_batch([(i, c, None) for i, c in send], batch_id)

        parts = parse_batch_response(raw, len(members)) if raw is not None else None
        if parts is None:
            log.debug("batch %s (%d items) parse failed → bisect", batch_id, len(send))
            return await self._bisect_batch(send, batch_id)

        out: dict[int, ChunkResult] = {}
        degrade_tasks: list[tuple[int, ChunkIn, tuple[str, str] | None]] = []
        for k, ((i, c), part) in enumerate(zip(send, parts, strict=True)):
            decoded = placeholders.decode_newlines(part)
            sent_groups: list[list[int]] | None = None
            if use_sent_groups:
                clean_zh, sent_groups = parse_sentence_groups(
                    c.content, decoded, annotated[k][1]
                )
            else:
                clean_zh = decoded
            zh, err, warnings = assess_answer(
                c.content,
                clean_zh,
                audit_err=bare_token_audit(enc_members[k], part),
                repair_fn=self._repair_fn(c),
                validate_fn=self.validator,
            )
            if err:
                # 批成功但该成员校验败 → 收集后并发进 KV 温热有界修复（附草稿与错误）
                degrade_tasks.append((i, c, (zh, err)))
                continue
            veto_checked = self.validator is pair_feedback and zh == clean_zh
            if zh != clean_zh:
                sent_groups = None
            if self.reconcile_fn is not None:
                reconciled = self.reconcile_fn(c, zh)
                if reconciled != zh:
                    sent_groups = None
                    veto_checked = False
                zh = reconciled
            self._cache_store(c, zh, veto_checked=veto_checked)
            res = ChunkResult(
                chunk_id=c.chunk_id,
                source=c.content,
                translation=zh,
                kind=c.kind,
                status="ok",
                batched=True,
                batch_id=batch_id,
                attempts=1,
                warnings=warnings,
                sent_groups=sent_groups,
            )
            res._veto_checked = veto_checked  # noqa: SLF001
            out[i] = res
        if degrade_tasks:
            out.update(await self._degrade_batch(degrade_tasks, batch_id))
        return out

    # ------------------------------------------------------------ 单块与回灌重译

    async def _one_chunk(
        self,
        c: ChunkIn,
        *,
        batch_id: str = "",
        initial_failure: tuple[str, str] | None = None,
        use_cache: bool = True,
    ) -> ChunkResult:
        """单块入口：缓存命中短路 → KV 温热有界翻译/修复。"""
        if (
            use_cache
            and initial_failure is None
            and (hit := self._cache_hit(c, batch_id))
        ):
            return hit
        res = await translate_or_repair_chunk(
            c,
            translator=self.translator,
            slots=self._slots,
            prefix=self._ensure_prefix(),
            cfg=self.cfg,
            validator=self.validator,
            repair_fn=self._repair_fn(c),
            budget=self.budget,
            batch_id=batch_id,
            initial_failure=initial_failure,
        )
        if res.status in ("ok", "partial"):
            if self.reconcile_fn is not None:
                reconciled = self.reconcile_fn(c, res.translation)
                if reconciled != res.translation:
                    res.sent_groups = None
                    res._veto_checked = False  # noqa: SLF001
                res.translation = reconciled
            if use_cache:
                self._cache_store(
                    c,
                    res.translation,
                    veto_checked=res._veto_checked,  # noqa: SLF001
                )
        return res

    async def _degrade_one(
        self,
        c: ChunkIn,
        batch_id: str,
        *,
        initial_failure: tuple[str, str] | None = None,
    ) -> ChunkResult:
        """批量退路：单块走 KV 温热有界修复；传输/认证异常归 ``skipped``。"""
        if self.auth_gate.tripped:
            return self._skip(c, "auth gate tripped", batch_id, kind="auth")
        try:
            return await self._one_chunk(
                c, batch_id=batch_id, initial_failure=initial_failure
            )
        except ChatError as e:
            res = self._skip(c, f"degraded single: {e}", batch_id, kind=_kind_of(e))
            if res.error_kind == "auth":
                self.auth_gate.record(res)
                res._auth_recorded = True  # noqa: SLF001
            return res
        except Exception as e:  # noqa: BLE001 -- 单块异常不拖全批
            return self._skip(c, f"degraded single crash: {e}", batch_id, kind="crash")

    async def _degrade_batch(
        self,
        tasks: list[tuple[int, ChunkIn, tuple[str, str] | None]],
        batch_id: str,
    ) -> dict[int, ChunkResult]:
        """并发将批成员降级至既有单块路径 ``_degrade_one``。"""
        degraded = await asyncio.gather(
            *(
                self._degrade_one(c, batch_id, initial_failure=init)
                for _i, c, init in tasks
            )
        )
        return {i: res for (i, _c, _init), res in zip(tasks, degraded, strict=True)}

    async def retranslate_chunk(
        self, c: ChunkIn, compile_feedback: str
    ) -> ChunkResult | None:
        """重译候选不写段缓存。通用模型复用冻结前缀并读取编译反馈。"""
        if self._hymt:
            # 重新请求原段，不把日志当原文翻译，也不读写正常的段缓存。
            try:
                result = await self._one_chunk(c, use_cache=False)
            except ChatError:
                return None
            apply_veto(result)
            return result
        prefix = self._ensure_prefix()
        directive = prompts.mode_directive(
            c.kind,
            "logfix",
            src_lang=self.cfg.src_lang,
            tgt_lang=self.cfg.tgt_lang,
            prompt_domain=self.cfg.prompt_domain,
        )
        ctx_parts: list[str] = []
        val_ctx = prompts.render_value_context(c.ph_fragments or {}).strip()
        if val_ctx:
            ctx_parts.append(val_ctx)
        ctx_parts.append(f"[compile_error]\n{compile_feedback}")
        user = prompts.compose_user_message(
            f"{c.kind} | logfix",
            directive,
            c.content,
            context="\n\n".join(ctx_parts),
        )
        stage = (
            "logfix"
            if CURRENT_USAGE_STAGE.get() == "translate"
            else CURRENT_USAGE_STAGE.get()
        )
        try:
            with usage_stage(stage):
                raw = await call_translator(
                    self.translator,
                    system=prefix.system,
                    user=user,
                    temperature=self.cfg.temperature,
                    max_tokens=self.cfg.max_tokens,
                    prompt_cache_key=prefix.cache_key,
                )
        except Exception as e:  # noqa: BLE001 -- 传输崩=保留原译，不算一次有效修复
            log.debug("retranslate %s transport failed: %s", c.chunk_id, e)
            return None
        decoded_re = placeholders.decode_newlines(raw)
        if self.use_sent_groups:
            decoded_re = strip_sentence_markers(decoded_re, src=c.content)
        zh, err, warnings = assess_answer(
            c.content,
            decoded_re,
            audit_err=bare_token_audit(c.content, raw),
            repair_fn=self._repair_fn(c),
            validate_fn=self.validator,
        )
        if err:
            return ChunkResult(
                chunk_id=c.chunk_id,
                source=c.content,
                translation=c.content,
                kind=c.kind,
                status="fault",
                attempts=1,
                warnings=[*warnings, f"retranslate still invalid: {err}"],
                error_kind="validate",
            )
        if self.reconcile_fn is not None:
            zh = self.reconcile_fn(c, zh)
        # 带反馈的候选只交给调用方验收，不写入普通译文缓存。
        r = ChunkResult(
            chunk_id=c.chunk_id,
            source=c.content,
            translation=zh,
            kind=c.kind,
            status="ok",
            attempts=1,
            warnings=warnings,
        )
        apply_veto(r)
        return r

    # ------------------------------------------------------------ 队列编排与主入口

    async def _process(self, item: WorkItem) -> list[ChunkResult]:
        """统一工作单元执行（热身与 worker 共用）。"""
        if item.kind == "batch":
            bid, members = f"batch_{item.seq:04d}", item.members
            try:
                return await self._one_batch(members, bid)
            except Exception as e:  # noqa: BLE001 -- worker 绝不让一批炸全队
                return [
                    self._skip(c, f"batch crash: {e}", bid, kind=_kind_of(e))
                    for c in members
                ]
        if item.kind == "split":
            return await self._process_split(item)
        c = item.chunk
        try:
            return [await self._one_chunk(c)]
        except Exception as e:  # noqa: BLE001 -- 同上
            return [self._skip(c, f"chunk crash: {e}", kind=_kind_of(e))]

    async def _process_split(self, item: WorkItem) -> list[ChunkResult]:
        """按子块翻译，在原块边界合并状态与译文。"""
        parent, pieces = item.parent, item.pieces
        translations: list[str] = []
        warnings: list[str] = []
        kinds: list[str] = []
        attempts = 0
        status = "ok"
        for piece in pieces:
            try:
                r = await self._one_chunk(piece)
            except Exception as e:  # noqa: BLE001 -- 片段崩不拖全块
                r = self._skip(piece, f"split piece crash: {e}", kind=_kind_of(e))
            translations.append(r.translation)
            warnings += r.warnings
            kinds.append(r.error_kind)
            attempts += r.attempts
            if r.status in ("fault", "skipped"):
                status = "fault"
            elif r.status == "partial" and status == "ok":
                status = "partial"
        merged = " ".join(translations)
        if status == "fault":
            warnings.append(f"best-effort zh (unspliced): {merged[:200]}")
        elif (
            status == "ok"
            and self.cache is not None
            and not self.validator(parent.content, merged)
        ):
            # 服务端只预热父块键。合并成功后保存整段，复跑无需再抽词和逐片请求。
            self._cache_store(parent, merged)
        return [
            ChunkResult(
                chunk_id=parent.chunk_id,
                source=parent.content,
                translation=parent.content if status == "fault" else merged,
                kind=parent.kind,
                status=status,
                skip_reason="split piece(s) failed" if status == "fault" else "",
                attempts=attempts,
                warnings=warnings,
                error_kind=(
                    "auth" if "auth" in kinds else next((k for k in kinds if k), "")
                ),
            )
        ]

    def _load_resumed(
        self, fatal: _FatalLedger
    ) -> tuple[set[str], dict[str, ChunkResult]]:
        """续跑装载：仅 ok/partial 视为已完成，skipped/fault 自动重译自愈。"""
        if self.state is None:
            return set(), {}
        completed, recs = self.state.load()
        done_map: dict[str, ChunkResult] = {}
        for cid, rec in recs.items():
            res = ChunkResult.from_record(rec)
            res.translation = clean_generated_spaces(res.source, res.translation)
            ledger_veto(fatal, res)
            done_map[cid] = res
        completed = {
            cid
            for cid in completed
            if cid in done_map and done_map[cid].status in ("ok", "partial")
        }
        return completed, done_map

    def _route_chunks(
        self,
        chunks: list[ChunkIn],
        completed: set[str],
        done_map: dict[str, ChunkResult],
        fatal: _FatalLedger,
    ) -> tuple[list[ChunkIn], list[WorkItem]]:
        """路由输入块：续跑命中 / 纯占位符 / 文献域 / 非词法直通 / 超长切分。"""
        pending: list[ChunkIn] = []
        split_items: list[WorkItem] = []
        for c in chunks:
            cid = c.chunk_id
            prev = done_map.get(cid)
            if cid in completed and prev is not None:
                if prev.source == c.content and prev.kind == c.kind:
                    continue
                log.warning(
                    "chunk %s source or kind drifted → re-translate",
                    cid,
                )
                del done_map[cid]
            if placeholders.is_placeholder_only(c.content.strip()):
                r = self._passthrough_result(c)
                done_map[cid] = r
                self._ledger_outcome(fatal, r)
                continue
            if "[[BIB_" in c.content:
                r = self._passthrough_result(c, warnings=["bib_passthrough"])
                done_map[cid] = r
                self._ledger_outcome(fatal, r)
                continue
            if _is_non_lexical(c.content):
                r = self._passthrough_result(c, warnings=["non_lexical_passthrough"])
                done_map[cid] = r
                self._ledger_outcome(fatal, r)
                continue
            pieces = split_long_chunk(c.content, max_chars=self.cfg.hard_limit)
            if len(pieces) > 1:
                subs = [
                    ChunkIn(f"{cid}~{i}", p, c.kind, ph_fragments=c.ph_fragments)
                    for i, p in enumerate(pieces)
                ]
                split_items.append(WorkItem("split", (c, subs)))
            else:
                pending.append(c)
        return pending, split_items

    def _prewarm_and_dedup(
        self,
        pending: list[ChunkIn],
        split_items: list[WorkItem],
        done_map: dict[str, ChunkResult],
        fatal: _FatalLedger,
    ) -> tuple[list[ChunkIn], list[WorkItem]]:
        """批前缓存预热 + 篇内 ``seg_key`` 同文去重（记录扇出映射）。"""
        self._dedup_followers.clear()
        seen_rep: dict[str, str] = {}

        def needs_work(c: ChunkIn) -> bool:
            if hit := self._cache_hit(c):
                done_map[c.chunk_id] = hit
                self._ledger_outcome(fatal, hit)
                return False
            key = self.seg_key(c)
            if key in seen_rep:
                self._dedup_followers.setdefault(seen_rep[key], []).append(c)
                return False
            seen_rep[key] = c.chunk_id
            return True

        return [c for c in pending if needs_work(c)], [
            item for item in split_items if needs_work(item.parent)
        ]

    def _build_work_items(
        self,
        pending: list[ChunkIn],
        split_items: list[WorkItem],
    ) -> list[WorkItem]:
        """按 kind 分组全量装箱，单成员组走 ``single`` 路径。"""
        if self._hymt:
            return [WorkItem("single", c) for c in pending] + split_items
        by_kind: dict[str, list[ChunkIn]] = {}
        for c in pending:
            by_kind.setdefault(c.kind, []).append(c)
        work_items: list[WorkItem] = []
        seq = 0
        for kind, grp_chunks in by_kind.items():
            contents = [c.content for c in grp_chunks]
            # 仅正文段落按并发度切多批；小体量 kind（标题/图注/摘要等）紧装箱防碎片化
            eff_workers = self.cfg.concurrency if kind == "para" else 1
            for grp in pack_batches(
                contents,
                max_chars=self.cfg.batch_max_chars,
                max_items=self.cfg.batch_max_items,
                min_chars=self.cfg.batch_min_chars,
                workers=eff_workers,
            ):
                if len(grp) == 1:
                    work_items.append(WorkItem("single", grp_chunks[grp[0]]))
                else:
                    work_items.append(
                        WorkItem("batch", (seq, [grp_chunks[j] for j in grp]))
                    )
                    seq += 1
        return work_items + split_items

    @staticmethod
    def _pick_warmup_index(items: list[WorkItem]) -> int:
        """选最短非空工作项作单飞热身（1–3s 热透 KV 前缀后立刻满并发）。"""
        best_idx = 0
        best_weight: int | None = None
        for idx, it in enumerate(items):
            w = it.char_weight()
            if w <= 0:
                continue
            if best_weight is None or w < best_weight:
                best_weight = w
                best_idx = idx
        return best_idx

    async def _worker(
        self,
        queue: asyncio.Queue[WorkItem | None],
        done_map: dict[str, ChunkResult],
        fatal: _FatalLedger,
    ) -> None:
        """消费循环：哨兵退出；item 级 crash 兜底成 skipped，致命异常记入 ``fatal``。"""
        while True:
            item = await queue.get()
            try:
                if item is None:
                    return
                if fatal:
                    continue
                if self.auth_gate.tripped:
                    results = [
                        self._skip(c, "auth circuit open", kind="auth")
                        for c in item.affected()
                    ]
                else:
                    try:
                        results = await self._process(item)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        log.exception("worker item crashed")
                        results = [
                            self._skip(c, f"worker crash: {e}", kind=_kind_of(e))
                            for c in item.affected()
                        ]
                    except BaseException as e:
                        log.exception("worker item crashed fatally")
                        fatal.append(e)
                        results = [
                            self._skip(c, f"worker crash: {e}", kind=_kind_of(e))
                            for c in item.affected()
                        ]
                self._collect(results, done_map, fatal)
            finally:
                queue.task_done()

    async def _drain(
        self,
        work_items: Sequence[WorkItem | tuple[str, WorkPayload]],
        done_map: dict[str, ChunkResult],
    ) -> None:
        """最短非空项单飞暖前缀缓存 → N worker 并发消费其余队列。"""
        if not work_items:
            return
        items = [it if isinstance(it, WorkItem) else WorkItem(*it) for it in work_items]
        # 确保直接调用 _drain 的单测同样持有足额 BudgetGuard（含 hard_cap）
        total_chunks = sum(
            len(it.pieces) if it.kind == "split" else len(it.affected()) for it in items
        )
        if self.budget.max_calls < len(items) or (
            self.cfg.max_calls is None
            and self.budget.calls_used == 0
            and self.budget.hard_cap < 2 * total_chunks + 24
        ):
            self.budget = BudgetGuard.for_work_items(
                len(items), override=self.cfg.max_calls, total_chunks=total_chunks
            )

        warmup_idx = self._pick_warmup_index(items)
        warmup_item = items.pop(warmup_idx)

        fatal = _FatalLedger()
        try:
            results = await self._process(warmup_item)
        except Exception as e:
            log.exception("warmup item crashed")
            results = [
                self._skip(c, f"warmup crash: {e}", kind=_kind_of(e))
                for c in warmup_item.affected()
            ]
        self._collect(results, done_map, fatal)

        if not items:
            fatal.raise_first()
            return

        queue: asyncio.Queue[WorkItem | None] = asyncio.Queue()
        for item in items:
            queue.put_nowait(item)
        for _ in range(self.cfg.concurrency):
            queue.put_nowait(None)

        workers = [
            asyncio.create_task(self._worker(queue, done_map, fatal))
            for _ in range(self.cfg.concurrency)
        ]
        try:
            await queue.join()
        finally:
            for w in workers:
                if not w.done():
                    w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        fatal.raise_first()

    async def run(self, chunks: list[ChunkIn]) -> list[ChunkResult]:
        """跑完整篇翻译并返回与输入同序的结果表。"""
        self.auth_gate = AuthGate(self.cfg.auth_fail_threshold)
        self._slots = asyncio.Semaphore(self.cfg.concurrency)
        self._effective_batch_chars = self.cfg.batch_max_chars
        self._truncation_events = 0
        fatal = _FatalLedger()
        completed, done_map = self._load_resumed(fatal)
        pending, split_items = self._route_chunks(chunks, completed, done_map, fatal)
        fatal.raise_first()

        if self.state is not None:
            self.state.start(len(chunks))

        # 批前缓存预热 + 篇内同文去重
        unique_pending, unique_splits = self._prewarm_and_dedup(
            pending, split_items, done_map, fatal
        )
        fatal.raise_first()

        # 只有未命中的翻译工作才需要模型抽词，抽取的上下文仍是全文。
        if not self._pinned_prefix:
            auto_terms = (
                await self._auto_glossary(chunks)
                if not self._hymt and (unique_pending or unique_splits)
                else {}
            )
            self._materialize(chunks, auto_terms)

        work_items = self._build_work_items(unique_pending, unique_splits)
        total_work_chunks = len(unique_pending) + sum(
            len(it.pieces) for it in unique_splits
        )
        self.budget = BudgetGuard.for_work_items(
            len(work_items),
            override=self.cfg.max_calls,
            total_chunks=total_work_chunks,
        )
        await self._drain(work_items, done_map)

        if self.state is not None:
            self.state.finish()
        if self.auth_gate.tripped:
            msg = (
                f"auth circuit open: {self.auth_gate.consecutive} consecutive "
                "auth failures (401/403) — check credentials"
            )
            raise AuthTrippedError(msg, status=HTTP_UNAUTHORIZED)
        return [done_map[c.chunk_id] for c in chunks]
