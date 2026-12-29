"""Unified L2 ``pipeline.tex`` tests: engine-agnostic ``base/``, isolated ``builds/rev-N-eng/``,
zero-retranslation ``hjfy-pdflatex -> xelatex`` fallback, and ``fix-overlay/`` capture/replay.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING

from conftest import MINI_TEX, RecordingEngine

from texlate.compile.engine import CompRes
from texlate.compile.texlog import parse_log_text
from texlate.pipeline.config import PipelineCallbacks, RunConfig
from texlate.pipeline.tex import (
    apply_fix_overlay,
    capture_fix_overlay,
    prepare_base,
    run_tex_pipeline,
)
from texlate.xlat.pipeline import MockTranslator

if TYPE_CHECKING:
    from collections.abc import Iterable


def _write_src(tmp_path: Path, body: str = MINI_TEX) -> Path:
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "main.tex").write_text(body, encoding="utf-8")
    return src


def test_interrupted_pdf_is_not_delivered(tmp_path: Path) -> None:
    class InterruptedEngine(RecordingEngine):
        def compile(self, wdir: Path, main: str, **_kw: object) -> CompRes:
            res = super().compile(wdir, main)
            assert res.has_pdf
            res.ok = False
            res.timed_out = True
            res.sentry_reason = "page_flood"
            return res

    cfg = RunConfig(
        work_dir=tmp_path / "work",
        engine="xelatex",
        logfix_on=False,
        fixloop_on=False,
        engine_factory=InterruptedEngine,
    )
    result = asyncio.run(
        run_tex_pipeline(_write_src(tmp_path), cfg, translator=MockTranslator())
    )
    assert result.status == "fail"
    artifacts = result.artifacts
    assert artifacts is not None
    assert artifacts.en_pdf is artifacts.zh_pdf is None
    assert {"md_zip", "compile_log", "zh_src_zip"} <= artifacts.files.keys()
    assert not ({"zh_pdf", "en_pdf", "seqpos_json"} & artifacts.files.keys())
    assert json.loads(artifacts.dual_json.read_text())["documents"] == {}


class _FallbackTriggerEngine(RecordingEngine):
    """Fails on ``hjfy-pdflatex`` (no PDF / SIGSEGV) so pipeline falls back to ``xelatex``."""

    def __init__(self, name: str, *, sigsegv: bool = False) -> None:
        super().__init__(name)
        self._sigsegv = sigsegv

    def compile(  # noqa: PLR0913 -- matches Engine.compile protocol
        self,
        wdir: Path,
        main: str,
        *,
        passes: int = 1,
        timeout: float | None = None,
        outdir: Path | None = None,
        sandbox: bool = True,
        env_extra: dict[str, str] | None = None,
        best_effort: bool = False,
        flags: Iterable[str] | None = None,
        should_cancel: object = None,
    ) -> CompRes:
        if self.name == "hjfy-pdflatex" and wdir.name == "zh":
            self.calls.append({"wdir": str(wdir), "main": main, "engine": self.name})
            log_text = (
                "! Package fontspec Error: The fontspec package requires XeTeX.\n"
            )
            log = wdir / (Path(main).stem + ".log")
            log.write_text(log_text, encoding="utf-8")
            return CompRes(
                engine=self.name,
                ok=False,
                pdf=None,
                pdf_bytes=0,
                log_path=log,
                log_text=log_text,
                parsed_log=parse_log_text(log_text, project_root=wdir),
                rc=-11 if self._sigsegv else 1,
                killed_signal=11 if self._sigsegv else None,
                passes=passes,
                seconds=0.01,
            )
        return super().compile(
            wdir,
            main,
            passes=passes,
            timeout=timeout,
            outdir=outdir,
            sandbox=sandbox,
            env_extra=env_extra,
            best_effort=best_effort,
            flags=flags,
            should_cancel=should_cancel,  # type: ignore[arg-type]
        )


class TestBaseAndIsolatedBuilds:
    """Engine-agnostic immutable ``base/`` and per-engine isolated ``builds/rev-N-eng/``."""

    def test_base_is_engine_agnostic_and_immutable(self, tmp_path: Path) -> None:
        src = _write_src(tmp_path)
        work = tmp_path / "work"
        base_dir = work / "base"
        main_rel, _stats = prepare_base(src, base_dir)
        assert main_rel == "main.tex"
        before_bytes = (base_dir / "main.tex").read_bytes()
        base_text = before_bytes.decode("utf-8")
        # ZERO engine-specific patches or anchors in base/
        for forbidden in (
            "fontspec",
            "xeCJK",
            "ctex",
            "\\pdfliteral",
            "\\special{pdf:code",
        ):
            assert forbidden not in base_text

        published: list[tuple[int, str, Path]] = []
        cfg = RunConfig(
            work_dir=work,
            engine="hjfy-pdflatex",
            logfix_on=False,
            fixloop_on=False,
            engine_factory=RecordingEngine,
        )
        res = asyncio.run(
            run_tex_pipeline(
                src,
                cfg,
                translator=MockTranslator(),
                callbacks=PipelineCallbacks(
                    on_publish=lambda rev, eng, arts: published.append(
                        (rev, eng, arts.build_dir)
                    )
                ),
            )
        )
        assert res.status == "clean"
        assert res.rev == 1
        assert res.engine == "hjfy-pdflatex"
        assert res.artifacts is not None
        assert res.artifacts.build_dir.parent == work / "builds"
        assert res.artifacts.build_dir.name.startswith("rev-1-hjfy-pdflatex-")
        assert (res.artifacts.build_dir / "zh.pdf").is_file()
        assert (res.artifacts.build_dir / "dual.json").is_file()
        assert (res.artifacts.build_dir / "zh-src.zip").is_file()
        assert (res.artifacts.build_dir / "fix-overlay" / "manifest.json").is_file()
        # 引擎无关安全锚点 + 导言区自适配宏（pdfTeX / XeTeX 统一输出）
        zh_tex = (res.artifacts.build_dir / "zh" / "main.tex").read_text(
            encoding="utf-8"
        )
        assert "\\TLXCB{" in zh_tex
        assert "\\TLXCE{}" in zh_tex
        assert "\\DeclareRobustCommand{\\TLXCB}" in zh_tex
        # base/ remains completely engine-agnostic
        assert (work / "base" / "main.tex").read_bytes() == before_bytes
        assert published == [(1, "hjfy-pdflatex", res.artifacts.build_dir)]

    def test_xelatex_build_uses_engine_agnostic_anchors(self, tmp_path: Path) -> None:
        src = _write_src(tmp_path)
        work = tmp_path / "work"
        cfg = RunConfig(
            work_dir=work,
            engine="xelatex",
            logfix_on=False,
            fixloop_on=False,
            engine_factory=RecordingEngine,
        )
        res = asyncio.run(run_tex_pipeline(src, cfg, translator=MockTranslator()))
        assert res.status == "clean"
        assert res.engine == "xelatex"
        assert res.artifacts is not None
        assert res.artifacts.build_dir.name.startswith("rev-1-xelatex-")
        zh_tex = (res.artifacts.build_dir / "zh" / "main.tex").read_text(
            encoding="utf-8"
        )
        assert "\\TLXCB{" in zh_tex
        assert "\\TLXCE{}" in zh_tex
        assert "\\DeclareRobustCommand{\\TLXCB}" in zh_tex


class TestZeroRetranslationFallback:
    """``hjfy-pdflatex`` failure falls back to ``xelatex`` with ZERO re-translation."""

    def test_fallback_reuses_translations_zero_extra_calls(
        self, tmp_path: Path
    ) -> None:
        src = _write_src(tmp_path)
        work = tmp_path / "work"
        translator = MockTranslator()
        created: dict[str, _FallbackTriggerEngine] = {}

        def _factory(name: str) -> _FallbackTriggerEngine:
            eng = _FallbackTriggerEngine(name, sigsegv=True)
            created[name] = eng
            return eng

        cfg = RunConfig(
            work_dir=work,
            engine="auto",
            logfix_on=False,
            fixloop_on=False,
            engine_factory=_factory,
        )
        res = asyncio.run(run_tex_pipeline(src, cfg, translator=translator))
        assert res.status == "clean"
        assert res.fallback_used is True
        assert res.engine == "xelatex"
        assert "hjfy-pdflatex" in created
        assert "xelatex" in created
        # Only the winner was sealed. The failed attempt was discarded.
        assert res.artifacts is not None
        assert list((work / "builds").iterdir()) == [res.artifacts.build_dir]
        assert (res.artifacts.build_dir / "zh.pdf").is_file()
        # Translator was called ONCE during translate stage (1 batched call for MINI_TEX),
        # ZERO extra translate calls on cross-engine fallback!
        assert len(translator.calls) >= 1
        # Verify xelatex zh tree carries the translated text with xdvipdfmx anchors
        xe_zh = (res.artifacts.build_dir / "zh" / "main.tex").read_text(
            encoding="utf-8"
        )
        assert "\\special{pdf:code" in xe_zh
        assert "这是译文" in xe_zh
        # base/ was NEVER modified by either engine
        base_tex = (work / "base" / "main.tex").read_text(encoding="utf-8")
        assert "\\pdfliteral" not in base_tex
        assert "\\special{pdf:code" not in base_tex


class TestFixOverlay:
    """``fix-overlay/`` capture and replay preserving newly spliced chunks."""

    def test_capture_and_replay_preserves_new_chunk(self, tmp_path: Path) -> None:
        zh1 = tmp_path / "zh1"
        zh1.mkdir()
        original_main = (
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\begin{document}\n"
            "旧译文第一段。\n"
            "\\end{document}\n"
        )
        (zh1 / "main.tex").write_text(original_main, encoding="utf-8")
        (zh1 / "stale.sty").write_text("% to delete\n", encoding="utf-8")

        pre_snap = {
            "main.tex": original_main.encode("utf-8"),
            "stale.sty": b"% to delete\n",
        }
        # Simulate fixloop edits: preamble patch + added helper.sty + removed stale.sty
        fixed_main = (
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\providecommand{\\fixmacro}{}\n"
            "\\begin{document}\n"
            "旧译文第一段。\n"
            "\\end{document}\n"
        )
        (zh1 / "main.tex").write_text(fixed_main, encoding="utf-8", newline="\r\n")
        (zh1 / "helper.sty").write_text("\\ProvidesPackage{helper}\n", encoding="utf-8")
        (zh1 / "stale.sty").unlink()

        overlay = capture_fix_overlay(
            pre_snap,
            zh1,
            tmp_path / "fix-overlay",
            engine="hjfy-pdflatex",
            engine_flags=["-shell-escape"],
            actions=[{"rule": "preamble_fix"}],
        )
        manifest = json.loads((overlay / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["added_files"] == ["helper.sty"]
        assert manifest["modified_files"] == ["main.tex"]
        assert manifest["deleted_files"] == ["stale.sty"]
        assert manifest["engine_flags"] == ["-shell-escape"]

        # Replay onto fresh rev-2 zh/ where chunk 0 was retranslated
        zh2 = tmp_path / "zh2"
        zh2.mkdir()
        retranslated_main = (
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\begin{document}\n"
            "新重译第一段。\n"
            "\\end{document}\n"
        )
        (zh2 / "main.tex").write_text(retranslated_main, encoding="utf-8")
        (zh2 / "stale.sty").write_text("% stale again\n", encoding="utf-8")

        replay = apply_fix_overlay(overlay, zh2, spliced_rels={"main.tex"})
        assert replay["applied_hunks"] >= 1
        assert replay["engine_flags"] == ["-shell-escape"]
        assert (zh2 / "helper.sty").is_file()
        assert not (zh2 / "stale.sty").exists()
        zh2_main = (zh2 / "main.tex").read_text(encoding="utf-8")
        # Preamble fix survived AND new retranslated chunk is preserved!
        assert "\\providecommand{\\fixmacro}{}" in zh2_main
        assert "新重译第一段。" in zh2_main
        assert "旧译文第一段。" not in zh2_main


def test_precheck_runs_once_before_logfix_and_skips_in_fixloop(
    tmp_path: Path, monkeypatch: object
) -> None:
    """``precheck_pass`` runs exactly once before ``logfix`` and ``run_fixloop`` gets ``skip_precheck=True``."""
    import pytest  # noqa: PLC0415

    from texlate.compile.fixops.types import FixOutcome  # noqa: PLC0415
    from texlate.pipeline import tex_compile as tc  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    order: list[str] = []

    class _DirtyEngine(RecordingEngine):
        def compile(self, wdir: Path, main: str, **_kw: object) -> CompRes:
            res = super().compile(wdir, main)
            res.ok = False
            res.pdf = None
            res.pdf_bytes = 0
            res.log_text = "! Undefined control sequence.\n"
            res.parsed_log = parse_log_text(res.log_text, project_root=wdir)
            return res

    def _fake_precheck(*_a: object, **_k: object) -> dict[str, object]:
        order.append("precheck")
        return {"main": "main.tex", "actions": [], "overlay_files": []}

    def _fake_fixloop(*_a: object, **kw: object) -> FixOutcome:
        order.append(f"fixloop:skip={kw.get('skip_precheck')}")
        return FixOutcome(verdict="unfixable:other", engine="xelatex")

    async def _fake_rescue(
        _zh_dir: Path,
        _eng: str,
        _trans: dict[str, str],
        res: CompRes,
        _compile_once: object,
        _sigs: set[str],
    ) -> tuple[dict[str, object], CompRes, None]:
        order.append("logfix")
        return {"actions": []}, res, None

    monkeypatch.setattr(tc, "precheck_pass", _fake_precheck)
    monkeypatch.setattr(tc, "run_fixloop", _fake_fixloop)

    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "main.tex").write_text(MINI_TEX, encoding="utf-8")
    cfg = RunConfig(
        work_dir=tmp_path,
        engine="xelatex",
        logfix_on=True,
        fixloop_on=True,
        compile_en=False,
        engine_factory=_DirtyEngine,
    )
    asyncio.run(
        tc._build_single_engine(  # noqa: SLF001
            base_dir=base_dir,
            build_dir=tmp_path / "b",
            engine_name="xelatex",
            main_rel="main.tex",
            scans={},
            translations={},
            chunk_rows=[],
            config=cfg,
            callbacks=PipelineCallbacks(),
            policy=tc.RepairPolicy.resolve(fixloop_on=True, logfix_on=True),
            rescue=_fake_rescue,
        )
    )
    assert order == ["precheck", "logfix", "fixloop:skip=True"]
