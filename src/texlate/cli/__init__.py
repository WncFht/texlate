"""texlate 命令行入口。"""

from __future__ import annotations

# 静态导入各子命令模块以向 Typer 应用注册全部命令。
from texlate.cli import (  # noqa: F401 -- 副作用导入以注册 Typer 子命令
    channels,
    doctor,
    export,
    fetch,
    parse,
    run,
    service,
    share,
    tools,
    version,
    web,
)
from texlate.cli.common import app

__all__ = ["app"]
