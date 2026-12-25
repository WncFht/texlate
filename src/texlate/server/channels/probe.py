"""渠道异步两段行为探针与上游模型发现。

- 段 1（``discover_models`` / ``_stage1_probe``）：``list_models`` 判定端点
  可达性、鉴权与可用模型目录。
- 段 2（``probe_channel``）：按并发上限逐模型执行 ``probe_chat`` 翻译探句，
  验证占位符完整性（``[[MATH_1]]`` / ``[[MATH_2]]`` / ``[[CITE_1]]``）与 CJK
  输出质量；所有错误均归类为可读 verdict 且脱敏，绝不向外抛异常。
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Literal

import httpx

from texlate.server.channels.schema import (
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
from texlate.server.logredact import scrub
from texlate.xlat.client import (
    REASONING_MIN_MAX_TOKENS,
    AuthError,
    ChatClient,
    ChatError,
    ChatOptions,
    ContentFilterError,
    EndpointNotFoundError,
    MalformedResponseError,
    RetryableHTTPError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: 占位符完整性探句——三枚 ``[[X_N]]`` token 必须逐字节存活于译文。
PROBE_SENTENCE: Final = (
    "Translate the following English sentence into Simplified Chinese. "
    "Output the translation only and preserve every [[X_N]] placeholder "
    "byte-identically.\n\n"
    "The [[MATH_1]] norm satisfies [[MATH_2]] \\le 1; see [[CITE_1]]."
)
#: 预算与超时对齐生产翻译径（reasoning 模型思考链消耗 max_tokens）。
PROBE_TIMEOUT: Final = httpx.Timeout(60.0, connect=8.0)
PROBE_MAX_TOKENS: Final = REASONING_MIN_MAX_TOKENS
_PROBE_CONCURRENCY: Final = 4
_PROBE_TOKENS: Final = ("[[MATH_1]]", "[[MATH_2]]", "[[CITE_1]]")
_CJK_RX: Final = re.compile(r"[一-鿿]")
#: 段 1 报告展示的模型清单截断上限。
_STAGE1_MODELS_MAX: Final = 50
#: 段 1 命中以下终态时跳过段 2（全模型记 ``skipped``）。
_STAGE2_SKIP: Final = frozenset({"auth_failed", "unreachable", "timeout"})
_DETAIL_MAX_LEN: Final = 300


def _red(text: str, api_key: str) -> str:
    """错误 detail 统一脱敏并截断。"""
    return scrub(text, api_key)[:_DETAIL_MAX_LEN]


def _transport_verdict(e: ChatError) -> Literal["timeout", "unreachable"]:
    """传输层错误（``status < 0``）细分超时与不可达。"""
    text = str(e).lower()
    return "timeout" if "timed out" in text or "timeout" in text else "unreachable"


def _probe_error_verdict(e: Exception, api_key: str) -> tuple[ModelProbeVerdict, str]:
    """段 2 异常 → ``(verdict, detail)``。"""
    raw = str(e) if isinstance(e, ChatError) else f"{type(e).__name__}: {e}"
    detail = _red(raw, api_key)
    if isinstance(e, ContentFilterError):
        return "refused", detail
    if isinstance(e, AuthError):
        return "auth_failed", detail
    if isinstance(e, RetryableHTTPError) and e.status < 0:
        return _transport_verdict(e), detail
    return "http_error", detail


def _content_verdict(content: str) -> ModelProbeVerdict:
    """段 2 应答正文判级：空 → 占位符缺失 → 无 CJK → usable。"""
    if not content.strip():
        return "empty"
    if any(tok not in content for tok in _PROBE_TOKENS):
        return "placeholder_lost"
    if not _CJK_RX.search(content):
        return "no_cjk"
    return "usable"


async def _stage1_probe(
    client: ChatClient, api_key: str
) -> tuple[Stage1ProbeResult, set[str] | None]:
    """段 1 ``list_models`` 探测：返回结构化结果与全量线上模型集合（失败时为 ``None``）。"""
    try:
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
    except Exception as e:  # noqa: BLE001 -- 探针对任意失败返 verdict 绝不抛出
        return Stage1ProbeResult(
            verdict="unreachable", detail=_red(f"{type(e).__name__}: {e}", api_key)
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
) -> ModelProbeResult:
    """段 2 单模型行为探：直发 ``probe_chat`` 并做占位符/CJK 双判。"""
    t0 = time.monotonic()
    detail = ""
    try:
        r = await client.probe_chat(
            uid,
            [{"role": "user", "content": PROBE_SENTENCE}],
            ChatOptions(temperature=0.0, max_tokens=PROBE_MAX_TOKENS),
            req_timeout=PROBE_TIMEOUT,
        )
    except Exception as e:  # noqa: BLE001 -- 探针对任意失败返 verdict 绝不抛出
        verdict, detail = _probe_error_verdict(e, client.api_key)
    else:
        verdict = _content_verdict(r.content)
        if r.finish_reason == "length" and verdict == "usable":
            detail = f"finish=length（{PROBE_MAX_TOKENS}tok 截断——探句短，仍判 usable）"
    return ModelProbeResult(
        verdict=verdict,
        latency_s=round(time.monotonic() - t0, 2),
        detail=detail,
        listed=None if listed is None else uid in listed,
    )


async def discover_models(
    base_url: str,
    api_key: str,
    protocol: str = "auto",
) -> DiscoverModelsResponse:
    """异步模型目录发现（段 1 ``/v1/models`` 探测封装，自动关闭连接池）。"""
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
    models: Sequence[ModelEntry | Mapping[str, Any]],
) -> dict[str, Any]:
    """两段行为探针 → 序列化 ``ProbeReport`` dict（``key_fp`` 按已决议 key 记）。

    ``models`` 条目按 ``wire_model``（redirect 优先）发往上游，``listed`` 也按
    线上名判定；报告 ``models`` 键一律为渠道内模型名。
    """
    client = ChatClient(base_url=base_url, api_key=api_key, dialect=protocol or "auto")
    at = datetime.now(UTC).isoformat(timespec="seconds")
    fp = key_fingerprint(api_key)
    try:
        stage1, listed = await _stage1_probe(client, api_key)
        if stage1.verdict in _STAGE2_SKIP:
            skipped = {
                local_model_name(entry): ModelProbeResult(verdict="skipped")
                for entry in models
            }
            return ProbeReport(
                at=at, key_fp=fp, stage1=stage1, models=skipped
            ).model_dump()

        sem = asyncio.Semaphore(_PROBE_CONCURRENCY)

        async def _one(
            entry: ModelEntry | Mapping[str, Any],
        ) -> tuple[str, ModelProbeResult]:
            async with sem:
                return local_model_name(entry), await _probe_model_chat(
                    client, wire_model(entry), listed
                )

        rows = await asyncio.gather(
            *(_one(entry) for entry in models[:MAX_MODELS_PER_CHANNEL])
        )
        return ProbeReport(
            at=at, key_fp=fp, stage1=stage1, models=dict(rows)
        ).model_dump()
    finally:
        await client.aclose()
