"""Unit and smoke tests for the kernel-free ``bench/`` toolkit."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

import texlate.pipeline.tex.run as run_mod

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO_ROOT / "bench"


def _load_bench_mod(name: str, *, runner_mod: ModuleType | None = None) -> ModuleType:
    """Load ``bench/<name>.py`` cleanly without leaking ``bench/`` onto ``sys.path``."""
    path = BENCH_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"texlate_bench_{name}", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    prev_runner = sys.modules.get("runner")
    prev_path = list(sys.path)
    if runner_mod is not None:
        sys.modules["runner"] = runner_mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = prev_path
        if runner_mod is not None:
            if prev_runner is None:
                sys.modules.pop("runner", None)
            else:
                sys.modules["runner"] = prev_runner
    return mod


runner = _load_bench_mod("runner")
report = _load_bench_mod("report", runner_mod=runner)
qual_judge = _load_bench_mod("qual_judge", runner_mod=runner)
e2e_eval = _load_bench_mod("e2e_eval", runner_mod=runner)
compile_eval = _load_bench_mod("compile_eval", runner_mod=runner)
hydrate_corpus = _load_bench_mod("hydrate_corpus", runner_mod=runner)
bench_sentmap = _load_bench_mod("bench_sentmap")


def _fake_compile_result(wdir: Path, main_rel: str) -> SimpleNamespace:
    pdf = wdir / f"{Path(main_rel).stem}.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    log = wdir / f"{Path(main_rel).stem}.log"
    log.write_text("This is pdfTeX\nOutput written on main.pdf.\n")
    return SimpleNamespace(
        ok=True,
        rc=0,
        pdf=pdf,
        has_pdf=True,
        pdf_bytes=pdf.stat().st_size,
        log_path=log,
        log_text=log.read_text(),
        stdout_tail="",
        passes=1,
        seconds=0.01,
        timed_out=False,
        killed_signal=None,
        sentry_reason=None,
        reference_aux=lambda: None,
        parsed_log=None,
        deps=[],
        workdir=wdir,
        log_truncated=False,
    )


def test_load_manifest_and_paper_src_dir(tmp_path: Path) -> None:
    manifest = tmp_path / "m.jsonl"
    manifest.write_text(
        "\n".join(
            [
                json.dumps({"arxiv_id": "2501.01329v2", "layer": "dev"}),
                json.dumps({"id": "astro-ph/0111038", "layer": "core"}),
                json.dumps({"id": "1012.1548", "layer": "core"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    rows = runner.load_manifest(manifest, limit=2)
    assert len(rows) == 2  # noqa: PLR2004 -- limit=2 assertion
    assert rows[0]["id"] == "2501.01329"
    assert rows[0]["version"] == 2  # noqa: PLR2004 -- v2 suffix assertion
    assert rows[1]["id"] == "astro-ph/0111038"

    filtered = runner.load_manifest(manifest, ids={"astro-ph/0111038"})
    assert [r["id"] for r in filtered] == ["astro-ph/0111038"]

    ext_dir = tmp_path / "extracted" / "astro-ph--0111038"
    ext_dir.mkdir(parents=True)
    assert runner.paper_src_dir("astro-ph/0111038", tmp_path) == ext_dir.resolve()
    assert runner.paper_src_dir("9999.99999", tmp_path) is None


def test_safe_paper_id_and_symlink_escape_rejected(tmp_path: Path) -> None:
    for bad in ("", "   ", ".", "..", "../../etc/passwd", "/etc/passwd", r"a\..\b"):
        with pytest.raises(ValueError, match="unsafe paper id"):
            runner.safe_paper_id(bad)
    assert runner.safe_paper_id("synth/0001") == "synth--0001"

    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "corpus"
    (root / "extracted").mkdir(parents=True)
    (root / "extracted" / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes corpus root"):
        runner.paper_src_dir("escape", root)


def test_append_jsonl_repairs_missing_newline_and_no_resume_truncates(
    tmp_path: Path,
) -> None:
    out = tmp_path / "results.jsonl"
    out.write_bytes(b'{"cell_id": "prev", "status": "clean"}')
    runner.append_jsonl(out, {"cell_id": "next", "status": "clean"})
    assert [r["cell_id"] for r in runner.iter_jsonl(out)] == ["prev", "next"]

    runner.run_parallel(
        ["fresh"],
        lambda x: {"cell_id": x, "status": "clean"},
        results_path=out,
        key_fn=lambda x: x,
        resume=False,
    )
    assert [r["cell_id"] for r in runner.iter_jsonl(out)] == ["fresh"]


def test_run_parallel_resume_and_fault_isolation(tmp_path: Path) -> None:
    out = tmp_path / "results.jsonl"
    out.write_text(
        json.dumps({"cell_id": "a", "status": "clean", "seconds": 1.0})
        + "\n{corrupt tail\n",
        encoding="utf-8",
    )
    seen: list[str] = []

    def _worker(item: str) -> dict[str, object]:
        seen.append(item)
        if item == "boom":
            msg = "synthetic boom"
            raise RuntimeError(msg)
        return {"cell_id": item, "status": "clean", "seconds": 2.0}

    written = runner.run_parallel(
        ["a", "b", "boom"],
        _worker,
        results_path=out,
        key_fn=lambda x: x,
        concurrency=2,
        resume=True,
    )
    assert "a" not in seen
    assert sorted(seen) == ["b", "boom"]
    by_id = {r["cell_id"]: r for r in written}
    assert by_id["b"]["status"] == "clean"
    assert by_id["boom"]["status"] == "fault"
    assert "synthetic boom" in by_id["boom"]["error"]

    all_rows = runner.iter_jsonl(out)
    assert {r["cell_id"] for r in all_rows} == {"a", "b", "boom"}


def test_is_auth_error_http2_response_status() -> None:
    class _FakeHTTP2Error(RuntimeError):
        def __init__(self) -> None:
            super().__init__("Client error '401' for url 'https://example.test'")
            self.response = SimpleNamespace(status_code=401)

    assert runner.is_auth_error(_FakeHTTP2Error()) is True


def test_llm_cache_guards_model_check_and_spend(tmp_path: Path) -> None:
    cache_path = tmp_path / "llm_cache.sqlite"
    with runner.LLMCache(
        cache_path,
        budget_usd=0.002,
        prices={"test-model": (100.0, 100.0)},
        auth_fail_limit=2,
    ) as cache:
        calls = 0

        async def _ok_call(**_kw: object) -> tuple[str, str, int, int]:
            nonlocal calls
            calls += 1
            return "你好", "test-model", 10, 10

        tr = runner.CachingTranslator(cache, model="test-model", call=_ok_call)
        out1 = asyncio.run(
            tr.translate(system="sys", user="hello", temperature=0.0, max_tokens=64)
        )
        out2 = asyncio.run(
            tr.translate(system="sys", user="hello", temperature=0.0, max_tokens=64)
        )
        assert out1 == out2 == "你好"
        assert calls == 1
        stats = cache.stats()
        assert stats["hits"] == 1
        assert stats["misses"] == 1

        # Replacing an existing cache key adjusts _spent_usd by delta, not double-counting
        p_sha = runner.sha256_text("p")
        i_sha = runner.sha256_text("i")
        c1 = cache.put("test-model", p_sha, i_sha, text="v1", in_tokens=1, out_tokens=1)
        c2 = cache.put("test-model", p_sha, i_sha, text="v2", in_tokens=0, out_tokens=0)
        assert c2 == 0.0
        assert cache.spent_usd() == pytest.approx(0.002 + c1 - c1)

        # Budget cap blocks new misses via check_guards and latches _tripped
        with pytest.raises(runner.BudgetExceededError):
            asyncio.run(
                tr.translate(
                    system="sys", user="different", temperature=0.0, max_tokens=64
                )
            )
        with pytest.raises(runner.BudgetExceededError):
            cache.raise_if_tripped()
        assert (
            asyncio.run(
                tr.translate(system="sys", user="hello", temperature=0.0, max_tokens=64)
            )
            == "你好"
        )

    # Model-downgrade guard fails closed on empty/None/non-snapshot suffixes
    runner.LLMCache.check_model("swe-2-max", "swe-2-max")
    runner.LLMCache.check_model("swe-2-max", "swe-2-max-20260501")
    for req, ret in (
        ("swe-2-max", ""),
        ("swe-2-max", None),
        ("", "swe-2-max"),
        ("swe-2-max", "swe-2-max-mini"),
        ("swe-2-max", "cheaper-model"),
    ):
        with pytest.raises(runner.ModelDowngradeError):
            runner.LLMCache.check_model(req, ret)

    # 401 circuit breaker trips and blocks subsequent calls before HTTP via check_guards
    class _Fake401Error(RuntimeError):
        status_code = 401

    with runner.LLMCache(tmp_path / "auth.sqlite", auth_fail_limit=2) as cache:

        async def _unauth(**_kw: object) -> tuple[str, str, int, int]:
            msg = "401"
            raise _Fake401Error(msg)

        tr = runner.CachingTranslator(cache, model="m", call=_unauth)
        with pytest.raises(_Fake401Error):
            asyncio.run(
                tr.translate(system="s", user="u1", temperature=0.0, max_tokens=16)
            )
        with pytest.raises(runner.AuthCircuitError):
            asyncio.run(
                tr.translate(system="s", user="u2", temperature=0.0, max_tokens=16)
            )
        with pytest.raises(runner.AuthCircuitError):
            cache.check_guards()


def test_copy_writable_cold_texmf_and_fixloop_rescue(tmp_path: Path) -> None:
    src = tmp_path / "ro_src"
    sub = src / "sub"
    sub.mkdir(parents=True)
    (sub / "a.tex").write_text("hi", encoding="utf-8")
    (sub / "a.tex").chmod(0o444)
    sub.chmod(0o555)
    src.chmod(0o555)
    dst = tmp_path / "dst"
    try:
        compile_eval._copy_writable(src, dst)  # noqa: SLF001 -- direct helper test
        assert (dst.stat().st_mode & 0o200) != 0
        assert ((dst / "sub").stat().st_mode & 0o200) != 0
        assert ((dst / "sub" / "a.tex").stat().st_mode & 0o200) != 0
        (dst / "new.txt").write_text("ok", encoding="utf-8")

        # Symlink dst is replaced safely
        link_dst = tmp_path / "link_dst"
        link_dst.symlink_to(tmp_path / "missing_target")
        compile_eval._copy_writable(src, link_dst)  # noqa: SLF001 -- direct helper test
        assert not link_dst.is_symlink()
        assert (link_dst / "sub" / "a.tex").is_file()
    finally:
        src.chmod(0o755)
        sub.chmod(0o755)
        (sub / "a.tex").chmod(0o644)

    # Cold TEXMF trees are isolated per (cond, engine)
    t1 = compile_eval._cold_texmf(tmp_path, "baseline", "xelatex")  # noqa: SLF001 -- direct helper test
    t2 = compile_eval._cold_texmf(tmp_path, "zh", "xelatex")  # noqa: SLF001 -- direct helper test
    assert t1 != t2
    assert t1.name == "_texmf.baseline.xelatex"
    assert t2.name == "_texmf.zh.xelatex"

    # Unchanged dirty_pdf / acceptable_pdf must NOT count as rescued
    v_fail = SimpleNamespace(status="fail", n_errors=5)
    v_dirty = SimpleNamespace(status="partial", n_errors=5)
    v_acc = SimpleNamespace(status="partial", n_errors=2)
    assert compile_eval._is_rescued(v_fail, "dirty_pdf") is True  # noqa: SLF001 -- direct helper test
    assert compile_eval._is_rescued(v_dirty, "dirty_pdf") is False  # noqa: SLF001 -- direct helper test
    assert compile_eval._is_rescued(v_dirty, "acceptable_pdf") is True  # noqa: SLF001 -- direct helper test
    assert compile_eval._is_rescued(v_acc, "acceptable_pdf") is False  # noqa: SLF001 -- direct helper test
    assert compile_eval._is_rescued(v_acc, "clean") is True  # noqa: SLF001 -- direct helper test


def test_report_dedup_verdict_ranks_and_sabotage_escape() -> None:
    base = [
        {
            "cell_id": "p1|baseline|xelatex",
            "cond": "baseline",
            "engine": "xelatex",
            "status": "fail",
            "pdf": False,
            "seconds": 9.0,
        },
        # Later retry supersedes earlier row in summary, diff, and triage
        {
            "cell_id": "p1|baseline|xelatex",
            "cond": "baseline",
            "engine": "xelatex",
            "status": "clean",
            "pdf": True,
            "seconds": 2.0,
            "leak_rate": 0.0,
        },
        {
            "cell_id": "p2|baseline|xelatex",
            "cond": "baseline",
            "engine": "xelatex",
            "status": "done",
            "pdf": True,
            "seconds": 3.0,
            "fixloop": {"rescued": True},
            "sabotage": {"events": 1, "dirty": 1, "leftover_ph": 0},
        },
    ]
    cand = [
        {
            **base[1],
            "status": "dirty_pdf",
            "category": "undefined_cs",
            "payload": "\\bar",
        },
        {**base[2], "status": "timeout", "pdf": False, "sabotage": None},
    ]
    summary = report.build_summary(base, ("cond", "engine"))
    assert "baseline" in summary
    assert "1/1" in summary
    assert " 2 " in summary  # deduped count is 2, not 3

    # Rank order: acceptable_pdf/dirty_pdf/best_effort_pdf > fail/no_pdf/timeout
    assert report._STATUS_RANK["acceptable_pdf"] > report._STATUS_RANK["fail"]  # noqa: SLF001 -- rank contract check
    assert report._STATUS_RANK["dirty_pdf"] > report._STATUS_RANK["no_pdf"]  # noqa: SLF001 -- rank contract check
    assert report._STATUS_RANK["best_effort_pdf"] > report._STATUS_RANK["timeout"]  # noqa: SLF001 -- rank contract check

    diff = report.build_diff(base, cand)
    assert "improved=0 regressed=2" in diff
    assert "clean->dirty_pdf" in diff
    assert "done->timeout" in diff

    triage = report.build_triage(base)
    assert "sabotage_escape" in triage
    assert "dirty=1" in triage


def test_qual_judge_blind_swap_parsing_cache_and_dirs(tmp_path: Path) -> None:
    src = "We study [[MATH_1]] and prove convergence of the algorithm."
    good = "我们研究 [[MATH_1]] 并证明该算法的收敛性。"
    bad = "We study and prove convergence of the algorithm."

    for swapped in (False, True):
        first, second = (bad, good) if swapped else (good, bad)
        raw_v = qual_judge.mock_judge_pair(src, first, second)
        v = qual_judge.deswap_verdict(raw_v, swapped)
        assert v["winner"] == "a"
        assert "placeholder" in v["tags_b"]
        assert "untranslated" in v["tags_b"]

    parsed = qual_judge.parse_judge_json(
        '```json\n{"winner": "B", "tags_a": ["omission", "bogus"], "tags_b": [], "reason": "ok"}\n```'
    )
    assert parsed is not None
    assert parsed["winner"] == "B"
    assert parsed["tags_a"] == ["omission"]

    # raw_decode handles trailing braces without greedy over-matching
    trailing = qual_judge.parse_judge_json(
        'prefix {"winner": "A", "tags_a": [], "tags_b": [], "reason": "ok"} note {not json}'
    )
    assert trailing is not None
    assert trailing["winner"] == "A"
    # Non-list tags rejected cleanly
    assert qual_judge.parse_judge_json('{"winner": "A", "tags_a": "omission"}') is None

    # Real mode rejects both banned model and empty judge model
    for bad_model in ("swe-2-medium", ""):
        with pytest.raises(runner.ModelDowngradeError):
            qual_judge.evaluate_pairs({}, {}, judge_mode="real", judge_model=bad_model)

    # deswap preserves error and export_worst puts errored/unparseable rows first
    err_v = qual_judge.deswap_verdict(
        {
            "winner": "tie",
            "tags_a": [],
            "tags_b": [],
            "reason": "unparseable:x",
            "severity": 0,
            "error": "unparseable",
        },
        True,  # noqa: FBT003 -- positional bool under test
    )
    assert err_v["error"] == "unparseable"
    worst_path = tmp_path / "worst.jsonl"
    exported = qual_judge.export_worst(
        [
            {"pair_key": "high", "severity": 25, "tags_a": ["omission"], "tags_b": []},
            {"pair_key": "bad", "severity": 0, "error": "unparseable"},
        ],
        worst_path,
        2,
    )
    assert [r["pair_key"] for r in exported] == ["bad", "high"]

    # Malformed judge JSON is NOT persisted in LLMCache
    class _MalformedClient:
        async def chat(
            self, _model: str, _msgs: object, **_kw: object
        ) -> SimpleNamespace:
            return SimpleNamespace(
                content="not valid json",
                model="swe-2-max",
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            )

    with runner.LLMCache(tmp_path / "judge.sqlite") as cache:
        res = asyncio.run(
            qual_judge._real_judge_call(  # noqa: SLF001 -- direct cache contract test
                _MalformedClient(), cache, "swe-2-max", src, good, bad
            )
        )
        assert res["error"] == "unparseable"
        assert (
            cache._con.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 0  # noqa: SLF001 -- verify zero persisted malformed rows
        )

    # _load_pairs handles both <arm>/work/<pid>/state/state.json and <work>/<pid>/state/state.json
    arm_work = tmp_path / "arm" / "work" / "astro-ph--0111038" / "state"
    arm_work.mkdir(parents=True)
    (arm_work / "state.json").write_text(
        json.dumps(
            {
                "results": [
                    {
                        "chunk_id": "c1",
                        "status": "ok",
                        "source": "s",
                        "translation": "t",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded_arm = qual_judge._load_pairs(tmp_path / "arm")  # noqa: SLF001 -- direct loader test
    loaded_work = qual_judge._load_pairs(tmp_path / "arm" / "work")  # noqa: SLF001 -- direct loader test
    assert "astro-ph--0111038|c1" in loaded_arm
    assert "astro-ph--0111038|c1" in loaded_work

    # Collision across multiple arms under the same paper raises ValueError
    arm2 = tmp_path / "arm" / "work" / "astro-ph--0111038" / "other" / "state"
    arm2.mkdir(parents=True)
    (arm2 / "state.json").write_text(
        json.dumps(
            {
                "results": [
                    {
                        "chunk_id": "c1",
                        "status": "ok",
                        "source": "s",
                        "translation": "t2",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="multiple arms collide"):
        qual_judge._load_pairs(tmp_path / "arm")  # noqa: SLF001 -- direct loader test


def test_e2e_eval_metrics_sabotage_and_include_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pure leak metric covers all 6 families
    leak = e2e_eval.scan_leak(
        [
            ("c0", "clean prose without raw tex"),
            ("c1", "inline $x$ math"),
            ("c2", r"see \cite{foo} and \ref{bar}"),
            ("c3", r"\begin{itemize} \iftrue \input{x}"),
        ]
    )
    assert leak["leak_n"] == 3  # noqa: PLR2004 -- 3 of 4 rows leak
    assert leak["leak_total"] == 4  # noqa: PLR2004 -- 4 input rows
    for fam in (
        "dollar",
        "cite_family",
        "ref_family",
        "begin_env",
        "conditional",
        "input_include",
    ):
        assert leak["leak_hits"][fam] == 1

    # Pure terminology metric
    t_res = e2e_eval.score_terms(
        [
            ("c1", "neural network model", "神经网络模型"),
            ("c2", "neural network loss", "模型损失"),
        ],
        {"neural network": "神经网络"},
    )
    assert t_res["term_applicable"] == 2  # noqa: PLR2004 -- 2 occurrences
    assert t_res["term_hit"] == 1
    assert t_res["term_hit_rate"] == 0.5  # noqa: PLR2004 -- 1/2 hit rate

    # Multiple paragraphs with protected tokens guarantee >=1 deterministic sabotage event
    src_dir = tmp_path / "paper"
    src_dir.mkdir()
    paras = "\n\n".join(
        f"We analyze probe paragraph {i} with parameter $x_{i}$ and rate $\\eta_{i}$ in detail."
        for i in range(10)
    )
    (src_dir / "main.tex").write_text(
        f"\\documentclass{{article}}\n\\begin{{document}}\n\\section{{Intro}}\n{paras}\n\\end{{document}}\n",
        encoding="utf-8",
    )

    class _FakeEngine:
        name = "hjfy-pdflatex"
        family = "hjfy-pdflatex"

        def detect(self) -> Path:
            return Path("/fake/hjfy-pdflatex")

        def compile(self, wdir: Path, main_rel: str, **_kw: object) -> SimpleNamespace:
            return _fake_compile_result(wdir, main_rel)

    import texlate.pipeline.tex.compile as compile_mod  # noqa: PLC0415 -- test-local monkeypatch target

    monkeypatch.setattr(run_mod, "engine_for", lambda _eng: _FakeEngine())
    monkeypatch.setattr(compile_mod, "engine_for", lambda _eng: _FakeEngine())
    work_dir = tmp_path / "work"
    rec = e2e_eval.eval_paper(
        src_dir,
        work_dir,
        paper_id="synth/0001",
        translator_mode="sabotage",
        engine_name="hjfy-pdflatex",
        env_judge=False,
        logfix_on=False,
        fixloop_on=False,
        include_base=True,
    )
    assert rec["status"] in ("clean", "partial")
    assert rec["leak_total"] > 0
    assert rec["leak_n"] == 0
    assert rec["sabotage"]["events"] > 0
    assert rec["sabotage"]["dirty"] == 0
    assert rec["sabotage"]["leftover_ph"] == 0
    assert rec["base"]["pdf"] is True
    assert (work_dir / "base_eval").is_dir()
    assert not (work_dir / "base" / "main.pdf").exists()


def test_e2e_eval_sabotage_ignores_undelivered_and_preserves_missing_leftover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_dir = tmp_path / "paper"
    src_dir.mkdir()
    (src_dir / "main.tex").write_text("dummy", encoding="utf-8")
    work_dir = tmp_path / "work"
    state_dir = work_dir / "state"
    state_dir.mkdir(parents=True)
    sab = e2e_eval._load_sabotage_module()  # noqa: SLF001 -- direct helper test
    dirty_marker = sab.DIRTY_SIGS[0]
    (state_dir / "state.json").write_text(
        json.dumps(
            {
                "results": [
                    {
                        "chunk_id": "c1",
                        "status": "fault",
                        "source": "s",
                        "translation": f"bad {dirty_marker}",
                    },
                    {
                        "chunk_id": "c2",
                        "status": "ok",
                        "source": "s",
                        "translation": "clean",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    async def _fake_pipeline(
        _src: Path, _cfg: object, **_kw: object
    ) -> SimpleNamespace:
        return SimpleNamespace(
            engine="hjfy-pdflatex",
            status="done",
            reject_at=None,
            reject_code=None,
            reject_reason=None,
            main_rel="main.tex",
            artifacts=None,
            verdict=None,
            stats={},  # intentionally omit leftover_ph
        )

    monkeypatch.setattr(e2e_eval, "run_tex_pipeline", _fake_pipeline)
    monkeypatch.setattr(
        e2e_eval,
        "base_condition",
        lambda base_dir, eng, main_rel, _to: {
            "base_dir": str(base_dir),
            "engine": eng,
            "main": main_rel,
            "pdf": (base_dir / main_rel).is_file(),
        },
    )
    rec = e2e_eval.eval_paper(
        src_dir,
        work_dir,
        paper_id="synth/0002",
        translator_mode="sabotage",
        engine_name="hjfy-pdflatex",
        include_base=True,
    )
    assert rec["sabotage"]["dirty"] == 0
    assert rec["sabotage"]["leftover_ph"] is None
    assert rec["base"]["pdf"] is True
    assert Path(rec["base"]["base_dir"]) == work_dir / "base_eval"


def test_hydrate_dangling_symlink_and_sentmap_edge_cases(tmp_path: Path) -> None:
    src = tmp_path / "extracted_src"
    src.mkdir()
    dest = tmp_path / "extracted" / "p1"
    dest.parent.mkdir(parents=True)
    dest.symlink_to(tmp_path / "gone", target_is_directory=True)
    hydrate_corpus._link_extracted(src, dest)  # noqa: SLF001 -- direct helper test
    assert dest.is_symlink()
    assert dest.resolve() == src.resolve()

    # bench_sentmap handles spaces in db path and arxiv_id=None
    db_dir = tmp_path / "dir with space"
    db_dir.mkdir()
    db_path = db_dir / "texlate.db"
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE TABLE tasks (id TEXT, arxiv_id TEXT, model TEXT, updated_at REAL)"
    )
    con.execute("CREATE TABLE files (task_id TEXT, kind TEXT, path TEXT, rev INTEGER)")
    con.execute("INSERT INTO tasks VALUES ('t1', NULL, 'm1', 1.0)")
    for kind, path in (
        ("dual_json", "dual.json"),
        ("en_pdf", "en.pdf"),
        ("zh_pdf", "zh.pdf"),
    ):
        con.execute("INSERT INTO files VALUES ('t1', ?, ?, 1)", (kind, path))
    con.commit()
    con.close()
    tasks = bench_sentmap.load_tasks(db_path, "m1", None)
    assert len(tasks) == 1
    assert tasks[0]["arxiv_id"] is None
    bench_sentmap._print_table(  # noqa: SLF001 -- verify None arxiv_id renders cleanly
        [
            {
                "id": "t1",
                "arxiv_id": None,
                "ms": 1.0,
                "gz_kb": 0.5,
                "sents": 1,
                "maths": 0,
                "emE": 0,
                "emZ": 0,
                "ovE": 0,
                "ovZ": 0,
                "seqpos": 1,
            }
        ],
        dict.fromkeys(bench_sentmap._SUM_KEYS, 1),  # noqa: SLF001 -- sum keys constant
    )


def test_compile_eval_engine_for_texmf_isolation(tmp_path: Path) -> None:
    tm_hjfy = compile_eval._cold_texmf(tmp_path, "base", "hjfy-pdflatex")  # noqa: SLF001 -- direct helper test
    eng_hjfy = compile_eval.engine_for("hjfy-pdflatex", texmfhome=tm_hjfy)
    env_hjfy = eng_hjfy.env()
    assert env_hjfy["TEXMFHOME"].split(os.pathsep, 1)[0] == str(tm_hjfy / "home")
    assert env_hjfy["TEXMFVAR"] == str(tm_hjfy / "var")
    assert env_hjfy["TEXMFCONFIG"] == str(tm_hjfy / "config")

    tm_xe = compile_eval._cold_texmf(tmp_path, "zh", "xelatex")  # noqa: SLF001 -- direct helper test
    eng_xe = compile_eval.engine_for("xelatex", texmfhome=tm_xe, halt_on_error=False)
    env_xe = eng_xe.env()
    assert env_xe["TEXMFHOME"].split(os.pathsep, 1)[0] == str(tm_xe / "home")
    assert env_xe["TEXMFVAR"] == str(tm_xe / "var")
    assert env_xe["TEXMFCONFIG"] == str(tm_xe / "config")


def test_report_reject_sabotage_none_leftover_not_escape() -> None:
    rows = [
        {
            "cell_id": "p1|zh|hjfy-pdflatex",
            "id": "p1",
            "status": "reject",
            "reject_code": "no_main_tex",
            "sabotage": {"events": 0, "moved": 0, "dirty": 0, "leftover_ph": None},
        },
        {
            "cell_id": "p2|zh|hjfy-pdflatex",
            "id": "p2",
            "status": "done",
            "sabotage": {"events": 1, "moved": 0, "dirty": 0, "leftover_ph": None},
        },
    ]
    assert not report._is_sabotage_escape(rows[0])  # noqa: SLF001 -- direct helper test
    assert report._is_sabotage_escape(rows[1])  # noqa: SLF001 -- direct helper test
    triage = report.build_triage(rows)
    assert "no_main_tex" in triage
    assert "sabotage_escape" in triage
    summary = report.build_summary(rows)
    lines = [
        [c.strip() for c in line.strip().strip("|").split("|")]
        for line in summary.splitlines()
        if line.strip()
    ]
    header, data = lines[0], lines[-1]
    assert data[header.index("sab_esc")] == "1/2"


@pytest.mark.parametrize(
    "script",
    [
        "bench/runner.py",
        "bench/compile_eval.py",
        "bench/e2e_eval.py",
        "bench/report.py",
        "bench/qual_judge.py",
        "bench/hydrate_corpus.py",
        "bench/arms/ph_survival.py",
        "bench/arms/arm_driver.py",
        "bench/arms/arm_usage.py",
        "bench/bench_sentmap.py",
    ],
)
def test_bench_scripts_help_cli(script: str) -> None:
    if script == "bench/runner.py":
        assert (REPO_ROOT / script).is_file()
        return
    proc = subprocess.run(  # noqa: S603 -- runs local repo script with fixed --help argv
        [sys.executable, str(REPO_ROOT / script), "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"{script} failed: {proc.stderr}"
