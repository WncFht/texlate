"""参考文献索引（``bib.json``）、元数据查询与收藏（kept refs）接口的 Pydantic v2 模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, StrictBool, StrictStr

from texlate.server.schemas.common import omit_none

BibSource = Literal["bbl", "biblatex", "tex_bibitem", "bib", "html", "none"]


class BibEntry(BaseModel):
    """``bib.json`` 单条权威参考文献记录（数组序即文献表序）。"""

    key: str
    label: str
    text: str
    title: str | None = omit_none()
    authors: list[str] | None = omit_none()
    year: int | None = omit_none()
    venue: str | None = omit_none()
    arxivId: str | None = omit_none()  # noqa: N815 -- 线协议键名
    doi: str | None = omit_none()
    url: str | None = omit_none()


class BibDoc(BaseModel):
    """``GET /api/task/{task_id}/bib`` 响应及 ``bib.json`` 产物契约。"""

    v: Literal[1] = 1
    source: BibSource
    has_bib_src: bool
    entries: list[BibEntry]


class RefMeta(BaseModel):
    """远端解析得到的参考文献元数据。"""

    title: str | None = omit_none()
    authors: list[str] | None = omit_none()
    year: int | None = omit_none()
    venue: str | None = omit_none()
    citationCount: int | None = omit_none()  # noqa: N815 -- S2 线协议键名
    tldr: str | None = omit_none()
    arxivId: str | None = omit_none()  # noqa: N815 -- S2 线协议键名
    doi: str | None = omit_none()


class RefsMetaResponse(BaseModel):
    """``GET /api/task/{task_id}/refs/meta`` 响应。"""

    meta: dict[str, RefMeta]
    degraded: bool = False


class KeptRefsResponse(BaseModel):
    """``GET /api/task/{task_id}/refs/kept`` 响应。"""

    keys: list[str]


class KeptRefPutRequest(BaseModel):
    """``PUT /api/task/{task_id}/refs/kept`` 请求体。"""

    key: StrictStr = Field(min_length=1, max_length=160)
    kept: StrictBool


class KeptRefStatusResponse(BaseModel):
    """收藏写入操作的状态确认响应。"""

    kept: bool


__all__ = [
    "BibDoc",
    "BibEntry",
    "BibSource",
    "KeptRefPutRequest",
    "KeptRefStatusResponse",
    "KeptRefsResponse",
    "RefMeta",
    "RefsMetaResponse",
]
