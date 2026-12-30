"""在选择编译引擎之前完成译稿修订。模型救援只运行于首个引擎。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from texlate.core.config import ENV_NO_RESID_SWEEP, env_flag
from texlate.llm.engine.resid import sweep_chunks
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.mock import MockTranslator
from texlate.llm.protocol.adapters import adapter_for
from texlate.llm.types import PipelineConfig
from texlate.llm.validate import pair_feedback
from texlate.pipeline.config import (
    PipelineCallbacks,
    RepairPolicy,
    RunConfig,
    RunResult,
    chunk_db_id,
    chunk_to_in,
    resolve_prompt_prefix,
    tgt_lang_name,
)
from texlate.pipeline.tex.compile import (
    _seq_marks_enabled,
    build_revision,
    drop_sent_groups_for,
    expects_cjk,
)
from texlate.pipeline.tex.logfix import TreeRun, alogfix_round, logfix_event_summary

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.engine import CompRes
    from texlate.compile.log.judge import Verdict
    from texlate.core.models import ChunkIn
    from texlate.latex.model import ScanResult
    from texlate.llm.protocol.prompts import PaperPromptPrefix
    from texlate.llm.terms.glossary import Glossary
    from texlate.llm.translator import Translator


def _resid_sweep_enabled(config: RunConfig) -> bool:
    if config.share_sourced:
        return False
    if config.resid_sweep is not None:
        return config.resid_sweep
    return not env_flag(ENV_NO_RESID_SWEEP, default=False)


async def compile_and_align_revision(  # noqa: C901, PLR0913, PLR0915 -- 编排残英清扫、logfix 与跨引擎构建主入口
    *,
    base_dir: Path,
    work_dir: Path,
    rev: int,
    main_rel: str,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    chunk_rows: Sequence[dict[str, Any]],
    config: RunConfig,
    callbacks: PipelineCallbacks | None = None,
    translator: Translator | None = None,
    glossary: Glossary | None = None,
    policy: RepairPolicy | None = None,
    prefix: PaperPromptPrefix | None = None,
    cache: Any = None,  # noqa: ANN401 -- 兼容 MutableMapping 或 SegmentCache 鸭子类型
    resid_cache: Any = None,  # noqa: ANN401 -- 残英清扫独立段级缓存
    existing_en_pdf: Path | None = None,
    existing_en_sigs: set[str] | None = None,
    en_attempted: bool = False,
    en_prefetch_task: asyncio.Task[tuple[Path | None, set[str]]] | None = None,
) -> RunResult:
    """先冻结块内补翻结果，再用同一份译稿构建并发布。"""
    callbacks = callbacks or PipelineCallbacks()
    policy = policy or RepairPolicy.resolve(
        fixloop_on=config.fixloop_on, logfix_on=config.logfix_on
    )
    if (
        config.share_sourced
        or isinstance(translator, MockTranslator)
        or not adapter_for(
            getattr(translator, "model", "") or config.model or ""
        ).supports_system
    ):
        translator = None
    eff_prefix = resolve_prompt_prefix(
        work_dir=work_dir,
        chunk_rows=chunk_rows,
        tgt_lang=tgt_lang_name(config.target_lang),
        prefix=prefix,
        glossary=glossary,
        context_guidance=config.context_guidance,
        materialize=translator is not None,
    )

    revised = dict(translations)
    resid_mutated: set[str] = set()
    if translator is not None and _resid_sweep_enabled(config):
        sources = {
            str(r["chunk_id"]): str(r["src_text"])
            for r in chunk_rows
            if r.get("status") in {"ok", "fallback_orig"} and not r.get("error_code")
        }
        callbacks.check_cancelled()
        updates, metrics = await sweep_chunks(
            {cid: revised.get(cid, src) for cid, src in sources.items()},
            translator,
            cache=resid_cache if resid_cache is not None else cache,
            prefix=eff_prefix,
            target_lang=config.target_lang,
            cancelled=callbacks.cancelled,
        )
        callbacks.check_cancelled()
        for cid, text in updates.items():
            if not pair_feedback(sources[cid], text):
                if revised.get(cid) != text:
                    resid_mutated.add(cid)
                revised[cid] = text
            else:
                callbacks.log(f"resid_sweep: rejected invalid translation for {cid}")
        if metrics["spans"]:
            callbacks.log(
                f"resid_sweep: {metrics['replaced']}/{metrics['spans']} spans 补译"
                f"（{metrics['kept_en']} 留原）"
            )
    eff_rows = drop_sent_groups_for(chunk_rows, resid_mutated)
    sg_by_cid = {
        str(r["chunk_id"]): r["sent_groups"]
        for r in eff_rows
        if r.get("sent_groups") is not None
    }

    async def rescue(
        zh_dir: Path,
        engine_name: str,
        cur_trans: dict[str, str],
        res: CompRes,
        _compile_once: Callable[[], tuple[CompRes, Verdict]],
        en_sigs: set[str],
    ) -> tuple[dict[str, Any], CompRes, Verdict | None]:
        if translator is None:
            msg = "logfix requires a translator"
            raise RuntimeError(msg)
        scan_list = [(zh_dir / rel, sres) for rel, sres in scans.items()]
        trans_by_fidx: dict[int, dict[int, str]] = {}
        sg_by_fidx: dict[int, dict[int, list[list[int]]]] = {}
        chunk_ins: dict[str, ChunkIn] = {}
        db_of: dict[tuple[int, int], str] = {}
        for fidx, (rel, sres) in enumerate(scans.items()):
            fmap: dict[int, str] = {}
            sgmap: dict[int, list[list[int]]] = {}
            for c in sres.chunks:
                db_cid = chunk_db_id(rel, c.span.start, c.span.end)
                # 日志归因可能命中同一行的原文，不能借此重译已明确回退的块。
                if db_cid not in cur_trans:
                    continue
                key = f"{fidx}:{c.id}"
                db_of[fidx, c.id] = db_cid
                chunk_ins[key] = chunk_to_in(c, chunk_id=key, ph_map=sres.ph_map)
                fmap[c.id] = cur_trans[db_cid]
                if db_cid in sg_by_cid:
                    sgmap[c.id] = sg_by_cid[db_cid]
            trans_by_fidx[fidx] = fmap
            if sgmap:
                sg_by_fidx[fidx] = sgmap
        lf_pipe = XlatPipeline(
            translator,
            config=PipelineConfig(
                concurrency=min(4, max(1, config.concurrency)),
                tgt_lang=tgt_lang_name(config.target_lang),
            ),
            glossary=glossary,
            validator=pair_feedback,
            cache=cache,
            prefix=eff_prefix,
        )
        trun = TreeRun(
            scans=scan_list,
            trans=trans_by_fidx,
            chunk_ins=chunk_ins,
            pipe=lf_pipe,
            engine_name=engine_name,
            expect_cjk=expects_cjk(cur_trans, eff_rows),
            sent_groups=sg_by_fidx,
        )
        logfix_rep, res, v_lf = await alogfix_round(
            trun,
            zh_dir,
            main_rel,
            res,
            config.logfix_max_chunks,
            recompile=_compile_once,
            checkpoint=callbacks.check_cancelled,
            baseline_sigs=en_sigs or None,
            seq_marks=_seq_marks_enabled(config),
        )
        callbacks.logfix(logfix_rep)
        callbacks.sink_event(
            "logfix", {"phase": "done", **logfix_event_summary(logfix_rep)}
        )
        # 将 logfix 重译或回退的分块同步回 cur_trans
        for (fidx, ccid), db_cid in db_of.items():
            new_zh = trun.trans[fidx].get(ccid)
            if new_zh is None:
                cur_trans.pop(db_cid, None)
            else:
                cur_trans[db_cid] = new_zh

        return logfix_rep, res, v_lf

    return await build_revision(
        base_dir=base_dir,
        work_dir=work_dir,
        rev=rev,
        main_rel=main_rel,
        scans=scans,
        translations=revised,
        prefix=eff_prefix,
        chunk_rows=eff_rows,
        config=config,
        callbacks=callbacks,
        policy=policy,
        rescue=rescue if translator is not None and policy.logfix else None,
        llm_hook=config.llm_hook if translator is not None else None,
        existing_en_pdf=existing_en_pdf,
        existing_en_sigs=existing_en_sigs,
        en_attempted=en_attempted,
        en_prefetch_task=en_prefetch_task,
    )
