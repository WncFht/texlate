"""L2 TeX 管线基础准备与解析阶段（``pipeline/tex_base.py``）。

负责引擎无关的前置阶段以及编译依赖探针辅助：

1. ``prepare_base``：复制源码树到不可变 ``base/``，执行 ``prepare_common`` 预处理、
   入口文件定位与路由校验；
2. ``parse_base``：调用 ``scan_tex_tree`` 提取与引擎无关的待翻译文本块；
3. ``_safe_probe`` / ``_log_probe_diff``：安全调用 ``target_probe`` 并输出依赖差分日志。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from texlate.compile.mainfile import classify_no_main, find_main_tex
from texlate.compile.prepare import prepare_common
from texlate.compile.probe import deps_diff, target_probe
from texlate.core.fs import copytree_asset_links, safe_resolve
from texlate.latex.api import scan_tex_tree
from texlate.pipeline._artifacts import ph_frag_map_for_scans
from texlate.pipeline.config import (
    PipelineCallbacks,
    RouteRejectError,
    StageError,
    chunk_db_id,
    default_front_matter,
)
from texlate.pipeline.logfix import judge_unknown_envs
from texlate.xlat.pipeline import ChunkIn, MockTranslator
from texlate.xlat.prompts import normalize_kind

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from texlate.compile.engine import CompRes
    from texlate.latex.model import ScanResult
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)

__all__ = [
    "ParseOutcome",
    "_check_cancelled",
    "_log_probe_diff",
    "_safe_probe",
    "build_chunk_inputs",
    "collect_blocked_env_cids",
    "parse_base",
    "prepare_base",
]


def _check_cancelled(cb: PipelineCallbacks) -> None:
    if cb.cancelled():
        raise asyncio.CancelledError


def prepare_base(
    src_dir: Path,
    base_dir: Path,
    *,
    main_override: str = "",
    callbacks: PipelineCallbacks | None = None,
) -> tuple[str, dict[str, Any]]:
    """从 ``src_dir`` 创建不可变、引擎无关的 ``base/`` 目录。

    仅执行 ``compile.prepare.prepare_common()``，绝不将 ``fontspec``/``xeCJK``/
    ``ctex`` 或引擎专属锚点写入 ``base/``。
    """
    cb = callbacks or PipelineCallbacks()
    _check_cancelled(cb)
    if base_dir.exists():
        shutil.rmtree(base_dir)
    copytree_asset_links(src_dir, base_dir)
    if main_override:
        base_r = base_dir.resolve()
        cand = safe_resolve(base_dir / main_override)
        if cand is None or not cand.is_relative_to(base_r):
            code = "parse"
            msg = f"main override 越出工程目录: {main_override}"
            raise StageError(code, msg, retryable=False, stage="parsing")
        if not cand.is_file():
            code = "parse"
            msg = f"main override 不存在: {main_override}"
            raise StageError(code, msg, retryable=False, stage="parsing")
        main_rel = cand.relative_to(base_r).as_posix()
    else:
        main = find_main_tex(base_dir)
        if main is None:
            sub = classify_no_main(base_dir)
            msg = f"no main tex:{sub}" if sub else "no main tex"
            raise RouteRejectError(msg)
        main_rel = main.relative_to(base_dir).as_posix()

    stats = prepare_common(base_dir, main_rel).to_dict()
    cb.log(f"normalize: {stats}")
    cb.sink_event("stage", {"stage": "normalize"})
    return main_rel, stats


# ---------------------------------------------------------------- 阶段 2：解析 base/


@dataclass(slots=True)
class ParseOutcome:
    """对不可变 ``base/`` 执行引擎无关扫描的结构化结果。"""

    scans: dict[str, ScanResult]
    chunk_rows: list[dict[str, Any]]
    support_files: list[str]
    fault_files: list[str]
    unreachable: list[str]


def parse_base(
    base_dir: Path,
    main_rel: str,
    *,
    front_matter: frozenset[str] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> ParseOutcome:
    """解析不可变 ``base/``，产出稳定的引擎无关待翻译分块。"""
    cb = callbacks or PipelineCallbacks()
    fm = default_front_matter() if front_matter is None else front_matter
    tree = scan_tex_tree(
        base_dir,
        main=(base_dir / main_rel) if main_rel else None,
        on_file=lambda _p: _check_cancelled(cb),
        front_matter=fm,
    )
    for rel in tree.unreachable:
        cb.log(f"parse skip {rel}: unreachable from main")
    fault_files: list[str] = []
    for rel, exc in tree.fault:
        fault_files.append(rel)
        cb.log(f"parse skip {rel}: {exc}")
    rows: list[dict[str, Any]] = []
    scans: dict[str, ScanResult] = {}
    for _f, rel, res in tree.parsed:
        scans[rel] = res
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            rows.append(
                {
                    "seq": len(rows),
                    "chunk_id": cid,
                    "src_file": rel,
                    "byte_start": c.span.start,
                    "byte_end": c.span.end,
                    "kind": normalize_kind(c.context),
                    "src_text": c.content,
                    "status": "pending",
                    "translation": None,
                }
            )
    return ParseOutcome(
        scans=scans,
        chunk_rows=rows,
        support_files=list(tree.support),
        fault_files=fault_files,
        unreachable=list(tree.unreachable),
    )


async def collect_blocked_env_cids(
    scans: Mapping[str, ScanResult],
    translator: Translator,
) -> set[str]:
    """判定未知 LaTeX 环境是否为非正文，返回被拦截分块的 ``chunk_id`` 集合（无副作用）。"""
    if isinstance(translator, MockTranslator) or not scans:
        return set()
    samples: dict[str, str] = {}
    for sres in scans.values():
        for c in sres.chunks:
            if c.env and c.env not in samples:
                samples[c.env] = c.content
    if not samples:
        return set()
    verdicts = await judge_unknown_envs(samples, translator)
    blocked_envs = {e for e, ok in verdicts.items() if not ok}
    if not blocked_envs:
        return set()
    return {
        chunk_db_id(rel, c.span.start, c.span.end)
        for rel, sres in scans.items()
        for c in sres.chunks
        if c.env in blocked_envs
    }


def build_chunk_inputs(
    chunk_rows: Sequence[Mapping[str, Any]],
    scans: Mapping[str, ScanResult],
    *,
    blocked_cids: set[str] | frozenset[str] = frozenset(),
    extra_ph_frags: Mapping[str, dict[str, str]] | None = None,
) -> list[ChunkIn]:
    """将分块行与占位符碎片组装为 ``XlatPipeline`` 的待翻译 ``ChunkIn`` 列表（无副作用）。"""
    frag_of = (
        dict(extra_ph_frags)
        if extra_ph_frags is not None
        else (ph_frag_map_for_scans(scans) if scans else {})
    )
    return [
        ChunkIn(
            chunk_id=str(r["chunk_id"]),
            content=str(r["src_text"]),
            kind=str(r["kind"]),
            ph_fragments=frag_of.get(str(r["chunk_id"])),
        )
        for r in chunk_rows
        if str(r["chunk_id"]) not in blocked_cids
    ]


# ---------------------------------------------------------------- 依赖探针辅助


def _safe_probe(
    work: Path,
    main_rel: str,
    cb: PipelineCallbacks,
    *,
    engine_name: str = "",
    deps_index: Any = None,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    try:
        tex_mod = sys.modules.get("texlate.pipeline.tex")
        probe_fn = getattr(tex_mod, "target_probe", target_probe)
        rep = probe_fn(work, main_rel, deps_index=deps_index)
    except Exception as e:  # noqa: BLE001
        cb.log(f"probe crashed: {e}")
        return None
    n_tl = sum(1 for d in rep.deps if d.resolved == "tl_pkg")
    n_miss = len(rep.missing)
    parts = [f"deps={len(rep.deps)}", f"tl_pkg={n_tl}", f"missing={n_miss}"]
    if rep.flags:
        parts.append(f"flags={','.join(rep.flags)}")
    if rep.prefer_engine:
        parts.append(f"prefer_engine={rep.prefer_engine}")
    cb.log("probe: " + " ".join(parts))
    if rep.missing:
        cb.log("probe missing: " + ", ".join(rep.missing))
    if rep.tl_packages:
        cb.log("probe tl_pkg: " + ", ".join(rep.tl_packages))
    if rep.prefer_engine and engine_name and rep.prefer_engine != engine_name:
        cb.log(
            f"probe prefer_engine={rep.prefer_engine} 与当前引擎 {engine_name} 不一致"
        )
    return rep


def _log_probe_diff(probe_rep: Any, res: CompRes, cb: PipelineCallbacks) -> None:  # noqa: ANN401
    if probe_rep is None:
        return
    diff = deps_diff(probe_rep.inputs, res.deps)
    if not diff.authoritative:
        cb.log("probe diff: 差分不可判（引擎未产出依赖集）")
        return
    cb.log(
        f"probe diff: seen={len(diff.seen)} unread={len(diff.unseen)}"
        f" undeclared={len(diff.extra)}"
    )
    if probe_rep.missing:
        status = [
            f"{m}={'recorded' if diff.saw(m) else 'unseen'}" for m in probe_rep.missing
        ]
        cb.log("probe missing check: " + ", ".join(status))
