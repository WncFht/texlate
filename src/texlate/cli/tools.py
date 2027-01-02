"""``tools`` 子命令簇：外部工具链管理（编译引擎探测/安装/升级）。"""

from __future__ import annotations

import sys
from pathlib import Path  # noqa: TC003 -- typer eval_str 解析 Annotated 实参
from typing import TYPE_CHECKING, Annotated

import typer

from texlate.cli.common import _CLI_PATH, app
from texlate.compile import toolchain

if TYPE_CHECKING:
    from collections.abc import Callable

tools_app = typer.Typer(
    help="外部工具链管理（编译引擎探测/安装）。",
    no_args_is_help=True,
)
app.add_typer(tools_app, name="tools")

_PCT_FULL = 100
_PCT_STEP = 25


def _progress_reporter() -> tuple[
    Callable[[int, int | None], None], Callable[[], None]
]:
    """构建简洁 stderr 下载进度回调（TTY 行内刷新，非 TTY 仅在 25% 档打印）。"""
    is_tty = sys.stderr.isatty()
    last_step = -1

    def report(done: int, total: int | None) -> None:
        nonlocal last_step
        mb_done = done / (1024 * 1024)
        if total and total > 0:
            pct = min(_PCT_FULL, int(done * _PCT_FULL / total))
            if is_tty:
                if pct != last_step:
                    last_step = pct
                    mb_total = total / (1024 * 1024)
                    typer.echo(
                        f"\r下载 hjfy-pdflatex：{mb_done:.1f}/{mb_total:.1f} MiB（{pct}%）",
                        nl=False,
                        err=True,
                    )
            else:
                step = pct // _PCT_STEP
                if step > last_step and (step > 0 or pct == _PCT_FULL):
                    last_step = step
                    typer.echo(
                        f"下载 hjfy-pdflatex：{min(_PCT_FULL, step * _PCT_STEP)}%",
                        err=True,
                    )
        elif is_tty and int(mb_done) != last_step:
            last_step = int(mb_done)
            typer.echo(f"\r下载 hjfy-pdflatex：{mb_done:.1f} MiB", nl=False, err=True)

    def finish() -> None:
        if is_tty and last_step >= 0:
            typer.echo("", err=True)

    return report, finish


@tools_app.command("install-hjfy")
def tools_install_hjfy(
    *,
    dest: Annotated[
        Path | None,
        typer.Option(
            "--dest",
            help="安装目标目录（缺省写入托管目录 <data>/tools）",
            click_type=_CLI_PATH,
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="忽略现有安装并强制重新下载安装"),
    ] = False,
) -> None:
    """探测 ``hjfy-pdflatex``（env/PATH/托管件/缺失）；缺失或旧版托管件时单飞安装升级。"""
    spec = toolchain.HJFY_PDFLATEX_SPEC
    dest_dir = dest.expanduser() if dest is not None else None
    if dest_dir is None:
        resolved = toolchain.resolve_tool(spec.name)
        if resolved is None:
            typer.echo(
                "hjfy-pdflatex: 缺失（HJFY_PDFLATEX_BIN / PATH / 托管目录均未命中）"
            )
        elif force and resolved != toolchain.find_managed(spec.name):
            typer.echo(
                f"提示：当前检测到系统件 {resolved}；安装到托管目录后仍以系统件优先",
                err=True,
            )

    report, finish = _progress_reporter()
    try:
        outcome = toolchain.ensure_or_upgrade_tool(
            spec, dest_dir=dest_dir, force=force, progress=report
        )
    except toolchain.DownloadDisabledError as e:
        finish()
        typer.echo(f"{e}；显式 TEXLATE_NO_DOWNLOAD=0 可强制开启", err=True)
        raise typer.Exit(1) from None
    except toolchain.INSTALL_ERRORS as e:
        finish()
        typer.echo(f"hjfy-pdflatex 安装失败：{e}", err=True)
        raise typer.Exit(1) from None
    finish()

    if outcome.status == "system":
        typer.echo(f"hjfy-pdflatex: 系统件 {outcome.path} —— 无需安装")
    elif outcome.status == "up_to_date":
        if dest_dir is not None:
            ver_s = f" {outcome.version}" if outcome.version else ""
            typer.echo(f"hjfy-pdflatex: 目标已就绪{ver_s} {outcome.path} —— 无需安装")
        else:
            typer.echo(f"hjfy-pdflatex: 托管件 {outcome.path} —— 无需安装")
    elif outcome.status == "upgraded":
        typer.echo(f"hjfy-pdflatex: 已升级至 {outcome.version} → {outcome.path}")
    else:
        typer.echo(f"hjfy-pdflatex: 已安装 {outcome.version} → {outcome.path}")
