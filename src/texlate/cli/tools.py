"""``tools`` 子命令簇：外部工具链管理（编译引擎探测/安装）。"""

from __future__ import annotations

import tarfile
import zipfile

import httpx
import typer

from texlate.cli._common import app
from texlate.compile import toolchain

tools_app = typer.Typer(
    help="外部工具链管理（编译引擎探测/安装）。",
    no_args_is_help=True,
)
app.add_typer(tools_app, name="tools")


@tools_app.command("install-hjfy")
def tools_install_hjfy() -> None:
    """探测 ``hjfy-pdflatex``（env/PATH/托管件/缺失）；缺失时下载安装到托管目录。"""
    resolved = toolchain.resolve_tool("hjfy-pdflatex")
    if resolved is not None:
        kind = (
            "托管件"
            if resolved == toolchain.find_managed("hjfy-pdflatex")
            else "系统件"
        )
        typer.echo(f"hjfy-pdflatex: {kind} {resolved} —— 无需安装")
        return
    typer.echo("hjfy-pdflatex: 缺失（HJFY_PDFLATEX_BIN / PATH / 托管目录均未命中）")
    if not toolchain.download_allowed():
        typer.echo(
            "自动下载已关闭（TEXLATE_NO_DOWNLOAD / CI）；"
            "显式 TEXLATE_NO_DOWNLOAD=0 可强制开启",
            err=True,
        )
        raise typer.Exit(1)
    try:
        path = toolchain.ensure_hjfy_pdflatex()
    except (
        OSError,
        RuntimeError,
        tarfile.TarError,
        zipfile.BadZipFile,
        httpx.HTTPError,
    ) as e:
        typer.echo(f"hjfy-pdflatex 安装失败：{e}", err=True)
        raise typer.Exit(1) from None
    if path is None:
        typer.echo(
            "hjfy-pdflatex 安装失败，请查看上方日志或设置 HJFY_PDFLATEX_BIN", err=True
        )
        raise typer.Exit(1)
    typer.echo(f"hjfy-pdflatex: 已安装 {toolchain.HJFY_PDFLATEX_SPEC.version} → {path}")
