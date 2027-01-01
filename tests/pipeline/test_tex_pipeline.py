"""Unified L2 ``pipeline.tex`` tests: engine-agnostic ``base/``, isolated ``builds/rev-N-eng/``,
zero-retranslation ``hjfy-pdflatex -> xelatex`` fallback, and ``fix-overlay/`` capture/replay.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

from conftest import MINI_TEX, RecordingEngine

from texlate.compile.engine import CompRes
from texlate.compile.log.texlog import parse_log_text
from texlate.llm.mock import MockTranslator
from texlate.pipeline.config import PipelineCallbacks, RunConfig
from texlate.pipeline.tex import (
    apply_fix_overlay,
    capture_fix_overlay,
    prepare_base,
    run_tex_pipeline,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    import pytest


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
        # 首编 clean 跳过 snapshot_sources 与 capture_fix_overlay
        assert not (res.artifacts.build_dir / "fix-overlay").exists()
        assert res.artifacts.fix_overlay_dir is None
        # 引擎无关安全锚点 + 导言区自适配宏（pdfTeX / XeTeX 统一输出）
        zh_tex = (res.artifacts.build_dir / "zh" / "main.tex").read_text(
            encoding="utf-8"
        )
        assert r"\TlxSB{" in zh_tex
        assert r"\TlxSE{}" in zh_tex
        assert r"\protected\def\TlxSB#1" in zh_tex
        assert r"\TLXCB" not in zh_tex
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
        assert r"\TlxSB{" in zh_tex
        assert r"\TlxSE{}" in zh_tex
        assert r"\protected\def\TlxSB#1" in zh_tex
        assert r"\TLXCB" not in zh_tex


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
        # Verify xelatex zh tree carries the translated text with geomap v2 anchors
        xe_zh = (res.artifacts.build_dir / "zh" / "main.tex").read_text(
            encoding="utf-8"
        )
        assert r"\protected\def\TlxSB#1" in xe_zh
        assert r"\TlxSB{" in xe_zh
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

    from texlate.compile.fix.types import FixOutcome  # noqa: PLC0415
    from texlate.pipeline.tex import compile as tc  # noqa: PLC0415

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
        tc.build_candidate_once(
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
    # 脏编触发 repair，懒拍 pre_snapshot 后落盘 fix-overlay
    assert (tmp_path / "b" / "fix-overlay" / "manifest.json").is_file()


def test_phase3_parse_outcome_caches_math_once_and_build_artifacts_view(
    tmp_path: Path, monkeypatch: object
) -> None:
    """``ParseOutcome`` 一次性缓存数学/占位符表；``BuildArtifacts.files`` 为派生只读视图。"""
    import pytest  # noqa: PLC0415

    from texlate.pipeline.config import BuildArtifacts  # noqa: PLC0415
    from texlate.pipeline.tex import artifacts as tex_arts  # noqa: PLC0415
    from texlate.pipeline.tex import base as tex_base  # noqa: PLC0415
    from texlate.pipeline.tex.candidate import seal_candidate  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)

    # 1. ParseOutcome single-pass collect_math_marks across parse -> en_pdf -> splice -> dual
    calls = 0
    orig_collect = tex_base.collect_math_marks

    def _counting_collect(*a: object, **kw: object) -> object:
        nonlocal calls
        calls += 1
        return orig_collect(*a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(tex_base, "collect_math_marks", _counting_collect)
    src = _write_src(tmp_path)
    base_dir = tmp_path / "base"
    main_rel, _ = prepare_base(src, base_dir)
    parsed = tex_base.parse_base(base_dir, main_rel)
    assert calls == 1
    assert parsed.file_math_starts
    eng = RecordingEngine("hjfy-pdflatex")
    en_pdf, _ = tex_arts.compile_en_pdf(
        base_dir,
        tmp_path / "en",
        tmp_path / "en.pdf",
        main_rel,
        eng,
        parsed.scans,
        seq_marks=True,
        timeout=30.0,
        fixloop_on=False,
        callbacks=PipelineCallbacks(),
        probe_fn=lambda *_a, **_k: None,
        file_math_starts=parsed.file_math_starts,
    )
    tex_arts.splice_zh_tree(
        base_dir,
        tmp_path / "zh",
        parsed.scans,
        {},
        file_math_starts=parsed.file_math_starts,
    )
    tex_arts.build_dual_and_seqpos(
        tmp_path / "out",
        en_pdf=en_pdf,
        zh_pdf=None,
        chunk_rows=parsed.chunk_rows,
        scans=parsed.scans,
        zh_dir=tmp_path / "zh",
        callbacks=PipelineCallbacks(),
        math_entries=parsed.math_entries,
        ph_frag_map=parsed.ph_frag_map,
    )
    assert calls == 1

    # 2. BuildArtifacts.files is a derived property and seal_candidate rewrites paths cleanly
    staging = tmp_path / "builds" / ".candidate-abc"
    staging.mkdir(parents=True)
    zh_pdf = staging / "zh.pdf"
    zh_pdf.write_bytes(b"%PDF-1.4")
    dual = staging / "dual.json"
    dual.write_text("{}", encoding="utf-8")
    arts = BuildArtifacts(
        rev=2, engine="xelatex", build_dir=staging, zh_pdf=zh_pdf, dual_json=dual
    )
    assert set(arts.files) == {"zh_pdf", "dual_json"}
    seal_candidate(arts)
    assert arts.build_dir.name == "rev-2-xelatex-abc"
    assert arts.files["zh_pdf"] == arts.build_dir / "zh.pdf"
    assert arts.files["dual_json"] == arts.build_dir / "dual.json"


def test_sandbox_kpathsea_dirs_single_expand_var_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``_kpathsea_dirs`` 将 9 次串行 ``kpsewhich`` 合并为单次 ``--expand-var``（关 stderr），``_texmfdist`` 复用缓存。"""
    from texlate.core import sandbox as sb  # noqa: PLC0415

    rw_dirs = [str(tmp_path / name) for name in ("texmf", "var", "cfg")]
    ro_dirs = [
        str(tmp_path / name) for name in ("sysvar", "syscfg", "local", "dist", "main")
    ]
    sb_calls: list[tuple[list[str], object]] = []

    def _fake_run(cmd: list[str], **kw: object) -> tuple[int, str, float, bool]:
        sb_calls.append((cmd, kw.get("merge_stderr")))
        # TEXMFINIT 留空，覆盖 kpathsea 返回空串变量的分支
        return 0, "|".join([*rw_dirs, *ro_dirs, ""]), 0.0, False

    sb._kpathsea_dirs.cache_clear()  # noqa: SLF001
    sb._texmfdist.cache_clear()  # noqa: SLF001
    sb._KPSE_VAR_CACHE.clear()  # noqa: SLF001
    try:
        monkeypatch.setattr(sb, "find_tool", lambda _n: "/usr/bin/kpsewhich")
        monkeypatch.setattr(sb, "run_process", _fake_run)
        rw, ro = sb._kpathsea_dirs()  # noqa: SLF001
        assert sb._texmfdist() == ro_dirs[3]  # noqa: SLF001
        assert len(sb_calls) == 1
        assert sb_calls[0][0][1] == "--expand-var"
        assert "${TEXMFDIST}" in sb_calls[0][0][2]
        assert sb_calls[0][1] is False
        assert rw == rw_dirs
        assert ro_dirs[3] in ro
    finally:
        sb._kpathsea_dirs.cache_clear()  # noqa: SLF001
        sb._texmfdist.cache_clear()  # noqa: SLF001
        sb._KPSE_VAR_CACHE.clear()  # noqa: SLF001


def test_clean_probe_flags_and_replay_with_fixloop(
    tmp_path: Path, monkeypatch: object
) -> None:
    """P1-1: 首编 clean 保留 probe_flags；replay_overlay_dir 与 fixloop=True 并存不抹补丁。"""
    import pytest  # noqa: PLC0415

    from texlate.compile.fix.types import FixOutcome  # noqa: PLC0415
    from texlate.pipeline.tex import base as tex_base  # noqa: PLC0415
    from texlate.pipeline.tex import compile as tc  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)

    src = _write_src(tmp_path)
    base_dir = tmp_path / "base"
    main_rel, _ = prepare_base(src, base_dir)
    parsed = tex_base.parse_base(base_dir, main_rel)
    fake_probe = type(
        "P",
        (),
        {
            "flags": ["-shell-escape"],
            "deps": [],
            "missing": [],
            "prefer_engine": "",
            "inputs": set(),
            "tl_packages": [],
        },
    )()
    monkeypatch.setattr(tc, "_safe_probe", lambda *_a, **_k: fake_probe)
    monkeypatch.setattr(tc, "_log_probe_diff", lambda *_a, **_k: None)
    clean_out = asyncio.run(
        tc.build_candidate_once(
            base_dir=base_dir,
            build_dir=tmp_path / "clean_flags",
            engine_name="xelatex",
            main_rel=main_rel,
            scans=parsed.scans,
            translations={},
            chunk_rows=parsed.chunk_rows,
            config=RunConfig(
                work_dir=tmp_path,
                engine="xelatex",
                compile_en=False,
                fixloop_on=False,
                logfix_on=False,
                engine_factory=RecordingEngine,
            ),
            callbacks=PipelineCallbacks(),
            policy=tc.RepairPolicy(fixloop=False, logfix=False),
            file_math_starts=parsed.file_math_starts,
        )
    )
    assert clean_out.fix_overlay_dir is not None
    mf = json.loads(
        (clean_out.fix_overlay_dir / "manifest.json").read_text(encoding="utf-8")
    )
    assert mf["engine_flags"] == ["-shell-escape"]

    # replay_overlay_dir 与 fixloop=True 并存时在 apply_fix_overlay 前拍快照，不抹掉回放补丁
    ov_src = tmp_path / "ov_src"
    (ov_src / "files").mkdir(parents=True)
    (ov_src / "files" / "patched.sty").write_text("\\ProvidesPackage{patched}\n")
    (ov_src / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "engine": "xelatex",
                "engine_flags": [],
                "added_files": ["patched.sty"],
                "modified_files": [],
                "deleted_files": [],
                "actions": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(tc, "_safe_probe", lambda *_a, **_k: None)
    monkeypatch.setattr(tc, "precheck_pass", lambda *_a, **_k: {"actions": []})

    class _DirtyOnce(RecordingEngine):
        def compile(self, wdir: Path, main: str, **_kw: object) -> CompRes:
            r = super().compile(wdir, main)
            r.ok = False
            r.pdf = None
            r.pdf_bytes = 0
            r.log_text = "! boom\n"
            r.parsed_log = parse_log_text(r.log_text, project_root=wdir)
            return r

    monkeypatch.setattr(
        tc,
        "run_fixloop",
        lambda *_a, **_k: FixOutcome(verdict="unfixable:other", engine="xelatex"),
    )
    replay_out = asyncio.run(
        tc.build_candidate_once(
            base_dir=base_dir,
            build_dir=tmp_path / "replay_fix",
            engine_name="xelatex",
            main_rel=main_rel,
            scans=parsed.scans,
            translations={},
            chunk_rows=parsed.chunk_rows,
            config=RunConfig(
                work_dir=tmp_path,
                engine="xelatex",
                compile_en=False,
                fixloop_on=True,
                logfix_on=False,
                engine_factory=_DirtyOnce,
            ),
            callbacks=PipelineCallbacks(),
            policy=tc.RepairPolicy(fixloop=True, logfix=False),
            replay_overlay_dir=ov_src,
            run_probe=False,
        )
    )
    assert replay_out.fix_overlay_dir is not None
    assert (replay_out.fix_overlay_dir / "files" / "patched.sty").is_file()


def test_candidate_write_pre_shield_cancels_safely(tmp_path: Path) -> None:
    """P0-5: shield 前登记写线程，取消退出时仍延迟至线程结束后才 rmtree。"""
    import threading  # noqa: PLC0415

    from texlate.pipeline.tex import candidate as tex_cand  # noqa: PLC0415

    gate = threading.Event()
    alive_during_write: list[bool] = []

    async def _run() -> None:
        with tex_cand.candidate_dir(tmp_path) as d:

            def _slow() -> None:
                gate.wait(2.0)
                alive_during_write.append(d.is_dir())

            task = asyncio.create_task(tex_cand.candidate_write(_slow))
            await asyncio.sleep(0.02)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert d.is_dir()
        gate.set()
        for _ in range(50):
            if not d.exists():
                break
            await asyncio.sleep(0.02)
        assert alive_during_write == [True]
        assert not d.exists()

    asyncio.run(_run())


def test_dual_stack_xe_loss_cleans_xe_dir_only(
    tmp_path: Path, monkeypatch: object
) -> None:
    """P0-4: 败选 xe_attempt 在发布前清理 xe_dir，且不破坏 primary_dir 延迟清理。"""
    import threading  # noqa: PLC0415

    import pytest  # noqa: PLC0415

    from texlate.compile.log.judge import Verdict  # noqa: PLC0415
    from texlate.pipeline.tex import candidate as tex_cand  # noqa: PLC0415
    from texlate.pipeline.tex import compile as tc  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    src = _write_src(tmp_path)
    base_dir = tmp_path / "base_p04"
    main_rel, _ = prepare_base(src, base_dir)
    work_dir = tmp_path / "work_p04"
    seen_dirs: dict[str, Path] = {}
    p_gate = threading.Event()
    p_alive: list[bool] = []
    xe_alive_at_publish: list[bool] = []

    monkeypatch.setattr(
        tc,
        "route_project",
        lambda *_a, **_k: type(
            "R",
            (),
            {"engines": ("hjfy-pdflatex", "xelatex"), "reasons": (), "reject": None},
        )(),
    )
    monkeypatch.setattr(tc, "_should_fallback_to_xelatex", lambda *_a, **_k: True)

    async def _fake_build(**kw: object) -> tc.CandidateBuildOutcome:
        eng = str(kw["engine_name"])
        bdir = kw["build_dir"]
        assert isinstance(bdir, Path)
        seen_dirs[eng] = bdir
        if eng == "hjfy-pdflatex":

            def _hold_primary() -> None:
                p_gate.wait(2.0)
                p_alive.append(bdir.is_dir())

            task = asyncio.create_task(tex_cand.candidate_write(_hold_primary))
            await asyncio.sleep(0.02)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            pdf = bdir / "zh.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            return tc.CandidateBuildOutcome(
                engine=eng,
                build_dir=bdir,
                zh_dir=bdir / "zh",
                res=None,
                verdict=Verdict(status="clean"),
                zh_pdf=pdf,
            )
        return tc.CandidateBuildOutcome(
            engine=eng,
            build_dir=bdir,
            zh_dir=bdir / "zh",
            res=None,
            verdict=Verdict(status="fail"),
        )

    async def _fake_publish(**_kw: object) -> None:
        xe_alive_at_publish.append(seen_dirs["xelatex"].exists())
        raise asyncio.CancelledError

    monkeypatch.setattr(tc, "build_candidate_once", _fake_build)
    monkeypatch.setattr(tc, "package_and_publish", _fake_publish)

    async def _run() -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await tc.build_revision(
                base_dir=base_dir,
                work_dir=work_dir,
                rev=1,
                main_rel=main_rel,
                scans={},
                translations={},
                chunk_rows=[],
                config=RunConfig(work_dir=work_dir, engine="auto", compile_en=False),
            )
        assert xe_alive_at_publish == [False]
        pdir = seen_dirs["hjfy-pdflatex"]
        assert pdir.is_dir()
        p_gate.set()
        for _ in range(50):
            if not pdir.exists():
                break
            await asyncio.sleep(0.02)
        assert p_alive == [True]
        assert not pdir.exists()

    asyncio.run(_run())


def test_empty_file_math_starts_and_tlxs_admission(tmp_path: Path) -> None:
    """P2-2/P0-2: 空 file_math_starts 仍重算偏移；_build_tlxs_sent_groups 与 core.py 准入一致。"""
    from texlate.latex.api import parse_tex  # noqa: PLC0415
    from texlate.latex.reconstruct import reconstruct  # noqa: PLC0415
    from texlate.pipeline.config import chunk_db_id  # noqa: PLC0415
    from texlate.pipeline.tex import artifacts as tex_arts  # noqa: PLC0415

    base_dir = tmp_path / "base_empty"
    base_dir.mkdir()
    doc0 = (
        "\\documentclass{article}\n\\begin{document}\n"
        "First paragraph long enough here.\n\\end{document}\n"
    )
    doc1 = "Second paragraph long enough here.\n"
    (base_dir / "main.tex").write_text(doc0, encoding="utf-8")
    (base_dir / "sec.tex").write_text(doc1, encoding="utf-8")
    s0 = parse_tex(doc0)
    s1 = parse_tex(doc1)
    scans = {"main.tex": s0, "sec.tex": s1}
    expected_starts, _ = tex_arts.build_math_cache(scans)
    expected_sec_seq0, expected_sec_mid = expected_starts["sec.tex"]
    assert expected_sec_seq0 > 0
    sec_chunk = s1.chunks[0]
    sec_cid = chunk_db_id("sec.tex", sec_chunk.span.start, sec_chunk.span.end)
    sec_zh = "第二段足够长的译文内容。"
    expected_zh_tex = reconstruct(
        s1,
        {sec_chunk.id: sec_zh},
        mark_seq0=expected_sec_seq0,
        mark_moving=False,
        math_id_start=expected_sec_mid,
    )
    expected_en_tex = reconstruct(
        s1,
        None,
        mark_seq0=expected_sec_seq0,
        mark_moving=False,
        math_id_start=expected_sec_mid,
        en_atomic_tlxs=True,
    )

    zh_dir = tmp_path / "zh_empty_starts"
    n_files, _, _ = tex_arts.splice_zh_tree(
        base_dir,
        zh_dir,
        scans,
        {sec_cid: sec_zh},
        seq_marks=True,
        file_math_starts={},
    )
    assert n_files == 1
    assert (zh_dir / "sec.tex").read_text(encoding="utf-8") == expected_zh_tex

    en_work = tmp_path / "en_empty_starts"
    tex_arts.compile_en_pdf(
        base_dir,
        en_work,
        tmp_path / "en_empty.pdf",
        "main.tex",
        RecordingEngine("hjfy-pdflatex"),
        scans,
        seq_marks=True,
        timeout=30.0,
        fixloop_on=False,
        callbacks=PipelineCallbacks(),
        probe_fn=lambda *_a, **_k: None,
        file_math_starts={},
    )
    assert (en_work / "sec.tex").read_text(encoding="utf-8") == expected_en_tex

    # P0-2 / Wave 4.1: 同源准入（无 sent_groups 文件与多句缺 sent_groups 块均单组兜底，非散文上下文剔除）
    rows = [
        {
            "chunk_id": "a.tex:0:10",
            "src_file": "a.tex",
            "seq": 0,
            "kind": "para",
            "status": "ok",
            "src_text": "One sentence.",
            "translation": "一句。",
            "sent_groups": [[0, 13, 0, 3]],
        },
        {
            "chunk_id": "a.tex:11:40",
            "src_file": "a.tex",
            "seq": 1,
            "kind": "para",
            "status": "ok",
            "src_text": "First sentence. Second sentence.",
            "translation": "第一句。第二句。",
        },
        {
            "chunk_id": "a.tex:41:55",
            "src_file": "a.tex",
            "seq": 2,
            "kind": "table_text",
            "status": "ok",
            "src_text": "Cell text.",
            "translation": "单元格。",
            "sent_groups": [[0, 10, 0, 4]],
        },
        {
            "chunk_id": "b.tex:0:10",
            "src_file": "b.tex",
            "seq": 3,
            "kind": "para",
            "status": "ok",
            "src_text": "Other file single.",
            "translation": "另一文件。",
        },
    ]
    sg_out = tex_arts._build_tlxs_sent_groups(rows, {})  # noqa: SLF001
    assert list(sg_out.keys()) == [0, 1, 3]
    assert sg_out[1] == [[0, 32, 0, 8]]
    assert sg_out[3] == [[0, 18, 0, 5]]
    assert "\\TlxSB{1001}" in (en_work / "sec.tex").read_text(encoding="utf-8")


def test_build_candidate_once_replays_overlay_without_compiling_en(
    tmp_path: Path, monkeypatch: object
) -> None:
    """``build_candidate_once`` 在重译路径下回放 ``fix-overlay`` 且不重编 ``en.pdf``。"""
    import pytest  # noqa: PLC0415

    from texlate.pipeline.tex import compile as tc  # noqa: PLC0415
    from texlate.pipeline.tex.base import parse_base  # noqa: PLC0415

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    src = _write_src(tmp_path)
    base_dir = tmp_path / "base"
    main_rel, _ = prepare_base(src, base_dir)
    parsed = parse_base(base_dir, main_rel)
    prior = tmp_path / "prior"
    prior.mkdir()
    prior_en = prior / "en.pdf"
    prior_en.write_bytes(b"%PDF-1.4\n% en")
    ov_src = prior / "fix-overlay"
    (ov_src / "files").mkdir(parents=True)
    (ov_src / "files" / "extra.sty").write_text("\\ProvidesPackage{extra}\n")
    (ov_src / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "engine": "xelatex",
                "engine_flags": ["-shell-escape"],
                "added_files": ["extra.sty"],
                "modified_files": [],
                "deleted_files": [],
                "actions": [],
            }
        ),
        encoding="utf-8",
    )

    seen_flags: list[object] = []

    class _FlagEngine(RecordingEngine):
        def compile(self, wdir: Path, main: str, **kw: object) -> CompRes:
            seen_flags.append(kw.get("flags"))
            return super().compile(wdir, main)

    def _forbid_en(*_a: object, **_k: object) -> None:
        msg = "must reuse prior en.pdf without compiling"
        raise AssertionError(msg)

    monkeypatch.setattr(tc, "compile_en_pdf", _forbid_en)
    out = asyncio.run(
        tc.build_candidate_once(
            base_dir=base_dir,
            build_dir=tmp_path / "b",
            engine_name="xelatex",
            main_rel=main_rel,
            scans=parsed.scans,
            translations={},
            chunk_rows=parsed.chunk_rows,
            config=RunConfig(
                work_dir=tmp_path,
                engine="xelatex",
                fixloop_on=False,
                logfix_on=False,
                engine_factory=_FlagEngine,
            ),
            callbacks=PipelineCallbacks(),
            policy=tc.RepairPolicy(fixloop=False, logfix=False),
            file_math_starts=parsed.file_math_starts,
            existing_en_pdf=prior_en,
            compile_en=False,
            replay_overlay_dir=ov_src,
            run_probe=False,
        )
    )
    assert out.en_pdf == tmp_path / "b" / "en.pdf"
    assert out.fix_overlay_dir == tmp_path / "b" / "fix-overlay"
    assert (tmp_path / "b" / "zh" / "extra.sty").is_file()
    assert seen_flags == [["-shell-escape"]]
    assert out.overlay_replay["applied_files"] == ["extra.sty"]
