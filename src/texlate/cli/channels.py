"""``channels`` 子命令：本地管理 ``channels.json``（列表、探测与路由切换）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated

import typer

from texlate.cli._common import app
from texlate.compile import toolchain

if TYPE_CHECKING:
    from texlate.channels import ChannelRecord, ChannelStore, ModelEntry, RouteConfig

channels_app = typer.Typer(
    help="BYOK 渠道管理（channels.json：渠道 + 路由 + 优先级 + 并发上限）。",
    no_args_is_help=True,
)
app.add_typer(channels_app, name="channels")

#: ``list`` 探测摘要行展示的模型数量上限（超出折叠为 ``…+N``）。
_PROBE_LIST_MAX = 4


def _view() -> tuple[list[ChannelRecord], RouteConfig, ChannelStore]:
    """加载 ``(channels, route, ChannelStore)``，缺失时先初始化默认配置。"""
    from texlate.channels import ChannelStore  # noqa: PLC0415 -- 保持 CLI 冷启动轻量

    cstore = ChannelStore(toolchain.data_root())
    cstore.bootstrap()
    data = cstore.load()
    return data.channels, data.route, cstore


def _find(channels: list[ChannelRecord], cid: str) -> ChannelRecord | None:
    """按 id 查找渠道；不存在返回 ``None``。"""
    return next((c for c in channels if c.id == cid), None)


def _cred_text(c: ChannelRecord) -> str:
    """格式化渠道凭据状态：内联 key、环境变量或无凭据。"""
    from texlate.core.config import env_raw  # noqa: PLC0415

    if c.api_key:
        return "Key 已存"
    if c.key_env:
        return f"env:{c.key_env}（{'已设置' if env_raw(c.key_env) else '未设置'}）"
    return "无凭据"


def _model_chip(entry: ModelEntry) -> str:
    """格式化模型展示名（含重定向名时显示为 ``model(redirect)``）。"""
    return (
        f"{entry.model}({entry.redirect_model})"
        if entry.redirect_model
        else entry.model
    )


def _probe_line(c: ChannelRecord) -> str:
    """格式化 ``last_probe`` 单行摘要；未探测时返回 ``"未探测"``。"""
    rep = c.last_probe
    if rep is None:
        return "未探测"
    at = rep.at[:16].replace("T", " ")
    parts = [f"stage1={rep.stage1.verdict}"]
    items = list(rep.models.items())
    parts.extend(f"{uid}={m.verdict}" for uid, m in items[:_PROBE_LIST_MAX])
    if len(items) > _PROBE_LIST_MAX:
        parts.append(f"…+{len(items) - _PROBE_LIST_MAX}")
    return f"{at} " + " ".join(parts) if at else " ".join(parts)


@channels_app.command("list")
def channels_list() -> None:
    """按优先级降序列出全部渠道。"""
    channels, route, cstore = _view()
    typer.echo(f"{cstore.path}：{len(channels)} 条渠道")
    typer.echo(
        f"route: channel_id={route.channel_id}  model={route.model or '（未选）'}"
    )
    for c in sorted(channels, key=lambda x: -x.priority):
        routed = "→" if c.id == route.channel_id else " "
        off = "（停用）" if not c.enabled else ""
        cap_s = f" cap={c.max_concurrency}" if c.max_concurrency else ""
        typer.echo(
            f"{routed} {c.id}  p{c.priority}  {c.name}  {c.base_url}{off}{cap_s}"
        )
        models = "、".join(_model_chip(m) for m in c.models) if c.models else "（无）"
        typer.echo(f"    models: {models} | 凭据: {_cred_text(c)}")
        typer.echo(f"    探测: {_probe_line(c)}")


@channels_app.command("test")
def channels_test(cid: str) -> None:
    """对指定渠道执行两阶段行为探针并将结果写回 ``last_probe``。

    退出码：第一阶段通过且（无模型或至少一个模型 usable）返回 0，否则返回 1。
    """
    from texlate.channels import (  # noqa: PLC0415
        credential_for,
        probe_channel,
    )

    channels, _route, cstore = _view()
    c = _find(channels, cid)
    if c is None:
        typer.echo(f"渠道不存在：{cid}", err=True)
        raise typer.Exit(2)
    key, src = credential_for(c)
    if not key:
        typer.echo(f"凭据：无（{src}）——无 key 渠道按裸探跑", err=True)
    else:
        typer.echo(f"凭据：{src}", err=True)
    report = asyncio.run(
        probe_channel(
            c.base_url,
            key,
            c.protocol or "auto",
            list(c.models),
        )
    )
    cstore.record_probe(cid, report)
    s1 = report.stage1
    typer.echo(f"stage1: {s1.verdict}" + (f"——{s1.detail}" if s1.detail else ""))
    if s1.models:
        typer.echo(f"  清单 {len(s1.models)} 条（截断至 50）")
    usable = 0
    for uid, m in report.models.items():
        line = f"  {uid}: {m.verdict} {m.latency_s}s"
        if m.listed is False:
            line += "（不在清单）"
        if m.detail:
            line += f"——{m.detail}"
        typer.echo(line)
        usable += m.verdict == "usable"
    ok_stage1 = s1.verdict in ("ok", "no_models_dir")
    if ok_stage1 and (not report.models or usable):
        return
    raise typer.Exit(1)


@channels_app.command("route")
def channels_route(
    cid: Annotated[str, typer.Argument(help="渠道 id 或 auto")] = "",
    model: Annotated[str, typer.Argument(help="模型本地名（缺省承旧）")] = "",
) -> None:
    """查看或更新路由选择：``route auto`` 或 ``route <channel_id> [model]``。"""
    channels, route, cstore = _view()
    if not cid:
        typer.echo(
            f"route: channel_id={route.channel_id}  model={route.model or '（未选）'}"
        )
        return
    if cid != "auto" and _find(channels, cid) is None:
        typer.echo(f"渠道不存在：{cid}", err=True)
        raise typer.Exit(2)
    try:
        saved = cstore.update_route({"channel_id": cid, "model": model or route.model})
    except (TypeError, ValueError) as e:
        typer.echo(f"路由失败：{e}", err=True)
        raise typer.Exit(1) from None
    r = saved.route
    typer.echo(f"route → channel_id={r.channel_id}  model={r.model or '（未选）'}")
