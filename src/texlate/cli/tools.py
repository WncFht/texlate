"""``tools`` 子命令簇：外部工具链管理（编译引擎探测/安装/升级）。"""

from __future__ import annotations

import sys
import tarfile
import zipfile
from pathlib import Path  # noqa: TC003 -- typer eval_str 解析 Annotated 实参
from typing import TYPE_CHECKING, Annotated

import httpx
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


def _check_existing(
    spec: toolchain.ToolSpec, dest_dir: Path | None, *, force: bool
) -> bool:
    """检查目标或已解析安装状态；返回 ``True`` 表示可直接跳过下载。"""
    target_ver = spec.version
    if dest_dir is not None:
        fname = spec.name + (".exe" if sys.platform == "win32" else "")
        candidate = dest_dir / fname
        if candidate.is_file() and not force:
            cur = toolchain.installed_version(candidate)
            if not toolchain.is_outdated_version(cur, target_ver):
                ver_s = f" {cur}" if cur else ""
                typer.echo(f"hjfy-pdflatex: 目标已就绪{ver_s} {candidate} —— 无需安装")
                return True
            typer.echo(f"hjfy-pdflatex: 发现旧版 {cur} → 升级至 {target_ver}")
        return False

    resolved = toolchain.resolve_tool(spec.name)
    if resolved is None:
        typer.echo("hjfy-pdflatex: 缺失（HJFY_PDFLATEX_BIN / PATH / 托管目录均未命中）")
        return False
    managed = toolchain.find_managed(spec.name)
    is_managed = resolved == managed
    if force:
        if not is_managed:
            typer.echo(
                f"提示：当前检测到系统件 {resolved}；安装到托管目录后仍以系统件优先",
                err=True,
            )
        return False
    cur = toolchain.installed_version(resolved)
    if not is_managed or not toolchain.is_outdated_version(cur, target_ver):
        kind = "托管件" if is_managed else "系统件"
        typer.echo(f"hjfy-pdflatex: {kind} {resolved} —— 无需安装")
        return True
    typer.echo(f"hjfy-pdflatex: 托管件版本 {cur} 低于 {target_ver} —— 开始升级")
    return False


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
    """探测 ``hjfy-pdflatex``（env/PATH/托管件/缺失）；缺失或旧版托管件时安装升级。"""
    spec = toolchain.HJFY_PDFLATEX_SPEC
    dest_dir = dest.expanduser() if dest is not None else None
    if _check_existing(spec, dest_dir, force=force):
        return

    if not toolchain.download_allowed():
        typer.echo(
            "自动下载已关闭（TEXLATE_NO_DOWNLOAD / CI）；"
            "显式 TEXLATE_NO_DOWNLOAD=0 可强制开启",
            err=True,
        )
        raise typer.Exit(1)

    report, finish = _progress_reporter()
    try:
        if dest_dir is None:
            path = toolchain.install_tool(spec, progress=report)
        else:
            path = toolchain.install_tool(spec, dest_dir=dest_dir, progress=report)
    except (
        OSError,
        RuntimeError,
        tarfile.TarError,
        zipfile.BadZipFile,
        httpx.HTTPError,
    ) as e:
        finish()
        typer.echo(f"hjfy-pdflatex 安装失败：{e}", err=True)
        raise typer.Exit(1) from None
    finish()
    typer.echo(f"hjfy-pdflatex: 已安装 {spec.version} → {path}")
