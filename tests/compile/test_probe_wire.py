"""``target_probe`` wired into L2 ``pipeline.tex``: log summaries, flags, deps_diff, fail-open."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from conftest import FakeEngine

from texlate.compile.engine.ctan import TlpdbIndex
from texlate.pipeline import tex_base as pipe_tex_base
from texlate.pipeline.config import PipelineCallbacks, RunConfig
from texlate.pipeline.tex import compile_and_align_revision

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    import pytest

    from texlate.compile.engine import CompRes

_TEX_MINTED = (
    "\\documentclass{article}\n"
    "\\usepackage{minted}\n"
    "\\usepackage{ghostpkg}\n"
    "\\begin{document}\n"
    "Body paragraph long enough to matter.\n"
    "\\end{document}\n"
)

_TEX_INPUT = (
    "\\documentclass{article}\n"
    "\\usepackage{amsmath}\n"
    "\\begin{document}\n"
    "Body paragraph long enough to matter.\n"
    "\\input{sub}\n"
    "\\input{ghost}\n"
    "\\end{document}\n"
)


class _ProbeEngine(FakeEngine):
    """FakeEngine recording ``flags`` and populating ``CompRes.deps``."""

    name = "probe-fake"

    def __init__(self, deps: list[str] | None = None) -> None:
        super().__init__()
        self._deps = deps

    def compile(
        self,
        wdir: Path,
        main: str,
        *,
        flags: Iterable[str] | None = None,
        **kw: object,
    ) -> CompRes:
        kw.pop("best_effort", None)
        res = super().compile(wdir, main, flags=list(flags or ()), **kw)
        self.calls[-1]["flags"] = list(flags or ())
        res.deps = self._deps
        return res


def _run_build(  # noqa: PLR0913 -- test helper kwargs
    tmp_path: Path,
    tex: str,
    *,
    index: TlpdbIndex | None = None,
    engine: _ProbeEngine | None = None,
    engine_name: str = "hjfy-pdflatex",
    compile_en: bool = False,
    extra_files: dict[str, str] | None = None,
    existing_en_pdf: Path | None = None,
) -> tuple[list[str], _ProbeEngine, Path]:
    base_dir = tmp_path / "base"
    base_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "main.tex").write_text(tex, encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        p = base_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    eng = engine or _ProbeEngine()
    lines: list[str] = []
    cfg = RunConfig(
        work_dir=tmp_path,
        engine=engine_name,
        logfix_on=False,
        fixloop_on=False,
        compile_en=compile_en,
        engine_factory=lambda _name: eng,
        deps_index=index,
    )
    res = asyncio.run(
        compile_and_align_revision(
            base_dir=base_dir,
            work_dir=tmp_path,
            rev=1,
            main_rel="main.tex",
            scans={},
            translations={},
            chunk_rows=[],
            config=cfg,
            callbacks=PipelineCallbacks(on_log=lines.append),
            existing_en_pdf=existing_en_pdf,
        )
    )
    assert res.artifacts is not None
    return lines, eng, res.artifacts.build_dir


class TestCompileZhProbe:
    """``pipeline.tex`` ZH compile probe wiring."""

    def test_probe_summary_and_missing_logged(self, tmp_path: Path) -> None:
        index = TlpdbIndex({"article.cls": ["latex"], "minted.sty": ["minted"]})
        lines, _eng, _bdir = _run_build(tmp_path, _TEX_MINTED, index=index)
        summary = [line for line in lines if line.startswith("probe: deps=")]
        assert summary, f"probe summary missing: {lines}"
        assert "missing=1" in summary[0]
        assert "tl_pkg=2" in summary[0]
        assert "flags=-shell-escape" in summary[0]
        assert any("ghostpkg.sty" in line for line in lines)

    def test_probe_flags_reach_engine(self, tmp_path: Path) -> None:
        lines, eng, _bdir = _run_build(tmp_path, _TEX_MINTED, index=TlpdbIndex({}))
        assert lines
        assert eng.calls
        assert eng.calls[0]["flags"] == ["-shell-escape"]

    def test_probe_prefer_engine_divergence_logged(self, tmp_path: Path) -> None:
        lines, _eng, _bdir = _run_build(
            tmp_path,
            "\\documentclass{article}\n\\usepackage{fontspec}\n"
            "\\begin{document}x\\end{document}\n",
            index=TlpdbIndex({}),
            engine_name="hjfy-pdflatex",
        )
        assert any("prefer_engine=xelatex" in line for line in lines)
        assert any("不一致" in line and "hjfy-pdflatex" in line for line in lines)

    def test_deps_diff_authoritative(self, tmp_path: Path) -> None:
        eng = _ProbeEngine(deps=["main.tex", "sub.tex", "texlive/amsmath.sty"])
        lines, _eng, _bdir = _run_build(
            tmp_path,
            _TEX_INPUT,
            index=TlpdbIndex({}),
            engine=eng,
            extra_files={"sub.tex": "Sub file body paragraph.\n"},
        )
        diff = [line for line in lines if line.startswith("probe diff:")]
        assert diff, f"probe diff missing: {lines}"
        assert "seen=2" in diff[0]
        assert "undeclared=1" in diff[0]
        assert any("ghost.tex=unseen" in line for line in lines)
        assert any("amsmath.sty=recorded" in line for line in lines)

    def test_deps_diff_not_authoritative(self, tmp_path: Path) -> None:
        lines, _eng, _bdir = _run_build(
            tmp_path,
            _TEX_MINTED,
            index=TlpdbIndex({}),
            engine=_ProbeEngine(deps=None),
        )
        assert any("差分不可判" in line for line in lines)

    def test_probe_crash_fail_open(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(*_a: object, **_k: object) -> None:
            msg = "probe exploded"
            raise RuntimeError(msg)

        monkeypatch.setattr(pipe_tex_base, "target_probe", _boom)
        lines, eng, _bdir = _run_build(tmp_path, _TEX_MINTED)
        assert eng.calls
        assert eng.calls[0]["flags"] == []
        assert any("probe crashed" in line for line in lines)
        assert not any(line.startswith("probe diff:") for line in lines)


class TestCompileEnProbe:
    """``pipeline.tex`` EN compile probe wiring + reuse skip."""

    def test_en_side_probe_and_flags(self, tmp_path: Path) -> None:
        lines, eng, bdir = _run_build(
            tmp_path, _TEX_MINTED, index=TlpdbIndex({}), compile_en=True
        )
        assert any(line.startswith("probe: deps=") for line in lines)
        assert any("ghostpkg.sty" in line for line in lines)
        assert eng.calls[0]["flags"] == ["-shell-escape"]
        assert (bdir / "en.pdf").is_file()

    def test_en_skip_when_existing_pdf_provided(self, tmp_path: Path) -> None:
        prior_en = tmp_path / "prior-en.pdf"
        prior_en.write_bytes(b"%PDF-1.4\nfake\n")
        _lines, eng, bdir = _run_build(
            tmp_path,
            _TEX_MINTED,
            index=TlpdbIndex({}),
            compile_en=True,
            existing_en_pdf=prior_en,
        )
        # Only ZH compile should run (1 call), EN copied from existing_en_pdf
        assert len(eng.calls) == 1
        assert (bdir / "en.pdf").read_bytes() == b"%PDF-1.4\nfake\n"


class TestProbeIndexReuse:
    """Explicit ``deps_index`` forwarded into ``target_probe``."""

    def test_tl_pkg_hit_via_injected_index(self, tmp_path: Path) -> None:
        index = TlpdbIndex({"amsmath.sty": ["amsmath"]})
        lines, _eng, _bdir = _run_build(tmp_path, _TEX_INPUT, index=index)
        summary = [line for line in lines if line.startswith("probe: deps=")]
        assert summary
        assert "tl_pkg=1" in summary[0]
        assert any("amsmath" in line and "tl_pkg" in line for line in lines)
