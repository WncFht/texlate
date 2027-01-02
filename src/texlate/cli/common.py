"""``cli/`` 包共享底座：``app`` Typer 实例、``_CLI_PATH`` / ``_CLI_FILE`` 解析器与宽判小件。"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Annotated

import typer

from texlate.arxiv.cache import default_cache_root
from texlate.core.fs import (
    safe_is_dir,
    safe_is_file,
)

app = typer.Typer(
    help="arXiv LaTeX 源码 → LLM 段落级翻译 → hjfy-pdflatex 重编译中文 PDF。",
    no_args_is_help=True,
)


_DEFAULT_CACHE = default_cache_root()

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _CLI_PATH(value: str | os.PathLike[str]) -> Path:  # noqa: N802 -- 保持 cli 包共享符号名
    """在 ``os.stat`` 前拒绝控制字符（兼容 typer ``parser=``，规避 NUL ``ValueError``）。"""
    raw = os.fsdecode(value)
    if _CTRL_CHARS_RE.search(raw):
        msg = f"路径含控制字符: {raw!r}"
        raise typer.BadParameter(msg)
    return Path(raw)


def _CLI_FILE(value: str | os.PathLike[str]) -> Path:  # noqa: N802 -- 保持 cli 包共享符号名
    """拒绝控制字符并校验路径为可读普通文件。"""
    p = _CLI_PATH(value)
    try:
        st = p.stat()
    except OSError as exc:
        msg = f"File {str(p)!r} does not exist."
        raise typer.BadParameter(msg) from exc
    if stat.S_ISDIR(st.st_mode):
        msg = f"File {str(p)!r} is a directory."
        raise typer.BadParameter(msg)
    if not os.access(p, os.R_OK):
        msg = f"File {str(p)!r} is not readable."
        raise typer.BadParameter(msg)
    return p


def _is_dir(p: Path) -> bool:
    """``is_dir`` 宽判：ENAMETOOLONG/EACCES/NUL 等非缺席型异常归一 False。"""
    return safe_is_dir(p)


def _is_file(p: Path) -> bool:
    """``is_file`` 宽判：同 ``_is_dir``。"""
    return safe_is_file(p)


@app.callback()
def _main(
    verbose: Annotated[
        int,
        typer.Option(
            "--verbose",
            "-v",
            count=True,
            help="日志加噪：-v=INFO -vv=DEBUG（子命令前；TEXLATE_LOG 等效）",
        ),
    ] = 0,
    quiet: Annotated[
        int,
        typer.Option(
            "--quiet",
            "-q",
            count=True,
            help="日志降噪：-q=ERROR -qq=CRITICAL（覆盖 -v）",
        ),
    ] = 0,
) -> None:
    """texlate。"""
    from texlate.cli.output import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动轻量
        console as _cli_console,
    )
    from texlate.core.logging import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动轻量
        configure_logging,
        level_from_flags,
    )

    # 无旗标时传 None，让 _resolve_level 继续读取 TEXLATE_LOG。
    configure_logging(
        level=level_from_flags(verbose, quiet) if (verbose or quiet) else None,
        console=_cli_console,
    )
