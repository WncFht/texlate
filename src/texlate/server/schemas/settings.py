"""Settings schemas for ``GET / PUT /api/settings``."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from texlate.server.schemas.common import (  # noqa: TC001 -- Pydantic runtime schema evaluation
    EngineName,
    TargetLang,
)


class SettingsResponse(BaseModel):
    """Normalized settings payload (12 policy/quota fields + optional ``ignored`` echo)."""

    target_lang: TargetLang
    glossary: str
    glossary_dir: str | None = None
    concurrency: int
    compile_timeout: float
    engine: EngineName
    context_guidance: bool
    cors_origins: list[str] | None = None
    quota_max_tasks: int
    quota_max_bytes: int
    retention_days: int
    retention_max_gb: int
    ignored: list[str] | None = None


class SettingsPutRequest(BaseModel):
    """Partial settings update payload; unknown keys are echoed in ``ignored``."""

    model_config = ConfigDict(extra="allow")

    target_lang: TargetLang | None = None
    glossary: str | None = None
    glossary_dir: str | None = None
    concurrency: int | None = None
    compile_timeout: float | None = None
    engine: EngineName | None = None
    context_guidance: bool | None = None
    cors_origins: list[str] | None = None
    quota_max_tasks: int | None = None
    quota_max_bytes: int | None = None
    retention_days: int | None = None
    retention_max_gb: int | None = None


__all__ = [
    "SettingsPutRequest",
    "SettingsResponse",
]
