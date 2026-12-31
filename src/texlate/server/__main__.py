"""``python -m texlate.server`` uvicorn 入口。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from texlate.core.config import (
    DEFAULT_BIND_HOST,
    DEFAULT_BIND_PORT,
    ENV_TRUST_TAILNET,
)
from texlate.core.fs import set_data_dir

_PORT_MAX = 65535


def _port(s: str) -> int:
    """校验 ``--port`` 合法范围，越界或非数字在 argparse 层直接报错退出。"""
    try:
        p = int(s)
    except ValueError:
        msg = f"--port 非数字：{s!r}"
        raise argparse.ArgumentTypeError(msg) from None
    if not 1 <= p <= _PORT_MAX:
        msg = f"--port 需在 1-{_PORT_MAX}：{p}"
        raise argparse.ArgumentTypeError(msg)
    return p


def main() -> None:
    """解析参数 → ``uvicorn.run(create_app(...))``。"""
    parser = argparse.ArgumentParser(prog="texlate.server")
    parser.add_argument("--host", default=DEFAULT_BIND_HOST)
    parser.add_argument("--port", type=_port, default=DEFAULT_BIND_PORT)
    parser.add_argument(
        "--data-dir",
        default="",
        help="数据目录（缺省 TEXLATE_DATA_DIR 或 ~/.texlate）",
    )
    parser.add_argument(
        "--trust-tailnet",
        action="store_true",
        help="local 模式下信任 Tailscale 内网来源（100.64.0.0/10、*.ts.net）",
    )
    args = parser.parse_args()
    if args.data_dir:
        set_data_dir(Path(args.data_dir))
    if args.trust_tailnet:
        os.environ[ENV_TRUST_TAILNET] = "1"

    import uvicorn  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动

    from texlate.core.logging import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        configure_server_logging,
    )
    from texlate.server.app import create_app  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
    from texlate.server.http import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        _exposed_bind_warning,
    )
    from texlate.server.settings import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        data_dir as _data_dir,
    )

    warning = _exposed_bind_warning(args.host)
    if warning is not None:
        print(  # noqa: T201 -- __main__ 无 typer 依赖，stderr 直写
            warning,
            file=sys.stderr,
        )
    configure_server_logging(_data_dir())
    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
