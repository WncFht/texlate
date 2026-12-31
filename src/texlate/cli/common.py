"""``cli/`` 包共享底座：``app`` Typer 实例、``_CliPath`` 参数型与宽判小件。"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Annotated, Any

import typer
from typer.models import TyperPath

from texlate.arxiv.cache import default_cache_root
from texlate.core.fs import (
    safe_is_dir,
    safe_is_file,
)

if TYPE_CHECKING:
    from pathlib import Path

app = typer.Typer(
    help="arXiv LaTeX 源码 → LLM 段落级翻译 → hjfy-pdflatex 重编译中文 PDF。",
    no_args_is_help=True,
)


_DEFAULT_CACHE = default_cache_root()

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class _CliPath(TyperPath):
    """在 ``os.stat`` 前拒绝控制字符（规避 typer 未捕获 NUL ``ValueError``）。"""

    def convert(
        self,
        value: str | os.PathLike[str],
        param: Any,  # noqa: ANN401 -- typer bundles internal _click.Parameter
        ctx: Any,  # noqa: ANN401 -- typer bundles internal _click.Context
    ) -> str | bytes | os.PathLike[str]:
        """先查控制字符再走父类 ``os.stat`` 探针。"""
        if isinstance(value, (str, bytes, os.PathLike)):
            raw = os.fsdecode(value)
            if _CTRL_CHARS_RE.search(raw):
                self.fail(f"路径含控制字符: {raw!r}", param, ctx)
        return super().convert(value, param, ctx)


_CLI_PATH = _CliPath()
_CLI_FILE = _CliPath(exists=True, dir_okay=False, readable=True)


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
