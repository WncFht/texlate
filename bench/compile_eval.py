#!/usr/bin/env python3
"""Unified compile + fixloop benchmark (merges compilebench/compilecensus/fixloop_bench).

Drives ``texlate.compile`` directly on ``hjfy-pdflatex`` / ``xelatex`` with zero
kernel/ledger dependency and reuses ``texlate.compile.log.taxonomy.classify_stderr_tail``.

Usage::

    uv run python bench/compile_eval.py --manifest bench/corpus/dev.jsonl --out tmp/compile-dev
    uv run python bench/compile_eval.py --manifest bench/corpus/core.jsonl --cond both --fixloop
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

import runner

from texlate.compile.engine import (
    InjectRejectError,
    engine_for,
    prepare_build,
    route_project,
)
from texlate.compile.fix.fixloop import run_fixloop
from texlate.compile.log.judge import CLEAN_ERR_MAX, judge
from texlate.compile.log.taxonomy import classify_stderr_tail
from texlate.compile.project.mainfile import classify_no_main, find_main_tex
from texlate.compile.project.prepare import prepare_common

DEFAULT_ENGINES = ("hjfy-pdflatex", "xelatex")
_WEAK_CATS = frozenset({None, "clean", "other", "emergency", "dvipdf"})
_RESCUE_VERDICTS = frozenset(
    {"clean", "acceptable_pdf", "dirty_pdf", "best_effort_pdf"}
)
_FIX_RANK = {
    "clean": 4,
    "acceptable_pdf": 3,
    "dirty_pdf": 2,
    "best_effort_pdf": 2,
    "fail": 1,
}


def _cold_texmf(base: Path, cond: str, engine_name: str) -> Path:
    """Create an isolated cold TEXMF tree per ``(cond, engine)`` cell."""
    tm = base / f"_texmf.{cond}.{engine_name}"
    if tm.exists():
        shutil.rmtree(tm)
    for sub in ("home", "var", "config"):
        (tm / sub).mkdir(parents=True, exist_ok=True)
    return tm


_copy_writable = runner.copy_writable


def _initial_fix_rank(verdict: Any) -> int:
    if verdict.status == "clean":
        return _FIX_RANK["clean"]
    if verdict.status == "partial":
        return (
            _FIX_RANK["acceptable_pdf"]
            if verdict.n_errors <= CLEAN_ERR_MAX
            else _FIX_RANK["dirty_pdf"]
        )
    return _FIX_RANK["fail"]


def _is_rescued(initial_verdict: Any, outcome_verdict: str) -> bool:
    return outcome_verdict in _RESCUE_VERDICTS and _FIX_RANK[
        outcome_verdict
    ] > _initial_fix_rank(initial_verdict)


def _refine_category(
    cat: str | None, pay: str | None, res: Any
) -> tuple[str | None, str | None, bool]:
    if cat not in _WEAK_CATS or res.has_pdf or not res.stdout_tail:
        return cat, pay, False
    hit = classify_stderr_tail(res.stdout_tail)
    if hit is not None:
        return hit[0], hit[1] or pay, True
    return cat, pay, False


def eval_cell(
    row: dict[str, Any],
    *,
    cond: str,
    engine_name: str,
    corpus_root: Path | None,
    work_root: Path,
    timeout: float,
    passes: int,
    do_fixloop: bool,
    max_rounds: int,
    baseline_missing_chars: int | None = None,
) -> dict[str, Any]:
    """Evaluate one ``(paper, cond, engine)`` cell and return a flat JSONL record."""
    pid = str(row["id"])
    safe = runner.safe_paper_id(pid)
    cell_id = f"{pid}|{cond}|{engine_name}"
    base: dict[str, Any] = {
        "cell_id": cell_id,
        "id": pid,
        "cond": cond,
        "engine": engine_name,
        "layer": row.get("layer"),
        "cat_group": row.get("cat_group"),
        "era": row.get("era"),
        "stratum_cell": row.get("stratum_cell"),
    }
    src = runner.paper_src_dir(pid, corpus_root)
    if src is None:
        return {**base, "status": "missing_source", "pdf": False}

    route = route_project(src)
    base["route_engines"] = list(route.engines)
    base["route_requires_xetex"] = route.requires_xetex

    main = find_main_tex(src)
    if main is None:
        return {
            **base,
            "status": "reject",
            "category": "no_main_tex",
            "payload": classify_no_main(src) or "",
            "pdf": False,
        }
    main_rel = main.relative_to(src).as_posix()
    base["main"] = main_rel

    paper_work = work_root / safe
    wdir = paper_work / f"{cond}.{engine_name}"
    _copy_writable(src, wdir)
    texmf = _cold_texmf(paper_work, cond, engine_name)

    if cond == "zh":
        try:
            prepare_common(wdir, main_rel)
            prepare_build(wdir, main_rel, engine_name)
        except InjectRejectError as exc:
            return {
                **base,
                "status": "reject",
                "category": "inject_reject",
                "payload": str(exc.reason),
                "pdf": False,
            }

    eng_kw: dict[str, Any] = {"texmfhome": texmf}
    if engine_name == "xelatex":
        eng_kw["halt_on_error"] = False
    eng = engine_for(engine_name, **eng_kw)
    res = eng.compile(
        wdir,
        main_rel,
        passes=passes,
        timeout=timeout,
        sandbox=True,
    )
    verdict = judge(res, expect_cjk=False)
    cat, pay, refined = _refine_category(verdict.category, verdict.payload, res)
    first_err = getattr(res.parsed_log, "first_error", None)
    rec: dict[str, Any] = {
        **base,
        "status": verdict.status,
        "category": cat,
        "category_stderr": refined,
        "payload": (pay or "")[:240],
        "n_errors": verdict.n_errors,
        "missing_chars": verdict.missing_chars,
        "pdf": res.has_pdf,
        "pdf_bytes": res.pdf_bytes,
        "passes": res.passes,
        "seconds": round(res.seconds, 2),
        "timed_out": bool(res.timed_out),
        "rc": res.rc,
        "first_error": str(getattr(first_err, "head", "") or "")[:200],
    }

    if do_fixloop and verdict.status != "clean":
        # run_fixloop recompiles from round 1; start from clean prepped inputs
        # so broken first-pass .aux/.out/.pdf never pollute round 1.
        fix_dir = paper_work / f"{cond}.{engine_name}.fix"
        _copy_writable(src, fix_dir)
        if cond == "zh":
            prepare_common(fix_dir, main_rel)
            prepare_build(fix_dir, main_rel, engine_name)
        eff_baseline_missing = (
            baseline_missing_chars
            if baseline_missing_chars is not None
            else (verdict.missing_chars if cond == "baseline" else None)
        )
        outcome = run_fixloop(
            fix_dir,
            eng,
            main_rel=main_rel,
            src_dir=src,
            max_rounds=max_rounds,
            compile_timeout=timeout,
            baseline_missing_chars=0
            if eff_baseline_missing is None
            else eff_baseline_missing,
            corpus_id=pid,
            cond=cond,
        )
        rec["fixloop"] = {
            "verdict": outcome.verdict,
            "rounds": outcome.rounds,
            "n_actions": len(outcome.actions),
            "rescued": _is_rescued(verdict, outcome.verdict),
            "baseline_missing_chars": eff_baseline_missing,
        }
    return rec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unified compile + fixloop benchmark")
    parser.add_argument(
        "--manifest", type=Path, required=True, help="JSONL manifest path"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Corpus root (overrides $TEXLATE_BENCH_ROOT)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for results.jsonl and work/",
    )
    parser.add_argument(
        "--engines",
        default=",".join(DEFAULT_ENGINES),
        help="Comma-separated engines (default: hjfy-pdflatex,xelatex)",
    )
    parser.add_argument(
        "--cond",
        choices=("baseline", "zh", "both"),
        default="baseline",
        help="Compile condition (default: baseline)",
    )
    parser.add_argument(
        "--fixloop", action="store_true", help="Run fixloop on non-clean cells"
    )
    parser.add_argument("--max-rounds", type=int, default=8, help="Max fixloop rounds")
    parser.add_argument("--passes", type=int, default=2, help="Max TeX compile passes")
    parser.add_argument(
        "--timeout", type=float, default=240.0, help="Compile timeout (seconds)"
    )
    parser.add_argument(
        "--concurrency", type=int, default=1, help="Worker thread count"
    )
    parser.add_argument("--ids", default="", help="Comma-separated arXiv ID filter")
    parser.add_argument(
        "--limit", type=int, default=0, help="Max papers to evaluate (0 = all)"
    )
    parser.add_argument(
        "--no-resume", action="store_true", help="Do not skip recorded cell_ids"
    )
    args = parser.parse_args(argv)

    engines = [e for e in (x.strip() for x in args.engines.split(",")) if e]
    bad = [e for e in engines if e not in DEFAULT_ENGINES]
    if bad:
        parser.error(
            f"unsupported engine(s): {', '.join(bad)}; choose from {', '.join(DEFAULT_ENGINES)}"
        )
    conds = ("baseline", "zh") if args.cond == "both" else (args.cond,)
    rows = runner.load_manifest(
        args.manifest, ids=runner.parse_csv_set(args.ids), limit=args.limit
    )
    cells = [(row, cond, eng) for row in rows for cond in conds for eng in engines]
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    work_root = out_dir / "work"

    done = runner.run_parallel(
        cells,
        lambda item: eval_cell(
            item[0],
            cond=item[1],
            engine_name=item[2],
            corpus_root=args.root,
            work_root=work_root,
            timeout=args.timeout,
            passes=args.passes,
            do_fixloop=args.fixloop,
            max_rounds=args.max_rounds,
        ),
        results_path=results_path,
        key_fn=lambda item: f"{item[0]['id']}|{item[1]}|{item[2]}",
        concurrency=args.concurrency,
        resume=not args.no_resume,
    )
    print(f"wrote {len(done)} cell(s) to {results_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
