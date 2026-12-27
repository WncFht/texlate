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
import shutil
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine import InjectRejectError, engine_for, prepare_build
from texlate.compile.judge import Verdict, judge
from texlate.core.config import ENV_NO_SEQ_MARKS, env_flag
from texlate.core.fs import copytree_asset_links
from texlate.core.texlog import log_text_of
from texlate.pipeline._artifacts import package_build_artifacts
from texlate.pipeline._revision import (
    RevisionMismatchError,
    load_revision,
    plan_rows,
    same_rows,
)
from texlate.pipeline.candidate import new_candidate_dir, seal_candidate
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
from texlate.pipeline.tex import (
    apply_fix_overlay,
    parse_base,
    splice_zh_tree,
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
    cache: Any = None,  # noqa: ANN401 -- 兼容 MutableMapping 或 SegmentCache 鸭子类型
    feedback: str = DEFAULT_RETRANSLATE_FEEDBACK,
    callbacks: PipelineCallbacks | None = None,
) -> RetranslateResult:
    """重译单个文本块，构建 ``builds/rev-<N+1>-<eng>-<id>/``，回放修复补丁并原子发布。"""
    cb = callbacks or PipelineCallbacks()
    target = next((r for r in chunk_rows if int(r["seq"]) == target_seq), None)
    if target is None:
        return RetranslateResult(
            ok=False,
            published=False,
            chunk_id="",
            seq=target_seq,
            rev=published_rev,
            engine=engine_name,
            error_code="not_found",
            message=f"seq={target_seq} 无对应 chunk",
        )
    target_cid = str(target["chunk_id"])

    if scans is None:
        parsed = await asyncio.to_thread(
            parse_base,
            base_dir,
            main_rel,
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
    if not mismatch and not same_rows(chunk_rows, previous, replacing_seq=target_seq):
        mismatch = "已发布块与译稿不一致"
    if mismatch:
        return RetranslateResult(
            ok=False,
            published=False,
            chunk_id=target_cid,
            seq=target_seq,
            rev=published_rev,
            engine=engine_name,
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

    # 1. 经 XlatPipeline 重译单个文本块（复用冻结前缀与段级缓存，打标 retranslate 阶段）
    eff_prefix = frozen or prefix
    if eff_prefix is None:
        eff_prefix = load_prompt_prefix(work_dir / "export-state" / PROMPT_PREFIX_FILE)
    if eff_prefix is None:
        eff_prefix = materialize_prompt_prefix(
            chunk_rows,
            tgt_lang=tgt_lang_name(config.target_lang),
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
        cache=cache,
        prefix=eff_prefix,
    )
    with usage_stage("retranslate"):
        chunk_res = await pipe.retranslate_chunk(target_ci, feedback)
    if chunk_res is None:
        return RetranslateResult(
            ok=False,
            published=False,
            chunk_id=target_cid,
            seq=target_seq,
            rev=published_rev,
            engine=engine_name,
            error_code="provider_error",
            message=f"chunk #{target_seq} 传输层失败——保留原译与旧版",
        )
    if chunk_res.status != "ok":
        return RetranslateResult(
            ok=False,
            published=False,
            chunk_id=target_cid,
            seq=target_seq,
            rev=published_rev,
            engine=engine_name,
            chunk_result=chunk_res,
            error_code="validate",
            message=f"chunk #{target_seq} 重译未过校验——保留原译与旧版",
        )

    next_rev = published_rev + 1
    build_dir = new_candidate_dir(work_dir)
    try:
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

        eng = (
            config.engine_factory(engine_name)
            if config.engine_factory is not None
            else engine_for(engine_name)
        )
        seq_marks = (
            config.seq_marks
            if config.seq_marks is not None
            else not env_flag(ENV_NO_SEQ_MARKS, default=False)
        )

        await asyncio.to_thread(
            splice_zh_tree,
            base_dir,
            zh_dir,
            scans,
            updated_trans,
            seq_marks=seq_marks,
            callbacks=cb,
        )

        try:
            await asyncio.to_thread(
                prepare_build,
                zh_dir,
                main_rel,
                engine_name,
                expect_cjk=bool(updated_trans),
                seq_marks=seq_marks,
            )
        except InjectRejectError as e:
            return RetranslateResult(
                ok=False,
                published=False,
                chunk_id=target_cid,
                seq=target_seq,
                rev=published_rev,
                engine=engine_name,
                translation=chunk_res.translation,
                chunk_result=chunk_res,
                error_code="inject_reject",
                message=f"重译注入被拒（{e.reason}）——保留旧版 rev={published_rev}",
            )

        # 3. 回放上一已发布版本的 fix-overlay/（不覆盖新拼接的重译块）
        overlay_replay: dict[str, Any] = {
            "applied_files": [],
            "applied_hunks": 0,
            "engine_flags": [],
        }
        prior_dir = prior_build_dir
        if prior_dir is not None and (prior_dir / "fix-overlay").is_dir():
            overlay_replay = await asyncio.to_thread(
                apply_fix_overlay,
                prior_dir / "fix-overlay",
                zh_dir,
                spliced_rels=set(scans.keys()),
            )
            # 将 overlay 延续到新版本，确保后续重译仍可复用
            copytree_asset_links(
                prior_dir / "fix-overlay",
                build_dir / "fix-overlay",
                dirs_exist_ok=True,
            )
            cb.log(
                f"retranslate: replayed fix-overlay files={len(overlay_replay['applied_files'])} "
                f"hunks={overlay_replay['applied_hunks']}"
            )

        # 沿用上一已发布版本的 en.pdf（若存在）
        en_pdf: Path | None = None
        if prior_dir is not None and (prior_dir / "en.pdf").is_file():
            en_pdf = build_dir / "en.pdf"
            shutil.copyfile(prior_dir / "en.pdf", en_pdf)

        # 4. 重新编译 zh_dir
        replayed_flags = merge_flags((), overlay_replay.get("engine_flags"))
        try:
            comp_res = await asyncio.to_thread(
                eng.compile,
                zh_dir,
                main_rel,
                timeout=config.compile_timeout,
                sandbox=True,
                flags=replayed_flags,
                should_cancel=cb.should_cancel,
            )
            verdict = judge(
                comp_res,
                expect_cjk=bool(updated_trans),
                log_text=log_text_of(comp_res),
            )
        except Exception as e:  # noqa: BLE001 -- 重编译失败不改动旧版 published_rev
            log.warning("retranslate recompile crashed: %s", e)
            return RetranslateResult(
                ok=False,
                published=False,
                chunk_id=target_cid,
                seq=target_seq,
                rev=published_rev,
                engine=engine_name,
                translation=chunk_res.translation,
                chunk_result=chunk_res,
                error_code="compile",
                message=f"重编译异常（{e}）——旧版 rev={published_rev} 完好保留",
                overlay_replay=overlay_replay,
            )

        # 5. 原子发布检查：若旧版已有 zh.pdf 而新版未产出，拒绝发布以保旧版完好
        if verdict.status == "fail" or (
            prior_had_zh_pdf
            and not (
                comp_res.has_pdf and comp_res.pdf is not None and comp_res.pdf.is_file()
            )
        ):
            return RetranslateResult(
                ok=False,
                published=False,
                chunk_id=target_cid,
                seq=target_seq,
                rev=published_rev,
                engine=engine_name,
                translation=chunk_res.translation,
                chunk_result=chunk_res,
                verdict=verdict,
                error_code="compile",
                message=f"重译编译验收失败（{verdict.status}）——旧版 rev={published_rev} 完好保留",
                overlay_replay=overlay_replay,
            )

        zh_pdf: Path | None = None
        if comp_res.has_pdf and comp_res.pdf is not None and comp_res.pdf.is_file():
            zh_pdf = build_dir / "zh.pdf"
            shutil.copyfile(comp_res.pdf, zh_pdf)

        artifacts = await package_build_artifacts(
            base_dir=base_dir,
            main_rel=main_rel,
            target_lang=config.target_lang,
            prefix=eff_prefix,
            parent_build_dir=prior_dir,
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
            fix_overlay_dir=(
                build_dir / "fix-overlay"
                if (build_dir / "fix-overlay").is_dir()
                else None
            ),
        )

        if cb.cancelled():
            raise asyncio.CancelledError
        seal_candidate(artifacts)
        if cb.on_publish is not None:
            try:
                cb.on_publish(next_rev, engine_name, artifacts)
            except BaseException:
                shutil.rmtree(artifacts.build_dir, ignore_errors=True)
                raise

        return RetranslateResult(
            ok=True,
            published=True,
            chunk_id=target_cid,
            seq=target_seq,
            rev=next_rev,
            engine=engine_name,
            translation=chunk_res.translation,
            chunk_result=chunk_res,
            verdict=verdict,
            artifacts=artifacts,
            effective_rows=updated_rows,
            message=f"chunk #{target_seq} 已重译并发布 rev={next_rev}",
            overlay_replay=overlay_replay,
        )
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)


__all__ = [
    "DEFAULT_RETRANSLATE_FEEDBACK",
    "RetranslateResult",
    "retranslate_chunk",
]
