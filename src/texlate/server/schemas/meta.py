"""``GET /api/health`` 健康检查与本地工具安装响应模型。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from texlate.server.schemas.common import omit_none


class CompilerAvailability(BaseModel):
    """本地编译引擎、基础宏包与辅助工具可用状态。"""

    model_config = ConfigDict(populate_by_name=True)

    hjfy_pdflatex: bool = Field(alias="hjfy-pdflatex")
    xelatex: bool
    babeldoc: bool
    tex_packages: bool
    pymupdf: bool


class EnvOverrideStatus(BaseModel):
    """启动环境变量对渠道路由的覆盖状态（与 ``AppDeps.auth`` 同源）。"""

    active: bool
    base_url: bool
    model: bool
    effective_model: str


class ReadinessStatus(BaseModel):
    """首页就绪汇总状态（``compiler`` 与 ``credential`` 与执行链严格同源）。"""

    compiler: bool
    credential: bool


class LocalHealthResponse(BaseModel):
    """本地单机模式下的 ``GET /api/health`` 响应。"""

    mode: Literal["local"]
    ok: bool
    version: str
    commit: str
    started_at: str
    compilers: CompilerAvailability
    env_override: EnvOverrideStatus
    ready: ReadinessStatus
    platform: str
    data_dir: str


class ServerHealthResponse(BaseModel):
    """多租户服务端模式下的 ``GET /api/health`` 响应。"""

    mode: Literal["server"]
    ok: bool
    db: bool
    queue_depth: int | None = omit_none()


class InstallToolResponse(BaseModel):
    """``POST /api/tools/install-hjfy`` 本地工具安装响应。"""

    ok: bool
    path: str
    version: str


HealthResponse = Annotated[
    LocalHealthResponse | ServerHealthResponse,
    Field(discriminator="mode"),
]

__all__ = [
    "CompilerAvailability",
    "EnvOverrideStatus",
    "HealthResponse",
    "InstallToolResponse",
    "LocalHealthResponse",
    "ReadinessStatus",
    "ServerHealthResponse",
]
