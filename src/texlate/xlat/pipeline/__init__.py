"""翻译编排骨架（扁平静态导出）。"""

from __future__ import annotations

from texlate.core.models import ChunkIn
from texlate.xlat.authgate import AuthGate, AuthTrippedError
from texlate.xlat.mock import MOCK_ZH, MockTranslator, _mock_translate_text
from texlate.xlat.pipeline.ledger import _FatalLedger
from texlate.xlat.pipeline.repair import (
    MAX_REPAIR_CALLS_PER_CHUNK,
    BudgetGuard,
)
from texlate.xlat.pipeline.runner import XlatPipeline
from texlate.xlat.pipeline.translator import (
    GatewayTranslator,
    Translator,
)
from texlate.xlat.pipeline.types import (
    PAPER_CTX_MAX_CHARS,
    SINGLE_TRUNC_FALLBACK_MAX_TOKENS,
    TRANSLATE_MAX_TOKENS,
    ChunkResult,
    PipelineConfig,
    chunk_to_in,
)
from texlate.xlat.retry import (
    RetryPolicy,
    bare_token_audit,
)
from texlate.xlat.state import ChunkRecord
from texlate.xlat.validate.veto import VETO_NETS, apply_veto, has_veto

__all__ = [
    "MAX_REPAIR_CALLS_PER_CHUNK",
    "MOCK_ZH",
    "PAPER_CTX_MAX_CHARS",
    "SINGLE_TRUNC_FALLBACK_MAX_TOKENS",
    "TRANSLATE_MAX_TOKENS",
    "VETO_NETS",
    "AuthGate",
    "AuthTrippedError",
    "BudgetGuard",
    "ChunkIn",
    "ChunkRecord",
    "ChunkResult",
    "GatewayTranslator",
    "MockTranslator",
    "PipelineConfig",
    "RetryPolicy",
    "Translator",
    "XlatPipeline",
    "_FatalLedger",
    "_mock_translate_text",
    "apply_veto",
    "bare_token_audit",
    "chunk_to_in",
    "has_veto",
]
