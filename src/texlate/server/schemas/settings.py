"""``GET / PUT /api/settings`` 读写接口与单源配置校验模型（``SettingsModel``）。"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationInfo,
    field_validator,
)

from texlate.compile.engine import DEFAULT_TIMEOUT
from texlate.llm.types import DEFAULT_CONCURRENCY
from texlate.server.schemas.common import EngineName, TargetLang, omit_none

log = logging.getLogger(__name__)

DEFAULT_COMPILE_TIMEOUT_S: Final[float] = DEFAULT_TIMEOUT
COMPILE_TIMEOUT_MAX_S: Final[float] = 86400.0
CONCURRENCY_MIN: Final[int] = 1
CONCURRENCY_MAX: Final[int] = 16
_FALSE_WORDS: Final = frozenset({"0", "false", "no", "off", ""})


def _check_utf8_str(value: str, name: str) -> str:
    """拒绝孤 surrogate 等不可 UTF-8 编码字符。"""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as e:
        msg = f"{name} 含不可编码字符"
        raise ValueError(msg) from e
    return value


def _is_tolerant(info: ValidationInfo) -> bool:
    return bool((info.context or {}).get("tolerant", False))


def _coerce_int_tolerant(value: object) -> int:
    if isinstance(value, bool) or not isinstance(
        value, (str, bytes, bytearray, int, float)
    ):
        msg = "invalid int"
        raise ValueError(msg)  # noqa: TRY004 -- Pydantic validator requires ValueError
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as e:
        msg = "invalid int"
        raise ValueError(msg) from e


def parse_origin(value: object) -> str | None:
    """将 CORS origin 归一为小写 ``scheme://host[:port]``；非法返回 ``None``。"""
    o = str(value or "").strip().rstrip("/")
    if not o:
        return None
    try:
        o.encode("utf-8")
    except UnicodeEncodeError:
        return None
    try:
        u = urlsplit(o)
        port = u.port
    except ValueError:
        return None
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or "@" in u.netloc
        or (port is None and u.netloc.endswith(":"))
        or u.query
        or u.fragment
        or u.path not in ("", "/")
    ):
        return None
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    if port == (80 if u.scheme == "http" else 443):
        port = None
    netloc = host if port is None else f"{host}:{port}"
    return f"{u.scheme}://{netloc}"


class SettingsModel(BaseModel):
    """``settings.json`` 12 项配置的唯一 Pydantic v2 校验与默认值事实源。

    写盘默认严格（拒绝 ``bool`` 冒充 ``int``/``float`` 及 ``NaN``/``Inf``）；
    读盘通过 ``context={"verify_glossary_dir": False, "tolerant": True}`` 容错收编。
    """

    model_config = ConfigDict(extra="ignore")

    target_lang: TargetLang = "zh-CN"
    glossary: StrictStr = ""
    glossary_dir: StrictStr = ""
    concurrency: StrictInt = Field(default=DEFAULT_CONCURRENCY)
    compile_timeout: StrictFloat = Field(
        default=DEFAULT_COMPILE_TIMEOUT_S, allow_inf_nan=False
    )
    engine: EngineName = "auto"
    context_guidance: StrictBool = True
    cors_origins: list[StrictStr] = Field(default_factory=list)
    quota_max_tasks: StrictInt = Field(default=0, ge=0)
    quota_max_bytes: StrictInt = Field(default=0, ge=0)
    retention_days: StrictInt = Field(default=0, ge=0)
    retention_max_gb: StrictInt = Field(default=0, ge=0)

    @field_validator("glossary", "glossary_dir", mode="before")
    @classmethod
    def _coerce_str_tolerant(cls, v: object, info: ValidationInfo) -> object:
        if not _is_tolerant(info) or isinstance(v, str):
            return v
        return "" if v is None else str(v)

    @field_validator("glossary", mode="after")
    @classmethod
    def _check_glossary(cls, v: str, info: ValidationInfo) -> str:
        if _is_tolerant(info):
            try:
                v.encode("utf-8")
            except UnicodeEncodeError:
                return ""
            return v
        return _check_utf8_str(v, "glossary")

    @field_validator("glossary_dir", mode="after")
    @classmethod
    def _check_glossary_dir(cls, v: str, info: ValidationInfo) -> str:
        if _is_tolerant(info):
            try:
                v.encode("utf-8")
            except UnicodeEncodeError:
                return ""
            return v
        raw = _check_utf8_str(v, "glossary_dir").strip()
        if not raw:
            return ""
        gdir = Path(raw).expanduser()
        if not gdir.is_absolute():
            msg = "glossary_dir 必须是绝对路径"
            raise ValueError(msg)
        if (info.context or {}).get("verify_glossary_dir", True) and not gdir.is_dir():
            msg = f"glossary_dir 不存在或不是目录: {gdir}"
            raise ValueError(msg)
        return str(gdir)

    @field_validator("concurrency", mode="before")
    @classmethod
    def _coerce_concurrency_tolerant(cls, v: object, info: ValidationInfo) -> object:
        if not _is_tolerant(info):
            return v
        n = _coerce_int_tolerant(v)
        return DEFAULT_CONCURRENCY if n == 0 else n

    @field_validator("concurrency", mode="after")
    @classmethod
    def _clamp_concurrency(cls, v: int) -> int:
        return max(CONCURRENCY_MIN, min(CONCURRENCY_MAX, v))

    @field_validator(
        "quota_max_tasks",
        "quota_max_bytes",
        "retention_days",
        "retention_max_gb",
        mode="before",
    )
    @classmethod
    def _coerce_quota_tolerant(cls, v: object, info: ValidationInfo) -> object:
        if not _is_tolerant(info):
            return v
        return max(0, _coerce_int_tolerant(v))

    @field_validator("compile_timeout", mode="before")
    @classmethod
    def _coerce_timeout_tolerant(cls, v: object, info: ValidationInfo) -> object:
        if not _is_tolerant(info):
            return v
        if isinstance(v, bool) or not isinstance(
            v, (str, bytes, bytearray, int, float)
        ):
            msg = "invalid compile_timeout"
            raise ValueError(msg)  # noqa: TRY004 -- Pydantic validator requires ValueError
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError) as e:
            msg = "invalid compile_timeout"
            raise ValueError(msg) from e
        if not math.isfinite(f) or not (0.0 < f <= COMPILE_TIMEOUT_MAX_S):
            return DEFAULT_COMPILE_TIMEOUT_S
        return f

    @field_validator("compile_timeout", mode="after")
    @classmethod
    def _clamp_compile_timeout(cls, v: float) -> float:
        if not math.isfinite(v) or v <= 0.0:
            msg = f"compile_timeout 须为大于 0 的有限秒数（clamp 1–{COMPILE_TIMEOUT_MAX_S:g}）"
            raise ValueError(msg)
        return max(1.0, min(COMPILE_TIMEOUT_MAX_S, float(v)))

    @field_validator("context_guidance", mode="before")
    @classmethod
    def _coerce_bool_tolerant(cls, v: object, info: ValidationInfo) -> object:
        if not _is_tolerant(info) or isinstance(v, bool):
            return v
        if v is None:
            return True
        if isinstance(v, str):
            return v.strip().lower() not in _FALSE_WORDS
        if isinstance(v, (int, float)):
            return bool(v)
        msg = "invalid bool"
        raise ValueError(msg)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _filter_origins_tolerant(cls, v: object, info: ValidationInfo) -> object:
        if not _is_tolerant(info):
            return v
        if not isinstance(v, list):
            return []
        out: list[str] = []
        for raw in v:
            origin = parse_origin(raw)
            if origin is None:
                log.warning("settings.json cors_origins 非法项已丢弃: %r", raw)
            else:
                out.append(origin)
        return list(dict.fromkeys(out))

    @field_validator("cors_origins", mode="after")
    @classmethod
    def _check_cors_origins(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for raw in v:
            origin = parse_origin(raw)
            if origin is None:
                msg = f"invalid cors origin: {raw!r}（须 http(s)://host[:port]）"
                raise ValueError(msg)
            out.append(origin)
        return list(dict.fromkeys(out))


SETTINGS_FIELDS: Final[tuple[str, ...]] = tuple(SettingsModel.model_fields)


class SettingsResponse(BaseModel):
    """归一化设置出参（12 项策略/配额键及可选 ``ignored`` 回显）。"""

    target_lang: TargetLang
    glossary: str
    glossary_dir: str | None = omit_none()
    concurrency: int
    compile_timeout: float
    engine: EngineName
    context_guidance: bool
    cors_origins: list[str] | None = omit_none()
    quota_max_tasks: int
    quota_max_bytes: int
    retention_days: int
    retention_max_gb: int
    ignored: list[str] | None = omit_none()


class SettingsPutRequest(BaseModel):
    """设置局部更新请求体；未识别额外键不落盘并在响应 ``ignored`` 中回显。"""

    model_config = ConfigDict(extra="allow")

    target_lang: TargetLang | None = omit_none()
    glossary: StrictStr | None = omit_none()
    glossary_dir: StrictStr | None = omit_none()
    concurrency: StrictInt | None = omit_none()
    compile_timeout: StrictFloat | None = omit_none(allow_inf_nan=False)
    engine: EngineName | None = omit_none()
    context_guidance: StrictBool | None = omit_none()
    cors_origins: list[StrictStr] | None = omit_none()
    quota_max_tasks: StrictInt | None = omit_none()
    quota_max_bytes: StrictInt | None = omit_none()
    retention_days: StrictInt | None = omit_none()
    retention_max_gb: StrictInt | None = omit_none()


__all__ = [
    "COMPILE_TIMEOUT_MAX_S",
    "CONCURRENCY_MAX",
    "CONCURRENCY_MIN",
    "DEFAULT_COMPILE_TIMEOUT_S",
    "SETTINGS_FIELDS",
    "SettingsModel",
    "SettingsPutRequest",
    "SettingsResponse",
    "parse_origin",
]
