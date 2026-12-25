"""Shared-cache pack schemas for ``POST /api/task/{task_id}/share/pack``."""

from __future__ import annotations

from pydantic import BaseModel


class SharePackResponse(BaseModel):
    """Response for ``POST /api/task/{task_id}/share/pack``."""

    share_key: str
    url: str
    bytes: int


__all__ = ["SharePackResponse"]
