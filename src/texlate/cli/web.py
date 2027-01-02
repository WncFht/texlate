"""``web`` 命令：起 FastAPI+SSE 服务、``service.lock`` 单实例锁与就绪摘要。"""

from __future__ import annotations

import errno
import json
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path  # noqa: TC003 -- typer eval_str 解析 Annotated 实参
from typing import IO, TYPE_CHECKING, Annotated

import typer

from texlate.cli.common import _CLI_PATH, app
from texlate.core.config import (
    DEFAULT_BIND_HOST,
    DEFAULT_BIND_PORT,
    ENV_TRUST_TAILNET,
)
from texlate.core.fs import set_data_dir

if TYPE_CHECKING:
    from texlate.llm.channels import ChannelStore


def _connect_url(host: str, port: int) -> str:
    """浏览器可点地址：通配/空绑定回环化；IPv6 字面量加方括号。"""
    if host in ("0.0.0.0", "::", ""):  # noqa: S104 -- 比较非绑定：通配回环化
        return f"http://127.0.0.1:{port}"
    if ":" in host:  # IPv6 字面量——不 bracket 则 host:port 拼出非法 URL
        return f"http://[{host}]:{port}"
    return f"http://{host}:{port}"


def _has_local_gui() -> bool:
    """Linux 桌面或 WSLg 环境探测（无 DISPLAY/WAYLAND_DISPLAY 时不自动弹浏览器）。"""
    if sys.platform != "linux":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _should_auto_open(host: str, *, mode: str, open_browser: bool | None) -> bool:
    """判定是否自动打开浏览器：显式旗标优先，缺省仅在 local 交互桌面本机终端开启。"""
    if open_browser is not None:
        return open_browser
    if mode == "server":
        return False
    if (
        os.environ.get("SSH_CONNECTION")
        or os.environ.get("SSH_CLIENT")
        or os.environ.get("SSH_TTY")
    ):
        return False
    if not sys.stdout.isatty() or not _has_local_gui():
        return False
    from texlate.server.http import _loopback_bind  # noqa: PLC0415 -- 延迟导入

    return _loopback_bind(host)


def _open_when_ready(
    url: str,
    *,
    expected_started_at: str,
    stop_event: threading.Event,
    timeout: float = 15.0,
) -> None:
    """后台等待本实例 ``/api/health``（校验 ``started_at``）就绪后打开浏览器。"""

    def _poll() -> None:
        if stop_event.is_set():
            return
        import httpx  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动

        deadline = time.monotonic() + timeout
        with httpx.Client(trust_env=False, timeout=0.5) as client:
            while not stop_event.is_set() and time.monotonic() < deadline:
                try:
                    r = client.get(f"{url}/api/health")
                    if r.is_success:
                        data = r.json()
                        if isinstance(data, dict) and (
                            data.get("mode") == "server"
                            or data.get("started_at") == expected_started_at
                        ):
                            webbrowser.open(url)
                            return
                except (httpx.HTTPError, httpx.InvalidURL, ValueError):
                    pass
                stop_event.wait(0.2)

    threading.Thread(target=_poll, daemon=True, name="texlate-open-browser").start()


def _print_readiness_summary(
    url: str, root: Path, channels_store: ChannelStore
) -> None:
    """向 stderr 输出 3 行同源就绪摘要（服务地址、编译/对齐态、凭据态）。"""
    from texlate.compile import toolchain  # noqa: PLC0415 -- 延迟导入保冷启动
    from texlate.server.auth import (  # noqa: PLC0415 -- 同源判定
        resolve_local_credential,
    )
    from texlate.server.http import trust_private_peer  # noqa: PLC0415 -- 同源判定
    from texlate.server.settings import server_mode  # noqa: PLC0415 -- 同源判定

    mode = server_mode()
    typer.echo(f"texlate web → {url}（{mode} · 数据目录 {root}）", err=True)
    if mode == "server":
        typer.echo("环境：服务端模式已启用（写操作需提供 X-Texlate-Key）", err=True)
        typer.echo("提示：多渠道与策略配置由部署方管理", err=True)
        return
    if trust_private_peer():
        typer.echo(
            "安全提示：TEXLATE_TRUST_PRIVATE_PEER 已启用，请配合 -p 127.0.0.1:8765:8765 仅映射回环",
            err=True,
        )
    hjfy = "✓" if toolchain.resolve_tool("hjfy-pdflatex") is not None else "✗"
    xe = "✓" if toolchain.find_tool("xelatex") is not None else "✗"
    tex_pkg = "✓" if toolchain.probe_tex_packages() else "✗"
    pymupdf = "✓" if toolchain.probe_pymupdf() else "✗"
    typer.echo(
        f"环境：hjfy-pdflatex {hjfy} · xelatex {xe} · TeX宏包 {tex_pkg} · PyMuPDF {pymupdf}",
        err=True,
    )
    cred = resolve_local_credential(channels_store)
    if cred.reason == "env_override":
        cred_s = f"环境变量覆盖（model={cred.effective_model or '未指定'}）"
    elif cred.reason == "env_missing_key":
        cred_s = f"环境变量覆盖但缺 API Key（model={cred.effective_model or '未指定'}）"
    elif cred.reason == "env_key_only":
        cred_s = f"环境变量 API Key 已就绪（model={cred.effective_model or '默认'}）"
    elif cred.reason == "channel_loopback":
        cred_s = f"本机回环渠道就绪（无 Key，model={cred.effective_model or '自动'}）"
    elif cred.reason == "channel":
        cred_s = f"渠道已就绪（model={cred.effective_model or '自动'}）"
    elif cred.reason == "cooling":
        cred_s = "渠道冷却中（请稍后重试或切换渠道）"
    else:
        cred_s = "未配置（打开网页后即可填写 API Key）"
    typer.echo(f"凭据：{cred_s}", err=True)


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
    open_browser: Annotated[
        bool | None,
        typer.Option(
            "--open/--no-open",
            help="就绪后自动打开浏览器（缺省仅在 local 交互桌面本机终端开启）",
        ),
    ] = None,
) -> None:
    """启动 FastAPI + SSE 本地 web 服务（local 模式受 ``service.lock`` 单实例约束）。"""
    if data_dir is not None:
        set_data_dir(data_dir)
    if trust_tailnet:
        os.environ[ENV_TRUST_TAILNET] = "1"
    import uvicorn  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动

    from texlate.server.app import create_app  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
    from texlate.server.http import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        _STARTED_AT,
        _exposed_bind_warning,
    )
    from texlate.server.settings import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        data_dir as _data_dir,
    )
    from texlate.server.settings import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动
        server_mode,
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
        if _should_auto_open(host, mode=server_mode(), open_browser=open_browser):
            webbrowser.open(existing)
        return
    url = _connect_url(host, port)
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
    _print_readiness_summary(url, root, asgi.state.channels_store)
    stop_event = threading.Event()
    if _should_auto_open(host, mode=server_mode(), open_browser=open_browser):
        _open_when_ready(url, expected_started_at=_STARTED_AT, stop_event=stop_event)
    try:
        uvicorn.run(asgi, host=host, port=port)
    finally:
        stop_event.set()
