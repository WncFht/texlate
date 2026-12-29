"""翻译编排数据契约：常量、``ChunkResult`` 与 ``PipelineConfig``。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.core.sent_split import normalize_sent_groups
from texlate.llm.gateway.client import REASONING_MIN_MAX_TOKENS
from texlate.llm.protocol import prompts
from texlate.llm.protocol.batch import (
    BATCH_MAX_CHARS,
    BATCH_MAX_ITEMS,
    BATCH_MIN_CHARS,
    CHUNK_HARD_LIMIT,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from texlate.core.models import ChunkIn

TRANSLATE_TEMPERATURE = 0.2
TRANSLATE_MAX_TOKENS = REASONING_MIN_MAX_TOKENS
#: K==1 不可分单块截断时的兜底输出预算
SINGLE_TRUNC_FALLBACK_MAX_TOKENS = 16384
DEFAULT_CONCURRENCY = 10
PAPER_CTX_MAX_CHARS = prompts.PAPER_CTX_MAX_CHARS


@dataclass
class ChunkResult:
    """译文输出与 ``state.jsonl`` 落盘统一记录。``status``: ok | skipped | fault | partial。"""

    chunk_id: str
    source: str
    translation: str
    kind: str = "para"
    status: str = "ok"
    batched: bool = False
    batch_id: str = ""
    skip_reason: str = ""
    attempts: int = 0
    warnings: list[str] = field(default_factory=list)
    error_kind: str = ""
    sent_groups: list[list[int]] | None = None
    _auth_recorded: bool = field(default=False, repr=False, compare=False, init=False)
    _veto_checked: bool = field(default=False, repr=False, compare=False, init=False)

    @property
    def fell_back(self) -> bool:
        """是否已回退原文（``skipped``，或 ``fault`` 且回退原文并带 ``skip_reason``）。"""
        return self.status == "skipped" or (
            self.status == "fault"
            and self.translation == self.source
            and bool(self.skip_reason)
        )

    @classmethod
    def from_dict(cls, r: dict[str, Any]) -> ChunkResult:
        """从 ``state.jsonl`` dict 还原（兼容历史 ``skipped`` 键）；坏字段直接抛错交由调用方隔离。"""
        status = str(r.get("status", "ok"))
        if r.get("skipped") and status == "ok":
            status = "skipped"
        return cls(
            chunk_id=str(r["chunk_id"]),
            source=str(r.get("source", "")),
            translation=str(r.get("translation", "")),
            kind=str(r.get("kind", "para")),
            status=status,
            batched=bool(r.get("batched", False)),
            batch_id=str(r.get("batch_id") or ""),
            skip_reason=str(r.get("skip_reason", "")),
            attempts=int(r.get("attempts", 0)),
            warnings=list(r.get("warnings") or []),
            error_kind=str(r.get("error_kind") or ""),
            sent_groups=normalize_sent_groups(r.get("sent_groups")),
        )

    def as_dict(self) -> dict[str, Any]:
        """→ ``state.jsonl`` chunk 记录 dict（``record()`` 落盘形态的唯一出处）。"""
        out: dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "source": self.source,
            "translation": self.translation,
            "status": self.status,
            "kind": self.kind,
            "batched": self.batched,
            "batch_id": self.batch_id or None,
            "skipped": self.fell_back,
            "skip_reason": self.skip_reason,
            "attempts": self.attempts,
            "warnings": self.warnings,
            "error_kind": self.error_kind,
        }
        if self.sent_groups is not None:
            out["sent_groups"] = self.sent_groups
        return out


@dataclass
class PipelineConfig:
    """翻译管线编排参数。"""

    concurrency: int = DEFAULT_CONCURRENCY
    batch_max_chars: int = BATCH_MAX_CHARS
    batch_max_items: int = BATCH_MAX_ITEMS
    batch_min_chars: int = BATCH_MIN_CHARS
    hard_limit: int = CHUNK_HARD_LIMIT
    temperature: float = TRANSLATE_TEMPERATURE
    max_tokens: int = TRANSLATE_MAX_TOKENS
    src_lang: str = "English"
    tgt_lang: str = "Chinese"
    prompt_domain: prompts.PromptDomain = "latex"
    #: 连续 auth-fail 熔断阈值（≤0 不熔断）
    auth_fail_threshold: int = 3
    #: 调用方须自行 memoize，否则续跑会重抽
    auto_glossary_fn: Callable[[list[str]], Awaitable[dict[str, str]]] | None = None
    max_calls: int | None = None
    context_guidance: bool = True

    def __post_init__(self) -> None:
        """数值钳位：0/负并发会饿死 worker 让 queue.join 死等；hard_limit<1 让 split 死循环。"""
        self.concurrency = max(1, self.concurrency)
        self.hard_limit = max(1, self.hard_limit)
        if self.max_calls is not None:
            self.max_calls = max(1, self.max_calls)

    def source_message(self, members: list[ChunkIn], body: str) -> str:
        """首译和拆分重试使用同一协议。单项的 body 可能只是原段的一部分。"""
        kind = members[0].kind
        proto = "single" if len(members) == 1 else "batch"
        directive = prompts.mode_directive(
            kind,
            proto,
            src_lang=self.src_lang,
            tgt_lang=self.tgt_lang,
            prompt_domain=self.prompt_domain,
        )
        context = ""
        if self.context_guidance and self.prompt_domain == "latex":
            context = prompts.binding_hints(
                (body if proto == "single" else c.content, c.ph_fragments)
                for c in members
            )
        return prompts.compose_user_message(
            f"{kind} | {proto}", directive, body, context=context
        )
