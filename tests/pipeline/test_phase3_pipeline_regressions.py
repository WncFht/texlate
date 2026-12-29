"""Phase 3 Track 3 管线回归测试：prefix.json 持久化、CliSink 协议与轻量 Stage 3 辅助。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from conftest import MINI_TEX, RecordingEngine

from texlate.cli.output import CliSink
from texlate.llm.protocol.prompts import PaperPromptPrefix, build_paper_prefix
from texlate.llm.terms.glossary import Glossary, TermEntry
from texlate.pipeline.config import (
    PROMPT_PREFIX_FILE,
    PipelineCallbacks,
    RunConfig,
    load_prompt_prefix,
    save_prompt_prefix,
)
from texlate.pipeline.doc import _CancellableTranslator
from texlate.pipeline.tex import parse_base, prepare_base, run_tex_pipeline
from texlate.pipeline.tex.base import build_chunk_inputs, collect_blocked_env_cids
from texlate.pipeline.tex.retranslate import retranslate_chunk

if TYPE_CHECKING:
    from pathlib import Path


class _RecordingTranslator:
    """记录收到的 system 与 prompt_cache_key 的最小翻译器桩。"""

    def __init__(self, *, reasoning_effort: str = "medium") -> None:
        self.calls: list[dict[str, Any]] = []
        self.model = "stub-model"
        self.reasoning_effort = reasoning_effort

    async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        _ = (temperature, max_tokens, response_format, reasoning_effort)
        self.calls.append(
            {
                "system": system,
                "user": user,
                "prompt_cache_key": prompt_cache_key,
            }
        )
        return "这是重译后的中文段落。"


def test_prompt_prefix_save_load_roundtrip_and_fallback(tmp_path: Path) -> None:
    """P0 #10：``save_prompt_prefix``/``load_prompt_prefix`` 原子读写、损坏回退 None。"""
    prefix = build_paper_prefix(
        src_lang="English",
        tgt_lang="Chinese",
        doc_glossary={"Transformer": "变换器"},
        paper_ctx="Abstract context.",
    )
    path = tmp_path / "export-state" / PROMPT_PREFIX_FILE
    save_prompt_prefix(path, prefix)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["cache_key"] == prefix.cache_key
    assert raw["doc_glossary"] == {"Transformer": "变换器"}
    assert "ph_manifest" not in raw
    assert "prompt_domain" in raw

    loaded = load_prompt_prefix(path)
    assert loaded is not None
    assert loaded.system == prefix.system
    assert loaded.cache_key == prefix.cache_key
    assert loaded.doc_glossary == {"Transformer": "变换器"}
    assert loaded.paper_ctx == "Abstract context."

    # 遗留磁盘 prefix.json 携带 ph_manifest 键时应静默忽略并原样保留 system/cache_key
    legacy_raw = {**raw, "ph_manifest": "[[MATH_1]]"}
    legacy_path = tmp_path / "legacy-prefix.json"
    legacy_path.write_text(json.dumps(legacy_raw), encoding="utf-8")
    legacy_loaded = load_prompt_prefix(legacy_path)
    assert legacy_loaded == prefix

    # 缺失与损坏文件返回 None
    assert load_prompt_prefix(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert load_prompt_prefix(bad) is None
    bad.write_text('{"system": ""}', encoding="utf-8")
    assert load_prompt_prefix(bad) is None


@pytest.mark.asyncio
async def test_retranslate_loads_saved_prefix_and_materializes_when_absent(
    tmp_path: Path,
) -> None:
    """P0 #10：``retranslate_chunk`` 优先加载 ``export-state/prefix.json``，缺失时优雅物化。"""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.tex").write_text(
        MINI_TEX.replace(
            "\\end{document}",
            "\nThe Transformer architecture achieves state-of-the-art results.\n\\end{document}",
        ),
        encoding="utf-8",
    )
    work_dir = tmp_path / "work"
    base_dir = work_dir / "base"
    main_rel, _ = prepare_base(src_dir, base_dir)
    parsed = parse_base(base_dir, main_rel)
    assert parsed.chunk_rows
    cid = str(parsed.chunk_rows[0]["chunk_id"])
    for r in parsed.chunk_rows:
        r["status"] = "ok"
        r["translation"] = "初始中文译文。"

    # 1) 落盘包含自定义术语的 prefix.json，验证 retranslate_chunk 直接复用其 cache_key 与 system
    saved_prefix = build_paper_prefix(
        tgt_lang="Chinese",
        doc_glossary={"Transformer": "超级变换器"},
        paper_ctx="Saved abstract ctx",
    )
    prefix_path = work_dir / "export-state" / PROMPT_PREFIX_FILE
    save_prompt_prefix(prefix_path, saved_prefix)

    tr1 = _RecordingTranslator()
    cfg = RunConfig(
        work_dir=work_dir,
        engine="hjfy-pdflatex",
        compile_en=False,
        engine_factory=RecordingEngine,
    )
    res1 = await retranslate_chunk(
        work_dir=work_dir,
        base_dir=base_dir,
        main_rel=main_rel,
        target_seq=0,
        chunk_rows=parsed.chunk_rows,
        translations={cid: "初始中文译文。"},
        published_rev=1,
        engine_name="hjfy-pdflatex",
        translator=tr1,  # type: ignore[arg-type]
        config=cfg,
        prior_had_zh_pdf=False,
    )
    assert res1.ok
    assert res1.published
    assert tr1.calls
    assert tr1.calls[0]["system"] == saved_prefix.system
    assert tr1.calls[0]["prompt_cache_key"] == saved_prefix.cache_key

    # 2) 删除 prefix.json 后优雅回退物化（纳入 glossary）
    prefix_path.unlink()
    tr2 = _RecordingTranslator()
    gloss = Glossary(
        {"transformer": TermEntry(en="Transformer", zh="变换器", source="user")}
    )
    res2 = await retranslate_chunk(
        work_dir=work_dir,
        base_dir=base_dir,
        main_rel=main_rel,
        target_seq=0,
        chunk_rows=parsed.chunk_rows,
        translations={cid: "初始中文译文。"},
        published_rev=2,
        engine_name="hjfy-pdflatex",
        translator=tr2,  # type: ignore[arg-type]
        config=cfg,
        prior_had_zh_pdf=False,
        glossary=gloss,
    )
    assert res2.ok
    assert res2.published
    assert tr2.calls
    assert "变换器" in tr2.calls[0]["system"]
    assert tr2.calls[0]["prompt_cache_key"].startswith("texlate:")


@pytest.mark.asyncio
async def test_run_tex_pipeline_persists_prefix_and_emits_clisink_protocol(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], plain_terminal: None
) -> None:
    """P0 #10 + P0 #16：``run_tex_pipeline`` 落盘 ``prefix.json`` 并向 ``CliSink`` 发射完整相位事件。"""
    _ = plain_terminal
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.tex").write_text(MINI_TEX, encoding="utf-8")
    work_dir = tmp_path / "work"
    events: list[tuple[str, dict[str, Any]]] = []
    cli_sink = CliSink()

    class _TeeSink:
        def event(self, kind: str, payload: dict[str, Any]) -> None:
            events.append((kind, dict(payload)))
            cli_sink.event(kind, payload)

    cfg = RunConfig(
        work_dir=work_dir,
        engine="hjfy-pdflatex",
        compile_en=False,
        fixloop_on=False,
        logfix_on=False,
        engine_factory=RecordingEngine,
    )
    res = await run_tex_pipeline(
        src_dir,
        cfg,
        callbacks=PipelineCallbacks(sink=_TeeSink(), on_log=cli_sink.log),
    )
    assert res.status in ("clean", "partial")

    # P0 #10: export-state/prefix.json 已落盘并可加载
    loaded = load_prompt_prefix(work_dir / "export-state" / PROMPT_PREFIX_FILE)
    assert isinstance(loaded, PaperPromptPrefix)
    assert loaded.cache_key.startswith("texlate:")

    # P0 #16: translate 完整发射 start / chunk / done 三相位事件，CliSink 正常渲染
    tr_events = [p for k, p in events if k == "translate"]
    phases = [p.get("phase") for p in tr_events]
    assert phases[0] == "start"
    assert "chunk" in phases
    assert phases[-1] == "done"
    total_chunks = int(tr_events[0]["total"])
    assert total_chunks >= 1
    err = capsys.readouterr().err
    assert f"translate {total_chunks} chunks" in err
    assert f"translate done {total_chunks}/{total_chunks}" in err


def test_cancellable_translator_forwards_reasoning_effort() -> None:
    """``pipeline/doc.py``：``_CancellableTranslator`` 透传 ``reasoning_effort``。"""
    inner = _RecordingTranslator(reasoning_effort="low")
    wrapped = _CancellableTranslator(inner, lambda: False)  # type: ignore[arg-type]
    assert wrapped.reasoning_effort == "low"


@pytest.mark.asyncio
async def test_stage3_shared_helpers(tmp_path: Path) -> None:
    """轻量 Stage 3 去重辅助：``collect_blocked_env_cids`` 与 ``build_chunk_inputs``。"""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "First sentence of a realistic latex document that exceeds the stub "
        "threshold cleanly during parsing.\n\n"
        "Second sentence providing additional experimental evaluation and results "
        "for the proposed architecture.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    base_dir = tmp_path / "base"
    main_rel, _ = prepare_base(src_dir, base_dir)
    parsed = parse_base(base_dir, main_rel)
    tr = _RecordingTranslator()
    blocked = await collect_blocked_env_cids(parsed.scans, tr)  # type: ignore[arg-type]
    assert blocked == set()

    first_cid = str(parsed.chunk_rows[0]["chunk_id"])
    inputs = build_chunk_inputs(
        parsed.chunk_rows, parsed.scans, blocked_cids={first_cid}
    )
    assert all(ci.chunk_id != first_cid for ci in inputs)
    assert len(inputs) == len(parsed.chunk_rows) - 1


@pytest.mark.asyncio
async def test_translate_persists_prefix_then_retranslate_reuses_exact_prefix(
    tmp_path: Path,
) -> None:
    """E2E：``run_tex_pipeline`` 持久化 ``prefix.json`` → ``retranslate_chunk`` 精确复用同前缀。"""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{abstract}\n"
        "We study the Transformer model for scientific machine translation tasks.\n"
        "\\end{abstract}\n"
        "The Transformer architecture achieves state-of-the-art results across benchmarks.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    work_dir = tmp_path / "work"
    gloss = Glossary(
        {"transformer": TermEntry(en="Transformer", zh="变换器", source="user")}
    )
    cfg = RunConfig(
        work_dir=work_dir,
        engine="hjfy-pdflatex",
        compile_en=False,
        fixloop_on=False,
        logfix_on=False,
        glossary=gloss,
        engine_factory=RecordingEngine,
    )
    run_res = await run_tex_pipeline(src_dir, cfg)
    assert run_res.status in ("clean", "partial")

    prefix_path = work_dir / "export-state" / PROMPT_PREFIX_FILE
    persisted = load_prompt_prefix(prefix_path)
    assert isinstance(persisted, PaperPromptPrefix)
    assert persisted.doc_glossary == {"Transformer": "变换器"}
    assert "Transformer model" in persisted.paper_ctx
    assert persisted.prompt_domain == "latex"
    assert persisted.cache_key.startswith("texlate:")

    base_dir = work_dir / "base"
    parsed = parse_base(base_dir, run_res.main_rel)
    assert parsed.chunk_rows
    translations: dict[str, str] = {}
    for r in parsed.chunk_rows:
        r["status"] = "ok"
        r["translation"] = "初始中文译文。"
        translations[str(r["chunk_id"])] = "初始中文译文。"

    tr = _RecordingTranslator()
    ret_res = await retranslate_chunk(
        work_dir=work_dir,
        base_dir=base_dir,
        main_rel=run_res.main_rel,
        target_seq=0,
        chunk_rows=parsed.chunk_rows,
        translations=translations,
        published_rev=run_res.rev or 1,
        engine_name="hjfy-pdflatex",
        translator=tr,  # type: ignore[arg-type]
        config=cfg,
        prior_had_zh_pdf=False,
    )
    assert ret_res.ok
    assert ret_res.published
    assert tr.calls
    assert tr.calls[0]["system"] == persisted.system
    assert tr.calls[0]["prompt_cache_key"] == persisted.cache_key
    reloaded = load_prompt_prefix(prefix_path)
    assert reloaded == persisted
