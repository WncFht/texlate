"""L2 单块原子重译与修复补丁回放（``pipeline/retranslate.py``）。

执行流程：
1. 调用 ``XlatPipeline.retranslate_chunk`` 重译目标块（失败即提前返回，不改磁盘与
   ``published_rev``）；
2. 基于不可变 ``base/``、更新后的译文与当前引擎锚点风格，物化隔离目录
   ``builds/rev-<N+1>-<eng>-<id>/`` 并执行 ``prepare_build``；
3. 回放上一已发布版本的 ``fix-overlay/``，保留历史修复而不覆盖新重译段落；
4. 重新编译并重新计算对齐数据（``dual.json`` 与 ``seqpos.json``）；
5. 仅在成功时调用 ``callbacks.on_publish(next_rev, engine, artifacts)``，失败时
   旧版 ``published_rev`` 保持完整不变。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from texlate.core.fs import copytree_asset_links
from texlate.core.sent_split import normalize_sent_groups
from texlate.pipeline._artifacts import compile_en_pdf, package_and_publish
from texlate.pipeline._overlay import apply_fix_overlay
from texlate.pipeline._pdf_refs import copy_build_pdf
from texlate.pipeline._revision import (
    RevisionMismatchError,
    load_revision,
    plan_rows,
    same_rows,
)
from texlate.pipeline.candidate import candidate_dir, candidate_write
from texlate.pipeline.config import (
    PROMPT_PREFIX_FILE,
    BuildArtifacts,
    PipelineCallbacks,
    RunConfig,
    load_prompt_prefix,
    materialize_prompt_prefix,
    tgt_lang_name,
    zh_slot,
)
from texlate.pipeline.logfix import merge_flags
from texlate.pipeline.tex_base import _check_cancelled, _safe_probe, parse_base
from texlate.pipeline.tex_compile import (
    _accepted_pdf,
    _compile_and_judge,
    _make_engine,
    _prepare_candidate,
    _sent_groups_by_cid,
    _seq_marks_enabled,
    need_native_en_pdf,
)
from texlate.xlat.client import usage_stage
from texlate.xlat.pipeline import (
    ChunkResult,
    PipelineConfig,
    XlatPipeline,
    chunk_to_in,
)
from texlate.xlat.validate import pair_feedback

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from texlate.compile.judge import Verdict
    from texlate.latex.model import ScanResult
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import Translator
    from texlate.xlat.prompts import PaperPromptPrefix

log = logging.getLogger(__name__)

DEFAULT_RETRANSLATE_FEEDBACK: Final = (
    "the previous translation of this chunk was rejected by the reader;"
    " produce a fresh, accurate translation"
)


@dataclass(slots=True)
class RetranslateResult:
    """单块重译任务的结构化返回结果。"""

    ok: bool
    published: bool
    chunk_id: str
    seq: int
    rev: int
    engine: str
    translation: str | None = None
    chunk_result: ChunkResult | None = None
    verdict: Verdict | None = None
    artifacts: BuildArtifacts | None = None
    effective_rows: list[dict[str, Any]] = field(default_factory=list)
    error_code: str | None = None
    message: str = ""
    overlay_replay: dict[str, Any] = field(default_factory=dict)


async def retranslate_chunk(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915
    *,
    work_dir: Path,
    base_dir: Path,
    main_rel: str,
    target_seq: int,
    chunk_rows: Sequence[dict[str, Any]],
    translations: Mapping[str, str],
    published_rev: int,
    engine_name: str,
    translator: Translator,
    config: RunConfig,
    prior_build_dir: Path | None = None,
    prior_had_zh_pdf: bool = True,
    scans: Mapping[str, ScanResult] | None = None,
    glossary: Glossary | None = None,
    prefix: PaperPromptPrefix | None = None,
    feedback: str = DEFAULT_RETRANSLATE_FEEDBACK,
    callbacks: PipelineCallbacks | None = None,
) -> RetranslateResult:
    """重译单个文本块，构建 ``builds/rev-<N+1>-<eng>-<id>/``，回放修复补丁并原子发布。"""
    cb = callbacks or PipelineCallbacks()
    target = next((r for r in chunk_rows if int(r["seq"]) == target_seq), None)
    target_cid = str(target["chunk_id"]) if target is not None else ""
    result = RetranslateResult(
        ok=False,
        published=False,
        chunk_id=target_cid,
        seq=target_seq,
        rev=published_rev,
        engine=engine_name,
    )
    if target is None:
        return replace(
            result, error_code="not_found", message=f"seq={target_seq} 无对应 chunk"
        )

    if scans is None:
        parsed = await asyncio.to_thread(
            parse_base,
            base_dir,
            main_rel,
            prior_build_dir=prior_build_dir,
            front_matter=config.front_matter,
            callbacks=cb,
        )
        scans = parsed.scans

    # 服务端重译以已发布的快照为准，直接调用方可提供未经发布的完整块集。
    frozen = None
    previous: list[dict[str, Any]] = []
    mismatch = ""
    if prior_build_dir is not None:
        try:
            previous, frozen = await asyncio.to_thread(
                load_revision,
                prior_build_dir,
                scans,
                base_dir=base_dir,
                main_rel=main_rel,
                target_lang=config.target_lang,
            )
        except RevisionMismatchError as exc:
            mismatch = str(exc)
    else:
        previous = plan_rows(scans)
        if len(previous) == len(chunk_rows):
            for r, current in zip(previous, chunk_rows, strict=True):
                r.update(
                    status=current["status"],
                    translation=translations.get(
                        r["chunk_id"], current.get("translation")
                    ),
                )
                sg_copy = normalize_sent_groups(current.get("sent_groups"))
                if sg_copy is not None:
                    r["sent_groups"] = sg_copy
    if not mismatch and not same_rows(chunk_rows, previous, replacing_seq=target_seq):
        mismatch = "已发布块与译稿不一致"
    if mismatch:
        return replace(
            result,
            error_code="parse",
            message=f"{mismatch}，保留旧版",
        )

    scan = scans[target["src_file"]]
    chunk = next(
        c
        for c in scan.chunks
        if (c.span.start, c.span.end) == (target["byte_start"], target["byte_end"])
    )
    target_ci = chunk_to_in(chunk, chunk_id=target_cid, ph_map=scan.ph_map)

    # 复用冻结前缀，重译候选不进入段级缓存。
    eff_prefix = frozen or prefix
    if eff_prefix is None:
        eff_prefix = load_prompt_prefix(work_dir / "export-state" / PROMPT_PREFIX_FILE)
    if eff_prefix is None:
        eff_prefix = materialize_prompt_prefix(
            chunk_rows,
            tgt_lang=tgt_lang_name(config.target_lang),
            context_guidance=config.context_guidance,
            glossary=glossary,
        )
    pipe = XlatPipeline(
        translator,
        config=PipelineConfig(
            concurrency=1,
            tgt_lang=tgt_lang_name(config.target_lang),
        ),
        glossary=glossary,
        validator=pair_feedback,
        prefix=eff_prefix,
    )
    _check_cancelled(cb)
    with usage_stage("retranslate"):
        chunk_res = await pipe.retranslate_chunk(target_ci, feedback)
    if chunk_res is None:
        return replace(
            result,
            error_code="provider_error",
            message=f"chunk #{target_seq} 传输层失败——保留原译与旧版",
        )
    if chunk_res.status != "ok":
        return replace(
            result,
            chunk_result=chunk_res,
            error_code="validate",
            message=f"chunk #{target_seq} 重译未过校验——保留原译与旧版",
        )

    next_rev = published_rev + 1
    result.chunk_result = chunk_res
    result.translation = chunk_res.translation
    with candidate_dir(work_dir) as build_dir:
        zh_dir = build_dir / "zh"

        updated_trans = {
            r["chunk_id"]: zh_slot(r) for r in previous if r["status"] == "ok"
        }
        updated_trans[target_cid] = chunk_res.translation
        updated_rows = [dict(r) for r in chunk_rows]
        updated_rows[target_seq].update(
            status="ok",
            translation=chunk_res.translation,
            error_code=None,
            warnings=json.dumps(chunk_res.warnings, ensure_ascii=False)
            if chunk_res.warnings
            else None,
        )
        updated_rows[target_seq].pop("sent_groups", None)
        sg_by_cid = _sent_groups_by_cid(updated_rows)
        seq_marks_on = _seq_marks_enabled(config)

        eng = _make_engine(config, engine_name)
        _, rejected = await _prepare_candidate(
            base_dir,
            zh_dir,
            main_rel,
            engine_name,
            scans=scans,
            translations=updated_trans,
            sent_groups=sg_by_cid,
            seq_marks=seq_marks_on,
            expect_cjk=bool(updated_trans),
            callbacks=cb,
        )
        if rejected is not None:
            return replace(
                result,
                error_code="inject_reject",
                message=f"重译注入被拒（{rejected}）——保留旧版 rev={published_rev}",
            )

        # 3. 回放上一已发布版本的 fix-overlay/（不覆盖新拼接的重译块）
        overlay_replay: dict[str, Any] = {
            "applied_files": [],
            "applied_hunks": 0,
            "engine_flags": [],
        }
        overlay_dir = None
        if prior_build_dir is not None and (prior_build_dir / "fix-overlay").is_dir():
            overlay_replay = await candidate_write(
                apply_fix_overlay,
                prior_build_dir / "fix-overlay",
                zh_dir,
                spliced_rels=set(scans),
            )
            # 将 overlay 延续到新版本，确保后续重译仍可复用
            overlay_dir = build_dir / "fix-overlay"
            copytree_asset_links(
                prior_build_dir / "fix-overlay",
                overlay_dir,
                dirs_exist_ok=True,
            )
            cb.log(
                f"retranslate: replayed fix-overlay files={len(overlay_replay['applied_files'])} "
                f"hunks={overlay_replay['applied_hunks']}"
            )

        # 含原生句级锚时按更新后的 sent_groups 重编 en.pdf 保持双侧对称；否则沿用旧 en.pdf
        en_pdf: Path | None = None
        if need_native_en_pdf(
            sg_by_cid, seq_marks=seq_marks_on, engine_name=engine_name
        ):
            en_pdf, _ = await candidate_write(
                compile_en_pdf,
                base_dir,
                build_dir / "en",
                build_dir / "en.pdf",
                main_rel,
                eng,
                scans,
                seq_marks=True,
                timeout=config.compile_timeout,
                fixloop_on=False,
                callbacks=cb,
                probe_fn=_safe_probe,
                deps_index=config.deps_index,
                translations=updated_trans,
                sent_groups=sg_by_cid,
            )
        elif prior_build_dir is not None and (prior_build_dir / "en.pdf").is_file():
            en_pdf = build_dir / "en.pdf"
            copy_build_pdf(prior_build_dir / "en.pdf", en_pdf)

        # 4. 重新编译 zh_dir
        result.overlay_replay = overlay_replay
        try:
            comp_res, verdict = await candidate_write(
                _compile_and_judge,
                eng,
                zh_dir,
                main_rel,
                flags=merge_flags((), overlay_replay.get("engine_flags")),
                expect_cjk=bool(updated_trans),
                config=config,
                callbacks=cb,
            )
        except Exception as e:  # noqa: BLE001 -- 重编译失败不改动旧版 published_rev
            log.warning("retranslate recompile crashed: %s", e)
            return replace(
                result,
                error_code="compile",
                message=f"重编译异常（{e}）——旧版 rev={published_rev} 完好保留",
            )

        result.verdict = verdict
        zh_pdf = _accepted_pdf(build_dir, comp_res, verdict)
        if verdict.status == "fail" or (prior_had_zh_pdf and zh_pdf is None):
            return replace(
                result,
                error_code="compile",
                message=f"重译编译验收失败（{verdict.status}）——旧版 rev={published_rev} 完好保留",
            )

        artifacts = await package_and_publish(
            base_dir=base_dir,
            main_rel=main_rel,
            target_lang=config.target_lang,
            prefix=eff_prefix,
            parent_build_dir=prior_build_dir,
            rev=next_rev,
            engine=engine_name,
            build_dir=build_dir,
            zh_dir=zh_dir,
            en_pdf=en_pdf,
            zh_pdf=zh_pdf,
            chunk_rows=updated_rows,
            scans=scans,
            callbacks=cb,
            comp_res=comp_res,
            fix_overlay_dir=overlay_dir,
        )

        return replace(
            result,
            ok=True,
            published=True,
            rev=next_rev,
            artifacts=artifacts,
            effective_rows=updated_rows,
            message=f"chunk #{target_seq} 已重译并发布 rev={next_rev}",
        )


__all__ = [
    "DEFAULT_RETRANSLATE_FEEDBACK",
    "RetranslateResult",
    "retranslate_chunk",
]
