"""alphaXiv discover proxy schemas and feed filter enums."""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict

FEED_SORTS: Final[tuple[str, ...]] = (
    "Hot",
    "Comments",
    "Views",
    "Likes",
    "GitHub",
    "Recent",
)
FEED_INTERVALS: Final[tuple[str, ...]] = (
    "3 Days",
    "7 Days",
    "30 Days",
    "90 Days",
    "All time",
)

FeedSort = Literal["Hot", "Comments", "Views", "Likes", "GitHub", "Recent"]
FeedInterval = Literal["3 Days", "7 Days", "30 Days", "90 Days", "All time"]


class DiscoverPaper(BaseModel):
    """Single paper card returned by alphaXiv feed proxy."""

    model_config = ConfigDict(extra="allow")

    id: str | None = None
    paper_group_id: str | None = None
    universal_paper_id: str | None = None
    canonical_id: str | None = None
    title: str | None = None
    abstract: str | None = None
    feed_description: str | None = None
    image_url: str | None = None
    topics: list[str] | None = None
    github_stars: int | None = None
    github_url: str | None = None
    publication_date: str | None = None
    authors: Any = None
    organization_info: Any = None
    paper_summary: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None


class DiscoverFeedResponse(BaseModel):
    """Response for ``GET /api/discover/feed`` (transparent upstream pass-through)."""

    model_config = ConfigDict(extra="allow")

    papers: list[DiscoverPaper] | None = None
    page: int | None = None


class DiscoverHit(BaseModel):
    """Fast-search suggestion entry returned by ``GET /api/discover/search``."""

    model_config = ConfigDict(extra="allow")

    link: str | None = None
    paperId: str | None = None  # noqa: N815 -- alphaXiv wire key
    title: str | None = None
    snippet: str | None = None


class AxSummary(BaseModel):
    """Structured AI overview summary card."""

    model_config = ConfigDict(extra="allow")

    summary: str | None = None
    feedDescription: str | None = None  # noqa: N815 -- alphaXiv wire key
    originalProblem: list[str] | None = None  # noqa: N815 -- alphaXiv wire key
    solution: list[str] | None = None
    keyInsights: list[str] | None = None  # noqa: N815 -- alphaXiv wire key
    results: list[str] | None = None


class AxCitation(BaseModel):
    """Related citation entry in alphaXiv overview."""

    model_config = ConfigDict(extra="allow")

    title: str | None = None
    fullCitation: str | None = None  # noqa: N815 -- alphaXiv wire key
    justification: str | None = None
    alphaxivLink: str | None = None  # noqa: N815 -- alphaXiv wire key


class DiscoverOverviewResponse(BaseModel):
    """Response for ``GET /api/discover/overview/{arxiv_id}``."""

    available: bool
    lang: str | None = None
    arxiv_id: str | None = None
    alphaxiv_url: str | None = None
    title: str | None = None
    abstract: str | None = None
    summary: AxSummary | None = None
    overview: str | dict[str, Any] | None = None
    citations: list[AxCitation] | None = None


__all__ = [
    "FEED_INTERVALS",
    "FEED_SORTS",
    "AxCitation",
    "AxSummary",
    "DiscoverFeedResponse",
    "DiscoverHit",
    "DiscoverOverviewResponse",
    "DiscoverPaper",
    "FeedInterval",
    "FeedSort",
]
