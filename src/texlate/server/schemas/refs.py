"""参考文献元数据查询与收藏（kept refs）接口的 Pydantic v2 模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from texlate.server.schemas.common import omit_none


class RefLookupItem(BaseModel):
    """提交给 ``POST /api/refs/lookup`` 的单条引用线索。"""

    key: str
    arxivId: str | None = omit_none()  # noqa: N815 -- 线协议键名
    doi: str | None = omit_none()


class RefsLookupRequest(BaseModel):
    """``POST /api/refs/lookup`` 请求体。"""

    refs: list[RefLookupItem] = Field(max_length=400)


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


class RefsLookupResponse(BaseModel):
    """``POST /api/refs/lookup`` 响应。"""

    meta: dict[str, RefMeta]
    degraded: bool = False


class KeptRef(BaseModel):
    """按任务持久化的自包含收藏文献快照。"""

    model_config = ConfigDict(extra="allow")

    label: str | None = omit_none()
    text: str | None = omit_none()
    arxivId: str | None = omit_none()  # noqa: N815 -- 收藏文献线协议键名
    doi: str | None = omit_none()
    meta: RefMeta | None = omit_none()


class KeptRefsResponse(BaseModel):
    """``GET /api/task/{task_id}/refs/kept`` 响应。"""

    kept: dict[str, KeptRef | dict[str, Any]]


class KeptRefPutRequest(BaseModel):
    """``PUT /api/task/{task_id}/refs/kept`` 请求体（``payload=null`` 表示取消收藏）。"""

    key: StrictStr = Field(min_length=1, max_length=160)
    payload: KeptRef | dict[str, Any] | None = None


class KeptRefStatusResponse(BaseModel):
    """收藏写入或删除操作的状态确认响应。"""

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
