"""L2 TeX 管线基础准备、解析与依赖探针辅助（``pipeline/tex/base.py``）。"""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.compile.project.mainfile import classify_no_main, find_main_tex
from texlate.compile.project.prepare import prepare_common
from texlate.compile.project.probe import deps_diff, target_probe
from texlate.core.fs import copytree_asset_links, safe_resolve
from texlate.core.models import ChunkIn
from texlate.latex.api import scan_tex_tree
from texlate.latex.reconstruct import collect_math_marks
from texlate.latex.tables import ARG_TRANSPARENT_ENVS, REGISTRY
from texlate.llm.gateway.client import usage_stage
from texlate.llm.mock import MockTranslator
from texlate.llm.translator import call_translator
from texlate.pipeline.chunks import chunk_to_in
from texlate.pipeline.config import (
    PipelineCallbacks,
    RouteRejectError,
    StageError,
    chunk_db_id,
    default_front_matter,
)
from texlate.pipeline.tex.revision import plan_rows

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.engine import CompRes
    from texlate.latex.model import ScanResult
    from texlate.llm.translator import Translator

log = logging.getLogger(__name__)

__all__ = [
    "ParseOutcome",
    "_log_probe_diff",
    "_safe_probe",
    "build_chunk_inputs",
    "build_math_cache",
    "collect_blocked_env_cids",
    "collect_chunk_trans_and_sg",
    "judge_unknown_envs",
    "parse_base",
    "ph_frag_map_for_scans",
    "prepare_base",
]


def prepare_base(
    src_dir: Path,
    base_dir: Path,
    *,
    main_override: str = "",
    callbacks: PipelineCallbacks | None = None,
) -> tuple[str, dict[str, Any]]:
    """从 ``src_dir`` 创建不可变、引擎无关的 ``base/`` 目录（仅执行 ``prepare_common``）。"""
    cb = callbacks or PipelineCallbacks()
    cb.check_cancelled()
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


def ph_frag_map_for_scans(scans: Mapping[str, ScanResult]) -> dict[str, dict[str, str]]:
    """为已解析的 ``scans`` 构建 ``chunk_db_id -> ph_fragments`` 映射。"""
    frag_of: dict[str, dict[str, str]] = {}
    for rel, res in scans.items():
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            ci = chunk_to_in(c, chunk_id=cid, ph_map=res.ph_map)
            if ci.ph_fragments:
                frag_of[cid] = ci.ph_fragments
    return frag_of


def build_math_cache(
    scans: Mapping[str, ScanResult],
    *,
    math_maps_out: dict[str, dict[tuple[int, str], int]] | None = None,
) -> tuple[dict[str, tuple[int, int]], list[tuple[int, int, str, int, str]]]:
    """单遍计算各文件 ``(seq0, math_id_start)`` 起点、``math_map`` 与全局数学锚点表。"""
    file_math_starts: dict[str, tuple[int, int]] = {}
    math_entries: list[tuple[int, int, str, int, str]] = []
    seq0 = 0
    next_mid = 1
    for rel, res in scans.items():
        file_math_starts[rel] = (seq0, next_mid)
        entries, m_map, next_mid = collect_math_marks(
            res, mark_seq0=seq0, start_id=next_mid
        )
        if math_maps_out is not None:
            math_maps_out[rel] = m_map
        math_entries.extend(m.as_row() for m in entries)
        seq0 += len(res.chunks)
    return file_math_starts, math_entries


def collect_chunk_trans_and_sg(
    rel: str,
    res: ScanResult,
    translations: Mapping[str, str] | None,
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None,
) -> tuple[dict[int, str], dict[int, Sequence[Sequence[int]] | None]]:
    """将 ``chunk_db_id`` 键控的译文与句组映射投影为单文件内 ``c.id`` 键控映射。"""
    by_int: dict[int, str] = {}
    sg_by_int: dict[int, Sequence[Sequence[int]] | None] = {}
    if translations is None:
        return by_int, sg_by_int
    for c in res.chunks:
        cid = chunk_db_id(rel, c.span.start, c.span.end)
        zh = translations.get(cid)
        if zh is not None:
            by_int[c.id] = zh
            if sent_groups is not None and cid in sent_groups:
                sg_by_int[c.id] = sent_groups[cid]
    return by_int, sg_by_int


# ---------------------------------------------------------------- 阶段 2：解析 base/


@dataclass(slots=True)
class ParseOutcome:
    """对不可变 ``base/`` 执行引擎无关扫描的结构化结果（含一次性数学与占位符缓存）。"""

    scans: dict[str, ScanResult]
    chunk_rows: list[dict[str, Any]]
    support_files: list[str]
    fault_files: list[str]
    unreachable: list[str]
    file_math_starts: dict[str, tuple[int, int]] = field(default_factory=dict)
    file_math_maps: dict[str, dict[tuple[int, str], int]] = field(default_factory=dict)
    math_entries: list[tuple[int, int, str, int, str]] = field(default_factory=list)
    ph_frag_map: dict[str, dict[str, str]] = field(default_factory=dict)


def parse_base(
    base_dir: Path,
    main_rel: str,
    *,
    front_matter: frozenset[str] | None = None,
    prior_build_dir: Path | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> ParseOutcome:
    """解析不可变 ``base/``，产出稳定的引擎无关待翻译分块及预计算锚点缓存。"""
    cb = callbacks or PipelineCallbacks()
    fm = default_front_matter() if front_matter is None else front_matter
    tree = scan_tex_tree(
        base_dir,
        main=(base_dir / main_rel) if main_rel else None,
        on_file=lambda _p: cb.check_cancelled(),
        front_matter=fm,
    )
    for rel in tree.unreachable:
        cb.log(f"parse skip {rel}: unreachable from main")
    fault_files: list[str] = []
    for rel, exc in tree.fault:
        fault_files.append(rel)
        cb.log(f"parse skip {rel}: {exc}")
    del prior_build_dir
    scans = {rel: scan for _, rel, scan in tree.parsed}
    file_math_maps: dict[str, dict[tuple[int, str], int]] = {}
    file_math_starts, math_entries = build_math_cache(
        scans, math_maps_out=file_math_maps
    )
    ph_frag_map = ph_frag_map_for_scans(scans)
    return ParseOutcome(
        scans=scans,
        chunk_rows=plan_rows(scans),
        support_files=list(tree.support),
        fault_files=fault_files,
        unreachable=list(tree.unreachable),
        file_math_starts=file_math_starts,
        file_math_maps=file_math_maps,
        math_entries=math_entries,
        ph_frag_map=ph_frag_map,
    )


_ENV_JUDGE_PROMPT = """\
You classify unknown LaTeX environments in a paper being translated to Chinese.
For each environment name with a sample of its body, decide whether its body
contains human prose that should be translated (true) or code/diagram/DSL/data/
theorem-free syntax that MUST be left untouched to avoid breaking LaTeX (false).
Reply with ONLY a JSON object mapping each environment name to a boolean."""


def _parse_env_verdicts(raw: str, names: Iterable[str]) -> dict[str, bool]:
    m = re.search(r"\{[^{}]*\}", raw, re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    allowed = set(names)
    return {k: bool(v) for k, v in data.items() if k in allowed and isinstance(v, bool)}


async def judge_unknown_envs(
    samples: dict[str, str], translator: Translator
) -> dict[str, bool]:
    """询问 LLM 未知 LaTeX 环境是否包含应翻译的自然语言正文。"""
    if not samples:
        return {}
    user = "\n\n".join(
        f"\\begin{{{name}}}\n{body[:300]}\n\\end{{{name}}}"
        for name, body in sorted(samples.items())
    )
    try:
        with usage_stage("env_judge"):
            raw = await call_translator(
                translator,
                system=_ENV_JUDGE_PROMPT,
                user=user,
                temperature=0.1,
                max_tokens=8192,
                response_format={"type": "json_object"},
                reasoning_effort="none",
            )
    except Exception as exc:  # noqa: BLE001 -- LLM 判定失败保守保留全部未知环境
        log.warning("env_judge failed (%s); keeping all unknown envs", exc)
        return {}
    return _parse_env_verdicts(raw, samples.keys())


_KNOWN_PROSE_ENVS = frozenset(
    {
        "document",
        "abstract",
        "figure",
        "figure*",
        "table",
        "table*",
        "tabular",
        "tabular*",
        "longtable",
    }
)


def _is_known_env(env: str, sres: ScanResult) -> bool:
    lookup_env = getattr(sres.macros, "lookup_env", None)
    return (
        env in _KNOWN_PROSE_ENVS
        or env in ARG_TRANSPARENT_ENVS
        or REGISTRY.lookup_env(env) is not None
        or (callable(lookup_env) and lookup_env(env) is not None)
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
            if c.env and c.env not in samples and not _is_known_env(c.env, sres):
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
        extra_ph_frags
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


def _safe_probe(  # noqa: PLR0913 -- 显式注入探针回调与依赖索引
    work: Path,
    main_rel: str,
    cb: PipelineCallbacks,
    *,
    engine_name: str = "",
    deps_index: Any = None,  # noqa: ANN401 -- 可选外部依赖索引对象
    probe_fn: Callable[..., Any] | None = None,
) -> Any:  # noqa: ANN401 -- 返回 ProbeReport 或 None
    try:
        fn = probe_fn if probe_fn is not None else target_probe
        rep = fn(work, main_rel, deps_index=deps_index)
    except Exception as e:  # noqa: BLE001 -- 探针异常降级不中断编译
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


def _log_probe_diff(probe_rep: Any, res: CompRes, cb: PipelineCallbacks) -> None:  # noqa: ANN401 -- 兼容任意探针报告对象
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
