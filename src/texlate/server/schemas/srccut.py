"""``POST /api/task/{task_id}/latex`` LaTeX 源码切片接口模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, field_validator

from texlate.server.schemas.common import omit_none

LatexCutMode = Literal["sent", "whole"]


class LatexCutRequest(BaseModel):
    """``POST /api/task/{task_id}/latex`` 请求体。"""

    seqs: list[StrictInt] = Field(min_length=1, max_length=300)
    head: StrictStr | None = omit_none()
    tail: StrictStr | None = omit_none()
    mode: LatexCutMode = "sent"
    gaps: StrictBool = True

    @field_validator("seqs", mode="after")
    @classmethod
    def _validate_seqs(cls, v: list[int]) -> list[int]:
        if any(x < 0 for x in v):
            msg = "seqs 元素须为非负整数"
            raise ValueError(msg)
        return list(dict.fromkeys(v))


class LatexCutResponse(BaseModel):
    """``POST /api/task/{task_id}/latex`` 响应。"""

    latex: str
    chunks: int
    files: list[str]
    mode_used: LatexCutMode
    approx: bool | None = omit_none()
    truncated: bool | None = omit_none()


__all__ = [
    "LatexCutMode",
    "LatexCutRequest",
    "LatexCutResponse",
]
