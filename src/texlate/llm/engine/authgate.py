"""auth 失败分类与连续熔断闸，防凭证失效时静默回退整篇。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from texlate.llm.gateway.errors import (
    HTTP_FORBIDDEN,
    HTTP_UNAUTHORIZED,
    AuthError,
    ChatError,
)

if TYPE_CHECKING:
    from texlate.llm.types import ChunkResult


def _is_auth_error(e: BaseException) -> bool:
    """Auth 类失败判定：401/403（AuthError 或裸 status 命中）。"""
    return isinstance(e, AuthError) or (
        isinstance(e, ChatError) and e.status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN)
    )


def _kind_of(e: BaseException) -> str:
    """异常 → ``ChunkResult.error_kind``：auth | provider | crash。"""
    if isinstance(e, ChatError):
        return "auth" if _is_auth_error(e) else "provider"
    return "crash"


class AuthTrippedError(AuthError):
    """连续 auth-fail 熔断信号；继承 ``AuthError`` 复用既有 auth 错误归类。"""


@dataclass
class AuthGate:
    """单次 ``run()`` 内的连续 auth-fail 计数闸。"""

    threshold: int = 3
    consecutive: int = 0
    auth_failures: int = 0
    non_auth: int = 0
    tripped: bool = False

    def record(self, r: ChunkResult) -> None:
        """逐结果入账；缓存命中等未发请求的结果（``attempts==0`` 且无 error_kind）不清零也不计分母。"""
        if r.error_kind == "auth":
            self.consecutive += 1
            self.auth_failures += 1
            if 0 < self.threshold <= self.consecutive:
                self.tripped = True
        elif r.attempts > 0 or r.error_kind:
            self.consecutive = 0
            self.non_auth += 1

    @property
    def all_failed(self) -> bool:
        """本 run 是否「全 auth 败」——已熔断，或有 auth-fail 且零成功请求。"""
        return self.tripped or (self.auth_failures > 0 and self.non_auth == 0)
