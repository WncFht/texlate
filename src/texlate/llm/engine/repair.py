"""KV 温热的有界单块翻译与修复引擎 + 槽位机械原语 + 自适应全局 ``BudgetGuard``。

核心纪律：
1. **全程复用同一冻结 ``PaperPromptPrefix``**（含 ``cache_key``），严禁修复/slots
   分支另起冷前缀；
2. **单块调用封顶 ``MAX_REPAIR_CALLS_PER_CHUNK = 5``**，叠加任务级自适应
   ``BudgetGuard(max(24, 3 * n_initial_work_items + 12))``，杜绝重试风暴；
3. **对称子预算与并发二分**：按句二分时为左右两半分配对称子配额
   ``half_cap = max(1, remaining // 2)`` 并经 ``asyncio.gather`` 并发执行，
   左半永不饿死右半；校验二分限制在深度 1 为热前缀 ``slots`` 预留预算，
   截断恢复保持最大深度 2；
4. **``K==1`` 截断处理**：优先在 ``_best_split`` 句界按句二分，仅当块不可切分时
   回退单次 ``max_tokens=16384``；
5. **校验失败修复状态机**（代码混排将唯一一次 slots 移到最前）：
   热前缀带错重试（附 ``previous_validation_error`` + ``render_value_context``）
   → 按句并发二分（深度 1，对称子预算）→ 热前缀单轮 ``slots`` → ``fallback_orig``。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.llm.gateway.client import LengthTruncatedError, usage_stage
from texlate.llm.protocol import placeholders, prompts
from texlate.llm.protocol.adapters import adapter_for
from texlate.llm.protocol.batch import (
    _best_split,
    _safe_cut,
    sentence_ends,
    split_long_chunk,
)
from texlate.llm.protocol.retry import assess_answer, bare_token_audit
from texlate.llm.protocol.sent_groups import (
    annotate_source_sentences,
    parse_sentence_groups,
    sent_groups_enabled,
    strip_sentence_markers,
)
from texlate.llm.translator import _strip_json_fence, call_translator
from texlate.llm.types import (
    SINGLE_TRUNC_FALLBACK_MAX_TOKENS,
    ChunkResult,
    PipelineConfig,
)
from texlate.llm.validate import pair_feedback

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TypeGuard

    from texlate.core.models import ChunkIn
    from texlate.llm.protocol.prompts import PaperPromptPrefix
    from texlate.llm.translator import Translator

log = logging.getLogger(__name__)

#: 单块修复/单发总调用次数硬上限（首轮 1 + 热修复 1 + 深度 1 并发二分 2 + 热 slots 1 = 5）
MAX_REPAIR_CALLS_PER_CHUNK = 5
#: 截断恢复按句二分递归最大深度
MAX_BISECT_DEPTH = 2
#: 校验失败按句二分最大深度（限制为 1 以为热前缀 slots 预留调用配额）
_VALIDATION_BISECT_DEPTH = 1
#: 单句无句号时的空白二分最小字符数（过短块不强行按空格劈开，改走 16k 兜底）
_MIN_WHITESPACE_BISECT_CHARS = 80
#: 二分所需的最小字符长度
_MIN_BISECT_LEN = 2

#: 槽位 token 形态（``⟪S0000⟫``）
SLOT_PREFIX = "⟪S"
SLOT_SUFFIX = "⟫"
SLOT_NAME_RX = re.compile(r"⟪S\d{4,}⟫")
#: 槽/占位符 token 的括号字符集——``_valid_slot_text`` 按字符出现拒收，罩住规范形与非规范残码
_SLOT_PH_BRACKETS = ("⟪", "⟫", "[[", "]]")
#: 槽值"非空"判定的零宽字符集（``str.strip()`` 不吃零宽字符，防止零宽-only 应答静默丢正文）
_SLOT_ZW_CHARS = "\u200b\u200c\u200d\ufeff\u2060\u00ad\u180e"
#: 象形括号邻 ``S\d{4,}`` 的槽 token 形变回显（入口拒收，避免泄漏进装配译文）
_SLOT_ECHO_RX = re.compile(
    r"[⟦⟨｟《「［【]\s*[Ss]\d{4,}\s*[⟧⟩｠》」］】]"
    r"|[⟦⟨｟《「［【]\s*[Ss]\d{4,}"
    r"|[Ss]\d{4,}\s*[⟧⟩｠》」］】]"
)
#: 每批槽位数
SLOTS_PER_BATCH = 8
#: slots 模式单槽最大字符（过长槽按 ``split_long_chunk`` 句界二分）
SLOT_MAX_CHARS = 1500


# 代码混排的修复请求只允许改写正文。控制序列、分组与已保护对象由本地装配。
_TEX_BOUNDARY = re.compile(
    r"(?:" + placeholders.ANY_PH_RX.pattern + r")|\\(?:[A-Za-z@]+|.)|[{}]"
)


def _make_slots(
    encoded: str, *, lock_tex: bool = False
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """把（已换行编码的）文本切成散文槽位 + 占位符/raw 交错序列。

    返回 ``({sid: 散文原文}, seq)``；``seq = [("slot"|"ph"|"raw", payload), ...]``。
    空散文段不产生槽位（相邻占位符直接相连），纯空白段以 ``raw`` 保留。
    超 ``SLOT_MAX_CHARS`` 的散文段按句界二分成连续槽位。
    """
    seq: list[tuple[str, str]] = []
    slots: dict[str, str] = {}

    boundary = _TEX_BOUNDARY if lock_tex else placeholders.ANY_PH_RX

    def emit_prose(seg: str) -> None:
        for piece in split_long_chunk(seg, max_chars=SLOT_MAX_CHARS):
            if not piece.strip() or (
                lock_tex and not any(ch.isalpha() for ch in piece)
            ):
                seq.append(("raw", piece))
                continue
            sid = f"{SLOT_PREFIX}{len(slots):04d}{SLOT_SUFFIX}"
            slots[sid] = piece
            seq.append(("slot", sid))

    pos = 0
    for m in boundary.finditer(encoded):
        seg = encoded[pos : m.start()]
        if seg.strip():
            emit_prose(seg)
        elif seg:
            seq.append(("raw", seg))
        seq.append(("ph" if m[0].startswith("[[") else "raw", m[0]))
        pos = m.end()
    tail = encoded[pos:]
    if tail.strip():
        emit_prose(tail)
    elif tail:
        seq.append(("raw", tail))
    return slots, seq


def _valid_slot_text(v: object) -> TypeGuard[str]:
    """槽译文合法性：非空可见字符串、无槽位/占位符括号及象形形变回显。"""
    return (
        isinstance(v, str)
        and any(not c.isspace() and c not in _SLOT_ZW_CHARS for c in v)
        and not any(m in v for m in _SLOT_PH_BRACKETS)
        and _SLOT_ECHO_RX.search(v) is None
    )


def _assemble_slots(seq: list[tuple[str, str]], translated: dict[str, str]) -> str:
    """槽译文 + 占位符/raw 原文按 ``seq`` 重组并解码换行/空白 token 为整段译文。"""
    parts: list[str] = []
    for kind, payload in seq:
        text = translated[payload] if kind == "slot" else payload
        parts.append(placeholders.decode_newlines(text))
    return "".join(parts)


class BudgetGuard:
    """任务级自适应 LLM 调用预算闸：``max(24, 3 * n_initial_work_items + 12)``。

    支持在**未发 LLM 请求前的本地预二分**通过 ``credit_pre_bisect`` 动态补额，
    上限受 ``hard_cap`` 硬顶钳制（显式 ``override`` 时 ``hard_cap == max_calls`` 严禁扩容）；
    错误驱动的二分/重试不予补额。触发上限后不再发出新的重试/修复请求，剩余失败块直接
    降级 ``fallback_orig`` 并附明确告警，杜绝重试风暴烧穿预算。
    """

    def __init__(self, max_calls: int, *, hard_cap: int | None = None) -> None:
        """初始化预算上限（至少允许 1 次调用；``hard_cap`` 为预二分动态扩容硬顶）。"""
        self.max_calls = max(1, max_calls)
        self.hard_cap = (
            max(self.max_calls, hard_cap)
            if hard_cap is not None
            else max(self.max_calls, 4 * self.max_calls)
        )
        self.calls_used = 0

    @classmethod
    def for_work_items(
        cls,
        n_initial_work_items: int,
        *,
        override: int | None = None,
        total_chunks: int | None = None,
    ) -> BudgetGuard:
        """按初始工作单元数量构造自适应预算闸（支持 ``PipelineConfig.max_calls`` 覆写）。"""
        if override is not None:
            cap = max(1, override)
            return cls(cap, hard_cap=cap)
        base = max(24, 3 * max(1, n_initial_work_items) + 12)
        hard_cap = (
            max(base, 2 * max(0, total_chunks) + 24)
            if total_chunks is not None
            else max(base, 4 * base)
        )
        return cls(base, hard_cap=hard_cap)

    def credit_pre_bisect(self, delta: int = 1) -> None:
        """为本地预二分（未发 LLM 请求前的拆批）补回配额，严守 ``hard_cap`` 硬顶。"""
        if delta > 0 and self.max_calls < self.hard_cap:
            self.max_calls = min(self.hard_cap, self.max_calls + delta)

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
    slots_map: dict[str, str],
    *,
    cfg: PipelineConfig,
    values: dict[str, str],
) -> dict[str, Any]:
    """每次只发送待译的槽位及可选上下文。"""
    user_obj: dict[str, Any] = {
        "slots": slots_map,
        "instructions": (
            f"Translate each slot value from {cfg.src_lang} to "
            f"{cfg.tgt_lang}. Return a JSON object mapping each "
            "slot id to its translation. Keep ids unchanged."
        ),
    }
    if values:
        user_obj["placeholder_values"] = values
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


@dataclass(slots=True)
class FinalizedTranslation:
    """译文解码、句标处理、审计校验、可选调和与 veto 判定产物。"""

    translation: str
    error: str
    warnings: list[str]
    sent_groups: list[list[int]] | None
    veto_checked: bool


def apply_reconcile(
    chunk: ChunkIn,
    zh: str,
    *,
    sent_groups: list[list[int]] | None,
    veto_checked: bool,
    reconcile_fn: Callable[[ChunkIn, str], str] | None,
) -> tuple[str, list[list[int]] | None, bool]:
    """执行可选 ``reconcile_fn``；若改写译文则清空 ``sent_groups`` 并作废 ``veto_checked``。"""
    if reconcile_fn is None:
        return zh, sent_groups, veto_checked
    reconciled = reconcile_fn(chunk, zh)
    if reconciled != zh:
        return reconciled, None, False
    return zh, sent_groups, veto_checked


def finalize_translation(  # noqa: PLR0913 -- 后处理统一管道显式参数面
    chunk: ChunkIn,
    raw: str,
    *,
    src_text: str | None = None,
    core_text: str | None = None,
    audit_src: str,
    repair_fn: Callable[[str, str], tuple[str, list[str]]] | None,
    validate_fn: Callable[[str, str], str],
    use_sent_groups: bool = False,
    sent_spans: list[tuple[int, int]] | None = None,
    strip_markers: bool = False,
    reconcile_fn: Callable[[ChunkIn, str], str] | None = None,
) -> FinalizedTranslation:
    """统一译文收口：``decode_newlines → 句标解析/剥除 → assess_answer → reconcile → veto``。"""
    text = chunk.content if src_text is None else src_text
    core = text if core_text is None else core_text
    decoded = placeholders.decode_newlines(raw)
    sent_groups: list[list[int]] | None = None
    if use_sent_groups:
        if strip_markers:
            clean_zh = strip_sentence_markers(decoded, src=core)
        else:
            clean_zh, sent_groups = parse_sentence_groups(
                core, decoded, sent_spans or []
            )
    else:
        clean_zh = decoded
    candidate = clean_zh + text[len(core) :]
    zh, err, warnings = assess_answer(
        text,
        candidate,
        audit_err=bare_token_audit(audit_src, raw),
        repair_fn=repair_fn,
        validate_fn=validate_fn,
    )
    if err or zh != candidate:
        sent_groups = None
    veto_checked = (
        not err
        and validate_fn is pair_feedback
        and zh == candidate
        and text == chunk.content
    )
    if not err:
        zh, sent_groups, veto_checked = apply_reconcile(
            chunk,
            zh,
            sent_groups=sent_groups,
            veto_checked=veto_checked,
            reconcile_fn=reconcile_fn,
        )
    return FinalizedTranslation(
        translation=zh,
        error=err,
        warnings=warnings,
        sent_groups=sent_groups,
        veto_checked=veto_checked,
    )


@dataclass
class _ChunkCtx:
    """单块翻译/修复运行上下文（扁平计数 + 显式分支 ``allowance`` 防并发二分抢额）。"""

    chunk: ChunkIn
    translator: Translator
    slots: asyncio.Semaphore
    prefix: PaperPromptPrefix
    cfg: PipelineConfig
    validator: Callable[[str, str], str]
    repair_fn: Callable[[str, str], tuple[str, list[str]]] | None
    budget: BudgetGuard
    batch_id: str = ""
    max_chunk_calls: int = MAX_REPAIR_CALLS_PER_CHUNK
    calls_made: int = 0
    budget_hit: bool = False
    warnings: list[str] = field(default_factory=list)
    sent_groups: list[list[int]] | None = None
    veto_checked: bool = False

    @property
    def calls_left(self) -> int:
        """本块剩余可用调用次数。"""
        return max(0, self.max_chunk_calls - self.calls_made)

    def can_call(self, need: int = 1) -> bool:
        """单块配额与全局预算是否均满足 ``need`` 次调用。"""
        return self.calls_left >= need and self.budget.remaining >= need

    def result(
        self,
        translation: str,
        status: str,
        *,
        error_kind: str = "",
        sent_groups: list[list[int]] | None = None,
        veto_checked: bool = False,
    ) -> ChunkResult:
        """按当前上下文构建 ``ChunkResult``（fault 回退自动填入 ``skip_reason``）。"""
        skip_reason = "; ".join(self.warnings) if status == "fault" else ""
        res = ChunkResult(
            chunk_id=self.chunk.chunk_id,
            source=self.chunk.content,
            translation=translation,
            kind=self.chunk.kind,
            status=status,
            batch_id=self.batch_id,
            skip_reason=skip_reason,
            attempts=self.calls_made,
            warnings=self.warnings,
            error_kind=error_kind,
            sent_groups=sent_groups,
        )
        res._veto_checked = veto_checked  # noqa: SLF001
        return res

    @property
    def translation_only(self) -> bool:
        return not adapter_for(
            getattr(self.translator, "model", "") or ""
        ).supports_system

    @property
    def use_sent_groups(self) -> bool:
        return sent_groups_enabled(
            translation_only=not adapter_for(
                getattr(self.translator, "model", "") or ""
            ).supports_sent_groups,
            prompt_domain=self.cfg.prompt_domain,
        )

    async def translate_text(
        self,
        text: str,
        *,
        previous: tuple[str, str] | None = None,
        max_tokens: int | None = None,
        record_meta: bool = True,
    ) -> tuple[str, str, list[str]] | None:
        """首译、纠错和二分共用一次调用及 ``finalize_translation`` 收口。"""
        adapter = adapter_for(getattr(self.translator, "model", "") or "")
        core = text
        if not adapter.supports_system and previous is not None:
            stripped = text.rstrip(" \t\r\n")
            if not stripped.endswith("\\"):
                core = stripped
        sent_src, sent_spans = (
            annotate_source_sentences(core, self.chunk.kind)
            if (
                self.use_sent_groups and previous is None and text == self.chunk.content
            )
            else (core, [])
        )
        encoded = placeholders.encode_newlines(sent_src)[0]
        table: dict[str, str] = {}
        if not adapter.supports_system:
            user, table = adapter.prepare_text(
                encoded, self.cfg.tgt_lang, retry=previous is not None
            )
            if adapter.max_tokens_cap is not None:
                max_tokens = min(
                    self.cfg.max_tokens,
                    adapter.max_tokens_cap,
                    max(300, len(text) + 150),
                )
        elif previous is not None:
            user = _make_repair_user(self.chunk, encoded, *previous, cfg=self.cfg)
        else:
            user = self.cfg.source_message([self.chunk], encoded)
        raw = await self.invoke(user=user, max_tokens=max_tokens)
        if raw is None:
            return None
        if not adapter.supports_system:
            restored = adapter.restore_text(raw, table)
            if restored is None:
                return "", "temporary TeX marker mismatch", []
            raw = restored
        fin = finalize_translation(
            self.chunk,
            raw,
            src_text=text,
            core_text=core,
            audit_src=encoded,
            repair_fn=self.repair_fn,
            validate_fn=self.validator,
            use_sent_groups=self.use_sent_groups,
            sent_spans=sent_spans,
        )
        if record_meta:
            self.sent_groups = fin.sent_groups
            self.veto_checked = fin.veto_checked
        return fin.translation, fin.error, fin.warnings

    async def invoke(
        self,
        *,
        user: str,
        max_tokens: int | None = None,
        response_format: dict[str, str] | None = None,
    ) -> str | None:
        """在单块上限与全局 ``BudgetGuard`` 双重约束下执行一次热前缀调用。"""
        if self.calls_left < 1:
            return None
        if not self.budget.try_consume():
            self.budget_hit = True
            return None
        self.calls_made += 1
        async with self.slots:
            return await call_translator(
                self.translator,
                system="" if self.translation_only else self.prefix.system,
                user=user,
                temperature=self.cfg.temperature,
                max_tokens=max_tokens
                if max_tokens is not None
                else self.cfg.max_tokens,
                response_format=response_format,
                prompt_cache_key=None
                if self.translation_only
                else self.prefix.cache_key,
            )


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
        c.kind,
        "repair",
        src_lang=cfg.src_lang,
        tgt_lang=cfg.tgt_lang,
        prompt_domain=cfg.prompt_domain,
    )
    ctx_parts: list[str] = []
    val_ctx = prompts.render_value_context(c.ph_fragments or {}).strip()
    if val_ctx:
        ctx_parts.append(val_ctx)
    ctx_parts.append(f"[previous_validation_error]\n{err}")
    if prev_zh and "same_source" not in err and prev_zh.strip() != c.content.strip():
        ctx_parts.append(f"[previous_translation]\n{prev_zh}")
    return prompts.compose_user_message(
        f"{c.kind} | repair",
        directive,
        encoded,
        context="\n\n".join(ctx_parts),
    )


async def _bisect_pair_concurrent(  # noqa: PLR0913 -- 对称子预算并发二分公共入口
    ctx: _ChunkCtx,
    left: str,
    sep: str,
    right: str,
    *,
    depth: int,
    max_depth: int,
    on_trunc_only: bool,
    half_cap: int,
) -> tuple[str | None, str]:
    """为左右半段分配互不抢额的对称配额 ``half_cap`` 并经 ``asyncio.gather`` 并发翻译。"""
    (l_zh, l_err, l_w), (r_zh, r_err, r_w) = await asyncio.gather(
        _translate_piece_recursive(
            ctx,
            left,
            depth=depth,
            max_depth=max_depth,
            on_trunc_only=on_trunc_only,
            allowance=half_cap,
        ),
        _translate_piece_recursive(
            ctx,
            right,
            depth=depth,
            max_depth=max_depth,
            on_trunc_only=on_trunc_only,
            allowance=half_cap,
        ),
    )
    ctx.warnings.extend(l_w)
    ctx.warnings.extend(r_w)
    if l_zh is not None and r_zh is not None:
        return f"{l_zh}{sep}{r_zh}", ""
    return None, l_err or r_err or "bisect half failed"


async def _try_16k_fallback(
    ctx: _ChunkCtx,
    text: str,
    *,
    allowance: int | None = None,
    record_meta: bool = True,
) -> tuple[str | None, str, list[str]]:
    """不可二分（或达最大深度/余量不足）时的单次 ``SINGLE_TRUNC_FALLBACK_MAX_TOKENS`` 兜底。"""
    fallback_toks = max(ctx.cfg.max_tokens, SINGLE_TRUNC_FALLBACK_MAX_TOKENS)
    if (
        ctx.translation_only
        or fallback_toks <= ctx.cfg.max_tokens
        or not ctx.can_call(1)
        or (allowance is not None and allowance < 1)
    ):
        return None, "length truncated", []
    try:
        answer = await ctx.translate_text(
            text, max_tokens=fallback_toks, record_meta=record_meta
        )
    except LengthTruncatedError as e:
        return None, str(e), []
    if answer is None:
        return None, "budget exhausted", []
    zh, err, w = answer
    return (zh, "", w) if not err else (None, err, [])


async def _translate_piece_recursive(  # noqa: PLR0913 -- 递归并发二分参数面
    ctx: _ChunkCtx,
    text: str,
    *,
    depth: int,
    max_depth: int,
    on_trunc_only: bool,
    allowance: int,
) -> tuple[str | None, str, list[str]]:
    """递归按句并发二分翻译片段（受分支独立 ``allowance`` 与 ``max_depth`` 双重约束）。"""
    if allowance < 1:
        return None, "budget exhausted", []
    remaining_allowance = allowance - 1
    allow_ws = False
    err = ""
    try:
        answer = await ctx.translate_text(text, record_meta=False)
    except LengthTruncatedError:
        allow_ws = True
        err = "length truncated"
    else:
        if answer is None:
            return None, "budget exhausted", []
        zh, err, w = answer
        if not err:
            return zh, "", w

    if (
        (allow_ws or not on_trunc_only)
        and depth < max_depth
        and (parts := bisect_text(text, allow_whitespace_fallback=allow_ws))
        and (avail := min(remaining_allowance, ctx.calls_left, ctx.budget.remaining))
        >= 2  # noqa: PLR2004 -- 左右各至少 1 次调用
    ):
        left, sep, right = parts
        merged, b_err = await _bisect_pair_concurrent(
            ctx,
            left,
            sep,
            right,
            depth=depth + 1,
            max_depth=max_depth,
            on_trunc_only=on_trunc_only,
            half_cap=avail // 2,
        )
        return merged, b_err, []
    if allow_ws:
        return await _try_16k_fallback(
            ctx, text, allowance=remaining_allowance, record_meta=False
        )
    return None, err, []


async def _recover_k1_truncation(
    ctx: _ChunkCtx,
) -> tuple[str | None, str, str]:
    """``K==1`` 截断恢复：优先按句并发二分（最大深度 2，对称配额），不可分时单次抬至 16384。"""
    src = ctx.chunk.content
    with usage_stage("retry"):
        avail = min(ctx.calls_left, ctx.budget.remaining)
        if (parts := bisect_text(src, allow_whitespace_fallback=True)) and avail >= 2:  # noqa: PLR2004
            left, sep, right = parts
            merged, b_err = await _bisect_pair_concurrent(
                ctx,
                left,
                sep,
                right,
                depth=1,
                max_depth=MAX_BISECT_DEPTH,
                on_trunc_only=True,
                half_cap=avail // 2,
            )
            if merged is None:
                return None, "", b_err or "k1 bisect failed"
            combined, err, w = assess_answer(
                src, merged, repair_fn=ctx.repair_fn, validate_fn=ctx.validator
            )
            if not err:
                ctx.warnings.extend(w)
                ctx.warnings.append("k1 truncation rescued via sentence bisect")
                return combined, "partial", ""
            return None, "", err

        # 不可切分时仅通用模型可追加输出预算。
        if ctx.translation_only or not ctx.can_call(1):
            reason = (
                "length truncated"
                if ctx.translation_only
                else "budget exhausted on k1 truncation"
            )
            return None, "", reason
        zh, err, w = await _try_16k_fallback(ctx, src, record_meta=True)
        if zh is not None:
            fallback_toks = max(ctx.cfg.max_tokens, SINGLE_TRUNC_FALLBACK_MAX_TOKENS)
            ctx.warnings.extend(w)
            ctx.warnings.append(
                f"k1 unsplittable truncation rescued via max_tokens={fallback_toks}"
            )
            return zh, "ok", ""
        return None, "", err


async def _try_hot_slots(  # noqa: C901, PLR0911 -- 单轮热前缀 slots 组装与校验
    ctx: _ChunkCtx, encoded: str, *, lock_tex: bool
) -> str | None:
    """热前缀 1 轮 ``slots`` JSON 兜底（共享同一 ``prefix.system`` 与 ``cache_key``）。"""
    slots, seq = _make_slots(encoded, lock_tex=lock_tex)
    values = (
        {} if lock_tex else prompts.truncate_value_frags(ctx.chunk.ph_fragments or {})
    )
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
        prompt_domain=ctx.cfg.prompt_domain,
    )
    translated: dict[str, str] = {}
    for i in range(0, len(keys), SLOTS_PER_BATCH):
        group = {k: slots[k] for k in keys[i : i + SLOTS_PER_BATCH]}
        user_obj = _slots_user_obj(group, cfg=ctx.cfg, values=values)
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
            if lock_tex and _TEX_BOUNDARY.search(val):
                return None
            translated[sid] = val

    assembled = _assemble_slots(seq, translated)
    candidate, err, w = assess_answer(
        ctx.chunk.content,
        assembled,
        repair_fn=ctx.repair_fn,
        validate_fn=ctx.validator,
    )
    if err:
        ctx.warnings.append(f"slots assembled but still invalid: {err}")
        return None
    ctx.veto_checked = ctx.validator is pair_feedback and candidate == assembled
    ctx.warnings.extend(w)
    ctx.warnings.append("slots fallback path rescued")
    return candidate


async def _try_hot_repair(
    ctx: _ChunkCtx, prev_zh: str, prev_err: str
) -> tuple[ChunkResult | None, str, str]:
    """第 1 阶段修复：热前缀带错重试（附 ``render_value_context``）。"""
    if not ctx.can_call(1):
        return None, prev_zh, prev_err
    try:
        repaired = await ctx.translate_text(
            ctx.chunk.content, previous=(prev_zh, prev_err)
        )
    except LengthTruncatedError:
        ctx.warnings.append("repair truncated")
        return None, prev_zh, prev_err
    if repaired is None:
        return None, prev_zh, prev_err
    zh1, err1, w1 = repaired
    if not err1:
        ctx.warnings.extend(w1)
        return ctx.result(zh1, "ok", veto_checked=ctx.veto_checked), zh1, ""
    ctx.warnings.append(f"repair failed: {err1}")
    return None, zh1, err1


async def _try_bisect_repair(
    ctx: _ChunkCtx, prev_zh: str, prev_err: str
) -> tuple[ChunkResult | None, str, str]:
    """第 2 阶段修复：按句并发二分（深度 1，左右对称配额各 1 次）。"""
    if not ctx.can_call(2) or not (
        parts := bisect_text(ctx.chunk.content, allow_whitespace_fallback=False)
    ):
        return None, prev_zh, prev_err
    left, sep, right = parts
    merged, piece_err = await _bisect_pair_concurrent(
        ctx,
        left,
        sep,
        right,
        depth=1,
        max_depth=_VALIDATION_BISECT_DEPTH,
        on_trunc_only=False,
        half_cap=1,
    )
    if merged is None:
        ctx.warnings.append(f"sentence-bisect failed: {piece_err or 'piece error'}")
        return None, prev_zh, prev_err
    cand, b_err, b_w = assess_answer(
        ctx.chunk.content,
        merged,
        repair_fn=ctx.repair_fn,
        validate_fn=ctx.validator,
    )
    if not b_err:
        ctx.warnings.extend(b_w)
        ctx.warnings.append("sentence-bisect repair rescued")
        return (
            ctx.result(
                cand,
                "partial",
                veto_checked=(ctx.validator is pair_feedback and cand == merged),
            ),
            cand,
            "",
        )
    ctx.warnings.append(f"sentence-bisect failed: {b_err}")
    return None, cand, b_err


async def _run_initial_attempt(
    ctx: _ChunkCtx,
) -> tuple[ChunkResult | None, str, str]:
    """执行首轮单块调用；截断时转 ``_recover_k1_truncation``。"""
    src = ctx.chunk.content
    try:
        with usage_stage("translate"):
            first = await ctx.translate_text(src)
    except LengthTruncatedError as e:
        zh_k1, status_k1, err_k1 = await _recover_k1_truncation(ctx)
        if zh_k1 is not None:
            return (
                ctx.result(
                    zh_k1,
                    status_k1,
                    sent_groups=ctx.sent_groups if status_k1 == "ok" else None,
                    veto_checked=ctx.veto_checked if status_k1 == "ok" else False,
                ),
                "",
                "",
            )
        ctx.warnings.append(f"k1 truncation exhausted: {err_k1 or e}")
        return ctx.result(src, "fault", error_kind="provider"), "", ""
    if first is None:
        ctx.warnings.append("budget_guard_exceeded: fallback to original")
        return ctx.result(src, "fault", error_kind="validate"), "", ""
    zh0, err0, w0 = first
    if not err0:
        ctx.warnings.extend(w0)
        return (
            ctx.result(
                zh0, "ok", sent_groups=ctx.sent_groups, veto_checked=ctx.veto_checked
            ),
            "",
            "",
        )
    return None, zh0, err0


async def _try_slots_repair(ctx: _ChunkCtx, *, lock_tex: bool) -> ChunkResult | None:
    encoded = placeholders.encode_newlines(ctx.chunk.content)[0]
    if (zh := await _try_hot_slots(ctx, encoded, lock_tex=lock_tex)) is None:
        return None
    return ctx.result(zh, "partial", veto_checked=ctx.veto_checked)


async def translate_or_repair_chunk(  # noqa: PLR0913 -- 有界单块状态机入口
    c: ChunkIn,
    *,
    translator: Translator,
    slots: asyncio.Semaphore,
    prefix: PaperPromptPrefix,
    cfg: PipelineConfig,
    validator: Callable[[str, str], str],
    repair_fn: Callable[[str, str], tuple[str, list[str]]] | None,
    budget: BudgetGuard,
    batch_id: str = "",
    initial_failure: tuple[str, str] | None = None,
) -> ChunkResult:
    """KV 温热的有界单块翻译/修复入口（每块 ≤5 次调用，保 ``slots`` 可达）。"""
    ctx = _ChunkCtx(
        chunk=c,
        translator=translator,
        slots=slots,
        prefix=prefix,
        cfg=cfg,
        validator=validator,
        repair_fn=repair_fn,
        budget=budget,
        batch_id=batch_id,
    )
    if initial_failure is not None:
        prev_zh, prev_err = initial_failure
    else:
        initial_res, prev_zh, prev_err = await _run_initial_attempt(ctx)
        if initial_res is not None:
            return initial_res

    slots_first = not ctx.translation_only and "[[VERB_" in c.content
    with usage_stage("retry"):
        if slots_first and (res := await _try_slots_repair(ctx, lock_tex=True)):
            return res
        res, prev_zh, prev_err = await _try_hot_repair(ctx, prev_zh, prev_err)
        if res is not None:
            return res
        res, prev_zh, prev_err = await _try_bisect_repair(ctx, prev_zh, prev_err)
        if res is not None:
            return res
        if (
            not ctx.translation_only
            and not slots_first
            and (res := await _try_slots_repair(ctx, lock_tex=False))
        ):
            return res

    if ctx.budget_hit:
        ctx.warnings.append("budget_guard_exceeded: fallback to original")
    if prev_zh:
        ctx.warnings.append(f"best-effort zh (unspliced): {prev_zh[:200]}")
    ctx.warnings.append("all repair stages exhausted → fallback to original")
    return ctx.result(c.content, "fault", error_kind="validate")
