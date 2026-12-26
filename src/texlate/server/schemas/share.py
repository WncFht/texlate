"""``POST /api/task/{task_id}/share/pack`` 共享包打包响应模型。"""

from __future__ import annotations

from pydantic import BaseModel


class SharePackResponse(BaseModel):
    """共享译文缓存包打包响应。"""

    share_key: str
    url: str
    bytes: int


__all__ = ["SharePackResponse"]
