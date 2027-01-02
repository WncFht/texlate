"""单块原子重译（重译失败或重编译未过时保持 ``published_rev`` 不变）。"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from texlate.core.sent_split import normalize_sent_groups
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.gateway.client import usage_stage
from texlate.llm.types import ChunkResult, PipelineConfig
from texlate.llm.validate import pair_feedback
from texlate.pipeline.chunks import chunk_to_in
from texlate.pipeline.config import (
    BuildArtifacts,
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    resolve_prompt_prefix,
    tgt_lang_name,
    zh_slot,
)
from texlate.pipeline.tex.artifacts import package_and_publish
from texlate.pipeline.tex.base import parse_base
from texlate.pipeline.tex.candidate import candidate_dir
from texlate.pipeline.tex.compile import build_candidate_once
from texlate.pipeline.tex.revision import (
    RevisionMismatchError,
    load_revision,
    plan_rows,
    same_rows,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from texlate.compile.log.judge import Verdict
    from texlate.latex.model import ScanResult
    from texlate.llm.protocol.prompts import PaperPromptPrefix
    from texlate.llm.terms.glossary import Glossary
    from texlate.llm.translator import Translator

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


async def retranslate_chunk(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915 -- 单块校验/重译/构建原语/发布原子流程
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
    """重译单个文本块，共用 ``build_candidate_once`` 回放修复补丁、复用 ``en.pdf`` 并原子发布。"""
    cb = callbacks or PipelineCallbacks()
    hit = next(
        ((i, r) for i, r in enumerate(chunk_rows) if int(r["seq"]) == target_seq),
        None,
    )
    target_idx, target = hit if hit is not None else (-1, None)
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

    parsed_math_starts: Mapping[str, tuple[int, int]] | None = None
    parsed_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None = None
    parsed_math_entries: Sequence[tuple[int, int, str, int, str]] | None = None
    parsed_ph_frags: Mapping[str, Mapping[str, str]] | None = None
    if scans is None:
        parsed = await asyncio.to_thread(
            parse_base,
            base_dir,
            main_rel,
            front_matter=config.front_matter,
            callbacks=cb,
        )
        scans = parsed.scans
        parsed_math_starts = parsed.file_math_starts
        parsed_math_maps = parsed.file_math_maps
        parsed_math_entries = parsed.math_entries
        parsed_ph_frags = parsed.ph_frag_map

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
    eff_prefix = resolve_prompt_prefix(
        work_dir=work_dir,
        chunk_rows=chunk_rows,
        tgt_lang=tgt_lang_name(config.target_lang),
        prefix=frozen or prefix,
        glossary=glossary,
        context_guidance=config.context_guidance,
        materialize=True,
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
    cb.check_cancelled()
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
        updated_trans = {
            r["chunk_id"]: zh_slot(r) for r in previous if r["status"] == "ok"
        }
        updated_trans[target_cid] = chunk_res.translation
        updated_rows = [dict(r) for r in chunk_rows]
        updated_rows[target_idx].update(
            status="ok",
            translation=chunk_res.translation,
            error_code=None,
            warnings=json.dumps(chunk_res.warnings, ensure_ascii=False)
            if chunk_res.warnings
            else None,
        )
        updated_rows[target_idx].pop("sent_groups", None)

        has_overlay = (
            prior_build_dir is not None and (prior_build_dir / "fix-overlay").is_dir()
        )
        try:
            attempt = await build_candidate_once(
                base_dir=base_dir,
                build_dir=build_dir,
                engine_name=engine_name,
                main_rel=main_rel,
                scans=scans,
                translations=updated_trans,
                chunk_rows=updated_rows,
                config=config,
                callbacks=cb,
                policy=RepairPolicy(fixloop=False, logfix=False),
                file_math_starts=parsed_math_starts,
                file_math_maps=parsed_math_maps,
                existing_en_pdf=(
                    prior_build_dir / "en.pdf" if prior_build_dir is not None else None
                ),
                compile_en=False,
                replay_overlay_dir=(
                    prior_build_dir / "fix-overlay" if has_overlay else None
                ),
                run_probe=not has_overlay,
            )
        except Exception as e:  # noqa: BLE001 -- 重编译失败不改动旧版 published_rev
            log.warning("retranslate recompile crashed: %s", e)
            return replace(
                result,
                error_code="compile",
                message=f"重编译异常（{e}）——旧版 rev={published_rev} 完好保留",
            )

        if attempt.inject_rejected is not None:
            return replace(
                result,
                error_code="inject_reject",
                message=f"重译注入被拒（{attempt.inject_rejected}）——保留旧版 rev={published_rev}",
            )

        result.overlay_replay = attempt.overlay_replay
        result.verdict = attempt.verdict
        if attempt.verdict is None or (
            attempt.verdict.status == "fail"
            or (prior_had_zh_pdf and attempt.zh_pdf is None)
        ):
            status = attempt.verdict.status if attempt.verdict else "fail"
            return replace(
                result,
                error_code="compile",
                message=f"重译编译验收失败（{status}）——旧版 rev={published_rev} 完好保留",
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
            zh_dir=attempt.zh_dir,
            en_pdf=attempt.en_pdf,
            zh_pdf=attempt.zh_pdf,
            chunk_rows=updated_rows,
            scans=scans,
            callbacks=cb,
            comp_res=attempt.res,
            fix_overlay_dir=attempt.fix_overlay_dir,
            math_entries=parsed_math_entries,
            ph_frag_map=parsed_ph_frags,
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
