"""Citation metadata lookup and kept-reference schemas."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class RefLookupItem(BaseModel):
    """Single citation clue sent to ``POST /api/refs/lookup``."""

    key: str
    arxivId: str | None = None  # noqa: N815 -- refs wire key
    doi: str | None = None


class RefsLookupRequest(BaseModel):
    """Request body for ``POST /api/refs/lookup``."""

    refs: list[RefLookupItem]


class RefMeta(BaseModel):
    """Resolved remote bibliographic metadata for a reference."""

    title: str | None = None
    authors: list[str] | None = None
    year: int | None = None
    venue: str | None = None
    citationCount: int | None = None  # noqa: N815 -- S2/refs wire key
    tldr: str | None = None
    arxivId: str | None = None  # noqa: N815 -- S2/refs wire key
    doi: str | None = None


class RefsLookupResponse(BaseModel):
    """Response for ``POST /api/refs/lookup``."""

    meta: dict[str, RefMeta]
    degraded: bool = False


class KeptRef(BaseModel):
    """Self-contained kept-reference snapshot persisted per task."""

    model_config = ConfigDict(extra="allow")

    label: str | None = None
    text: str | None = None
    arxivId: str | None = None  # noqa: N815 -- kept ref wire key
    doi: str | None = None
    meta: RefMeta | None = None


class KeptRefsResponse(BaseModel):
    """Response for ``GET /api/task/{task_id}/refs/kept``."""

    kept: dict[str, KeptRef]


class KeptRefPutRequest(BaseModel):
    """Request body for ``PUT /api/task/{task_id}/refs/kept``."""

    key: str
    payload: KeptRef | None = None


class KeptRefStatusResponse(BaseModel):
    """Mutation response for ``PUT`` / ``DELETE`` kept-reference endpoints."""

    kept: bool


__all__ = [
    "KeptRef",
    "KeptRefPutRequest",
    "KeptRefStatusResponse",
    "KeptRefsResponse",
    "RefLookupItem",
    "RefMeta",
    "RefsLookupRequest",
    "RefsLookupResponse",
]
