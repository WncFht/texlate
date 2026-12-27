"""渠道异步两阶段行为探针与上游模型目录发现。

- 第一阶段（``discover_models`` / ``_stage1_probe``）：调用 ``list_models`` 检测
  端点可达性、鉴权状态与可用模型清单。
- 第二阶段（``probe_channel``）：按并发上限逐模型发起翻译探句，校验占位符
  完整保留与中文输出质量；所有异常均归类为可读 verdict 并脱敏。
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Literal

import httpx

from texlate.channels.schema import (
    MAX_MODELS_PER_CHANNEL,
    DiscoverModelsResponse,
    ModelEntry,
    ModelProbeResult,
    ModelProbeVerdict,
    ProbeReport,
    Stage1ProbeResult,
    key_fingerprint,
    local_model_name,
    wire_model,
)
from texlate.core.logging import scrub
from texlate.core.text import CJK_RX
from texlate.xlat.client import (
    REASONING_MIN_MAX_TOKENS,
    AuthError,
    ChatClient,
    ChatError,
    ChatOptions,
    ContentFilterError,
    EmptyContentError,
    EndpointNotFoundError,
    LengthTruncatedError,
    MalformedResponseError,
    RetryableHTTPError,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

#: 占位符完整性探句：三处 ``[[X_N]]`` 占位符必须原样保留在译文中。
PROBE_SENTENCE: Final = (
    "Translate the following English sentence into Simplified Chinese. "
    "Output the translation only and preserve every [[X_N]] placeholder "
    "byte-identically.\n\n"
    "The [[MATH_1]] norm satisfies [[MATH_2]] \\le 1; see [[CITE_1]]."
)
#: 探针超时与 token 预算与生产翻译路径对齐。
DIRECTORY_TIMEOUT_S: Final = 8
MODEL_TIMEOUT_S: Final = 25
PROBE_TIMEOUT: Final = httpx.Timeout(MODEL_TIMEOUT_S, connect=8.0)
PROBE_MAX_TOKENS: Final = REASONING_MIN_MAX_TOKENS
_PROBE_CONCURRENCY: Final = 4
_PROBE_TOKENS: Final = ("[[MATH_1]]", "[[MATH_2]]", "[[CITE_1]]")
#: 第一阶段模型目录截断上限。
_STAGE1_MODELS_MAX: Final = 50
#: 第一阶段命中以下状态时跳过第二阶段（模型全部记为 ``skipped``）。
_STAGE2_SKIP: Final = frozenset({"auth_failed", "unreachable", "timeout"})
_DETAIL_MAX_LEN: Final = 300


def _red(text: str, api_key: str) -> str:
    """对错误详情执行脱敏并截断长度。"""
    return scrub(text, api_key)[:_DETAIL_MAX_LEN]


def _transport_verdict(e: ChatError) -> Literal["timeout", "unreachable"]:
    """将网络传输错误细分为超时或不可达。"""
    text = str(e).lower()
    return "timeout" if "timed out" in text or "timeout" in text else "unreachable"


def _truncated_verdict(
    e: LengthTruncatedError, detail: str
) -> tuple[ModelProbeVerdict, str]:
    """根据 ``LengthTruncatedError.partial_content`` 评估探句质量。"""
    partial = e.partial_content or ""
    if not partial.strip():
        return "empty", detail
    verdict = _content_verdict(partial)
    if verdict == "usable":
        return (
            "usable",
            f"finish=length（{PROBE_MAX_TOKENS}tok 截断——探句短，仍判 usable）",
        )
    return verdict, detail


def _probe_error_verdict(e: Exception, api_key: str) -> tuple[ModelProbeVerdict, str]:
    """将第二阶段异常映射为 ``(verdict, detail)``。

    显式分类 ``EmptyContentError`` 与 ``LengthTruncatedError``：截断时按
    ``partial_content`` 评估探句质量（短探句保住占位符与中文仍判 ``usable``
    并附截断说明），避免被误报为 ``http_error``。
    """
    raw = str(e) if isinstance(e, ChatError) else f"{type(e).__name__}: {e}"
    detail = _red(raw, api_key)
    if isinstance(e, ContentFilterError):
        return "refused", detail
    if isinstance(e, AuthError):
        return "auth_failed", detail
    if isinstance(e, EmptyContentError):
        return "empty", detail
    if isinstance(e, LengthTruncatedError):
        return _truncated_verdict(e, detail)
    if isinstance(e, RetryableHTTPError) and e.status < 0:
        return _transport_verdict(e), detail
    return "http_error", detail


def _content_verdict(content: str) -> ModelProbeVerdict:
    """判定第二阶段回复质量：空响应 → 占位符缺失 → 无中文 → usable。"""
    if not content.strip():
        return "empty"
    if any(content.count(tok) != 1 for tok in _PROBE_TOKENS):
        return "placeholder_lost"
    if not CJK_RX.search(content):
        return "no_cjk"
    return "usable"


async def _stage1_probe(
    client: ChatClient, api_key: str
) -> tuple[Stage1ProbeResult, set[str] | None]:
    """第一阶段 ``list_models`` 探测，返回结果与线上全量模型集合。"""
    try:
        async with asyncio.timeout(DIRECTORY_TIMEOUT_S):
            ids = await client.list_models()
    except AuthError as e:
        return Stage1ProbeResult(
            verdict="auth_failed", detail=_red(str(e), api_key)
        ), None
    except (EndpointNotFoundError, MalformedResponseError) as e:
        return Stage1ProbeResult(
            verdict="no_models_dir", detail=_red(str(e), api_key)
        ), None
    except RetryableHTTPError as e:
        verdict = _transport_verdict(e) if e.status < 0 else "http_error"
        return Stage1ProbeResult(verdict=verdict, detail=_red(str(e), api_key)), None
    except ChatError as e:
        return Stage1ProbeResult(
            verdict="http_error", detail=_red(str(e), api_key)
        ), None
    except Exception as e:  # noqa: BLE001 -- 探针对任意失败返回 verdict 不抛出
        return Stage1ProbeResult(
            verdict="timeout" if isinstance(e, TimeoutError) else "unreachable",
            detail=_red(f"{type(e).__name__}: {e}", api_key),
        ), None
    return (
        Stage1ProbeResult(
            verdict="ok",
            models=ids[:_STAGE1_MODELS_MAX],
            detail="",
        ),
        set(ids),
    )


async def _probe_model_chat(
    client: ChatClient,
    uid: str,
    listed: set[str] | None,
    *,
    reasoning_effort: str = "",
) -> ModelProbeResult:
    """第二阶段单模型行为探测（遵循模型 ``reasoning_effort``，非思考模式使用 ``temperature=0.1``）。"""
    t0 = time.monotonic()
    detail = ""
    sample = ""
    effort = (reasoning_effort or "").strip().lower()
    temperature = None if effort not in ("", "none") else 0.1
    try:
        async with asyncio.timeout(MODEL_TIMEOUT_S):
            r = await client.probe_chat(
                uid,
                [{"role": "user", "content": PROBE_SENTENCE}],
                ChatOptions(
                    temperature=temperature,
                    max_tokens=PROBE_MAX_TOKENS,
                    reasoning_effort=effort,
                ),
                req_timeout=PROBE_TIMEOUT,
            )
    except TimeoutError:
        verdict = "timeout"
    except Exception as e:  # noqa: BLE001 -- 探针对任意失败返回 verdict 不抛出
        verdict, detail = _probe_error_verdict(e, client.api_key)
    else:
        verdict = _content_verdict(r.content)
        sample = _red(r.content, client.api_key)
        if r.finish_reason == "length" and verdict == "usable":
            detail = f"finish=length（{PROBE_MAX_TOKENS}tok 截断——探句短，仍判 usable）"
    return ModelProbeResult(
        verdict=verdict,
        at=datetime.now(UTC).isoformat(timespec="seconds"),
        sample=sample,
        latency_s=round(time.monotonic() - t0, 2),
        detail=detail,
        listed=None if listed is None else uid in listed,
    )


async def discover_models(
    base_url: str,
    api_key: str,
    protocol: str = "auto",
) -> DiscoverModelsResponse:
    """异步发现上游模型列表（复用第一阶段探测逻辑，自动关闭连接池）。"""
    client = ChatClient(base_url=base_url, api_key=api_key, dialect=protocol or "auto")
    try:
        stage1, _listed = await _stage1_probe(client, api_key)
    finally:
        await client.aclose()
    return DiscoverModelsResponse(
        verdict=stage1.verdict,
        models=stage1.models,
        detail=stage1.detail,
    )


async def probe_channel(
    base_url: str,
    api_key: str,
    protocol: str,
    models: Sequence[ModelEntry],
) -> ProbeReport:
    """执行两阶段渠道行为探针并返回强类型 ``ProbeReport``。

    发往上游时使用 ``wire_model``（重定向名优先）；报告字典键统一为本地模型名。
    """
    client = ChatClient(base_url=base_url, api_key=api_key, dialect=protocol or "auto")
    at = datetime.now(UTC).isoformat(timespec="seconds")
    fp = key_fingerprint(api_key)
    try:
        stage1, listed = await _stage1_probe(client, api_key)
        if stage1.verdict in _STAGE2_SKIP:
            skipped = {
                local_model_name(entry): ModelProbeResult(verdict="skipped", at=at)
                for entry in models
            }
            return ProbeReport(at=at, key_fp=fp, stage1=stage1, models=skipped)

        sem = asyncio.Semaphore(_PROBE_CONCURRENCY)

        async def _one(entry: ModelEntry) -> tuple[str, ModelProbeResult]:
            async with sem:
                return local_model_name(entry), await _probe_model_chat(
                    client,
                    wire_model(entry),
                    listed,
                    reasoning_effort=entry.reasoning_effort,
                )

        rows = await asyncio.gather(
            *(_one(entry) for entry in models[:MAX_MODELS_PER_CHANNEL])
        )
        return ProbeReport(at=at, key_fp=fp, stage1=stage1, models=dict(rows))
    finally:
        await client.aclose()
