#!/usr/bin/env python3
"""Fetch and extract missing corpus papers from a manifest using ``texlate.arxiv``.

Replaces the historical ``bench/py/specs/corpus*`` ETL suite with a single
sequential hydrator respecting arXiv pacing, rate limits, and ``--daily-budget``.

Usage::

    uv run python bench/hydrate_corpus.py --manifest bench/corpus/dev.jsonl --limit 20 --dry-run
    uv run python bench/hydrate_corpus.py --manifest bench/corpus/dev.jsonl --root ~/.local/share/texlate-bench
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

import runner

from texlate.arxiv.acquire import acquire_source
from texlate.arxiv.cache import SourceCache
from texlate.arxiv.fetch import AcquireStatus, Fetcher
from texlate.arxiv.ratelimit import (
    BudgetExhaustedError,
    ParkedError,
    RateLimiter,
    RatePolicy,
)


def _link_extracted(extracted_src: Path, dest: Path) -> None:
    if dest.is_symlink():
        if dest.exists():
            return
        dest.unlink()
    elif dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(extracted_src.resolve(), dest, target_is_directory=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Hydrate missing arXiv papers from a manifest JSONL"
    )
    parser.add_argument(
        "--manifest", type=Path, required=True, help="JSONL manifest path"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Target bench root (default: $TEXLATE_BENCH_ROOT)",
    )
    parser.add_argument("--ids", default="", help="Comma-separated arXiv ID filter")
    parser.add_argument(
        "--limit", type=int, default=0, help="Max missing papers to fetch"
    )
    parser.add_argument(
        "--daily-budget", type=int, default=180, help="arXiv daily request cap"
    )
    parser.add_argument(
        "--offline", action="store_true", help="Only materialize from local SourceCache"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Report missing papers without fetching"
    )
    args = parser.parse_args(argv)

    root = runner.corpus_root(args.root)
    extracted_root = root / "extracted"
    cache = SourceCache(root / "src")
    rows = runner.load_manifest(args.manifest, ids=runner.parse_csv_set(args.ids))
    missing = [r for r in rows if runner.paper_src_dir(str(r["id"]), root) is None]
    if args.limit > 0:
        missing = missing[: args.limit]

    print(
        f"manifest={args.manifest} total={len(rows)} missing={len(missing)} root={root}"
    )
    if args.dry_run or not missing:
        for r in missing[:20]:
            print(f"  missing: {r['id']}")
        return 0

    limiter = RateLimiter(
        state_path=root / "arxiv-ratelimit.json",
        policy=RatePolicy(daily_budget=args.daily_budget),
    )
    ok = 0
    failed = 0
    with Fetcher(limiter=limiter) as fetcher:
        for row in missing:
            pid = str(row["id"])
            ver = row.get("version")
            ver_i = int(ver) if isinstance(ver, int) else None
            try:
                res = acquire_source(
                    pid,
                    fetcher=fetcher,
                    cache=cache,
                    version=ver_i,
                    offline=args.offline,
                )
            except (BudgetExhaustedError, ParkedError) as exc:
                print(f"stopped on rate limit: {exc}", file=sys.stderr)
                break
            if (
                res.status in (AcquireStatus.OK, AcquireStatus.HIT)
                and res.entry is not None
                and res.entry.extracted_dir.is_dir()
            ):
                _link_extracted(
                    res.entry.extracted_dir,
                    extracted_root / runner.safe_paper_id(pid),
                )
                ok += 1
                print(f"ok: {pid} ({res.status.value})")
                continue
            failed += 1
            print(f"skip: {pid} ({res.status.value}: {res.detail})")
    print(f"hydrated={ok} skipped_or_failed={failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
