"""``GET / PUT /api/settings`` 读写接口的 Pydantic v2 模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from texlate.server.schemas.common import (
    EngineName,
    TargetLang,
    omit_none,
)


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
    """设置局部更新请求体；未识别的额外键不落盘并在响应 ``ignored`` 中回显。"""

    model_config = ConfigDict(extra="allow")

    target_lang: TargetLang | None = omit_none()
    glossary: StrictStr | None = omit_none()
    glossary_dir: StrictStr | None = omit_none()
    concurrency: int | None = omit_none()
    compile_timeout: float | None = omit_none()
    engine: EngineName | None = omit_none()
    context_guidance: StrictBool | None = omit_none()
    cors_origins: list[StrictStr] | None = omit_none()
    quota_max_tasks: int | None = omit_none()
    quota_max_bytes: int | None = omit_none()
    retention_days: int | None = omit_none()
    retention_max_gb: int | None = omit_none()


__all__ = [
    "SettingsPutRequest",
    "SettingsResponse",
]
