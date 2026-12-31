"""``web`` 命令：起 FastAPI+SSE 服务 + ``service.lock`` 单实例锁。"""

from __future__ import annotations

import errno
import json
import os
import webbrowser
from pathlib import Path  # noqa: TC003 -- typer eval_str 解析 Annotated 实参
from typing import IO, Annotated

import typer

from texlate.cli.common import _CLI_PATH, app
from texlate.core.config import (
    DEFAULT_BIND_HOST,
    DEFAULT_BIND_PORT,
    ENV_TRUST_TAILNET,
)
from texlate.core.fs import set_data_dir


def _connect_url(host: str, port: int) -> str:
    """浏览器可点地址：通配/空绑定回环化；IPv6 字面量加方括号。"""
    if host in ("0.0.0.0", "::", ""):  # noqa: S104 -- 比较非绑定：通配回环化
        return f"http://127.0.0.1:{port}"
    if ":" in host:  # IPv6 字面量——不 bracket 则 host:port 拼出非法 URL
        return f"http://[{host}]:{port}"
    return f"http://{host}:{port}"


def _service_lock(
    root: Path, host: str, port: int
) -> tuple[IO[bytes] | None, str | None]:
    """获取 local 模式 ``service.lock`` 单实例锁；返回的句柄须活到进程退出。"""
    from texlate.server.settings import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        server_mode,
    )

    if server_mode() == "server":
        return None, None
    try:
        import fcntl  # noqa: PLC0415 -- 平台门：win/无 fcntl 退化为无锁
    except ImportError:
        return None, None
    try:
        fh = (root / "service.lock").open("a+b")
    except OSError:
        return None, None
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        # 仅锁竞争 errno 判定为已运行，其余按退化契约放行。
        if e.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            fh.close()
            return None, None
        url = ""
        try:
            fh.seek(0)
            meta = json.loads(fh.read().decode("utf-8") or "{}")
            url = str(meta.get("url") or "")
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, AttributeError):
            pass
        fh.close()
        return None, url or _connect_url(host, port)
    # a+b 写落 EOF，先截断清零以免残留旧 JSON。
    try:
        fh.truncate(0)
        fh.write(
            json.dumps({"pid": os.getpid(), "url": _connect_url(host, port)}).encode()
        )
        fh.flush()
    except OSError:
        pass
    return fh, None


@app.command()
def web(
    *,
    host: Annotated[str, typer.Option("--host", help="绑定地址")] = DEFAULT_BIND_HOST,
    port: Annotated[
        int, typer.Option("--port", "-p", help="端口", min=1, max=65535)
    ] = DEFAULT_BIND_PORT,
    data_dir: Annotated[
        Path | None,
        typer.Option(
            "--data-dir",
            help="数据目录（缺省 TEXLATE_DATA_DIR 或 ~/.texlate）",
            click_type=_CLI_PATH,
        ),
    ] = None,
    trust_tailnet: Annotated[
        bool,
        typer.Option(
            "--trust-tailnet",
            help="local 模式下信任 Tailscale 内网来源（100.64.0.0/10、*.ts.net）",
        ),
    ] = False,
) -> None:
    """启动 FastAPI + SSE 本地 web 服务（local 模式受 ``service.lock`` 单实例约束）。"""
    if data_dir is not None:
        set_data_dir(data_dir)
    if trust_tailnet:
        os.environ[ENV_TRUST_TAILNET] = "1"
    import uvicorn  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动

    from texlate.server.app import create_app  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
    from texlate.server.http import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        _exposed_bind_warning,
    )
    from texlate.server.settings import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        data_dir as _data_dir,
    )

    try:
        root = _data_dir()
    except OSError as e:
        typer.echo(f"数据目录不可用: {e}", err=True)
        raise typer.Exit(1) from None
    _lock_fh, existing = _service_lock(root, host, port)
    if existing is not None:
        typer.echo(
            f"texlate web 已在运行 → {existing}（service.lock 被持有）",
            err=True,
        )
        webbrowser.open(existing)
        return
    typer.echo(f"texlate web → {_connect_url(host, port)}", err=True)
    warning = _exposed_bind_warning(host)
    if warning is not None:
        typer.echo(warning, err=True)
    from texlate.core.logging import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        configure_server_logging,
    )

    try:
        configure_server_logging(root)
        asgi = create_app()
    except OSError as e:
        typer.echo(f"web 起服失败（{host}:{port}）: {e}", err=True)
        raise typer.Exit(1) from None
    uvicorn.run(asgi, host=host, port=port)
