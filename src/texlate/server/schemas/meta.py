"""``GET /api/health`` 健康检查响应模型。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from texlate.server.schemas.common import omit_none


class CompilerAvailability(BaseModel):
    """本地编译引擎与辅助工具可用状态。"""

    model_config = ConfigDict(populate_by_name=True)

    hjfy_pdflatex: bool = Field(alias="hjfy-pdflatex")
    xelatex: bool
    babeldoc: bool


class LocalHealthResponse(BaseModel):
    """本地单机模式下的 ``GET /api/health`` 响应。"""

    mode: Literal["local"]
    ok: bool
    version: str
    commit: str
    started_at: str
    compilers: CompilerAvailability
    data_dir: str


class ServerHealthResponse(BaseModel):
    """多租户服务端模式下的 ``GET /api/health`` 响应。"""

    mode: Literal["server"]
    ok: bool
    db: bool
    queue_depth: int | None = omit_none()


HealthResponse = Annotated[
    LocalHealthResponse | ServerHealthResponse,
    Field(discriminator="mode"),
]

__all__ = [
    "CompilerAvailability",
    "HealthResponse",
    "LocalHealthResponse",
    "ServerHealthResponse",
]
