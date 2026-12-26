"""xlat 方言编解码：openai / anthropic / responses 三族的无状态纯函数。

请求头、请求体、端点路径与响应解析全部扁平为无状态纯函数（``build_request`` /
``parse_response`` 统一分发，三族 ``openai_*`` / ``anthropic_*`` /
``responses_*`` 可直接单测与复用）；``apply_reasoning_policy`` 统一按方言
归一化 ``reasoning_effort``、思考开启时剥离 ``temperature`` 并守住
``max_tokens`` 下限，同时支持 OpenAI/Responses ``prompt_cache_key`` 与
Anthropic ``cache_control: ephemeral``。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, cast

from texlate.xlat._errors import (
    ChatError,
    MalformedResponseError,
    _raise_for_finish,
    redact,
)

#: reasoning 模型最小输出预算（思考先烧预算，过小配额会全耗在思考上 → content 空）
REASONING_MIN_MAX_TOKENS = 8192
#: reasoning_effort 显式开启时的最小输出预算（正文 ~4.2K + 思考 ~4-8K 防截断）
REASONING_ACTIVE_MIN_MAX_TOKENS = 16384

#: 受支持的 reasoning_effort 枚举（空串表示不发送，不盲发 "none" 防不兼容网关报 400）
REASONING_EFFORTS: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "max",
)

#: Anthropic extended thinking 按 effort 档位映射的默认预算 token 数
_ANTHROPIC_THINKING_BUDGET: dict[str, int] = {
    "minimal": 1024,
    "low": 2048,
    "medium": 4096,
    "high": 6144,
    "max": 10240,
}


# ---------------------------------------------------------------- 结果类型


@dataclass
class Usage:
    """token 用量（涵盖缓存命中、缓存写入与思考 token，用于全量单源记账）。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatResult:
    """一次 chat 调用结果。`content` 为正文；reasoning 模型的思考链在 `reasoning`。"""

    content: str
    reasoning: str
    finish_reason: str
    usage: Usage
    model: str
    latency_s: float


@dataclass(frozen=True)
class ChatOptions:
    """一次 chat 调用的可选参数包（None/空串字段不写进请求体）。"""

    temperature: float | None = None
    max_tokens: int | None = None
    response_format: dict[str, str] | None = None
    reasoning_effort: str = ""
    prompt_cache_key: str | None = None
    extra: dict[str, Any] | None = None


def apply_reasoning_policy(dialect: str, options: ChatOptions) -> ChatOptions:
    """按方言与 ``reasoning_effort`` 统一规范化采样与输出预算参数。

    - ``""``（未配置）或 ``"none"``（显式关思考）：保持 ``temperature`` 与
      ``max_tokens`` 原样不动，不强抬输出预算。
    - 思考开启（``effort not in ("", "none")``）：
      1. 剥离 ``temperature``（Anthropic thinking 强约束禁发 temperature，
         OpenAI/Responses 思考模式同样不兼容 temperature）；
      2. 当调用方指定了 ``max_tokens`` 时守住 ``REASONING_ACTIVE_MIN_MAX_TOKENS`` 下限。
    """
    _ = dialect  # 三方言当前对思考开启时的 temperature/max_tokens 护栏口径一致
    effort = (options.reasoning_effort or "").strip().lower()
    if effort in ("", "none"):
        if effort == options.reasoning_effort:
            return options
        return replace(options, reasoning_effort=effort)
    max_tokens = (
        max(options.max_tokens, REASONING_ACTIVE_MIN_MAX_TOKENS)
        if options.max_tokens is not None
        else None
    )
    return replace(
        options,
        temperature=None,
        max_tokens=max_tokens,
        reasoning_effort=effort,
    )


# ---------------------------------------------------------------- 共用形状闸


def _usage_int(value: object) -> int:
    """响应 usage 数值字段 → int；非数值/非有限值（str 不可解析、容器、NaN/inf）一律 ``MalformedResponseError``。"""
    try:
        # 入面是任意 JSON 值——cast 只对齐 ty 的 int() 受容面，
        # ``or 0`` 的 falsy→0 语义与异常分类路径不动。
        return int(cast("Any", value) or 0)
    except (TypeError, ValueError, OverflowError) as e:
        msg = f"usage field is not a finite integer (got {type(value).__name__})"
        raise MalformedResponseError(msg) from e


def _resp_has_refusal(resp: dict[str, Any]) -> bool:
    """Responses 终帧 ``response`` 对象是否含 refusal 块（``_sse_responses_data`` 用）。"""
    output = resp.get("output")
    if not isinstance(output, list):
        return False
    for item in output:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "refusal":
                return True
    return False


def _require_ascii_key(api_key: str) -> None:
    """非 ASCII api_key 前置类型化——否则在请求头 ASCII 编码期炸 UnicodeEncodeError 裸逃。"""
    if not api_key.isascii():
        msg = "api_key contains non-ASCII characters"
        raise ChatError(msg)


# ---------------------------------------------------------------- OpenAI 方言


def openai_headers(api_key: str) -> dict[str, str]:
    """OpenAI Bearer 头——空 key 不发 Authorization。"""
    if not api_key:
        return {}
    _require_ascii_key(api_key)
    return {"Authorization": f"Bearer {api_key}"}


def _first_nonzero(*vals: object) -> object:
    """按优先级取首个非空且非零的数值；全为空/零则返回首个非空值或 ``None``。"""
    first_present: object = None
    for v in vals:
        if v is None or v == "":
            continue
        if v != 0:
            return v
        if first_present is None:
            first_present = v
    return first_present


def _with_openrouter_cache_control(
    messages: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """仅为最后一条非空系统消息附加 ``cache_control: ephemeral``（节省断点预算，不原地改入参）。"""
    last_sys = -1
    for i, m in enumerate(messages):
        content = m.get("content")
        if m.get("role") == "system" and isinstance(content, str) and content.strip():
            last_sys = i
    if last_sys < 0:
        return list(messages)
    out: list[dict[str, Any]] = list(messages)
    target = messages[last_sys]
    out[last_sys] = {
        **target,
        "content": [
            {
                "type": "text",
                "text": target["content"],
                "cache_control": {"type": "ephemeral"},
            }
        ],
    }
    return out


def _apply_openai_reasoning(body: dict[str, Any], effort: str, provider: str) -> None:
    """按可信 host ``provider`` 将 ``reasoning_effort`` 映射至对应 OpenAI 兼容字段。"""
    if not effort:
        return
    if provider == "deepseek":
        body["thinking"] = {"type": "disabled" if effort == "none" else "enabled"}
    elif provider == "qwen":
        if effort == "none":
            body["enable_thinking"] = False
        else:
            body["reasoning_effort"] = effort
    elif provider == "openrouter":
        body["reasoning"] = (
            {"enabled": False} if effort == "none" else {"effort": effort}
        )
    else:
        body["reasoning_effort"] = effort


def openai_body(  # noqa: PLR0913 -- 方言纯函数参数面（含 provider 映射）
    model: str,
    messages: list[dict[str, str]],
    options: ChatOptions,
    *,
    stream: bool,
    prompt_cache_key: str | None = None,
    provider: str = "",
) -> dict[str, Any]:
    """OpenAI 请求体组装——经 ``apply_reasoning_policy`` 归一并按 ``provider`` 映射思考与缓存参数。"""
    opts = apply_reasoning_policy("openai", options)
    wire_messages: list[dict[str, Any]] = (
        _with_openrouter_cache_control(messages)
        if provider == "openrouter"
        and model.lower().startswith(("anthropic/", "google/"))
        else list(messages)
    )
    body: dict[str, Any] = {"model": model, "messages": wire_messages}
    if opts.temperature is not None:
        body["temperature"] = opts.temperature
    if opts.max_tokens is not None:
        body["max_tokens"] = opts.max_tokens
    if opts.response_format is not None:
        body["response_format"] = opts.response_format
    _apply_openai_reasoning(body, opts.reasoning_effort, provider)
    cache_key = prompt_cache_key or opts.prompt_cache_key
    if cache_key:
        body["prompt_cache_key"] = cache_key
    if stream:
        body["stream"] = True
        # 末帧 usage 是流式唯一的记账来源——``chat`` 流式回退路径靠它回填
        # ``usage_sink``（不带此参的端点静默不返 usage 帧，兜底按零记账）
        body["stream_options"] = {"include_usage": True}
    if opts.extra:
        body.update(opts.extra)
    return body


def _openai_usage(usage_raw: object) -> Usage:
    """OpenAI ``usage`` 对象 → ``Usage``——兼容 OpenAI/DeepSeek/OpenRouter/Gemini 缓存与思考字段。"""
    if not isinstance(usage_raw, dict):
        msg = "usage field is not an object"
        raise MalformedResponseError(msg)
    details = usage_raw.get("prompt_tokens_details") or {}
    if not isinstance(details, dict):
        msg = "usage.prompt_tokens_details is not an object"
        raise MalformedResponseError(msg)
    comp_details = usage_raw.get("completion_tokens_details") or {}
    if not isinstance(comp_details, dict):
        msg = "usage.completion_tokens_details is not an object"
        raise MalformedResponseError(msg)
    cached_val = _first_nonzero(
        details.get("cached_tokens"),
        usage_raw.get("prompt_cache_hit_tokens"),
    )
    cache_write_val = _first_nonzero(
        details.get("cache_write_tokens"),
        details.get("cache_creation_input_tokens"),
        usage_raw.get("cache_write_tokens"),
        usage_raw.get("cache_creation_input_tokens"),
    )
    reasoning_val = _first_nonzero(
        comp_details.get("reasoning_tokens"),
        comp_details.get("thoughts_token_count"),
        usage_raw.get("completion_thinking_tokens"),
        usage_raw.get("thoughts_token_count"),
    )
    return Usage(
        prompt_tokens=_usage_int(usage_raw.get("prompt_tokens")),
        completion_tokens=_usage_int(usage_raw.get("completion_tokens")),
        cached_tokens=_usage_int(cached_val),
        cache_write_tokens=_usage_int(cache_write_val),
        reasoning_tokens=_usage_int(reasoning_val),
        raw=usage_raw,
    )


def parse_openai(payload: dict[str, Any], latency: float) -> ChatResult:
    """OpenAI 200 体 → ``ChatResult``；先解析用量再做终态闸判定。

    强校验只覆盖结构形状（choices/message/usage 容器类型、content 为
    str、usage 字段可数值化）；标量字段类型污染（finish_reason/model/
    reasoning_content 非 str 原样穿透）属观测容忍面，不在此拦。
    """
    choices = payload.get("choices") or []
    if not isinstance(choices, list) or not choices:
        msg = "response has no choices"
        raise MalformedResponseError(msg)
    ch = choices[0]
    if not isinstance(ch, dict):
        msg = "choices[0] is not an object"
        raise MalformedResponseError(msg)
    msg_obj = ch.get("message") or {}
    if not isinstance(msg_obj, dict):
        msg = "message field is not an object"
        raise MalformedResponseError(msg)
    content = msg_obj.get("content") or ""
    if not isinstance(content, str):
        msg = "message.content is not a string"
        raise MalformedResponseError(msg)
    reasoning = msg_obj.get("reasoning_content") or ""
    finish = ch.get("finish_reason") or ""
    resp_model = payload.get("model") or ""
    usage = _openai_usage(payload.get("usage") or {})
    _raise_for_finish(finish, content, usage=usage, model=resp_model)
    return ChatResult(
        content=content,
        reasoning=reasoning,
        finish_reason=finish,
        usage=usage,
        model=resp_model,
        latency_s=round(latency, 3),
    )


# ---------------------------------------------------------------- Anthropic 方言

#: anthropic ``stop_reason`` → openai ``finish_reason`` 词表（``_raise_for_finish``
#: 只吃后者）——``_parse_anthropic`` 的唯一映射点；未收录值原样穿透，
#: ``end_turn``/``stop_sequence``/``tool_use`` 等非异常终态不进异常分支，
#: 原词保留进 ``ChatResult.finish_reason``（``probe_model`` 认 ``end_turn``/
#: ``stop_sequence``——``tool_use`` 不在其接受集，探活无 tools 正常不会出现）
_ANTHROPIC_FINISH: dict[str, str] = {
    "max_tokens": "length",
    "refusal": "content_filter",
}


def anthropic_headers(api_key: str) -> dict[str, str]:
    """Anthropic 头——恒发 ``x-api-key``（空 key 也发空值）+ 版本钉。"""
    _require_ascii_key(api_key)
    return {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }


def dialect_headers(dialect: str, api_key: str) -> dict[str, str]:
    """生效方言 → 鉴权头分派——``anthropic`` 走 ``x-api-key``，其余 Bearer。

    ``build_request`` 与外部探活面（cli ``doctor``）的同口径件；
    空 key 语义由各方言头函数自理（openai 不发头、anthropic 发空值）。
    """
    if dialect == "anthropic":
        return anthropic_headers(api_key)
    return openai_headers(api_key)


def anthropic_body(
    model: str,
    messages: list[dict[str, str]],
    options: ChatOptions,
    *,
    stream: bool,
) -> dict[str, Any]:
    """Anthropic 请求体：system 带 ``cache_control: ephemeral``，支持按需开启 thinking。"""
    opts = apply_reasoning_policy("anthropic", options)
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    conv = [m for m in messages if m["role"] != "system"]
    max_tokens = opts.max_tokens or REASONING_MIN_MAX_TOKENS
    thinking: dict[str, Any] | None = None
    if opts.reasoning_effort not in ("", "none"):
        budget = _ANTHROPIC_THINKING_BUDGET.get(opts.reasoning_effort, 4096)
        max_tokens = max(max_tokens, budget + 1024)
        thinking = {"type": "enabled", "budget_tokens": budget}
    body: dict[str, Any] = {
        "model": model,
        "messages": conv,
        "max_tokens": max_tokens,
    }
    if system.strip():
        body["system"] = [
            {
                "type": "text",
                "text": system,
                "cache_control": {"type": "ephemeral"},
            }
        ]
    if opts.temperature is not None:
        body["temperature"] = opts.temperature
    if thinking is not None:
        body["thinking"] = thinking
    if stream:
        body["stream"] = True
    if opts.extra:
        body.update(opts.extra)
    return body


def _anthropic_blocks(payload: dict[str, Any]) -> tuple[str, str]:
    """响应 content 块列 → (text 合，thinking 合)；形状不符一律 ``MalformedResponseError``。"""
    raw = payload.get("content") or []
    if not isinstance(raw, list):
        msg = "content field is not a list"
        raise MalformedResponseError(msg)
    texts: list[str] = []
    thinks: list[str] = []
    for blk in raw:
        if not isinstance(blk, dict):
            msg = "content block is not an object"
            raise MalformedResponseError(msg)
        if blk.get("type") == "text":
            text = blk.get("text") or ""
            if not isinstance(text, str):
                msg = "text block value is not a string"
                raise MalformedResponseError(msg)
            texts.append(text)
        elif blk.get("type") == "thinking":
            thinking = blk.get("thinking") or ""
            if not isinstance(thinking, str):
                msg = "thinking block value is not a string"
                raise MalformedResponseError(msg)
            thinks.append(thinking)
    return "".join(texts), "".join(thinks)


def _anthropic_usage(u: object, field: str) -> Usage | None:
    """``usage`` 子帧 → ``Usage``；保留 ``cache_read/creation_input_tokens``。

    ``field`` ∈ ``input_tokens``（``message_start`` 帧）/
    ``output_tokens``（``message_delta`` 帧）——anthropic 把两侧计数
    拆在两帧报，``_chat_via_stream`` 端靠 ``_merge_usage`` 合并；畸形回 ``None``。
    """
    if not isinstance(u, dict):
        return None
    try:
        n = _usage_int(u.get(field))
        cached = _usage_int(u.get("cache_read_input_tokens"))
        cache_write = _usage_int(u.get("cache_creation_input_tokens"))
    except MalformedResponseError:
        return None
    if field == "input_tokens":
        return Usage(
            prompt_tokens=n + cached + cache_write,
            cached_tokens=cached,
            cache_write_tokens=cache_write,
            raw=u,
        )
    return Usage(
        completion_tokens=n,
        cached_tokens=cached,
        cache_write_tokens=cache_write,
        raw=u,
    )


def parse_anthropic(
    payload: dict[str, Any], latency: float, api_key: str = ""
) -> ChatResult:
    """Anthropic 200 体 → ``ChatResult``；先解析完整用量（含缓存读写）再做终态闸。"""
    if payload.get("type") == "error":
        err = payload.get("error") or {}
        if not isinstance(err, dict):
            msg = "error field is not an object"
            raise MalformedResponseError(msg)
        detail = redact(str(err.get("message") or ""), api_key)
        msg = f"anthropic error {err.get('type')}: {detail}"
        raise ChatError(msg)
    content, reasoning = _anthropic_blocks(payload)
    finish = payload.get("stop_reason") or ""
    resp_model = payload.get("model") or ""
    u = payload.get("usage") or {}
    if not isinstance(u, dict):
        msg = "usage field is not an object"
        raise MalformedResponseError(msg)
    raw_input = _usage_int(u.get("input_tokens"))
    cached = _usage_int(u.get("cache_read_input_tokens"))
    cache_write = _usage_int(u.get("cache_creation_input_tokens"))
    usage = Usage(
        prompt_tokens=raw_input + cached + cache_write,
        completion_tokens=_usage_int(u.get("output_tokens")),
        cached_tokens=cached,
        cache_write_tokens=cache_write,
        raw=u,
    )
    _raise_for_finish(
        _ANTHROPIC_FINISH.get(finish, finish),
        content,
        detail=f"stop_reason={finish}" if finish else "",
        usage=usage,
        model=resp_model,
    )
    return ChatResult(
        content=content,
        reasoning=reasoning,
        finish_reason=finish,
        usage=usage,
        model=resp_model,
        latency_s=round(latency, 3),
    )


# ---------------------------------------------------------------- Responses 方言


def responses_body(  # noqa: C901 -- Responses 字段映射逐项直写清晰易读
    model: str,
    messages: list[dict[str, str]],
    options: ChatOptions,
    *,
    stream: bool,
    prompt_cache_key: str | None = None,
) -> dict[str, Any]:
    """Responses 请求体：system→``instructions``；会话角色→``input`` message items。

    经 ``apply_reasoning_policy`` 归一并支持 ``prompt_cache_key``；``max_tokens``→
    ``max_output_tokens``，``response_format``→``text.format`` 原样透传。
    """
    opts = apply_reasoning_policy("responses", options)
    instructions = "\n".join(m["content"] for m in messages if m["role"] == "system")
    items: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "system":
            continue
        ctype = "output_text" if m["role"] == "assistant" else "input_text"
        items.append(
            {
                "type": "message",
                "role": m["role"],
                "content": [{"type": ctype, "text": m["content"]}],
            }
        )
    body: dict[str, Any] = {"model": model, "input": items}
    if instructions:
        body["instructions"] = instructions
    if opts.temperature is not None:
        body["temperature"] = opts.temperature
    if opts.max_tokens is not None:
        body["max_output_tokens"] = opts.max_tokens
    if opts.response_format is not None:
        body["text"] = {"format": opts.response_format}
    if opts.reasoning_effort:
        body["reasoning"] = {"effort": opts.reasoning_effort}
    cache_key = prompt_cache_key or opts.prompt_cache_key
    if cache_key:
        body["prompt_cache_key"] = cache_key
    if stream:
        body["stream"] = True
    if opts.extra:
        body.update(opts.extra)
    return body


def _list_field(value: object, what: str) -> list[Any]:
    """Responses ``payload`` 列表字段形状闸——非 list 一律 ``MalformedResponseError``。"""
    if isinstance(value, list):
        return value
    msg = f"{what} field is not a list"
    raise MalformedResponseError(msg)


def _str_field(blk: dict[str, Any], key: str, what: str) -> str:
    """Responses 块标量字段形状闸——非 str 一律 ``MalformedResponseError``。"""
    v = blk.get(key) or ""
    if not isinstance(v, str):
        msg = f"{what} value is not a string"
        raise MalformedResponseError(msg)
    return v


def _responses_message_blocks(
    item: dict[str, Any], texts: list[str], refusals: list[str]
) -> None:
    """``message`` item 的 content 块 → texts/refusals 累加（形状闸同 ``_list/_str_field``）。"""
    for blk in _list_field(item.get("content") or [], "message content"):
        if not isinstance(blk, dict):
            msg = "content block is not an object"
            raise MalformedResponseError(msg)
        bt = blk.get("type")
        if bt == "output_text":
            texts.append(_str_field(blk, "text", "output_text"))
        elif bt == "refusal":
            refusals.append(_str_field(blk, "refusal", "refusal"))


def _responses_reasoning_blocks(item: dict[str, Any], thinks: list[str]) -> None:
    """``reasoning`` item 的 summary 块 → thinks 累加。"""
    for s in _list_field(item.get("summary") or [], "reasoning summary"):
        if not isinstance(s, dict):
            msg = "summary item is not an object"
            raise MalformedResponseError(msg)
        if s.get("type") == "summary_text":
            thinks.append(_str_field(s, "text", "summary_text"))


def _responses_blocks(payload: dict[str, Any]) -> tuple[str, str, list[str]]:
    """``output`` items → (text 合，reasoning summary 合，refusal 列)；形状不符一律 ``MalformedResponseError``。"""
    texts: list[str] = []
    thinks: list[str] = []
    refusals: list[str] = []
    for item in _list_field(payload.get("output") or [], "output"):
        if not isinstance(item, dict):
            msg = "output item is not an object"
            raise MalformedResponseError(msg)
        it = item.get("type")
        if it == "message":
            _responses_message_blocks(item, texts, refusals)
        elif it == "reasoning":
            _responses_reasoning_blocks(item, thinks)
    return "".join(texts), "".join(thinks), refusals


def _responses_usage(usage_raw: object) -> Usage:
    """Responses ``usage`` 对象 → ``Usage``——含 ``cached_tokens`` 与 ``reasoning_tokens``。"""
    if not isinstance(usage_raw, dict):
        msg = "usage field is not an object"
        raise MalformedResponseError(msg)
    details = usage_raw.get("input_tokens_details") or {}
    if not isinstance(details, dict):
        msg = "usage.input_tokens_details is not an object"
        raise MalformedResponseError(msg)
    out_details = usage_raw.get("output_tokens_details") or {}
    if not isinstance(out_details, dict):
        msg = "usage.output_tokens_details is not an object"
        raise MalformedResponseError(msg)
    return Usage(
        prompt_tokens=_usage_int(usage_raw.get("input_tokens")),
        completion_tokens=_usage_int(usage_raw.get("output_tokens")),
        cached_tokens=_usage_int(details.get("cached_tokens")),
        reasoning_tokens=_usage_int(out_details.get("reasoning_tokens")),
        raw=usage_raw,
    )


def _responses_stream_finish(resp: object, *, incomplete: bool) -> str:
    """Responses 终帧 ``response`` 对象 → openai 词表 finish_reason。

    completed→stop；incomplete→reason 分 content_filter/length；
    refusal 块任何终态都判 content_filter。
    """
    if not isinstance(resp, dict):
        return "length" if incomplete else "stop"
    if _resp_has_refusal(resp):
        return "content_filter"
    if not incomplete:
        return "stop"
    det = resp.get("incomplete_details") or {}
    reason = det.get("reason") if isinstance(det, dict) else None
    return "content_filter" if reason == "content_filter" else "length"


def _responses_status_gate(  # noqa: PLR0913 -- Responses 终态闸参数（含已解析用量）
    payload: dict[str, Any],
    status: str,
    content: str,
    refusals: list[str],
    api_key: str,
    *,
    usage: Usage | None = None,
    model: str = "",
) -> None:
    """``status``/refusal 终态闸——异常态全在此抛错并附带 ``usage`` 供先记账后抛错。"""
    if refusals:
        detail = redact(" ".join(refusals), api_key)[:200]
        _raise_for_finish(
            "content_filter", content, detail=detail, usage=usage, model=model
        )
    if status in ("failed", "cancelled"):
        err = payload.get("error") or {}
        if not isinstance(err, dict):
            msg = "error field is not an object"
            raise MalformedResponseError(msg)
        detail = redact(str(err.get("message") or status), api_key)
        msg = f"responses status={status}: {detail}"
        raise ChatError(msg)
    if status not in ("completed", "incomplete"):
        msg = f"unexpected response status {status!r}"
        raise MalformedResponseError(msg)
    detail = ""
    if status == "incomplete":
        det = payload.get("incomplete_details") or {}
        if not isinstance(det, dict):
            msg = "incomplete_details field is not an object"
            raise MalformedResponseError(msg)
        detail = str(det.get("reason") or "unknown")
    finish = _responses_stream_finish(payload, incomplete=status == "incomplete")
    _raise_for_finish(finish, content, detail=detail, usage=usage, model=model)


def parse_responses(
    payload: dict[str, Any], latency: float, api_key: str = ""
) -> ChatResult:
    """Responses 200 体 → ``ChatResult``；先解析用量再做终态闸，``finish_reason`` 归一成 openai 词表。"""
    if payload.get("type") == "error":
        err = payload.get("error") or {}
        if not isinstance(err, dict):
            msg = "error field is not an object"
            raise MalformedResponseError(msg)
        detail = redact(str(err.get("message") or ""), api_key)
        msg = f"responses error {err.get('code')}: {detail}"
        raise ChatError(msg)
    content, reasoning, refusals = _responses_blocks(payload)
    status = str(payload.get("status") or "completed")
    resp_model = payload.get("model") or ""
    usage = _responses_usage(payload.get("usage") or {})
    _responses_status_gate(
        payload, status, content, refusals, api_key, usage=usage, model=resp_model
    )
    return ChatResult(
        content=content,
        reasoning=reasoning,
        finish_reason="stop",
        usage=usage,
        model=resp_model,
        latency_s=round(latency, 3),
    )


# ---------------------------------------------------------------- 统一无状态分发


def build_request(  # noqa: PLR0913 -- 无状态请求构造纯函数参数面
    dialect: str,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    options: ChatOptions,
    stream: bool,
    provider: str = "",
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """无状态方言请求构造 → ``(url, headers, body)``。"""
    if dialect == "anthropic":
        return (
            f"{base_url}/v1/messages",
            anthropic_headers(api_key),
            anthropic_body(model, messages, options, stream=stream),
        )
    if dialect == "responses":
        return (
            f"{base_url}/v1/responses",
            openai_headers(api_key),
            responses_body(model, messages, options, stream=stream),
        )
    return (
        f"{base_url}/v1/chat/completions",
        openai_headers(api_key),
        openai_body(model, messages, options, stream=stream, provider=provider),
    )


def parse_response(
    dialect: str,
    payload: dict[str, Any],
    latency: float,
    api_key: str = "",
) -> ChatResult:
    """无状态方言响应解析 → ``ChatResult``。"""
    if dialect == "anthropic":
        return parse_anthropic(payload, latency, api_key)
    if dialect == "responses":
        return parse_responses(payload, latency, api_key)
    return parse_openai(payload, latency)
