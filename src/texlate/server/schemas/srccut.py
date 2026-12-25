"""LaTeX source-cut schemas for ``POST /api/task/{task_id}/latex``."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

LatexCutMode = Literal["sent", "whole"]


class LatexCutRequest(BaseModel):
    """Request body for ``POST /api/task/{task_id}/latex``."""

    seqs: list[int]
    head: str | None = None
    tail: str | None = None
    mode: LatexCutMode = "sent"
    gaps: bool = True


class LatexCutResponse(BaseModel):
    """Response for ``POST /api/task/{task_id}/latex``."""

    latex: str
    chunks: int
    files: list[str]
    mode_used: LatexCutMode
    approx: bool | None = None
    truncated: bool | None = None


__all__ = [
    "LatexCutMode",
    "LatexCutRequest",
    "LatexCutResponse",
]
