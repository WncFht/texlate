"""``channels`` 子命令：本地管理 ``channels.json``（列表、探测与路由切换）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated

import typer

from texlate.cli.common import app
from texlate.compile import toolchain

if TYPE_CHECKING:
    from texlate.llm.channels import (
        ChannelRecord,
        ChannelStore,
        ModelEntry,
        RouteConfig,
    )

channels_app = typer.Typer(
    help="BYOK 渠道管理（channels.json：渠道 + 路由 + 优先级 + 并发上限）。",
    no_args_is_help=True,
)
app.add_typer(channels_app, name="channels")

#: ``list`` 探测摘要行展示的模型数量上限（超出折叠为 ``…+N``）。
_PROBE_LIST_MAX = 4


def _view() -> tuple[list[ChannelRecord], RouteConfig, ChannelStore]:
    """加载 ``(channels, route, ChannelStore)``，缺失时先初始化空渠道表。"""
    from texlate.llm.channels import (  # noqa: PLC0415 -- 保持 CLI 冷启动轻量
        ChannelStore,
    )

    cstore = ChannelStore(toolchain.data_root())
    cstore.bootstrap()
    data = cstore.load()
    return data.channels, data.route, cstore


def _find(channels: list[ChannelRecord], cid: str) -> ChannelRecord | None:
    """按 id 查找渠道；不存在返回 ``None``。"""
    return next((c for c in channels if c.id == cid), None)


def _cred_text(c: ChannelRecord) -> str:
    """格式化渠道凭据状态：内联 key、环境变量或无凭据。"""
    from texlate.core.config import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动轻量
        env_raw,
    )

    if c.api_key:
        return "Key 已存"
    if c.key_env:
        return f"env:{c.key_env}（{'已设置' if env_raw(c.key_env) else '未设置'}）"
    return "无凭据"


def _model_chip(entry: ModelEntry) -> str:
    """格式化模型展示名（含重定向名与非空 ``reasoning_effort`` 徽标）。"""
    base = (
        f"{entry.model}({entry.redirect_model})"
        if entry.redirect_model
        else entry.model
    )
    if entry.reasoning_effort:
        return f"{base} [effort={entry.reasoning_effort}]"
    return base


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
    from texlate.llm.channels import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动轻量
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


@channels_app.command("add")
def channels_add(  # noqa: PLR0913 -- CLI 渠道创建选项面
    *,
    preset: Annotated[
        str,
        typer.Option(
            "--preset",
            help="服务商预设 id（deepseek/openai/anthropic/qwen/openrouter/gateway/custom）",
        ),
    ] = "custom",
    name: Annotated[str, typer.Option("--name", help="渠道显示名")] = "",
    base_url: Annotated[str, typer.Option("--base-url", help="服务地址")] = "",
    model: Annotated[
        str, typer.Option("--model", help="模型名（缺省取预设推荐）")
    ] = "",
    api_key: Annotated[
        str, typer.Option("--api-key", help="API Key（0600 落盘）")
    ] = "",
    key_env: Annotated[str, typer.Option("--key-env", help="环境变量名")] = "",
    protocol: Annotated[
        str, typer.Option("--protocol", help="协议：auto|openai|anthropic|responses")
    ] = "",
    priority: Annotated[
        int | None, typer.Option("--priority", help="路由优先级（缺省置于首位）")
    ] = None,
    set_route: Annotated[
        bool | None, typer.Option("--route/--no-route", help="设为默认路由")
    ] = None,
) -> None:
    """新增一条渠道到 ``channels.json``（支持服务商预设自动预填）。"""
    from texlate.llm.channels import (  # noqa: PLC0415 -- 延迟导入保冷启动
        CHANNEL_PRESETS,
        PRIORITY_STEP,
        ChannelInput,
        ModelEntry,
    )

    if api_key.strip() and key_env.strip():
        typer.echo("--api-key 与 --key-env 互斥，请仅指定其一", err=True)
        raise typer.Exit(2)
    preset_id = preset.strip().lower() or "custom"
    preset_map = {str(p["id"]): p for p in CHANNEL_PRESETS}
    spec = preset_map.get(preset_id)
    if spec is None:
        typer.echo(
            f"未知预设：{preset_id}（可选：{', '.join(sorted(preset_map))}）", err=True
        )
        raise typer.Exit(2)
    eff_url = base_url.strip() or str(spec["base_url"])
    eff_model = model.strip() or (str(spec["models"][0]) if spec["models"] else "")
    if not eff_model:
        typer.echo(f"预设 {preset_id} 无默认模型，请通过 --model 显式指定", err=True)
        raise typer.Exit(2)
    channels, route, cstore = _view()
    eff_name = name.strip() or str(spec["name"])
    eff_protocol = protocol.strip() or str(spec["protocol"])
    eff_priority = (
        priority
        if priority is not None
        else max((c.priority for c in channels), default=0) + PRIORITY_STEP
    )
    models = [ModelEntry(model=eff_model)]
    try:
        inp = ChannelInput(
            name=eff_name,
            preset=preset_id,
            base_url=eff_url,
            protocol=eff_protocol,
            models=models,
            priority=eff_priority,
            api_key=api_key.strip(),
            key_env=key_env.strip(),
        )
        keep_existing_route = not (set_route or (set_route is None and not channels))
        saved = cstore.save(
            [*channels, inp], route=route if keep_existing_route else None
        )
    except (TypeError, ValueError) as e:
        typer.echo(f"添加渠道失败：{e}", err=True)
        raise typer.Exit(1) from None
    created = saved.channels[-1]
    if set_route or (set_route is None and len(saved.channels) == 1):
        cstore.update_route({"channel_id": created.id, "model": eff_model})
    typer.echo(
        f"已添加渠道 {created.id}（{created.name} · {created.base_url} · "
        f"model={eff_model or '未设'}）"
    )


@channels_app.command("route")
def channels_route(
    cid: Annotated[str, typer.Argument(help="渠道 id 或 auto")] = "",
    model: Annotated[
        str, typer.Argument(help="模型本地名（缺省用目标渠道首个模型）")
    ] = "",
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
        saved = cstore.update_route({"channel_id": cid, "model": model})
    except (TypeError, ValueError) as e:
        typer.echo(f"路由失败：{e}", err=True)
        raise typer.Exit(1) from None
    r = saved.route
    typer.echo(f"route → channel_id={r.channel_id}  model={r.model or '（未选）'}")


@channels_app.command("set-effort")
def channels_set_effort(
    cid: Annotated[str, typer.Argument(help="渠道 id")],
    model: Annotated[str, typer.Argument(help="模型名（支持本地名或线名）")],
    effort: Annotated[
        str,
        typer.Argument(
            help="推理强度（none|minimal|low|medium|high|max，或 default/clear 清空）"
        ),
    ],
) -> None:
    """设置指定渠道下某模型的 ``reasoning_effort`` 并写回 ``channels.json``。"""
    from texlate.llm.channels import (  # noqa: PLC0415 -- 延迟导入保 CLI 冷启动轻量
        REASONING_EFFORTS,
        local_model_name,
        wire_model,
    )

    channels, route, cstore = _view()
    ch = _find(channels, cid)
    if ch is None:
        typer.echo(f"渠道不存在：{cid}", err=True)
        raise typer.Exit(2)
    raw_effort = effort.strip().lower()
    norm_effort = "" if raw_effort in ("", "default", "clear", "unset") else raw_effort
    if norm_effort and norm_effort not in REASONING_EFFORTS:
        allowed = ", ".join(e for e in REASONING_EFFORTS if e)
        typer.echo(
            f"无效 reasoning_effort {effort!r}（允许值：{allowed} 或 default）",
            err=True,
        )
        raise typer.Exit(2)
    matched = False
    new_models = []
    for entry in ch.models:
        if model in (entry.model, local_model_name(entry), wire_model(entry)):
            new_models.append(
                entry.model_copy(update={"reasoning_effort": norm_effort})
            )
            matched = True
        else:
            new_models.append(entry)
    if not matched:
        typer.echo(f"渠道 {cid} 下未找到模型：{model}", err=True)
        raise typer.Exit(2)
    updated_channels = [
        c.model_copy(update={"models": new_models}) if c.id == cid else c
        for c in channels
    ]
    cstore.save(updated_channels, route)
    typer.echo(f"{cid}/{model}: reasoning_effort → {norm_effort or '（默认）'}")
