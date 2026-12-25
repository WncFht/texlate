"""Artifact manifest schemas for ``/api/files/{task_id}``."""

from __future__ import annotations

from pydantic import BaseModel


class FileEntry(BaseModel):
    """Single registered task artifact entry."""

    bytes: int | None = None
    sha256: str | None = None
    created_at: float
    url: str


class FileManifestResponse(BaseModel):
    """Artifact manifest keyed by DB artifact kind (``GET /api/files/{task_id}``)."""

    artifacts: dict[str, FileEntry]


__all__ = [
    "FileEntry",
    "FileManifestResponse",
]
