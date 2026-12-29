"""alphaXiv 发现页代理接口模型与筛选枚举。"""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict

from texlate.server.schemas.common import omit_none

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


class DiscoverTopic(BaseModel):
    """alphaXiv 主题的榜单筛选值和网页标签。"""

    value: str
    label: str


class DiscoverCategory(DiscoverTopic):
    """保留官网学科、子类和自定义主题的层次。"""

    subcategories: list[DiscoverTopic]
    custom_categories: list[DiscoverTopic]


class DiscoverPaper(BaseModel):
    """alphaXiv 列表代理返回的单篇论文卡片。"""

    model_config = ConfigDict(extra="allow")

    id: str | None = omit_none()
    paper_group_id: str | None = omit_none()
    universal_paper_id: str | None = omit_none()
    canonical_id: str | None = omit_none()
    title: str | None = omit_none()
    source_name: str | None = omit_none()
    abstract: str | None = omit_none()
    feed_description: str | None = omit_none()
    image_url: str | None = omit_none()
    topics: list[str] | None = omit_none()
    github_stars: int | None = omit_none()
    github_url: str | None = omit_none()
    publication_date: str | None = omit_none()
    authors: Any = None
    organization_info: Any = None
    paper_summary: dict[str, Any] | None = omit_none()
    metrics: dict[str, Any] | None = omit_none()


class DiscoverFeedResponse(BaseModel):
    """``GET /api/discover/feed`` 透明代理响应。"""

    model_config = ConfigDict(extra="allow")

    papers: list[DiscoverPaper] | None = omit_none()
    page: int | None = omit_none()


class DiscoverHit(BaseModel):
    """``GET /api/discover/search`` 快速搜索建议条目。"""

    model_config = ConfigDict(extra="allow")

    link: str | None = omit_none()
    paperId: str | None = omit_none()  # noqa: N815 -- alphaXiv 线协议键名
    title: str | None = omit_none()
    snippet: str | None = omit_none()


class AxSummary(BaseModel):
    """结构化 AI 论文导读摘要卡片。"""

    model_config = ConfigDict(extra="allow")

    summary: str | None = omit_none()
    feedDescription: str | None = None  # noqa: N815 -- alphaXiv 线协议键名
    originalProblem: list[str] | None = omit_none()  # noqa: N815 -- alphaXiv 线协议键名
    solution: list[str] | None = omit_none()
    keyInsights: list[str] | None = omit_none()  # noqa: N815 -- alphaXiv 线协议键名
    results: list[str] | None = omit_none()


class AxCitation(BaseModel):
    """alphaXiv 导读中的关联引用条目。"""

    model_config = ConfigDict(extra="allow")

    title: str | None = omit_none()
    fullCitation: str | None = omit_none()  # noqa: N815 -- alphaXiv 线协议键名
    justification: str | None = omit_none()
    alphaxivLink: str | None = omit_none()  # noqa: N815 -- alphaXiv 线协议键名


class DiscoverOverviewResponse(BaseModel):
    """``GET /api/discover/overview/{arxiv_id}`` 响应。"""

    available: bool
    lang: str | None = omit_none()
    arxiv_id: str | None = omit_none()
    alphaxiv_url: str | None = omit_none()
    title: str | None = omit_none()
    abstract: str | None = omit_none()
    summary: AxSummary | None = None
    overview: str | dict[str, Any] | None = None
    citations: list[AxCitation] | None = None


__all__ = [
    "FEED_INTERVALS",
    "FEED_SORTS",
    "AxCitation",
    "AxSummary",
    "DiscoverCategory",
    "DiscoverFeedResponse",
    "DiscoverHit",
    "DiscoverOverviewResponse",
    "DiscoverPaper",
    "DiscoverTopic",
    "FeedInterval",
    "FeedSort",
]
