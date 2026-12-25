"""翻译编排骨架（静态导出，无 PEP 562 门面）。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from texlate.core.models import ChunkIn
from texlate.core.nets import JSON_FENCE_RX
from texlate.xlat import placeholders, prompts
from texlate.xlat.authgate import AuthGate, AuthTrippedError, _kind_of
from texlate.xlat.batch import (
    BATCH_MAX_CHARS,
    BATCH_MAX_ITEMS,
    BATCH_MIN_CHARS,
    CHUNK_HARD_LIMIT,
    batch_member_overhead,
    encode_batch_members,
    pack_batches,
    parse_batch_response,
    split_long_chunk,
)
from texlate.xlat.client import (
    HTTP_UNAUTHORIZED,
    REASONING_MIN_MAX_TOKENS,
    ChatClient,
    ChatError,
    ChatOptions,
    LengthTruncatedError,
)
from texlate.xlat.intercept import (
    _INTERCEPT_NETS,
    _intercept_bare_cs,
    _intercept_dangerous_cs,
    _intercept_leftover_ph,
    _intercept_ph_in_cs,
    _intercept_residual_en,
    _interceptable,
)
from texlate.xlat.mock import MOCK_ZH, MockTranslator, _mock_translate_text
from texlate.xlat.retry import (
    RetryPolicy,
    assess_answer,
    bare_token_audit,
    call_with_backoff,
    translate_with_ladder,
)
from texlate.xlat.state import ChunkRecord, StateStore, segment_key

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.xlat.intercept import _InterceptNet

log = logging.getLogger(__name__)


def _net_apply_fn(net: _InterceptNet) -> Callable[[ChunkResult], None]:
    """``net`` 的模块级 apply 包装函（``_intercept_<name>`` 词根约定）。"""
    return globals()[f"_intercept_{net.name}"]


# 以下子叶中 ``single`` / ``ledger`` 依赖 ``_net_apply_fn``，故在函数定义后再静态导入。
from texlate.xlat.pipeline.batch import _merged_value_frags, _XlatBatch  # noqa: E402
from texlate.xlat.pipeline.ledger import _FatalLedger, _XlatLedger  # noqa: E402
from texlate.xlat.pipeline.materialize import _XlatMaterialize  # noqa: E402
from texlate.xlat.pipeline.orch import WorkItem, XlatPipeline, _XlatOrch  # noqa: E402
from texlate.xlat.pipeline.single import _slots_user_obj, _XlatSingle  # noqa: E402
from texlate.xlat.pipeline.translator import (  # noqa: E402
    _C0_RX,
    GatewayTranslator,
    Translator,
    _strip_json_fence,
)
from texlate.xlat.pipeline.types import (  # noqa: E402
    DEFAULT_CONCURRENCY,
    LENGTH_RETRY_MAX_TOKENS,
    PAPER_CTX_MAX_CHARS,
    TRANSLATE_MAX_TOKENS,
    TRANSLATE_TEMPERATURE,
    ChunkResult,
    PipelineConfig,
    chunk_to_in,
)

__all__ = [
    "BATCH_MAX_CHARS",
    "BATCH_MAX_ITEMS",
    "BATCH_MIN_CHARS",
    "CHUNK_HARD_LIMIT",
    "DEFAULT_CONCURRENCY",
    "HTTP_UNAUTHORIZED",
    "JSON_FENCE_RX",
    "LENGTH_RETRY_MAX_TOKENS",
    "MOCK_ZH",
    "PAPER_CTX_MAX_CHARS",
    "REASONING_MIN_MAX_TOKENS",
    "TRANSLATE_MAX_TOKENS",
    "TRANSLATE_TEMPERATURE",
    "_C0_RX",
    "_INTERCEPT_NETS",
    "AuthGate",
    "AuthTrippedError",
    "ChatClient",
    "ChatError",
    "ChatOptions",
    "ChunkIn",
    "ChunkRecord",
    "ChunkResult",
    "GatewayTranslator",
    "LengthTruncatedError",
    "MockTranslator",
    "PipelineConfig",
    "RetryPolicy",
    "StateStore",
    "Translator",
    "WorkItem",
    "XlatPipeline",
    "_FatalLedger",
    "_XlatBatch",
    "_XlatLedger",
    "_XlatMaterialize",
    "_XlatOrch",
    "_XlatSingle",
    "_intercept_bare_cs",
    "_intercept_dangerous_cs",
    "_intercept_leftover_ph",
    "_intercept_ph_in_cs",
    "_intercept_residual_en",
    "_interceptable",
    "_kind_of",
    "_merged_value_frags",
    "_mock_translate_text",
    "_net_apply_fn",
    "_slots_user_obj",
    "_strip_json_fence",
    "assess_answer",
    "bare_token_audit",
    "batch_member_overhead",
    "call_with_backoff",
    "chunk_to_in",
    "encode_batch_members",
    "pack_batches",
    "parse_batch_response",
    "placeholders",
    "prompts",
    "segment_key",
    "split_long_chunk",
    "translate_with_ladder",
]
