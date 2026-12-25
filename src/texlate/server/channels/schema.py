"""渠道 Pydantic v2 数据模型、常量、服务商预设与校验原语。

定义 ``channels.json`` v2 落盘契约（``ChannelsFile`` / ``ChannelRecord`` /
``ModelEntry`` / ``RouteConfig``）与 ``/api/channels*`` 请求/响应 DTO
（``ChannelsPutRequest`` / ``ChannelsViewResponse`` / ``PublicChannel`` /
``RouteUpdateRequest`` / ``ChannelPresetsResponse`` / ``ChannelProbeRequest`` /
``ProbeReport`` / ``DiscoverModelsResponse``）。

安全不变量：``PublicChannel`` 结构上不含 ``api_key`` 字段，凭据原值绝不可
经由公开出参模型序列化泄露。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from texlate.core.config import env_raw
from texlate.server.validate import (
    validate_base_url,
    validate_dialect,
    validate_model,
)
from texlate.xlat.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    PROVIDER_KEY_ENV,
    provider_for_url,
)

# ---------------------------------------------------------------- 文件契约常量

CHANNELS_FILE: Final = "channels.json"
SCHEMA_VERSION: Final = 2
MAX_CHANNELS: Final = 16
MAX_MODELS_PER_CHANNEL: Final = 8
NAME_MAX_LEN: Final = 48
#: 相邻渠道 priority 间距——拖拽重排后按数组序重发差 10 稀疏序号。
PRIORITY_STEP: Final = 10
#: 渠道/模型并发上限域（``None`` = 只受全局池约束）。
MAX_CONCURRENCY_CAP: Final = 64
#: 模型条目可选 Responses reasoning effort——空串表示请求不携带该参数。
REASONING_EFFORTS: Final[tuple[str, ...]] = ("low", "medium", "high", "max")

_ID_RX: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_KEY_ENV_RX: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

# ---------------------------------------------------------------- 服务商预设

#: 渠道预设目录：``preset`` 字段值域 + 新建渠道表单预填单源。
CHANNEL_PRESETS: Final[tuple[dict[str, Any], ...]] = (
    {
        "id": "gateway",
        "name": "Local Gateway",
        "protocol": "openai",
        "base_url": "http://127.0.0.1:3033",
        "models": ["swe-2-medium"],
        "key_env": "TEXLATE_API_KEY",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "key_env": "DEEPSEEK_API_KEY",
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "protocol": "openai",
        "base_url": "https://api.openai.com",
        "models": ["gpt-4o-mini", "gpt-4o"],
        "key_env": "OPENAI_API_KEY",
    },
    {
        "id": "anthropic",
        "name": "Anthropic",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "models": ["claude-haiku-4-5", "claude-sonnet-4-5"],
        "key_env": "ANTHROPIC_API_KEY",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": "openai",
        "base_url": "https://openrouter.ai/api",
        "models": [],
        "key_env": "OPENROUTER_API_KEY",
    },
    {
        "id": "qwen",
        "name": "Alibaba Qwen",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode",
        "models": ["qwen-flash", "qwen-plus"],
        "key_env": "DASHSCOPE_API_KEY",
    },
    {
        "id": "custom",
        "name": "Custom",
        "protocol": "auto",
        "base_url": "",
        "models": [],
        "key_env": "TEXLATE_API_KEY",
    },
)

PRESET_IDS: Final = frozenset(p["id"] for p in CHANNEL_PRESETS)

Stage1Verdict = Literal[
    "ok",
    "no_models_dir",
    "auth_failed",
    "unreachable",
    "timeout",
    "http_error",
]
ModelProbeVerdict = Literal[
    "usable",
    "placeholder_lost",
    "no_cjk",
    "empty",
    "refused",
    "auth_failed",
    "http_error",
    "timeout",
    "unreachable",
    "skipped",
]


# ---------------------------------------------------------------- 校验与派生辅助


def _none_to_empty(v: object) -> object:
    """将 ``None`` 归一为空串，其余值交由 Pydantic 严格类型校验。"""
    return "" if v is None else v


def _none_to_list(v: object) -> object:
    """将 ``None`` 归一为空列表，其余值交由 Pydantic 列表校验。"""
    return [] if v is None else v


def check_channel_id(value: object) -> str:
    """校验渠道 id 为小写 slug（``[a-z0-9][a-z0-9-]{0,31}``）。"""
    if not isinstance(value, str) or not _ID_RX.fullmatch(value):
        msg = "channel id 须为 [a-z0-9][a-z0-9-]{0,31} slug"
        raise ValueError(msg)
    return value


def check_key_env(value: object) -> str:
    """校验 ``key_env`` 为合法环境变量名；``None``/空串归一为空串。"""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not _KEY_ENV_RX.fullmatch(value):
        msg = "key_env 须为合法 env 变量名"
        raise ValueError(msg)
    return value


def check_max_concurrency(value: object) -> int | None:
    """并发上限归一：``None``/``0`` → ``None``；正整数 clamp 到 1..64。"""
    if value is None or (not isinstance(value, bool) and value == 0):
        return None
    err_code = "invalid_max_concurrency"
    err_tpl = "max_concurrency 须为 null 或 1–{cap} int"
    if isinstance(value, bool) or not isinstance(
        value, (str, bytes, bytearray, int, float)
    ):
        raise PydanticCustomError(err_code, err_tpl, {"cap": MAX_CONCURRENCY_CAP})
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        raise PydanticCustomError(
            err_code, err_tpl, {"cap": MAX_CONCURRENCY_CAP}
        ) from None
    if parsed == 0:
        return None
    return max(1, min(MAX_CONCURRENCY_CAP, parsed))


def check_priority(value: object) -> int:
    """优先级容错解析：可转 int 则取之，非法/缺席退回 0。"""
    if isinstance(value, bool) or not isinstance(
        value, (str, bytes, bytearray, int, float)
    ):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def check_model_names(value: object) -> list[str]:
    """模型名选择器（probe ``{id, models}``）：去重保序并逐条过 ``validate_model``。"""
    if value is None:
        return []
    if not isinstance(value, list):
        err_code = "invalid_model_names"
        raise PydanticCustomError(err_code, "models 须为 string list")
    seen: set[str] = set()
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            err_code = "invalid_model_name"
            raise PydanticCustomError(
                err_code, "models 成员须为 string（模型名选择器）"
            )
        name = validate_model(item)
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def key_fingerprint(api_key: str) -> str:
    """计算 API key 的 sha256 前 8 hex 指纹（``last_probe`` 对账；空 key → ``""``）。"""
    return hashlib.sha256(api_key.encode()).hexdigest()[:8] if api_key else ""


def default_channel_name(base_url: str) -> str:
    """空 name 兜底：服务商名；custom 端点取 host。"""
    provider = provider_for_url(base_url)
    if provider != "custom":
        return provider
    try:
        host = urlsplit(base_url).hostname or ""
    except ValueError:
        host = ""
    return host or "endpoint"


def wire_model(entry: ModelEntry | Mapping[str, Any]) -> str:
    """模型条目 → 上游请求名（``redirect_model`` 非空优先，否则模型名）。"""
    if isinstance(entry, ModelEntry):
        return entry.redirect_model or entry.model
    return str(entry.get("redirect_model") or "") or str(entry.get("model") or "")


def local_model_name(entry: ModelEntry | Mapping[str, Any]) -> str:
    """模型条目 → 渠道内模型名（展示/探针报告键）。"""
    if isinstance(entry, ModelEntry):
        return entry.model
    return str(entry.get("model") or "")


def _dedupe_and_cap_models(entries: list[ModelEntry]) -> list[ModelEntry]:
    """按渠道内模型名去重保序，并检查不超过单渠道模型上限。"""
    seen: set[str] = set()
    out: list[ModelEntry] = []
    for entry in entries:
        if entry.model not in seen:
            seen.add(entry.model)
            out.append(entry)
    if len(out) > MAX_MODELS_PER_CHANNEL:
        msg = f"models 至多 {MAX_MODELS_PER_CHANNEL} 条"
        raise ValueError(msg)
    return out


# ---------------------------------------------------------------- 领域模型


class ModelEntry(BaseModel):
    """渠道内单条模型配置（本地展示名 + 可选上游重定向名 + 开关/并发/effort）。"""

    model_config = ConfigDict(extra="ignore")

    model: StrictStr
    redirect_model: StrictStr = ""
    enabled: StrictBool = True
    max_concurrency: int | None = None
    reasoning_effort: StrictStr = ""

    @field_validator("redirect_model", "reasoning_effort", mode="before")
    @classmethod
    def _coerce_none(cls, v: object) -> object:
        return _none_to_empty(v)

    @field_validator("model", mode="after")
    @classmethod
    def _validate_model_name(cls, v: str) -> str:
        return validate_model(v)

    @field_validator("redirect_model", mode="after")
    @classmethod
    def _validate_redirect(cls, v: str) -> str:
        return validate_model(v) if v.strip() else ""

    @field_validator("max_concurrency", mode="before")
    @classmethod
    def _validate_concurrency(cls, v: object) -> int | None:
        return check_max_concurrency(v)

    @field_validator("reasoning_effort", mode="after")
    @classmethod
    def _validate_effort(cls, v: str) -> str:
        if not v:
            return ""
        effort = v.strip().lower()
        if effort not in REASONING_EFFORTS:
            msg = f"reasoning_effort ∈ {sorted(REASONING_EFFORTS)}"
            raise ValueError(msg)
        return effort

    @model_validator(mode="after")
    def _drop_redundant_redirect(self) -> ModelEntry:
        if self.redirect_model == self.model:
            self.redirect_model = ""
        return self


class Stage1ProbeResult(BaseModel):
    """探针段 1（``/v1/models`` 列表探测）结果。"""

    verdict: Stage1Verdict = "unreachable"
    models: list[str] = Field(default_factory=list)
    detail: str = ""


class ModelProbeResult(BaseModel):
    """探针段 2 单模型翻译行为探测结果。"""

    verdict: ModelProbeVerdict
    latency_s: float = 0.0
    detail: str = ""
    listed: bool | None = None


class ProbeReport(BaseModel):
    """两段行为探针完整报告（落盘于渠道 ``last_probe`` 及 ``/api/channels/probe`` 出参）。"""

    at: str
    key_fp: str = ""
    stage1: Stage1ProbeResult = Field(default_factory=Stage1ProbeResult)
    models: dict[str, ModelProbeResult] = Field(default_factory=dict)


class DiscoverModelsResponse(BaseModel):
    """独立模型发现接口结果（复用段 1 探测逻辑）。"""

    verdict: Stage1Verdict
    models: list[str] = Field(default_factory=list)
    detail: str = ""


class ChannelInput(BaseModel):
    """写径单条渠道输入模型（``PUT /api/channels`` / ``ChannelStore.save`` 归一化前）。"""

    model_config = ConfigDict(extra="ignore")

    id: StrictStr = ""
    name: StrictStr = ""
    preset: StrictStr = "custom"
    base_url: StrictStr
    protocol: StrictStr = "auto"
    models: list[ModelEntry] = Field(default_factory=list)
    priority: int = 0
    max_concurrency: int | None = None
    enabled: StrictBool = True
    api_key: StrictStr = ""
    key_env: StrictStr = ""
    clear_credentials: StrictBool = False

    @field_validator(
        "id", "name", "preset", "protocol", "api_key", "key_env", mode="before"
    )
    @classmethod
    def _coerce_none_str(cls, v: object) -> object:
        return _none_to_empty(v)

    @field_validator("models", mode="before")
    @classmethod
    def _coerce_none_models(cls, v: object) -> object:
        return _none_to_list(v)

    @field_validator("id", mode="after")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        return check_channel_id(v) if v else ""

    @field_validator("name", mode="after")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) > NAME_MAX_LEN or not cleaned.isprintable():
            msg = f"name 须为可打印且 ≤{NAME_MAX_LEN} 字符"
            raise ValueError(msg)
        return cleaned

    @field_validator("preset", mode="after")
    @classmethod
    def _validate_preset(cls, v: str) -> str:
        if not v:
            return "custom"
        cleaned = v.strip().lower()
        if cleaned not in PRESET_IDS:
            msg = f"preset ∈ {sorted(PRESET_IDS)}"
            raise ValueError(msg)
        return cleaned

    @field_validator("base_url", mode="after")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        return validate_base_url(v)

    @field_validator("protocol", mode="after")
    @classmethod
    def _validate_protocol(cls, v: str) -> str:
        return validate_dialect(v or "auto")

    @field_validator("models", mode="after")
    @classmethod
    def _validate_models_cap(cls, v: list[ModelEntry]) -> list[ModelEntry]:
        return _dedupe_and_cap_models(v)

    @field_validator("priority", mode="before")
    @classmethod
    def _validate_priority(cls, v: object) -> int:
        return check_priority(v)

    @field_validator("max_concurrency", mode="before")
    @classmethod
    def _validate_max_concurrency(cls, v: object) -> int | None:
        return check_max_concurrency(v)

    @field_validator("key_env", mode="after")
    @classmethod
    def _validate_key_env(cls, v: str) -> str:
        return check_key_env(v)

    @model_validator(mode="after")
    def _validate_credentials_and_name(self) -> ChannelInput:
        if self.clear_credentials and (self.api_key or self.key_env):
            msg = "clear_credentials 与 api_key/key_env 互斥"
            raise ValueError(msg)
        if self.api_key and self.key_env:
            msg = "api_key 与 key_env 互斥——同渠道只能带一种凭据引用"
            raise ValueError(msg)
        if not self.name:
            self.name = default_channel_name(self.base_url)
        return self


class ChannelRecord(ChannelInput):
    """落盘渠道记录（带非空稳定 ``id`` 与服务端独占 ``last_probe``）。"""

    id: StrictStr
    clear_credentials: StrictBool = Field(default=False, exclude=True)
    last_probe: ProbeReport | None = None

    @field_validator("id", mode="after")
    @classmethod
    def _require_nonempty_id(cls, v: str) -> str:
        return check_channel_id(v)


class RouteConfig(BaseModel):
    """路由选择小节（``channel_id`` 钉死渠道或 ``"auto"`` + 逻辑模型名）。"""

    model_config = ConfigDict(extra="ignore")

    channel_id: StrictStr = "auto"
    model: StrictStr = ""

    @field_validator("channel_id", "model", mode="before")
    @classmethod
    def _coerce_none(cls, v: object) -> object:
        return _none_to_empty(v)

    @field_validator("channel_id", mode="after")
    @classmethod
    def _validate_channel_id(cls, v: str) -> str:
        return v or "auto"

    @field_validator("model", mode="after")
    @classmethod
    def _validate_route_model(cls, v: str) -> str:
        return validate_model(v) if v.strip() else ""


class ChannelsFile(BaseModel):
    """``channels.json`` v2 顶层持久化契约。"""

    version: Literal[2] = SCHEMA_VERSION
    channels: list[ChannelRecord] = Field(default_factory=list)
    route: RouteConfig = Field(default_factory=RouteConfig)


# ---------------------------------------------------------------- HTTP API DTO


class PublicChannel(BaseModel):
    """API 公开渠道出参：不含 ``api_key``，仅报凭据状态与 env 变量名。"""

    id: str
    name: str
    preset: str
    base_url: str
    protocol: str
    models: list[ModelEntry]
    priority: int
    max_concurrency: int | None = None
    enabled: bool
    has_api_key: bool
    key_env: str
    has_env_key: bool
    last_probe: ProbeReport | None = None

    @classmethod
    def from_record(cls, c: ChannelRecord | Mapping[str, Any]) -> PublicChannel:
        """内部渠道记录/dict → 脱敏公开视图（``api_key`` 永不出参）。"""
        raw = c.model_dump() if isinstance(c, ChannelRecord) else dict(c)
        key_env = str(raw.get("key_env") or "")
        last_probe_raw = raw.get("last_probe")
        last_probe = (
            last_probe_raw
            if isinstance(last_probe_raw, ProbeReport)
            else (
                ProbeReport.model_validate(last_probe_raw)
                if isinstance(last_probe_raw, Mapping)
                else None
            )
        )
        return cls(
            id=str(raw["id"]),
            name=str(raw["name"]),
            preset=str(raw["preset"]),
            base_url=str(raw["base_url"]),
            protocol=str(raw["protocol"]),
            models=[
                m if isinstance(m, ModelEntry) else ModelEntry.model_validate(m)
                for m in raw.get("models") or ()
            ],
            priority=int(raw["priority"]),
            max_concurrency=raw.get("max_concurrency"),
            enabled=bool(raw["enabled"]),
            has_api_key=bool(raw.get("api_key")),
            key_env=key_env,
            has_env_key=bool(key_env and env_raw(key_env)),
            last_probe=last_probe,
        )


def public_channel(c: ChannelRecord | Mapping[str, Any]) -> dict[str, Any]:
    """Channel → 公开脱敏 dict（兼容外部 dict 消费面，底层复用 ``PublicChannel``）。"""
    return PublicChannel.from_record(c).model_dump()


class ChannelsViewResponse(BaseModel):
    """``GET/PUT /api/channels`` 与 ``POST /api/channels/route`` 统一出参。"""

    channels: list[PublicChannel]
    route: RouteConfig
    active_id: str
    active_model: str
    cooling: list[str]


class ChannelsPutRequest(BaseModel):
    """``PUT /api/channels`` 整表替换请求体。"""

    model_config = ConfigDict(extra="ignore")

    channels: list[ChannelInput]
    route: RouteConfig | None = None

    @field_validator("channels", mode="after")
    @classmethod
    def _cap_channels(cls, v: list[ChannelInput]) -> list[ChannelInput]:
        if len(v) > MAX_CHANNELS:
            msg = f"channels 至多 {MAX_CHANNELS} 条"
            raise ValueError(msg)
        return v


class RouteUpdateRequest(RouteConfig):
    """``POST /api/channels/route`` 路由选择写请求体。"""


class ChannelPresetItem(BaseModel):
    """单条服务商预设出参（附当前环境 ``has_env_key`` 探测位）。"""

    id: str
    name: str
    protocol: str
    base_url: str
    models: list[str]
    key_env: str
    has_env_key: bool


class ChannelPresetsResponse(BaseModel):
    """``GET /api/channels/presets`` 预设目录响应。"""

    presets: list[ChannelPresetItem]


class ChannelProbeByIdRequest(BaseModel):
    """``POST /api/channels/probe`` 按渠道 id 探测请求体。"""

    model_config = ConfigDict(extra="ignore")

    id: StrictStr
    models: list[str] | None = None

    @field_validator("id", mode="after")
    @classmethod
    def _require_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            msg = "id 须为非空 string"
            raise ValueError(msg)
        return cleaned

    @field_validator("models", mode="before")
    @classmethod
    def _validate_selector(cls, v: object) -> list[str] | None:
        if v is None:
            return None
        return check_model_names(v)


class ChannelProbeBareRequest(BaseModel):
    """``POST /api/channels/probe`` 裸端点直探请求体（强制显式 ``api_key`` 防 exfil）。"""

    model_config = ConfigDict(extra="ignore")

    id: Literal[""] = ""
    base_url: StrictStr
    api_key: StrictStr
    protocol: StrictStr = "auto"
    models: list[ModelEntry] = Field(default_factory=list)

    @field_validator("id", "protocol", mode="before")
    @classmethod
    def _coerce_none(cls, v: object) -> object:
        return _none_to_empty(v)

    @field_validator("models", mode="before")
    @classmethod
    def _coerce_none_models(cls, v: object) -> object:
        return _none_to_list(v)

    @field_validator("base_url", mode="after")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        return validate_base_url(v)

    @field_validator("api_key", mode="after")
    @classmethod
    def _require_api_key(cls, v: str) -> str:
        if not v:
            msg = "裸端点探测须显式 api_key"
            raise ValueError(msg)
        return v

    @field_validator("protocol", mode="after")
    @classmethod
    def _validate_protocol(cls, v: str) -> str:
        return validate_dialect(v or "auto")

    @field_validator("models", mode="after")
    @classmethod
    def _validate_models_cap(cls, v: list[ModelEntry]) -> list[ModelEntry]:
        return _dedupe_and_cap_models(v)


ChannelProbeRequest = ChannelProbeByIdRequest | ChannelProbeBareRequest


def default_channel() -> ChannelRecord:
    """全新安装默认播种渠道：内建网关端点（无落盘 key，走约定 env 凭据）。"""
    return ChannelRecord(
        id="default",
        name=default_channel_name(DEFAULT_BASE_URL),
        preset="gateway",
        base_url=DEFAULT_BASE_URL,
        protocol="auto",
        models=[ModelEntry(model=DEFAULT_MODEL)],
        priority=PRIORITY_STEP,
        max_concurrency=None,
        enabled=True,
        api_key="",
        key_env=PROVIDER_KEY_ENV["gateway"],
        last_probe=None,
    )
