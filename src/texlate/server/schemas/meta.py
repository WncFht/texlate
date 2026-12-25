"""Health / meta schemas for ``GET /api/health``."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CompilerAvailability(BaseModel):
    """Local compiler / sidecar availability flags."""

    model_config = ConfigDict(populate_by_name=True)

    hjfy_pdflatex: bool = Field(alias="hjfy-pdflatex")
    xelatex: bool
    babeldoc: bool


class LocalHealthResponse(BaseModel):
    """``GET /api/health`` payload in ``local`` mode."""

    ok: bool
    version: str
    commit: str
    started_at: str
    compilers: CompilerAvailability
    data_dir: str


class ServerHealthResponse(BaseModel):
    """``GET /api/health`` payload in ``server`` (multi-tenant) mode."""

    ok: bool
    db: bool
    queue_depth: int | None = None


HealthResponse = LocalHealthResponse | ServerHealthResponse

__all__ = [
    "CompilerAvailability",
    "HealthResponse",
    "LocalHealthResponse",
    "ServerHealthResponse",
]
