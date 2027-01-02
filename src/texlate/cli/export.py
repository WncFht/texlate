"""``export`` 命令：EPUB/DOCX → 双语插译文档与翻译器构造。"""

from __future__ import annotations

import asyncio
from pathlib import Path  # noqa: TC003 -- typer eval_str 解析 Annotated 实参
from typing import TYPE_CHECKING, Annotated, Final

import typer

from texlate.cli.common import _CLI_PATH, app
from texlate.core.config import (
    ENV_TRANSLATOR,
    translator_mode,
)

if TYPE_CHECKING:
    from texlate.formats.common import ExportReport
    from texlate.llm.translator import Translator

#: ``ENV_TRANSLATOR`` 合法值集——空串表缺省自动，非空不在集内即 typo 形。
TRANSLATOR_MODES: Final = frozenset({"mock", "gateway"})


@app.command()
def export(
    path: Annotated[
        Path,
        typer.Argument(
            help="EPUB/DOCX 文档（zip 内容嗅探，不看后缀）", click_type=_CLI_PATH
        ),
    ],
    *,
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="输出路径（缺省 {stem}_bilingual{ext}）",
            click_type=_CLI_PATH,
        ),
    ] = None,
    model: Annotated[
        str | None, typer.Option("--model", help="模型名（缺省 TEXLATE_MODEL）")
    ] = None,
    glossary: Annotated[
        Path | None,
        typer.Option(
            "--glossary",
            help="术语表 .yaml/.csv（user 层，叠内建默认表）",
            click_type=_CLI_PATH,
        ),
    ] = None,
    mock: Annotated[
        bool, typer.Option("--mock", help="MockTranslator 干跑（不触网）")
    ] = False,
) -> None:
    """EPUB/DOCX → 双语插译文档（原文段落后跟译文）。

    DRM 声明/fixed-layout/畸形包落翻译前拒开；中断留 ``{dst}.state/`` 自动续跑。
    """
    from texlate.formats import aexport_document  # noqa: PLC0415 -- 重依赖延迟导入
    from texlate.formats.common import ExportError  # noqa: PLC0415 -- 重依赖延迟导入

    translator = _export_translator(model, mock=mock)
    path = path.expanduser()
    if out is not None:
        out = out.expanduser()

    async def _run() -> ExportReport:
        try:
            return await aexport_document(
                path,
                out,
                translator,
                glossary=glossary,
            )
        finally:
            aclose = getattr(translator, "aclose", None)
            if aclose is not None:
                await aclose()

    try:
        report = asyncio.run(_run())
    except (ExportError, OSError) as e:
        typer.echo(f"export: {e}", err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"{report.dst} — 插译 {report.translated}/{report.units}"
        f"（unchanged {report.unchanged} / skipped {report.skipped}"
        f" / fault {report.fault}）",
        err=True,
    )


def _export_translator(model: str | None, *, mock: bool) -> Translator:
    """按环境变量或 ``channels.json`` 构造网关翻译器；缺凭据且未强指定 gateway 时回落 Mock。"""
    from texlate.core.fs import data_root  # noqa: PLC0415 -- 重依赖延迟导入
    from texlate.llm.channels import ChannelStore  # noqa: PLC0415 -- 同上延迟导入
    from texlate.llm.gateway.client import (  # noqa: PLC0415 -- 重依赖延迟导入
        DEFAULT_BASE_URL,
        DEFAULT_MODEL,
        ChatClient,
        env_credentials,
    )
    from texlate.llm.mock import MockTranslator  # noqa: PLC0415 -- 重依赖延迟导入
    from texlate.llm.translator import (  # noqa: PLC0415 -- 重依赖延迟导入
        GatewayTranslator,
    )

    force = translator_mode()
    env_url, api_key, env_model, env_dialect = env_credentials()
    if mock or force == "mock":
        return MockTranslator()  # 显式干跑优先于 env 矛盾检查
    if force and force not in TRANSLATOR_MODES:
        typer.echo(
            f"未知 {ENV_TRANSLATOR}={force!r}——接受 mock|gateway（缺省自动）",
            err=True,
        )
        raise typer.Exit(2)

    base_url = env_url
    eff_model = model or env_model
    dialect = env_dialect
    if not api_key and not env_url and not env_model:
        routed = ChannelStore(data_root()).resolve_route()
        if routed is not None and routed.api_key:
            base_url = routed.channel.base_url
            api_key = routed.api_key
            eff_model = model or routed.wire_model
            dialect = env_dialect or routed.channel.protocol or "auto"

    if force == "gateway" and not api_key:
        typer.echo(
            f"{ENV_TRANSLATOR}=gateway 需要 TEXLATE_API_KEY 或已配置 channels.json（缺 key 的网关翻译必败）",
            err=True,
        )
        raise typer.Exit(2)
    if not api_key:
        typer.echo(
            "未配置 TEXLATE_API_KEY 或可用渠道——按 MockTranslator 干跑（占位译文、不触网）",
            err=True,
        )
        return MockTranslator()
    return GatewayTranslator(
        ChatClient(
            base_url or DEFAULT_BASE_URL,
            api_key,
            dialect=dialect,
        ),
        eff_model or DEFAULT_MODEL,
    )


@app.command()
def oxide(
    source: Annotated[
        Path, typer.Argument(help="只读 TeX 原文工程目录", click_type=_CLI_PATH)
    ],
    *,
    main: Annotated[str, typer.Option("--main", help="工程内主文件相对路径")],
    dual: Annotated[
        Path, typer.Option("--dual", help="已构建的 dual.json", click_type=_CLI_PATH)
    ],
    out: Annotated[
        Path, typer.Option("--out", help="工程外的新目录", click_type=_CLI_PATH)
    ],
    binary: Annotated[
        str, typer.Option("--binary", help="固定版 latexml_oxide 路径")
    ] = "latexml_oxide",
) -> None:
    """离线生成双语 HTML，无法唯一对应的块保留原文（Linux x86_64）。"""
    import subprocess  # noqa: PLC0415 -- 子命令延迟导入

    from texlate.arxiv.html import HtmlError  # noqa: PLC0415 -- 子命令延迟导入
    from texlate.pipeline.oxide import build_oxide  # noqa: PLC0415 -- 子命令延迟导入

    try:
        report = build_oxide(source, main=main, dual=dual, out=out, binary=binary)
    except (OSError, ValueError, HtmlError, subprocess.SubprocessError) as exc:
        typer.echo(f"oxide: {exc}", err=True)
        raise typer.Exit(1) from None
    coverage = report["coverage"]
    typer.echo(
        f"{out} — HTML 已复用 {coverage['applied']}/{coverage['total']} 块，正文 {coverage['body_applied']}/{coverage['body_total']}，其余保留原文。详见 manifest.json"
    )
