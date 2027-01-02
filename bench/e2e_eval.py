#!/usr/bin/env python3
"""Unified end-to-end pipeline benchmark (merges e2e_mock/e2e_real/e2e_eval/soak).

Calls ``texlate.pipeline.tex.run_tex_pipeline`` directly with ``--translator``
choosing ``mock | sabotage | perturb | real``. In ``real`` mode, LLM calls pass
through ``runner.LLMCache`` so re-running with different compile flags gets 100%
cache hits. Pure ``leak`` / ``term`` metric functions are defined inline as the
single source of truth.

Usage::

    uv run python bench/e2e_eval.py --manifest bench/corpus/dev.jsonl --translator mock --out tmp/e2e-mock
    uv run python bench/e2e_eval.py --manifest bench/corpus/dev.jsonl --translator sabotage --engine hjfy-pdflatex --out tmp/e2e-sab
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import importlib.util
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

import runner

from texlate.core.fs import safe_is_file
from texlate.llm.gateway.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    env_credentials,
)
from texlate.llm.terms.glossary import Glossary, TermEntry, load_table
from texlate.pipeline.config import RunConfig
from texlate.pipeline.tex import base_condition, run_tex_pipeline

#: Six leak-regex families (contract documented in docs/spec/benchmark.md).
LEAK_PATTERNS: dict[str, re.Pattern[str]] = {
    "dollar": re.compile(r"\$"),
    "cite_family": re.compile(r"\\cite[a-zA-Z]*"),
    "ref_family": re.compile(r"\\(?:eq|auto|c|page|name|sub)?ref(?![a-zA-Z])"),
    "begin_env": re.compile(r"\\begin\{"),
    "conditional": re.compile(r"\\(?:if[a-zA-Z]+|else|fi)(?![a-zA-Z])"),
    "input_include": re.compile(r"\\(?:input|include)\{"),
}

_TERM_BOUNDARY = r"(?<!\w){}(?!\w)"
_NO_USER_GLOSSARY = Path("/__texlate_bench_no_user_glossary__.yaml")
_SUPPORTED_ENGINES = ("hjfy-pdflatex", "xelatex")
_TRANSLATORS = ("mock", "sabotage", "perturb", "real")


def scan_leak(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """Scan ``(chunk_id, source)`` pairs for the six unprotected-LaTeX leak families."""
    hits = dict.fromkeys(LEAK_PATTERNS, 0)
    leaked = 0
    examples: list[dict[str, Any]] = []
    for cid, src in pairs:
        found = [name for name, rx in LEAK_PATTERNS.items() if rx.search(src)]
        if not found:
            continue
        leaked += 1
        for name in found:
            hits[name] += 1
        if len(examples) < 5:
            examples.append({"chunk_id": cid, "leaks": found})
    n = len(pairs)
    return {
        "leak_n": leaked,
        "leak_total": n,
        "leak_rate": round(leaked / n, 4) if n else None,
        "leak_hits": hits,
        "leak_examples": examples,
    }


@functools.cache
def _term_base(cat_group: str) -> Glossary:
    return Glossary.load(
        user_path=_NO_USER_GLOSSARY,
        categories=(cat_group,) if cat_group else (),
    )


def rebuild_term_dict(
    cat_group: str | None,
    sources: list[str],
    local_path: Path | None = None,
) -> dict[str, str]:
    """Rebuild injected glossary terms without machine-local ``~/.texlate/glossary.yaml``."""
    terms: dict[str, TermEntry] = {}
    if local_path is not None and safe_is_file(local_path):
        for en, zh in load_table(local_path).items():
            terms.setdefault(en, TermEntry(en, zh, "local"))
    for en, entry in _term_base(cat_group or "").terms.items():
        terms.setdefault(en, entry)
    return Glossary(terms=terms).doc_filter(sources)


def score_terms(
    pairs: list[tuple[str, str, str]],
    term_dict: dict[str, str],
) -> dict[str, Any]:
    """Compute per-chunk terminology consistency for ``(chunk_id, source, translation)``."""
    compiled = [
        (
            en,
            zh,
            re.compile(_TERM_BOUNDARY.format(re.escape(en)), re.IGNORECASE | re.ASCII),
        )
        for en, zh in term_dict.items()
    ]
    applicable = 0
    hit = 0
    misses: list[dict[str, str]] = []
    for cid, src, zh_out in pairs:
        for en, zh, rx in compiled:
            if not rx.search(src):
                continue
            applicable += 1
            if zh in zh_out:
                hit += 1
            elif len(misses) < 10:
                misses.append({"en": en, "zh": zh, "chunk_id": cid})
    return {
        "term_applicable": applicable,
        "term_hit": hit,
        "term_hit_rate": round(hit / applicable, 4) if applicable else None,
        "term_misses": misses,
        "term_dict_size": len(term_dict),
    }


@functools.cache
def _load_sabotage_module() -> Any:
    path = _REPO_ROOT / "tests" / "_sabotage.py"
    spec = importlib.util.spec_from_file_location("texlate_bench_sabotage", path)
    if spec is None or spec.loader is None:
        msg = f"cannot load sabotage module from {path}"
        raise RuntimeError(msg)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_translator(
    mode: str,
    *,
    cache: runner.LLMCache | None = None,
    model: str = "",
    base_url: str = "",
    api_key: str = "",
) -> tuple[Any, Any, Any, str]:
    """Return ``(translator_or_none, chat_client_to_close, sabotage_mod_or_none, resolved_model)``."""
    if mode == "mock":
        return None, None, None, model
    if mode in ("sabotage", "perturb"):
        sab = _load_sabotage_module()
        cls = sab.SabotageTranslator if mode == "sabotage" else sab.PerturbTranslator
        return cls(), None, sab, model
    if cache is None:
        msg = "real translator mode requires LLMCache"
        raise ValueError(msg)
    env_url, env_key, env_model, env_dialect = env_credentials()
    url = base_url or env_url or DEFAULT_BASE_URL
    key = api_key or env_key
    mdl = model or env_model or DEFAULT_MODEL
    client = runner.open_chat_client(url, key, env_dialect)
    return runner.CachingTranslator(cache, model=mdl, client=client), client, None, mdl


def eval_paper(
    src_dir: Path,
    work_dir: Path,
    *,
    paper_id: str,
    translator_mode: str = "mock",
    engine_name: str = "hjfy-pdflatex",
    timeout: float = 240.0,
    cat_group: str | None = None,
    cache: runner.LLMCache | None = None,
    model: str = "",
    base_url: str = "",
    api_key: str = "",
    env_judge: bool | None = None,
    logfix_on: bool | None = None,
    fixloop_on: bool | None = None,
    include_base: bool = False,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run ``run_tex_pipeline`` on ``src_dir`` and return flat benchmark metrics."""
    cell_id = f"{paper_id}|{translator_mode}|{engine_name}"
    t0 = time.monotonic()

    async def _run() -> Any:
        tr, client, sab, resolved_model = _build_translator(
            translator_mode,
            cache=cache,
            model=model,
            base_url=base_url,
            api_key=api_key,
        )
        cfg = RunConfig(
            work_dir=work_dir,
            engine=engine_name,
            model=resolved_model,
            compile_timeout=timeout,
            env_judge=env_judge,
            logfix_on=logfix_on,
            fixloop_on=fixloop_on,
            compile_en=False,
        )
        try:
            res = await run_tex_pipeline(src_dir, cfg, translator=tr)
        finally:
            if client is not None:
                await client.aclose()
        if translator_mode == "real" and cache is not None:
            cache.raise_if_tripped()
        return res, tr, sab

    res, tr, sab = asyncio.run(_run())
    elapsed = round(time.monotonic() - t0, 2)
    state_path = work_dir / "state" / "state.jsonl"
    if not state_path.is_file():
        state_path = work_dir / "state" / "state.json"
    rows = runner.load_state_chunks(state_path)
    delivered_rows = runner.load_delivered_chunks(state_path)
    leak = scan_leak([(str(r["chunk_id"]), str(r.get("source") or "")) for r in rows])

    rec: dict[str, Any] = {
        "cell_id": cell_id,
        "id": paper_id,
        "translator": translator_mode,
        "engine": res.engine or engine_name,
        "status": res.status,
        "reject_at": res.reject_at,
        "reject_code": res.reject_code,
        "reject_reason": res.reject_reason,
        "main": res.main_rel,
        "seconds": elapsed,
        "pdf": bool(
            res.artifacts and res.artifacts.zh_pdf and res.artifacts.zh_pdf.is_file()
        ),
        "verdict_category": res.verdict.category if res.verdict else None,
        "verdict_errors": res.verdict.n_errors if res.verdict else 0,
        "stats": dict(res.stats),
        **leak,
    }
    if meta:
        for k in ("layer", "cat_group", "era", "stratum_cell"):
            if k in meta:
                rec[k] = meta[k]

    if translator_mode == "real":
        delivered = [
            (
                str(r["chunk_id"]),
                str(r.get("source") or ""),
                str(r.get("translation") or ""),
            )
            for r in delivered_rows
            if r.get("translation")
        ]
        td = rebuild_term_dict(
            cat_group,
            [s for _c, s, _t in delivered],
            src_dir / "glossary.local.yaml",
        )
        rec.update(score_terms(delivered, td))
        if cache is not None:
            rec["llm_cache"] = cache.stats()
    else:
        rec.update(
            {
                "term_applicable": None,
                "term_hit": None,
                "term_hit_rate": None,
                "term_dict_size": None,
            }
        )

    if sab is not None and tr is not None:
        events = list(getattr(tr, "events", []))
        dirty = sum(
            1
            for r in delivered_rows
            if sab._dirty_hits(str(r.get("translation") or ""))
        )
        raw_leftover = res.stats.get("leftover_ph")
        leftover: int | None = int(raw_leftover) if raw_leftover is not None else None
        rec["sabotage"] = {
            "events": len(events),
            "moved": sum(int(e.get("moved", 0)) for e in events),
            "dirty": dirty,
            "leftover_ph": leftover,
        }

    if include_base and res.main_rel:
        base_src = work_dir / "base"
        base_dir = work_dir / "base_eval"
        runner.copy_writable(base_src if base_src.is_dir() else src_dir, base_dir)
        rec["base"] = base_condition(base_dir, engine_name, res.main_rel, timeout)
    return rec


def _tri_bool(raw: str) -> bool | None:
    if raw == "auto":
        return None
    return raw == "on"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified end-to-end TeX pipeline benchmark"
    )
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
    parser.add_argument("--translator", choices=_TRANSLATORS, default="mock")
    parser.add_argument("--engine", choices=_SUPPORTED_ENGINES, default="hjfy-pdflatex")
    parser.add_argument("--model", default="", help="Override LLM model in real mode")
    parser.add_argument(
        "--base-url", default="", help="Override LLM gateway URL in real mode"
    )
    parser.add_argument(
        "--cache-db",
        type=Path,
        default=None,
        help="SQLite LLMCache path (default: <out>/llm_cache.sqlite)",
    )
    parser.add_argument(
        "--budget-usd", type=float, default=None, help="Hard USD cap for real mode"
    )
    parser.add_argument(
        "--price-in",
        type=float,
        default=None,
        help="Input USD per 1M tokens override (real mode)",
    )
    parser.add_argument(
        "--price-out",
        type=float,
        default=None,
        help="Output USD per 1M tokens override (real mode)",
    )
    parser.add_argument(
        "--auth-fail-limit",
        type=int,
        default=2,
        help="Consecutive 401 failures before abort",
    )
    parser.add_argument(
        "--timeout", type=float, default=240.0, help="Compile timeout (seconds)"
    )
    parser.add_argument("--env-judge", choices=("auto", "on", "off"), default="auto")
    parser.add_argument("--logfix", choices=("auto", "on", "off"), default="auto")
    parser.add_argument("--fixloop", choices=("auto", "on", "off"), default="auto")
    parser.add_argument(
        "--include-base",
        action="store_true",
        help="Also run base_condition attribution compile",
    )
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--ids", default="", help="Comma-separated arXiv ID filter")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args(argv)

    rows = runner.load_manifest(
        args.manifest, ids=runner.parse_csv_set(args.ids), limit=args.limit
    )
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    work_root = out_dir / "work"
    cache_path = args.cache_db or (out_dir / "llm_cache.sqlite")

    prices = runner.prices_from_cli(args.model, args.price_in, args.price_out)
    cache = (
        runner.LLMCache(
            cache_path,
            budget_usd=args.budget_usd,
            prices=prices,
            auth_fail_limit=args.auth_fail_limit,
        )
        if args.translator == "real"
        else None
    )

    def _worker(row: dict[str, Any]) -> dict[str, Any]:
        pid = str(row["id"])
        src = runner.paper_src_dir(pid, args.root)
        if src is None:
            return {
                "cell_id": f"{pid}|{args.translator}|{args.engine}",
                "id": pid,
                "translator": args.translator,
                "engine": args.engine,
                "status": "missing_source",
                "pdf": False,
                "layer": row.get("layer"),
                "cat_group": row.get("cat_group"),
            }
        wdir = (
            work_root / runner.safe_paper_id(pid) / f"{args.translator}.{args.engine}"
        )
        if args.no_resume and wdir.exists():
            shutil.rmtree(wdir)
        return eval_paper(
            src,
            wdir,
            paper_id=pid,
            translator_mode=args.translator,
            engine_name=args.engine,
            timeout=args.timeout,
            cat_group=str(row.get("cat_group") or "") or None,
            cache=cache,
            model=args.model,
            base_url=args.base_url,
            env_judge=_tri_bool(args.env_judge),
            logfix_on=_tri_bool(args.logfix),
            fixloop_on=_tri_bool(args.fixloop),
            include_base=args.include_base,
            meta=row,
        )

    try:
        done = runner.run_parallel(
            rows,
            _worker,
            results_path=results_path,
            key_fn=lambda r: f"{r['id']}|{args.translator}|{args.engine}",
            concurrency=args.concurrency,
            resume=not args.no_resume,
        )
    finally:
        if cache is not None:
            print(f"llm_cache: {json.dumps(cache.stats())}")
            cache.close()
    print(f"wrote {len(done)} row(s) to {results_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
