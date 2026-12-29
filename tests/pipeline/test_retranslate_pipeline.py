"""Unified L2 ``pipeline.retranslate`` tests: new rev-N+1 build, ``fix-overlay`` replay,
and atomic failure rollback preserving previous ``published_rev``.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest
from conftest import MINI_TEX, RecordingEngine, failing_engine

from texlate.compile.fix.fixloop import FixOutcome
from texlate.llm.gateway.client import ChatError
from texlate.llm.mock import MockTranslator
from texlate.pipeline.config import PipelineCallbacks, RunConfig
from texlate.pipeline.tex import capture_fix_overlay, parse_base, run_tex_pipeline
from texlate.pipeline.tex.compile import build_revision, replay_revision
from texlate.pipeline.tex.retranslate import RetranslateResult, retranslate_chunk

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.pipeline.config import BuildArtifacts


class _RetranslateMarkTranslator:
    def __init__(self, marker: str = "重译新版") -> None:
        self._mock = MockTranslator(zh=marker)

    async def translate(self, **kw: object) -> str:
        return await self._mock.translate(**kw)


class _ErrorTranslator:
    async def translate(self, **_kw: object) -> str:
        msg = "upstream 503"
        raise ChatError(msg)


def _initial_build(tmp_path: Path) -> tuple[Path, list[dict], dict[str, str], Path]:
    src = tmp_path / "src"
    src.mkdir()
    (src / "main.tex").write_text(MINI_TEX, encoding="utf-8")
    work = tmp_path / "work"
    cfg = RunConfig(
        work_dir=work,
        engine="hjfy-pdflatex",
        logfix_on=False,
        fixloop_on=False,
        engine_factory=RecordingEngine,
    )
    res = asyncio.run(run_tex_pipeline(src, cfg, translator=MockTranslator()))
    assert res.status == "clean"
    assert res.artifacts is not None
    parsed = parse_base(work / "base", "main.tex")
    dual = json.loads(res.artifacts.dual_json.read_text(encoding="utf-8"))
    translations: dict[str, str] = {}
    for row, dch in zip(parsed.chunk_rows, dual["chunks"], strict=True):
        row["status"] = "ok"
        row["translation"] = dch["zh"]
        translations[str(row["chunk_id"])] = str(dch["zh"])
    return work, parsed.chunk_rows, translations, res.artifacts.build_dir


def test_retranslate_publishes_rev2_and_replays_fix_overlay(tmp_path: Path) -> None:
    work, rows, translations, rev1_dir = _initial_build(tmp_path)
    # Seed a fix-overlay in rev-1 (an added .sty + preamble patch)
    zh1 = rev1_dir / "zh"
    main_before = (zh1 / "main.tex").read_bytes()
    main_after = main_before.decode("utf-8").replace(
        "\\begin{document}", "\\providecommand{\\replayed}{1}\n\\begin{document}", 1
    )
    (zh1 / "main.tex").write_text(main_after, encoding="utf-8")
    (zh1 / "replayed_fix.sty").write_text("% overlay sty\n", encoding="utf-8")
    capture_fix_overlay(
        {"main.tex": main_before},
        zh1,
        rev1_dir / "fix-overlay",
        engine="hjfy-pdflatex",
        engine_flags=["-shell-escape"],
    )

    published: list[tuple[int, str, Path]] = []
    cfg = RunConfig(
        work_dir=work,
        engine="hjfy-pdflatex",
        logfix_on=False,
        fixloop_on=False,
        engine_factory=RecordingEngine,
    )
    res = asyncio.run(
        retranslate_chunk(
            work_dir=work,
            base_dir=work / "base",
            main_rel="main.tex",
            target_seq=0,
            chunk_rows=rows,
            translations=translations,
            published_rev=1,
            engine_name="hjfy-pdflatex",
            translator=_RetranslateMarkTranslator("重译新版"),
            config=cfg,
            prior_build_dir=rev1_dir,
            prior_had_zh_pdf=True,
            callbacks=PipelineCallbacks(
                on_publish=lambda rev, eng, arts: published.append(
                    (rev, eng, arts.build_dir)
                )
            ),
        )
    )
    assert res.ok is True
    assert res.published is True
    assert res.rev == 2  # noqa: PLR2004 -- rev-1 -> rev-2
    assert res.artifacts is not None
    assert res.artifacts.build_dir.parent == work / "builds"
    assert res.artifacts.build_dir.name.startswith("rev-2-hjfy-pdflatex-")
    assert published == [(2, "hjfy-pdflatex", res.artifacts.build_dir)]
    # Overlay replayed onto rev-2 AND new chunk translation preserved
    zh2 = res.artifacts.build_dir / "zh"
    assert (zh2 / "replayed_fix.sty").is_file()
    zh2_main = (zh2 / "main.tex").read_text(encoding="utf-8")
    assert "\\providecommand{\\replayed}{1}" in zh2_main
    assert "重译新版" in zh2_main
    # Rev-1 artifacts untouched
    assert (rev1_dir / "zh.pdf").is_file()
    assert (rev1_dir / "dual.json").is_file()


def test_failed_retranslate_compile_preserves_prior_published_rev(
    tmp_path: Path,
) -> None:
    work, rows, translations, rev1_dir = _initial_build(tmp_path)
    rev1_pdf_bytes = (rev1_dir / "zh.pdf").read_bytes()
    rev1_dual_bytes = (rev1_dir / "dual.json").read_bytes()

    published: list[tuple[int, str]] = []
    cfg = RunConfig(
        work_dir=work,
        engine="hjfy-pdflatex",
        logfix_on=False,
        fixloop_on=False,
        engine_factory=failing_engine,
    )
    res = asyncio.run(
        retranslate_chunk(
            work_dir=work,
            base_dir=work / "base",
            main_rel="main.tex",
            target_seq=0,
            chunk_rows=rows,
            translations=translations,
            published_rev=1,
            engine_name="hjfy-pdflatex",
            translator=_RetranslateMarkTranslator("会炸的译文"),
            config=cfg,
            prior_build_dir=rev1_dir,
            prior_had_zh_pdf=True,
            callbacks=PipelineCallbacks(
                on_publish=lambda rev, eng, _arts: published.append((rev, eng))
            ),
        )
    )
    assert res.ok is False
    assert res.published is False
    assert res.error_code == "compile"
    # on_publish MUST NOT be called when rev-2 fails to produce zh.pdf!
    assert published == []
    # Rev-1 artifacts remain byte-for-byte intact
    assert (rev1_dir / "zh.pdf").read_bytes() == rev1_pdf_bytes
    assert (rev1_dir / "dual.json").read_bytes() == rev1_dual_bytes


def test_retranslate_transport_error_does_not_publish(tmp_path: Path) -> None:
    work, rows, translations, rev1_dir = _initial_build(tmp_path)
    published: list[int] = []
    cfg = RunConfig(
        work_dir=work,
        engine="hjfy-pdflatex",
        engine_factory=RecordingEngine,
    )
    res = asyncio.run(
        retranslate_chunk(
            work_dir=work,
            base_dir=work / "base",
            main_rel="main.tex",
            target_seq=0,
            chunk_rows=rows,
            translations=translations,
            published_rev=1,
            engine_name="hjfy-pdflatex",
            translator=_ErrorTranslator(),
            config=cfg,
            prior_build_dir=rev1_dir,
            callbacks=PipelineCallbacks(
                on_publish=lambda rev, _e, _a: published.append(rev)
            ),
        )
    )
    assert res.ok is False
    assert res.published is False
    assert res.error_code == "provider_error"
    assert published == []


def test_same_parent_candidates_are_isolated_and_stale_plan_rejected(
    tmp_path: Path,
) -> None:
    work, rows, translations, rev1_dir = _initial_build(tmp_path)
    legacy = work / "builds" / "rev-2-hjfy-pdflatex"
    legacy.mkdir()
    sentinel = legacy / "keep"
    sentinel.write_bytes(b"original")

    async def build(marker: str) -> RetranslateResult:
        return await retranslate_chunk(
            work_dir=work,
            base_dir=work / "base",
            main_rel="main.tex",
            target_seq=0,
            chunk_rows=rows,
            translations=translations,
            published_rev=1,
            engine_name="hjfy-pdflatex",
            translator=_RetranslateMarkTranslator(marker),
            config=RunConfig(work_dir=work, engine_factory=RecordingEngine),
            prior_build_dir=rev1_dir,
        )

    async def race() -> list[RetranslateResult]:
        return await asyncio.gather(build("第一稿"), build("第二稿"))

    left, right = asyncio.run(race())
    assert left.artifacts
    assert right.artifacts
    assert left.artifacts.build_dir != right.artifacts.build_dir
    for candidate, marker in ((left.artifacts, "第一稿"), (right.artifacts, "第二稿")):
        assert marker in candidate.files["dual_json"].read_text(encoding="utf-8")
        assert candidate.files["zh_pdf"].is_file()
    assert sentinel.read_bytes() == b"original"
    assert not list(legacy.parent.glob(".candidate-*"))
    rows[-1]["src_text"] = "stale"
    rejected = asyncio.run(build("第三稿"))
    assert rejected.error_code == "parse"
    assert not rejected.published


@pytest.mark.parametrize("operation", ["replay", "retranslate"])
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_publish_failure_removes_only_new_candidate(
    tmp_path: Path, operation: str, error: type[BaseException]
) -> None:
    work, rows, translations, prior = _initial_build(tmp_path)
    cfg = RunConfig(work_dir=work, engine_factory=RecordingEngine)
    before = set(prior.parent.iterdir())
    seen = []

    def reject(rev: int, engine: str, artifacts: BuildArtifacts) -> None:
        assert artifacts.build_dir.name.startswith(f"rev-{rev}-{engine}-")
        assert all(p.is_file() for p in artifacts.files.values())
        seen.append(artifacts.build_dir)
        raise error

    callbacks = PipelineCallbacks(on_publish=reject)
    if operation == "replay":
        task = replay_revision(
            base_dir=work / "base",
            prior_build_dir=prior,
            main_rel="main.tex",
            rev=2,
            config=cfg,
            callbacks=callbacks,
        )
    else:
        task = retranslate_chunk(
            work_dir=work,
            base_dir=work / "base",
            main_rel="main.tex",
            target_seq=0,
            chunk_rows=rows,
            translations=translations,
            published_rev=1,
            engine_name="hjfy-pdflatex",
            translator=_RetranslateMarkTranslator(),
            config=cfg,
            prior_build_dir=prior,
            callbacks=callbacks,
        )
    with pytest.raises(error):
        asyncio.run(task)
    assert len(seen) == 1
    assert set(prior.parent.iterdir()) == before
    assert (prior / "zh.pdf").is_file()


def test_offline_build_does_not_inherit_model_hook(tmp_path: Path) -> None:
    work, rows, translations, _ = _initial_build(tmp_path)
    base = work / "base"
    cfg = RunConfig(
        work_dir=work,
        engine="xelatex",
        engine_factory=failing_engine,
        compile_en=False,
        fixloop_on=True,
        llm_hook=Mock(),
    )
    with patch(
        "texlate.pipeline.tex.compile.run_fixloop",
        return_value=FixOutcome(verdict="fail"),
    ) as fixloop:
        result = asyncio.run(
            build_revision(
                work_dir=work,
                base_dir=base,
                rev=2,
                main_rel="main.tex",
                scans=parse_base(base, "main.tex").scans,
                chunk_rows=rows,
                translations=translations,
                config=cfg,
            )
        )
    fixloop.assert_called_once()
    assert fixloop.call_args.kwargs["llm_hook"] is None
    assert result.artifacts
    assert result.artifacts.md_zip
    assert result.artifacts.zh_pdf is None


def test_cancel_during_copy_cleans_up_after_writer_exits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work, _, _, prior = _initial_build(tmp_path)
    started = threading.Event()
    release = threading.Event()
    copied = threading.Event()

    def slow_copy(_src: Path, dest: Path) -> None:
        started.set()
        assert release.wait(5)
        dest.mkdir(parents=True)
        (dest / "main.tex").write_text(MINI_TEX, encoding="utf-8")
        copied.set()

    monkeypatch.setattr(
        "texlate.pipeline.tex.artifacts.copytree_asset_links", slow_copy
    )

    async def cancel_replay() -> None:
        task = asyncio.create_task(
            replay_revision(
                base_dir=work / "base",
                prior_build_dir=prior,
                main_rel="main.tex",
                rev=2,
                config=RunConfig(work_dir=work, engine_factory=RecordingEngine),
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1)
        finally:
            release.set()

    asyncio.run(cancel_replay())
    assert copied.is_set()
    assert list(prior.parent.iterdir()) == [prior]
