"""``/api/files/{task_id}`` 产物清单响应模型。"""

from __future__ import annotations

from pydantic import BaseModel


class FileEntry(BaseModel):
    """单条已登记的任务产物元数据。"""

    bytes: int | None = None
    sha256: str | None = None
    created_at: float
    url: str


class FileManifestResponse(BaseModel):
    """按数据库产物类型索引的产物清单响应（``GET /api/files/{task_id}``）。"""

    artifacts: dict[str, FileEntry]


__all__ = [
    "FileEntry",
    "FileManifestResponse",
]
