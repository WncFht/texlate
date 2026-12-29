r"""e2e_mock — mock 翻译全链 e2e（B5-A，M0 出口判据语料面）。

``e2e_mock_bench.py`` 的 kernel spec 移植：每 paper × 每条件一格跑产品全链
``texlate.e2e/pipecore``——route → normalize → MockTranslator 翻译 → ctex
注入 → 编译 → judge → precheck→logfix→fixloop 修复链。variant=cond 字面：

    base-xel  原样复制 → xelatex（"原文就挂" vs "管线引入" 归因臂）
    pipe-xel  mock 翻译全链 → xelatex
    pipe-tec  同上 → tectonic
    base-tec  归因补跑臂——同 run pipe-tec clean 时 skip 抑制
    pipeB-xel/tec  pipe + Mode B 幻觉破坏（~30% 块丢/造占位符，
                   校验链须 100% 捕获；门槛 escaped==0 ∧ dirty==0）
    pipeC-xel/tec  pipe + Mode C 位置扰动（~10% 占位符挪位，量化
                   splice 鲁棒性）

Mode B/C 注入件唯一事实源 = ``specs/_sabotage.py``（tests/_translators 与
三测试文件同引）；本 spec 只消费其 ``SabotageTranslator/PerturbTranslator``
+ ``_seg_of/_dirty_hits`` 归因谓词。

结构与旧驱动的对应：

- items() = manifest∩湖可供应池 × 8 cond 全 frame——同 id 的 cond 序内
  ``pipe-tec`` 必在 ``base-tec`` 前（same_id_serial 组内保序是归因前提）。
  选择钮 ``conditions/layers/ids/only/n/seed`` 全走 select() 过滤。
- base-tec 归因：needs 跨 variant 不可表达 → fn 内查本 run
  ``(idc,-,-,pipe-tec,run)`` 的 cells 行：clean/ok→skip，其它终态→直跑
  （归因补跑），本 run 非终态（queued/在飞/error）→ error retriable
  待 resume 复查，本 run 无行（pipe-tec 不在 conditions）→ 直跑。
- status 映射逐字：verdict clean/partial/fail→同名终态；
  InjectRejectError→partial + reject_at=inject（不得变 reject）；
  route.reject 只落 metrics 不 gate（仍跑实证拒绝正确性）；
  find_main_tex=None→reject（旧为整行无 cond 键）；湖格取不出→skip。
- 隔离：``ctx.workspace()/cond`` 每格重打（跨 variant 共享面必须分
  目录+rmtree）；``ctx.src_path()`` 是 0444 湖投影只读面——拷字节经
  ``fsutil.copy_mutating``，投影树上写=改共享 inode 毒湖格。
- 报告面（matrix/summary/Mode B 门槛/Mode C 存活率）留分析动词
  读 ledger 终态格——跨 id 聚合不能做成 stage。

PAUSE 只挡付费格，本 spec 无 paid stage 照跑（tectonic bundle 拉取与
precheck scan_install 的网络/系统副作用在付费闸定义外——登记非阻塞）。
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

from kernel import events, fsutil, lake
from kernel.spec import EVAL_LAYERS, Param, Spec, Stage

from specs import _bootstrap

_bootstrap.ensure()

from specs import _benchlite as benchlib
from specs import _select as _sel  # run 期收窄单源（ids/layers/only/n 管道）
from specs._sabotage import (
    PerturbTranslator,
    SabotageTranslator,
)
from texlate.compile.engine import route_project
from texlate.compile.project.mainfile import classify_no_main, find_main_tex
from texlate.pipeline.config import RunConfig
from texlate.pipeline.tex import base_condition, run_tex_pipeline
from texlate.pipeline.tex import logfix as logfix_mod

ROOT = Path(__file__).resolve().parents[3]
CORPUS = Path(os.environ.get("TEXLATE_CORPUS", str(ROOT / "bench/corpus")))

EPOCH = "v1"

#: 条件轴——发射序即归因序：pipe-tec（idx2）必在 base-tec（idx3）前。
CONDS = (
    "base-xel",
    "pipe-xel",
    "pipe-tec",
    "base-tec",
    "pipeB-xel",
    "pipeB-tec",
    "pipeC-xel",
    "pipeC-tec",
)
DEFAULT_CONDITIONS = "base-xel,pipe-xel,pipe-tec,base-tec"

#: catalog 中「自带或可免费自愈字节」的态（soak/compilebench 同口径）。
_HYDRATABLE = frozenset({"hydrated", "pinned", "raw_only"})

#: cells 终态域——DONE ∪ KERNEL（dedup/claimed 等内核终态同算落地）。
_TERMINAL = events.STATUS_DONE | getattr(events, "STATUS_KERNEL", frozenset())

# ---------------------------------------------------------------- items/select


def _pool() -> dict:
    """manifest∩湖可供应格——compilebench 同谓词（stub/n_tex=0 滤、
    EVAL_LAYERS 滤、failed/empty/skeleton 出池）。"""
    cat = lake.LakeCatalog.load()
    out: dict[str, dict] = {}
    for mp in sorted(CORPUS.glob("manifest*.jsonl")):
        for r in benchlib.iter_jsonl(mp):
            pid = r.get("id")
            if not pid or pid in out:
                continue
            if r.get("layer") in EVAL_LAYERS:
                continue
            if r.get("format") == "stub" or not r.get("n_tex"):
                continue
            res = _sel.canon_res(str(pid))
            idc = res.idc if res.ok and res.idc else str(pid)
            st = cat.state(idc)
            if st in _HYDRATABLE:
                ok = True
            elif st in ("failed", "empty"):
                ok = False
            else:
                ok = lake.is_complete(idc)
            if not ok:
                continue
            out[pid] = {
                "id": pid,
                "idc": idc,
                "layer": r.get("layer"),
                "cat_group": r.get("cat_group"),
                "fp_input": r.get("blob_sha256") or r.get("main_tex_sha256"),
            }
    return out


def _items() -> list[dict]:
    """全 frame：每 paper 连续发 8 cond 格（paper-major——同 idc 格相邻，
    same_id_serial 组内按发射序串行，pipe-tec→base-tec 序在此保证）。"""
    out: list[dict] = []
    pool = _pool()
    for pid in sorted(pool):
        p = pool[pid]
        out.extend(
            {
                "id": pid,
                "variant": cond,
                "layer": p["layer"],
                "cat_group": p["cat_group"],
                "fp_input": p["fp_input"],
            }
            for cond in CONDS
        )
    return out


def _sample_idcs(
    pool: dict, layers: set[str], needle: str, n: int, seed: int
) -> set[str]:
    """--n 湖内 seeded 抽 n 个 canon idc（池已过湖谓词，无需再滤）。"""
    cands = sorted(
        {
            p["idc"]
            for p in pool.values()
            if (not layers or str(p.get("layer") or "") in layers)
            and (not needle or needle in p["idc"])
        }
    )
    return _sel.seeded(cands, n, seed)


def _conds(ctx: _sel.Ctx) -> bool:
    conds = _sel.csv_set(ctx.rp.get("conditions") or DEFAULT_CONDITIONS)
    return str(ctx.item.get("variant")) in conds


def _n_sample(ctx: _sel.Ctx) -> bool:
    return ctx.idc in _sample_idcs(_pool(), ctx.layers, ctx.needle, ctx.n, ctx.seed)


def _select(item: dict, rp: dict) -> bool:
    """G1 plan-filter：conditions（variant 门）→ ids 直选（bypass layers）
    → layers（缺省 core）→ only canon 子串 → n/seed 抽样。"""
    return _sel.select(
        item,
        rp,
        pre=_conds,
        ids="decisive",
        layers="core",
        only="canon",
        sample=_n_sample,
    )


# ---------------------------------------------------------------- Mode B/C 条件体
# （e2e_mock_bench.pipe_mode_condition 逐字移植；注入件在 _sabotage 单源）


def _run_tex_sync(
    work: Path,
    eng_name: str,
    timeout: float,
    *,
    translator=None,
    env_judge: bool | None = None,
    logfix_on: bool | None = None,
    fixloop_on: bool | None = None,
    logfix_max_chunks: int = logfix_mod.LOGFIX_MAX_CHUNKS,
) -> dict:
    src_copy = work / "_src_input"
    if not src_copy.exists():
        src_copy.mkdir(parents=True, exist_ok=True)
        for item in list(work.iterdir()):
            if item.name in ("_src_input", "base", "builds", "state"):
                continue
            dst = src_copy / item.name
            if item.is_dir():
                shutil.copytree(item, dst)
            else:
                shutil.copy2(item, dst)
    cfg = RunConfig(
        work_dir=work,
        engine=eng_name,
        compile_timeout=timeout,
        env_judge=env_judge,
        logfix_on=logfix_on,
        fixloop_on=fixloop_on,
        logfix_max_chunks=logfix_max_chunks,
        compile_en=False,
    )
    return asyncio.run(run_tex_pipeline(src_copy, cfg, translator=translator)).report


def _pipe_mode(
    work: Path,
    eng_name: str,
    main_rel: str,
    timeout: float,
    mode: str,
    *,
    env_judge: bool | None = None,
    logfix_on: bool | None = None,
    fixloop_on: bool | None = None,
    logfix_max_chunks: int = logfix_mod.LOGFIX_MAX_CHUNKS,
) -> dict:
    """Mode B/C 变体：翻译层换破坏/扰动 translator，其余全链复用 ``run_tex_pipeline``。"""
    _ = main_rel
    tr = SabotageTranslator() if mode == "B" else PerturbTranslator()
    rec = _run_tex_sync(
        work,
        eng_name,
        timeout,
        translator=tr,
        env_judge=env_judge,
        logfix_on=logfix_on,
        fixloop_on=fixloop_on,
        logfix_max_chunks=logfix_max_chunks,
    )
    rec["sabotage"] = {
        "mode": mode,
        "events": len(tr.events),
        "moved": sum(e.get("moved", 0) for e in tr.events),
    }
    return rec


# ---------------------------------------------------------------- stage: run


def _sibling_status(ctx, variant: str):
    """本 run 内 (idc,arm,up,variant,run) 的 cells 终态——跨 variant 归因
    查询（needs 只查同键，base-tec 抑制只能靠它）。

    返回 (found_this_run, status_or_None)。
    """
    if ctx.index is None:
        return False, None
    row = ctx.index.last_cell(ctx.idc, ctx.arm, ctx.up, variant, "run")
    if row is None or row.get("last_run") != ctx.run:
        return False, None
    return True, row.get("status")


def _route_engines(p: dict) -> list[str] | None:
    raw = str(p.get("route_engines") or "").strip()
    if not raw:
        return None
    return [s.strip() for s in raw.split(",") if s.strip()] or None


def _run(ctx):
    """单条件格：归因门 → src 投影 → route/find_main → 拷字节进
    workspace()/cond → cond 派发 → rec 全量进 metrics（>4KB 自动 $blob）。"""
    cond = ctx.variant
    p = ctx.params
    timeout = float(p.get("timeout") or 240.0)

    # base-tec 归因门（先查后投影——抑制路径零编译开销）：
    #   本 run pipe-tec clean/ok  → skip（旧口径「归因补跑」反面）
    #   本 run pipe-tec 其它终态  → 直跑（管线失败归因对照）
    #   本 run pipe-tec 非终态    → error retriable（queued/在飞/出错
    #                               不误判，resume 时复查秒收敛）
    #   本 run 无 pipe-tec 行      → 直跑（显式请求；conditions 未含）
    if cond == "base-tec":
        found, st = _sibling_status(ctx, "pipe-tec")
        if found and st in _TERMINAL:
            if st in ("clean", "ok"):
                ctx.emit(
                    {
                        "metrics": {
                            "cond": cond,
                            "epoch": EPOCH,
                            "suppressed_by": "pipe-tec",
                            "sibling_status": st,
                        }
                    }
                )
                return "skip"
        elif found:
            ctx.emit(
                {
                    "metrics": {
                        "cond": cond,
                        "epoch": EPOCH,
                        "deferred_on": "pipe-tec",
                        "sibling_status": st,
                    }
                }
            )
            return "error"

    src = ctx.src_path()
    if src is None:
        # 湖格取不出（池谓词后≈零触发）——湖缺口非稿件缺陷，skip
        # retriable 等 hydrate/restore 补齐（compilebench 同款 delta）。
        ctx.emit_note(f"{ctx.idc}: lake cell unavailable -> skip", level="warn")
        return "skip"

    route = route_project(src)
    route_d = {
        "engines": route.engines,
        "reject": route.reject,
        "reasons": route.reasons,
        "requires_xetex": route.requires_xetex,
    }
    base_metrics = {
        "cond": cond,
        "epoch": EPOCH,
        "layer": ctx.cell.get("layer"),
        "cat_group": ctx.cell.get("cat_group"),
        "route": route_d,
    }

    main = find_main_tex(src)
    if main is None:
        # 旧口径整行无 cond 键（矩阵 '·'）→ 新映射 reject 终态；route 段
        # 仍落 metrics 保可对照。
        sub = classify_no_main(src) or ""
        ctx.emit(
            {
                "metrics": {
                    **base_metrics,
                    "verdict": "no_main_tex",
                    "verdict_sub": sub,
                },
                "errors": [
                    {"code": "no_main_tex", "cat": "no_main_tex", "payload": sub}
                ],
            }
        )
        return "reject"
    main_rel = main.relative_to(src).as_posix()
    base_metrics["main"] = main_rel

    # 隔离工作区：workspace()/cond 每格 rmtree 重打 + 投影拷字节
    # （src_path 的 0444 硬链面绝不可原位写）。
    wroot = ctx.workspace() / cond
    if wroot.exists():
        shutil.rmtree(wroot)
    fsutil.copy_mutating(src, wroot)

    eng = "xelatex" if cond.endswith("xel") else "hjfy-pdflatex"
    kw = {
        "env_judge": p.get("env_judge"),
        "logfix_on": p.get("logfix_on"),
        "fixloop_on": p.get("fixloop_on"),
        "logfix_max_chunks": int(
            p.get("logfix_max_chunks") or logfix_mod.LOGFIX_MAX_CHUNKS
        ),
    }
    if cond.startswith("pipeB-"):
        rec = _pipe_mode(wroot, eng, main_rel, timeout, "B", **kw)
    elif cond.startswith("pipeC-"):
        rec = _pipe_mode(wroot, eng, main_rel, timeout, "C", **kw)
    elif cond.startswith("pipe"):
        rec = _run_tex_sync(wroot, eng, timeout, **kw)
    else:
        rec = base_condition(wroot, eng, main_rel, timeout)

    # rec 全量进 metrics（route/main/layer 工程级键合流；>4KB 由 events
    # $blob 自动卸载到 derived/blobs）。
    status = rec.get("status") or ((rec.get("verdict") or {}).get("status")) or "error"
    out = {"metrics": {**base_metrics, **rec}}
    if status in ("fail", "reject", "partial"):
        reasons = (rec.get("verdict") or {}).get("reasons") or []
        payload = str(reasons[0] if reasons else "")[:400]
        cat = "inject" if rec.get("reject_at") == "inject" else "verdict"
        out["errors"] = [{"code": status, "cat": cat, "payload": payload}]
    ctx.emit(out)
    return status


# ---------------------------------------------------------------- spec

spec = Spec(
    kind="e2e_mock",
    params={
        "timeout": Param(float, default=240.0, fp=True),
        "env_judge": Param(bool, default=None, fp=True),
        "logfix_on": Param(bool, default=None, fp=True),
        "fixloop_on": Param(bool, default=None, fp=True),
        "logfix_max_chunks": Param(int, default=logfix_mod.LOGFIX_MAX_CHUNKS, fp=True),
        "route_engines": Param(str, default="", fp=True),
        "conditions": Param(str, default=DEFAULT_CONDITIONS, fp=False),
        "layers": Param(str, default="core", fp=False),
        "ids": Param(str, default="", fp=False),
        "only": Param(str, default="", fp=False),
        "n": Param(int, default=0),
        "seed": Param(int, default=42),
    },
    items=_items,
    select=_select,
    freeze_plan=True,
    executor="thread",
    env_probes=["xelatex", "hjfy-pdflatex", "pdftotext"],
    code_deps=[
        "src/texlate/pipeline",
        "src/texlate/compile",
        "src/texlate/xlat",
        "src/texlate/latex",
        "src/texlate/core",
        "bench/py/specs/_sabotage.py",
    ],
    lake=True,
    prefetch=True,
    fetch_fn=None,
    lake_source="arxiv",
    same_id_serial=True,
    eval=False,
    stages=[
        Stage(
            "run",
            _run,
            # 唯一字母表（五终态缺 dirty_pdf + 双 retriable）——不为单点造预设。
            status_class={
                "ok": "terminal",
                "clean": "terminal",
                "partial": "terminal",
                "fail": "terminal",
                "reject": "terminal",
                "skip": "retriable",
                "error": "retriable",
            },
        ),
    ],
)
