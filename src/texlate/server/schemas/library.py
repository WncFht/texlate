"""论文库分组、双语章节索引和按需摘要的请求与响应。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LibraryAction(BaseModel):
    """一次分组或索引编辑。移回未分组时显式传入空的 group_id。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["create", "rename", "delete", "move", "dismiss", "enrich"]
    task_id: str | None = None
    group_id: str | None = None
    name: str | None = Field(None, min_length=1, max_length=80)


class LibraryGroup(BaseModel):
    """用户创建的分组。"""

    id: str
    name: str


class LibrarySection(BaseModel):
    """标题及当前章节首个可定位的译块，没有目标时 seq 为空。"""

    title: str
    original: str
    level: int
    seq: int | None


class LibrarySuggestion(BaseModel):
    """已有分组或重复出现的主题，不改变论文归属。"""

    name: str
    group_id: str | None
    shared_topics: list[str]
    paper_count: int | None


class LibraryPaper(BaseModel):
    """每个译本保留独立的摘要、关键词及段落定位。"""

    group_id: str | None
    abstract: str
    abstract_original: str
    sections: list[LibrarySection]
    keywords: list[str]
    summary: str
    enriched: bool
    suggestion: LibrarySuggestion | None


class LibraryResponse(BaseModel):
    """论文信息以任务 ID 为键，同一 arXiv 论文的不同译本共享分组。"""

    groups: list[LibraryGroup]
    papers: dict[str, LibraryPaper]
