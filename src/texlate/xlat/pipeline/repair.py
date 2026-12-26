"""KV 温热的有界单块翻译与修复引擎 + 自适应全局 ``BudgetGuard``。

核心纪律：
1. **全程复用同一冻结 ``PaperPromptPrefix``**（含 ``cache_key``），严禁修复/slots
   分支另起冷前缀；
2. **单块调用封顶 ``MAX_REPAIR_CALLS_PER_CHUNK = 4``**，叠加任务级自适应
   ``BudgetGuard(max(24, 3 * n_initial_work_items + 12))``，杜绝重试风暴；
3. **``K==1`` 截断处理**：优先在 ``_best_split`` 句界按句二分，仅当块不可切分时
   回退单次 ``max_tokens=16384``（彻底废除 ``8k → 32k`` 盲放大）；
4. **校验失败修复状态机**：
   热前缀带错重试（附 ``previous_validation_error`` + ``render_value_context``）
   → 按句二分（最大深度 2）→ 热前缀单轮 ``slots`` → ``fallback_orig``。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.xlat import placeholders, prompts
from texlate.xlat.batch import _best_split, _safe_cut, sentence_ends
from texlate.xlat.client import LengthTruncatedError, usage_stage
from texlate.xlat.pipeline.translator import _strip_json_fence, call_translator
from texlate.xlat.pipeline.types import (
    SINGLE_TRUNC_FALLBACK_MAX_TOKENS,
    ChunkResult,
    PipelineConfig,
)
from texlate.xlat.retry import (
    SLOTS_PER_BATCH,
    _assemble_slots,
    _make_slots,
    _valid_slot_text,
    assess_answer,
    bare_token_audit,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.core.models import ChunkIn
    from texlate.xlat.pipeline.translator import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

log = logging.getLogger(__name__)

#: 单块修复/单发总调用次数硬上限
MAX_REPAIR_CALLS_PER_CHUNK = 4
#: 按句二分递归最大深度
MAX_BISECT_DEPTH = 2
#: 单句无句号时的空白二分最小字符数（过短块不强行按空格劈开，改走 16k 兜底）
_MIN_WHITESPACE_BISECT_CHARS = 80
#: 二分所需的最小字符长度
_MIN_BISECT_LEN = 2


class BudgetGuard:
    """任务级自适应 LLM 调用预算闸：``max(24, 3 * n_initial_work_items + 12)``。

    触发上限后不再发出新的重试/修复请求，剩余失败块直接降级 ``fallback_orig``
    并附明确告警，杜绝重试风暴烧穿预算。
    """

    def __init__(self, max_calls: int) -> None:
        """初始化预算上限（至少允许 1 次调用）。"""
        self.max_calls = max(1, max_calls)
        self.calls_used = 0

    @classmethod
    def for_work_items(
        cls, n_initial_work_items: int, *, override: int | None = None
    ) -> BudgetGuard:
        """按初始工作单元数量构造自适应预算闸（支持 ``PipelineConfig.max_calls`` 覆写）。"""
        if override is not None:
            return cls(max(1, override))
        return cls(max(24, 3 * max(0, n_initial_work_items) + 12))

    @property
    def remaining(self) -> int:
        """剩余可用调用配额。"""
        return max(0, self.max_calls - self.calls_used)

    @property
    def exhausted(self) -> bool:
        """是否已耗尽配额。"""
        return self.calls_used >= self.max_calls

    def try_consume(self) -> bool:
        """尝试扣减 1 次调用额度；已耗尽返回 ``False``。"""
        if self.calls_used >= self.max_calls:
            return False
        self.calls_used += 1
        return True


def _slots_user_obj(
    c: ChunkIn,
    slots_map: dict[str, str],
    failures_json: str,
    *,
    cfg: PipelineConfig,
) -> dict[str, Any]:
    """Slots 调用 user JSON：slots + instructions + 可选 placeholder_values/failures。"""
    user_obj: dict[str, Any] = {
        "slots": slots_map,
        "instructions": (
            f"Translate each slot value from {cfg.src_lang} to "
            f"{cfg.tgt_lang}. Return a JSON object mapping each "
            "slot id to its translation. Keep ids unchanged."
        ),
    }
    if c.ph_fragments:
        user_obj["placeholder_values"] = prompts.truncate_value_frags(c.ph_fragments)
    if failures_json:
        user_obj["slot_validation_failures"] = failures_json
    return user_obj


def _split_core_with_sep(text: str, cut: int) -> tuple[str, str, str] | None:
    """按 ``cut`` 将 ``text`` 分为 ``(left_core, sep, right_core)`` 且保持无损拼接。"""
    if cut <= 0 or cut >= len(text):
        return None
    left_raw = text[:cut]
    right_raw = text[cut:]
    left_core = left_raw.rstrip(" \t\n\r")
    right_core = right_raw.lstrip(" \t\n\r")
    if not left_core or not right_core:
        return None
    sep = left_raw[len(left_core) :] + right_raw[: len(right_raw) - len(right_core)]
    return left_core, sep, right_core


def bisect_text(
    text: str, *, allow_whitespace_fallback: bool = True
) -> tuple[str, str, str] | None:
    """在安全句界（或长段空白界）近中点处二分文本 → ``(left, sep, right)``，不可分返 ``None``。"""
    n = len(text)
    if n < _MIN_BISECT_LEN:
        return None
    mid = n // 2
    lo = max(1, n // 5)
    hi = min(n - 1, (n * 4) // 5)
    sent_cuts = [cut for cut in sentence_ends(text) if lo <= cut <= hi]
    if sent_cuts:
        best = min(sent_cuts, key=lambda c: abs(c - mid))
        cut = _safe_cut(text, best, lo)
        if res := _split_core_with_sep(text, cut):
            return res

    if not allow_whitespace_fallback or n < _MIN_WHITESPACE_BISECT_CHARS:
        return None
    limit = max(2, (n * 2) // 3)
    cut = _best_split(text, limit)
    # 拒绝在非空白位置硬劈（单无空格超长串视为不可分，交给 16384 兜底）
    if cut <= 0 or cut >= n:
        return None
    if not (text[cut - 1].isspace() or text[cut].isspace()):
        return None
    return _split_core_with_sep(text, cut)


@dataclass
class _ChunkCtx:
    """单块翻译/修复运行上下文（统一计数与预算守卫）。"""

    chunk: ChunkIn
    translator: Translator
    prefix: PaperPromptPrefix
    cfg: PipelineConfig
    validator: Callable[[str, str], str]
    repair_fn: Callable[[str, str], tuple[str, list[str]]] | None
    budget: BudgetGuard
    max_chunk_calls: int = MAX_REPAIR_CALLS_PER_CHUNK
    calls_made: int = 0
    budget_hit: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def chunk_calls_left(self) -> int:
        return max(0, self.max_chunk_calls - self.calls_made)

    def can_call(self, need: int = 1) -> bool:
        return self.chunk_calls_left >= need and self.budget.remaining >= need

    async def invoke(
        self,
        *,
        user: str,
        max_tokens: int | None = None,
        response_format: dict[str, str] | None = None,
    ) -> str | None:
        """在单块上限 + 全局 ``BudgetGuard`` 双重约束下执行一次热前缀调用。"""
        if self.calls_made >= self.max_chunk_calls:
            return None
        if not self.budget.try_consume():
            self.budget_hit = True
            return None
        self.calls_made += 1
        return await call_translator(
            self.translator,
            system=self.prefix.system,
            user=user,
            temperature=self.cfg.temperature,
            max_tokens=max_tokens if max_tokens is not None else self.cfg.max_tokens,
            response_format=response_format,
            prompt_cache_key=self.prefix.cache_key,
        )


def _make_single_user(
    c: ChunkIn,
    encoded: str,
    *,
    cfg: PipelineConfig,
) -> str:
    """首轮单块用户消息（不含 ``render_value_context``，仅隔离源文）。"""
    directive = prompts.mode_directive(
        c.kind, "single", src_lang=cfg.src_lang, tgt_lang=cfg.tgt_lang
    )
    return prompts.compose_user_message(f"{c.kind} | single", directive, encoded)


def _make_repair_user(
    c: ChunkIn,
    encoded: str,
    prev_zh: str,
    err: str,
    *,
    cfg: PipelineConfig,
) -> str:
    """校验失败热前缀修复消息（注入 ``render_value_context`` + 上轮错误与草稿）。"""
    directive = prompts.mode_directive(
        c.kind, "repair", src_lang=cfg.src_lang, tgt_lang=cfg.tgt_lang
    )
    ctx_parts: list[str] = []
    val_ctx = prompts.render_value_context(c.ph_fragments or {}).strip()
    if val_ctx:
        ctx_parts.append(val_ctx)
    ctx_parts.append(f"[previous_validation_error]\n{err}")
    if prev_zh:
        ctx_parts.append(f"[previous_translation]\n{prev_zh}")
    return prompts.compose_user_message(
        f"{c.kind} | repair",
        directive,
        encoded,
        context="\n\n".join(ctx_parts),
    )


async def _translate_piece_recursive(  # noqa: C901, PLR0911 -- 递归二分 + 截断兜底状态机
    ctx: _ChunkCtx,
    text: str,
    *,
    depth: int,
    on_trunc_only: bool,
) -> tuple[str | None, str]:
    """递归按句二分翻译片段（最大深度 ``MAX_BISECT_DEPTH``）。"""
    encoded = placeholders.encode_newlines(text)[0]
    user = _make_single_user(ctx.chunk, encoded, cfg=ctx.cfg)
    try:
        raw = await ctx.invoke(user=user)
    except LengthTruncatedError:
        if depth < MAX_BISECT_DEPTH and (
            parts := bisect_text(text, allow_whitespace_fallback=True)
        ):
            left, sep, right = parts
            if ctx.can_call(2):
                l_zh, l_err = await _translate_piece_recursive(
                    ctx, left, depth=depth + 1, on_trunc_only=on_trunc_only
                )
                r_zh, r_err = await _translate_piece_recursive(
                    ctx, right, depth=depth + 1, on_trunc_only=on_trunc_only
                )
                if l_zh is not None and r_zh is not None:
                    return f"{l_zh}{sep}{r_zh}", ""
                return None, l_err or r_err or "bisect half failed"
        # 不可分且仍截断：尝试单次 16384 兜底
        fallback_toks = max(ctx.cfg.max_tokens, SINGLE_TRUNC_FALLBACK_MAX_TOKENS)
        if fallback_toks > ctx.cfg.max_tokens and ctx.can_call(1):
            try:
                raw2 = await ctx.invoke(user=user, max_tokens=fallback_toks)
            except LengthTruncatedError as e:
                return None, str(e)
            if raw2 is not None:
                zh2, err2, w2 = assess_answer(
                    text,
                    placeholders.decode_newlines(raw2),
                    audit_err=bare_token_audit(encoded, raw2),
                    repair_fn=ctx.repair_fn,
                    validate_fn=ctx.validator,
                )
                if not err2:
                    ctx.warnings.extend(w2)
                    return zh2, ""
                return None, err2
        return None, "length truncated"

    if raw is None:
        return None, "budget exhausted"

    zh, err, w = assess_answer(
        text,
        placeholders.decode_newlines(raw),
        audit_err=bare_token_audit(encoded, raw),
        repair_fn=ctx.repair_fn,
        validate_fn=ctx.validator,
    )
    if not err:
        ctx.warnings.extend(w)
        return zh, ""

    # 校验失败且允许进一步句界二分
    if (
        not on_trunc_only
        and depth < MAX_BISECT_DEPTH
        and ctx.can_call(2)
        and (parts := bisect_text(text, allow_whitespace_fallback=False))
    ):
        left, sep, right = parts
        l_zh, l_err = await _translate_piece_recursive(
            ctx, left, depth=depth + 1, on_trunc_only=False
        )
        r_zh, r_err = await _translate_piece_recursive(
            ctx, right, depth=depth + 1, on_trunc_only=False
        )
        if l_zh is not None and r_zh is not None:
            return f"{l_zh}{sep}{r_zh}", ""
        return None, l_err or r_err or err
    return None, err


async def _recover_k1_truncation(  # noqa: PLR0911 -- K==1 截断二分与 16k 兜底出口
    ctx: _ChunkCtx,
) -> tuple[str | None, str, str]:
    """``K==1`` 截断恢复：优先句界二分，不可分时才单次抬至 ``max_tokens=16384``。

    返回 ``(zh | None, status_hint, err)``。
    """
    src = ctx.chunk.content
    with usage_stage("retry"):
        if (parts := bisect_text(src, allow_whitespace_fallback=True)) and ctx.can_call(
            2
        ):
            left, sep, right = parts
            l_zh, l_err = await _translate_piece_recursive(
                ctx, left, depth=1, on_trunc_only=True
            )
            r_zh, r_err = await _translate_piece_recursive(
                ctx, right, depth=1, on_trunc_only=True
            )
            if l_zh is not None and r_zh is not None:
                combined, err, w = assess_answer(
                    src,
                    f"{l_zh}{sep}{r_zh}",
                    repair_fn=ctx.repair_fn,
                    validate_fn=ctx.validator,
                )
                if not err:
                    ctx.warnings.extend(w)
                    ctx.warnings.append("k1 truncation rescued via sentence bisect")
                    return combined, "partial", ""
                return None, "", err
            return None, "", l_err or r_err or "k1 bisect failed"

        # 不可切分：回退单次 max_tokens=16384
        if not ctx.can_call(1):
            return None, "", "budget exhausted on k1 truncation"
        encoded = placeholders.encode_newlines(src)[0]
        user = _make_single_user(ctx.chunk, encoded, cfg=ctx.cfg)
        fallback_toks = max(ctx.cfg.max_tokens, SINGLE_TRUNC_FALLBACK_MAX_TOKENS)
        try:
            raw = await ctx.invoke(user=user, max_tokens=fallback_toks)
        except LengthTruncatedError as e:
            return None, "", str(e)
        if raw is None:
            return None, "", "budget exhausted"
        zh, err, w = assess_answer(
            src,
            placeholders.decode_newlines(raw),
            audit_err=bare_token_audit(encoded, raw),
            repair_fn=ctx.repair_fn,
            validate_fn=ctx.validator,
        )
        if not err:
            ctx.warnings.extend(w)
            ctx.warnings.append(
                f"k1 unsplittable truncation rescued via max_tokens={fallback_toks}"
            )
            return zh, "ok", ""
        return None, "", err


async def _try_hot_slots(  # noqa: C901, PLR0911 -- 单轮热前缀 slots 组装与校验
    ctx: _ChunkCtx, encoded: str
) -> str | None:
    """热前缀 1 轮 ``slots`` JSON 兜底（共享同一 ``prefix.system`` 与 ``cache_key``）。"""
    slots, seq = _make_slots(encoded)
    if not slots or not ctx.can_call(1):
        return None
    keys = list(slots)
    n_groups = (len(keys) + SLOTS_PER_BATCH - 1) // SLOTS_PER_BATCH
    if not ctx.can_call(n_groups):
        return None

    directive = prompts.mode_directive(
        ctx.chunk.kind,
        "slots",
        src_lang=ctx.cfg.src_lang,
        tgt_lang=ctx.cfg.tgt_lang,
    )
    translated: dict[str, str] = {}
    for i in range(0, len(keys), SLOTS_PER_BATCH):
        group = {k: slots[k] for k in keys[i : i + SLOTS_PER_BATCH]}
        user_obj = _slots_user_obj(ctx.chunk, group, "", cfg=ctx.cfg)
        user = prompts.compose_user_message(
            f"{ctx.chunk.kind} | slots",
            directive,
            json.dumps(user_obj, ensure_ascii=False),
        )
        try:
            raw = await ctx.invoke(user=user, response_format={"type": "json_object"})
        except LengthTruncatedError:
            return None
        if raw is None:
            return None
        try:
            data = json.loads(_strip_json_fence(raw))
        except (json.JSONDecodeError, RecursionError):
            return None
        if isinstance(data, dict) and isinstance(data.get("slots"), dict):
            data = data["slots"]
        if not isinstance(data, dict):
            return None
        for sid in group:
            val = data.get(sid)
            if not _valid_slot_text(val):
                return None
            translated[sid] = val

    candidate, err, w = assess_answer(
        ctx.chunk.content,
        _assemble_slots(seq, translated),
        repair_fn=ctx.repair_fn,
        validate_fn=ctx.validator,
    )
    if err:
        ctx.warnings.append(f"slots assembled but still invalid: {err}")
        return None
    ctx.warnings.extend(w)
    ctx.warnings.append("slots fallback path rescued")
    return candidate


async def translate_or_repair_chunk(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915 -- 有界 4 步单块状态机
    c: ChunkIn,
    *,
    translator: Translator,
    prefix: PaperPromptPrefix,
    cfg: PipelineConfig,
    validator: Callable[[str, str], str],
    repair_fn: Callable[[str, str], tuple[str, list[str]]] | None,
    budget: BudgetGuard,
    batch_id: str = "",
    initial_failure: tuple[str, str] | None = None,
) -> ChunkResult:
    """KV 温热的有界单块翻译/修复入口（每块 ≤4 次调用）。

    - ``initial_failure is None``：先执行首轮单块调用（截断时走 ``_recover_k1_truncation``）；
    - 校验失败进入有界修复链：
      1. 热前缀带错重试（附 ``render_value_context`` + 上轮错误）；
      2. 按句二分（最大深度 2）；
      3. 热前缀 1 轮 ``slots``；
      4. ``fallback_orig``。
    """
    ctx = _ChunkCtx(
        chunk=c,
        translator=translator,
        prefix=prefix,
        cfg=cfg,
        validator=validator,
        repair_fn=repair_fn,
        budget=budget,
    )
    encoded = placeholders.encode_newlines(c.content)[0]
    prev_zh = ""
    prev_err = ""

    # 0. 首轮单块调用（若由批内单块校验失败转入，则跳过首轮直接进修复）
    if initial_failure is not None:
        prev_zh, prev_err = initial_failure
    else:
        user0 = _make_single_user(c, encoded, cfg=cfg)
        try:
            with usage_stage("translate"):
                raw0 = await ctx.invoke(user=user0)
        except LengthTruncatedError as e:
            zh_k1, status_k1, err_k1 = await _recover_k1_truncation(ctx)
            if zh_k1 is not None:
                return ChunkResult(
                    chunk_id=c.chunk_id,
                    source=c.content,
                    translation=zh_k1,
                    kind=c.kind,
                    status=status_k1,
                    batch_id=batch_id,
                    attempts=ctx.calls_made,
                    warnings=ctx.warnings,
                )
            ctx.warnings.append(f"k1 truncation exhausted: {err_k1 or e}")
            return ChunkResult(
                chunk_id=c.chunk_id,
                source=c.content,
                translation=c.content,
                kind=c.kind,
                status="fault",
                batch_id=batch_id,
                skip_reason="; ".join(ctx.warnings),
                attempts=ctx.calls_made,
                warnings=ctx.warnings,
                error_kind="provider",
            )
        if raw0 is None:
            ctx.warnings.append("budget_guard_exceeded: fallback to original")
            return ChunkResult(
                chunk_id=c.chunk_id,
                source=c.content,
                translation=c.content,
                kind=c.kind,
                status="fault",
                batch_id=batch_id,
                skip_reason="; ".join(ctx.warnings),
                attempts=ctx.calls_made,
                warnings=ctx.warnings,
                error_kind="validate",
            )
        zh0, err0, w0 = assess_answer(
            c.content,
            placeholders.decode_newlines(raw0),
            audit_err=bare_token_audit(encoded, raw0),
            repair_fn=repair_fn,
            validate_fn=validator,
        )
        if not err0:
            ctx.warnings.extend(w0)
            return ChunkResult(
                chunk_id=c.chunk_id,
                source=c.content,
                translation=zh0,
                kind=c.kind,
                status="ok",
                batch_id=batch_id,
                attempts=ctx.calls_made,
                warnings=ctx.warnings,
            )
        prev_zh, prev_err = zh0, err0

    # 修复阶段统一记账为 retry
    with usage_stage("retry"):
        # 1. 热前缀带错重试 + render_value_context
        if ctx.can_call(1):
            repair_user = _make_repair_user(c, encoded, prev_zh, prev_err, cfg=cfg)
            try:
                raw1 = await ctx.invoke(user=repair_user)
            except LengthTruncatedError:
                raw1 = None
                ctx.warnings.append("hot-prefix repair truncated")
            if raw1 is not None:
                zh1, err1, w1 = assess_answer(
                    c.content,
                    placeholders.decode_newlines(raw1),
                    audit_err=bare_token_audit(encoded, raw1),
                    repair_fn=repair_fn,
                    validate_fn=validator,
                )
                if not err1:
                    ctx.warnings.extend(w1)
                    return ChunkResult(
                        chunk_id=c.chunk_id,
                        source=c.content,
                        translation=zh1,
                        kind=c.kind,
                        status="ok",
                        batch_id=batch_id,
                        attempts=ctx.calls_made,
                        warnings=ctx.warnings,
                    )
                prev_zh, prev_err = zh1, err1
                ctx.warnings.append(f"hot-prefix repair failed: {err1}")

        # 2. 按句二分（最大深度 2）
        if ctx.can_call(2) and (
            parts := bisect_text(c.content, allow_whitespace_fallback=False)
        ):
            left, sep, right = parts
            l_zh, l_err = await _translate_piece_recursive(
                ctx, left, depth=1, on_trunc_only=False
            )
            r_zh, r_err = await _translate_piece_recursive(
                ctx, right, depth=1, on_trunc_only=False
            )
            if l_zh is not None and r_zh is not None:
                cand, b_err, b_w = assess_answer(
                    c.content,
                    f"{l_zh}{sep}{r_zh}",
                    repair_fn=repair_fn,
                    validate_fn=validator,
                )
                if not b_err:
                    ctx.warnings.extend(b_w)
                    ctx.warnings.append("sentence-bisect repair rescued")
                    return ChunkResult(
                        chunk_id=c.chunk_id,
                        source=c.content,
                        translation=cand,
                        kind=c.kind,
                        status="partial",
                        batch_id=batch_id,
                        attempts=ctx.calls_made,
                        warnings=ctx.warnings,
                    )
                prev_zh, prev_err = cand, b_err
                ctx.warnings.append(f"sentence-bisect failed: {b_err}")
            else:
                ctx.warnings.append(
                    f"sentence-bisect failed: {l_err or r_err or 'piece error'}"
                )

        # 3. 热前缀 1 轮 slots
        slots_zh = await _try_hot_slots(ctx, encoded)
        if slots_zh is not None:
            return ChunkResult(
                chunk_id=c.chunk_id,
                source=c.content,
                translation=slots_zh,
                kind=c.kind,
                status="partial",
                batch_id=batch_id,
                attempts=ctx.calls_made,
                warnings=ctx.warnings,
            )

    # 4. 全部修复路径耗尽或预算耗尽 → fallback_orig
    if ctx.budget_hit:
        ctx.warnings.append("budget_guard_exceeded: fallback to original")
    if prev_zh:
        ctx.warnings.append(f"best-effort zh (unspliced): {prev_zh[:200]}")
    ctx.warnings.append("all repair stages exhausted → fallback to original")
    return ChunkResult(
        chunk_id=c.chunk_id,
        source=c.content,
        translation=c.content,
        kind=c.kind,
        status="fault",
        batch_id=batch_id,
        skip_reason="; ".join(ctx.warnings),
        attempts=ctx.calls_made,
        warnings=ctx.warnings,
        error_kind="validate",
    )
