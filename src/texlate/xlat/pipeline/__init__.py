"""翻译编排骨架（扁平静态导出）。"""

from __future__ import annotations

import logging

from texlate.core.models import ChunkIn
from texlate.core.nets import JSON_FENCE_RX
from texlate.xlat import placeholders, prompts
from texlate.xlat._errors import HTTP_UNAUTHORIZED
from texlate.xlat.authgate import AuthGate, AuthTrippedError, _kind_of
from texlate.xlat.batch import (
    BATCH_MAX_CHARS,
    BATCH_MAX_ITEMS,
    BATCH_MIN_CHARS,
    CHUNK_HARD_LIMIT,
    encode_batch_members,
    pack_batches,
    parse_batch_response,
    split_long_chunk,
)
from texlate.xlat.client import (
    REASONING_MIN_MAX_TOKENS,
    ChatClient,
    ChatError,
    ChatOptions,
    LengthTruncatedError,
)
from texlate.xlat.mock import MOCK_ZH, MockTranslator, _mock_translate_text
from texlate.xlat.pipeline.ledger import _FatalLedger
from texlate.xlat.pipeline.repair import (
    MAX_BISECT_DEPTH,
    MAX_REPAIR_CALLS_PER_CHUNK,
    BudgetGuard,
    _slots_user_obj,
    bisect_text,
    translate_or_repair_chunk,
)
from texlate.xlat.pipeline.runner import WorkItem, XlatPipeline
from texlate.xlat.pipeline.translator import (
    _C0_RX,
    GatewayTranslator,
    Translator,
    _strip_json_fence,
    call_translator,
)
from texlate.xlat.pipeline.types import (
    DEFAULT_CONCURRENCY,
    PAPER_CTX_MAX_CHARS,
    SINGLE_TRUNC_FALLBACK_MAX_TOKENS,
    TRANSLATE_MAX_TOKENS,
    TRANSLATE_TEMPERATURE,
    ChunkResult,
    PipelineConfig,
    chunk_to_in,
)
from texlate.xlat.prompts import PaperPromptPrefix
from texlate.xlat.retry import (
    RetryPolicy,
    assess_answer,
    bare_token_audit,
    call_with_backoff,
    translate_with_ladder,
)
from texlate.xlat.state import ChunkRecord, StateStore, segment_key
from texlate.xlat.validate.veto import VETO_NETS, apply_veto, check_veto, has_veto

log = logging.getLogger(__name__)

__all__ = [
    "BATCH_MAX_CHARS",
    "BATCH_MAX_ITEMS",
    "BATCH_MIN_CHARS",
    "CHUNK_HARD_LIMIT",
    "DEFAULT_CONCURRENCY",
    "HTTP_UNAUTHORIZED",
    "JSON_FENCE_RX",
    "MAX_BISECT_DEPTH",
    "MAX_REPAIR_CALLS_PER_CHUNK",
    "MOCK_ZH",
    "PAPER_CTX_MAX_CHARS",
    "REASONING_MIN_MAX_TOKENS",
    "SINGLE_TRUNC_FALLBACK_MAX_TOKENS",
    "TRANSLATE_MAX_TOKENS",
    "TRANSLATE_TEMPERATURE",
    "VETO_NETS",
    "_C0_RX",
    "AuthGate",
    "AuthTrippedError",
    "BudgetGuard",
    "ChatClient",
    "ChatError",
    "ChatOptions",
    "ChunkIn",
    "ChunkRecord",
    "ChunkResult",
    "GatewayTranslator",
    "LengthTruncatedError",
    "MockTranslator",
    "PaperPromptPrefix",
    "PipelineConfig",
    "RetryPolicy",
    "StateStore",
    "Translator",
    "WorkItem",
    "XlatPipeline",
    "_FatalLedger",
    "_kind_of",
    "_mock_translate_text",
    "_slots_user_obj",
    "_strip_json_fence",
    "apply_veto",
    "assess_answer",
    "bare_token_audit",
    "bisect_text",
    "call_translator",
    "call_with_backoff",
    "check_veto",
    "chunk_to_in",
    "encode_batch_members",
    "has_veto",
    "pack_batches",
    "parse_batch_response",
    "placeholders",
    "prompts",
    "segment_key",
    "split_long_chunk",
    "translate_or_repair_chunk",
    "translate_with_ladder",
]
