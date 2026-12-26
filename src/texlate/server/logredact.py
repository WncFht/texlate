"""日志脱敏装配模块（server 侧统一挂载入口）。

核心脱敏正则、``scrub`` 与 :class:`RedactFilter` 定义在 :mod:`texlate.core.logging`
（CLI 与服务端共用同一脱敏实现）；本模块提供 ``install_log_scrub`` 将脱敏过滤器
挂载到 root logger 及 uvicorn 相关 logger，并重新导出常用符号供服务端内部调用。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from texlate.core.logging import (
    SECRET_LOG_PATTERNS as _KEY_PATTERNS,  # noqa: F401 -- 名字面原样保留
)
from texlate.core.logging import (
    RedactFilter,
    scrub,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

__all__ = [
    "RedactFilter",
    "install_log_scrub",
    "scrub",
]

#: ``install_log_scrub`` 额外覆盖的具名 logger（uvicorn 系自带 handler，
#: propagate 链上各自独立判定；texlate 根包 logger 本身无 handler，
#: 挂上挡本源直写）。
_LOG_NAMES = ("texlate", "uvicorn", "uvicorn.error", "uvicorn.access")


def install_log_scrub(
    key_provider: Callable[[], Iterable[str]] | None = None,
) -> RedactFilter:
    """把 :class:`RedactFilter` 挂到 root logger 与其全部现有 handler。

    语义坑：logger 级 filter 只在记录「本源」logger 上判定，传播链上
    每个 handler 独立判定——所以 root logger 本体（拦直接
    ``logging.warning(...)`` 的本源记录）+ root handlers（拦
    ``texlate.*``/三方传播上来的记录）+ uvicorn 系私有 handler 都要挂。
    重复调用先卸旧 filter 再挂新的（key_provider 轮换/多次装配幂等）。
    须在 uvicorn log config 就绪后调用（app lifespan 起点）。
    """
    filt = RedactFilter(key_provider)
    loggers = [logging.getLogger(), *(logging.getLogger(n) for n in _LOG_NAMES)]
    for lg in loggers:
        # 快照后再卸——removeFilter 原地改 filters，边遍历边删会跳过后邻旧件
        for old in [f for f in lg.filters if isinstance(f, RedactFilter)]:
            lg.removeFilter(old)
        lg.addFilter(filt)
        for h in lg.handlers:
            for old in [f for f in h.filters if isinstance(f, RedactFilter)]:
                h.removeFilter(old)
            h.addFilter(filt)
    return filt
