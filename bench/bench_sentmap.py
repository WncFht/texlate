#!/usr/bin/env python3
"""句级双语对位（``geomap v2`` / ``sentmap.json``）可复现评测脚本。

仅依赖公开 ``texlate.compile.align.align_for_build`` 接口与只读任务库，
把产物写入临时目录，不修改 ``~/.texlate/tasks/``。

用法::

    uv run python bench/bench_sentmap.py
    uv run python bench/bench_sentmap.py --limit 6
    uv run python bench/bench_sentmap.py --json tmp/sentmap_after.json
    uv run python bench/bench_sentmap.py --compare tmp/sentmap_before.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from texlate.compile.align import align_for_build

_OVERLAP_IOMIN = 0.25
_SUM_KEYS = ("ms", "gz_kb", "sents", "maths", "emE", "emZ", "ovE", "ovZ", "seqpos")


def _iomin(a: list[int], b: list[int]) -> float:
    if a[0] != b[0]:
        return 0.0
    ix0, iy0 = max(a[1], b[1]), max(a[2], b[2])
    ix1, iy1 = min(a[3], b[3]), min(a[4], b[4])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1, (a[3] - a[1]) * (a[4] - a[2]))
    area_b = max(1, (b[3] - b[1]) * (b[4] - b[2]))
    return inter / min(area_a, area_b)


def _count_overlaps(sents: list[dict[str, Any]], key: str) -> int:
    by_page: dict[int, list[tuple[int, list[int]]]] = {}
    for row in sents:
        seq = int(row.get("s", -1))
        for rect in row.get(key) or ():
            if len(rect) == 5:
                by_page.setdefault(int(rect[0]), []).append((seq, rect))
    seen: set[tuple[int, int, int]] = set()
    for page, items in by_page.items():
        items.sort(key=lambda item: item[1][2])
        for i, (s1, r1) in enumerate(items):
            for s2, r2 in items[i + 1 :]:
                if r2[2] > r1[4]:
                    break
                if s1 != s2 and _iomin(r1, r2) > _OVERLAP_IOMIN:
                    seen.add((min(s1, s2), max(s1, s2), page))
    return len(seen)


def load_tasks(db_path: Path, model: str, limit: int | None) -> list[dict[str, Any]]:
    con = sqlite3.connect(f"file:{quote(str(db_path.resolve()))}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT id, arxiv_id FROM tasks WHERE model=? ORDER BY updated_at DESC",
            (model,),
        ).fetchall()
        tasks_root = db_path.parent / "tasks"
        out: list[dict[str, Any]] = []
        for row in rows:
            files = {
                f["kind"]: f["path"]
                for f in con.execute(
                    "SELECT kind, path FROM files WHERE task_id=? ORDER BY rev",
                    (row["id"],),
                )
            }
            if all(k in files for k in ("dual_json", "en_pdf", "zh_pdf")):
                out.append(
                    {
                        "id": row["id"],
                        "arxiv_id": row["arxiv_id"],
                        "dir": tasks_root / row["id"],
                        "files": files,
                    }
                )
            if limit and len(out) >= limit:
                break
        return out
    finally:
        con.close()


def evaluate_task(task: dict[str, Any]) -> dict[str, Any]:
    tdir = Path(task["dir"])
    files = task["files"]
    dual_path = tdir / files["dual_json"]
    en_pdf = tdir / files["en_pdf"]
    zh_pdf = tdir / files["zh_pdf"]
    with tempfile.TemporaryDirectory(prefix="sentmap-bench-") as tmp:
        cache_path = Path(tmp) / "seqpos.json"
        t0 = time.monotonic()
        res = align_for_build(en_pdf, zh_pdf, dual_path, cache_path)
        dt_ms = (time.monotonic() - t0) * 1000.0
        sentmap: dict[str, Any] = {}
        gz_kb = 0.0
        if res is not None and res.sentmap_path and res.sentmap_path.is_file():
            raw = res.sentmap_path.read_bytes()
            gz_kb = len(gzip.compress(raw)) / 1024.0
            sentmap = json.loads(raw.decode("utf-8"))
        sents = sentmap.get("sents") or []
        maths = sentmap.get("maths") or []
        return {
            "id": task["id"],
            "arxiv_id": task["arxiv_id"],
            "ms": round(dt_ms, 1),
            "gz_kb": round(gz_kb, 1),
            "has_sentmap": bool(res is not None and res.sentmap_path),
            "seqpos": len(res.seqpos) if res is not None else 0,
            "sents": len(sents),
            "maths": len(maths),
            "emE": sum(1 for row in sents if not row.get("e")),
            "emZ": sum(1 for row in sents if not row.get("z")),
            "ovE": _count_overlaps(sents, "e"),
            "ovZ": _count_overlaps(sents, "z"),
        }


def _print_table(rows: list[dict[str, Any]], totals: dict[str, Any]) -> None:
    hdr = (
        f"{'task_id':18s} | {'arXiv':12s} | {'ms':>6s} | {'gzKB':>5s} | "
        f"{'sents':>5s} | {'maths':>5s} | {'emE/Z':>6s} | {'ovE/Z':>7s} | {'seqpos':>6s}"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r['id']:18s} | {(r['arxiv_id'] or '(local)')[:12]:12s} | {r['ms']:6.0f} | {r['gz_kb']:5.1f} | "
            f"{r['sents']:5d} | {r['maths']:5d} | {r['emE']:2d}/{r['emZ']:<3d} | "
            f"{r['ovE']:3d}/{r['ovZ']:<3d} | {r['seqpos']:6d}"
        )
    print("-" * len(hdr))
    print(
        f"{'TOTAL':18s} | {'-':12s} | {totals['ms']:6.0f} | {totals['gz_kb']:5.1f} | "
        f"{totals['sents']:5d} | {totals['maths']:5d} | {totals['emE']:2d}/{totals['emZ']:<3d} | "
        f"{totals['ovE']:3d}/{totals['ovZ']:<3d} | {totals['seqpos']:6d}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="SentMap v2 几何对位基线评测")
    ap.add_argument("--db", type=Path, default=Path.home() / ".texlate" / "texlate.db")
    ap.add_argument("--model", default="deepseek-v4.1-flash")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--json", dest="json_out", type=Path, default=None)
    ap.add_argument("--compare", type=Path, default=None)
    args = ap.parse_args()

    rows = [evaluate_task(t) for t in load_tasks(args.db, args.model, args.limit)]
    totals = {k: round(sum(r[k] for r in rows), 1) for k in _SUM_KEYS}
    _print_table(rows, totals)

    if args.compare:
        prev = json.loads(args.compare.read_text(encoding="utf-8"))["totals"]
        print("\n=== DIFF vs BASELINE ===")
        for k in _SUM_KEYS:
            a, b = prev.get(k, 0), totals[k]
            if a != b:
                print(f"  {k:8s}: {a} -> {b} ({b - a:+g})")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps({"rows": rows, "totals": totals}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
