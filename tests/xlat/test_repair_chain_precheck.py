"""修复链第 0 招：fixloop precheck 相在 logfix 前的独立预跑（e2e/pipecore 面）。

``t_f74894ebc691aaf4`` 实证链：missing_file 类基建失败进 logfix 归因面只会
把块拖去重译/回退——precheck 把装缺件（scan_install）提前到归因前，
装上即重编、clean 直接收工（logfix/fixloop 两臂全省）；``reject:<rid>``
不重编不跑 logfix，交 fixloop 复现 + ``fixloop_flags_tail`` 跨引擎消费。

附带钉 ``_texmf_wire``：编译尾段/跨引擎重试每发新造的引擎必须看见
``work/_texmf`` 装件树（fixloop ``_wire_engine`` 只盖它手里那台）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from conftest import RecordingEngine, failing_engine, make_project

from texlate import e2e
from texlate.pipecore import PipeJob, precheck_job

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

#: tectonic 上 pstricks 是硬墙——precheck ``pstricks_route`` 预检拒。
_PSTRICKS = (
    "\\documentclass{article}\n"
    "\\usepackage{pstricks}\n"
    "\\begin{document}\n"
    "A paragraph of English text long enough to be segmented into chunks.\n"
    "\n"
    "And a second paragraph here so the chunker stays honest.\n"
    "\\end{document}\n"
)


def test_precheck_runs_on_fail_and_harvests_directives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_engine: dict[str, RecordingEngine],  # noqa: ARG001 -- judge/env 钉住副作用
) -> None:
    """首编 fail → precheck 采集 ``% !TEX`` 魔法注释进 advisories。"""
    work = make_project(
        tmp_path / "p",
        main=(
            "% !TEX program = pdflatex\n"
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "A paragraph of English text long enough to be segmented into chunks.\n"
            "\\end{document}\n"
        ),
    )
    monkeypatch.setattr(e2e, "engine_for", failing_engine)
    report = e2e.pipeline_run(work, "xelatex", timeout=10.0)

    pre = report["precheck"]
    assert pre["enabled"] is True
    assert any(a["rule"] == "build_directive_harvest" for a in pre["actions"])


def test_precheck_noop_falls_through_to_logfix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_engine: dict[str, RecordingEngine],  # noqa: ARG001
) -> None:
    """装不上件（全 False 桩）+ 无 flag → 不重编 → logfix/fixloop 照常跑。"""
    work = make_project(tmp_path / "p")
    monkeypatch.setattr(e2e, "engine_for", failing_engine)
    report = e2e.pipeline_run(work, "auto", timeout=10.0)

    assert report["status"] == "fail"
    pre = report["precheck"]
    assert pre["enabled"] is True
    assert pre["installed"] == []
    assert report["logfix"]["enabled"] is True
    assert report["fixloop"]["enabled"] is True


def test_precheck_job_crash_returns_error_dict(tmp_path: Path) -> None:
    """precheck 崩 → ``{"enabled": True, "error": ...}``——不毁主报告。"""
    work = make_project(tmp_path / "p")

    def boom(name: str, **kw: object) -> RecordingEngine:  # noqa: ARG001
        msg = "engine factory boom"
        raise RuntimeError(msg)

    job = PipeJob(work, "main.tex", "hjfy-pdflatex", 10.0, engine_fn=boom)
    rep = precheck_job(job)
    assert rep["enabled"] is True
    assert "RuntimeError" in rep["error"]
